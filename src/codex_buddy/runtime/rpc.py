"""App Server WS transport; one reader, correlated requests, no approval bypass."""

import asyncio
import sys
from collections.abc import Callable, Coroutine
from typing import Any
from uuid import uuid7

from cells import json
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from codex_buddy.clock import utcnow
from codex_buddy.domain.approval import ApprovalDecision, ApprovalMethod, ApprovalRequest
from codex_buddy.domain.binding import ExecutionMode
from codex_buddy.domain.errors import (
    ErrorSemantics,
    FailureKind,
    RecoveryBlocked,
    RecoveryPolicy,
    RuntimeAuthorityError,
    RuntimeProtocolError,
    RuntimeRejected,
    RuntimeTransportError,
)
from codex_buddy.domain.events import Event, EventSource
from codex_buddy.domain.jobs import JobState, JobTransport, render_prompt
from codex_buddy.domain.models import ModelSelection, runtime_params, verify_selection
from codex_buddy.runtime.model_catalog import ModelEntry, read_models
from codex_buddy.runtime.protocol import (
    RpcResponse,
    RpcServerRequest,
    ThreadSnapshot,
    decode_envelope,
    require_request,
    verify_native_thread,
    verify_readonly_thread,
)
from codex_buddy.services.evidence import project_completed_turns
from codex_buddy.wire import encode, project


class RpcError(RuntimeRejected):
    """A structured server rejection; callers must not log its raw payload."""

    semantics = ErrorSemantics(FailureKind.REJECTED, 502, False, RecoveryPolicy.TERMINAL)

    def __init__(self, error: object) -> None:
        """Normalize error fields once without exposing raw server payloads."""
        fields = error if isinstance(error, dict) else {}
        code, message = fields.get("code"), fields.get("message")
        self.code = code if type(code) is int else None
        self.message = message if isinstance(message, str) else ""
        super().__init__("App Server rejected request")


