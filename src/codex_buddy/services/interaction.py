"""Own bounded live Stop requests; Jobs remains the only dispatch ledger."""

import asyncio
import hashlib
import logging
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from time import monotonic
from uuid import UUID, uuid7

from codex_buddy.domain.errors import JobConflict
from codex_buddy.domain.events import Event, EventSource
from codex_buddy.domain.interaction import (
    InteractionAction,
    InteractionDecision,
    InteractionEvent,
    InteractionStatus,
)
from codex_buddy.domain.jobs import JobRequest, JobTransport
from codex_buddy.domain.stop import StopDisposition, StopReply, StopSignal
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.stop import decide_continuation
from codex_buddy.storage.events import EventRepository


log = logging.getLogger(__name__)

MAX_ACTIVE_WINDOWS = 32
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


@dataclass(slots=True)
class LiveStop:
    """One process-local native request and its single decision."""

    view: InteractionView
    signal: StopSignal
    deadline: float
    result: asyncio.Future[StopReply]


class StopInteractions:
    """Coordinate a bounded wait without holding a database transaction."""

    def __init__(
        self,
        jobs: Jobs,
        events: EventRepository,
        role_prompts: Mapping[str, str],
    ) -> None:
        """Bind the shared ledger, event repository and role prompts."""
        self.jobs = jobs
        self.events = events
        self.role_prompts = role_prompts
        # Keyed by exact (session, turn); at most one window per session.
        self.active: dict[tuple[str, str], LiveStop] = {}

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
        return decide_continuation(signal, self.jobs, managed=False, role_prompts=self.role_prompts)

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
                # Existing prequeue clients can still submit through the Jobs API.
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
                await asyncio.wait((item.result,), timeout=min(0.25, remaining))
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
            except sqlite3.Error as exc:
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
            raise JobConflict("Interaction is no longer active")
        if command.action is InteractionAction.STOP:
            item.result.set_result(StopReply())
            return
        # Prefer already authorized ready work over a competing mobile decision.
        existing = self.claim(item.signal)
        if existing.disposition is StopDisposition.CONTINUE:
            item.result.set_result(existing)
            raise JobConflict("A queued continuation already won this interaction")
        job = JobRequest(
            id=uuid7(),
            session=item.signal.session_id,
            transport=JobTransport.HOOK,
            after_turn=item.signal.turn_id,
            prompt=command.prompt,
        )
        with self.jobs.transaction(immediate=True):
            self.jobs.enqueue(job, commit=False)
            reply = self.claim(item.signal)
            if reply.disposition is StopDisposition.ALLOW:
                # Roll back the submission as well as its failed claim.
                raise JobConflict("Continuation is blocked by the job ledger")
        item.result.set_result(reply)
