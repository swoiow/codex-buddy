"""Super Team domain: immutable identities, responsibilities and collaboration."""

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum, StrEnum, auto
from typing import Self
from uuid import UUID

from codex_buddy.domain.errors import CompositionError
from codex_buddy.domain.models import ModelSelection
from codex_buddy.wire import construct_record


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


def identity(value: object, error: type[ValueError] = CompositionError) -> str:
    """Validate an opaque local identifier, independent of predefined roles.

    Callers outside the composition domain pass their own domain error so a
    shared helper never misclassifies another domain's rejection.
    """
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value):
        raise error("Invalid plan identity")
    return value


def bounded_text(value: object, limit: int, error: type[ValueError] = CompositionError) -> str:
    """Require bounded, nonempty authored instructions.

    Callers outside the composition domain pass their own domain error so a
    shared helper never misclassifies another domain's rejection.
    """
    if not isinstance(value, str) or not 0 < len(value.strip()) <= limit:
        raise error("Invalid plan text")
    return value.strip()


def _parse_records[T](data: object, limit: int, parse: Callable[[object], T]) -> tuple[T, ...]:
    if not isinstance(data, list) or not 1 <= len(data) <= limit:
        raise CompositionError("Invalid team cardinality")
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


def dependency_order(graph: Mapping[str, Sequence[str]]) -> tuple[str, ...]:
    """Validate a DAG and return deterministic predecessor-first order."""
    ordered = []
    visiting = set()
    done = set()

    def visit(key):
        if key in visiting or key not in graph:
            raise CompositionError("Cycle or missing predecessor")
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
            raise CompositionError("Invalid agent selection")

    @classmethod
    def from_payload(cls, data: object, *, allow_selection: bool = True) -> Self:
        """Parse an agent; reusable assets cannot bind execution settings."""

        def decode(*, id: str, role_id: str, selection: object = ModelChoice.INHERIT) -> Self:
            if selection is None:
                selection = ModelChoice.INHERIT
            if selection is ModelChoice.INHERIT:
                return cls(id=id, role_id=role_id)
            if not allow_selection:
                raise CompositionError("Reusable asset cannot bind model selection")
            chosen = ModelSelection.from_payload(selection) or ModelChoice.NATIVE_DEFAULT
            return cls(id=id, role_id=role_id, selection=chosen)

        return construct_record(decode, data)

    def resolve_selection(self, shared: ModelSelection | None) -> ModelSelection | None:
        """Resolve explicit default, explicit model or inherited model."""
        if self.selection is ModelChoice.INHERIT:
            return shared
        if self.selection is ModelChoice.NATIVE_DEFAULT:
            return None
        return self.selection

    def to_dict(self) -> dict[str, object]:
        """Keep inheritance distinct from explicit native defaults."""
        item = {"id": self.id, "role_id": self.role_id}
        if self.selection is not ModelChoice.INHERIT:
            selected = self.resolve_selection(None)
            item["selection"] = selected if selected is not None else {}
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
            raise CompositionError("Acceptance criteria required")
        object.__setattr__(
            self, "acceptance", tuple(bounded_text(item, 1000) for item in self.acceptance)
        )
        if not isinstance(self.depends_on, tuple):
            raise CompositionError("Invalid assignment dependencies")
        for dep in self.depends_on:
            identity(dep)
        if len(set(self.depends_on)) != len(self.depends_on):
            raise CompositionError("Invalid assignment dependencies")
        if self.completion_policy is not None and not isinstance(
            self.completion_policy, CompletionPolicy
        ):
            raise CompositionError("Invalid assignment completion policy")

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Read an assignment declaration and detach its mutable lists."""
        missing = object()

        def decode(
            *,
            id: str,
            agent_id: str,
            stage: str,
            task: str,
            acceptance: object,
            depends_on: object,
            completion_policy: object = missing,
        ) -> Self:
            if not isinstance(acceptance, list) or not isinstance(depends_on, list):
                raise CompositionError("Invalid assignment collections")
            try:
                policy = (
                    None if completion_policy is missing else CompletionPolicy(completion_policy)
                )
            except ValueError as exc:
                raise CompositionError("Invalid assignment completion policy") from exc
            return cls(
                id=id,
                agent_id=agent_id,
                stage=stage,
                task=task,
                acceptance=tuple(acceptance),
                depends_on=tuple(depends_on),
                completion_policy=policy,
            )

        return construct_record(decode, data)

    @property
    def effective_completion_policy(self) -> CompletionPolicy:
        """Resolve the execution default without changing reusable authored content."""
        return self.completion_policy or CompletionPolicy.MANUAL

    def with_predecessor(self, assignment_id: str) -> Self:
        """Add a mandatory predecessor without changing the original object."""
        if assignment_id in self.depends_on:
            return self
        return replace(self, depends_on=(*self.depends_on, assignment_id))

    def to_dict(self) -> dict[str, object]:
        """Return a detached assignment snapshot."""
        return {
            "id": self.id,
            "agent_id": self.agent_id,
            "stage": self.stage,
            "task": self.task,
            "acceptance": self.acceptance,
            "depends_on": self.depends_on,
            **(
                {"completion_policy": self.completion_policy}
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
            raise CompositionError("Assignment context exceeds prompt budget")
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
                raise CompositionError("Invalid or duplicate composition members")
        if {agent.role_id for agent in self.agents} != {role.id for role in self.roles}:
            raise CompositionError("Unknown or unused role")
        if {item.agent_id for item in self.assignments} != {agent.id for agent in self.agents}:
            raise CompositionError("Unknown or unused agent")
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

        def decode(*, roles: object, agents: object, assignments: object) -> Self:
            return cls.decode(
                roles=roles,
                agents=agents,
                assignments=assignments,
                max_agents=max_agents,
                max_stages=max_stages,
                allow_selection=allow_selection,
            )

        return construct_record(decode, data)

    @classmethod
    def decode(
        cls,
        *,
        roles: object,
        agents: object,
        assignments: object,
        max_agents: int = MAX_AGENTS,
        max_stages: int = MAX_ASSIGNMENTS,
        allow_selection: bool = True,
    ) -> Self:
        """Decode the three declared collections without rebuilding a raw record."""
        return cls(
            roles=_parse_records(roles, max_agents, lambda value: construct_record(Role, value)),
            agents=_parse_records(
                agents,
                max_agents,
                lambda value: Agent.from_payload(value, allow_selection=allow_selection),
            ),
            assignments=_parse_records(assignments, max_stages, Assignment.from_payload),
        )

    def agent(self, agent_id: str) -> Agent:
        """Resolve a member or reject an unknown identity."""
        for agent in self.agents:
            if agent.id == agent_id:
                return agent
        raise CompositionError("Unknown agent")

    def assignment(self, assignment_id: str) -> Assignment:
        """Resolve a stage within the authorized graph."""
        for item in self.assignments:
            if item.id == assignment_id:
                return item
        raise CompositionError("Unknown assignment")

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
        self,
        shared: ModelSelection | None,
        *,
        providers: Collection[str],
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
            raise CompositionError("Invalid team identity or composition")
        identity(self.workspace_id)
        object.__setattr__(self, "objective", bounded_text(self.objective, 8000))
        if self.failure_policy is not None and not isinstance(self.failure_policy, FailurePolicy):
            raise CompositionError("Invalid team failure policy")
        self.composition.validate_context_budget(self.objective)

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Read the single supported plan format without deployment side effects."""
        missing = object()

        def decode(
            *,
            id: str,
            version: int,
            workspace_id: str,
            objective: str,
            roles: object,
            agents: object,
            assignments: object,
            failure_policy: object = missing,
        ) -> Self:
            if not isinstance(id, str) or type(version) is not int or version != 2:
                raise CompositionError("Unsupported plan version")
            try:
                policy = None if failure_policy is missing else FailurePolicy(failure_policy)
                team_id = UUID(id)
            except ValueError as exc:
                raise CompositionError("Invalid team failure policy or identity") from exc
            return cls(
                id=team_id,
                workspace_id=workspace_id,
                objective=objective,
                composition=TeamComposition.decode(
                    roles=roles, agents=agents, assignments=assignments
                ),
                failure_policy=policy,
            )

        return construct_record(decode, data)

    def to_dict(self) -> dict[str, object]:
        """Serialize a canonical detached authorization snapshot."""
        data = {
            "id": self.id,
            "version": 2,
            "workspace_id": self.workspace_id,
            "objective": self.objective,
            "roles": self.composition.roles,
            "agents": self.composition.agents,
            "assignments": self.composition.assignments,
        }
        if self.failure_policy is not None:
            data["failure_policy"] = self.failure_policy
        return data

    def context_for(self, assignment_id: str) -> AgentContext:
        """Resolve one assignment's context for this objective."""
        return self.composition.context_for(assignment_id, objective=self.objective)

    def revise_assignments(
        self,
        assignments: tuple[Assignment, ...],
        *,
        immutable_ids: Collection[str],
    ) -> Self:
        """Revise the future graph without changing the team or immutable work."""
        revised = replace(self.composition, assignments=assignments)
        old = {item.id: item for item in self.composition.assignments}
        new = {item.id: item for item in revised.assignments}
        if old == new:
            raise CompositionError("No assignment change")
        if any(key not in old or new.get(key) != old[key] for key in immutable_ids):
            raise CompositionError("Accepted assignment is immutable")
        return replace(self, composition=revised)
