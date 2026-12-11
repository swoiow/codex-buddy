"""Recovery must persist observations only, preserving identity and capture policy."""

import asyncio
import os
import threading
import time
from uuid import uuid4

import pytest

from codex_buddy.domain.events import Event, EventSource
from codex_buddy.services import outbox as outbox_service
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.outbox import drain_outbox, drain_outbox_async
from codex_buddy.storage.database import Database
from codex_buddy.storage.errors import StorageError
from codex_buddy.storage.outbox import INFLIGHT_STALE_SECONDS, pending_events, persist_event
from codex_buddy.wire import encode


def test_drain_failed_stop_is_observation_only(tmp_path):
    event = Event(
        id=uuid4(),
        source=EventSource.HOOK,
        kind="Stop",
        session_id="cli",
        turn_id="turn",
        at="2026-01-01T00:00:00+00:00",
        prompt="private",
        stop_hook_active=False,
    )
    path = tmp_path / (str(event.id) + ".json")
    path.write_text(encode(event), encoding="utf-8")
    store = Database(":memory:")
    try:
        assert drain_outbox(tmp_path, store.events, False) == 1
        assert not path.exists()
        (record,) = store.events.read_records()
        assert record.event.id == event.id
        assert record.event.prompt is None
        assert not Jobs(store).list()
        path.write_text(encode(event), encoding="utf-8")
        drain_outbox(tmp_path, store.events, False)
        assert len(store.events.read_records()) == 1
    finally:
        store.close()


def test_live_control_observation_is_not_replayed_until_abandoned(tmp_path, monkeypatch):
    monkeypatch.setenv("BUDDY_OUTBOX", str(tmp_path))
    event = Event(
        id=uuid4(),
        source=EventSource.HOOK,
        kind="Stop",
        session_id="cli",
        turn_id="turn",
        at="2026-01-01T00:00:00+00:00",
        stop_hook_active=False,
    )
    pending = persist_event(event, tmp_path, inflight=True)
    store = Database(":memory:")
    try:
        assert drain_outbox(tmp_path, store.events, False) == 0
        assert pending.exists()
        old = time.time() - INFLIGHT_STALE_SECONDS - 1
        os.utime(pending, (old, old))
        assert drain_outbox(tmp_path, store.events, False) == 1
        assert not pending.exists()
        (record,) = store.events.read_records()
        assert record.event.id == event.id
        assert not Jobs(store).list()
    finally:
        store.close()


def test_undeliverable_event_is_quarantined_and_later_events_drain(tmp_path):
    bad = Event(
        id=uuid4(),
        source=EventSource.HOOK,
        kind="SessionStart",
        session_id="bad-session",
        at="2026-01-01T00:00:00+00:00",
    )
    good = Event(
        id=uuid4(),
        source=EventSource.HOOK,
        kind="SessionStart",
        session_id="good-session",
        at="2026-01-01T00:00:00+00:00",
    )
    # Time-ordered names: the failing event sorts first on every scan.
    bad_path = tmp_path / "00000000-0000-7000-8000-000000000001.json"
    good_path = tmp_path / "00000000-0000-7000-8000-000000000002.json"
    bad_path.write_text(encode(bad), encoding="utf-8")
    good_path.write_text(encode(good), encoding="utf-8")
    store = Database(":memory:")
    try:
        store.db.execute("""
            CREATE TRIGGER fail_bad BEFORE INSERT ON events
            WHEN json_extract(NEW.body, '$.session_id') = 'bad-session'
            BEGIN SELECT RAISE(ABORT, 'append unavailable'); END;
        """)
        assert drain_outbox(tmp_path, store.events, False) == 1
        assert not bad_path.exists()
        assert bad_path.with_suffix(".invalid").exists()
        assert not good_path.exists()
        (record,) = store.events.read_records()
        assert record.event.id == good.id
        # A later scan is not blocked by the quarantined head event.
        assert drain_outbox(tmp_path, store.events, False) == 0
    finally:
        store.close()


