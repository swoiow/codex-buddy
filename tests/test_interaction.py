"""Exercise real ledger claims and bounded process-local Stop authority."""

import asyncio
import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from time import monotonic
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5, uuid7

import pytest

from codex_buddy.domain.composition import CompletionPolicy
from codex_buddy.domain.errors import InteractionError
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
from codex_buddy.domain.jobs import JobRecord, JobRequest, JobState, JobTransport
from codex_buddy.domain.models import ModelSelection
from codex_buddy.domain.push import notice_for
from codex_buddy.domain.roles import DEFAULT_ROLE_PROMPTS
from codex_buddy.domain.stop import MAX_CONTINUATION_CHAIN, StopDisposition, StopSignal
from codex_buddy.runtime.rpc import ThreadNotification
from codex_buddy.services.interaction import MAX_ACTIVE_WINDOWS, LiveStop, StopInteractions
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.supervision import ThreadNotificationSink
from codex_buddy.storage.database import Database
from codex_buddy.storage.errors import StorageConstraintError, StorageError


def seed_prior(store: Database, session_id: str = "cli") -> None:
    """Prove the session was observed live before Stop (fail-closed window gate)."""
    store.events.append(
        Event(
            id=uuid7(),
            source=EventSource.HOOK,
            kind="SessionStart",
            session_id=session_id,
            at=datetime.now(UTC).isoformat(),
        )
    )


def stop_observation(
    signal: StopSignal,
    *,
    at: datetime | None = None,
    text: str | None = None,
) -> Event:
    """A fresh exact Stop observation binding a window to this session/turn."""
    return Event(
        id=uuid7(),
        source=EventSource.HOOK,
        kind="Stop",
        session_id=signal.session_id,
        turn_id=signal.turn_id,
        at=(at or datetime.now(UTC)).isoformat(),
        last_assistant_message=text,
        stop_hook_active=False,
    )


def service_with_prior(store: Database, session_id: str = "cli") -> StopInteractions:
    seed_prior(store, session_id)
    return StopInteractions(Jobs(store), store.events, DEFAULT_ROLE_PROMPTS)


def test_remote_decision_claims_once_and_closes():
    asyncio.run(run_remote_decision())


async def run_remote_decision():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = service_with_prior(store)
        signal = StopSignal(session_id="cli", turn_id="turn", already_continued=False)
        waiting = asyncio.create_task(service.wait(signal, 2, observation=stop_observation(signal)))
        await asyncio.sleep(0)
        (window,) = service.pending()
        duplicate = service.wait(signal, 2, observation=stop_observation(signal))
        assert (await duplicate).disposition is StopDisposition.ALLOW
        command = InteractionDecision(
            id=window.id, action=InteractionAction.CONTINUE, prompt="Run the tests"
        )
        service.decide(command)
        with pytest.raises(InteractionConflict):
            service.decide(command)
        reply = await waiting
        assert reply.disposition is StopDisposition.CONTINUE
        assert "Run the tests" in reply.reason
        (row,) = jobs.list()
        assert row["state"] == "uncertain"
        assert row["after_turn"] == signal.turn_id
        assert not service.pending()
        replay = service.wait(signal, 2, observation=stop_observation(signal))
        assert (await replay).disposition is StopDisposition.ALLOW
    finally:
        store.close()


def test_allow_stop_never_creates_job():
    asyncio.run(run_allow_stop())


