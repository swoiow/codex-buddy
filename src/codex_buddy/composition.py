"""Compile an authorized, explicit composition into the existing workflow DAG."""

import re
from uuid import UUID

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


def indexed(items, fields, limit):
    """Validate record shape, cardinality and identity uniqueness."""
    if not isinstance(items, list) or not 1 <= len(items) <= limit:
        raise ValueError("Invalid plan cardinality")
    result = {}
    for item in items:
        if not isinstance(item, dict) or set(item) != fields:
            raise ValueError("Invalid plan record")
        key = identity(item["id"])
        if key in result:
            raise ValueError("Duplicate plan identity")
        result[key] = dict(item)
    return result


def compile_plan(data, *, max_agents=8):
    """Normalize version-one role/agent/assignment snapshots before provisioning."""
    if not isinstance(data, dict) or set(data) != {
        "id",
        "version",
        "workspace_id",
        "objective",
        "roles",
        "agents",
        "assignments",
    }:
        raise ValueError("Invalid plan shape")
    if type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("Unsupported plan version")
    key = str(UUID(data["id"]))
    workspace = identity(data["workspace_id"])
    objective = bounded_text(data["objective"], 8000)
    roles = indexed(data["roles"], {"id", "name", "base_prompt"}, max_agents)
    agents = indexed(data["agents"], {"id", "role_id"}, max_agents)
    assignments = indexed(
        data["assignments"],
        {"id", "agent_id", "stage", "task", "acceptance", "depends_on"},
        max_agents,
    )
    for role in roles.values():
        role["name"] = bounded_text(role["name"], 100)
        role["base_prompt"] = bounded_text(role["base_prompt"], 8000)
    for agent in agents.values():
        if identity(agent["role_id"]) not in roles:
            raise ValueError("Unknown role")
    if {agent["role_id"] for agent in agents.values()} != set(roles):
        raise ValueError("Unused role")
    used = set()
    steps = []
    for assignment in assignments.values():
        agent_id = identity(assignment["agent_id"])
        if agent_id not in agents or agent_id in used:
            raise ValueError("Each agent requires one assignment in version one")
        used.add(agent_id)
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
            "Acceptance criteria:\n"
            + "\n".join("- " + item for item in assignment["acceptance"])
        )
        steps.append(
            {
                "id": assignment["id"],
                "role": "operator",
                "prompt": prompt,
                "depends_on": assignment["depends_on"],
            }
        )
    if used != set(agents):
        raise ValueError("Unused agent")
    _, ordered = validate_workflow({"id": key, "steps": steps}, max_steps=max_agents)
    plan = {
        "id": key,
        "version": 1,
        "workspace_id": workspace,
        "objective": objective,
        "roles": list(roles.values()),
        "agents": list(agents.values()),
        "assignments": [assignments[step["id"]] for step in ordered],
    }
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
    return result