class Rpc:
    """Own correlated requests and incoming notifications for one thread."""

    def __init__(
        self,
        ws,
        store,
        jobs,
        capture_text,
        *,
        write_enabled=False,
        approval_broker=None,
        request_timeout=15,
        evidence=None,
    ):
        """Initialize the transport state and request correlation ledger."""
        self.ws, self.store, self.jobs = ws, store, jobs
        self.capture_text = capture_text
        self.write_enabled = write_enabled
        self.pending: dict[int, asyncio.Future[object]] = {}
        self.next_id = 0
        self.busy = True
        self.thread = None
        self.active_turn = None
        self.approval_broker = approval_broker
        self.request_timeout = request_timeout
        self.approval_tasks = {}
        self.approval_failure: Exception | None = None
        self.evidence = evidence
        self.evidence_queue = asyncio.Queue(maxsize=32)

    async def request(self, method: str, params: dict[str, object]) -> object:
        """Send an allowed request and await its correlated response."""
        require_request(method, write_enabled=self.write_enabled)
        if method == "thread/items/list" and params.get("threadId") != self.thread:
            raise RuntimeAuthorityError("History request must target the owned thread")
        self.next_id += 1
        key = self.next_id
        future = asyncio.get_running_loop().create_future()
        self.pending[key] = future
        try:
            await self.send_frame(encode({"id": key, "method": method, "params": params}))
            try:
                return await asyncio.wait_for(future, self.request_timeout)
            except TimeoutError as exc:
                raise RuntimeTransportError("Native request timed out") from exc
        finally:
            self.pending.pop(key, None)

    async def send_frame(self, frame: str) -> None:
        """Translate only WebSocket send failures at the transport boundary."""
        try:
            await self.ws.send(frame)
        except (WebSocketException, OSError, TimeoutError) as exc:
            raise RuntimeTransportError("Native send failed") from exc

    async def notify(self, method: str, params: dict[str, object]) -> None:
        """Send a protocol notification without allocating a request ID."""
        await self.send_frame(encode({"method": method, "params": params}))

    async def _send_server_reply(self, payload: dict[str, object]) -> None:
        """Send one server-request reply with a bounded wait.

        @AI/HUMAN: these replies run inline in the single reader loop; an
        unbounded send to a peer that stopped reading would stall every
        correlated response and even the fail-closed decline itself, so a
        timeout is a transport failure, exactly as on the broker path.
        """
        try:
            await asyncio.wait_for(self.send_frame(encode(payload)), 5)
        except TimeoutError as exc:
            raise RuntimeTransportError("Native server-request reply timed out") from exc

    async def _server_request(self, msg: RpcServerRequest) -> None:
        method, key, params = msg.method, msg.id, msg.params
        if type(key) not in (str, int) or key in self.approval_tasks:
            raise RuntimeProtocolError("Invalid or duplicate server request ID")
        try:
            approval_method = ApprovalMethod(method)
        except ValueError:
            await self._send_server_reply(
                {"id": key, "error": {"code": -32601, "message": "Unsupported request"}}
            )
            return
        try:
            request = ApprovalRequest.from_payload(approval_method, params, self.thread)
        except ValueError:
            await self._send_server_reply(
                {"id": key, "error": {"code": -32602, "message": "Invalid approval request"}}
            )
            return
        broker = self.approval_broker
        item = None
        if self.write_enabled and broker and len(self.approval_tasks) < 16:
            item = broker.register(request)
        if item is None:
            reply = request.reply(ApprovalDecision.DECLINE)
            await self._send_server_reply({"id": key, "result": project(reply)})
            return

        async def send(result):
            await self._send_server_reply({"id": key, "result": result})

        async def respond():
            try:
                await broker.respond(item, send)
            except Exception as exc:
                # Close a possibly transmitted decision, then surface the original fault.
                self.approval_failure = exc
                await self.ws.close()
                raise

        task = asyncio.create_task(respond())
        self.approval_tasks[key] = (task, item)

        def finished(done):
            broker.abandon(item)
            self.approval_tasks.pop(key, None)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finished)

    async def read(self) -> None:
        """Route responses and thread notifications through the single reader."""
        try:
            async for frame in self.ws:
                try:
                    msg = json.loads(frame)
                except (ValueError, UnicodeError) as exc:
                    raise RuntimeProtocolError("Invalid RPC JSON") from exc
                envelope = decode_envelope(msg)
                if isinstance(envelope, RpcServerRequest):
                    await self._server_request(envelope)
                    continue
                if isinstance(envelope, RpcResponse):
                    future = self.pending.get(envelope.id)
                    if future and not future.done():
                        if envelope.rejected:
                            future.set_exception(RpcError(envelope.error))
                        else:
                            future.set_result(envelope.result)
                    continue
                if envelope is None:
                    continue
                method, p = envelope.method, envelope.params
                thread = p.get("threadId")
                if not isinstance(thread, str) or thread != self.thread:
                    continue
                if method == "serverRequest/resolved":
                    key = p.get("requestId")
                    if type(key) in (int, str) and key in self.approval_tasks:
                        self.approval_tasks[key][0].cancel()
                    continue
                turn = p.get("turn") or {}
                if not isinstance(turn, dict):
                    turn = {}
                turn_id = p.get("turnId") or turn.get("id")
                event = {
                    "id": uuid7(),
                    "source": EventSource.APP_SERVER,
                    "kind": method[:128],
                    "session_id": thread,
                    "at": utcnow(),
                }
                if isinstance(turn_id, str):
                    event["turn_id"] = turn_id[:256]
                if isinstance(turn.get("status"), str):
                    event["status"] = turn["status"][:64]
                item = p.get("item")
                if isinstance(item, dict):
                    for k in ("id", "type"):
                        if isinstance(item.get(k), str):
                            event["item_" + k] = item[k][:256]
                if (
                    self.capture_text
                    and method == "item/agentMessage/delta"
                    and isinstance(p.get("delta"), str)
                ):
                    event["delta"] = p["delta"][:16000]
                if method == "turn/started":
                    self.busy = True
                    self.active_turn = turn_id if isinstance(turn_id, str) else None
                if method == "turn/completed" and isinstance(turn_id, str):
                    for task, item in tuple(self.approval_tasks.values()):
                        if item.turn_id == turn_id:
                            task.cancel()
                    status = turn.get("status")
                    if not isinstance(status, str):
                        status = "unknown"
                    self.jobs.completed(thread, turn_id, status)
                    if self.evidence and self.evidence.register(
                        thread, turn_id, status, self.capture_text
                    ):
                        if self.evidence_queue.full():
                            self.evidence.unavailable(thread, turn_id)
                        else:
                            self.evidence_queue.put_nowait(turn_id)
                    if self.active_turn in (None, turn_id):
                        self.busy = False
                        self.active_turn = None
                self.store.events.append(Event(**event))
        except WebSocketException as exc:
            if self.approval_failure is not None:
                raise self.approval_failure from exc
            raise RuntimeTransportError("Native receive failed") from exc
        finally:
            failure = self.approval_failure or sys.exception()
            tasks = tuple(task for task, _ in self.approval_tasks.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for _, item in tuple(self.approval_tasks.values()):
                self.approval_broker.abandon(item)
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(
                        failure
                        if isinstance(failure, Exception)
                        else RuntimeTransportError("App Server disconnected")
                    )


async def initialize_connection(rpc: Rpc) -> None:
    """Initialize a connection without requesting experimental capabilities."""
    await rpc.request(
        "initialize",
        {
            "clientInfo": {
                "name": "codex_buddy",
                "title": "Codex Buddy",
                "version": "0.7.0",
            }
        },
    )
    await rpc.notify("initialized", {})


class RpcConnection:
    """Own an initialized WebSocket and exactly one response reader."""

    def __init__(
        self,
        cfg,
        store=None,
        jobs=None,
        approvals=None,
        evidence=None,
        *,
        write_enabled=None,
    ):
        """Retain deployment dependencies, not a live connection until open."""
        self.cfg = cfg
        self.store, self.jobs = store, jobs
        self.approvals, self.evidence = approvals, evidence
        self.write_enabled = cfg.enable_write if write_enabled is None else write_enabled
        self.context = None
        self.rpc = None
        self.reader = None

    @property
    def is_open(self) -> bool:
        """A retained transport without a running reader is not usable."""
        return self.context is not None and self.reader is not None and not self.reader.done()

    async def open(self) -> None:
        """Initialize once, without creating or resuming a thread."""
        if self.context is not None:
            raise RuntimeError("RPC connection already owned")
        context = connect(self.cfg.app_server_url, open_timeout=5, max_size=4 * 1024 * 1024)
        try:
            ws = await context.__aenter__()
        except (WebSocketException, OSError, TimeoutError) as exc:
            raise RuntimeTransportError("Native connection failed") from exc
        self.context = context
        try:
            self.rpc = Rpc(
                ws,
                self.store,
                self.jobs,
                self.cfg.capture_text if self.store is not None else False,
                write_enabled=self.write_enabled,
                approval_broker=self.approvals,
                request_timeout=self.cfg.request_timeout,
                evidence=self.evidence,
            )
            self.reader = asyncio.create_task(self.rpc.read())
            await initialize_connection(self.rpc)
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        """Release resources exactly once, including a cancelled startup."""
        reader, context = self.reader, self.context
        self.reader, self.context, self.rpc = None, None, None
        try:
            if reader is not None:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
        finally:
            if context is not None:
                await context.__aexit__(None, None, None)


class ThreadRuntime:
    """Own the prepared connection and its eventual supervisor task as one unit."""

    def __init__(self, connection: RpcConnection | None = None) -> None:
        """Retain the creator connection even before the supervisor is scheduled."""
        self.connection = connection
        self.task: asyncio.Task[None] | None = None

    def start(
        self,
        supervisor: Callable[[RpcConnection | None], Coroutine[Any, Any, None]],
    ) -> None:
        """Start only once; the supervisor borrows the prepared connection."""
        if self.task is not None:
            raise RuntimeError("Thread runtime already started")
        self.task = asyncio.create_task(supervisor(self.connection))

    async def close(self) -> None:
        """Also close a prepared connection if the task never entered its body."""
        try:
            if self.task is not None:
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)
        finally:
            if self.connection is not None:
                await self.connection.close()


