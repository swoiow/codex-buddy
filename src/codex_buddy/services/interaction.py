"""Own bounded live Stop requests; Jobs remains the only dispatch ledger."""

import asyncio
import hashlib
import logging
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from time import monotonic
from uuid import UUID, uuid7

from codex_buddy.domain.composition import CompletionPolicy
from codex_buddy.domain.events import Event, EventSource
from codex_buddy.domain.interaction import (
    DEFAULT_CONTINUATION_PROMPT,
    InteractionAction,
    InteractionConflict,
    InteractionDecision,
    InteractionEvent,
    InteractionSource,
    InteractionStatus,
)
from codex_buddy.domain.jobs import JobKind, JobRecord, JobRequest, JobState, JobTransport
from codex_buddy.domain.stop import (
    MAX_CONTINUATION_CHAIN,
    StopDisposition,
    StopReply,
    StopSignal,
)
from codex_buddy.services.events import EventLedger
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.services.stop import decide_continuation
from codex_buddy.storage.errors import StorageError
from codex_buddy.storage.events import EventRepository


log = logging.getLogger(__name__)

MAX_ACTIVE_WINDOWS = 32
# Enqueue wakes the exact window immediately; this fallback only bounds
# ledger changes that arrive without an enqueue on this Jobs instance
# (due time reached, dependency accepted, session freed, another writer).
# It replaces the former 0.25s claim poll: at the 32-window cap that was
# ~128 BEGIN IMMEDIATE write transactions per second on the event loop.
FALLBACK_POLL_SECONDS = 5.0
# Caller timestamps outside this band are forged, replayed or clock-broken;
# the window fails closed and native Stop is simply allowed.
MAX_OBSERVATION_AGE_SECONDS = 300
MAX_OBSERVATION_FUTURE_SECONDS = 60


@dataclass(frozen=True, slots=True, kw_only=True)
class InteractionView:
    """An exact, expiring live request; persisted events alone grant no authority.

    ``observation_id`` and ``context_digest`` bind the window to the exact
    Stop observation it was opened for, so the context an operator reads is
    the context the decision answers — never a later or planted Stop event.
    """

    id: UUID
    session_id: str
    turn_id: str
    expires_at: str
    observation_id: UUID
    context_digest: str
    # Which dispatch path completed the turn, and the continuation
    # chain depth of the job that ran it (ADR-0008).
    source: InteractionSource = InteractionSource.HOOK
    chain: int = 0


@dataclass(slots=True)
class LiveStop:
    """One process-local native request and its single decision."""

    view: InteractionView
    signal: StopSignal
    deadline: float
    result: asyncio.Future[StopReply]
    # App-server windows only: the completed job a Continue extends.
    parent: JobRecord | None = None
    # Fresh per wait iteration; set by the enqueue listener so the waiter
    # re-claims at once instead of polling the ledger.
    wake: asyncio.Future[None] | None = None


