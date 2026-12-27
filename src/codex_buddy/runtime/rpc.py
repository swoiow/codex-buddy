"""App Server WS transport; one reader, correlated requests, no approval bypass.

This module is transport only: frame correlation, server-request (approval)
routing, and thread-notification routing. It owns no business side effects:
notifications leave through the injected sink, approvals through the
injected broker port, so runtime never imports services. Dispatch and
supervision orchestration lives in services.supervision.
"""

import asyncio
import logging
import sys
from collections.abc import AsyncIterator, Callable, Coroutine
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import uuid7

from cells import json
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from codex_buddy.clock import utcnow
from codex_buddy.config import Config
from codex_buddy.domain.approval import ApprovalDecision, ApprovalMethod, ApprovalRequest
from codex_buddy.domain.binding import ExecutionMode
from codex_buddy.domain.errors import PolicyAuthorityError
from codex_buddy.domain.events import Event, EventSource, TurnError, TurnUsage
from codex_buddy.domain.models import ModelSelection, runtime_params
from codex_buddy.runtime.errors import (
    RpcError,
    RuntimeProtocolError,
    RuntimeTransportError,
    verify_selection,
)
from codex_buddy.runtime.model_catalog import ModelEntry, read_models
from codex_buddy.runtime.protocol import (
    RpcResponse,
    RpcServerRequest,
    decode_envelope,
    require_request,
    verify_native_thread,
    verify_readonly_thread,
)
from codex_buddy.runtime.version_lock import parse_server_info
from codex_buddy.wire import encode, project


log = logging.getLogger(__name__)


