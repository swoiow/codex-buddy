"""SQLite dynamic workflow and thread allocations."""

from sqlite3 import Row
from uuid import UUID

from cells import json

from codex_buddy.clock import utcnow
from codex_buddy.domain.binding import ExecutionMode
from codex_buddy.domain.composition import SuperTeam
from codex_buddy.domain.models import ModelSelection
from codex_buddy.domain.team import WorkflowManifest
from codex_buddy.domain.workflows import PreparingThread, ProvisionRecord, WorkflowRecord
from codex_buddy.storage.database import Database
from codex_buddy.wire import encode


class WorkflowRepository:
    """Own workflow and allocation SQL, including cross-domain read projections."""

    def __init__(self, store: Database) -> None:
        """Initialize and recover preparation storage."""
        self.db = store.db
        with self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS dynamic_workflows (
                    id TEXT PRIMARY KEY, manifest TEXT NOT NULL, workspace TEXT NOT NULL,
                    state TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS thread_provisions (
                    workflow TEXT NOT NULL, step TEXT NOT NULL, state TEXT NOT NULL,
                    thread_id TEXT UNIQUE, PRIMARY KEY(workflow,step)
                );
            """)
            if not any(
                row[1] == "selection"
                for row in self.db.execute("PRAGMA table_info(dynamic_workflows)")
            ):
                self.db.execute(
                    "ALTER TABLE dynamic_workflows ADD COLUMN selection TEXT NOT NULL DEFAULT '{}'"
                )
            if not any(
                row[1] == "plan" for row in self.db.execute("PRAGMA table_info(dynamic_workflows)")
            ):
                self.db.execute("ALTER TABLE dynamic_workflows ADD COLUMN plan TEXT")
            if not any(
                row[1] == "execution_mode"
                for row in self.db.execute("PRAGMA table_info(dynamic_workflows)")
            ):
                self.db.execute(
                    "ALTER TABLE dynamic_workflows ADD COLUMN execution_mode "
                    "TEXT NOT NULL DEFAULT 'read-only'"
                )
            # Existing rows have unknown runtime provenance; do not invent it on migration.
            if not any(
                row[1] == "runtime_url"
                for row in self.db.execute("PRAGMA table_info(dynamic_workflows)")
            ):
                self.db.execute("ALTER TABLE dynamic_workflows ADD COLUMN runtime_url TEXT")
            if not any(
                row[1] == "recovery_error"
                for row in self.db.execute("PRAGMA table_info(thread_provisions)")
            ):
                self.db.execute("ALTER TABLE thread_provisions ADD COLUMN recovery_error TEXT")
            self.db.execute(
                "UPDATE dynamic_workflows SET state='uncertain',updated=? WHERE id IN "
                "(SELECT workflow FROM thread_provisions WHERE state='creating')",
                (utcnow(),),
            )
            self.db.execute("UPDATE thread_provisions SET state='uncertain' WHERE state='creating'")

    @staticmethod
    def restore(row: Row) -> WorkflowRecord:
        """Restore authorization objects at the persistence boundary."""
        return WorkflowRecord(
            id=UUID(row["id"]),
            manifest=WorkflowManifest.from_payload(json.loads(row["manifest"])),
            workspace=row["workspace"],
            state=row["state"],
            created=row["created"],
            updated=row["updated"],
            selection=ModelSelection.from_payload(json.loads(row["selection"])),
            plan=SuperTeam.from_payload(json.loads(row["plan"])) if row["plan"] else None,
            execution_mode=ExecutionMode(row["execution_mode"]),
            runtime_url=row["runtime_url"],
        )

    def get(self, key: str) -> WorkflowRecord | None:
        """Restore an exact workflow by its external key."""
        row = self.db.execute("SELECT * FROM dynamic_workflows WHERE id=?", (key,)).fetchone()
        return self.restore(row) if row is not None else None

    def next_queued(self) -> WorkflowRecord | None:
        """Restore the next queued allocation authorization."""
        row = self.db.execute(
            "SELECT * FROM dynamic_workflows WHERE state='queued' ORDER BY created LIMIT 1"
        ).fetchone()
        return self.restore(row) if row is not None else None

    def recent_ids(self) -> tuple[str, ...]:
        """Read the bounded workflow projection identities."""
        return tuple(
            row["id"]
            for row in self.db.execute(
                "SELECT id FROM dynamic_workflows ORDER BY created DESC LIMIT 50"
            )
        )

    def allocations(self, key: str) -> tuple[ProvisionRecord, ...]:
        """Restore all native allocation records of one workflow."""
        return tuple(
            ProvisionRecord(**dict(row))
            for row in self.db.execute(
                "SELECT step,state,thread_id,recovery_error FROM thread_provisions "
                "WHERE workflow=?",
                (key,),
            )
        )

    def owns(self, thread: str) -> bool:
        """Read persistent thread ownership regardless of workflow state."""
        return (
            self.db.execute(
                "SELECT 1 FROM thread_provisions WHERE thread_id=?", (thread,)
            ).fetchone()
            is not None
        )

    def active_threads(self, workspace: str | None) -> list[str]:
        """Read the active workflow dispatch/evidence projection without changing other domains."""
        return [
            row["thread_id"]
            for row in self.db.execute(
                """
            SELECT DISTINCT p.thread_id FROM thread_provisions p
            JOIN dynamic_workflows w ON w.id=p.workflow
            JOIN jobs j ON j.workflow=w.id AND j.session=p.thread_id
            WHERE w.state='submitted' AND p.state='ready'
            AND (? IS NULL OR w.workspace=?)
            AND (
                j.state NOT IN ('accepted','failed','cancelled')
                OR EXISTS (
                    SELECT 1 FROM turn_evidence e WHERE e.thread_id=p.thread_id
                    AND e.state='queued'
                )
            )
        """,
                (workspace, workspace),
            )
        ]

    def preparing_threads(self) -> tuple[PreparingThread, ...]:
        """Restore ready-but-not-submitted allocation bindings."""
        return tuple(
            PreparingThread(**dict(row))
            for row in self.db.execute(
                "SELECT p.thread_id,w.workspace,w.runtime_url FROM thread_provisions p "
                "JOIN dynamic_workflows w ON w.id=p.workflow "
                "WHERE w.state='queued' AND p.state='ready'"
            )
        )

    def preparing_count(self) -> int:
        """Count allocated/reserved records awaiting workflow submission."""
        return self.db.execute("""
            SELECT COUNT(*) FROM thread_provisions p
            JOIN dynamic_workflows w ON w.id=p.workflow
            WHERE w.state IN ('queued','uncertain')
        """).fetchone()[0]

    def insert(
        self,
        manifest: WorkflowManifest,
        workspace: str,
        selection: ModelSelection | None,
        team: SuperTeam | None,
        runtime_url: str,
        owners: list[str],
    ) -> None:
        """Persist the already-authorized immutable plan and allocation reservations."""
        key = str(manifest.id)
        now = utcnow()
        self.db.execute(
            "INSERT INTO dynamic_workflows "
            "(id,manifest,workspace,state,created,updated,selection,plan,"
            "execution_mode,runtime_url) VALUES(?,?,?,'queued',?,?,?,?,?,?)",
            (
                key,
                encode(manifest),
                workspace,
                now,
                now,
                encode(selection if selection is not None else {}),
                encode(team) if team is not None else None,
                (ExecutionMode.NATIVE if team is not None else ExecutionMode.READ_ONLY).value,
                runtime_url,
            ),
        )
        self.db.executemany(
            "INSERT INTO thread_provisions(workflow,step,state,thread_id) "
            "VALUES(?,?,'queued',NULL)",
            [(key, owner) for owner in owners],
        )

    def state(self, key: str, state: str) -> None:
        """Persist the service-selected preparation state."""
        self.db.execute(
            "UPDATE dynamic_workflows SET state=?,updated=? WHERE id=?", (state, utcnow(), key)
        )

    def allocation_state(self, key: str, step: str, state: str) -> None:
        """Persist the durable allocation transition before an external call."""
        self.db.execute(
            "UPDATE thread_provisions SET state=? WHERE workflow=? AND step=?", (state, key, step)
        )

    def bind(self, key: str, step: str, thread: str) -> None:
        """Persist the successful native thread allocation."""
        self.db.execute(
            "UPDATE thread_provisions SET state='ready',thread_id=? WHERE workflow=? AND step=?",
            (thread, key, step),
        )

    def block(self, thread: str, reason: str) -> None:
        """Persist native recovery failure without altering ledger history."""
        self.db.execute(
            "UPDATE thread_provisions SET recovery_error=? WHERE thread_id=?", (reason, thread)
        )

    def binding(self, thread: str) -> tuple[WorkflowRecord, ProvisionRecord] | None:
        """Restore workflow authorization and exact allocation owner."""
        row = self.db.execute(
            "SELECT workflow,step,state,thread_id,recovery_error FROM thread_provisions "
            "WHERE thread_id=?",
            (thread,),
        ).fetchone()
        if row is None:
            return None
        workflow = self.get(row["workflow"])
        if workflow is None:
            raise RuntimeError("Allocation has no persisted workflow")
        return workflow, ProvisionRecord(
            step=row["step"],
            state=row["state"],
            thread_id=row["thread_id"],
            recovery_error=row["recovery_error"],
        )