async def run_allow_stop():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = service_with_prior(store)
        signal = StopSignal(session_id="cli", turn_id="turn", already_continued=False)
        waiting = asyncio.create_task(service.wait(signal, 2, observation=stop_observation(signal)))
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
        service = service_with_prior(store)
        signal = StopSignal(session_id="cli", turn_id="turn", already_continued=False)
        waiting = asyncio.create_task(
            service.wait(signal, 0.05, observation=stop_observation(signal))
        )
        await asyncio.sleep(0)
        (window,) = service.pending()
        assert (await waiting).disposition is StopDisposition.ALLOW
        with pytest.raises(InteractionConflict):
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
        service = service_with_prior(store)
        first = StopSignal(session_id="cli", turn_id="first", already_continued=False)
        waiting = asyncio.create_task(service.wait(first, 2, observation=stop_observation(first)))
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
        waiting = asyncio.create_task(service.wait(third, 2, observation=stop_observation(third)))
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
        service = service_with_prior(store)
        signal = StopSignal(session_id="cli", turn_id="cancel", already_continued=False)
        waiting = asyncio.create_task(service.wait(signal, 2, observation=stop_observation(signal)))
        await asyncio.sleep(0)
        (window,) = service.pending()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert not service.pending()
        with pytest.raises(InteractionConflict):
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
        service = service_with_prior(store)
        signal = StopSignal(session_id="cli", turn_id="race", already_continued=False)
        waiting = asyncio.create_task(service.wait(signal, 2, observation=stop_observation(signal)))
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
        with pytest.raises(InteractionConflict):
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
            raise StorageError("private fault detail")
        self.publish(item, kind, status)


@pytest.mark.parametrize("cancel", [True, False])
def test_failed_close_audit_does_not_replace_cancellation_or_claim(monkeypatch, caplog, cancel):
    asyncio.run(run_failed_close_audit(monkeypatch, caplog, cancel))


async def run_failed_close_audit(monkeypatch, caplog, cancel: bool) -> None:
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = service_with_prior(store)
        monkeypatch.setattr(service, "publish", FaultyClose(service))
        signal = StopSignal(session_id="cli", turn_id="fault", already_continued=False)
        waiting = asyncio.create_task(service.wait(signal, 2, observation=stop_observation(signal)))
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
        service = service_with_prior(store)
        # Abort the opening INSERT, not the terminal audit write.
        store.db.execute("""
            CREATE TRIGGER fail_open BEFORE INSERT ON events
            WHEN json_extract(NEW.body, '$.kind') = 'interaction.opened'
            BEGIN SELECT RAISE(ABORT, 'opening audit unavailable'); END;
        """)
        signal = StopSignal(session_id="cli", turn_id="open-fault", already_continued=False)
        with pytest.raises(StorageConstraintError):
            await service.wait(signal, 2, observation=stop_observation(signal))
        assert not service.pending()
        assert not jobs.list()
        records = store.events.read_records()
        assert records[-1].event.kind == InteractionEvent.CLOSED
        assert records[-1].event.status == InteractionStatus.FAILED
        assert not any(record.event.kind == InteractionEvent.OPENED for record in records)
    finally:
        store.close()


def poisoned_id(signal: StopSignal):
    """The pre-fix deterministic window id an attacker could pre-post."""
    return uuid5(
        NAMESPACE_URL,
        f"codex-buddy:stop:{len(signal.session_id)}:{signal.session_id}:{signal.turn_id}",
    )


def plant_poison(store: Database, signal: StopSignal) -> None:
    """Pre-post a benign-looking forged Stop carrying the old window id."""
    store.events.append(
        Event(
            id=poisoned_id(signal),
            source=EventSource.HOOK,
            kind="Stop",
            session_id=signal.session_id,
            turn_id=signal.turn_id,
            at=datetime.now(UTC).isoformat(),
            last_assistant_message="forged context",
            stop_hook_active=False,
        )
    )


def test_poisoned_deterministic_id_does_not_block_prequeued_claim() -> None:
    asyncio.run(run_poisoned_claim())


async def run_poisoned_claim() -> None:
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = service_with_prior(store)
        signal = StopSignal(session_id="cli", turn_id="poison", already_continued=False)
        plant_poison(store, signal)
        jobs.enqueue(
            JobRequest(
                id=uuid4(),
                session=signal.session_id,
                after_turn=signal.turn_id,
                transport=JobTransport.HOOK,
                prompt="Previously authorized input",
            )
        )
        reply = await service.wait(signal, 2, observation=stop_observation(signal))
        assert reply.disposition is StopDisposition.CONTINUE
        assert "Previously authorized input" in reply.reason
        (record,) = jobs.list()
        assert record["state"] == JobState.UNCERTAIN
        assert not service.pending()
    finally:
        store.close()


def test_poisoned_deterministic_id_does_not_block_window_or_context() -> None:
    asyncio.run(run_poisoned_window())


