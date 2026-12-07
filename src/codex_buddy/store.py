"""Single-process durable event log. A cursor is a committed sequence."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from cells import json

from .wire import encode
from .wire import project as project


class Store:
    """Persist events in SQLite with a committed replay cursor."""

    def __init__(self, path):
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

    def close(self):
        """Release the owned SQLite connection."""
        self.db.close()

    def append(self, event):
        """Commit an event idempotently and return its assigned sequence."""
        body = encode(event)
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO events(id,session,body) VALUES(?,?,?)",
                (event["id"], event["session_id"], body),
            )
            row = self.db.execute(
                "SELECT seq,body FROM events WHERE id=?", (event["id"],)
            ).fetchone()
        return {"seq": row["seq"], **json.loads(row["body"])}

    def read(self, after=0, limit=200):
        """Read a bounded ordered page after a committed cursor."""
        rows = self.db.execute(
            "SELECT seq,body FROM events WHERE seq>? ORDER BY seq LIMIT ?",
            (after, min(max(limit, 1), 500)),
        )
        return [{"seq": r["seq"], **json.loads(r["body"])} for r in rows]
