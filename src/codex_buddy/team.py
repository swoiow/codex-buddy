"""Validate team workflows and enqueue their jobs through the existing ledger."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Self
from uuid import UUID, uuid5

from .composition import (
    MAX_ASSIGNMENTS,
    MAX_PROMPT,
    AssignmentMetadata,
    SuperTeam,
    dependency_order,
)
from .jobs import ROLES, Jobs


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkflowStep:
    """Immutable executable step; validate fields at construction, not at dispatch."""

    id: str
    role: str
    prompt: str
    depends_on: tuple[str, ...] = ()
    due: datetime | None = None

    def __post_init__(self) -> None:
        """Reject invalid step inputs independently of the originating team."""
        if (
            not isinstance(self.id, str)
            or not 0 < len(self.id) <= 80
            or not isinstance(self.role, str)
            or self.role not in ROLES
            or not isinstance(self.prompt, str)
            or not 0 < len(self.prompt.strip()) <= MAX_PROMPT
        ):
            raise ValueError("Invalid step identity, role or prompt")
        if (
            not isinstance(self.depends_on, tuple)
            or any(not isinstance(dep, str) for dep in self.depends_on)
            or len(set(self.depends_on)) != len(self.depends_on)
        ):
            raise ValueError("Invalid dependency list")
        if self.due is not None:
            if self.due.tzinfo is None:
                raise ValueError("Timezone required")
            object.__setattr__(self, "due", self.due.astimezone(UTC))

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode an explicit DAG step; runtime overrides are forbidden."""
        if (
            not isinstance(data, dict)
            or {"selection", "model", "provider", "modelProvider"} & data.keys()
        ):
            raise ValueError("Invalid step or runtime override")
        deps = data.get("depends_on", [])
        if not isinstance(deps, list):
            raise ValueError("Invalid dependency list")
        return cls(
            id=data["id"],
            role=data["role"],
            prompt=data["prompt"],
            depends_on=tuple(deps),
            due=datetime.fromisoformat(data["due"]) if "due" in data else None,
        )

    def to_payload(self) -> dict[str, object]:
        """Serialize only execution fields, not domain or runtime ownership."""
        data = {
            "id": self.id,
            "role": self.role,
            "prompt": self.prompt,
            "depends_on": list(self.depends_on),
        }
        if self.due is not None:
            data["due"] = self.due.isoformat()
        return data


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkflowManifest:
    """Validated execution projection; separate from the Super Team business plan."""

    id: UUID
    steps: tuple[WorkflowStep, ...]

    def __post_init__(self) -> None:
        """Establish a deterministic, dependency-ordered immutable manifest."""
        if (
            not isinstance(self.id, UUID)
            or not isinstance(self.steps, tuple)
            or not 1 <= len(self.steps) <= MAX_ASSIGNMENTS
            or any(not isinstance(step, WorkflowStep) for step in self.steps)
        ):
            raise ValueError("Invalid workflow")
        by_id = {step.id: step for step in self.steps}
        if len(by_id) != len(self.steps):
            raise ValueError("Duplicate step identity")
        order = dependency_order({step.id: step.depends_on for step in self.steps})
        object.__setattr__(self, "steps", tuple(by_id[key] for key in order))

    @classmethod
    def from_payload(cls, data: object, *, max_steps: int = MAX_ASSIGNMENTS) -> Self:
        """Decode a raw request or stored execution projection exactly once."""
        if not isinstance(data, dict):
            raise ValueError("Invalid workflow")
        steps = data["steps"]
        if not isinstance(steps, list) or not 1 <= len(steps) <= max_steps:
            raise ValueError("Invalid team size")
        return cls(id=UUID(data["id"]), steps=tuple(WorkflowStep.from_payload(s) for s in steps))

    def to_payload(self) -> dict[str, object]:
        """Project the canonical manifest at the persistence boundary."""
        return {"id": str(self.id), "steps": [step.to_payload() for step in self.steps]}


def compile_team(team: SuperTeam) -> WorkflowManifest:
    """Project an already validated team into the existing execution DAG."""
    return WorkflowManifest(
        id=team.id,
        steps=tuple(
            WorkflowStep(
                id=item.id,
                role="operator",
                prompt=team.context_for(item.id).render(),
                depends_on=item.depends_on,
            )
            for item in team.composition.assignments
        ),
    )


def workflow_job_id(workflow_id: UUID, assignment_id: str) -> str:
    """Use deterministic identity for idempotent job submission and revisions."""
    return str(uuid5(workflow_id, assignment_id))


def submit_team(
    jobs: Jobs,
    role_threads,
    manifest: WorkflowManifest,
    *,
    step_threads=None,
    commit=True,
    assignments: dict[str, AssignmentMetadata] | None = None,
):
    """Enqueue a static-role or explicitly provisioned per-step DAG atomically."""
    workflow, steps = str(manifest.id), manifest.steps
    bindings = dict(role_threads)
    if step_threads is None:
        targets = {step.id: bindings.get(step.role) for step in steps}
    else:
        targets = dict(step_threads)
        if set(targets) != {step.id for step in steps}:
            raise ValueError("Every step requires its own provisioned thread")
        if assignments is None and len(set(targets.values())) != len(targets):
            raise ValueError("Dynamic steps must have independent threads")
    if any(not isinstance(t, str) or not 0 < len(t) <= 256 for t in targets.values()):
        raise ValueError("Unbound team step")
    if assignments is not None and (step_threads is None or set(assignments) != set(targets)):
        raise ValueError("Invalid plan assignment mapping")
    if assignments is not None:
        owners = {}
        threads = {}
        previous = {}
        for step in steps:
            key = step.id
            agent = assignments[key].agent_id
            thread = targets[key]
            if owners.setdefault(agent, thread) != thread:
                raise ValueError("Agent thread changed")
            if threads.setdefault(thread, agent) != agent:
                raise ValueError("Agents must have independent threads")
            if agent in previous and previous[agent] not in step.depends_on:
                raise ValueError("Agent assignments must be acceptance-ordered")
            previous[agent] = key
    ids = {step.id: workflow_job_id(manifest.id, step.id) for step in steps}
    entries = []
    for step in steps:
        metadata = assignments[step.id] if assignments is not None else None
        item = {
            "id": ids[step.id],
            "workflow": workflow,
            "session": targets[step.id],
            "role": step.role,
            "prompt": step.prompt,
            "depends_on": [ids[dep] for dep in step.depends_on],
        }
        if step.due is not None:
            item["due"] = step.due.isoformat()
        entries.append((item, metadata))
    return jobs.enqueue_workflow(workflow, entries, commit=commit)
