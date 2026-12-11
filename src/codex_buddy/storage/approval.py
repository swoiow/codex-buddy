"""SQLite metadata-only approval audit."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from sqlite3 import Connection

from codex_buddy.clock import utcnow
from codex_buddy.domain.approval import (
    ApprovalAuditRecord,
    ApprovalAuditState,
    ApprovalDecision,
    ApprovalMethod,
    ApprovalRequest,
)


class ApprovalAuditRepository:
    """Own metadata storage, SQL transitions and restart recovery."""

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

    # @AI/HUMAN Audit states form a one-way lifecycle: terminal states
    # (responded, uncertain, disconnected, expired) never regress, decided
    # never regresses to disconnected, and expired is terminal so the fact
    # that a decline was a timeout survives later delivery bookkeeping.
    _TRANSITIONS: dict[ApprovalAuditState, tuple[ApprovalAuditState, ...]] = {
        ApprovalAuditState.PENDING: (
            ApprovalAuditState.DECIDED,
            ApprovalAuditState.EXPIRED,
            ApprovalAuditState.DISCONNECTED,
        ),
        ApprovalAuditState.DECIDED: (ApprovalAuditState.SENDING,),
        ApprovalAuditState.EXPIRED: (),
        ApprovalAuditState.SENDING: (
            ApprovalAuditState.RESPONDED,
            ApprovalAuditState.UNCERTAIN,
        ),
        ApprovalAuditState.RESPONDED: (),
        ApprovalAuditState.UNCERTAIN: (),
        ApprovalAuditState.DISCONNECTED: (),
    }

    def record(
        self,
        approval_id: str,
        state: ApprovalAuditState,
        decision: ApprovalDecision | None = None,
    ) -> bool:
        """Persist one lifecycle transition, guarded by its legal predecessors.

        Returns whether the transition applied. A transition that would
        regress or overwrite a terminal state is refused (rowcount 0) rather
        than destroying audit facts; the broker's live flow is unaffected.
        """
        predecessors = tuple(
            source.value for source, targets in self._TRANSITIONS.items() if state in targets
        )
        if not predecessors:
            return False
        placeholders = ",".join("?" for _ in predecessors)
        with self.transaction():
            result = self.db.execute(
                "UPDATE approval_requests SET state=?,decision=COALESCE(?,decision),"
                f"resolved=? WHERE id=? AND state IN ({placeholders})",
                (
                    state.value,
                    decision.value if decision is not None else None,
                    utcnow(),
                    approval_id,
                    *predecessors,
                ),
            )
        return result.rowcount == 1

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