async def discover_models(cfg, provider: str | None) -> tuple[ModelEntry, ...]:
    """Discover without creating or attaching a thread."""
    connection = RpcConnection(cfg, write_enabled=False)
    try:
        await connection.open()
        return await read_models(connection.rpc.request, provider)
    finally:
        await connection.close()


async def create_workspace_thread(
    cfg,
    selection: ModelSelection | None = None,
    *,
    mode: ExecutionMode = ExecutionMode.READ_ONLY,
    connection=None,
):
    """Create a thread; retain its creator connection when supplied by its owner."""
    if mode is not ExecutionMode.READ_ONLY and mode is not ExecutionMode.NATIVE:
        raise ValueError("Invalid managed thread execution mode")
    retained = connection is not None
    connection = connection or RpcConnection(cfg, write_enabled=True)
    ready = False
    try:
        await connection.open()
        rpc = connection.rpc
        params = {
            "cwd": cfg.runtime_root,
            "ephemeral": False,
            **runtime_params(selection),
        }
        if mode is ExecutionMode.READ_ONLY:
            params.update(sandbox="read-only", approvalPolicy="never")
        result = await rpc.request("thread/start", params)
        verify_selection(result, selection)
        thread = (
            verify_native_thread(result, cfg.runtime_root)
            if mode is ExecutionMode.NATIVE
            else verify_readonly_thread(result)
        )
        rpc.thread = thread.id
        rpc.busy = thread.busy
        ready = True
        return thread.id
    finally:
        if not retained or not ready:
            await connection.close()


