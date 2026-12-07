"""SQLite turn evidence persistence."""

from codex_buddy.clock import utcnow
from codex_buddy.domain.evidence import EvidenceRecord, HistoryProjection
from codex_buddy.storage.database import Database


class EvidenceRepository:
    """Own evidence SQL, row restoration and durable write operations."""

    def __init__(self, store: Database) -> None:
        """Initialize projection storage and invalidate unfinished reads."""
        self.db = store.db
        self.transaction = store.transaction
        with self.transaction():
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS turn_evidence (
                    thread_id TEXT NOT NULL, turn_id TEXT NOT NULL, turn_status TEXT NOT NULL,
                    state TEXT NOT NULL, item_id TEXT, selection TEXT, text TEXT, digest TEXT,
                    truncated INTEGER NOT NULL DEFAULT 0, updated TEXT NOT NULL,
                    PRIMARY KEY(thread_id,turn_id)
                )
            """)
            self.db.execute(
                "UPDATE turn_evidence SET state='unavailable',updated=? WHERE state='queued'",
                (utcnow(),),
            )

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
