"""Recovery must persist observations only, preserving identity and capture policy."""

import os
import sqlite3
import time
from uuid import uuid4

import pytest

from codex_buddy.domain.events import Event, EventSource
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.outbox import drain_outbox
from codex_buddy.storage.database import Database
from codex_buddy.storage.outbox import INFLIGHT_STALE_SECONDS, persist_event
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
    pending = persist_event(event, inflight=True)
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


@pytest.mark.parametrize("failure", [sqlite3.OperationalError, RuntimeError])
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
