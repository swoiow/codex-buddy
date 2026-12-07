"""SQLite planner requests."""

from uuid import UUID

from cells import json

from codex_buddy.clock import utcnow
from codex_buddy.domain.planning import PlanningRequest
from codex_buddy.storage.database import Database
from codex_buddy.wire import encode, project


class PlanningRepository:
    """Own planning request SQL and typed request restoration."""

    def __init__(self, store: Database) -> None:
        """Initialize the planning table on the shared database."""
        self.db = store.db
        with self.db:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS planning_requests (
                    id TEXT PRIMARY KEY, request TEXT NOT NULL, created TEXT NOT NULL
                )
            """)

    def get(self, key: UUID) -> PlanningRequest | None:
        """Restore the exact previously authorized command."""
        row = self.db.execute(
            "SELECT request FROM planning_requests WHERE id=?", (str(key),)
        ).fetchone()
        return PlanningRequest.from_payload(json.loads(row["request"])) if row else None

    def insert(self, request: PlanningRequest) -> None:
        """Insert metadata inside the caller's cross-repository transaction."""
        self.db.execute(
            "INSERT INTO planning_requests VALUES(?,?,?)",
            (str(request.id), encode(request), utcnow()),
        )

    def list(self) -> list[dict[str, object]]:
        """Read the bounded recent request projection."""
        return [
            {
                **project(PlanningRequest.from_payload(json.loads(row["request"]))),
                "created": row["created"],
            }
            for row in self.db.execute(
                "SELECT request,created FROM planning_requests ORDER BY created DESC LIMIT 50"
            )
        ]
