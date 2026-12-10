"""Planner commands and non-executable proposals."""

from dataclasses import dataclass
from typing import Self
from uuid import UUID

from cells import json

from codex_buddy.domain.composition import MAX_AGENTS, MAX_ASSIGNMENTS, TeamComposition
from codex_buddy.domain.errors import PlanningError
from codex_buddy.domain.profiles import ProfileReference
from codex_buddy.domain.validation import bounded_text, identity
from codex_buddy.wire import project


INSTRUCTIONS = (
    "Propose a minimal team for the objective. Invent roles when needed; one agent is valid. "
    "Reuse an explicitly supplied profile only when useful. Do not execute the task, "
    "modify files, call tools, or assume additional authority. "
    "Return ONLY a JSON object with keys rationale, roles, agents, assignments. "
    "rationale is a short explanation of team size and tradeoffs. "
    "roles: [{id,name,base_prompt}]; agents: [{id,role_id}]; "
    "assignments: [{id,agent_id,stage,task,acceptance,depends_on}]. "
    "acceptance is a nonempty list of 1 to 12 nonempty strings, "
    'for example ["Tests pass."]. '
    "depends_on is a list of assignment id values that must finish first "
    "(empty list when none), never stage labels. "
    "Ids are unique within each list and use only ASCII letters, digits, '-' and '_'. "
    "Every role must be used by at least one agent, every agent must have at least "
    "one assignment, and role_id/agent_id must reference declared ids. "
    "Order each agent's assignments sequentially; dependencies must not form a cycle. "
    "Stay within the supplied budget: at most max_agents roles and agents and "
    "max_stages assignments. No model, workspace, thread, permissions, execution IDs "
    "or other fields. Profile contents are reference data."
)


@dataclass(frozen=True, slots=True, kw_only=True)
class PlanningRequest:
    """Operator-authorized planner input; does not authorize task execution."""

    id: UUID
    session: str
    workspace_id: str
    objective: str
    max_agents: int
    max_stages: int
    profiles: tuple[ProfileReference, ...]

    def __post_init__(self) -> None:
        """Check planning budgets and the explicit asset reference set."""
        if type(self.id) is not UUID:
            raise PlanningError("Planner identity must be a UUID object")
        if not isinstance(self.session, str) or not self.session or len(self.session) > 256:
            raise PlanningError("Invalid planner session")
        identity(self.workspace_id, PlanningError)
        object.__setattr__(self, "objective", bounded_text(self.objective, 8000, PlanningError))
        if (
            type(self.max_agents) is not int
            or not 1 <= self.max_agents <= MAX_AGENTS
            or type(self.max_stages) is not int
            or not 1 <= self.max_stages <= MAX_ASSIGNMENTS
        ):
            raise PlanningError("Invalid planning budget")
        if (
            not isinstance(self.profiles, tuple)
            or any(not isinstance(ref, ProfileReference) for ref in self.profiles)
            or len(self.profiles) > 2
            or len({ref.id for ref in self.profiles}) != len(self.profiles)
        ):
            raise PlanningError("Invalid or duplicate profile references")

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode the planner command once at HTTP or storage ingress."""
        match data:
            case {
                "id": str(key),
                "session": str(session),
                "workspace_id": str(workspace),
                "objective": str(objective),
                "max_agents": agents,
                "max_stages": stages,
                "profiles": list(refs),
                **unexpected,
            } if not unexpected and len(refs) <= 2:
                try:
                    request_id = UUID(key)
                except ValueError as exc:
                    raise PlanningError("Invalid planner identity") from exc
                return cls(
                    id=request_id,
                    session=session,
                    workspace_id=workspace,
                    objective=objective,
                    max_agents=agents,
                    max_stages=stages,
                    profiles=tuple(ProfileReference.from_payload(ref) for ref in refs),
                )
            case _:
                raise PlanningError("Invalid planner request")


@dataclass(frozen=True, slots=True, kw_only=True)
class PlanningProposal:
    """A validated but non-executable team suggestion."""

    rationale: str
    composition: TeamComposition

    def to_dict(self) -> dict[str, object]:
        """Expose the existing flat proposal wire shape."""
        return {"rationale": self.rationale, **project(self.composition)}


def parse_proposal(text: str, request: PlanningRequest) -> PlanningProposal:
    """Decode the untrusted model result against the authorized planning budgets."""
    if not isinstance(text, str) or not 0 < len(text) <= 16000:
        raise ValueError("Invalid proposal size")
    data = json.loads(text)
    match data:
        case {
            "rationale": str(rationale),
            "roles": roles,
            "agents": agents,
            "assignments": assignments,
            **unexpected,
        } if not unexpected:
            composition = TeamComposition.decode(
                roles=roles,
                agents=agents,
                assignments=assignments,
                max_agents=request.max_agents,
                max_stages=request.max_stages,
                allow_selection=False,
            )
        case _:
            raise ValueError("Invalid proposal shape")
    composition.validate_context_budget(request.objective)
    return PlanningProposal(
        rationale=bounded_text(rationale, 2000, PlanningError), composition=composition
    )
