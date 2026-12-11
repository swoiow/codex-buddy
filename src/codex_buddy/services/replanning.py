"""Versioned evidence-based revisions at an explicit durable dispatch boundary."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from codex_buddy.domain.composition import CompletionPolicy, SuperTeam
from codex_buddy.domain.errors import PolicyAuthorityError, RevisionConflict, WorkspaceError
from codex_buddy.domain.jobs import JobKind, JobRecord, JobRequest, JobState
from codex_buddy.domain.revision import (
    MAX_REVISIONS,
    RevisionAction,
    RevisionControl,
    RevisionEvidence,
    RevisionRequest,
)
from codex_buddy.domain.team import compile_team, workflow_job_id
from codex_buddy.domain.workflows import MAX_PENDING_THREADS, WorkflowRecord
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.storage.revisions import RevisionRepository
from codex_buddy.wire import encode, project


MAX_STAGE_IDENTITIES = 128


@dataclass(frozen=True, slots=True, kw_only=True)
class RevisionContext:
    """Current authorization and its exact persisted stage set."""

    workflow: WorkflowRecord
    plan: SuperTeam
    revision: int
    stages: dict[str, JobRecord]


class Replanning:
    """Revise untouched stages through explicit repository and ledger contracts."""

    def __init__(
        self,
        jobs: Jobs,
        revisions: RevisionRepository,
        transaction: Callable[..., AbstractContextManager[None]],
        provisioning: ThreadProvisioning,
    ) -> None:
        """Bind the ledger, revision store, transaction scope and provisioning.

        Every collaborator is named here; provisioning is used only through
        its public facade (workflow record, allocations, authority, holds),
        never by extracting its internals.
        """
        self.jobs = jobs
        self.repository = revisions
        self.transaction = transaction
        self.provisioning = provisioning

    def _context(self, workflow: UUID) -> RevisionContext:
        row = self.provisioning.workflow_record(str(workflow))
        if row is None or row.state != "submitted" or row.plan is None:
            raise RevisionConflict("A submitted execution plan is required")
        team, revision = self.provisioning.load_effective_team(str(workflow), row.plan)
        if team is None:
            raise RevisionConflict("Missing authorized plan")
        rows = self.jobs.workflow_records(workflow)
        if any(item.kind is JobKind.SUMMARY for item in rows):
            raise RevisionConflict("A workflow with a summary cannot be revised")
        stages = {
            item.assignment.assignment_id: item
            for item in rows
            if item.kind is JobKind.TASK and item.assignment is not None
        }
        if set(stages) != {item.id for item in team.composition.assignments}:
            raise RevisionConflict("Plan ledger mismatch")
        return RevisionContext(workflow=row, plan=team, revision=revision, stages=stages)

    def _boundary(self, stages: dict[str, JobRecord]) -> str:
        return sha256(encode(tuple(stages.values())).encode()).hexdigest()

    def _safe(self, stages: dict[str, JobRecord]) -> bool:
        return any(
            item.state is JobState.ACCEPTED and item.completion_policy is CompletionPolicy.MANUAL
            for item in stages.values()
        ) and all(
            (item.state is JobState.QUEUED and not item.turn and not item.evidence)
            or (item.state is JobState.ACCEPTED and item.turn and item.evidence)
            for item in stages.values()
        )

    def read(self, workflow: UUID) -> dict[str, object]:
        """Project the current authorization, revision boundary and evidence."""
        context = self._context(workflow)
        row, plan, revision, stages = (
            context.workflow,
            context.plan,
            context.revision,
            context.stages,
        )
        held = self.provisioning.held(str(row.id))
        authorized = True
        try:
            self.provisioning.authorize_revision(row, plan)
        except (RevisionConflict, PolicyAuthorityError, WorkspaceError):
            authorized = False
        return {
            "plan": project(plan),
            "revision": revision,
            "held": held,
            "boundary": self._boundary(stages),
            "can_revise": held and authorized and self._safe(stages) and revision < MAX_REVISIONS,
            "can_resume": held and authorized,
            "stages": [
                {
                    "id": key,
                    "job_id": str(item.id),
                    "state": item.state.value,
                    "turn": item.turn,
                    "evidence": item.evidence if item.state is JobState.ACCEPTED else None,
                }
                for key, item in stages.items()
            ],
            "history": [
                {"revision": 1, "created": row.created, "reason": "Original authorization"},
                *[
                    {
                        "revision": item.revision,
                        "created": item.created,
                        "reason": item.request.reason,
                    }
                    for item in self.repository.list(workflow)
                ],
            ],
        }

    def history(self, workflow: UUID, revision: int) -> dict[str, object] | None:
        """Read an exact immutable authorization snapshot, even after summary."""
        original = self.provisioning.read_plan(str(workflow))
        if original is None:
            return None
        if revision == 1:
            return {"revision": 1, "plan": original["plan"], "evidence": [], "request": None}
        record = self.repository.get(workflow, revision)
        if record is None:
            return None
        return {
            "revision": revision,
            "plan": project(record.plan),
            "evidence": project(record.evidence),
            "request": project(record.request),
        }

    def control(self, workflow: UUID, command: RevisionControl) -> dict[str, object]:
        """Hold future claims or explicitly resume the current authorized graph."""
        with self.transaction(immediate=True):
            context = self._context(workflow)
            if context.revision != command.expected_revision:
                raise RevisionConflict("Revision changed")
            if command.action is RevisionAction.HOLD:
                self.jobs.set_workflow_hold(str(workflow), True)
            else:
                self.provisioning.authorize_revision(context.workflow, context.plan)
                self.jobs.set_workflow_hold(str(workflow), False)
        return self.read(workflow)

    def apply(self, workflow: UUID, command: RevisionRequest) -> dict[str, object]:
        """Append a revision and atomically change only queued assignment identities."""
        key = str(workflow)
        with self.transaction(immediate=True):
            replay = self.repository.by_request(command.id)
            if replay is not None:
                if replay.workflow != workflow or replay.request != command:
                    raise RevisionConflict("Revision identity conflict")
                return self.read(workflow)
            context = self._context(workflow)
            row, plan, revision, stages = (
                context.workflow,
                context.plan,
                context.revision,
                context.stages,
            )
            if (
                revision != command.expected_revision
                or revision >= MAX_REVISIONS
                or not self.provisioning.held(key)
                or not self._safe(stages)
                or command.boundary != self._boundary(stages)
            ):
                raise RevisionConflict("Revision requires current held, accepted boundary")
            self.provisioning.authorize_revision(row, plan)
            accepted = {
                name: item for name, item in stages.items() if item.state is JobState.ACCEPTED
            }
            revised = plan.revise_assignments(command.assignments, immutable_ids=accepted)
            manifest = compile_team(revised)
            old = {item.id: item for item in plan.composition.assignments}
            new = {item.id: item for item in revised.composition.assignments}
            allocated = {
                item.step: item.thread_id
                for item in self.provisioning.allocations(key)
                if item.state == "ready" and item.thread_id is not None
            }
            if set(allocated) != {item.id for item in plan.composition.agents}:
                raise RevisionConflict("Agent allocation mismatch")
            added = set(new) - set(old)
            if self.jobs.workflow_count(workflow) + len(added) > MAX_STAGE_IDENTITIES:
                raise RevisionConflict("Historical stage budget exceeded")
            ids = {name: workflow_job_id(plan.id, name) for name in new}
            if any(self.jobs.get_record(ids[name]) for name in added):
                raise RevisionConflict("A removed stage identity cannot be reused")
            metadata = revised.composition.assignment_metadata()
            for name in set(old) - set(new):
                self.jobs.supersede_queued(str(stages[name].id), revision=revision + 1)
            for step in manifest.steps:
                name = step.id
                if name in accepted:
                    continue
                session = allocated[new[name].agent_id]
                deps = tuple(ids[dep] for dep in step.depends_on)
                if name in stages:
                    self.jobs.revise_queued(
                        str(ids[name]),
                        session=session,
                        prompt=step.prompt,
                        dependencies=[str(dep) for dep in deps],
                        assignment=metadata[name],
                    )
                else:
                    self.jobs.enqueue(
                        JobRequest(
                            id=ids[name],
                            session=session,
                            workflow=plan.id,
                            prompt=step.prompt,
                            depends_on=deps,
                            assignment=metadata[name],
                        ),
                        commit=False,
                    )
            if self.provisioning.capacity_used() > MAX_PENDING_THREADS:
                raise RevisionConflict("Reactivated agent capacity exceeded")
            evidence = tuple(
                RevisionEvidence(
                    assignment_id=name, job_id=item.id, turn=item.turn, evidence=item.evidence
                )
                for name, item in accepted.items()
            )
            self.repository.insert(workflow, revision + 1, command, revised, evidence)
        return self.read(workflow)
