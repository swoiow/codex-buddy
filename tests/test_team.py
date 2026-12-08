from uuid import UUID, uuid4

import pytest

from codex_buddy.domain.jobs import JobRequest
from codex_buddy.domain.team import WorkflowManifest, workflow_job_id
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.team import submit_team
from codex_buddy.storage.database import Database


def test_independent_threads_and_join():
    store = Database(":memory:")
    jobs = Jobs(store)
    bindings = (("architect", "a"), ("backend", "b"), ("frontend", "f"), ("auditor", "q"))
    workflow = {
        "id": str(uuid4()),
        "steps": [
            {"id": "a", "role": "architect", "prompt": "contract"},
            {"id": "b", "role": "backend", "prompt": "backend", "depends_on": ["a"]},
            {"id": "f", "role": "frontend", "prompt": "frontend", "depends_on": ["a"]},
            {"id": "q", "role": "auditor", "prompt": "audit", "depends_on": ["b", "f"]},
        ],
    }
    manifest = WorkflowManifest.from_payload(workflow)
    a, b, f, q = submit_team(jobs, bindings, manifest)
    assert len(submit_team(jobs, bindings, manifest)) == 4
    assert jobs.claim("b", "app-server") is None

    def accept(item, turn):
        assert str(jobs.claim(item["session"], "app-server").id) == item["id"]
        jobs.bind(item["id"], turn)
        jobs.completed(item["session"], turn, "completed")
        jobs.review(item["id"], "accepted", "artifact digest")

    accept(a, "ta")
    accept(b, "tb")
    assert jobs.claim("q", "app-server") is None
    accept(f, "tf")
    assert str(jobs.claim("q", "app-server").id) == q["id"]
    assert len(jobs.handoff(jobs.get_record(UUID(q["id"])))) == 2
    store.close()


def test_atomic_rollback():
    store = Database(":memory:")
    jobs = Jobs(store)
    manifest = WorkflowManifest.from_payload(
        {
            "id": str(uuid4()),
            "steps": [
                {"id": "first", "role": "backend", "prompt": "valid"},
                {"id": "second", "role": "backend", "prompt": "valid", "depends_on": ["first"]},
            ],
        }
    )
    existing = jobs.enqueue(
        JobRequest.from_payload(
            {
                "id": str(workflow_job_id(manifest.id, "second")),
                "session": "unrelated",
                "prompt": "Unrelated task",
            }
        )
    )
    with pytest.raises(ValueError):
        submit_team(jobs, (("backend", "b"),), manifest)
    assert [job["id"] for job in jobs.list()] == [existing["id"]]
    assert jobs.get(str(workflow_job_id(manifest.id, "first"))) is None
    store.close()


from codex_buddy.domain.errors import WorkflowError
from codex_buddy.domain.team import WorkflowStep


def _step_payload(**overrides):
    payload = {"id": "a", "role": "architect", "prompt": "contract"}
    payload.update(overrides)
    return payload


def test_step_payload_rejects_unknown_and_missing_fields():
    with pytest.raises(WorkflowError):
        WorkflowStep.from_payload(_step_payload(bogus=1))
    with pytest.raises(WorkflowError):
        WorkflowStep.from_payload({"id": "a", "role": "architect"})
    with pytest.raises(WorkflowError):
        WorkflowManifest.from_payload({"id": str(uuid4()), "steps": [_step_payload()], "bogus": 1})


def test_step_payload_wraps_bad_due_and_bad_workflow_identity():
    for due in (None, 123, "not-a-date"):
        with pytest.raises(WorkflowError):
            WorkflowStep.from_payload(_step_payload(due=due))
    with pytest.raises(WorkflowError):
        WorkflowManifest.from_payload({"id": "not-a-uuid", "steps": [_step_payload()]})
    with pytest.raises(WorkflowError):
        WorkflowManifest.from_payload({"steps": [_step_payload()]})


def test_step_dict_round_trips_through_from_payload():
    step = WorkflowStep.from_payload(_step_payload(depends_on=[], due="2030-01-02T03:04:05+00:00"))
    assert WorkflowStep.from_payload(step.to_dict()) == step
    manifest = WorkflowManifest.from_payload({"id": str(uuid4()), "steps": [step.to_dict()]})
    assert manifest.steps == (step,)
