import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from cells import json

from codex_buddy.composition import compile_plan
from codex_buddy.evidence import TurnEvidence
from codex_buddy.jobs import Jobs, render_prompt
from codex_buddy.provisioning import ThreadProvisioning
from codex_buddy.store import Store


def plan():
    return {
        "id": str(uuid4()),
        "version": 1,
        "workspace_id": "learning",
        "objective": "Improve spoken English",
        "roles": [
            {
                "id": "language-coach",
                "name": "Language coach",
                "base_prompt": "Teach through examples and distinguish evidence from opinion.",
            }
        ],
        "agents": [
            {"id": "coach-a", "role_id": "language-coach"},
            {"id": "coach-b", "role_id": "language-coach"},
        ],
        "assignments": [
            {
                "id": "practice",
                "agent_id": "coach-a",
                "stage": "Practice",
                "task": "Give a speaking exercise.",
                "acceptance": ["Include an example."],
                "depends_on": [],
            },
            {
                "id": "review",
                "agent_id": "coach-b",
                "stage": "Review",
                "task": "Review the accepted exercise.",
                "acceptance": ["Identify a concrete improvement."],
                "depends_on": ["practice"],
            },
        ],
    }


def test_open_role_plan_persists_and_runs_through_existing_acceptance_gate(tmp_path):
    async def scenario():
        root = str(tmp_path.resolve())
        db = str(tmp_path / "plans.db")
        authored = plan()
        normalized, manifest = compile_plan(authored)
        store = Store(db)
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs)
            provision.enqueue(manifest, root, plan=normalized)
            provision.enqueue(manifest, root, plan=normalized)
            assert provision.capacity_used() == 2
            changed = deepcopy(authored)
            changed["roles"][0]["base_prompt"] = "Different responsibility"
            revised, revised_manifest = compile_plan(changed)
            with pytest.raises(ValueError):
                provision.enqueue(revised_manifest, root, plan=revised)
            with pytest.raises(ValueError):
                provision.enqueue(manifest, root)
            assert len(provision.list()) == 1
        finally:
            store.close()

        store = Store(db)
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs)
            saved = provision.read_plan(authored["id"])["plan"]
            assert saved["roles"] == authored["roles"]
            assert saved["assignments"] == authored["assignments"]
            allocated = []

            async def create(workspace, selection):
                assert workspace == root
                allocated.append(f"thread-{len(allocated)}")
                return allocated[-1]

            for _ in range(3):
                await provision.advance({root}, create)
            assert len(allocated) == 2
            by_stage = {
                json.loads(job["assignment"])["assignment_id"]: job
                for job in jobs.workflow_jobs(authored["id"])
            }
            first, second = by_stage["practice"], by_stage["review"]
            assert first["session"] != second["session"]
            assert jobs.claim(second["session"], "app-server") is None
            claimed = jobs.claim(first["session"], "app-server")
            rendered = render_prompt(claimed)
            assert authored["roles"][0]["base_prompt"] in rendered
            assert authored["objective"] in rendered
            assert authored["assignments"][0]["task"] in rendered
            assert authored["assignments"][0]["acceptance"][0] in rendered
            jobs.bind(claimed["id"], "turn-a")
            jobs.completed(first["session"], "turn-a", "completed")
            assert jobs.claim(second["session"], "app-server") is None
            jobs.review(first["id"], "accepted", "Exercise independently verified.")
            next_job = jobs.claim(second["session"], "app-server")
            assert next_job["id"] == second["id"]
            handoff = jobs.handoff(next_job)
            assert handoff[0]["job_id"] == first["id"]
            assert handoff[0]["assignment"]["agent_id"] == "coach-a"
            assert handoff[0]["assignment"]["role_id"] == "language-coach"
            assert handoff[0]["evidence"] == jobs.get(first["id"])["evidence"]
            assert json.loads(next_job["assignment"])["agent_id"] == "coach-b"
        finally:
            store.close()

    asyncio.run(scenario())


def test_single_custom_agent_needs_no_registry():
    authored = plan()
    authored["agents"].pop()
    authored["assignments"].pop()
    normalized, manifest = compile_plan(authored)
    assert len(manifest["steps"]) == len(normalized["agents"]) == 1
    assert not manifest["steps"][0]["depends_on"]


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p["agents"][0].update(role_id="missing"),
        lambda p: p["assignments"][0].update(depends_on=["review"]),
        lambda p: p["assignments"][1].update(agent_id="coach-a"),
        lambda p: p["assignments"][0].update(acceptance=[]),
        lambda p: p["assignments"][0].update(task="x" * 8001),
        lambda p: p["agents"][0].update(sandbox="danger-full-access"),
        lambda p: p["assignments"][0].update(depends_on=["missing"]),
        lambda p: p["roles"].append(deepcopy(p["roles"][0])),
    ],
)
def test_invalid_plan_cannot_enter_provisioning(change):
    authored = plan()
    change(authored)
    with pytest.raises(ValueError):
        compile_plan(authored)