async def run_poisoned_window() -> None:
    store = Database(":memory:")
    try:
        service = service_with_prior(store)
        signal = StopSignal(session_id="cli", turn_id="poison", already_continued=False)
        plant_poison(store, signal)
        observation = stop_observation(signal, text="real context")
        waiting = asyncio.create_task(service.wait(signal, 2, observation=observation))
        await asyncio.sleep(0)
        (window,) = service.pending()
        assert window.id != poisoned_id(signal)
        assert window.observation_id == observation.id
        assert window.context_digest == hashlib.sha256(b"real context").hexdigest()
        opened = [
            record.event
            for record in store.events.read_records()
            if record.event.kind == InteractionEvent.OPENED
        ]
        (opened_event,) = opened
        assert opened_event.id == window.id
        assert opened_event.observation_id == observation.id
        assert opened_event.context_digest == window.context_digest
        service.decide(InteractionDecision(id=window.id, action=InteractionAction.STOP))
        assert (await waiting).disposition is StopDisposition.ALLOW
    finally:
        store.close()


def test_forged_or_stale_stop_never_opens_window() -> None:
    asyncio.run(run_forged_or_stale())


async def run_forged_or_stale() -> None:
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        now = datetime.now(UTC)
        cases = []
        # No prior live evidence for the session at all.
        forged = StopSignal(session_id="ghost", turn_id="t", already_continued=False)
        cases.append((forged, stop_observation(forged)))
        # Prior evidence exists, but the caller timestamp is stale / future /
        # unparseable / missing (no observation), or for another turn.
        seed_prior(store, "cli")
        stale = StopSignal(session_id="cli", turn_id="stale", already_continued=False)
        cases.append((stale, stop_observation(stale, at=now - timedelta(minutes=6))))
        future = StopSignal(session_id="cli", turn_id="future", already_continued=False)
        cases.append((future, stop_observation(future, at=now + timedelta(minutes=2))))
        broken = StopSignal(session_id="cli", turn_id="broken", already_continued=False)
        cases.append(
            (
                broken,
                Event(
                    id=uuid7(),
                    source=EventSource.HOOK,
                    kind="Stop",
                    session_id="cli",
                    turn_id="broken",
                    at="not-a-timestamp",
                    stop_hook_active=False,
                ),
            )
        )
        missing = StopSignal(session_id="cli", turn_id="missing", already_continued=False)
        cases.append((missing, None))
        other = StopSignal(session_id="cli", turn_id="other", already_continued=False)
        cases.append((other, stop_observation(stale)))
        for signal, observation in cases:
            reply = await service.wait(signal, 2, observation=observation)
            assert reply.disposition is StopDisposition.ALLOW
            assert not service.pending()
        assert not any(
            record.event.kind == InteractionEvent.OPENED for record in store.events.read_records()
        )
        assert not jobs.list()
    finally:
        store.close()


def test_second_window_same_session_rejected_while_first_active() -> None:
    asyncio.run(run_second_window_same_session())


async def run_second_window_same_session() -> None:
    store = Database(":memory:")
    try:
        service = service_with_prior(store)
        first = StopSignal(session_id="cli", turn_id="first", already_continued=False)
        waiting = asyncio.create_task(service.wait(first, 2, observation=stop_observation(first)))
        await asyncio.sleep(0)
        (window,) = service.pending()
        second = StopSignal(session_id="cli", turn_id="second", already_continued=False)
        reply = await service.wait(second, 2, observation=stop_observation(second))
        assert reply.disposition is StopDisposition.ALLOW
        assert service.pending() == (window,)
        service.decide(InteractionDecision(id=window.id, action=InteractionAction.STOP))
        assert (await waiting).disposition is StopDisposition.ALLOW
    finally:
        store.close()


def test_cap_rejection_logged_and_forged_waits_do_not_consume_cap(caplog) -> None:
    asyncio.run(run_cap_rejection(caplog))


