"""Verify hook outbox delivery and fail-open diagnostics without native steering."""

from io import BytesIO
from types import SimpleNamespace

import pytest
from cells import json

from codex_buddy.domain.errors import HookDeliveryError
from codex_buddy.hooks import reporter, stop
from codex_buddy.wire import encode


RAW = {"hook_event_name": "Stop", "session_id": "owned", "turn_id": "turn"}


def test_failed_delivery_is_replayed_with_original_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("BUDDY_OUTBOX", str(tmp_path))
    calls = []

    def send(event):
        calls.append(event.id)
        if len(calls) == 1:
            raise HookDeliveryError("offline")
        return True

    monkeypatch.setattr(reporter, "send", send)
    with pytest.raises(HookDeliveryError):
        reporter.report(RAW)
    pending = list(tmp_path.glob("*.json"))
    assert len(pending) == 1
    assert pending[0].stem == str(calls[0])
    reporter.report(RAW)
    assert calls[0] == calls[2] != calls[1]
    assert not list(tmp_path.glob("*.json"))


def test_corrupt_outbox_does_not_block_later_delivery(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BUDDY_OUTBOX", str(tmp_path))
    bad = tmp_path / "000-invalid.json"
    bad.write_text("not a record", encoding="utf-8")
    monkeypatch.setattr(reporter, "send", lambda event: True)
    reporter.report(RAW)
    assert not bad.exists()
    assert bad.with_suffix(".invalid").exists()
    assert not capsys.readouterr().out


def test_unexpected_hook_fault_is_visible_without_payload_or_control(monkeypatch, capsys):
    monkeypatch.setattr(
        reporter.sys, "stdin", SimpleNamespace(buffer=BytesIO(encode(RAW).encode()))
    )

    def broken(raw):
        raise AttributeError("private data")

    monkeypatch.setattr(reporter, "report", broken)
    reporter.main()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "AttributeError" in captured.err and "private data" not in captured.err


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
