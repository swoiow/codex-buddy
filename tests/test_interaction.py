"""Exercise real ledger claims and bounded process-local Stop authority."""

import asyncio
import sqlite3
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from codex_buddy.domain.errors import JobConflict
from codex_buddy.domain.events import Event, EventSource
from codex_buddy.domain.interaction import (
    InteractionAction,
    InteractionDecision,
    InteractionEvent,
    InteractionStatus,
)
from codex_buddy.domain.jobs import JobRequest, JobState, JobTransport
from codex_buddy.domain.push import notice_for
from codex_buddy.domain.roles import DEFAULT_ROLE_PROMPTS
from codex_buddy.domain.stop import StopDisposition, StopSignal
from codex_buddy.services.interaction import LiveStop, StopInteractions
from codex_buddy.services.jobs import Jobs
from codex_buddy.storage.database import Database


def test_remote_decision_claims_once_and_closes():
    asyncio.run(run_remote_decision())


async def run_remote_decision():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        signal = StopSignal(session_id="cli", turn_id="turn", already_continued=False)
        waiting = asyncio.create_task(service.wait(signal, 2))
        await asyncio.sleep(0)
        (window,) = service.pending()
        assert (await service.wait(signal, 2)).disposition is StopDisposition.ALLOW
        command = InteractionDecision(
            id=window.id, action=InteractionAction.CONTINUE, prompt="Run the tests"
        )
        service.decide(command)
        with pytest.raises(JobConflict):
            service.decide(command)
        reply = await waiting
        assert reply.disposition is StopDisposition.CONTINUE
        assert "Run the tests" in reply.reason
        (row,) = jobs.list()
        assert row["state"] == "uncertain"
        assert row["after_turn"] == signal.turn_id
        assert not service.pending()
        assert (await service.wait(signal, 2)).disposition is StopDisposition.ALLOW
    finally:
        store.close()


def test_allow_stop_never_creates_job():
    asyncio.run(run_allow_stop())


async def run_allow_stop():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        signal = StopSignal(session_id="cli", turn_id="turn", already_continued=False)
        waiting = asyncio.create_task(service.wait(signal, 2))
        await asyncio.sleep(0)
        (window,) = service.pending()
        service.decide(InteractionDecision(id=window.id, action=InteractionAction.STOP))
        assert (await waiting).disposition is StopDisposition.ALLOW
        assert not jobs.list()
        assert not service.pending()
    finally:
        store.close()


def test_expired_window_cannot_dispatch():
    asyncio.run(run_expired())


async def run_expired():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        signal = StopSignal(session_id="cli", turn_id="turn", already_continued=False)
        waiting = asyncio.create_task(service.wait(signal, 0.05))
        await asyncio.sleep(0)
        (window,) = service.pending()
        assert (await waiting).disposition is StopDisposition.ALLOW
        with pytest.raises(JobConflict):
            service.decide(
                InteractionDecision(
                    id=window.id, action=InteractionAction.CONTINUE, prompt="Late instruction"
                )
            )
        assert not jobs.list()
    finally:
        store.close()


def test_uncertain_claim_blocks_new_window_until_explicit_review() -> None:
    asyncio.run(run_sequential_interactions())


async def run_sequential_interactions() -> None:
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        first = StopSignal(session_id="cli", turn_id="first", already_continued=False)
        waiting = asyncio.create_task(service.wait(first, 2))
        await asyncio.sleep(0)
        (window,) = service.pending()
        service.decide(
            InteractionDecision(
                id=window.id, action=InteractionAction.CONTINUE, prompt="Run one step"
            )
        )
        assert (await waiting).disposition is StopDisposition.CONTINUE
        (job,) = jobs.list()
        second = StopSignal(session_id="cli", turn_id="second", already_continued=False)
        observation = Event(
            id=uuid4(),
            source=EventSource.HOOK,
            kind="Stop",
            session_id="cli",
            turn_id="second",
            at=datetime.now(UTC).isoformat(),
        )
        assert (await service.wait(second, 2, observation=observation)).disposition is (
            StopDisposition.ALLOW
        )
        assert not service.pending()
        observed = store.events.read_records()[-1].event
        assert observed.status == InteractionStatus.STOPPED
        assert notice_for(observed, datetime.now(UTC)) is not None
        jobs.review(job["id"], "accepted", "Operator verified native output")
        third = StopSignal(session_id="cli", turn_id="third", already_continued=False)
        waiting = asyncio.create_task(service.wait(third, 2))
        await asyncio.sleep(0)
        (window,) = service.pending()
        service.decide(
            InteractionDecision(
                id=window.id, action=InteractionAction.CONTINUE, prompt="Run next step"
            )
        )
        assert (await waiting).disposition is StopDisposition.CONTINUE
        assert len(jobs.list()) == 2
    finally:
        store.close()


