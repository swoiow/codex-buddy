import asyncio
from copy import deepcopy
from uuid import UUID, uuid4, uuid5

import pytest
from cells import json

from codex_buddy.config import Config
from codex_buddy.domain.composition import SuperTeam
from codex_buddy.domain.jobs import JobRequest
from codex_buddy.domain.revision import RevisionControl, RevisionRequest
from codex_buddy.domain.workspaces import WorkspaceSpec
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.services.replanning import Replanning
from codex_buddy.services.summary import WorkflowReports
from codex_buddy.storage.database import Database
from codex_buddy.wire import project


def context(path, root):
    store = Database(path)
    jobs = Jobs(store)
    evidence = TurnEvidence(store)
    catalog = {"learning": WorkspaceSpec(id="learning", path=root, label="Learning")}
    provision = ThreadProvisioning(store, jobs, catalog=catalog)
    return (
        store,
        jobs,
        evidence,
        provision,
        Replanning(jobs, store.revisions, store.transaction, provision),
    )


def assignment(key, agent, dependencies):
    return {
        "id": key,
        "agent_id": agent,
        "stage": key,
        "task": "Perform " + key,
        "acceptance": ["Review a concrete result."],
        "depends_on": dependencies,
    }


async def prepare(provision, root):
    team = SuperTeam.from_payload(
        {
            "id": str(uuid4()),
            "version": 2,
            "workspace_id": "learning",
            "objective": "Practice and review",
            "roles": [{"id": "coach", "name": "Coach", "base_prompt": "Give examples."}],
            "agents": [
                {"id": "a", "role_id": "coach"},
                {"id": "b", "role_id": "coach"},
            ],
            "assignments": [
                assignment("practice", "a", []),
                assignment("review", "b", ["practice"]),
                assignment("obsolete", "a", ["review"]),
            ],
        }
    )
    provision.enqueue_plan(team, root)
    allocated = []

    async def create(workspace, selection):
        assert workspace == root
        allocated.append(f"thread-{len(allocated)}")
        return allocated[-1]

    for _ in range(3):
        await provision.advance({root}, create, create_native=create)
    assert len(allocated) == 2
    return project(team)


def stage_job(jobs, workflow, stage):
    return jobs.get(str(uuid5(UUID(workflow), stage)))


def accept(jobs, job, turn):
    jobs.bind(job["id"], turn)
    jobs.completed(job["session"], turn, "completed")
    jobs.review(job["id"], "accepted", "Independently verified " + turn)


def revision(state, assignments):
    return {
        "id": str(uuid4()),
        "expected_revision": state["revision"],
        "boundary": state["boundary"],
        "reason": "Adapt future practice using reviewed findings.",
        "assignments": assignments,
    }


