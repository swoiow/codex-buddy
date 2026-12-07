"""Super Team domain: immutable identities, responsibilities and collaboration."""

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum, StrEnum, auto
from typing import Self
from uuid import UUID

from .models import ModelSelection


MAX_AGENTS = 8
MAX_ASSIGNMENTS = 32
MAX_PROMPT = 16000


class FailurePolicy(StrEnum):
    """User-selected policy when an assignment fails."""

    CONTINUE_INDEPENDENT = "continue_independent"
    STOP_PENDING = "stop_pending"


class CompletionPolicy(StrEnum):
    """Determine which evidence opens an assignment's successor gate."""

    MANUAL = "manual"
    RUNTIME_COMPLETED = "runtime_completed"


class ModelChoice(Enum):
    """An agent either inherits the team or explicitly uses native defaults."""

    INHERIT = auto()
    NATIVE_DEFAULT = auto()


type AgentSelection = ModelSelection | ModelChoice


@dataclass(frozen=True, slots=True, kw_only=True)
class AssignmentMetadata:
    """Stable typed execution projection of one domain assignment."""

    assignment_id: str
    agent_id: str
    role_id: str
    role_name: str
    stage: str
    completion_policy: CompletionPolicy

    def to_payload(self) -> dict[str, str]:
        """Serialize the execution evidence reference at the ledger boundary."""
        return {
            "assignment_id": self.assignment_id,
            "agent_id": self.agent_id,
            "role_id": self.role_id,
            "role_name": self.role_name,
            "stage": self.stage,
            "completion_policy": self.completion_policy.value,
        }


def identity(value: object) -> str:
    """Validate an opaque local identifier, independent of predefined roles."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value):
        raise ValueError("Invalid plan identity")
    return value


def bounded_text(value: object, limit: int) -> str:
    """Require bounded, nonempty authored instructions."""
    if not isinstance(value, str) or not 0 < len(value.strip()) <= limit:
        raise ValueError("Invalid plan text")
    return value.strip()


def _record(data: object, required: set[str], optional: Collection[str] = ()) -> dict[str, object]:
    if not isinstance(data, dict) or not required <= data.keys() <= required | set(optional):
        raise ValueError("Invalid domain record")
    return data


def _parse_records[T](data: object, limit: int, parse: Callable[[object], T]) -> tuple[T, ...]:
    if not isinstance(data, list) or not 1 <= len(data) <= limit:
        raise ValueError("Invalid team cardinality")
    return tuple(parse(item) for item in data)


def _role_fields(name: object, base_prompt: object) -> tuple[str, str]:
    return bounded_text(name, 100), bounded_text(base_prompt, 8000)


@dataclass(frozen=True, slots=True, kw_only=True)
class RoleContent:
    """Reusable role instructions without a task-local role identity."""

    name: str
    base_prompt: str

    def __post_init__(self) -> None:
        """Normalize the same authored fields as an assigned role."""
        name, prompt = _role_fields(self.name, self.base_prompt)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "base_prompt", prompt)

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode the role asset at its input boundary."""
        return cls(**_record(data, {"name", "base_prompt"}))

    def to_payload(self) -> dict[str, str]:
        """Return the role asset wire shape."""
        return {"name": self.name, "base_prompt": self.base_prompt}


def dependency_order(graph: Mapping[str, Sequence[str]]) -> tuple[str, ...]:
    """Validate a DAG and return deterministic predecessor-first order."""
    ordered = []
    visiting = set()
    done = set()

    def visit(key):
        if key in visiting or key not in graph:
            raise ValueError("Cycle or missing predecessor")
        if key in done:
            return
        visiting.add(key)
        for predecessor in graph[key]:
            visit(predecessor)
        visiting.remove(key)
        done.add(key)
        ordered.append(key)

    for key in graph:
        visit(key)
    return tuple(ordered)


