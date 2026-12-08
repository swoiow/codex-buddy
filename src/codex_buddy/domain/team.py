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
            if (
                not isinstance(self.due, datetime)
                or self.due.tzinfo is None
                or self.due.utcoffset() is None
            ):
                raise WorkflowError("Timezone required")
            object.__setattr__(self, "due", self.due.astimezone(UTC))

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode an explicit DAG step; runtime overrides are forbidden."""
        if not isinstance(data, dict) or not set(data) <= {
            "id",
            "role",
            "prompt",
            "depends_on",
            "due",
        }:
            raise WorkflowError("Invalid step or runtime override")
        if not {"id", "role", "prompt"} <= set(data):
            raise WorkflowError("Missing step fields")
        deps = data.get("depends_on", [])
        if not isinstance(deps, list):
            raise WorkflowError("Invalid dependency list")
        if "due" in data and not isinstance(data["due"], str):
            raise WorkflowError("Invalid step due time")
        due = data.get("due")
        try:
            parsed_due = datetime.fromisoformat(due) if due is not None else None
        except ValueError as exc:
            raise WorkflowError("Invalid step due time") from exc
        return cls(
            id=data["id"],
            role=data["role"],
            prompt=data["prompt"],
            depends_on=tuple(deps),
            due=parsed_due,
        )

    def to_dict(self) -> dict[str, object]:
        """Serialize only execution fields, not domain or runtime ownership."""
        data: dict[str, object] = {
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
            raise WorkflowError("Invalid workflow")
        by_id = {step.id: step for step in self.steps}
        if len(by_id) != len(self.steps):
            raise WorkflowError("Duplicate step identity")
        order = dependency_order({step.id: step.depends_on for step in self.steps})
        object.__setattr__(self, "steps", tuple(by_id[key] for key in order))

    @classmethod
    def from_payload(cls, data: object, *, max_steps: int = MAX_ASSIGNMENTS) -> Self:
        """Decode a raw request or stored execution projection exactly once."""
        # @AI/HUMAN: workspace_id is the deployment selector the app layer
        # consumes alongside the manifest; every other extra key is rejected.
        if not isinstance(data, dict) or not {"id", "steps"} <= set(data) <= {
            "id",
            "steps",
            "workspace_id",
        }:
            raise WorkflowError("Invalid workflow")
        steps = data["steps"]
        if not isinstance(steps, list) or not 1 <= len(steps) <= max_steps:
            raise WorkflowError("Invalid team size")
        if not isinstance(data["id"], str):
            raise WorkflowError("Invalid workflow identity")
        try:
            workflow_id = UUID(data["id"])
        except ValueError as exc:
            raise WorkflowError("Invalid workflow identity") from exc
        return cls(id=workflow_id, steps=tuple(WorkflowStep.from_payload(s) for s in steps))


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
