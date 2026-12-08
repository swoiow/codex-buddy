"""Workflow submission through the job ledger."""

from collections.abc import Iterable, Mapping

from codex_buddy.domain.composition import AssignmentMetadata
from codex_buddy.domain.errors import WorkflowError
from codex_buddy.domain.jobs import JobRequest
from codex_buddy.domain.team import WorkflowManifest, workflow_job_id
from codex_buddy.services.jobs import Jobs


def submit_team(
    jobs: Jobs,
    role_threads: Iterable[tuple[str, str]] | Mapping[str, str],
    manifest: WorkflowManifest,
    *,
    step_threads: Mapping[str, str] | None = None,
    commit: bool = True,
    assignments: dict[str, AssignmentMetadata] | None = None,
) -> list[dict[str, object]]:
    """Enqueue a static-role or explicitly provisioned per-step DAG atomically."""
    workflow, steps = manifest.id, manifest.steps
    bindings = dict(role_threads)
    if step_threads is None:
        targets = {step.id: bindings.get(step.role) for step in steps}
    else:
        targets = dict(step_threads)
        if set(targets) != {step.id for step in steps}:
            raise WorkflowError("Every step requires its own provisioned thread")
        if assignments is None and len(set(targets.values())) != len(targets):
            raise WorkflowError("Dynamic steps must have independent threads")
    if any(not isinstance(t, str) or not 0 < len(t) <= 256 for t in targets.values()):
        raise WorkflowError("Unbound team step")
    if assignments is not None and (step_threads is None or set(assignments) != set(targets)):
        raise WorkflowError("Invalid plan assignment mapping")
    if assignments is not None:
        owners = {}
        threads = {}
        previous = {}
        for step in steps:
            key = step.id
            agent = assignments[key].agent_id
            thread = targets[key]
            if owners.setdefault(agent, thread) != thread:
                raise WorkflowError("Agent thread changed")
            if threads.setdefault(thread, agent) != agent:
                raise WorkflowError("Agents must have independent threads")
            if agent in previous and previous[agent] not in step.depends_on:
                raise WorkflowError("Agent assignments must be acceptance-ordered")
            previous[agent] = key
    ids = {step.id: workflow_job_id(manifest.id, step.id) for step in steps}
    entries = tuple(
        JobRequest(
            id=ids[step.id],
            workflow=workflow,
            session=targets[step.id],
            role=step.role,
            prompt=step.prompt,
            depends_on=tuple(ids[dep] for dep in step.depends_on),
            due=step.due,
            assignment=assignments[step.id] if assignments is not None else None,
        )
        for step in steps
    )
    return jobs.enqueue_workflow(workflow, entries, commit=commit)
