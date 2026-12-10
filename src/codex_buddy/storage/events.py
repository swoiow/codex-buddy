"""Durable event repository and committed replay cursor."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from sqlite3 import Connection

from cells import json

from codex_buddy.domain.events import Event
from codex_buddy.wire import encode, project


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredEvent:
    """Committed cursor and its restored observation."""

    seq: int
    event: Event

    def to_dict(self) -> dict[str, object]:
        """Retain the existing flat replay projection."""
        return {"seq": self.seq, **self.event.to_dict()}


class EventRepository:
    """Persist observations without owning the database connection."""

    def __init__(
        self,
        db: Connection,
        transaction: Callable[[], AbstractContextManager[None]],
    ) -> None:
        """Bind the shared connection; schema is owned by Database.initialize()."""
        self.db = db
        self.transaction = transaction

    def append(self, event: Event) -> StoredEvent:
        """Commit an event idempotently and return its assigned sequence."""
        body = encode(event)
        with self.transaction():
            self.db.execute(
                "INSERT OR IGNORE INTO events(id,session,body) VALUES(?,?,?)",
                (str(event.id), event.session_id, body),
            )
            row = self.db.execute(
                "SELECT seq,body FROM events WHERE id=?", (str(event.id),)
            ).fetchone()
        return StoredEvent(seq=row["seq"], event=Event.from_record(json.loads(row["body"])))

    def latest_sequence(self) -> int:
        """Return the current committed cursor without replaying historical events."""
        return self.db.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]

    def contains(self, event_id: str) -> bool:
        """Check whether a durable observation already exists."""
        return (
            self.db.execute("SELECT 1 FROM events WHERE id=?", (event_id,)).fetchone() is not None
        )

    def read_records(self, after: int = 0, limit: int = 200) -> tuple[StoredEvent, ...]:
        """Read a bounded ordered page after a committed cursor."""
        rows = self.db.execute(
            "SELECT seq,body FROM events WHERE seq>? ORDER BY seq LIMIT ?",
            (after, min(max(limit, 1), 500)),
        )
        return tuple(
            StoredEvent(seq=r["seq"], event=Event.from_record(json.loads(r["body"]))) for r in rows
        )

    def read(self, after: int = 0, limit: int = 200) -> list[dict[str, object]]:
        """Project committed observations at the replay boundary."""
        return project(self.read_records(after, limit))
