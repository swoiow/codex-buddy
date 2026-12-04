import pytest

from codex_buddy.events import project_hook, validate_hook
from codex_buddy.store import Store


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
    assert "last_assistant_message" not in event
    assert "transcript_path" not in event
    store = Store(":memory:")
    try:
        assert store.append(event)["seq"] == store.append(event)["seq"]
        assert len(store.read()) == 1
        assert store.read(1) == []
    finally:
        store.close()


def test_server_enforces_metadata_policy():
    event = project_hook(
        {"hook_event_name": "Stop", "session_id": "s", "last_assistant_message": "secret"}, True
    )
    assert "last_assistant_message" not in validate_hook(event)
    with pytest.raises(ValueError):
        validate_hook({"source": "hook", "kind": "Stop"})