@pytest.mark.parametrize("failure", [StorageError, RuntimeError])
def test_unclassified_append_failure_retains_observation_for_recovery(
    tmp_path, monkeypatch, failure
):
    event = Event(
        id=uuid4(),
        source=EventSource.HOOK,
        kind="SessionStart",
        session_id="recoverable",
        at="2026-01-01T00:00:00+00:00",
    )
    path = tmp_path / (str(event.id) + ".json")
    path.write_text(encode(event), encoding="utf-8")
    store = Database(":memory:")
    try:
        with monkeypatch.context() as patch:
            patch.setattr(store.events, "append", FailedAppend(failure))
            assert drain_outbox(tmp_path, store.events, False) == 0
            assert path.exists()
            assert not path.with_suffix(".invalid").exists()
        assert drain_outbox(tmp_path, store.events, False) == 1
        assert not path.exists()
        assert store.events.read_records()[0].event.id == event.id
    finally:
        store.close()


class FailedAppend:
    def __init__(self, failure: type[Exception]) -> None:
        self.failure = failure

    def __call__(self, event: Event) -> None:
        raise self.failure("simulated persistence failure")


def write_observation(path, session_id):
    event = Event(
        id=uuid4(),
        source=EventSource.HOOK,
        kind="SessionStart",
        session_id=session_id,
        at="2026-01-01T00:00:00+00:00",
    )
    path.write_text(encode(event), encoding="utf-8")
    return event


def test_async_drain_scans_off_loop_yields_and_preserves_order(tmp_path, monkeypatch):
    for index in range(60):
        write_observation(tmp_path / f"{index:04d}.json", f"s{index:02d}")
    scan_threads = []

    def recording_pending_events(path, *, capture_text):
        scan_threads.append(threading.get_ident())
        return pending_events(path, capture_text=capture_text)

    monkeypatch.setattr(outbox_service, "pending_events", recording_pending_events)
    store = Database(":memory:")
    try:

        async def scenario():
            ticks = 0
            draining = True

            async def ticker():
                nonlocal ticks
                while draining:
                    ticks += 1
                    await asyncio.sleep(0)

            task = asyncio.create_task(ticker())
            try:
                delivered = await drain_outbox_async(tmp_path, store.events, False)
            finally:
                draining = False
                await task
            return delivered, ticks

        delivered, ticks = asyncio.run(scenario())
        # One bounded batch, in name order, while other loop work ran and
        # the scan/parse phase stayed off the loop thread.
        assert delivered == 50
        assert ticks > 0
        assert scan_threads and all(
            ident != threading.main_thread().ident for ident in scan_threads
        )
        records = store.events.read_records(limit=100)
        assert [record.event.session_id for record in records] == [
            f"s{index:02d}" for index in range(50)
        ]
        assert asyncio.run(drain_outbox_async(tmp_path, store.events, False)) == 10
        records = store.events.read_records(limit=100)
        assert [record.event.session_id for record in records] == [
            f"s{index:02d}" for index in range(60)
        ]
        assert not list(tmp_path.glob("*.json"))
    finally:
        store.close()


def test_async_drain_quarantines_invalid_and_constraint_failures(tmp_path):
    (tmp_path / "0000.json").write_text("{not json", encoding="utf-8")
    bad_path = tmp_path / "0001.json"
    write_observation(bad_path, "bad-session")
    good_path = tmp_path / "0002.json"
    good = write_observation(good_path, "good-session")
    store = Database(":memory:")
    try:
        store.db.execute("""
            CREATE TRIGGER fail_bad BEFORE INSERT ON events
            WHEN json_extract(NEW.body, '$.session_id') = 'bad-session'
            BEGIN SELECT RAISE(ABORT, 'append unavailable'); END;
        """)
        assert asyncio.run(drain_outbox_async(tmp_path, store.events, False)) == 1
        assert (tmp_path / "0000.invalid").exists()
        assert bad_path.with_suffix(".invalid").exists()
        assert not good_path.exists()
        (record,) = store.events.read_records()
        assert record.event.id == good.id
    finally:
        store.close()


def test_async_drain_retains_observation_on_transient_failure(tmp_path, monkeypatch):
    path = tmp_path / "0000.json"
    event = write_observation(path, "recoverable")
    store = Database(":memory:")
    try:
        with monkeypatch.context() as patch:
            patch.setattr(store.events, "append", FailedAppend(RuntimeError))
            assert asyncio.run(drain_outbox_async(tmp_path, store.events, False)) == 0
            assert path.exists()
            assert not path.with_suffix(".invalid").exists()
        assert asyncio.run(drain_outbox_async(tmp_path, store.events, False)) == 1
        assert not path.exists()
        assert store.events.read_records()[0].event.id == event.id
    finally:
        store.close()
