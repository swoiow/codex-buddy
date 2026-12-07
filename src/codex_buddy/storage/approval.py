"""SQLite metadata-only approval audit."""

from codex_buddy.clock import utcnow
from codex_buddy.domain.approval import (
    ApprovalAuditRecord,
    ApprovalAuditState,
    ApprovalDecision,
    ApprovalMethod,
    ApprovalRequest,
)
from codex_buddy.storage.database import Database


class ApprovalAuditRepository:
    """Own metadata storage, SQL transitions and restart recovery."""

    def __init__(self, store: Database) -> None:
        """Initialize audit persistence and invalidate non-replayable requests."""
        self.db = store.db
        self.transaction = store.transaction
        with self.transaction():
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS approval_requests (
                    id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, turn_id TEXT NOT NULL,
                    method TEXT NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL,
                    decision TEXT, created TEXT NOT NULL, resolved TEXT
                )
            """)
            self.db.execute(
                "UPDATE approval_requests SET state='disconnected', resolved=? "
                "WHERE state IN ('pending','decided')",
                (utcnow(),),
            )
            self.db.execute(
                "UPDATE approval_requests SET state='uncertain', resolved=? WHERE state='sending'",
                (utcnow(),),
            )

    def append(self, approval_id: str, request: ApprovalRequest) -> None:
        """Persist only metadata, never raw permission parameters."""
        with self.transaction():
            self.db.execute(
                "INSERT INTO approval_requests VALUES(?,?,?,?,?,'pending',NULL,?,NULL)",
                (
                    approval_id,
                    request.thread_id,
                    request.turn_id,
                    request.method.value,
                    request.digest,
                    utcnow(),
                ),
            )

    def record(
        self, approval_id: str, state: ApprovalAuditState, decision: ApprovalDecision | None = None
    ) -> None:
        """Persist the transition requested by the broker."""
        with self.transaction():
            self.db.execute(
                "UPDATE approval_requests SET state=?,decision=COALESCE(?,decision),"
                "resolved=? WHERE id=?",
                (
                    state.value,
                    decision.value if decision is not None else None,
                    utcnow(),
                    approval_id,
                ),
            )

    def history(self) -> tuple[ApprovalAuditRecord, ...]:
        """Read bounded audit metadata with explicit state and decision types."""
        return tuple(
            ApprovalAuditRecord(
                id=row["id"],
                thread_id=row["thread_id"],
                turn_id=row["turn_id"],
                method=ApprovalMethod(row["method"]),
                digest=row["digest"],
                state=ApprovalAuditState(row["state"]),
                decision=ApprovalDecision(row["decision"]) if row["decision"] is not None else None,
                created=row["created"],
                resolved=row["resolved"],
            )
            for row in self.db.execute(
                "SELECT * FROM approval_requests ORDER BY created DESC LIMIT 200"
            )
        )
