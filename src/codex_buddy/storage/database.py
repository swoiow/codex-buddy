"""Own one SQLite connection and shared transaction scope.

Assembly rule (single point): Database constructs every repository exactly
once, here, and services bind the instance they own from the Database they
are handed -- no service constructs a repository, so replacing or decorating
one has exactly one site. Repositories are stateless connection binders:
those that open their own write scope also bind the transaction callable,
the rest bind only the connection and write inside their caller's scope.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from codex_buddy.clock import utcnow
from codex_buddy.storage.approval import ApprovalAuditRepository
from codex_buddy.storage.events import EventRepository
from codex_buddy.storage.evidence import EvidenceRepository
from codex_buddy.storage.jobs import JobRepository
from codex_buddy.storage.orphans import OrphanRepository
from codex_buddy.storage.planning import PlanningRepository
from codex_buddy.storage.profiles import ProfileRepository
from codex_buddy.storage.pruning import PruningRepository
from codex_buddy.storage.push import PushRepository
from codex_buddy.storage.retention import RetentionRepository
from codex_buddy.storage.revisions import RevisionRepository
from codex_buddy.storage.sessions import SessionRepository
from codex_buddy.storage.workflows import WorkflowRepository


class Database:
    """Own the shared SQLite connection, transaction boundary and repositories."""

    def __init__(self, path: str) -> None:
        """Open the shared connection, bind every repository and initialize storage."""
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=1000")
        self.events = EventRepository(self.db, self.transaction)
        self.push = PushRepository(self.db, self.transaction)
        self.approvals = ApprovalAuditRepository(self.db, self.transaction)
        self.evidence = EvidenceRepository(self.db, self.transaction)
        self.jobs = JobRepository(self.db)
        self.sessions = SessionRepository(self.db)
        self.workflows = WorkflowRepository(self.db)
        self.revisions = RevisionRepository(self.db)
        self.profiles = ProfileRepository(self.db)
        self.planning = PlanningRepository(self.db)
        self.retention = RetentionRepository(self.db, self.transaction)
        self.orphans = OrphanRepository(self.db, self.transaction)
        self.pruning = PruningRepository(self.db)
        self._initialized = False
        self.initialize()

    def initialize(self) -> None:
        """Create schema, apply migrations and run restart recovery exactly once.

        This is the single startup owner of DDL and recovery writes: repository
        constructors only bind the connection and must never commit or recover.
        It runs during Database construction (the one Database created by the
        application resource setup) and any later call is a no-op. It must run
        outside any caller transaction, which startup construction guarantees.
        """
        if self._initialized:
            return
        if self.db.in_transaction:
            raise RuntimeError("Database.initialize must run outside a transaction")
        self._initialized = True
        db = self.db
        # Events (formerly EventRepository.__init__).
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
            session TEXT NOT NULL, body TEXT NOT NULL)""")
        # Session-scoped checks (opened interaction, prior hook evidence)
        # must not full-scan the replay log as it grows.
        db.execute("CREATE INDEX IF NOT EXISTS events_session_seq_idx ON events(session,seq)")
        db.execute("""CREATE TABLE IF NOT EXISTS push_subscriptions (
            endpoint TEXT PRIMARY KEY, p256dh TEXT NOT NULL, auth TEXT NOT NULL)""")
        # Jobs ledger (formerly JobRepository.__init__).
        db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs(
          id TEXT PRIMARY KEY, session TEXT NOT NULL, transport TEXT NOT NULL,
          role TEXT NOT NULL, prompt TEXT NOT NULL, due TEXT NOT NULL,
          dependencies TEXT NOT NULL, after_turn TEXT, state TEXT NOT NULL,
          turn TEXT, evidence TEXT, created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS workflow_failure_policies(
          workflow TEXT PRIMARY KEY, policy TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS workflow_holds(
          workflow TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS turn_results(
          session TEXT NOT NULL, turn TEXT NOT NULL, status TEXT NOT NULL,
          PRIMARY KEY(session,turn));
        """)
        if "workflow" not in {r["name"] for r in db.execute("PRAGMA table_info(jobs)")}:
            db.execute("ALTER TABLE jobs ADD COLUMN workflow TEXT")
        if "completion_policy" not in {r["name"] for r in db.execute("PRAGMA table_info(jobs)")}:
            db.execute(
                "ALTER TABLE jobs ADD COLUMN completion_policy TEXT NOT NULL DEFAULT 'manual'"
            )
        if "kind" not in {r["name"] for r in db.execute("PRAGMA table_info(jobs)")}:
            db.execute("ALTER TABLE jobs ADD COLUMN kind TEXT NOT NULL DEFAULT 'task'")
        if "assignment" not in {r["name"] for r in db.execute("PRAGMA table_info(jobs)")}:
            db.execute("ALTER TABLE jobs ADD COLUMN assignment TEXT")
        job_columns = {r["name"] for r in db.execute("PRAGMA table_info(jobs)")}
        if "error_message" not in job_columns:
            db.execute("ALTER TABLE jobs ADD COLUMN error_message TEXT")
        if "error_info" not in job_columns:
            db.execute("ALTER TABLE jobs ADD COLUMN error_info TEXT")
        if "selection" not in job_columns:
            # NULL inherits the thread selection, '{}' is an explicit
            # native-default turn, otherwise the model/effort override.
            db.execute("ALTER TABLE jobs ADD COLUMN selection TEXT")
        if "continuation_of" not in job_columns:
            # Continuation lineage (ADR-0008): parent job + chain depth.
            db.execute("ALTER TABLE jobs ADD COLUMN continuation_of TEXT")
            db.execute("ALTER TABLE jobs ADD COLUMN continuation_chain INTEGER NOT NULL DEFAULT 0")
        turn_columns = {r["name"] for r in db.execute("PRAGMA table_info(turn_results)")}
        if "error_message" not in turn_columns:
            db.execute("ALTER TABLE turn_results ADD COLUMN error_message TEXT")
        if "error_info" not in turn_columns:
            db.execute("ALTER TABLE turn_results ADD COLUMN error_info TEXT")
        if "recorded_at" not in turn_columns:
            db.execute("ALTER TABLE turn_results ADD COLUMN recorded_at TEXT")
        # Rows recorded before recorded_at existed have unknown age; stamp
        # them at migration time so retention gives them a full window
        # from upgrade instead of treating unknown age as infinitely old.
        db.execute(
            "UPDATE turn_results SET recorded_at=? WHERE recorded_at IS NULL",
            (utcnow(),),
        )
        # Per-turn token usage from thread/tokenUsage/updated: the last
        # response's input size against the model context window is the
        # occupancy signal a future compaction trigger reads; totals are
        # cumulative thread usage at that turn.
        for column in (
            "usage_input_tokens",
            "usage_output_tokens",
            "usage_total_tokens",
            "context_window",
        ):
            if column not in turn_columns:
                db.execute(f"ALTER TABLE turn_results ADD COLUMN {column} INTEGER")
        # Prune events link each synthesized thread to its source so the
        # audit ledger can walk a conversation across prunes (ADR-0007).
        db.execute("""
            CREATE TABLE IF NOT EXISTS prune_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
                source_thread_id TEXT NOT NULL, new_thread_id TEXT NOT NULL,
                turns_total INTEGER NOT NULL, turns_pruned INTEGER NOT NULL,
                tool_pairs_removed INTEGER NOT NULL,
                reasoning_removed INTEGER NOT NULL,
                commentary_removed INTEGER NOT NULL,
                estimated_tokens_before INTEGER NOT NULL,
                estimated_tokens_after INTEGER NOT NULL,
                created TEXT NOT NULL
            )
        """)
        # Native threads allocated server-side but rejected for duplicate
        # ownership; durable so a restart does not forget they exist.
        db.execute("""
            CREATE TABLE IF NOT EXISTS orphaned_threads (
                thread_id TEXT PRIMARY KEY, workspace TEXT NOT NULL,
                runtime_url TEXT NOT NULL, state TEXT NOT NULL,
                first_seen TEXT NOT NULL, last_seen TEXT NOT NULL
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS jobs_workflow_idx ON jobs(workflow,kind,created,id)")
        db.execute(
            "CREATE INDEX IF NOT EXISTS jobs_session_state_idx ON jobs(session,state,due,created)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS jobs_conversation_idx ON jobs(session,created,id) "
            "WHERE kind!='superseded'"
        )
        # Managed sessions (formerly SessionRepository.__init__), including the
        # restart recovery that marks interrupted creations uncertain.
        db.execute("""
            CREATE TABLE IF NOT EXISTS managed_sessions (
                id TEXT PRIMARY KEY, name TEXT NOT NULL,
                workspace_id TEXT NOT NULL, root TEXT NOT NULL,
                runtime_url TEXT NOT NULL, thread_id TEXT UNIQUE,
                state TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL
            )
        """)
        if not any(
            row[1] == "selection" for row in db.execute("PRAGMA table_info(managed_sessions)")
        ):
            db.execute(
                "ALTER TABLE managed_sessions ADD COLUMN selection TEXT NOT NULL DEFAULT '{}'"
            )
        if not any(
            row[1] == "recovery_error" for row in db.execute("PRAGMA table_info(managed_sessions)")
        ):
            db.execute("ALTER TABLE managed_sessions ADD COLUMN recovery_error TEXT")
        db.execute(
            "UPDATE managed_sessions SET state='uncertain',updated=? WHERE state='creating'",
            (utcnow(),),
        )
        # Dynamic workflows (formerly WorkflowRepository.__init__), including recovery.
        db.executescript("""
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
            row[1] == "selection" for row in db.execute("PRAGMA table_info(dynamic_workflows)")
        ):
            db.execute(
                "ALTER TABLE dynamic_workflows ADD COLUMN selection TEXT NOT NULL DEFAULT '{}'"
            )
        if not any(row[1] == "plan" for row in db.execute("PRAGMA table_info(dynamic_workflows)")):
            db.execute("ALTER TABLE dynamic_workflows ADD COLUMN plan TEXT")
        if not any(
            row[1] == "execution_mode" for row in db.execute("PRAGMA table_info(dynamic_workflows)")
        ):
            db.execute(
                "ALTER TABLE dynamic_workflows ADD COLUMN execution_mode "
                "TEXT NOT NULL DEFAULT 'read-only'"
            )
        # Existing rows have unknown runtime provenance; do not invent it on migration.
        if not any(
            row[1] == "runtime_url" for row in db.execute("PRAGMA table_info(dynamic_workflows)")
        ):
            db.execute("ALTER TABLE dynamic_workflows ADD COLUMN runtime_url TEXT")
        if not any(
            row[1] == "recovery_error" for row in db.execute("PRAGMA table_info(thread_provisions)")
        ):
            db.execute("ALTER TABLE thread_provisions ADD COLUMN recovery_error TEXT")
        db.execute(
            "UPDATE dynamic_workflows SET state='uncertain',updated=? WHERE id IN "
            "(SELECT workflow FROM thread_provisions WHERE state='creating')",
            (utcnow(),),
        )
        db.execute("UPDATE thread_provisions SET state='uncertain' WHERE state='creating'")
        # Turn evidence (formerly EvidenceRepository.__init__), including recovery.
        db.execute("""
            CREATE TABLE IF NOT EXISTS turn_evidence (
                thread_id TEXT NOT NULL, turn_id TEXT NOT NULL, turn_status TEXT NOT NULL,
                state TEXT NOT NULL, item_id TEXT, selection TEXT, text TEXT, digest TEXT,
                truncated INTEGER NOT NULL DEFAULT 0, updated TEXT NOT NULL,
                PRIMARY KEY(thread_id,turn_id)
            )
        """)
        db.execute(
            "UPDATE turn_evidence SET state='unavailable',updated=? WHERE state='queued'",
            (utcnow(),),
        )
        # Approval audit (formerly ApprovalAuditRepository.__init__), including recovery.
        db.execute("""
            CREATE TABLE IF NOT EXISTS approval_requests (
                id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, turn_id TEXT NOT NULL,
                method TEXT NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL,
                decision TEXT, created TEXT NOT NULL, resolved TEXT
            )
        """)
        db.execute(
            "UPDATE approval_requests SET state='disconnected', resolved=? "
            "WHERE state IN ('pending','decided')",
            (utcnow(),),
        )
        db.execute(
            "UPDATE approval_requests SET state='uncertain', resolved=? WHERE state='sending'",
            (utcnow(),),
        )
        # Profiles, planning and plan revisions (formerly their repositories' __init__).
        db.execute("""
            CREATE TABLE IF NOT EXISTS profile_revisions (
                id TEXT NOT NULL, revision INTEGER NOT NULL, kind TEXT NOT NULL,
                name TEXT NOT NULL, content TEXT NOT NULL, updated TEXT NOT NULL,
                PRIMARY KEY(id,revision)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS planning_requests (
                id TEXT PRIMARY KEY, request TEXT NOT NULL, created TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS plan_revisions (
                workflow TEXT NOT NULL, revision INTEGER NOT NULL,
                request_id TEXT NOT NULL UNIQUE, request TEXT NOT NULL,
                plan TEXT NOT NULL, evidence TEXT NOT NULL, created TEXT NOT NULL,
                PRIMARY KEY(workflow,revision)
            )
        """)
        db.commit()

    @contextmanager
    def transaction(self, *, immediate: bool = False) -> Iterator[None]:
        """Own the atomic write boundary spanning repositories on this connection."""
        if self.db.in_transaction:
            # A repository joining a caller's transaction must never commit it.
            self.db.execute("SAVEPOINT buddy_nested")
            try:
                yield
            except BaseException:
                # The savepoint may already be gone if the failure rolled back
                # the whole transaction; cleanup must never mask the original
                # exception, whose classification callers rely on.
                try:
                    self.db.execute("ROLLBACK TO SAVEPOINT buddy_nested")
                except sqlite3.Error:
                    pass
                try:
                    self.db.execute("RELEASE SAVEPOINT buddy_nested")
                except sqlite3.Error:
                    pass
                raise
            else:
                self.db.execute("RELEASE SAVEPOINT buddy_nested")
            return
        with self.db:
            self.db.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield

    def close(self) -> None:
        """Release the owned SQLite connection."""
        self.db.close()
