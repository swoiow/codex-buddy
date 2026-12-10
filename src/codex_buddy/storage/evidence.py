"""SQLite turn evidence persistence."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from sqlite3 import Connection

from codex_buddy.clock import utcnow
from codex_buddy.domain.evidence import EvidenceRecord, HistoryProjection


class EvidenceRepository:
    """Own evidence SQL, row restoration and durable write operations."""

    def __init__(
        self,
        db: Connection,
        transaction: Callable[[], AbstractContextManager[None]],
    ) -> None:
        """Bind the shared connection only.

        Schema and restart recovery are owned by Database.initialize() at
        startup, never by this constructor.
        """
        self.db = db
        self.transaction = transaction

    def register(self, thread_id: str, turn_id: str, status: str, capture_text: bool) -> bool:
        """Register an observed terminal turn once; queue only with capture consent."""
        with self.transaction():
            result = self.db.execute(
                "INSERT OR IGNORE INTO turn_evidence("
                "thread_id,turn_id,turn_status,state,updated) VALUES(?,?,?,?,?)",
                (thread_id, turn_id, status, "queued" if capture_text else "disabled", utcnow()),
            )
        return capture_text and result.rowcount == 1

    def get(self, thread_id: str, turn_id: str) -> EvidenceRecord | None:
        """Restore one persisted projection without applying service capture policy."""
        row = self.db.execute(
            "SELECT * FROM turn_evidence WHERE thread_id=? AND turn_id=?",
            (thread_id, turn_id),
        ).fetchone()
        if row is None:
            return None
        return EvidenceRecord(**dict(row))

    def unavailable(self, thread_id: str, turn_id: str) -> None:
        """Mark a failed or abandoned read without inventing assistant output."""
        with self.transaction():
            self.db.execute(
                "UPDATE turn_evidence SET state='unavailable',updated=? "
                "WHERE thread_id=? AND turn_id=? AND state='queued'",
                (utcnow(), thread_id, turn_id),
            )

    def disconnect(self, thread_id: str) -> None:
        """Mark all unfinished projections on a disconnected thread unavailable."""
        with self.transaction():
            self.db.execute(
                "UPDATE turn_evidence SET state='unavailable',updated=? "
                "WHERE thread_id=? AND state='queued'",
                (utcnow(), thread_id),
            )

    def complete(self, thread_id: str, turn_id: str, result: HistoryProjection) -> None:
        """Persist the completed projection only while its read is still queued."""
        with self.transaction():
            self.db.execute(
                "UPDATE turn_evidence SET state=?,item_id=?,selection=?,text=?,digest=?,"
                "truncated=?,updated=? WHERE thread_id=? AND turn_id=? AND state='queued'",
                (
                    result.state,
                    result.item_id,
                    result.selection,
                    result.text,
                    result.digest,
                    int(result.truncated),
                    utcnow(),
                    thread_id,
                    turn_id,
                ),
            )