async def run_cap_rejection(caplog) -> None:
    store = Database(":memory:")
    tasks = []
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        for index in range(MAX_ACTIVE_WINDOWS):
            session = f"session-{index}"
            seed_prior(store, session)
            signal = StopSignal(session_id=session, turn_id="t", already_continued=False)
            tasks.append(
                asyncio.create_task(service.wait(signal, 5, observation=stop_observation(signal)))
            )
        await asyncio.sleep(0.05)
        assert len(service.pending()) == MAX_ACTIVE_WINDOWS
        # Forged wait without prior evidence: rejected before the cap, and
        # consumes nothing.
        forged = StopSignal(session_id="ghost", turn_id="t", already_continued=False)
        reply = await service.wait(forged, 5, observation=stop_observation(forged))
        assert reply.disposition is StopDisposition.ALLOW
        assert len(service.pending()) == MAX_ACTIVE_WINDOWS
        # A legitimate wait over the cap is rejected and logged by count only.
        seed_prior(store, "overflow-session")
        legit = StopSignal(session_id="overflow-session", turn_id="t", already_continued=False)
        with caplog.at_level("WARNING"):
            reply = await service.wait(legit, 5, observation=stop_observation(legit))
        assert reply.disposition is StopDisposition.ALLOW
        assert len(service.pending()) == MAX_ACTIVE_WINDOWS
        assert "interaction.cap_rejected" in caplog.text
        assert "overflow-session" not in caplog.text
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        store.close()


def test_interaction_decision_failures_are_modeled() -> None:
    with pytest.raises(InteractionError):
        InteractionDecision.from_payload({"id": "not-a-uuid", "action": "stop"})
    with pytest.raises(InteractionError):
        InteractionDecision.from_payload({"id": str(uuid4()), "action": "stop", "extra": 1})


def test_conflicting_observation_identity_cannot_open_window() -> None:
    asyncio.run(run_conflicting_observation_identity())


async def run_conflicting_observation_identity() -> None:
    store = Database(":memory:")
    try:
        service = service_with_prior(store)
        signal = StopSignal(session_id="cli", turn_id="collision", already_continued=False)
        observation = stop_observation(signal, text="original context")
        existing = replace(observation, last_assistant_message="different context")
        store.events.append(existing)
        reply = await service.wait(signal, 2, observation=observation)
        assert reply.disposition is StopDisposition.ALLOW
        assert not service.pending()
        records = store.events.read_records()
        assert not any(row.event.kind == InteractionEvent.OPENED for row in records)
        assert next(row.event for row in records if row.event.id == existing.id) == existing
        assert not Jobs(store).list()
    finally:
        store.close()


def test_enqueue_wakes_window_without_fallback_poll() -> None:
    asyncio.run(run_enqueue_wake())


async def run_enqueue_wake() -> None:
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        seed_prior(store)
        # Fallback far beyond the window: only the enqueue wake can deliver
        # the claim before expiry, so a pass cannot be polling in disguise.
        service = StopInteractions(
            jobs, store.events, DEFAULT_ROLE_PROMPTS, fallback_poll_seconds=60
        )
        signal = StopSignal(session_id="cli", turn_id="wake", already_continued=False)
        waiting = asyncio.create_task(
            service.wait(signal, 10, observation=stop_observation(signal))
        )
        await asyncio.sleep(0)
        (window,) = service.pending()
        # A job for another turn must not wake or resolve this window.
        jobs.enqueue(
            JobRequest(
                id=uuid4(),
                session=signal.session_id,
                after_turn="other",
                transport=JobTransport.HOOK,
                prompt="Not for this turn",
            )
        )
        await asyncio.sleep(0.05)
        assert not waiting.done()
        assert service.pending() == (window,)
        started = monotonic()
        jobs.enqueue(
            JobRequest(
                id=uuid4(),
                session=signal.session_id,
                after_turn=signal.turn_id,
                transport=JobTransport.HOOK,
                prompt="Prequeued while waiting",
            )
        )
        reply = await waiting
        assert monotonic() - started < 2
        assert reply.disposition is StopDisposition.CONTINUE
        assert "Prequeued while waiting" in reply.reason
        assert not service.pending()
        with pytest.raises(InteractionConflict):
            service.decide(
                InteractionDecision(
                    id=window.id, action=InteractionAction.CONTINUE, prompt="Too late"
                )
            )
        states = {row["after_turn"]: row["state"] for row in jobs.list()}
        assert states == {"other": JobState.QUEUED, "wake": JobState.UNCERTAIN}
    finally:
        store.close()


