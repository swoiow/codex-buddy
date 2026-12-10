"""Verify hook outbox delivery and fail-open diagnostics without native steering."""

import os
import time
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cells import json

from codex_buddy.domain.events import Event, EventSource
from codex_buddy.environment import HookEnvironment
from codex_buddy.hooks import reporter, stop
from codex_buddy.hooks.errors import HookDeliveryError
from codex_buddy.storage.outbox import TMP_STALE_SECONDS
from codex_buddy.wire import encode


RAW = {"hook_event_name": "Stop", "session_id": "owned", "turn_id": "turn"}


def test_failed_delivery_is_replayed_with_original_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("BUDDY_OUTBOX", str(tmp_path))
    calls = []

    def send(event, *, token):
        calls.append(event.id)
        if len(calls) == 1:
            raise HookDeliveryError("offline")
        return True

    monkeypatch.setattr(reporter, "send", send)
    with pytest.raises(HookDeliveryError):
        reporter.report(RAW, HookEnvironment.load())
    pending = list(tmp_path.glob("*.json"))
    assert len(pending) == 1
    assert pending[0].stem == str(calls[0])
    reporter.report(RAW, HookEnvironment.load())
    assert calls[0] == calls[2] != calls[1]
    assert not list(tmp_path.glob("*.json"))


def test_corrupt_outbox_does_not_block_later_delivery(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BUDDY_OUTBOX", str(tmp_path))
    bad = tmp_path / "000-invalid.json"
    bad.write_text("not a record", encoding="utf-8")
    monkeypatch.setattr(reporter, "send", lambda event, *, token: True)
    reporter.report(RAW, HookEnvironment.load())
    assert not bad.exists()
    assert bad.with_suffix(".invalid").exists()
    assert not capsys.readouterr().out


def test_unexpected_hook_fault_is_visible_without_payload_or_control(monkeypatch, capsys):
    monkeypatch.setattr(
        reporter.sys, "stdin", SimpleNamespace(buffer=BytesIO(encode(RAW).encode()))
    )

    def broken(raw, environment):
        raise AttributeError("private data")

    monkeypatch.setattr(reporter, "report", broken)
    reporter.main()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "AttributeError" in captured.err and "private data" not in captured.err


def test_one_invocation_replays_a_batch_of_pending_events(tmp_path, monkeypatch):
    monkeypatch.setenv("BUDDY_OUTBOX", str(tmp_path))
    delivered = []
    failing = [True]

    def send(event, *, token):
        if failing[0]:
            raise HookDeliveryError("offline")
        delivered.append(event.id)
        return True

    monkeypatch.setattr(reporter, "send", send)
    for _ in range(3):
        with pytest.raises(HookDeliveryError):
            reporter.report(RAW, HookEnvironment.load())
    assert len(list(tmp_path.glob("*.json"))) == 3
    failing[0] = False
    reporter.report(RAW, HookEnvironment.load())
    # The new event plus all three pending events arrive in one invocation.
    assert len(delivered) == 4
    assert not list(tmp_path.glob("*.json"))


def test_stale_tmp_is_swept_and_fresh_tmp_survives(tmp_path, monkeypatch):
    monkeypatch.setenv("BUDDY_OUTBOX", str(tmp_path))
    stale = tmp_path / "orphaned.tmp"
    stale.write_text("partial", encoding="utf-8")
    old = time.time() - TMP_STALE_SECONDS - 60
    os.utime(stale, (old, old))
    fresh = tmp_path / "in-progress.tmp"
    fresh.write_text("partial", encoding="utf-8")
    monkeypatch.setattr(reporter, "send", lambda event, *, token: True)
    reporter.report(RAW, HookEnvironment.load())
    assert not stale.exists()
    assert fresh.exists()


def test_stop_unexpected_fault_still_emits_allow(monkeypatch, capsys):
    monkeypatch.setenv("BUDDY_STOP_WRITE", "1")
    raw = encode({**RAW, "stop_hook_active": False}).encode()
    monkeypatch.setattr(stop.sys, "stdin", SimpleNamespace(buffer=BytesIO(raw)))

    def broken(*args, **kwargs):
        raise RuntimeError("private data")

    monkeypatch.setattr(stop, "continue_once", broken)
    stop.main()
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {}
    assert "RuntimeError" in captured.err and "private data" not in captured.err


def test_stop_transport_failure_still_emits_allow(monkeypatch, capsys):
    monkeypatch.setenv("BUDDY_STOP_WRITE", "1")
    raw = encode({**RAW, "stop_hook_active": False}).encode()
    monkeypatch.setattr(stop.sys, "stdin", SimpleNamespace(buffer=BytesIO(raw)))

    def offline(*args, **kwargs):
        raise HookDeliveryError("secret")

    monkeypatch.setattr(stop, "continue_once", offline)
    stop.main()
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {}
    assert "secret" not in captured.err


def test_failing_replay_event_does_not_block_later_pending_events(tmp_path, monkeypatch):
    monkeypatch.setenv("BUDDY_OUTBOX", str(tmp_path))

    def stored(name: str, session: str):
        event = Event(
            id=uuid4(),
            source=EventSource.HOOK,
            kind="SessionStart",
            session_id=session,
            at="2026-01-01T00:00:00+00:00",
        )
        path = tmp_path / name
        path.write_text(encode(event), encoding="utf-8")
        return path, event

    failing_path, failing = stored("00000000-0000-7000-8000-000000000001.json", "failing-session")
    later_path, later = stored("00000000-0000-7000-8000-000000000002.json", "later-session")
    delivered = []

    def send(event, *, token):
        if event.id == failing.id:
            raise HookDeliveryError("offline for this event")
        delivered.append(event.id)
        return True

    monkeypatch.setattr(reporter, "send", send)
    with pytest.raises(HookDeliveryError):
        reporter.report(RAW, HookEnvironment.load())
    # The later pending event was delivered in the same invocation; only
    # the failing file remains for a future replay.
    assert later.id in delivered
    assert not later_path.exists()
    assert failing_path.exists()
    assert not list(tmp_path.glob("*.json"))[0].stem == str(later.id)