def test_hold_revision_restart_and_resume_preserve_evidence(tmp_path):
    async def scenario():
        root = str(tmp_path.resolve())
        path = str(tmp_path / "revision.db")
        store, jobs, evidence, provision, replanning = context(path, root)
        try:
            original = await prepare(provision, root)
            key = original["id"]
            first = stage_job(jobs, key, "practice")
            review = stage_job(jobs, key, "review")
            removed = stage_job(jobs, key, "obsolete")
            assert str(jobs.claim(first["session"], "app-server").id) == first["id"]
            jobs.bind(first["id"], "turn-first")
            held = replanning.control(
                UUID(key), RevisionControl.from_payload({"action": "hold", "expected_revision": 1})
            )
            assert held["held"] and not held["can_revise"]
            jobs.completed(first["session"], "turn-first", "completed")
            jobs.review(first["id"], "accepted", "Verified speaking exercise.")
            immutable = jobs.get(first["id"])
            assert jobs.claim(review["session"], "app-server") is None
            state = replanning.read(UUID(key))
            assert state["can_revise"]
            revised = deepcopy(original["assignments"][:2])
            revised[1]["task"] = "Review the weak points in the verified exercise."
            revised.append(assignment("followup", "a", ["review"]))
            body = revision(state, revised)

            invalid = deepcopy(body)
            invalid["assignments"][0]["task"] = "Rewrite accepted history."
            with pytest.raises(ValueError):
                replanning.apply(UUID(key), RevisionRequest.from_payload(invalid))
            assert jobs.get(first["id"]) == immutable
            assert jobs.get(removed["id"]) == removed
            stale = {**body, "boundary": "stale"}
            with pytest.raises(ValueError):
                replanning.apply(UUID(key), RevisionRequest.from_payload(stale))
            result = replanning.apply(UUID(key), RevisionRequest.from_payload(body))
            assert result["revision"] == 2 and result["held"]
            assert replanning.apply(UUID(key), RevisionRequest.from_payload(body)) == result
            assert jobs.get(first["id"]) == immutable
            assert jobs.get(removed["id"])["kind"] == "superseded"
            assert jobs.get(removed["id"])["state"] == "cancelled"
            assert jobs.get(review["id"])["session"] == review["session"]
            assert revised[1]["task"] in jobs.get(review["id"])["prompt"]
            followup = stage_job(jobs, key, "followup")
            assert followup["session"] == first["session"]
            assert set(json.loads(followup["dependencies"])) == {first["id"], review["id"]}
            assert jobs.claim(review["session"], "app-server") is None
            assert replanning.history(UUID(key), 1)["plan"] == original
            assert replanning.history(UUID(key), 2)["evidence"][0]["job_id"] == first["id"]
            assert (
                replanning.history(UUID(key), 2)["evidence"][0]["evidence"] == immutable["evidence"]
            )
            assert len(jobs.workflow_jobs(key)) == 3
            assert provision.get(key)["plan_revision"] == 2
            assert provision.get(key)["held"]
            with pytest.raises(ValueError):
                replanning.apply(
                    UUID(key), RevisionRequest.from_payload({**body, "id": str(uuid4())})
                )
        finally:
            store.close()

        store, jobs, evidence, provision, replanning = context(path, root)
        try:
            state = replanning.read(UUID(key))
            assert state["held"] and state["revision"] == 2
            assert jobs.claim(review["session"], "app-server") is None
            assert jobs.get(first["id"]) == immutable
            restored = deepcopy(state["plan"]["assignments"])
            restored.append(assignment("obsolete", "a", ["followup"]))
            with pytest.raises(ValueError):
                replanning.apply(UUID(key), RevisionRequest.from_payload(revision(state, restored)))
            with pytest.raises(ValueError):
                replanning.control(
                    UUID(key),
                    RevisionControl.from_payload({"action": "resume", "expected_revision": 1}),
                )
            replanning.control(
                UUID(key),
                RevisionControl.from_payload({"action": "resume", "expected_revision": 2}),
            )
            assert jobs.claim(first["session"], "app-server") is None
            claimed = jobs.claim(review["session"], "app-server")
            assert str(claimed.id) == review["id"]
            accept(jobs, jobs.get(str(claimed.id)), "turn-review")
            next_job = jobs.claim(first["session"], "app-server")
            assert str(next_job.id) == followup["id"]
            assert {str(item.job_id) for item in jobs.handoff(next_job)} == {
                first["id"],
                review["id"],
            }
            accept(jobs, jobs.get(str(next_job.id)), "turn-followup")
            assert jobs.claim(first["session"], "app-server") is None
            cfg = Config(database=path, hook_token="h" * 32, read_token="r" * 32, origins=())
            report = WorkflowReports(jobs, evidence, provision, provision.sessions, cfg).read(key)
            assert report["source_total"] == 3
            assert report["source_state"] == "accepted"
            assert removed["id"] not in {item["job"]["id"] for item in report["sources"]}
        finally:
            store.close()

    asyncio.run(scenario())


def test_hold_blocks_only_target_workflow_and_uncertain_work_cannot_revise(tmp_path):
    async def scenario():
        root = str(tmp_path.resolve())
        store, jobs, _, provision, replanning = context(":memory:", root)
        try:
            original = await prepare(provision, root)
            key = original["id"]
            first = stage_job(jobs, key, "practice")
            assert jobs.claim(first["session"], "app-server")
            accept(jobs, first, "turn-practice")
            review = stage_job(jobs, key, "review")
            assert jobs.claim(review["session"], "app-server")
            jobs.uncertain(review["id"])
            state = replanning.control(
                UUID(key), RevisionControl.from_payload({"action": "hold", "expected_revision": 1})
            )
            assert not state["can_revise"]
            body = revision(state, original["assignments"])
            with pytest.raises(ValueError):
                replanning.apply(UUID(key), RevisionRequest.from_payload(body))
            independent = jobs.enqueue(
                JobRequest.from_payload(
                    {"id": str(uuid4()), "session": "unrelated", "prompt": "Independent"}
                )
            )
            assert str(jobs.claim("unrelated", "app-server").id) == independent["id"]
            assert jobs.get(review["id"])["state"] == "uncertain"
        finally:
            store.close()

    asyncio.run(scenario())


from codex_buddy.domain.composition import Assignment
from codex_buddy.domain.errors import RevisionConflict


def test_revision_request_validates_elements_boundary_and_reason():
    good = {
        "id": str(uuid4()),
        "expected_revision": 1,
        "boundary": "practice",
        "reason": "Adapt future practice.",
        "assignments": [
            {
                "id": "practice",
                "agent_id": "coach-a",
                "stage": "Practice",
                "task": "Give a speaking exercise.",
                "acceptance": ["Include an example."],
                "depends_on": [],
            }
        ],
    }
    assert RevisionRequest.from_payload(good).boundary == "practice"
    with pytest.raises(RevisionConflict):
        RevisionRequest.from_payload({**good, "reason": "  "})
    with pytest.raises(RevisionConflict):
        RevisionRequest.from_payload({**good, "id": "not-a-uuid"})
    parsed = RevisionRequest.from_payload(good)
    with pytest.raises(RevisionConflict):
        RevisionRequest(
            id=parsed.id,
            expected_revision=1,
            boundary=123,
            reason="Adapt future practice.",
            assignments=parsed.assignments,
        )
    with pytest.raises(RevisionConflict):
        RevisionRequest(
            id=parsed.id,
            expected_revision=1,
            boundary="practice",
            reason="Adapt future practice.",
            assignments=("zzz",),
        )
    assert isinstance(parsed.assignments[0], Assignment)
