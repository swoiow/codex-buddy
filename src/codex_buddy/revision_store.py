"""Own immutable revision snapshots and their exact storage restoration."""

from dataclasses import dataclass
from sqlite3 import Row
from uuid import UUID

from cells import json

from .composition import SuperTeam
from .jobs import utcnow
from .revision import RevisionRequest
from .store import Store
from .wire import encode


@dataclass(frozen=True, slots=True, kw_only=True)
class RevisionEvidence:
    """Independently reviewed accepted stage evidence at the revision boundary."""

    assignment_id: str
    job_id: UUID
    turn: str
    evidence: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RevisionRecord:
    """Restored immutable revision and authorization metadata."""

    workflow: UUID
    revision: int
    request: RevisionRequest
    plan: SuperTeam
    evidence: tuple[RevisionEvidence, ...]
    created: str


class RevisionRepository:
    """Own the revision table, immutable snapshot serialization and row decoding."""

    def __init__(self, store: Store) -> None:
        """Create revision storage before any workflow read."""
        self.db = store.db
        with self.db:
            self.db.execute("""
CREATE TABLE IF NOT EXISTS plan_revisions (
                    workflow TEXT NOT NULL, revision INTEGER NOT NULL,
                    request_id TEXT NOT NULL UNIQUE, request TEXT NOT NULL,
                    plan TEXT NOT NULL, evidence TEXT NOT NULL, created TEXT NOT NULL,
                    PRIMARY KEY(workflow,revision)
                );
            """)

    @staticmethod
    def restore(row: Row) -> RevisionRecord:
        """Decode exactly one stored authorization snapshot."""
        return RevisionRecord(
            workflow=UUID(row["workflow"]),
            revision=row["revision"],
            request=RevisionRequest.from_payload(json.loads(row["request"])),
            plan=SuperTeam.from_payload(json.loads(row["plan"])),
            evidence=tuple(
                RevisionEvidence(
                    assignment_id=item["assignment_id"],
                    job_id=UUID(item["job_id"]),
                    turn=item["turn"],
                    evidence=item["evidence"],
                )
                for item in json.loads(row["evidence"])
            ),
            created=row["created"],
        )

    def get(self, workflow: UUID, revision: int) -> RevisionRecord | None:
        """Read a historical authorization by its immutable revision number."""
        row = self.db.execute(
            "SELECT * FROM plan_revisions WHERE workflow=? AND revision=?",
            (str(workflow), revision),
        ).fetchone()
        return self.restore(row) if row is not None else None

    def by_request(self, request_id: UUID) -> RevisionRecord | None:
        """Read a previously accepted idempotency key."""
        row = self.db.execute(
            "SELECT * FROM plan_revisions WHERE request_id=?", (str(request_id),)
        ).fetchone()
        return self.restore(row) if row is not None else None

    def list(self, workflow: UUID) -> tuple[RevisionRecord, ...]:
        """Restore the bounded revision history for one workflow."""
        return tuple(
            self.restore(row)
            for row in self.db.execute(
                "SELECT * FROM plan_revisions WHERE workflow=? ORDER BY revision",
                (str(workflow),),
            )
        )

    def latest_team(
        self, workflow: str, original: SuperTeam | None
    ) -> tuple[SuperTeam | None, int]:
        """Read the effective authorization without rewriting original history."""
        row = self.db.execute(
            "SELECT revision,plan FROM plan_revisions WHERE workflow=? "
            "ORDER BY revision DESC LIMIT 1",
            (workflow,),
        ).fetchone()
        return (
            (SuperTeam.from_payload(json.loads(row["plan"])), row["revision"])
            if row
            else (original, 1)
        )

    def insert(
        self,
        workflow: UUID,
        revision: int,
        request: RevisionRequest,
        plan: SuperTeam,
        evidence: tuple[RevisionEvidence, ...],
    ) -> None:
        """Append a revision within the caller's shared atomic write scope."""
        self.db.execute(
            "INSERT INTO plan_revisions VALUES(?,?,?,?,?,?,?)",
            (
                str(workflow),
                revision,
                str(request.id),
                encode(request),
                encode(plan),
                encode(evidence),
                utcnow(),
            ),
        )