class RpcSocket(Protocol):
    """The WebSocket surface the transport consumes; nothing wider."""

    def __aiter__(self) -> AsyncIterator[str | bytes]:
        """Yield raw frames until the peer closes."""
        ...

    async def send(self, frame: str) -> None:
        """Send one encoded frame."""
        ...

    async def close(self) -> None:
        """Close the socket, failing any in-flight reads."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ThreadNotification:
    """One routed thread notification handed to the orchestration layer.

    ``event`` is the persistence-shaped observation; ``method``, ``turn_id``
    and ``status`` carry the untruncated routing facts the sink needs for
    completion side effects, and ``capture_text`` is the consent flag the
    reader applied when shaping the event.
    """

    method: str
    event: Event
    turn_id: str | None
    status: str | None
    capture_text: bool
    error: TurnError | None = None
    will_retry: bool | None = None
    usage: TurnUsage | None = None


class NotificationSink(Protocol):
    """Synchronous consumer of routed thread notifications.

    Called inline in the single reader, so implementations must not block
    on anything but the bounded synchronous work they own (event appends,
    completion bookkeeping). ``close`` is the reader-shutdown flush hook:
    it runs exactly once when the reader ends, including on cancellation,
    and may raise to surface rows it could not persist.
    """

    def __call__(self, notification: ThreadNotification) -> None:
        """Consume one notification in arrival order."""
        ...

    def close(self) -> None:
        """Flush any buffered notifications at reader shutdown."""
        ...


class PendingApproval(Protocol):
    """Opaque broker handle for one registered approval request."""

    @property
    def turn_id(self) -> str:
        """The turn the approval belongs to, for completion cleanup."""
        ...


class ApprovalBrokerPort(Protocol):
    """Approval authority the transport routes server requests through."""

    def register(self, request: ApprovalRequest) -> PendingApproval | None:
        """Register a request, or return None to auto-decline it."""
        ...

    async def respond(
        self,
        item: PendingApproval,
        send: Callable[[dict[str, object]], Coroutine[Any, Any, None]],
    ) -> None:
        """Await the operator decision and send the reply through ``send``."""
        ...

    def abandon(self, item: PendingApproval) -> None:
        """Drop a pending item whose turn or connection ended."""
        ...


class Rpc:
    """Own correlated requests and incoming notifications for one thread."""

    def __init__(
        self,
        ws: RpcSocket,
        notifications: NotificationSink | None,
        capture_text: bool,
        *,
        write_enabled: bool = False,
        approval_broker: ApprovalBrokerPort | None = None,
        request_timeout: float = 15,
    ) -> None:
        """Initialize the transport state and request correlation ledger.

        A connection without a sink (model discovery, transient thread
        creation) owns no thread notifications and drops them; supervised
        connections always carry one.
        """
        self.ws = ws
        self.notifications = notifications
        self.capture_text = capture_text
        self.write_enabled = write_enabled
        self.pending: dict[int, asyncio.Future[object]] = {}
        self.next_id = 0
        self.busy = True
        self.thread: str | None = None
        self.active_turn: str | None = None
        self.approval_broker = approval_broker
        self.request_timeout = request_timeout
        self.approval_tasks: dict[str | int, tuple[asyncio.Task[None], PendingApproval]] = {}
        self.approval_failure: Exception | None = None

    async def request(self, method: str, params: dict[str, object]) -> object:
        """Send an allowed request and await its correlated response."""
        require_request(method, write_enabled=self.write_enabled)
        if method == "thread/items/list" and params.get("threadId") != self.thread:
            raise PolicyAuthorityError("History request must target the owned thread")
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
                raw_error = turn.get("error") if method == "turn/completed" else None
                if method == "error":
                    raw_error = p.get("error")
                turn_error = TurnError.from_payload(raw_error)
                usage = (
                    TurnUsage.from_payload(p.get("tokenUsage"))
                    if method == "thread/tokenUsage/updated"
                    else None
                )
                will_retry = p.get("willRetry") if method == "error" else None
                if will_retry not in (True, False):
                    will_retry = None
                if turn_error is not None:
                    event["error_message"] = turn_error.message
                    if turn_error.info is not None:
                        event["error_info"] = turn_error.info
                if will_retry is not None:
                    event["error_will_retry"] = will_retry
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
                # Busy/active-turn are transport routing state. They update
                # synchronously around the sink call (no await between), so
                # the dispatch loop can never observe a half-applied
                # transition: turn/started marks busy before the sink
                # persists, turn/completed reopens dispatch only after the
                # sink's completion side effects have run.
                if method == "turn/started":
                    self.busy = True
                    self.active_turn = turn_id if isinstance(turn_id, str) else None
                if method == "turn/completed" and isinstance(turn_id, str):
                    for task, pending in tuple(self.approval_tasks.values()):
                        if pending.turn_id == turn_id:
                            task.cancel()
                if self.notifications is not None:
                    self.notifications(
                        ThreadNotification(
                            method=method,
                            event=Event(**event),
                            turn_id=turn_id if isinstance(turn_id, str) else None,
                            status=turn["status"] if isinstance(turn.get("status"), str) else None,
                            capture_text=self.capture_text,
                            error=turn_error,
                            will_retry=will_retry,
                            usage=usage,
                        )
                    )
                if method == "turn/completed" and isinstance(turn_id, str):
                    if self.active_turn in (None, turn_id):
                        self.busy = False
                        self.active_turn = None
        except WebSocketException as exc:
            if self.approval_failure is not None:
                raise self.approval_failure from exc
            raise RuntimeTransportError("Native receive failed") from exc
        finally:
            failure = self.approval_failure or sys.exception()
            # Disconnect/shutdown semantics: the sink gets one final flush
            # attempt, including on cancellation. A flush failure never
            # masks the failure that ended the reader; on a clean
            # disconnect it is raised after cleanup instead of silently
            # dropping buffered rows.
            flush_failure: Exception | None = None
            if self.notifications is not None:
                try:
                    self.notifications.close()
                except Exception as exc:
                    flush_failure = exc
                    log.warning("rpc.notification_flush_failed error=%s", type(exc).__name__)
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
            if flush_failure is not None and failure is None:
                raise flush_failure


async def initialize_connection(rpc: Rpc, cfg: Config) -> None:
    """Initialize a connection without requesting experimental capabilities.

    The response carries no version field; the Codex version embedded
    in ``userAgent`` is parsed into the deployment version lock
    (ADR-0009). Outside the verified set the connection still proceeds
    — the lock warns, it does not block — but the warning is logged
    once per distinct version and surfaced on the health payload.
    """
    result = await rpc.request(
        "initialize",
        {
            "clientInfo": {
                "name": "codex_buddy",
                "title": "Codex Buddy",
                "version": "0.7.9",
            }
        },
    )
    state = getattr(cfg, "codex_version_state", None)
    if state is None:
        await rpc.notify("initialized", {})
        return
    assessment, warn = state.observe(
        parse_server_info(result), getattr(cfg, "codex_verified_versions", ())
    )
    if warn:
        log.warning(
            "codex.version_unverified version=%s detail=%s",
            assessment.info.version or "unknown",
            "App Server version is outside the verified set; "
            "run scripts/e2e_live.py, then extend codex_verified_versions",
        )
    else:
        log.info(
            "codex.version version=%s level=%s",
            assessment.info.version,
            assessment.level,
        )
    await rpc.notify("initialized", {})


class RpcConnection:
    """Own an initialized WebSocket and exactly one response reader."""

    def __init__(
        self,
        cfg: Config,
        notifications: NotificationSink | None = None,
        approvals: ApprovalBrokerPort | None = None,
        *,
        write_enabled: bool | None = None,
    ) -> None:
        """Retain deployment dependencies, not a live connection until open."""
        self.cfg = cfg
        self.notifications = notifications
        self.approvals = approvals
        self.write_enabled = cfg.enable_write if write_enabled is None else write_enabled
        self.context = None
        self.rpc: Rpc | None = None
        self.reader: asyncio.Task[None] | None = None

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
                self.notifications,
                self.cfg.capture_text if self.notifications is not None else False,
                write_enabled=self.write_enabled,
                approval_broker=self.approvals,
                request_timeout=self.cfg.request_timeout,
            )
            self.reader = asyncio.create_task(self.rpc.read())
            await initialize_connection(self.rpc, self.cfg)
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


async def discover_models(cfg: Config, provider: str | None) -> tuple[ModelEntry, ...]:
    """Discover without creating or attaching a thread."""
    connection = RpcConnection(cfg, write_enabled=False)
    try:
        await connection.open()
        return await read_models(connection.rpc.request, provider)
    finally:
        await connection.close()


async def create_workspace_thread(
    cfg: Config,
    selection: ModelSelection | None = None,
    *,
    mode: ExecutionMode = ExecutionMode.READ_ONLY,
    connection: RpcConnection | None = None,
) -> str:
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


async def verify_thread_resume(cfg: Config, thread_id: str) -> None:
    """Prove the App Server can load one thread, without dispatching.

    Used by rollout pruning before rebinding a session: the synthesized
    rollout must resume under its new identity, or pruning fails closed
    with the original binding untouched.
    """
    connection = RpcConnection(cfg, write_enabled=False)
    try:
        await connection.open()
        result = await connection.rpc.request("thread/resume", {"threadId": thread_id})
        thread = result.get("thread") if isinstance(result, dict) else None
        if not isinstance(thread, dict) or thread.get("id") != thread_id:
            raise RuntimeProtocolError("Resumed thread identity does not match")
    finally:
        await connection.close()
