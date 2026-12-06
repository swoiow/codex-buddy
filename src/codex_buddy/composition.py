"""Compile an authorized, explicit composition into the existing workflow DAG."""

import re
from uuid import UUID

from .jobs import FAILURE_POLICIES
from .models import validate_selection
from .team import validate_workflow


def identity(value):
    """Validate an opaque local identifier, independent of predefined roles."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value):
        raise ValueError("Invalid plan identity")
    return value


def bounded_text(value, limit):
    """Require bounded, nonempty authored instructions."""
    if not isinstance(value, str) or not 0 < len(value.strip()) <= limit:
        raise ValueError("Invalid plan text")
    return value.strip()


def indexed(items, fields, limit, *, optional=()):
    """Validate record shape, cardinality and identity uniqueness."""
    if not isinstance(items, list) or not 1 <= len(items) <= limit:
        raise ValueError("Invalid plan cardinality")
    result = {}
    for item in items:
        if not isinstance(item, dict) or not fields <= item.keys() <= fields | set(optional):
            raise ValueError("Invalid plan record")
        key = identity(item["id"])
        if key in result:
            raise ValueError("Duplicate plan identity")
        result[key] = dict(item)
    return result


def compile_plan(data, *, max_agents=8, providers=()):
    """Normalize role, agent and assignment snapshots before provisioning."""
    required = {
        "id",
        "version",
        "workspace_id",
        "objective",
        "roles",
        "agents",
        "assignments",
    }
    if not isinstance(data, dict) or not required <= data.keys() <= required | {"failure_policy"}:
        raise ValueError("Invalid plan shape")
    if "failure_policy" in data and data["failure_policy"] not in FAILURE_POLICIES:
        raise ValueError("Invalid failure policy")
    version = data["version"]
    if type(version) is not int or version not in (1, 2):
        raise ValueError("Unsupported plan version")
    key = str(UUID(data["id"]))
    workspace = identity(data["workspace_id"])
    objective = bounded_text(data["objective"], 8000)
    roles = indexed(data["roles"], {"id", "name", "base_prompt"}, max_agents)
    agents = indexed(
        data["agents"],
        {"id", "role_id"},
        max_agents,
        optional=("selection",) if version == 2 else (),
    )
    assignments = indexed(
        data["assignments"],
        {"id", "agent_id", "stage", "task", "acceptance", "depends_on"},
        max_agents if version == 1 else 32,
        optional=("completion_policy",),
    )
    for role in roles.values():
        role["name"] = bounded_text(role["name"], 100)
        role["base_prompt"] = bounded_text(role["base_prompt"], 8000)
    for agent in agents.values():
        if identity(agent["role_id"]) not in roles:
            raise ValueError("Unknown role")
        if "selection" in agent:
            agent["selection"] = validate_selection(agent["selection"], providers)
    if {agent["role_id"] for agent in agents.values()} != set(roles):
        raise ValueError("Unused role")
    previous = {}
    steps = []
    for assignment in assignments.values():
        if assignment.get("completion_policy", "manual") not in ("manual", "runtime_completed"):
            raise ValueError("Invalid stage completion policy")
        agent_id = identity(assignment["agent_id"])
        if agent_id not in agents or (version == 1 and agent_id in previous):
            raise ValueError("Invalid agent assignment")
        deps = assignment["depends_on"]
        if not isinstance(deps, list) or any(not isinstance(dep, str) for dep in deps):
            raise ValueError("Invalid assignment dependencies")
        if len(set(deps)) != len(deps):
            raise ValueError("Duplicate dependency")
        # @AI: One agent is a sequential context; independent agents may fan out.
        predecessor = previous.get(agent_id)
        if predecessor is not None and predecessor not in deps:
            assignment["depends_on"] = [*deps, predecessor]
        previous[agent_id] = assignment["id"]
        role = roles[agents[agent_id]["role_id"]]
        assignment["stage"] = bounded_text(assignment["stage"], 100)
        assignment["task"] = bounded_text(assignment["task"], 8000)
        criteria = assignment["acceptance"]
        if not isinstance(criteria, list) or not 1 <= len(criteria) <= 12:
            raise ValueError("Acceptance criteria required")
        assignment["acceptance"] = [bounded_text(item, 1000) for item in criteria]
        prompt = (
            f"Role: {role['name']}\n"
            f"Base responsibility:\n{role['base_prompt']}\n\n"
            f"Shared task objective:\n{objective}\n\n"
            f"Stage: {assignment['stage']}\n"
            f"Stage assignment:\n{assignment['task']}\n\n"
            "Acceptance criteria:\n" + "\n".join("- " + item for item in assignment["acceptance"])
        )
        steps.append(
            {
                "id": assignment["id"],
                "role": "operator",
                "prompt": prompt,
                "depends_on": assignment["depends_on"],
            }
        )
    if set(previous) != set(agents):
        raise ValueError("Unused agent")
    _, ordered = validate_workflow(
        {"id": key, "steps": steps}, max_steps=max_agents if version == 1 else 32
    )
    plan = {
        "id": key,
        "version": version,
        "workspace_id": workspace,
        "objective": objective,
        "roles": list(roles.values()),
        "agents": list(agents.values()),
        "assignments": [assignments[step["id"]] for step in ordered],
    }
    if "failure_policy" in data:
        plan["failure_policy"] = data["failure_policy"]
    return plan, {"id": key, "steps": ordered}


def assignment_metadata(plan):
    """Resolve stage identity for job projection and accepted handoff."""
    roles = {role["id"]: role for role in plan["roles"]}
    agents = {agent["id"]: agent for agent in plan["agents"]}
    result = {}
    for assignment in plan["assignments"]:
        agent = agents[assignment["agent_id"]]
        role = roles[agent["role_id"]]
        result[assignment["id"]] = {
            "assignment_id": assignment["id"],
            "agent_id": agent["id"],
            "role_id": role["id"],
            "role_name": role["name"],
            "stage": assignment["stage"],
        }
        if "completion_policy" in assignment:
            result[assignment["id"]]["completion_policy"] = assignment["completion_policy"]
    return result


def allocation_map(plan):
    """Map stage IDs to unique thread owners, preserving version-one storage."""
    return {
        item["id"]: item["agent_id"] if plan["version"] == 2 else item["id"]
        for item in plan["assignments"]
    }


def allocation_selections(plan, shared, providers):
    """Resolve immutable per-agent model bindings against deployment authority."""
    shared = validate_selection(shared, providers)
    if plan is None:
        return {}
    agents = {agent["id"]: agent for agent in plan["agents"]}
    mapping = allocation_map(plan)
    return {
        mapping[item["id"]]: validate_selection(
            agents[item["agent_id"]].get("selection", shared), providers
        )
        for item in plan["assignments"]
    }
