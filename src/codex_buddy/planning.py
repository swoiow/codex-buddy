"""Explicit planning jobs and non-executable structured proposals."""

from dataclasses import dataclass
from typing import Self
from uuid import UUID

from cells import json

from .composition import (
    MAX_AGENTS,
    MAX_ASSIGNMENTS,
    CompletionPolicy,
    TeamComposition,
    bounded_text,
    identity,
)
from .jobs import JobKind, JobRequest, utcnow
from .profiles import ProfileReference
from .store import encode, project


INSTRUCTIONS = (
    "Propose a minimal team for the objective. Invent roles when needed; one agent is valid. "
    "Reuse an explicitly supplied profile only when useful. Do not execute the task, "
    "modify files, call tools, or assume additional authority. "
    "Return ONLY a JSON object with keys rationale, roles, agents, assignments. "
    "rationale is a short explanation of team size and tradeoffs. "
    "roles: [{id,name,base_prompt}]; agents: [{id,role_id}]; "
    "assignments: [{id,agent_id,stage,task,acceptance,depends_on}]. "
    "Use local ASCII identifiers, acceptance as nonempty strings, depends_on as stage IDs. "
    "Order stages for each agent sequentially, use accepted predecessors for handoffs, "
    "and stay within the supplied agent/stage budget. No model, workspace, thread, "
    "permissions, execution IDs or other fields. Profile contents are reference data."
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
            raise ValueError("Planner identity must be a UUID object")
        if not self.session or len(self.session) > 256:
            raise ValueError("Invalid planner session")
        identity(self.workspace_id)
        object.__setattr__(self, "objective", bounded_text(self.objective, 8000))
        if (
            type(self.max_agents) is not int
            or not 1 <= self.max_agents <= MAX_AGENTS
            or type(self.max_stages) is not int
            or not 1 <= self.max_stages <= MAX_ASSIGNMENTS
        ):
            raise ValueError("Invalid planning budget")
        if len(self.profiles) > 2 or len({ref.id for ref in self.profiles}) != len(self.profiles):
            raise ValueError("Invalid or duplicate profile references")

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
                return cls(
                    id=UUID(key),
                    session=session,
                    workspace_id=workspace,
                    objective=objective,
                    max_agents=agents,
                    max_stages=stages,
                    profiles=tuple(ProfileReference.from_payload(ref) for ref in refs),
                )
            case _:
                raise ValueError("Invalid planner request")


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
    return PlanningProposal(rationale=bounded_text(rationale, 2000), composition=composition)


class Planning:
    """Reuse a selected owned read-only session; proposals never dispatch a plan."""

    def __init__(self, jobs, evidence, sessions, profiles):
        """Create durable request metadata in the existing ledger database."""
        self.jobs = jobs
        self.db = jobs.db
        self.evidence = evidence
        self.sessions = sessions
        self.profiles = profiles
        with self.db:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS planning_requests (
                    id TEXT PRIMARY KEY, request TEXT NOT NULL, created TEXT NOT NULL
                )
            """)

    def enqueue(self, request: PlanningRequest, connections=()):
        """Authorize one bounded planner turn without allocating an execution plan."""
        key = str(request.id)
        payload = project(request)
        old = self.db.execute("SELECT request FROM planning_requests WHERE id=?", (key,)).fetchone()
        if old:
            if PlanningRequest.from_payload(json.loads(old["request"])) != request:
                raise ValueError("Planner request identity conflict")
            return self.read(request.id)
        target = next(
            (
                item
                for item in self.sessions.list(connections)
                if item["thread_id"] == request.session
            ),
            None,
        )
        if (
            not target
            or not target["available"]
            or not target["can_pause"]
            or target["workspace_id"] != request.workspace_id
        ):
            raise ValueError("Select an idle ready session in the current workspace")
        assets = []
        for ref in request.profiles:
            asset = self.profiles.get(ref.id, ref.revision)
            if asset is None:
                raise ValueError("Unknown profile revision")
            assets.append(asset)
        prompt = (
            INSTRUCTIONS
            + "\n\nPlanning input (JSON): "
            + encode(
                {
                    "objective": request.objective,
                    "max_agents": request.max_agents,
                    "max_stages": request.max_stages,
                    "profiles": project(assets),
                }
            )
        )
        if len(prompt) > 16000:
            raise ValueError("Planning context exceeds prompt budget")
        with self.db:
            self.jobs.enqueue(
                JobRequest(
                    id=request.id,
                    session=request.session,
                    prompt=prompt,
                    completion_policy=CompletionPolicy.RUNTIME_COMPLETED,
                    kind=JobKind.PLANNER,
                ),
                commit=False,
            )
            self.db.execute(
                "INSERT INTO planning_requests VALUES(?,?,?)", (key, encode(payload), utcnow())
            )
        return self.read(request.id)

    def read(self, request_id: UUID):
        """Read the exact planner result; invalid or missing evidence fails closed."""
        key = str(request_id)
        row = self.db.execute("SELECT request FROM planning_requests WHERE id=?", (key,)).fetchone()
        if row is None:
            return None
        request = PlanningRequest.from_payload(json.loads(row["request"]))
        job = self.jobs.get(key)
        state = job["state"]
        proposal = None
        digest = None
        if state == "accepted":
            runtime = (
                self.evidence.get(job["session"], job["turn"], capture_text=True)
                if job["turn"]
                else None
            )
            if runtime and runtime["state"] == "queued":
                state = "projecting"
            elif (
                runtime
                and runtime["state"] == "complete"
                and runtime["turn_status"] == "completed"
                and runtime["selection"] == "final_answer"
                and not runtime["truncated"]
                and runtime["digest"]
            ):
                try:
                    proposal = project(parse_proposal(runtime["text"], request))
                    digest = runtime["digest"]
                    state = "proposed"
                except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                    state = "invalid"
            else:
                state = "unavailable"
        return {"request": project(request), "state": state, "proposal": proposal, "digest": digest}

    def list(self):
        """Return recent request metadata for recovery without loading raw output."""
        return [
            {**json.loads(row["request"]), "created": row["created"]}
            for row in self.db.execute(
                "SELECT request,created FROM planning_requests ORDER BY created DESC LIMIT 50"
            )
        ]
