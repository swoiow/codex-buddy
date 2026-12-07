from uuid import UUID, uuid4

import pytest

from codex_buddy.jobs import JobRequest, Jobs
from codex_buddy.store import Store
from codex_buddy.team import WorkflowManifest, submit_team, workflow_job_id


def test_independent_threads_and_join():
    store = Store(":memory:")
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
    store = Store(":memory:")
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