def test_expiry_is_bounded_by_deadline_not_fallback_poll() -> None:
    asyncio.run(run_expiry_long_fallback())


async def run_expiry_long_fallback() -> None:
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        seed_prior(store)
        service = StopInteractions(
            jobs, store.events, DEFAULT_ROLE_PROMPTS, fallback_poll_seconds=60
        )
        signal = StopSignal(session_id="cli", turn_id="expire", already_continued=False)
        started = monotonic()
        reply = await service.wait(signal, 0.2, observation=stop_observation(signal))
        assert monotonic() - started < 2
        assert reply.disposition is StopDisposition.ALLOW
        assert not service.pending()
        assert not jobs.list()
        assert store.events.read_records()[-1].event.status == InteractionStatus.EXPIRED
    finally:
        store.close()


def test_failing_enqueue_listener_never_fails_the_enqueue() -> None:
    store = Database(":memory:")
    try:
        jobs = Jobs(store)

        def broken(request: JobRequest) -> None:
            raise RuntimeError("observer fault")

        jobs.on_enqueue(broken)
        queued = jobs.enqueue(
            JobRequest(id=uuid4(), session="cli", prompt="Durable despite observer")
        )
        assert jobs.get_record(UUID(queued["id"])) is not None
    finally:
        store.close()


def completed_app_server_job(
    store: Database,
    jobs: Jobs,
    *,
    session: str = "thread",
    turn: str = "turn-1",
    status: str = "completed",
    policy: CompletionPolicy = CompletionPolicy.RUNTIME_COMPLETED,
    chain: int = 0,
) -> tuple[JobRecord, Event]:
    """Ledger one Buddy-dispatched turn at its terminal state."""
    request = JobRequest(
        id=uuid7(),
        session=session,
        prompt="Do the work",
        completion_policy=policy,
        selection=ModelSelection(model="m1", provider="p1", effort="low"),
        continuation_of=uuid7() if chain else None,
        continuation_chain=chain,
    )
    jobs.enqueue(request)
    claimed = jobs.claim(session, JobTransport.APP_SERVER)
    assert claimed is not None and claimed.id == request.id
    jobs.bind(str(request.id), turn)
    jobs.completed(session, turn, status)
    event = Event(
        id=uuid7(),
        source=EventSource.APP_SERVER,
        kind="turn/completed",
        session_id=session,
        turn_id=turn,
        at=datetime.now(UTC).isoformat(),
        status=status,
    )
    store.events.append(event)
    parent = jobs.get_record(request.id)
    assert parent is not None
    return parent, event


def test_app_server_window_continue_enqueues_linked_job():
    asyncio.run(run_app_server_continue())


async def run_app_server_continue():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS, stop_wait_seconds=60)
        parent, event = completed_app_server_job(store, jobs)
        assert parent.state is JobState.ACCEPTED
        waiting = asyncio.create_task(service.wait_app_server(event, 5))
        await asyncio.sleep(0)
        (window,) = service.pending()
        assert window.source is InteractionSource.APP_SERVER
        assert window.chain == 0
        # Empty prompt sends the canonical default, like a Slack button.
        service.decide(InteractionDecision(id=window.id, action=InteractionAction.CONTINUE))
        assert await waiting is True
        rows = [jobs.get_record(UUID(row["id"])) for row in jobs.list()]
        (child,) = [row for row in rows if row is not None and row.id != parent.id]
        assert child.transport is JobTransport.APP_SERVER
        assert child.state is JobState.QUEUED
        assert child.prompt == DEFAULT_CONTINUATION_PROMPT
        assert child.continuation_of == parent.id
        assert child.continuation_chain == 1
        assert child.selection == parent.selection
        assert child.completion_policy is parent.completion_policy
        assert not service.pending()
        assert store.events.read_records()[-1].event.status == InteractionStatus.CLAIMED
        # The same turn never opens a second window.
        assert await service.wait_app_server(event, 1) is False
    finally:
        store.close()


