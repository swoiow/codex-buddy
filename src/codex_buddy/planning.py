"""Explicit planning jobs and non-executable structured proposals."""

from uuid import UUID

from cells import json

from .composition import bounded_text, compile_plan, identity
from .jobs import utcnow
from .store import encode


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


def parse_proposal(text, request):
    """Validate only complete JSON data through the same plan compiler."""
    if not isinstance(text, str) or not 0 < len(text) <= 16000:
        raise ValueError("Invalid proposal size")
    data = json.loads(text)
    if not isinstance(data, dict) or set(data) != {
        "rationale",
        "roles",
        "agents",
        "assignments",
    }:
        raise ValueError("Invalid proposal shape")
    rationale = bounded_text(data["rationale"], 2000)
    if (
        not isinstance(data["agents"], list)
        or len(data["agents"]) > request["max_agents"]
        or not isinstance(data["assignments"], list)
        or len(data["assignments"]) > request["max_stages"]
    ):
        raise ValueError("Proposal exceeds requested budget")
    if any(
        not isinstance(agent, dict) or set(agent) != {"id", "role_id"}
        for agent in data["agents"]
    ):
        raise ValueError("Proposal cannot select execution settings")
    plan, _ = compile_plan(
        {
            "id": request["id"],
            "version": 2,
            "workspace_id": request["workspace_id"],
            "objective": request["objective"],
            **{key: data[key] for key in ("roles", "agents", "assignments")},
        }
    )
    return {
        "rationale": rationale,
        **{key: plan[key] for key in ("roles", "agents", "assignments")},
    }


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

    def enqueue(self, data, connections=()):
        """Authorize one bounded planner turn, with exact replay and no plan allocation."""
        if not isinstance(data, dict) or set(data) != {
            "id",
            "session",
            "workspace_id",
            "objective",
            "max_agents",
            "max_stages",
            "profiles",
        }:
            raise ValueError("Invalid planner request")
        key = str(UUID(data["id"]))
        session = data["session"]
        workspace = identity(data["workspace_id"])
        objective = bounded_text(data["objective"], 8000)
        agents, stages = data["max_agents"], data["max_stages"]
        if (
            not isinstance(session, str)
            or type(agents) is not int
            or type(stages) is not int
            or not 1 <= agents <= 8
            or not 1 <= stages <= 32
        ):
            raise ValueError("Invalid planner target or budget")
        refs = data["profiles"]
        if not isinstance(refs, list) or len(refs) > 2:
            raise ValueError("Select up to two explicit profile revisions")
        references = []
        for ref in refs:
            if (
                not isinstance(ref, dict)
                or set(ref) != {"id", "revision"}
                or type(ref["revision"]) is not int
                or ref["revision"] < 1
            ):
                raise ValueError("Invalid profile reference")
            references.append({"id": str(UUID(ref["id"])), "revision": ref["revision"]})
        if len({ref["id"] for ref in references}) != len(references):
            raise ValueError("Duplicate profile reference")
        request = {
            "id": key,
            "session": session,
            "workspace_id": workspace,
            "objective": objective,
            "max_agents": agents,
            "max_stages": stages,
            "profiles": references,
        }
        old = self.db.execute(
            "SELECT request FROM planning_requests WHERE id=?", (key,)
        ).fetchone()
        if old:
            if json.loads(old["request"]) != request:
                raise ValueError("Planner request identity conflict")
            return self.read(key)
        target = next(
            (item for item in self.sessions.list(connections) if item["thread_id"] == session),
            None,
        )
        if (
            not target
            or not target["available"]
            or not target["can_pause"]
            or target["workspace_id"] != workspace
        ):
            raise ValueError("Select an idle ready session in the current workspace")
        assets = []
        for ref in references:
            asset = self.profiles.get(ref["id"], ref["revision"])
            if asset is None:
                raise ValueError("Unknown profile revision")
            assets.append(asset)
        prompt = (
            INSTRUCTIONS
            + "\n\nPlanning input (JSON): "
            + encode(
                {
                    "objective": objective,
                    "max_agents": agents,
                    "max_stages": stages,
                    "profiles": assets,
                }
            )
        )
        if len(prompt) > 16000:
            raise ValueError("Planning context exceeds prompt budget")
        with self.db:
            self.jobs.enqueue(
                {
                    "id": key,
                    "session": session,
                    "prompt": prompt,
                    "completion_policy": "runtime_completed",
                },
                kind="planner",
                commit=False,
            )
            self.db.execute(
                "INSERT INTO planning_requests VALUES(?,?,?)", (key, encode(request), utcnow())
            )
        return self.read(key)

    def read(self, key):
        """Read the exact planner result; invalid or missing evidence fails closed."""
        key = str(UUID(key))
        row = self.db.execute(
            "SELECT request FROM planning_requests WHERE id=?", (key,)
        ).fetchone()
        if row is None:
            return None
        request = json.loads(row["request"])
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
                    proposal = parse_proposal(runtime["text"], request)
                    digest = runtime["digest"]
                    state = "proposed"
                except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                    state = "invalid"
            else:
                state = "unavailable"
        return {"request": request, "state": state, "proposal": proposal, "digest": digest}

    def list(self):
        """Return recent request metadata for recovery without loading raw output."""
        return [
            {**json.loads(row["request"]), "created": row["created"]}
            for row in self.db.execute(
                "SELECT request,created FROM planning_requests ORDER BY created DESC LIMIT 50"
            )
        ]
