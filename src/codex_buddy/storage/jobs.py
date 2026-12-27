"""SQLite dispatch ledger and row restoration."""

from sqlite3 import Connection, Row
from uuid import UUID

from cells import json

from codex_buddy.clock import utcnow
from codex_buddy.domain.composition import (
    AssignmentMetadata,
    CompletionPolicy,
    FailurePolicy,
    ModelChoice,
)
from codex_buddy.domain.conversations import ConversationCursor
from codex_buddy.domain.errors import JobConflict
from codex_buddy.domain.jobs import JobKind, JobRecord, JobRequest, JobState, JobTransport
from codex_buddy.domain.models import ModelSelection
from codex_buddy.wire import encode


class JobRepository:
    """Own all job ledger SQL and restore canonical records; never decide business policy."""

    def __init__(self, db: Connection) -> None:
        """Bind the existing ledger connection without a second transaction owner.

        Schema, migrations and indexes are owned by Database.initialize() at
        startup; this constructor must never commit or write.
        """
        self.db = db

    @staticmethod
    def restore(row: Row) -> JobRecord:
        """Restore persisted job fields and their domain identities."""
        assignment = None
        if row["assignment"] is not None:
            metadata = json.loads(row["assignment"])
            assignment = AssignmentMetadata(
                **(
                    metadata
                    | {"completion_policy": CompletionPolicy(metadata["completion_policy"])}
                )
            )
        return JobRecord(
            id=UUID(row["id"]),
            session=row["session"],
            transport=JobTransport(row["transport"]),
            role=row["role"],
            prompt=row["prompt"],
            due=row["due"],
            dependencies=tuple(UUID(key) for key in json.loads(row["dependencies"])),
            after_turn=row["after_turn"],
            state=JobState(row["state"]),
            turn=row["turn"],
            evidence=row["evidence"],
            created=row["created"],
            workflow=UUID(row["workflow"]) if row["workflow"] is not None else None,
            completion_policy=CompletionPolicy(row["completion_policy"]),
            kind=JobKind(row["kind"]),
            assignment=assignment,
            selection=(
                ModelChoice.INHERIT
                if row["selection"] is None
                else ModelSelection.from_payload(json.loads(row["selection"]))
                or ModelChoice.NATIVE_DEFAULT
            ),
            error_message=row["error_message"],
            error_info=row["error_info"],
            continuation_of=UUID(row["continuation_of"]) if row["continuation_of"] else None,
            continuation_chain=row["continuation_chain"],
        )

    def get(self, key: UUID) -> JobRecord | None:
        """Restore one job at the SQLite boundary."""
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (str(key),)).fetchone()
        return self.restore(row) if row is not None else None

    def read(self, key: str) -> tuple[JobRecord, ...]:
        """Read one complete bounded workflow, independently of the recent queue."""
        return tuple(
            self.restore(row)
            for row in self.db.execute(
                "SELECT * FROM jobs WHERE workflow=? AND kind!='superseded' "
                "ORDER BY created,id LIMIT 34",
                (key,),
            )
        )

    def recent(self) -> tuple[JobRecord, ...]:
        """Restore the bounded recent non-superseded queue."""
        return tuple(
            self.restore(row)
            for row in self.db.execute(
                "SELECT * FROM jobs WHERE kind!='superseded' ORDER BY created DESC LIMIT 200"
            )
        )

    def lookup(self, key: str) -> JobRecord | None:
        """Look up a textual external identity at the persistence boundary."""
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
        return self.restore(row) if row is not None else None

    def conversation(
        self,
        thread_id: str,
        limit: int,
        before: ConversationCursor | None,
    ) -> tuple[JobRecord, ...]:
        """Read descending non-superseded jobs with an exclusive stable keyset boundary."""
        boundary = " AND (created,id)<(?,?)" if before is not None else ""
        parameters = (
            (thread_id, before.created, str(before.job_id), limit)
            if before is not None
            else (thread_id, limit)
        )
        return tuple(
            self.restore(row)
            for row in self.db.execute(
                "SELECT * FROM jobs WHERE session=? AND kind!='superseded'"
                + boundary
                + " ORDER BY created DESC,id DESC LIMIT ?",
                parameters,
            )
        )

    def recover(self, transport: JobTransport | None, session: str | None) -> None:
        """Persist uncertainty for interrupted dispatches in the selected scope."""
        self.db.execute(
            "UPDATE jobs SET state='uncertain' "
            "WHERE state IN ('dispatching','running') "
            "AND (? IS NULL OR transport=?) AND (? IS NULL OR session=?)",
            (transport, transport, session, session),
        )

    def insert(self, request: JobRequest, due: str) -> JobRecord:
        """Insert the validated creation record inside the caller's transaction."""
        self.db.execute(
            "INSERT INTO jobs(id,session,transport,role,prompt,due,dependencies,"
            "after_turn,state,turn,evidence,created,workflow,completion_policy,kind,assignment,"
            "selection,continuation_of,continuation_chain) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                str(request.id),
                request.session,
                request.transport.value,
                request.role,
                request.prompt,
                due,
                encode(request.depends_on),
                request.after_turn,
                JobState.QUEUED.value,
                None,
                None,
                utcnow(),
                str(request.workflow) if request.workflow is not None else None,
                request.effective_completion_policy.value,
                request.kind.value,
                encode(request.assignment) if request.assignment is not None else None,
                None
                if request.selection is ModelChoice.INHERIT
                else "{}"
                if request.selection is ModelChoice.NATIVE_DEFAULT
                else encode(request.selection),
                str(request.continuation_of) if request.continuation_of is not None else None,
                request.continuation_chain,
            ),
        )
        record = self.get(request.id)
        if record is None:
            raise RuntimeError("Inserted job is missing")
        return record

    def workflow_count(self, workflow: UUID) -> int:
        """Count all historical job identities for the workflow."""
        return self.db.execute(
            "SELECT COUNT(*) FROM jobs WHERE workflow=?", (str(workflow),)
        ).fetchone()[0]

    def task_ids(self, workflow: UUID) -> set[UUID]:
        """Read the exact submitted task identity set."""
        return {
            UUID(row["id"])
            for row in self.db.execute(
                "SELECT id FROM jobs WHERE workflow=? AND kind='task'", (str(workflow),)
            )
        }

    def failure_policy(self, workflow: str | None) -> FailurePolicy | None:
        """Restore the stored workflow failure policy."""
        row = self.db.execute(
            "SELECT policy FROM workflow_failure_policies WHERE workflow=?", (workflow,)
        ).fetchone()
        return FailurePolicy(row["policy"]) if row else None

    def insert_policy(self, workflow: str, policy: FailurePolicy) -> None:
        """Write the immutable policy without replacing an existing value."""
        self.db.execute(
            "INSERT OR IGNORE INTO workflow_failure_policies VALUES(?,?)", (workflow, policy.value)
        )

    def held(self, workflow: str | None) -> bool:
        """Read the persisted workflow hold."""
        return (
            self.db.execute("SELECT 1 FROM workflow_holds WHERE workflow=?", (workflow,)).fetchone()
            is not None
        )

    def set_hold(self, workflow: str, held: bool) -> None:
        """Persist the selected dispatch gate."""
        if held:
            self.db.execute("INSERT OR IGNORE INTO workflow_holds VALUES(?)", (workflow,))
        else:
            self.db.execute("DELETE FROM workflow_holds WHERE workflow=?", (workflow,))

    def cancel_queued(self, key: UUID, evidence: str) -> None:
        """Cancel only a still-queued record."""
        self.db.execute(
            "UPDATE jobs SET state='cancelled',evidence=? WHERE id=? AND state='queued'",
            (evidence, str(key)),
        )

    def supersede(self, key: str, revision: int) -> bool:
        """Update an untouched queued row, reporting whether it still matched."""
        result = self.db.execute(
            "UPDATE jobs SET kind='superseded',state='cancelled',evidence=? "
            "WHERE id=? AND state='queued' AND turn IS NULL",
            ("Superseded by plan revision " + str(revision), key),
        )
        return result.rowcount == 1

    def revise(
        self,
        key: str,
        session: str,
        prompt: str,
        dependencies: list[str],
        assignment: AssignmentMetadata,
    ) -> bool:
        """Update only the future assignment fields of an untouched job."""
        result = self.db.execute(
            "UPDATE jobs SET session=?,prompt=?,dependencies=?,assignment=?,"
            "completion_policy=? WHERE id=? AND state='queued' AND turn IS NULL",
            (
                session,
                prompt,
                encode(dependencies),
                encode(assignment),
                assignment.completion_policy.value,
                key,
            ),
        )
        return result.rowcount == 1

    def session_busy(self, session: str) -> bool:
        """Read whether a session has a persisted unresolved job."""
        return (
            self.db.execute(
                "SELECT 1 FROM jobs WHERE session=? "
                "AND state IN ('dispatching','running','verifying','uncertain')",
                (session,),
            ).fetchone()
            is not None
        )

    def predecessor_consumed(self, session: str, after_turn: str | None) -> bool:
        """Read whether the native predecessor has already authorized a continuation."""
        return (
            self.db.execute(
                "SELECT 1 FROM jobs WHERE session=? AND transport='hook' "
                "AND after_turn=? AND state NOT IN ('queued','cancelled')",
                (session, after_turn),
            ).fetchone()
            is not None
        )

    def job_for_turn(self, session: str, turn: str) -> JobRecord | None:
        """Restore the job bound to one exact runtime turn, when ledgered."""
        row = self.db.execute(
            "SELECT * FROM jobs WHERE session=? AND turn=? ORDER BY created,id LIMIT 1",
            (session, turn),
        ).fetchone()
        return self.restore(row) if row is not None else None

    def has_queued(self, session: str, transport: JobTransport) -> bool:
        """Whether authorized work already waits for this session/channel."""
        return (
            self.db.execute(
                "SELECT 1 FROM jobs WHERE session=? AND transport=? AND state='queued' LIMIT 1",
                (session, transport.value),
            ).fetchone()
            is not None
        )

    def candidates(
        self,
        session: str,
        transport: JobTransport,
        after_turn: str | None,
        now: str,
    ) -> tuple[JobRecord, ...]:
        """Read eligible time/hold-filtered candidates in dispatch order."""
        return tuple(
            self.restore(row)
            for row in self.db.execute(
                "SELECT * FROM jobs WHERE session=? AND transport=? AND state='queued' "
                "AND due<=? AND after_turn IS ? "
                "AND NOT EXISTS(SELECT 1 FROM workflow_holds h WHERE h.workflow=jobs.workflow) "
                "ORDER BY due,created",
                (session, transport.value, now, after_turn),
            )
        )

    def claim(self, key: UUID, state: JobState) -> JobRecord:
        """Conditionally persist the service-selected claim state."""
        result = self.db.execute(
            "UPDATE jobs SET state=? WHERE id=? AND state='queued'", (state.value, str(key))
        )
        record = self.get(key)
        if result.rowcount != 1 or record is None:
            raise JobConflict("Claim no longer available")
        return record

    def uncertain(self, key: str) -> None:
        """Persist uncertain delivery only for an unresolved dispatch."""
        self.db.execute(
            "UPDATE jobs SET state='uncertain' WHERE id=? AND state IN ('dispatching','running')",
            (key,),
        )

    def bind(self, key: str, turn: str) -> JobRecord:
        """Persist the native turn binding and restore the affected row."""
        self.db.execute(
            "UPDATE jobs SET state='running',turn=? WHERE id=? AND state='dispatching'",
            (turn, key),
        )
        record = self.lookup(key)
        if record is None:
            raise JobConflict("Unknown job binding")
        return record

    def turn_status(self, session: str, turn: str) -> str | None:
        """Read the first durable terminal notification."""
        result = self.turn_result(session, turn)
        return result[0] if result else None

    def turn_result(self, session: str, turn: str) -> tuple[str, str | None, str | None] | None:
        """Read the first terminal status and its bounded failure reason."""
        row = self.db.execute(
            "SELECT status,error_message,error_info FROM turn_results WHERE session=? AND turn=?",
            (session, turn),
        ).fetchone()
        return (row["status"], row["error_message"], row["error_info"]) if row else None

    def record_turn(
        self,
        session: str,
        turn: str,
        status: str,
        error_message: str | None = None,
        error_info: str | None = None,
    ) -> tuple[str, str | None, str | None]:
        """Persist the first terminal notification, leaving replays idempotent.

        A replay may enrich a previously detail-free terminal row, but it
        never replaces the first status or an already recorded reason.
        """
        self.db.execute(
            "INSERT OR IGNORE INTO turn_results(session,turn,status,error_message,error_info,"
            "recorded_at) VALUES(?,?,?,?,?,?)",
            (session, turn, status, error_message, error_info, utcnow()),
        )
        if error_message is not None or error_info is not None:
            self.db.execute(
                "UPDATE turn_results SET error_message=COALESCE(error_message,?), "
                "error_info=COALESCE(error_info,?) WHERE session=? AND turn=?",
                (error_message, error_info, session, turn),
            )
        observed = self.turn_result(session, turn)
        if observed is None:
            raise RuntimeError("Persisted turn result is missing")
        return observed

    def record_error(
        self,
        session: str,
        turn: str,
        error_message: str | None,
        error_info: str | None,
    ) -> None:
        """Attach a non-terminal native error to its still-running job."""
        self.db.execute(
            "UPDATE jobs SET error_message=?,error_info=? "
            "WHERE session=? AND turn=? AND state='running'",
            (error_message, error_info, session, turn),
        )

    def record_usage(
        self,
        session: str,
        turn: str,
        input_tokens: int,
        output_tokens: int,
        total_tokens: int,
        context_window: int | None,
    ) -> bool:
        """Attach token usage to an existing turn result; False if none yet."""
        result = self.db.execute(
            "UPDATE turn_results SET usage_input_tokens=?,usage_output_tokens=?,"
            "usage_total_tokens=?,context_window=COALESCE(?,context_window) "
            "WHERE session=? AND turn=?",
            (input_tokens, output_tokens, total_tokens, context_window, session, turn),
        )
        return result.rowcount == 1

    def accept_runtime(self, session: str, turn: str, evidence: str) -> None:
        """Apply acceptance only to running jobs with explicit runtime-only authority."""
        self.db.execute(
            "UPDATE jobs SET state='accepted',evidence=? "
            "WHERE session=? AND turn=? AND state='running' "
            "AND completion_policy='runtime_completed'",
            (evidence, session, turn),
        )

    def finish(
        self,
        session: str,
        turn: str,
        state: JobState,
        error_message: str | None = None,
        error_info: str | None = None,
    ) -> None:
        """Apply terminal state/reason without reopening accepted jobs."""
        self.db.execute(
            "UPDATE jobs SET state=CASE WHEN state='running' THEN ? ELSE state END, "
            "error_message=?,error_info=? WHERE session=? AND turn=? "
            "AND state IN ('running','accepted')",
            (state.value, error_message, error_info, session, turn),
        )

    def affected_workflows(self, session: str, turn: str) -> tuple[str | None, ...]:
        """Find task workflows affected by the terminal turn."""
        return tuple(
            row["workflow"]
            for row in self.db.execute(
                "SELECT DISTINCT workflow FROM jobs WHERE session=? AND turn=? AND kind='task'",
                (session, turn),
            )
        )

    def review(self, key: str, state: JobState, evidence: str) -> JobRecord:
        """Persist the review only from a state the service proved reviewable.

        The expected-source predicate is folded into the UPDATE so the check
        and the write are one atomic statement: accepted/failed reviews apply
        only to verifying/uncertain rows, cancellation only to queued rows.
        """
        sources = (
            (JobState.VERIFYING.value, JobState.UNCERTAIN.value)
            if state in (JobState.ACCEPTED, JobState.FAILED)
            else (JobState.QUEUED.value,)
            if state is JobState.CANCELLED
            else ()
        )
        if not sources:
            raise JobConflict("Review state is not reachable by review")
        result = self.db.execute(
            "UPDATE jobs SET state=?,evidence=? WHERE id=? AND state IN (?,?)"
            if len(sources) == 2
            else "UPDATE jobs SET state=?,evidence=? WHERE id=? AND state=?",
            (state.value, evidence, key, *sources),
        )
        record = self.lookup(key)
        if result.rowcount != 1 or record is None:
            raise JobConflict("Review no longer available for this job state")
        return record
