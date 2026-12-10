from uuid import uuid4

import pytest

from codex_buddy.domain.events import EventSource, project_hook, validate_hook
from codex_buddy.storage.database import Database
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
    store = Database(":memory:")
    try:
        assert store.events.append(event).seq == store.events.append(event).seq
        assert len(store.events.read()) == 1
        assert store.events.read(1) == []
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
    store = Database(path)
    try:
        committed = store.events.append(event)
    finally:
        store.close()
    store = Database(path)
    try:
        restored = store.events.read_records()[0]
        assert restored == committed
        assert restored.event == event
        assert restored.event.stop_hook_active is False
        assert not store.events.read_records(restored.seq)
        assert store.events.append(event) == restored
    finally:
        store.close()


from codex_buddy.domain.events import Event


def test_from_record_rejects_unknown_and_missing_fields():
    event = project_hook({"hook_event_name": "Stop", "session_id": "s", "turn_id": "t"})
    record = {key: str(value) for key, value in event.to_dict().items()}
    with pytest.raises(ValueError):
        Event.from_record({**record, "bogus": "x"})
    with pytest.raises(ValueError):
        Event.from_record({key: value for key, value in record.items() if key != "source"})
    with pytest.raises(ValueError):
        Event.from_record({**record, "id": "not-a-uuid"})
    restored = Event.from_record(record)
    assert restored.id == event.id
    assert restored.at == event.at


def test_validate_hook_preserves_original_timestamp():
    event = project_hook({"hook_event_name": "Stop", "session_id": "s", "turn_id": "t"})
    envelope = {key: str(value) for key, value in event.to_dict().items()}
    envelope["at"] = "2001-02-03T04:05:06+00:00"
    validated = validate_hook(envelope)
    assert validated.at == "2001-02-03T04:05:06+00:00"


def test_append_conflict_returns_stored_original():
    store = Database(":memory:")
    try:
        original = Event(
            id=uuid4(),
            source=EventSource.HOOK,
            kind="SessionStart",
            session_id="original",
            at="2026-01-01T00:00:00+00:00",
        )
        impostor = Event(
            id=original.id,
            source=EventSource.HOOK,
            kind="Stop",
            session_id="impostor",
            at="2026-01-01T00:00:01+00:00",
        )
        committed = store.events.append(original)
        # Idempotent by ID, not by payload: the stored row wins verbatim.
        assert store.events.append(impostor) == committed
        (record,) = store.events.read_records()
        assert record.event == original
    finally:
        store.close()


def test_append_many_preserves_order_and_idempotence():
    def observation(session_id):
        return Event(
            id=uuid4(),
            source=EventSource.APP_SERVER,
            kind="item/agentMessage/delta",
            session_id=session_id,
            at="2026-01-01T00:00:00+00:00",
            delta=session_id,
        )

    first, second, third = (observation(name) for name in ("a", "b", "c"))
    store = Database(":memory:")
    try:
        assert store.events.append_many([]) == 0
        assert store.events.append_many([first, second, first]) == 2
        assert store.events.append_many([first, third]) == 1
        records = store.events.read_records()
        assert [record.event.id for record in records] == [first.id, second.id, third.id]
        assert [record.seq for record in records] == sorted(record.seq for record in records)
    finally:
        store.close()