def test_cancelled_wait_revokes_authority() -> None:
    asyncio.run(run_cancelled_wait())


async def run_cancelled_wait() -> None:
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        signal = StopSignal(session_id="cli", turn_id="cancel", already_continued=False)
        waiting = asyncio.create_task(service.wait(signal, 2))
        await asyncio.sleep(0)
        (window,) = service.pending()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert not service.pending()
        with pytest.raises(JobConflict):
            service.decide(
                InteractionDecision(
                    id=window.id, action=InteractionAction.CONTINUE, prompt="Late input"
                )
            )
        assert not jobs.list()
        assert store.events.read_records()[-1].event.status == InteractionStatus.DISCONNECTED
    finally:
        store.close()


def test_prequeued_job_wins_mobile_race_without_extra_job() -> None:
    asyncio.run(run_prequeued_race())


async def run_prequeued_race() -> None:
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        signal = StopSignal(session_id="cli", turn_id="race", already_continued=False)
        waiting = asyncio.create_task(service.wait(signal, 2))
        await asyncio.sleep(0)
        (window,) = service.pending()
        queued = JobRequest(
            id=uuid4(),
            session=signal.session_id,
            after_turn=signal.turn_id,
            transport=JobTransport.HOOK,
            prompt="Previously authorized input",
        )
        jobs.enqueue(queued)
        with pytest.raises(JobConflict):
            service.decide(
                InteractionDecision(
                    id=window.id, action=InteractionAction.CONTINUE, prompt="Competing input"
                )
            )
        reply = await waiting
        assert reply.disposition is StopDisposition.CONTINUE
        assert queued.prompt in reply.reason
        (record,) = jobs.list()
        assert record["id"] == str(queued.id)
        assert record["state"] == JobState.UNCERTAIN
    finally:
        store.close()


class FaultyClose:
    def __init__(self, service: StopInteractions) -> None:
        self.publish = service.publish

    def __call__(self, item: LiveStop, kind: InteractionEvent, status: InteractionStatus) -> None:
        if kind is InteractionEvent.CLOSED:
            raise sqlite3.OperationalError("private fault detail")
        self.publish(item, kind, status)


@pytest.mark.parametrize("cancel", [True, False])
def test_failed_close_audit_does_not_replace_cancellation_or_claim(monkeypatch, caplog, cancel):
    asyncio.run(run_failed_close_audit(monkeypatch, caplog, cancel))


async def run_failed_close_audit(monkeypatch, caplog, cancel: bool) -> None:
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        monkeypatch.setattr(service, "publish", FaultyClose(service))
        signal = StopSignal(session_id="cli", turn_id="fault", already_continued=False)
        waiting = asyncio.create_task(service.wait(signal, 2))
        await asyncio.sleep(0)
        (window,) = service.pending()
        if cancel:
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            assert not jobs.list()
        else:
            service.decide(
                InteractionDecision(
                    id=window.id, action=InteractionAction.CONTINUE, prompt="Authorized"
                )
            )
            assert (await waiting).disposition is StopDisposition.CONTINUE
            (record,) = jobs.list()
            assert record["state"] == JobState.UNCERTAIN
        assert not service.pending()
        assert caplog.records
        assert "private fault detail" not in caplog.text
    finally:
        store.close()


def test_open_audit_failure_is_not_reported_as_expiration() -> None:
    asyncio.run(run_open_failure())


async def run_open_failure() -> None:
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        # Abort the opening INSERT, not the terminal audit write.
        store.db.execute("""
            CREATE TRIGGER fail_open BEFORE INSERT ON events
            WHEN json_extract(NEW.body, '$.kind') = 'interaction.opened'
            BEGIN SELECT RAISE(ABORT, 'opening audit unavailable'); END;
        """)
        signal = StopSignal(session_id="cli", turn_id="open-fault", already_continued=False)
        with pytest.raises(sqlite3.IntegrityError):
            await service.wait(signal, 2)
        assert not service.pending()
        assert not jobs.list()
        (record,) = store.events.read_records()
        assert record.event.kind == InteractionEvent.CLOSED
        assert record.event.status == InteractionStatus.FAILED
    finally:
        store.close()
