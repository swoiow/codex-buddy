import pytest

from codex_buddy.events import project_hook, validate_hook
from codex_buddy.store import Store
from codex_buddy.wire import project


def test_projection_and_replay():
    event = project_hook(
        {
            "hook_event_name": "Stop",
            "session_id": "s",
            "turn_id": "t",
            "last_assistant_message": "private",
            "transcript_path": "secret",
        }
    )
    assert "last_assistant_message" not in project(event)
    assert "transcript_path" not in project(event)
    store = Store(":memory:")
    try:
        assert store.append(event).seq == store.append(event).seq
        assert len(store.read()) == 1
        assert store.read(1) == []
    finally:
        store.close()


def test_server_enforces_metadata_policy():
    event = project_hook(
        {"hook_event_name": "Stop", "session_id": "s", "last_assistant_message": "secret"}, True
    )
    assert validate_hook(project(event)).last_assistant_message is None
    with pytest.raises(ValueError):
        validate_hook({"source": "hook", "kind": "Stop"})


def test_persisted_event_identity_and_capture_survive_restart(tmp_path):
    event = project_hook(
        {"hook_event_name": "Stop", "session_id": "owned", "stop_hook_active": False}
    )
    path = str(tmp_path / "events.db")
    store = Store(path)
    try:
        committed = store.append(event)
    finally:
        store.close()
    store = Store(path)
    try:
        restored = store.read_records()[0]
        assert restored == committed
        assert restored.event == event
        assert restored.event.stop_hook_active is False
        assert not store.read_records(restored.seq)
        assert store.append(event) == restored
    finally:
        store.close()
