"""Connection supervision and job dispatch orchestration for owned threads.

This is the services-side owner of everything the transport deliberately
does not do: persisting routed notifications (including delta commit
batching), turn-completion side effects, the dispatch loop, reconnect
supervision, and native thread provisioning ownership. It consumes the
runtime transport through RpcConnection/Rpc and the injected notification
sink; runtime never imports back.
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from uuid import uuid7

from codex_buddy.clock import utcnow
from codex_buddy.config import Config
from codex_buddy.domain.binding import ExecutionMode, RuntimeBinding
from codex_buddy.domain.errors import (
    PolicyAuthorityError,
    ProvisioningConflict,
    RecoveryPolicy,
    SessionConflict,
    WorkspaceError,
)
from codex_buddy.domain.events import Event, EventSource, TurnError
from codex_buddy.domain.jobs import JobState, JobTransport, render_prompt
from codex_buddy.domain.models import ModelSelection, runtime_params
from codex_buddy.domain.workspaces import canonical_root
from codex_buddy.runtime.errors import (
    RecoveryBlocked,
    RpcError,
    RuntimeProtocolError,
    RuntimeTransportError,
    verify_selection,
)
from codex_buddy.runtime.protocol import (
    ThreadSnapshot,
    read_permission_profile,
    verify_native_thread,
    verify_readonly_thread,
)
from codex_buddy.runtime.rpc import (
    Rpc,
    RpcConnection,
    ThreadNotification,
    ThreadRuntime,
    create_workspace_thread,
)
from codex_buddy.runtime.turns import ThreadConnections
from codex_buddy.services.approval import ApprovalBroker
from codex_buddy.services.evidence import TurnEvidence, project_completed_turns
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.storage.events import EventRepository


log = logging.getLogger(__name__)
# Delta frames arrive at token rate; committing each one synchronously in
# the sole reader stalls correlated responses and approval handling behind
# fsync-bound writes. Rows stay per-delta (stream replay is the contract);
# only the commit is batched, bounded by count and by age. The buffer lives
# here, not in the transport: commit batching is a persistence policy, and
# the reader only routes frames to this sink in arrival order.
DELTA_BATCH_MAX = 64
DELTA_FLUSH_SECONDS = 0.25


class ThreadNotificationSink:
    """Persist routed notifications and run turn-completion side effects.

    One sink per connection, called synchronously by the transport reader
    in arrival order. Delta rows are buffered and committed in batches;
    every non-delta notification flushes first, so event seq order equals
    arrival order and completion side effects never run ahead of the
    deltas that preceded them. Approvals and correlated responses are
    routed by the reader before notifications, so they are never delayed
    behind an unflushed batch.
    """

    def __init__(
        self,
        events: EventRepository,
        jobs: Jobs,
        evidence: TurnEvidence | None = None,
    ) -> None:
        """Bind the persistence and completion authorities for one thread."""
        self.events = events
        self.jobs = jobs
        self.evidence = evidence
        self.evidence_queue: asyncio.Queue[str] = asyncio.Queue(maxsize=32)
        self._delta_buffer: list[Event] = []
        self._pending_errors: dict[str, TurnError] = {}
        self._delta_flush_handle: asyncio.TimerHandle | None = None

    def __call__(self, notification: ThreadNotification) -> None:
        """Route one notification to delta buffering or immediate handling."""
        if notification.method == "item/agentMessage/delta":
            self._buffer_delta(notification.event)
            return
        self._flush_deltas()
        event = notification.event
        if notification.method == "error" and notification.turn_id is not None:
            if notification.error is not None:
                self._pending_errors[notification.turn_id] = notification.error
                record_error = getattr(self.jobs, "record_error", None)
                if record_error is not None:
                    record_error(
                        event.session_id,
                        notification.turn_id,
                        notification.error.message,
                        notification.error.info,
                    )
        if notification.method == "turn/completed" and notification.turn_id is not None:
            thread_id = event.session_id
            turn_id = notification.turn_id
            status = notification.status if notification.status is not None else "unknown"
            error = notification.error or self._pending_errors.pop(turn_id, None)
            if error is not None and event.error_message is None:
                event = replace(event, error_message=error.message, error_info=error.info)
            self.jobs.completed(
                thread_id,
                turn_id,
                status,
                error.message if error else None,
                error.info if error else None,
            )
            if self.evidence and self.evidence.register(
                thread_id, turn_id, status, notification.capture_text
            ):
                if self.evidence_queue.full():
                    self.evidence.unavailable(thread_id, turn_id)
                else:
                    self.evidence_queue.put_nowait(turn_id)
        self.events.append(event)

    def close(self) -> None:
        """Flush buffered deltas at reader shutdown; failures propagate."""
        self._flush_deltas()

    def start_projector(self, rpc: Rpc, *, capture_text: bool) -> asyncio.Task[None] | None:
        """Start the evidence projection worker when capture is enabled."""
        if self.evidence is None or not capture_text:
            return None
        return asyncio.create_task(project_completed_turns(rpc, self.evidence, self.evidence_queue))

    def _buffer_delta(self, event: Event) -> None:
        """Queue one delta row; commit at the count bound or arm the age timer."""
        self._delta_buffer.append(event)
        if len(self._delta_buffer) >= DELTA_BATCH_MAX:
            self._flush_deltas()
        elif self._delta_flush_handle is None:
            # A timer, not a recv timeout: cancelling __anext__ on the
            # WebSocket iterator risks losing a frame, while a loop timer
            # flushes a partial batch during a mid-turn pause without
            # touching the transport.
            self._delta_flush_handle = asyncio.get_running_loop().call_later(
                DELTA_FLUSH_SECONDS, self._flush_deltas_on_timer
            )

    def _flush_deltas(self) -> None:
        """Commit buffered deltas in arrival order; retain them on failure.

        The buffer is cleared only after the batch commits, so a failed
        flush is retried by the next trigger (count, timer, a non-delta
        notification, or reader shutdown) instead of silently dropping rows.
        """
        if self._delta_flush_handle is not None:
            self._delta_flush_handle.cancel()
            self._delta_flush_handle = None
        if self._delta_buffer:
            self.events.append_many(self._delta_buffer)
            self._delta_buffer = []

    def _flush_deltas_on_timer(self) -> None:
        """Flush from the age timer without killing the loop on DB failure.

        A timer callback has no caller to fail to, so the error is logged
        and the rows stay buffered; the next delta re-arms the timer and
        any non-delta frame or shutdown retries inline, where the failure
        surfaces as a reader failure exactly as a per-frame append did.
        """
        self._delta_flush_handle = None
        try:
            self._flush_deltas()
        except Exception as exc:
            log.warning("supervision.delta_flush_failed error=%s", type(exc).__name__)


async def run_connection(
    ctx,
    cfg: Config,
    events: EventRepository,
    jobs: Jobs,
    connections: ThreadConnections | None = None,
    approvals: ApprovalBroker | None = None,
    evidence: TurnEvidence | None = None,
    *,
    mode: ExecutionMode | None = None,
    selection: ModelSelection | None = None,
    initial_connection: RpcConnection | None = None,
) -> None:
    """Operate an owned thread, reusing the creator connection before the first turn."""
    if (
        mode is not None
        and mode is not ExecutionMode.READ_ONLY
        and mode is not ExecutionMode.NATIVE
    ):
        raise ValueError("Invalid thread execution mode")
    observe_profile = mode is ExecutionMode.NATIVE and cfg.observe_native_permission_profile
    connection = initial_connection or RpcConnection(
        cfg,
        ThreadNotificationSink(events, jobs, evidence),
        approvals,
        permission_provenance=observe_profile,
    )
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
        # The sink bound at connection creation is the authority for
        # notification side effects and owns the evidence queue; a prepared
        # connection without one simply has no projector.
        sink = connection.notifications
        if isinstance(sink, ThreadNotificationSink):
            projector = sink.start_projector(rpc, capture_text=cfg.capture_text)
        if initial_connection is None:
            # Opt-in dedicated thread only; never resume an independently active TUI.
            params = {"threadId": cfg.thread_id, "excludeTurns": True}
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
                if observe_profile:
                    rpc.native_permission_profile = read_permission_profile(resumed)
            else:
                thread = ThreadSnapshot.from_response(resumed)
            if thread.id != cfg.thread_id:
                raise RuntimeProtocolError("Unexpected native thread")
            rpc.busy = thread.busy
        if connections is not None:
            connections.attach(
                cfg.thread_id,
                rpc,
                native_permission_profile=rpc.native_permission_profile
                if observe_profile
                else None,
                permission_provenance_requested=observe_profile,
            )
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
                            if selection.effort is not None:
                                params["effort"] = selection.effort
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
    cfg: Config,
    events: EventRepository,
    jobs: Jobs,
    connections: ThreadConnections | None = None,
    approvals: ApprovalBroker | None = None,
    evidence: TurnEvidence | None = None,
    state: SupervisionState | None = None,
) -> None:
    """Start the Bee-ASGI managed service for one configured thread."""
    status.started(None)
    await supervise_connection(
        ctx,
        cfg,
        events,
        jobs,
        connections,
        approvals,
        evidence,
        on_blocked=state.mark_blocked if state is not None else None,
        park_on_blocked=True,
    )


async def supervise_connection(
    ctx,
    cfg: Config,
    events: EventRepository,
    jobs: Jobs,
    connections: ThreadConnections | None = None,
    approvals: ApprovalBroker | None = None,
    evidence: TurnEvidence | None = None,
    *,
    mode: ExecutionMode | None = None,
    selection: ModelSelection | None = None,
    initial_connection: RpcConnection | None = None,
    on_blocked: Callable[[str, str], None] | None = None,
    park_on_blocked: bool = False,
) -> None:
    """Reconnect an owned thread; provisioning and static teams use the same loop."""
    while not ctx.stopping:
        connection, initial_connection = initial_connection, None
        try:
            await run_connection(
                ctx,
                cfg,
                events,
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
            events.append(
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
            events.append(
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


class RuntimeOwners:
    """Own prepared native connections until their supervisor assumes the runtime.

    Boundary: this is not a second composition root. Every authority is
    injected by provision_teams from the application root; the only objects
    constructed here are the per-thread runtime connections this class owns
    until supervision assumes them.
    """

    def __init__(
        self,
        cfg: Config,
        events: EventRepository,
        jobs: Jobs,
        evidence: TurnEvidence,
        provisioning: ThreadProvisioning,
        approvals: ApprovalBroker | None,
    ) -> None:
        """Retain the exact resource authorities used for native allocation."""
        self.cfg, self.events, self.jobs = cfg, events, jobs
        self.evidence, self.provisioning, self.approvals = evidence, provisioning, approvals
        self.runtimes: dict[str, ThreadRuntime] = {}
        # Native thread ids that were allocated server-side but rejected here
        # for already having an owner; see create() for why they are kept.
        self.orphaned_threads: list[str] = []

    async def create(
        self,
        workspace: str,
        selection: ModelSelection | None = None,
        *,
        mode: ExecutionMode = ExecutionMode.READ_ONLY,
    ) -> str:
        """Allocate and retain the creator connection; never replace a current owner."""
        owned = replace(self.cfg, execution_root=workspace)
        connection = RpcConnection(
            owned,
            ThreadNotificationSink(self.events, self.jobs, self.evidence),
            self.approvals if mode is ExecutionMode.NATIVE else None,
            write_enabled=True,
            permission_provenance=(
                mode is ExecutionMode.NATIVE and owned.observe_native_permission_profile
            ),
        )
        thread_id = await create_workspace_thread(
            owned, selection, mode=mode, connection=connection
        )
        if (
            thread_id in self.runtimes
            or self.provisioning.is_reserved(thread_id)
            or self.provisioning.owns(thread_id)
        ):
            # The thread id is assigned by the native server during
            # allocation, so ownership cannot be checked beforehand. Closing
            # our connection does not delete the server-side thread, so record
            # its id explicitly: without this list the orphan is invisible and
            # can never be reaped or reconciled later.
            self.orphaned_threads.append(thread_id)
            await connection.close()
            raise SessionConflict("Provisioned thread already has an owner")
        self.runtimes[thread_id] = ThreadRuntime(connection)
        return thread_id


async def supervise_bound_thread(
    connection: RpcConnection | None,
    *,
    ctx,
    cfg: Config,
    events: EventRepository,
    jobs: Jobs,
    connections: ThreadConnections,
    evidence: TurnEvidence,
    binding: RuntimeBinding,
    provisioning: ThreadProvisioning,
    approvals: ApprovalBroker | None,
) -> None:
    """Supervise one explicitly bound runtime using its original creator connection."""
    await supervise_connection(
        ctx,
        cfg,
        events,
        jobs,
        connections,
        approvals if binding.execution_mode is ExecutionMode.NATIVE else None,
        evidence,
        mode=binding.execution_mode,
        selection=binding.selection,
        initial_connection=connection,
        on_blocked=provisioning.mark_recovery_blocked,
    )


async def provision_teams(
    ctx,
    status,
    cfg: Config,
    events: EventRepository,
    jobs: Jobs,
    connections: ThreadConnections,
    evidence: TurnEvidence,
    provisioning: ThreadProvisioning,
    *,
    approvals: ApprovalBroker | None = None,
) -> None:
    """Own one runtime object per thread from creation through supervision."""
    owners = RuntimeOwners(cfg, events, jobs, evidence, provisioning, approvals)
    runtimes = owners.runtimes
    status.started(None)

    try:
        while not ctx.stopping:
            allowed = set()
            for root in provisioning.workspace_roots():
                try:
                    if canonical_root(root) == root:
                        allowed.add(root)
                except WorkspaceError:
                    continue
            await provisioning.advance(
                allowed,
                owners.create,
                create_native=partial(owners.create, mode=ExecutionMode.NATIVE),
            )
            active = {
                thread: root for root in allowed for thread in provisioning.active_threads(root)
            }
            active.update(provisioning.active_sessions(allowed))
            bindings = {}
            for thread in tuple(active):
                try:
                    bindings[thread] = provisioning.binding_for_thread(thread)
                except (
                    ProvisioningConflict,
                    SessionConflict,
                    PolicyAuthorityError,
                    WorkspaceError,
                ):
                    active.pop(thread)
            preparing = provisioning.preparing_threads(allowed)
            for thread_id, runtime in tuple(runtimes.items()):
                if thread_id not in active and thread_id not in preparing:
                    await runtime.close()
                    runtimes.pop(thread_id)
                elif runtime.task is not None and runtime.task.done():
                    # Unexpected task errors must not leave a silently dead runtime.
                    await runtime.task
            for thread_id in active:
                runtime = runtimes.setdefault(thread_id, ThreadRuntime())
                if runtime.task is not None:
                    continue
                binding = bindings[thread_id]
                owned = replace(
                    cfg, thread_id=binding.thread_id, execution_root=binding.workspace_root
                )

                runtime.start(
                    partial(
                        supervise_bound_thread,
                        ctx=ctx,
                        cfg=owned,
                        events=events,
                        jobs=jobs,
                        connections=connections,
                        evidence=evidence,
                        binding=binding,
                        provisioning=provisioning,
                        approvals=approvals,
                    )
                )
            await ctx.wait_or_stop(0.5)
    finally:
        await asyncio.gather(
            *(runtime.close() for runtime in runtimes.values()), return_exceptions=True
        )