async def run_connection(
    ctx,
    cfg,
    store,
    jobs,
    connections=None,
    approvals=None,
    evidence=None,
    *,
    mode: ExecutionMode | None = None,
    selection: ModelSelection | None = None,
    initial_connection=None,
):
    """Operate an owned thread, reusing the creator connection before the first turn."""
    if (
        mode is not None
        and mode is not ExecutionMode.READ_ONLY
        and mode is not ExecutionMode.NATIVE
    ):
        raise ValueError("Invalid thread execution mode")
    connection = initial_connection or RpcConnection(cfg, store, jobs, approvals, evidence)
    rpc = None
    projector = None
    try:
        if initial_connection is None:
            await connection.open()
        if not connection.is_open:
            if connection.reader is not None and connection.reader.done():
                # A dead prepared reader may have failed on protocol or programming errors.
                await connection.reader
                if connection.rpc is not None and connection.rpc.approval_failure is not None:
                    raise connection.rpc.approval_failure
            raise RuntimeTransportError("Prepared connection is no longer available")
        rpc, reader = connection.rpc, connection.reader
        if initial_connection is not None and rpc.thread != cfg.thread_id:
            raise RuntimeProtocolError("Prepared connection targets another thread")
        rpc.thread = cfg.thread_id
        if evidence is not None and cfg.capture_text:
            projector = asyncio.create_task(
                project_completed_turns(rpc, evidence, rpc.evidence_queue)
            )
        if initial_connection is None:
            # Opt-in dedicated thread only; never resume an independently active TUI.
            params = {"threadId": cfg.thread_id}
            if mode is ExecutionMode.READ_ONLY:
                params.update(
                    {
                        "cwd": cfg.runtime_root,
                        "sandbox": "read-only",
                        "approvalPolicy": "never",
                        **runtime_params(selection),
                    }
                )
            elif mode is ExecutionMode.NATIVE:
                params.update(runtime_params(selection))
            try:
                resumed = await rpc.request("thread/resume", params)
            except RpcError as exc:
                if exc.code == -32600 and "no rollout found" in exc.message.lower():
                    raise RecoveryBlocked("Native thread history unavailable") from exc
                raise
            verify_selection(resumed, selection)
            if mode is ExecutionMode.READ_ONLY:
                thread = verify_readonly_thread(resumed)
            elif mode is ExecutionMode.NATIVE:
                thread = verify_native_thread(resumed, cfg.runtime_root)
            else:
                thread = ThreadSnapshot.from_response(resumed)
            if thread.id != cfg.thread_id:
                raise RuntimeProtocolError("Unexpected native thread")
            rpc.busy = thread.busy
        if connections is not None:
            connections.attach(cfg.thread_id, rpc)
        while not ctx.stopping:
            if projector is not None and projector.done():
                await projector
            if reader.done():
                await reader
                if rpc.approval_failure is not None:
                    raise rpc.approval_failure
                raise RuntimeTransportError("Native connection closed")
            if cfg.enable_write and not rpc.busy:
                job = jobs.claim(
                    cfg.thread_id,
                    JobTransport.APP_SERVER,
                    evidence=evidence if cfg.capture_text else None,
                )
                if job:
                    rpc.busy = True
                    try:
                        params = {
                            "threadId": cfg.thread_id,
                            "input": [
                                {
                                    "type": "text",
                                    "text": render_prompt(
                                        job,
                                        jobs.handoff(job, evidence, capture_text=cfg.capture_text),
                                        role_prompts=cfg.role_prompts,
                                    ),
                                }
                            ],
                        }
                        if mode is ExecutionMode.READ_ONLY:
                            params.update(
                                {
                                    "cwd": cfg.runtime_root,
                                    "approvalPolicy": "never",
                                    "sandboxPolicy": {
                                        "type": "readOnly",
                                        "networkAccess": False,
                                    },
                                }
                            )
                        if selection is not None:
                            params["model"] = selection.model
                        result = await rpc.request("turn/start", params)
                        match result:
                            case {"turn": {"id": str(turn_id)}} if turn_id:
                                pass
                            case _:
                                raise RuntimeProtocolError("Invalid turn start response")
                        jobs.bind(str(job.id), turn_id)
                        bound = jobs.get_record(job.id)
                        if bound is not None and bound.state is JobState.RUNNING and rpc.busy:
                            rpc.active_turn = turn_id
                    except Exception:
                        jobs.uncertain(str(job.id))
                        raise
            await ctx.wait_or_stop(0.5)
    finally:
        if rpc is not None and connections is not None:
            connections.detach(cfg.thread_id, rpc)
        try:
            if projector is not None:
                projector.cancel()
                await asyncio.gather(projector, return_exceptions=True)
        finally:
            try:
                await connection.close()
            finally:
                if rpc is not None:
                    if evidence is not None:
                        evidence.disconnect(cfg.thread_id)
                    jobs.recover("app-server", cfg.thread_id)


