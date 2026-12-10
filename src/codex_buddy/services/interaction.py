"""Own bounded live Stop requests; Jobs remains the only dispatch ledger."""

import asyncio
import logging
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from time import monotonic
from uuid import NAMESPACE_URL, UUID, uuid5, uuid7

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


@dataclass(frozen=True, slots=True, kw_only=True)
class InteractionView:
    """An exact, expiring live request; persisted events alone grant no authority."""

    id: UUID
    session_id: str
    turn_id: str
    expires_at: str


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
        self, jobs: Jobs, events: EventRepository, role_prompts: Mapping[str, str]
    ) -> None:
        """Bind the shared ledger, event repository and role prompts."""
        self.jobs = jobs
        self.events = events
        self.role_prompts = role_prompts
        self.active: dict[UUID, LiveStop] = {}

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
            )
        )

    def observe(self, event: Event | None, status: InteractionStatus) -> None:
        """Record a native Stop with its actual control disposition."""
        if event is not None:
            self.events.append(replace(event, status=status))

    async def wait(
        self, signal: StopSignal, seconds: float, *, observation: Event | None = None
    ) -> StopReply:
        """Claim prequeued work or allow one bounded remote interaction."""
        if signal.already_continued:
            self.observe(observation, InteractionStatus.STOPPED)
            return StopReply()
        # Unambiguous length framing prevents session/turn separator collisions.
        key = uuid5(
            NAMESPACE_URL,
            f"codex-buddy:stop:{len(signal.session_id)}:{signal.session_id}:{signal.turn_id}",
        )
        if key in self.active or self.events.contains(str(key)):
            self.observe(observation, InteractionStatus.DUPLICATE)
            return StopReply()
        reply = self.claim(signal)
        if reply.disposition is StopDisposition.CONTINUE:
            self.observe(observation, InteractionStatus.CLAIMED)
            return reply
        if (
            not seconds
            or len(self.active) >= 32
            or not self.jobs.hook_available(signal.session_id, signal.turn_id)
        ):
            self.observe(observation, InteractionStatus.STOPPED)
            return StopReply()
        view = InteractionView(
            id=key,
            session_id=signal.session_id,
            turn_id=signal.turn_id,
            expires_at=(datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(),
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
            self.observe(observation, InteractionStatus.WAITING)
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
        item = self.active.get(command.id)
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
