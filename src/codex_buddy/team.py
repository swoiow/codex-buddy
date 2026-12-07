"""Validate team workflows and enqueue their jobs through the existing ledger."""

from datetime import UTC, datetime
from typing import NotRequired, TypedDict
from uuid import UUID, uuid5

from .composition import (
    MAX_ASSIGNMENTS,
    MAX_PROMPT,
    AssignmentMetadata,
    SuperTeam,
    dependency_order,
)
from .jobs import ROLES, Jobs


class WorkflowStep(TypedDict):
    """Existing executable step wire contract."""

    id: str
    role: str
    prompt: str
    depends_on: list[str]
    due: NotRequired[str]


class WorkflowManifest(TypedDict):
    """Execution projection of a team, not a second domain model."""

    id: str
    steps: list[WorkflowStep]


def compile_team(team: SuperTeam) -> WorkflowManifest:
    """Project an already validated team into the existing execution DAG."""
    return {
        "id": str(team.id),
        "steps": [
            {
                "id": item.id,
                "role": "operator",
                "prompt": team.context_for(item.id).render(),
                "depends_on": list(item.depends_on),
            }
            for item in team.composition.assignments
        ],
    }


def workflow_job_id(workflow_id: str | UUID, assignment_id: str) -> str:
    """Use deterministic identity for idempotent job submission and revisions."""
    key = workflow_id if isinstance(workflow_id, UUID) else UUID(workflow_id)
    return str(uuid5(key, assignment_id))


def validate_workflow(
    data: object, *, max_steps: int = MAX_ASSIGNMENTS
) -> tuple[str, list[WorkflowStep]]:
    """Return a normalized workflow ID and dependency-ordered steps."""
    if not isinstance(data, dict):
        raise ValueError("Invalid workflow")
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
            or not 0 < len(prompt.strip()) <= MAX_PROMPT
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
    ordered = dependency_order({key: item["depends_on"] for key, item in by_id.items()})
    return workflow, [by_id[key] for key in ordered]


def submit_team(
    jobs: Jobs,
    role_threads,
    data,
    *,
    step_threads=None,
    commit=True,
    assignments: dict[str, AssignmentMetadata] | None = None,
):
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
    ids = {step["id"]: workflow_job_id(workflow, step["id"]) for step in steps}
    entries = []
    for step in steps:
        metadata = assignments[step["id"]] if assignments is not None else None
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
        if metadata is not None:
            item["completion_policy"] = metadata["completion_policy"]
        entries.append((item, metadata))
    return jobs.enqueue_workflow(workflow, entries, commit=commit)
