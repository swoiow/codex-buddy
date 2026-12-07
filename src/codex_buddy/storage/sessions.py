"""SQLite reusable session persistence."""


from cells import json
from codex_buddy.clock import utcnow
from codex_buddy.domain.composition import identity
from codex_buddy.domain.models import ModelSelection
from codex_buddy.domain.sessions import SessionCreateRequest, SessionRecord
from codex_buddy.storage.database import Database
from codex_buddy.wire import encode


class SessionRepository:
    """Own session persistence and its activity read model."""

    def __init__(self, store: Database) -> None:
        """Initialize session storage without executing native RPC."""
        self.db = store.db
        with self.db:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS managed_sessions (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL,
                    workspace_id TEXT NOT NULL, root TEXT NOT NULL,
                    runtime_url TEXT NOT NULL, thread_id TEXT UNIQUE,
                    state TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL
                )
            """)
            if not any(
                row[1] == "selection"
                for row in self.db.execute("PRAGMA table_info(managed_sessions)")
            ):
                self.db.execute(
                    "ALTER TABLE managed_sessions ADD COLUMN selection TEXT NOT NULL DEFAULT '{}'"
                )
            if not any(
                row[1] == "recovery_error"
                for row in self.db.execute("PRAGMA table_info(managed_sessions)")
            ):
                self.db.execute("ALTER TABLE managed_sessions ADD COLUMN recovery_error TEXT")
            self.db.execute(
                "UPDATE managed_sessions SET state='uncertain',updated=? WHERE state='creating'",
                (utcnow(),),
            )

    @staticmethod
    def restore(row) -> SessionRecord:
        """Decode the persisted binding at the repository boundary."""
        data = dict(row)
        data["selection"] = ModelSelection.from_payload(json.loads(data["selection"]))
        return SessionRecord(**data)

    def get(self, key: str) -> SessionRecord | None:
        """Read one durable session identity."""
        row = self.db.execute("SELECT * FROM managed_sessions WHERE id=?", (key,)).fetchone()
        return self.restore(row) if row else None

    def by_thread(self, thread: str) -> SessionRecord | None:
        """Read durable ownership including retired sessions."""
        row = self.db.execute(
            "SELECT * FROM managed_sessions WHERE thread_id=?", (thread,)
        ).fetchone()
        return self.restore(row) if row else None

    def list(self) -> tuple[SessionRecord, ...]:
        """Read nonretired records and the bounded retired history."""
        rows = self.db.execute(
            "SELECT * FROM managed_sessions WHERE state!='retired' ORDER BY created DESC"
        ).fetchall()
        rows.extend(
            self.db.execute(
                "SELECT * FROM managed_sessions WHERE state='retired' "
                "ORDER BY updated DESC LIMIT 50"
            ).fetchall()
        )
        return tuple(self.restore(row) for row in rows)

    def by_state(self, state: str) -> tuple[SessionRecord, ...]:
        """Read the selected lifecycle queue in creation order."""
        return tuple(
            self.restore(row)
            for row in self.db.execute(
                "SELECT * FROM managed_sessions WHERE state=? ORDER BY created", (state,)
            )
        )

    def quiescent(self, thread: str | None) -> bool:
        """Read the cross-domain activity projection; do not mutate job or evidence state."""
        if not thread:
            return True
        if self.db.execute(
            "SELECT 1 FROM jobs WHERE session=? AND state NOT IN "
            "('accepted','failed','cancelled') LIMIT 1",
            (thread,),
        ).fetchone():
            return False
        return not self.db.execute(
            "SELECT 1 FROM turn_evidence WHERE thread_id=? AND state='queued' LIMIT 1", (thread,)
        ).fetchone()

    def capacity(self) -> int:
        """Count all reserved sessions excluding retired tombstones."""
        return self.db.execute(
            "SELECT COUNT(*) FROM managed_sessions WHERE state!='retired'"
        ).fetchone()[0]

    def insert(self, request: SessionCreateRequest, root: str, runtime_url: str) -> None:
        """Persist one authorized session reservation."""
        now = utcnow()
        self.db.execute(
            "INSERT INTO managed_sessions "
            "(id,name,workspace_id,root,runtime_url,thread_id,state,created,updated,selection) "
            "VALUES(?,?,?,?,?,NULL,'queued',?,?,?)",
            (
                str(request.id),
                request.name,
                request.workspace_id,
                root,
                runtime_url,
                now,
                now,
                encode(request.selection if request.selection is not None else {}),
            ),
        )

    def transition(self, key: str, state: str) -> None:
        """Apply the service-selected durable state."""
        self.db.execute(
            "UPDATE managed_sessions SET state=?,updated=? WHERE id=?", (state, utcnow(), key)
        )

    def bind(self, key: str, thread: str) -> None:
        """Persist the successful external allocation exactly once."""
        self.db.execute(
            "UPDATE managed_sessions SET state='ready',thread_id=?,updated=? WHERE id=?",
            (thread, utcnow(), key),
        )

    def block(self, thread: str, reason: str) -> None:
        """Persist recovery unavailability without changing thread identity."""
        self.db.execute(
            "UPDATE managed_sessions SET recovery_error=?,updated=? WHERE thread_id=?",
            (reason, utcnow(), thread),
        )
