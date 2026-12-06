"""Validate team workflows and enqueue their jobs through the existing ledger."""

from contextlib import nullcontext
from datetime import UTC, datetime
from uuid import UUID, uuid5

from .jobs import ROLES


def validate_workflow(data, *, max_steps=32):
    """Return a normalized workflow ID and dependency-ordered steps."""
    workflow = str(UUID(data["id"]))
    steps = data["steps"]
    if not isinstance(steps, list) or not 1 <= len(steps) <= max_steps:
        raise ValueError("Invalid team size")
    by_id = {}
    for step in steps:
        if (
            not isinstance(step, dict)
            or {"selection", "model", "provider", "modelProvider"} & step.keys()
        ):
            raise ValueError("Per-step runtime overrides are not supported")
        name, role, prompt = step["id"], step["role"], step["prompt"]
        deps = step.get("depends_on", [])
        if (
            not isinstance(name, str)
            or not 0 < len(name) <= 80
            or name in by_id
            or role not in ROLES
            or not isinstance(prompt, str)
            or not 0 < len(prompt.strip()) <= 16000
        ):
            raise ValueError("Invalid step identity, role or prompt")
        if (
            not isinstance(deps, list)
            or any(not isinstance(dep, str) for dep in deps)
            or len(set(deps)) != len(deps)
        ):
            raise ValueError("Invalid dependency list")
        item = {"id": name, "role": role, "prompt": prompt, "depends_on": deps}
        if "due" in step:
            due = datetime.fromisoformat(step["due"])
            if due.tzinfo is None:
                raise ValueError("Timezone required")
            item["due"] = due.astimezone(UTC).isoformat()
        by_id[name] = item
    order = []
    visiting = set()
    done = set()

    def visit(name):
        if name in visiting or name not in by_id:
            raise ValueError("Cycle or missing predecessor")
        if name in done:
            return
        visiting.add(name)
        for dep in by_id[name]["depends_on"]:
            visit(dep)
        visiting.remove(name)
        done.add(name)
        order.append(by_id[name])

    for name in by_id:
        visit(name)
    return workflow, order


def submit_team(jobs, role_threads, data, *, step_threads=None, commit=True, assignments=None):
    """Enqueue a static-role or explicitly provisioned per-step DAG atomically."""
    workflow, steps = validate_workflow(data)
    bindings = dict(role_threads)
    if step_threads is None:
        targets = {step["id"]: bindings.get(step["role"]) for step in steps}
    else:
        targets = dict(step_threads)
        if set(targets) != {step["id"] for step in steps}:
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
            key = step["id"]
            agent = assignments[key]["agent_id"]
            thread = targets[key]
            if owners.setdefault(agent, thread) != thread:
                raise ValueError("Agent thread changed")
            if threads.setdefault(thread, agent) != agent:
                raise ValueError("Agents must have independent threads")
            if agent in previous and previous[agent] not in step["depends_on"]:
                raise ValueError("Agent assignments must be acceptance-ordered")
            previous[agent] = key
    ids = {step["id"]: str(uuid5(UUID(workflow), step["id"])) for step in steps}
    result = []
    with jobs.db if commit else nullcontext():
        existing = {
            row["id"]
            for row in jobs.db.execute(
                "SELECT id FROM jobs WHERE workflow=? AND kind='task'", (workflow,)
            )
        }
        if existing and existing != set(ids.values()):
            raise ValueError("A submitted workflow cannot change its step set")
        for step in steps:
            item = {
                "id": ids[step["id"]],
                "workflow": workflow,
                "session": targets[step["id"]],
                "role": step["role"],
                "prompt": step["prompt"],
                "depends_on": [ids[dep] for dep in step["depends_on"]],
            }
            if "due" in step:
                item["due"] = step["due"]
            if assignments is not None:
                item["completion_policy"] = assignments[step["id"]].get(
                    "completion_policy", "manual"
                )
            result.append(
                jobs.enqueue(
                    item,
                    commit=False,
                    assignment=assignments[step["id"]] if assignments is not None else None,
                )
            )
    return result
