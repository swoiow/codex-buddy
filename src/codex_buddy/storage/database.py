"""Own one SQLite connection and shared transaction scope."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from codex_buddy.storage.events import EventRepository


class Database:
    """Own the shared SQLite connection and transaction boundary."""

    def __init__(self, path: str) -> None:
        """Open the shared connection and bind its event repository."""
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=1000")
        self.events = EventRepository(self.db)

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