class SupervisionState:
    """Operator-visible blocked outcome for statically bound threads.

    A dedicated thread whose native history is unavailable is a terminal
    supervision state, not a service failure: the state is recorded here
    so health and thread projections can show it while the rest of the
    API keeps serving.
    """

    def __init__(self) -> None:
        """Start with no blocked threads."""
        self.blocked: dict[str, str] = {}

    def mark_blocked(self, thread_id: str, reason: str) -> None:
        """Record one thread's blocked reason for operator projections."""
        self.blocked[thread_id] = reason

    def blocked_threads(self) -> dict[str, str]:
        """Snapshot the blocked thread ids and their reason codes."""
        return dict(self.blocked)


async def supervise(
    ctx,
    status,
    cfg,
    store,
    jobs,
    connections=None,
    approvals=None,
    evidence=None,
    state=None,
):
    """Start the Bee-ASGI managed service for one configured thread."""
    status.started(None)
    await supervise_connection(
        ctx,
        cfg,
        store,
        jobs,
        connections,
        approvals,
        evidence,
        on_blocked=state.mark_blocked if state is not None else None,
        park_on_blocked=True,
    )


async def supervise_connection(
    ctx,
    cfg,
    store,
    jobs,
    connections=None,
    approvals=None,
    evidence=None,
    *,
    mode: ExecutionMode | None = None,
    selection: ModelSelection | None = None,
    initial_connection=None,
    on_blocked=None,
    park_on_blocked: bool = False,
):
    """Reconnect an owned thread; provisioning and static teams use the same loop."""
    while not ctx.stopping:
        connection, initial_connection = initial_connection, None
        try:
            await run_connection(
                ctx,
                cfg,
                store,
                jobs,
                connections,
                approvals,
                evidence,
                mode=mode,
                selection=selection,
                initial_connection=connection,
            )
        except RecoveryBlocked as exc:
            if on_blocked is not None:
                on_blocked(cfg.thread_id, "history_unavailable")
            store.events.append(
                Event(
                    id=uuid7(),
                    source=EventSource.APP_SERVER,
                    kind="connection/recovery-blocked",
                    session_id=cfg.thread_id,
                    at=utcnow(),
                )
            )
            if park_on_blocked and exc.semantics.recovery is RecoveryPolicy.PARK:
                # A blocked dedicated thread never becomes resumable by
                # retrying (it has no rollout), and it must not end the
                # service: park in the blocked state until stop. The
                # binding is the operator's, so it is never auto-dropped.
                while not ctx.stopping:
                    await ctx.wait_or_stop(3)
            return
        except RuntimeTransportError:
            store.events.append(
                Event(
                    id=uuid7(),
                    source=EventSource.APP_SERVER,
                    kind="connection/retry",
                    session_id=cfg.thread_id,
                    at=utcnow(),
                )
            )
        # A disconnect is never a dispatch retry; the durable ledger blocks uncertain work.
        await ctx.wait_or_stop(3)