class StopInteractions:
    """Coordinate a bounded wait without holding a database transaction."""

    def __init__(
        self,
        jobs: Jobs,
        events: EventRepository,
        role_prompts: Mapping[str, str],
        *,
        fallback_poll_seconds: float = FALLBACK_POLL_SECONDS,
        stop_wait_seconds: int = 0,
    ) -> None:
        """Bind the shared ledger, event repository and role prompts.

        ``stop_wait_seconds`` is the one continuation-window budget for
        both transports (ADR-0008): native Stop waits are capped by it
        at ingress, App Server windows open for exactly it. Zero
        disables both live windows; prequeued claims still run.
        """
        self.jobs = jobs
        self.events = events
        self.role_prompts = role_prompts
        self.fallback_poll_seconds = fallback_poll_seconds
        self.stop_wait_seconds = stop_wait_seconds
        self.tasks: set[asyncio.Task[None]] = set()
        # Keyed by exact (session, turn); at most one window per session.
        self.active: dict[tuple[str, str], LiveStop] = {}
        jobs.on_enqueue(self._wake_for_enqueue)

    def _wake_for_enqueue(self, request: JobRequest) -> None:
        """Signal the exact waiting window; the waiter re-claims from the ledger.

        Signal only: this may run inside the enqueuer's transaction, and
        the claim itself stays the single decide-once authority. A job for
        any other session/turn or transport wakes nobody.
        """
        if request.transport is not JobTransport.HOOK or request.after_turn is None:
            return
        item = self.active.get((request.session, request.after_turn))
        if item is not None and item.wake is not None and not item.wake.done():
            item.wake.set_result(None)

    def pending(self) -> tuple[InteractionView, ...]:
        """Project only currently actionable windows."""
        now = monotonic()
        return tuple(
            item.view
            for item in self.active.values()
            if not item.result.done() and item.deadline > now
        )

    def claim(self, signal: StopSignal) -> StopReply:
        """Reuse the native exact-predecessor durable claim."""
        return decide_continuation(signal, self.jobs, role_prompts=self.role_prompts)

    def publish(self, item: LiveStop, kind: InteractionEvent, status: InteractionStatus) -> None:
        """Persist metadata-only interaction events on the existing WS cursor."""
        self.events.append(
            Event(
                id=item.view.id if kind is InteractionEvent.OPENED else uuid7(),
                source=EventSource.BUDDY,
                kind=kind,
                session_id=item.view.session_id,
                turn_id=item.view.turn_id,
                at=datetime.now(UTC).isoformat(),
                item_id=str(item.view.id),
                expires_at=item.view.expires_at,
                status=status,
                observation_id=item.view.observation_id,
                context_digest=item.view.context_digest,
            )
        )

    def observe(self, event: Event | None, status: InteractionStatus) -> None:
        """Record a native Stop with its actual control disposition."""
        if event is not None:
            self.events.append(replace(event, status=status))

    def fresh_observation(self, signal: StopSignal, observation: Event | None) -> Event | None:
        """Return the observation only if it can bind a window to this Stop.

        Fail closed: the event must be the exact hook Stop for this
        session/turn, not already-continued, and carry a caller timestamp
        inside the freshness band. Missing, naive or unparseable timestamps
        never open a window.
        """
        if (
            observation is None
            or observation.source is not EventSource.HOOK
            or observation.kind != "Stop"
            or observation.session_id != signal.session_id
            or observation.turn_id != signal.turn_id
            or observation.stop_hook_active
        ):
            return None
        try:
            at = datetime.fromisoformat(observation.at)
        except (ValueError, TypeError):
            return None
        if at.tzinfo is None:
            return None
        age = (datetime.now(UTC) - at).total_seconds()
        if age > MAX_OBSERVATION_AGE_SECONDS or age < -MAX_OBSERVATION_FUTURE_SECONDS:
            return None
        return observation

    async def wait(
        self,
        signal: StopSignal,
        seconds: float,
        *,
        observation: Event | None = None,
    ) -> StopReply:
        """Claim prequeued work or allow one bounded remote interaction."""
        if signal.already_continued:
            self.observe(observation, InteractionStatus.STOPPED)
            return StopReply()
        # Claim first: no duplicate/cap/evidence rejection below may skip
        # already-queued exact-predecessor work.
        reply = self.claim(signal)
        if reply.disposition is StopDisposition.CONTINUE:
            self.observe(observation, InteractionStatus.CLAIMED)
            return reply
        key = (signal.session_id, signal.turn_id)
        if key in self.active or self.events.has_opened_interaction(*key):
            self.observe(observation, InteractionStatus.DUPLICATE)
            return StopReply()
        bound = self.fresh_observation(signal, observation) if seconds else None
        if (
            bound is None
            or not self.events.has_prior_hook_evidence(signal.session_id)
            or not self.jobs.hook_available(signal.session_id, signal.turn_id)
        ):
            self.observe(observation, InteractionStatus.STOPPED)
            return StopReply()
        if any(session == signal.session_id for session, _turn in self.active):
            log.warning(
                "interaction.session_window_rejected active=%d limit=%d",
                len(self.active),
                MAX_ACTIVE_WINDOWS,
            )
            self.observe(observation, InteractionStatus.STOPPED)
            return StopReply()
        if len(self.active) >= MAX_ACTIVE_WINDOWS:
            # Counts only: session ids are operator data and forged waits
            # must not be able to write them into the log at volume.
            log.warning(
                "interaction.cap_rejected active=%d limit=%d",
                len(self.active),
                MAX_ACTIVE_WINDOWS,
            )
            self.observe(observation, InteractionStatus.STOPPED)
            return StopReply()
        # The repository is idempotent by ID, not by payload. Bind only to
        # the actual committed observation; an ID collision must not grant
        # a live window or expose another observation's context.
        expected = replace(bound, status=InteractionStatus.WAITING)
        stored = self.events.append(expected).event
        if stored != expected:
            log.warning("interaction.observation_conflict")
            return StopReply()
        view = InteractionView(
            # Random identity: a derivable id could be pre-poisoned through
            # hook ingress before the real Stop arrives.
            id=uuid7(),
            session_id=signal.session_id,
            turn_id=signal.turn_id,
            expires_at=(datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(),
            observation_id=stored.id,
            context_digest=hashlib.sha256(
                (stored.last_assistant_message or "").encode("utf-8")
            ).hexdigest(),
        )
        item = LiveStop(
            view=view,
            signal=signal,
            deadline=monotonic() + seconds,
            result=asyncio.get_running_loop().create_future(),
        )
        self.active[key] = item
        status = InteractionStatus.EXPIRED
        try:
            self.publish(item, InteractionEvent.OPENED, InteractionStatus.WAITING)
            while (remaining := item.deadline - monotonic()) > 0:
                # Existing prequeue clients can still submit through the Jobs API;
                # their enqueue wakes this window via _wake_for_enqueue.
                if item.result.done():
                    reply = item.result.result()
                    status = (
                        InteractionStatus.CLAIMED
                        if reply.disposition is StopDisposition.CONTINUE
                        else InteractionStatus.STOPPED
                    )
                    return reply
                reply = self.claim(signal)
                if reply.disposition is StopDisposition.CONTINUE:
                    status = InteractionStatus.CLAIMED
                    return reply
                # No await between the claim and arming the wake, so an
                # enqueue cannot slip between them: it either committed
                # before the claim (and was seen) or signals this future.
                item.wake = asyncio.get_running_loop().create_future()
                # FIRST_COMPLETED: either a decision or an enqueue wake
                # ends the wait; ALL_COMPLETED would sleep through the wake.
                await asyncio.wait(
                    (item.result, item.wake),
                    timeout=min(self.fallback_poll_seconds, remaining),
                    return_when=asyncio.FIRST_COMPLETED,
                )
            if item.result.done():
                reply = item.result.result()
                status = (
                    InteractionStatus.CLAIMED
                    if reply.disposition is StopDisposition.CONTINUE
                    else InteractionStatus.STOPPED
                )
                return reply
            return StopReply()
        except asyncio.CancelledError:
            status = InteractionStatus.DISCONNECTED
            raise
        except Exception:
            # Preserve the original failure and distinguish it from a normal timeout.
            status = InteractionStatus.FAILED
            raise
        finally:
            if self.active.get(key) is item:
                self.active.pop(key, None)
            try:
                self.publish(item, InteractionEvent.CLOSED, status)
            except StorageError as exc:
                # The live authority is revoked regardless of audit persistence.
                # Never mask cancellation or suppress an already durably claimed reply.
                log.error(
                    "interaction.close.audit_failed id=%s outcome=%s error=%s",
                    item.view.id,
                    status,
                    type(exc).__name__,
                )

    def decide(self, command: InteractionDecision) -> None:
        """Resolve the exact live window, never a replayed or expired one."""
        item = next((live for live in self.active.values() if live.view.id == command.id), None)
        if item is None or item.result.done() or item.deadline <= monotonic():
            raise InteractionConflict("Interaction is no longer active")
        if command.action is InteractionAction.STOP:
            item.result.set_result(StopReply())
            return
        prompt = command.prompt or DEFAULT_CONTINUATION_PROMPT
        if item.view.source is InteractionSource.APP_SERVER:
            self._decide_app_server(item, prompt)
            return
        # Prefer already authorized ready work over a competing mobile decision.
        existing = self.claim(item.signal)
        if existing.disposition is StopDisposition.CONTINUE:
            item.result.set_result(existing)
            raise InteractionConflict("A queued continuation already won this interaction")
        job = JobRequest(
            id=uuid7(),
            session=item.signal.session_id,
            transport=JobTransport.HOOK,
            after_turn=item.signal.turn_id,
            prompt=prompt,
        )
        with self.jobs.transaction(immediate=True):
            self.jobs.enqueue(job, commit=False)
            reply = self.claim(item.signal)
            if reply.disposition is StopDisposition.ALLOW:
                # Roll back the submission as well as its failed claim.
                raise InteractionConflict("Continuation is blocked by the job ledger")
        item.result.set_result(reply)

    def _decide_app_server(self, item: LiveStop, prompt: str) -> None:
        """Enqueue the continuation as a normal ledger job on the thread.

        The job inherits role, completion policy and model/effort
        selection from the completed parent, and records lineage
        (continuation_of/chain) for audit. It is deliberately not a
        dependency of the parent: dependency gating waits for review
        acceptance, while this dispatch is authorized by the operator
        decision itself. Supervision claims it through the ordinary
        App Server path once the thread is idle.
        """
        parent = item.parent
        if parent is None:  # pragma: no cover - construction invariant
            raise InteractionConflict("Interaction is no longer active")
        policy = parent.completion_policy
        if policy is CompletionPolicy.RUNTIME_COMPLETED and parent.role != "operator":
            policy = CompletionPolicy.MANUAL
        job = JobRequest(
            id=uuid7(),
            session=parent.session,
            transport=JobTransport.APP_SERVER,
            role=parent.role,
            prompt=prompt,
            completion_policy=policy,
            selection=parent.selection,
            continuation_of=parent.id,
            continuation_chain=parent.continuation_chain + 1,
        )
        self.jobs.enqueue(job)
        item.result.set_result(StopReply(disposition=StopDisposition.CONTINUE, reason=prompt))

    def schedule_app_server(self, event: Event) -> None:
        """Open a continuation window for one completed App Server turn.

        Called synchronously from the notification sink; the wait itself
        runs as a tracked task so the transport reader never blocks on
        an operator decision. A disabled window budget is a no-op.
        """
        if not self.stop_wait_seconds or event.turn_id is None:
            return
        task = asyncio.get_running_loop().create_task(self._run_app_server(event))
        self.tasks.add(task)
        task.add_done_callback(self._window_done)

    def _window_done(self, task: asyncio.Task[None]) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error(
                "interaction.app_server_window_failed error=%s",
                type(task.exception()).__name__,
            )

    async def close(self) -> None:
        """Cancel live App Server window waits at lifespan shutdown."""
        for task in tuple(self.tasks):
            task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)

    async def _run_app_server(self, event: Event) -> None:
        await self.wait_app_server(event, self.stop_wait_seconds)

    async def wait_app_server(self, event: Event, seconds: float) -> bool:
        """Hold one bounded window after a Buddy-dispatched turn completes.

        Eligibility is fail-closed and mirrors the native gates where
        they translate: one window per exact (session, turn) across both
        transports (durable opened-event check included), one per
        session, bounded overall. Only a standalone task job that
        completed into acceptance opens a window: failed, interrupted,
        uncertain and manual-review (verifying) turns already have
        their operator surface, workflow steps are dependency-gated,
        and internal planner/summary jobs are not operator work. Work
        already queued for the session wins without a window.
        Returns whether a live window was opened.
        """
        session_id, turn_id = event.session_id, event.turn_id
        if not seconds or turn_id is None:
            return False
        key = (session_id, turn_id)
        if key in self.active or self.events.has_opened_interaction(*key):
            return False
        parent = self.jobs.job_for_turn(session_id, turn_id)
        if (
            parent is None
            or parent.transport is not JobTransport.APP_SERVER
            or parent.kind is not JobKind.TASK
            or parent.workflow is not None
            or parent.state is not JobState.ACCEPTED
        ):
            return False
        if self.jobs.has_queued(session_id, JobTransport.APP_SERVER):
            return False
        if any(session == session_id for session, _turn in self.active):
            log.warning("interaction.session_window_rejected active=%d", len(self.active))
            return False
        if len(self.active) >= MAX_ACTIVE_WINDOWS:
            log.warning(
                "interaction.cap_rejected active=%d limit=%d",
                len(self.active),
                MAX_ACTIVE_WINDOWS,
            )
            return False
        view = InteractionView(
            id=uuid7(),
            session_id=session_id,
            turn_id=turn_id,
            expires_at=(datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(),
            observation_id=event.id,
            context_digest=hashlib.sha256(
                f"{session_id}:{turn_id}:{parent.id}".encode()
            ).hexdigest(),
            source=InteractionSource.APP_SERVER,
            chain=parent.continuation_chain,
        )
        item = LiveStop(
            view=view,
            signal=StopSignal(session_id=session_id, turn_id=turn_id, already_continued=False),
            deadline=monotonic() + seconds,
            result=asyncio.get_running_loop().create_future(),
            parent=parent,
        )
        if parent.continuation_chain >= MAX_CONTINUATION_CHAIN:
            # The chain cap closes the window before it opens; both
            # lifecycle events are recorded so the reason is auditable
            # and the durable one-shot check bars any later reopening.
            log.warning(
                "interaction.chain_capped chain=%d limit=%d",
                parent.continuation_chain,
                MAX_CONTINUATION_CHAIN,
            )
            self.publish(item, InteractionEvent.OPENED, InteractionStatus.WAITING)
            self.publish(item, InteractionEvent.CLOSED, InteractionStatus.CAPPED)
            return False
        self.active[key] = item
        status = InteractionStatus.EXPIRED
        try:
            self.publish(item, InteractionEvent.OPENED, InteractionStatus.WAITING)
            remaining = item.deadline - monotonic()
            if remaining > 0:
                done, _pending = await asyncio.wait((item.result,), timeout=remaining)
                if done:
                    reply = item.result.result()
                    status = (
                        InteractionStatus.CLAIMED
                        if reply.disposition is StopDisposition.CONTINUE
                        else InteractionStatus.STOPPED
                    )
            return True
        except asyncio.CancelledError:
            status = InteractionStatus.DISCONNECTED
            raise
        except Exception:
            status = InteractionStatus.FAILED
            raise
        finally:
            if self.active.get(key) is item:
                self.active.pop(key, None)
            try:
                self.publish(item, InteractionEvent.CLOSED, status)
            except StorageError as exc:
                log.error(
                    "interaction.close.audit_failed id=%s outcome=%s error=%s",
                    item.view.id,
                    status,
                    type(exc).__name__,
                )


@dataclass(frozen=True, slots=True, kw_only=True)
class StopOutcome:
    """How the transport must answer one Stop signal.

    Exactly one shape holds: ``reply`` set (answer now), ``stream_seconds``
    positive (hold the response open for a bounded interaction window), or
    neither (observation recorded, native allow with an empty body).
    """

    reply: StopReply | None
    stream_seconds: int


async def resolve_stop(
    interactions: StopInteractions,
    provisioning: ThreadProvisioning,
    ledger: EventLedger,
    signal: StopSignal,
    event: Event,
    *,
    write_enabled: bool,
    managed_threads: Collection[str],
    requested_wait: int,
    max_wait: int,
    has_caller_timestamp: bool,
) -> StopOutcome:
    """Split one authenticated Stop signal into observe, claim or wait.

    Read-only deployments and managed/provisioned threads are observe-only:
    the observation is recorded and the native Stop is allowed. Other
    sessions claim prequeued work immediately, or hold a bounded window
    when the caller asked to wait and supplied a timestamp to judge
    freshness on; zero wait still claims and records.
    """
    if (
        not write_enabled
        or signal.session_id in managed_threads
        or provisioning.owns(signal.session_id)
    ):
        # @AI: A successful native allow response must not discard its observation.
        ledger.append(event)
        return StopOutcome(reply=None, stream_seconds=0)
    seconds = min(requested_wait, max_wait)
    if not has_caller_timestamp:
        # Freshness is judged on the caller timestamp; a missing one cannot
        # open a window.
        seconds = 0
    if not seconds or signal.already_continued:
        reply = await interactions.wait(signal, 0, observation=event)
        return StopOutcome(reply=reply, stream_seconds=0)
    return StopOutcome(reply=None, stream_seconds=seconds)
