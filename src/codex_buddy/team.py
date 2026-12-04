"""Transactional multi-thread DAG creation with stable job IDs and role ownership."""

from uuid import UUID, uuid5

from .jobs import ROLES


def submit_team(jobs, role_threads, data):
    """Validate and atomically enqueue a role-bound workflow DAG."""
    workflow = UUID(data["id"])
    steps = data["steps"]
    if not isinstance(steps, list) or not 1 <= len(steps) <= 32:
        raise ValueError("A team requires 1–32 steps")
    bindings = dict(role_threads)
    by_id = {}
    for step in steps:
        name = step["id"]
        role = step["role"]
        deps = step.get("depends_on", [])
        if (
            not isinstance(name, str)
            or not 0 < len(name) <= 80
            or name in by_id
            or role not in ROLES
            or role not in bindings
        ):
            raise ValueError("Invalid step identity or unbound role")
        if (
            not isinstance(deps, list)
            or any(not isinstance(d, str) for d in deps)
            or len(set(deps)) != len(deps)
        ):
            raise ValueError("Invalid dependency list")
        by_id[name] = step
    order = []
    visiting = set()
    done = set()

    def visit(name):
        if name in visiting or name not in by_id:
            raise ValueError("Cycle or missing predecessor")
        if name in done:
            return
        visiting.add(name)
        for dep in by_id[name].get("depends_on", []):
            visit(dep)
        visiting.remove(name)
        done.add(name)
        order.append(name)

    for name in by_id:
        visit(name)
    ids = {name: str(uuid5(workflow, name)) for name in by_id}
    result = []
    # All inserts are committed together. A failed validation rolls back the entire DAG.
    with jobs.db:
        for name in order:
            step = by_id[name]
            item = {
                "id": ids[name],
                "workflow": str(workflow),
                "session": bindings[step["role"]],
                "role": step["role"],
                "prompt": step["prompt"],
                "depends_on": [ids[d] for d in step.get("depends_on", [])],
            }
            if "due" in step:
                item["due"] = step["due"]
            result.append(jobs.enqueue(item, commit=False))
    return result
