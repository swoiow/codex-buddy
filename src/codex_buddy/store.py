"""Single-process durable event log. A cursor is a committed sequence."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from cells import json

from dataclasses import dataclass

from .events import Event
from .wire import encode
from .wire import project as project


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredEvent:
    """Committed cursor and its restored observation."""

    seq: int
    event: Event

    def to_dict(self) -> dict[str, object]:
        """Retain the existing flat replay projection."""
        return {"seq": self.seq, **self.event.to_dict()}


class Store:
    """Persist events in SQLite with a committed replay cursor."""

    def __init__(self, path: str) -> None:
        """Open the SQLite connection and initialize the event schema."""
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=1000")
        self.db.execute("""CREATE TABLE IF NOT EXISTS events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
            session TEXT NOT NULL, body TEXT NOT NULL)""")
        self.db.commit()

    @contextmanager
    def transaction(self, *, immediate: bool = False) -> Iterator[None]:
        """Own the atomic write boundary spanning repositories on this connection."""
        with self.db:
            if immediate:
                self.db.execute("BEGIN IMMEDIATE")
            yield

    def close(self) -> None:
        """Release the owned SQLite connection."""
        self.db.close()

    def append(self, event: Event) -> StoredEvent:
        """Commit an event idempotently and return its assigned sequence."""
        body = encode(event)
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO events(id,session,body) VALUES(?,?,?)",
                (str(event.id), event.session_id, body),
            )
            row = self.db.execute(
                "SELECT seq,body FROM events WHERE id=?", (str(event.id),)
            ).fetchone()
        return StoredEvent(seq=row["seq"], event=Event.from_record(json.loads(row["body"])))

    def read_records(self, after: int = 0, limit: int = 200) -> tuple[StoredEvent, ...]:
        """Read a bounded ordered page after a committed cursor."""
        rows = self.db.execute(
            "SELECT seq,body FROM events WHERE seq>? ORDER BY seq LIMIT ?",
            (after, min(max(limit, 1), 500)),
        )
        return tuple(
            StoredEvent(seq=r["seq"], event=Event.from_record(json.loads(r["body"])))
            for r in rows
        )

    def read(self, after: int = 0, limit: int = 200) -> list[dict[str, object]]:
        """Project committed observations at the replay boundary."""
        return project(self.read_records(after, limit))
