"""Business rules and durable dispatch orchestration."""

import logging
from collections.abc import Callable
from contextlib import nullcontext
from uuid import UUID

from codex_buddy.clock import utcnow
from codex_buddy.domain.composition import AssignmentMetadata, FailurePolicy
from codex_buddy.domain.errors import InputError, JobConflict
from codex_buddy.domain.events import TurnUsage
from codex_buddy.domain.jobs import (
    EvidenceReader,
    HandoffRecord,
    HandoffResult,
    JobKind,
    JobRecord,
    JobRequest,
    JobState,
    JobTransport,
)
from codex_buddy.storage.database import Database
from codex_buddy.wire import project


log = logging.getLogger(__name__)


class Jobs:
    """Decide job authority, dependencies and state transitions independently of SQL."""

    def __init__(self, store: Database) -> None:
        """Bind the ledger repository and recover ambiguous dispatches."""
        self.transaction = store.transaction
        self.job_repository = store.jobs
        self._enqueue_listeners: list[Callable[[JobRequest], None]] = []
        self.recover()

    def on_enqueue(self, listener: Callable[[JobRequest], None]) -> None:
        """Register a synchronous observer signalled after each enqueue.

        Observers run on the caller's thread once the job is durable; for
        ``commit=False`` that is still inside the caller's transaction, so
        an observer must only signal (e.g. set a Future), never read the
        ledger. A failing observer never fails the enqueue: the job is
        already durable and observers keep their own fallback.
        """
        self._enqueue_listeners.append(listener)

    def _notify_enqueue(self, request: JobRequest) -> None:
        """Signal enqueue observers without letting one break the ledger."""
        for listener in self._enqueue_listeners:
            try:
                listener(request)
            except Exception as exc:
                # Counts/types only: session ids are operator data.
                log.error("jobs.enqueue_listener_failed error=%s", type(exc).__name__)

    def recover(self, transport: JobTransport | None = None, session: str | None = None) -> None:
        """Mark interrupted dispatches uncertain instead of repeating them."""
        with self.transaction():
            self.job_repository.recover(transport, session)

    def get_record(self, key: UUID) -> JobRecord | None:
        """Return a domain job by its established identity."""
        return self.job_repository.get(key)

    def get(self, key: str) -> dict[str, object] | None:
        """Project one job for existing wire consumers."""
        record = self.job_repository.lookup(key)
        return project(record) if record is not None else None

    def list(self) -> list[dict[str, object]]:
        """Return the bounded queue snapshot."""
        return project(self.job_repository.recent())

    def enqueue(self, request: JobRequest, *, commit: bool = True) -> dict[str, object]:
        """Enforce immutable job identity and predecessor authority before persistence."""
        with self.transaction() if commit else nullcontext():
            old = self.job_repository.get(request.id)
            if old is not None:
                if (
                    old.session,
                    old.transport,
                    old.role,
                    old.prompt,
                    old.dependencies,
                    old.after_turn,
                    old.workflow,
                    old.completion_policy,
                    old.kind,
                    old.assignment,
                    old.selection,
                    old.continuation_of,
                    old.continuation_chain,
                ) != (
                    request.session,
                    request.transport,
                    request.role,
                    request.prompt,
                    request.depends_on,
                    request.after_turn,
                    request.workflow,
                    request.effective_completion_policy,
                    request.kind,
                    request.assignment,
                    request.selection,
                    request.continuation_of,
                    request.continuation_chain,
                ) or (request.due is not None and old.due != request.due.isoformat()):
                    raise JobConflict("Idempotency conflict")
                result = project(old)
            else:
                for dependency in request.depends_on:
                    previous = self.job_repository.get(dependency)
                    if (
                        previous is None
                        or previous.kind in (JobKind.PLANNER, JobKind.SUPERSEDED)
                        or (previous.session != request.session and request.workflow is None)
                        or (request.workflow is not None and previous.workflow != request.workflow)
                    ):
                        raise JobConflict("Dependency must belong to the same workflow or session")
                due = request.due.isoformat() if request.due is not None else utcnow()
                result = project(self.job_repository.insert(request, due))
        # Signal only after the write scope closes; an idempotent replay
        # signals too, since the job it names is claimable either way.
        self._notify_enqueue(request)
        return result

    def enqueue_workflow(
        self,
        workflow: UUID,
        entries: tuple[JobRequest, ...],
        *,
        commit: bool = True,
    ) -> list[dict[str, object]]:
        """Submit one immutable job set inside the caller's transaction."""
        ids = {item.id for item in entries}
        with self.transaction() if commit else nullcontext():
            existing = self.job_repository.task_ids(workflow)
            if existing and existing != ids:
                raise JobConflict("A submitted workflow cannot change its step set")
            if len(ids) != len(entries) or any(
                item.workflow != workflow or item.kind is not JobKind.TASK for item in entries
            ):
                raise JobConflict("Invalid workflow job set")
            return [self.enqueue(item, commit=False) for item in entries]

    def workflow_count(self, workflow: UUID) -> int:
        """Return the durable historical identity count."""
        return self.job_repository.workflow_count(workflow)

    def workflow_records(self, workflow: UUID) -> tuple[JobRecord, ...]:
        """Return domain job records with restored UUIDs and state."""
        return self.job_repository.read(str(workflow))

    def workflow_jobs(self, workflow: str) -> list[dict[str, object]]:
        """Project the workflow ledger for existing wire consumers."""
        return project(self.job_repository.read(workflow))

    def failure_policy(self, workflow: str | None) -> FailurePolicy | None:
        """Read the authorized policy; legacy workflows have no automatic failure handling."""
        return self.job_repository.failure_policy(workflow)

    def authorize_failure_policy(self, workflow: str, policy: FailurePolicy | None) -> None:
        """Compile the immutable plan policy in the same transaction as job submission."""
        if policy is not None:
            self.job_repository.insert_policy(workflow, policy)
            if self.failure_policy(workflow) is not policy:
                raise JobConflict("Workflow failure policy conflict")

    def _settle_failure(self, workflow: str | None) -> None:
        policy = self.failure_policy(workflow)
        if policy is None or workflow is None:
            return
        sources = [row for row in self.job_repository.read(workflow) if row.kind is JobKind.TASK]
        failed = {row.id for row in sources if row.state in (JobState.FAILED, JobState.CANCELLED)}
        if not failed:
            return
        while True:
            cancelled = {
                row.id
                for row in sources
                if row.state is JobState.QUEUED
                and row.id not in failed
                and (policy is FailurePolicy.STOP_PENDING or failed.intersection(row.dependencies))
            }
            if not cancelled:
                break
            for key in cancelled:
                self.job_repository.cancel_queued(
                    key, "Not dispatched under authorized failure policy: " + policy.value
                )
            failed.update(cancelled)

    def handoff(
        self,
        job: JobRecord,
        evidence: EvidenceReader | None = None,
        *,
        capture_text: bool = False,
    ) -> tuple[HandoffRecord, ...]:
        """Read predecessor identities, review evidence and bounded runtime results."""
        result: list[HandoffRecord] = []
        limit = 16000 // max(1, len(job.dependencies))
        for key in job.dependencies:
            predecessor = self.job_repository.get(key)
            if predecessor is None:
                raise JobConflict("Missing predecessor")
            runtime = None
            thread = None
            turn = None
            if evidence is not None and predecessor.turn:
                thread = predecessor.session
                turn = predecessor.turn
                projection = evidence.read(thread, turn, capture_text=capture_text)
                if projection is not None:
                    text = projection.text
                    runtime = HandoffResult(
                        state=projection.state,
                        turn_status=projection.turn_status,
                        selection=projection.selection,
                        text=text[:limit] if text is not None else None,
                        digest=projection.digest,
                        truncated=bool(projection.truncated or (text and len(text) > limit)),
                    )
            result.append(
                HandoffRecord(
                    job_id=predecessor.id,
                    role=predecessor.role,
                    evidence=predecessor.evidence,
                    completion_policy=predecessor.completion_policy,
                    assignment=predecessor.assignment,
                    thread_id=thread,
                    turn_id=turn,
                    result=runtime,
                )
            )
        return tuple(result)

    def workflow_held(self, workflow: str | None) -> bool:
        """Read the durable dispatch gate."""
        return self.job_repository.held(workflow)

    def set_workflow_hold(self, workflow: str, held: bool) -> None:
        """Change the gate inside the caller's revision transaction."""
        self.job_repository.set_hold(workflow, held)

    def _require_queued_revision(self, key: str) -> None:
        row = self.job_repository.lookup(key)
        if (
            row is None
            or row.kind is not JobKind.TASK
            or not self.workflow_held(str(row.workflow) if row.workflow is not None else None)
            or row.state is not JobState.QUEUED
            or row.turn is not None
            or row.evidence is not None
        ):
            raise JobConflict("Revision requires an untouched queued job")

    def supersede_queued(self, key: str, *, revision: int) -> None:
        """Cancel a replaced assignment inside the existing revision transaction."""
        self._require_queued_revision(key)
        if not self.job_repository.supersede(key, revision):
            raise JobConflict("Queued job changed during revision")

    def revise_queued(
        self,
        key: str,
        *,
        session: str,
        prompt: str,
        dependencies: list[str],
        assignment: AssignmentMetadata,
    ) -> None:
        """Replace future work without changing executed history."""
        self._require_queued_revision(key)
        if not self.job_repository.revise(key, session, prompt, dependencies, assignment):
            raise JobConflict("Queued job changed during revision")

    def job_for_turn(self, session: str, turn: str) -> JobRecord | None:
        """Return the ledger job bound to one exact runtime turn."""
        return self.job_repository.job_for_turn(session, turn)

    def has_queued(self, session: str, transport: JobTransport) -> bool:
        """Whether authorized work already waits for this session/channel."""
        return self.job_repository.has_queued(session, transport)

    def hook_available(self, session: str, turn: str) -> bool:
        """Whether the ledger permits a new exact-predecessor Hook claim."""
        return not self.job_repository.session_busy(
            session
        ) and not self.job_repository.predecessor_consumed(session, turn)

    def claim(
        self,
        session: str,
        transport: JobTransport | str,
        after_turn: str | None = None,
        *,
        evidence: EvidenceReader | None = None,
    ) -> JobRecord | None:
        """Authorize and durably claim one dependency-ready job."""
        channel = JobTransport(transport)
        with self.transaction(immediate=True):
            if self.job_repository.session_busy(session):
                return None
            if channel is JobTransport.HOOK and self.job_repository.predecessor_consumed(
                session, after_turn
            ):
                return None
            for job in self.job_repository.candidates(session, channel, after_turn, utcnow()):
                predecessors = tuple(self.job_repository.get(key) for key in job.dependencies)
                if not all(
                    item is not None and item.state is JobState.ACCEPTED for item in predecessors
                ):
                    continue
                if evidence is not None and any(
                    item is not None
                    and item.turn
                    and (projection := evidence.read(item.session, item.turn))
                    and projection.state == "queued"
                    for item in predecessors
                ):
                    continue
                state = JobState.UNCERTAIN if channel is JobTransport.HOOK else JobState.DISPATCHING
                return self.job_repository.claim(job.id, state)
        return None

    def uncertain(self, key: str) -> None:
        """Mark a possibly delivered job as requiring reconciliation."""
        with self.transaction():
            self.job_repository.uncertain(key)

    def bind(self, key: str, turn: str) -> None:
        """Associate a claimed job with the returned runtime turn ID."""
        if not isinstance(turn, str) or not turn:
            raise JobConflict("Missing turn identity")
        with self.transaction():
            record = self.job_repository.bind(key, turn)
            result = self.job_repository.turn_result(record.session, turn)
            if result is not None:
                self._finish(record.session, turn, *result)

    def _finish(
        self,
        session: str,
        turn: str,
        status: str,
        error_message: str | None = None,
        error_info: str | None = None,
    ) -> None:
        state = {
            "completed": JobState.VERIFYING,
            "failed": JobState.FAILED,
            "interrupted": JobState.FAILED,
        }.get(status, JobState.UNCERTAIN)
        if status == "completed":
            self.job_repository.accept_runtime(
                session,
                turn,
                "Runtime completed under explicit operator policy; "
                "no business acceptance or artifact verification.",
            )
        self.job_repository.finish(session, turn, state, error_message, error_info)
        if state is JobState.FAILED:
            for workflow in self.job_repository.affected_workflows(session, turn):
                self._settle_failure(workflow)

    def record_error(
        self,
        session: str,
        turn: str,
        error_message: str | None,
        error_info: str | None,
    ) -> None:
        """Persist a native error without deciding the turn's terminal state."""
        with self.transaction():
            self.job_repository.record_error(session, turn, error_message, error_info)

    def record_usage(self, session: str, turn: str, usage: TurnUsage) -> bool:
        """Persist per-turn token usage; False when no turn result exists yet."""
        with self.transaction():
            return self.job_repository.record_usage(
                session,
                turn,
                usage.input_tokens,
                usage.output_tokens,
                usage.total_tokens,
                usage.context_window,
            )

    def completed(
        self,
        session: str,
        turn: str,
        status: str,
        error_message: str | None = None,
        error_info: str | None = None,
        usage: TurnUsage | None = None,
    ) -> None:
        """Apply the first durable terminal notification under its completion policy."""
        with self.transaction():
            observed = self.job_repository.record_turn(
                session,
                turn,
                status if isinstance(status, str) else "unknown",
                error_message,
                error_info,
            )
            if usage is not None:
                self.job_repository.record_usage(
                    session,
                    turn,
                    usage.input_tokens,
                    usage.output_tokens,
                    usage.total_tokens,
                    usage.context_window,
                )
            self._finish(session, turn, *observed)

    def review(self, key: str, decision: JobState | str, evidence: str) -> dict[str, object]:
        """Apply an explicit operator decision supported by evidence."""
        with self.transaction():
            row = self.job_repository.lookup(key)
            try:
                state = JobState(decision)
            except ValueError as exc:
                raise InputError("Invalid review decision") from exc
            if row is None:
                raise JobConflict("Unknown job")
            if not isinstance(evidence, str) or not 0 < len(evidence.strip()) <= 4000:
                raise InputError("Invalid review evidence")
            permitted = (
                row.state in (JobState.VERIFYING, JobState.UNCERTAIN)
                and state in (JobState.ACCEPTED, JobState.FAILED)
            ) or (row.state is JobState.QUEUED and state is JobState.CANCELLED)
            if not permitted:
                raise JobConflict("Review requires valid state and evidence")
            updated = self.job_repository.review(key, state, evidence)
            if row.kind is JobKind.TASK and state in (JobState.FAILED, JobState.CANCELLED):
                self._settle_failure(str(row.workflow) if row.workflow is not None else None)
            return project(updated)