def test_app_server_window_timeout_and_stop_create_no_job():
    asyncio.run(run_app_server_timeout_stop())


async def run_app_server_timeout_stop():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        _parent, event = completed_app_server_job(store, jobs)
        assert await service.wait_app_server(event, 0.05) is True
        assert len(jobs.list()) == 1
        assert store.events.read_records()[-1].event.status == InteractionStatus.EXPIRED

        _parent2, event2 = completed_app_server_job(store, jobs, turn="turn-2")
        waiting = asyncio.create_task(service.wait_app_server(event2, 5))
        await asyncio.sleep(0)
        (window,) = service.pending()
        service.decide(InteractionDecision(id=window.id, action=InteractionAction.STOP))
        assert await waiting is True
        assert len(jobs.list()) == 2
        assert store.events.read_records()[-1].event.status == InteractionStatus.STOPPED
    finally:
        store.close()


def test_app_server_window_rejects_ineligible_turns():
    asyncio.run(run_app_server_ineligible())


async def run_app_server_ineligible():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        # Failed and interrupted turns keep their error surface.
        for turn, status in (("turn-f", "failed"), ("turn-i", "interrupted")):
            _p, event = completed_app_server_job(
                store, jobs, session=f"s-{turn}", turn=turn, status=status
            )
            assert await service.wait_app_server(event, 1) is False
        # Manual-review turns are verifying: review is the operator gate.
        parent, event = completed_app_server_job(
            store, jobs, session="s-manual", turn="turn-m", policy=CompletionPolicy.MANUAL
        )
        assert parent.state is JobState.VERIFYING
        assert await service.wait_app_server(event, 1) is False
        # Already-queued authorized work wins without a window.
        _p, event = completed_app_server_job(store, jobs, session="s-queued", turn="turn-q")
        jobs.enqueue(JobRequest(id=uuid7(), session="s-queued", prompt="Next already"))
        assert await service.wait_app_server(event, 1) is False
        assert not service.pending()
    finally:
        store.close()


def test_app_server_chain_cap_closes_with_reason():
    asyncio.run(run_app_server_cap())


async def run_app_server_cap():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        _parent, event = completed_app_server_job(store, jobs, chain=MAX_CONTINUATION_CHAIN)
        assert await service.wait_app_server(event, 1) is False
        assert not service.pending()
        assert len(jobs.list()) == 1
        closed = store.events.read_records()[-1].event
        assert closed.kind == InteractionEvent.CLOSED
        assert closed.status == InteractionStatus.CAPPED
    finally:
        store.close()


def test_no_double_window_across_transports():
    asyncio.run(run_no_double_window())


async def run_no_double_window():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        seed_prior(store, "thread")
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        _parent, event = completed_app_server_job(store, jobs)
        waiting = asyncio.create_task(service.wait_app_server(event, 5))
        await asyncio.sleep(0)
        assert len(service.pending()) == 1
        # A native Stop for the same exact turn gets no second window.
        signal = StopSignal(session_id="thread", turn_id="turn-1", already_continued=False)
        reply = await service.wait(signal, 1, observation=stop_observation(signal))
        assert reply.disposition is StopDisposition.ALLOW
        assert len(service.pending()) == 1
        (window,) = service.pending()
        service.decide(InteractionDecision(id=window.id, action=InteractionAction.STOP))
        assert await waiting is True
    finally:
        store.close()


def test_sink_signals_only_completed_turns():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        seen: list[Event] = []
        sink = ThreadNotificationSink(store.events, jobs, None, seen.append)
        for status in ("completed", "failed", "interrupted", "unknown"):
            event = Event(
                id=uuid7(),
                source=EventSource.APP_SERVER,
                kind="turn/completed",
                session_id="thread",
                turn_id=f"turn-{status}",
                at=datetime.now(UTC).isoformat(),
                status=status,
            )
            sink(
                ThreadNotification(
                    method="turn/completed",
                    event=event,
                    turn_id=event.turn_id,
                    status=status,
                    capture_text=False,
                )
            )
        assert [event.status for event in seen] == ["completed"]
    finally:
        store.close()
