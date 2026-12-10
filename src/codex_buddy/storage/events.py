"""Durable event repository and committed replay cursor."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from sqlite3 import Connection, IntegrityError
from sqlite3 import Error as SqliteError

from cells import json

from codex_buddy.domain.events import Event
from codex_buddy.storage.errors import StorageConstraintError, StorageError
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
        """Commit an event idempotently and return the stored observation.

        @AI/HUMAN: the read-back on ID conflict is a security contract, not
        waste: callers with caller-chosen IDs (interaction windows) compare
        the returned stored event against what they expected, so a colliding
        pre-existing row must be returned verbatim, never the submitted one.
        The common fresh-ID path avoids the SELECT via RETURNING.
        """
        body = encode(event)
        try:
            return self._append(event, body)
        except IntegrityError as exc:
            raise StorageConstraintError("Event append rejected by a storage constraint") from exc
        except SqliteError as exc:
            raise StorageError("Event append failed at the storage boundary") from exc

    def _append(self, event: Event, body: str) -> StoredEvent:
        with self.transaction():
            row = self.db.execute(
                "INSERT OR IGNORE INTO events(id,session,body) VALUES(?,?,?) RETURNING seq",
                (str(event.id), event.session_id, body),
            ).fetchone()
            if row is not None:
                return StoredEvent(seq=row["seq"], event=event)
            row = self.db.execute(
                "SELECT seq,body FROM events WHERE id=?", (str(event.id),)
            ).fetchone()
        return StoredEvent(seq=row["seq"], event=Event.from_record(json.loads(row["body"])))

    def append_many(self, events: list[Event]) -> int:
        """Commit a batch in one transaction, preserving arrival order.

        For producer-minted IDs only (the RPC reader's delta frames): rows
        are inserted in list order so seq order equals arrival order, and
        no stored identity is returned, so this must not serve callers
        whose IDs could collide with a pre-existing row. Idempotent by ID
        like append(); returns how many rows were newly inserted.
        """
        rows = [(str(event.id), event.session_id, encode(event)) for event in events]
        try:
            return self._append_many(rows)
        except IntegrityError as exc:
            raise StorageConstraintError("Event append rejected by a storage constraint") from exc
        except SqliteError as exc:
            raise StorageError("Event append failed at the storage boundary") from exc

    def _append_many(self, rows: list[tuple[str, str, str]]) -> int:
        with self.transaction():
            cursor = self.db.executemany(
                "INSERT OR IGNORE INTO events(id,session,body) VALUES(?,?,?)", rows
            )
        return cursor.rowcount

    def latest_sequence(self) -> int:
        """Return the current committed cursor without replaying historical events."""
        return self.db.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]

    def has_opened_interaction(self, session_id: str, turn_id: str) -> bool:
        """Whether Buddy already opened a window for this exact session/turn.

        The stored body must prove it: a caller-chosen event id, or any
        hook-sourced row, never satisfies the durable one-shot check.
        """
        return (
            self.db.execute(
                "SELECT 1 FROM events WHERE session=?"
                " AND json_extract(body,'$.source')='buddy'"
                " AND json_extract(body,'$.kind')='interaction.opened'"
                " AND json_extract(body,'$.session_id')=?"
                " AND json_extract(body,'$.turn_id')=? LIMIT 1",
                (session_id, session_id, turn_id),
            ).fetchone()
            is not None
        )

    def has_prior_hook_evidence(self, session_id: str) -> bool:
        """Whether this session was observed live before its Stop.

        Any earlier hook event other than Stop counts; a lone Stop (forged
        or replayed) is not evidence the session ever ran.
        """
        return (
            self.db.execute(
                "SELECT 1 FROM events WHERE session=?"
                " AND json_extract(body,'$.source')='hook'"
                " AND json_extract(body,'$.kind')<>'Stop'"
                " AND json_extract(body,'$.session_id')=? LIMIT 1",
                (session_id, session_id),
            ).fetchone()
            is not None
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
