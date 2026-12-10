"""Recovery must persist observations only, preserving identity and capture policy."""

from uuid import uuid4

from codex_buddy.domain.events import Event, EventSource
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.outbox import drain_outbox
from codex_buddy.storage.database import Database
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
}
