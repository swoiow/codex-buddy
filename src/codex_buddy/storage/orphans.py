"""Durable record of native threads allocated but never owned here.

Allocation assigns the thread id server-side, so a duplicate-owner
conflict is only discovered after the thread exists. Closing the local
connection does not delete it. This record is the durable knowledge that
such a thread exists, so a restart does not forget it and reconciliation
can later prove it reattached, still exists unowned, or is gone.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from sqlite3 import Connection

from codex_buddy.clock import utcnow


@dataclass(frozen=True, slots=True, kw_only=True)
class OrphanedThread:
    """One allocated-but-unowned native thread and its reconcile state."""

    thread_id: str
    workspace: str
    runtime_url: str
    state: str  # orphaned | reattached | closed
    first_seen: str
    last_seen: str


class OrphanRepository:
    """Persist orphan records; reconciliation policy lives in supervision."""

    def __init__(
        self,
        db: Connection,
        transaction: Callable[[], AbstractContextManager[None]],
    ) -> None:
        """Bind the shared connection; schema is owned by Database.initialize()."""
        self.db = db
        self.transaction = transaction

    def record(self, thread_id: str, workspace: str, runtime_url: str) -> None:
        """Record an orphan once; a repeat sighting only refreshes last_seen.

        A thread previously reconciled as closed that is allocated again
        under the same id is a new orphan, so the state reopens; a
        reattached thread stays reattached (ownership already proved).
        """
        now = utcnow()
        with self.transaction():
            self.db.execute(
                "INSERT INTO orphaned_threads(thread_id,workspace,runtime_url,state,"
                "first_seen,last_seen) VALUES(?,?,?,'orphaned',?,?) "
                "ON CONFLICT(thread_id) DO UPDATE SET last_seen=excluded.last_seen, "
                "state=CASE WHEN orphaned_threads.state='closed' THEN 'orphaned' "
                "ELSE orphaned_threads.state END",
                (thread_id, workspace, runtime_url, now, now),
            )

    def pending(self) -> tuple[OrphanedThread, ...]:
        """Return orphans still awaiting reconciliation, oldest first."""
        rows = self.db.execute(
            "SELECT * FROM orphaned_threads WHERE state='orphaned' ORDER BY first_seen,thread_id"
        )
        return tuple(OrphanedThread(**dict(row)) for row in rows)

    def all(self) -> tuple[OrphanedThread, ...]:
        """Return every orphan record, for operator visibility and tests."""
        rows = self.db.execute("SELECT * FROM orphaned_threads ORDER BY first_seen,thread_id")
        return tuple(OrphanedThread(**dict(row)) for row in rows)

    def mark(self, thread_id: str, state: str) -> None:
        """Move one orphan to a reconciled state, refreshing last_seen."""
        if state not in ("orphaned", "reattached", "closed"):
            raise ValueError("Invalid orphan state")
        with self.transaction():
            self.db.execute(
                "UPDATE orphaned_threads SET state=?,last_seen=? WHERE thread_id=?",
                (state, utcnow(), thread_id),
            )

    def touch(self, thread_id: str) -> None:
        """Refresh last_seen for an orphan proved to still exist unowned."""
        with self.transaction():
            self.db.execute(
                "UPDATE orphaned_threads SET last_seen=? WHERE thread_id=? AND state='orphaned'",
                (utcnow(), thread_id),
            )
