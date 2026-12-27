"""SQLite prune-event ledger persistence."""

from sqlite3 import Connection

from codex_buddy.clock import utcnow
from codex_buddy.domain.pruning import PruneStats


class PruningRepository:
    """Own the durable record linking a pruned thread to its source."""

    def __init__(self, db: Connection) -> None:
        """Bind the shared connection only; schema is Database-owned."""
        self.db = db

    def record(
        self,
        *,
        session_id: str,
        source_thread_id: str,
        new_thread_id: str,
        stats: PruneStats,
    ) -> None:
        """Append one prune event inside the caller's transaction."""
        self.db.execute(
            "INSERT INTO prune_events(session_id,source_thread_id,new_thread_id,"
            "turns_total,turns_pruned,tool_pairs_removed,reasoning_removed,"
            "commentary_removed,estimated_tokens_before,estimated_tokens_after,created) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                session_id,
                source_thread_id,
                new_thread_id,
                stats.turns_total,
                stats.turns_pruned,
                stats.tool_pairs_removed,
                stats.reasoning_removed,
                stats.commentary_removed,
                stats.estimated_tokens_before,
                stats.estimated_tokens_after,
                utcnow(),
            ),
        )

    def history(self, session_id: str) -> tuple[dict[str, object], ...]:
        """Read prune events for one session, oldest first."""
        rows = self.db.execute(
            "SELECT * FROM prune_events WHERE session_id=? ORDER BY created,id",
            (session_id,),
        ).fetchall()
        return tuple(dict(row) for row in rows)
