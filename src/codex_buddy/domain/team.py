"""Workflow manifest and deterministic compilation."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Self
from uuid import UUID, uuid5

from codex_buddy.domain.composition import MAX_ASSIGNMENTS, MAX_PROMPT, SuperTeam, dependency_order
from codex_buddy.domain.errors import WorkflowError
from codex_buddy.domain.roles import DEFAULT_ROLE_PROMPTS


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
            or self.role not in DEFAULT_ROLE_PROMPTS
            or not isinstance(self.prompt, str)
            or not 0 < len(self.prompt.strip()) <= MAX_PROMPT
        ):
            raise WorkflowError("Invalid step identity, role or prompt")
        if (
            not isinstance(self.depends_on, tuple)
            or any(not isinstance(dep, str) for dep in self.depends_on)
            or len(set(self.depends_on)) != len(self.depends_on)
        ):
            raise WorkflowError("Invalid dependency list")
        if self.due is not None:
            if self.due.tzinfo is None:
                raise WorkflowError("Timezone required")
            object.__setattr__(self, "due", self.due.astimezone(UTC))

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode an explicit DAG step; runtime overrides are forbidden."""
        if (
            not isinstance(data, dict)
            or {"selection", "model", "provider", "modelProvider"} & data.keys()
        ):
            raise WorkflowError("Invalid step or runtime override")
        deps = data.get("depends_on", [])
        if not isinstance(deps, list):
            raise WorkflowError("Invalid dependency list")
        return cls(
            id=data["id"],
            role=data["role"],
            prompt=data["prompt"],
            depends_on=tuple(deps),
            due=datetime.fromisoformat(data["due"]) if "due" in data else None,
        )

    def to_dict(self) -> dict[str, object]:
        """Serialize only execution fields, not domain or runtime ownership."""
        data = {
            "id": self.id,
            "role": self.role,
            "prompt": self.prompt,
            "depends_on": self.depends_on,
        }
        if self.due is not None:
            data["due"] = self.due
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
            raise WorkflowError("Invalid workflow")
        by_id = {step.id: step for step in self.steps}
        if len(by_id) != len(self.steps):
            raise WorkflowError("Duplicate step identity")
        order = dependency_order({step.id: step.depends_on for step in self.steps})
        object.__setattr__(self, "steps", tuple(by_id[key] for key in order))

    @classmethod
    def from_payload(cls, data: object, *, max_steps: int = MAX_ASSIGNMENTS) -> Self:
        """Decode a raw request or stored execution projection exactly once."""
        if not isinstance(data, dict):
            raise WorkflowError("Invalid workflow")
        steps = data["steps"]
        if not isinstance(steps, list) or not 1 <= len(steps) <= max_steps:
            raise WorkflowError("Invalid team size")
        return cls(id=UUID(data["id"]), steps=tuple(WorkflowStep.from_payload(s) for s in steps))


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


def workflow_job_id(workflow_id: UUID, assignment_id: str) -> UUID:
    """Use deterministic identity for idempotent job submission and revisions."""
    return uuid5(workflow_id, assignment_id)