@dataclass(frozen=True, slots=True, kw_only=True)
class Role:
    """Reusable expertise, independent of members and execution settings."""

    id: str
    name: str
    base_prompt: str

    def __post_init__(self) -> None:
        """Normalize the role and validate its local identity."""
        identity(self.id)
        name, base_prompt = _role_fields(self.name, self.base_prompt)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "base_prompt", base_prompt)

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Read a role declaration."""
        return cls(**_record(data, {"id", "name", "base_prompt"}))

    def to_payload(self) -> dict[str, object]:
        """Serialize the domain declaration."""
        return {"id": self.id, "name": self.name, "base_prompt": self.base_prompt}


@dataclass(frozen=True, slots=True, kw_only=True)
class Agent:
    """Independent member identity with an optional explicit model choice."""

    id: str
    role_id: str
    selection: AgentSelection = ModelChoice.INHERIT

    def __post_init__(self) -> None:
        """Validate identity and the three distinct selection states."""
        identity(self.id)
        identity(self.role_id)
        if not isinstance(self.selection, (ModelChoice, ModelSelection)):
            raise ValueError("Invalid agent selection")

    @classmethod
    def from_payload(cls, data: object, *, allow_selection: bool = True) -> Self:
        """Parse an agent; reusable assets cannot bind execution settings."""
        item = _record(data, {"id", "role_id"}, ("selection",) if allow_selection else ())
        selection = ModelChoice.INHERIT
        if "selection" in item:
            selection = ModelSelection.from_payload(item["selection"]) or ModelChoice.NATIVE_DEFAULT
        return cls(id=item["id"], role_id=item["role_id"], selection=selection)

    def resolve_selection(self, shared: ModelSelection | None) -> ModelSelection | None:
        """Resolve explicit default, explicit model or inherited model."""
        if self.selection is ModelChoice.INHERIT:
            return shared
        if self.selection is ModelChoice.NATIVE_DEFAULT:
            return None
        return self.selection

    def to_payload(self) -> dict[str, object]:
        """Keep inheritance distinct from explicit native defaults."""
        item = {"id": self.id, "role_id": self.role_id}
        if self.selection is not ModelChoice.INHERIT:
            selected = self.resolve_selection(None)
            item["selection"] = selected.as_dict() if selected is not None else {}
        return item


@dataclass(frozen=True, slots=True, kw_only=True)
class Assignment:
    """One member's work, acceptance contract and predecessor identities."""

    id: str
    agent_id: str
    stage: str
    task: str
    acceptance: tuple[str, ...]
    depends_on: tuple[str, ...]
    completion_policy: CompletionPolicy | None = None

    def __post_init__(self) -> None:
        """Validate and normalize local work without mutating the source payload."""
        identity(self.id)
        identity(self.agent_id)
        object.__setattr__(self, "stage", bounded_text(self.stage, 100))
        object.__setattr__(self, "task", bounded_text(self.task, 8000))
        if not isinstance(self.acceptance, tuple) or not 1 <= len(self.acceptance) <= 12:
            raise ValueError("Acceptance criteria required")
        object.__setattr__(
            self, "acceptance", tuple(bounded_text(item, 1000) for item in self.acceptance)
        )
        if (
            not isinstance(self.depends_on, tuple)
            or any(not isinstance(dep, str) for dep in self.depends_on)
            or len(set(self.depends_on)) != len(self.depends_on)
        ):
            raise ValueError("Invalid assignment dependencies")
        if self.completion_policy is not None:
            object.__setattr__(self, "completion_policy", CompletionPolicy(self.completion_policy))

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Read an assignment declaration and detach its mutable lists."""
        item = _record(
            data,
            {"id", "agent_id", "stage", "task", "acceptance", "depends_on"},
            ("completion_policy",),
        )
        if "completion_policy" in item and item["completion_policy"] is None:
            raise ValueError("Invalid completion policy")
        if not isinstance(item["acceptance"], list) or not isinstance(item["depends_on"], list):
            raise ValueError("Invalid assignment collections")
        return cls(
            **{
                **item,
                "acceptance": tuple(item["acceptance"]),
                "depends_on": tuple(item["depends_on"]),
            }
        )

    @property
    def effective_completion_policy(self) -> CompletionPolicy:
        """Resolve the execution default without changing reusable authored content."""
        return self.completion_policy or CompletionPolicy.MANUAL

    def with_predecessor(self, assignment_id: str) -> Self:
        """Add a mandatory predecessor without changing the original object."""
        if assignment_id in self.depends_on:
            return self
        return replace(self, depends_on=(*self.depends_on, assignment_id))

    def to_payload(self) -> dict[str, object]:
        """Return a detached assignment snapshot."""
        return {
            "id": self.id,
            "agent_id": self.agent_id,
            "stage": self.stage,
            "task": self.task,
            "acceptance": list(self.acceptance),
            "depends_on": list(self.depends_on),
            **(
                {"completion_policy": self.completion_policy.value}
                if self.completion_policy is not None
                else {}
            ),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentContext:
    """Authored role + objective + stage, before runtime evidence is available."""

    role: Role
    objective: str
    assignment: Assignment

    def render(self) -> str:
        """Render bounded professional responsibilities for execution."""
        prompt = (
            f"Role: {self.role.name}\n"
            f"Base responsibility:\n{self.role.base_prompt}\n\n"
            f"Shared task objective:\n{self.objective}\n\n"
            f"Stage: {self.assignment.stage}\n"
            f"Stage assignment:\n{self.assignment.task}\n\n"
            "Acceptance criteria:\n" + "\n".join("- " + item for item in self.assignment.acceptance)
        )
        if len(prompt) > MAX_PROMPT:
            raise ValueError("Assignment context exceeds prompt budget")
        return prompt


@dataclass(frozen=True, slots=True, kw_only=True)
class TeamComposition:
    """Reusable members and assignment DAG, with one authority for collaboration."""

    roles: tuple[Role, ...]
    agents: tuple[Agent, ...]
    assignments: tuple[Assignment, ...]

    def __post_init__(self) -> None:
        """Validate relationships and normalize one sequential context per agent."""
        for items, cls, limit in (
            (self.roles, Role, MAX_AGENTS),
            (self.agents, Agent, MAX_AGENTS),
            (self.assignments, Assignment, MAX_ASSIGNMENTS),
        ):
            if (
                not isinstance(items, tuple)
                or not 1 <= len(items) <= limit
                or any(not isinstance(item, cls) for item in items)
                or len({item.id for item in items}) != len(items)
            ):
                raise ValueError("Invalid or duplicate composition members")
        if {agent.role_id for agent in self.agents} != {role.id for role in self.roles}:
            raise ValueError("Unknown or unused role")
        if {item.agent_id for item in self.assignments} != {agent.id for agent in self.agents}:
            raise ValueError("Unknown or unused agent")
        previous = {}
        stages = {}
        for item in self.assignments:
            if predecessor := previous.get(item.agent_id):
                item = item.with_predecessor(predecessor)
            stages[item.id] = item
            previous[item.agent_id] = item.id
        ordered = dependency_order({key: item.depends_on for key, item in stages.items()})
        object.__setattr__(self, "assignments", tuple(stages[key] for key in ordered))

    @classmethod
    def from_payload(
        cls,
        data: object,
        *,
        max_agents: int = MAX_AGENTS,
        max_stages: int = MAX_ASSIGNMENTS,
        allow_selection: bool = True,
    ) -> Self:
        """Parse reusable structure with optional tighter planning budgets."""
        item = _record(data, {"roles", "agents", "assignments"})
        return cls(
            roles=_parse_records(item["roles"], max_agents, Role.from_payload),
            agents=_parse_records(
                item["agents"],
                max_agents,
                lambda value: Agent.from_payload(value, allow_selection=allow_selection),
            ),
            assignments=_parse_records(item["assignments"], max_stages, Assignment.from_payload),
        )

    def to_payload(self) -> dict[str, object]:
        """Serialize detached declarations, not runtime state."""
        return {
            "roles": [role.to_payload() for role in self.roles],
            "agents": [agent.to_payload() for agent in self.agents],
            "assignments": [item.to_payload() for item in self.assignments],
        }

    def agent(self, agent_id: str) -> Agent:
        """Resolve a member or reject an unknown identity."""
        for agent in self.agents:
            if agent.id == agent_id:
                return agent
        raise ValueError("Unknown agent")

    def assignment(self, assignment_id: str) -> Assignment:
        """Resolve a stage within the authorized graph."""
        for item in self.assignments:
            if item.id == assignment_id:
                return item
        raise ValueError("Unknown assignment")

    def role_for(self, agent_id: str) -> Role:
        """Resolve the member's validated role reference."""
        role_id = self.agent(agent_id).role_id
        return next(role for role in self.roles if role.id == role_id)

    def assignments_for(self, agent_id: str) -> tuple[Assignment, ...]:
        """Return one agent's ordered responsibilities."""
        self.agent(agent_id)
        return tuple(item for item in self.assignments if item.agent_id == agent_id)

    def context_for(self, assignment_id: str, *, objective: str) -> AgentContext:
        """Assemble static context for one assignment."""
        item = self.assignment(assignment_id)
        return AgentContext(role=self.role_for(item.agent_id), objective=objective, assignment=item)

    def validate_context_budget(self, objective: str) -> None:
        """Reject unusable composed context before authorization."""
        for item in self.assignments:
            self.context_for(item.id, objective=objective).render()

    def allocation_map(self) -> dict[str, str]:
        """Map assignments to independent member identities."""
        return {item.id: item.agent_id for item in self.assignments}

    def allocation_selections(
        self, shared: ModelSelection | None, *, providers: Collection[str]
    ) -> dict[str, ModelSelection | None]:
        """Validate current authority for all member bindings before allocation."""
        if shared is not None:
            shared.authorize(providers)
        selections = {}
        for agent in self.agents:
            selected = agent.resolve_selection(shared)
            if selected is not None:
                selected.authorize(providers)
            selections[agent.id] = selected
        return selections

    def assignment_metadata(self) -> dict[str, AssignmentMetadata]:
        """Project stable member/role/stage identity into execution records."""
        result = {}
        for item in self.assignments:
            role = self.role_for(item.agent_id)
            result[item.id] = AssignmentMetadata(
                assignment_id=item.id,
                agent_id=item.agent_id,
                role_id=role.id,
                role_name=role.name,
                stage=item.stage,
                completion_policy=item.effective_completion_policy,
            )
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class SuperTeam:
    """A specific authorized task's immutable team plan, not an execution engine."""

    id: UUID
    workspace_id: str
    objective: str
    composition: TeamComposition
    failure_policy: FailurePolicy | None = None

    def __post_init__(self) -> None:
        """Validate task scope, composition and its combined context budget."""
        if not isinstance(self.id, UUID) or not isinstance(self.composition, TeamComposition):
            raise ValueError("Invalid team identity or composition")
        identity(self.workspace_id)
        object.__setattr__(self, "objective", bounded_text(self.objective, 8000))
        if self.failure_policy is not None:
            object.__setattr__(self, "failure_policy", FailurePolicy(self.failure_policy))
        self.composition.validate_context_budget(self.objective)

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Read the single supported plan format without deployment side effects."""
        item = _record(
            data,
            {"id", "version", "workspace_id", "objective", "roles", "agents", "assignments"},
            ("failure_policy",),
        )
        if type(item["version"]) is not int or item["version"] != 2:
            raise ValueError("Unsupported plan version")
        policy = FailurePolicy(item["failure_policy"]) if "failure_policy" in item else None
        return cls(
            id=UUID(item["id"]),
            workspace_id=item["workspace_id"],
            objective=item["objective"],
            composition=TeamComposition.from_payload(
                {key: item[key] for key in ("roles", "agents", "assignments")}
            ),
            failure_policy=policy,
        )

    def to_payload(self) -> dict[str, object]:
        """Serialize a canonical detached authorization snapshot."""
        data = {
            "id": str(self.id),
            "version": 2,
            "workspace_id": self.workspace_id,
            "objective": self.objective,
            **self.composition.to_payload(),
        }
        if self.failure_policy is not None:
            data["failure_policy"] = self.failure_policy.value
        return data

    def context_for(self, assignment_id: str) -> AgentContext:
        """Resolve one assignment's context for this objective."""
        return self.composition.context_for(assignment_id, objective=self.objective)

    def revise_assignments(self, data: object, *, immutable_ids: Collection[str]) -> Self:
        """Revise the future graph without changing the team or immutable work."""
        revised = replace(
            self.composition,
            assignments=_parse_records(data, MAX_ASSIGNMENTS, Assignment.from_payload),
        )
        old = {item.id: item for item in self.composition.assignments}
        new = {item.id: item for item in revised.assignments}
        if old == new:
            raise ValueError("No assignment change")
        if any(key not in old or new.get(key) != old[key] for key in immutable_ids):
            raise ValueError("Accepted assignment is immutable")
        return replace(self, composition=revised)
