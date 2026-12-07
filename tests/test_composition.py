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
                await provision.advance({root}, create, create_native=create)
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
        lambda p: p["assignments"][0].update(completion_policy="skip_verification"),
        lambda p: p.update(failure_policy="assume_success"),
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


def multi_stage_plan():
    authored = plan()
    authored["version"] = 2
    authored["agents"][0]["selection"] = {"model": "a-model", "provider": "a"}
    authored["agents"][1]["selection"] = {"model": "b-model", "provider": "b"}
    authored["assignments"].append(
        {
            "id": "followup",
            "agent_id": "coach-a",
            "stage": "Follow up",
            "task": "Practice the improvement identified by the reviewer.",
            "acceptance": ["Show improvement."],
            "depends_on": ["review"],
        }
    )
    return authored


def test_agent_reuses_context_and_distinct_provider_binding_across_restart(tmp_path):
    async def scenario():
        authored = multi_stage_plan()
        normalized, manifest = compile_plan(authored, providers=("a", "b"))
        root = str(tmp_path.resolve())
        db = str(tmp_path / "agents.db")
        catalog = {"learning": {"path": root, "label": "Learning"}}
        allocations = []

        async def create(workspace, selection):
            assert workspace == root
            allocations.append(selection)
            return f"thread-{len(allocations)}"

        store = Store(db)
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, catalog=catalog, providers=("a", "b"))
            provision.enqueue(manifest, root, plan=normalized)
            assert provision.capacity_used() == 2
            await provision.advance({root}, create, create_native=create)
            assert not jobs.list()
        finally:
            store.close()

        store = Store(db)
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, catalog=catalog, providers=("a", "b"))
            await provision.advance({root}, create, create_native=create)
            await provision.advance({root}, create, create_native=create)
            assert allocations == [agent["selection"] for agent in authored["agents"]]
            by_stage = {
                json.loads(job["assignment"])["assignment_id"]: job
                for job in jobs.workflow_jobs(authored["id"])
            }
            practice, review, followup = (by_stage[k] for k in ("practice", "review", "followup"))
            assert practice["session"] == followup["session"] != review["session"]
            assert provision.selection_for_thread(practice["session"]) == allocations[0]
            assert provision.selection_for_thread(review["session"]) == allocations[1]
            projection = provision.get(authored["id"])
            assert len(projection["threads"]) == 2
            assert sorted(len(thread["assignments"]) for thread in projection["threads"]) == [1, 2]
            assert set(json.loads(followup["dependencies"])) == {practice["id"], review["id"]}
            assert jobs.claim(practice["session"], "app-server")["id"] == practice["id"]
            assert jobs.claim(practice["session"], "app-server") is None
            assert jobs.claim(review["session"], "app-server") is None
            jobs.bind(practice["id"], "practice-turn")
            jobs.completed(practice["session"], "practice-turn", "completed")
            assert jobs.claim(practice["session"], "app-server") is None
            jobs.review(practice["id"], "accepted", "Practice verified")
            assert jobs.claim(practice["session"], "app-server") is None
            assert jobs.claim(review["session"], "app-server")["id"] == review["id"]
            jobs.bind(review["id"], "review-turn")
            jobs.completed(review["session"], "review-turn", "completed")
            jobs.review(review["id"], "accepted", "Review verified")
            assert jobs.claim(practice["session"], "app-server")["id"] == followup["id"]
            assert len(allocations) == 2
            changed = deepcopy(authored)
            changed["agents"][0]["selection"] = changed["agents"][1]["selection"]
            revised, revised_manifest = compile_plan(changed, providers=("a", "b"))
            with pytest.raises(ValueError):
                provision.enqueue(revised_manifest, root, plan=revised)
        finally:
            store.close()

        store = Store(db)
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, catalog=catalog, providers=("b",))
            with pytest.raises(ValueError):
                provision.selection_for_thread(practice["session"])
            assert provision.selection_for_thread(review["session"]) == allocations[1]
            assert jobs.get(followup["id"])["state"] == "uncertain"
        finally:
            store.close()

    asyncio.run(scenario())


def test_stage_chain_rejects_cycle_and_agent_budget():
    authored = multi_stage_plan()
    authored["assignments"][0]["depends_on"] = ["followup"]
    with pytest.raises(ValueError):
        compile_plan(authored, providers=("a", "b"))
    authored = multi_stage_plan()
    authored["assignments"][2]["depends_on"] = []
    normalized, manifest = compile_plan(authored, providers=("a", "b"))
    followup = next(item for item in manifest["steps"] if item["id"] == "followup")
    assert followup["depends_on"] == ["practice"]
    assert len(normalized["agents"]) == 2
    for i in range(30):
        authored["assignments"].append({**authored["assignments"][2], "id": f"stage-{i}"})
    with pytest.raises(ValueError):
        compile_plan(authored, providers=("a", "b"))


def test_revoked_provider_blocks_preparation_before_allocation(tmp_path):
    async def scenario():
        authored = multi_stage_plan()
        normalized, manifest = compile_plan(authored, providers=("a", "b"))
        root = str(tmp_path.resolve())
        store = Store(str(tmp_path / "revoked.db"))
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, providers=("a", "b"))
            provision.enqueue(manifest, root, plan=normalized)
        finally:
            store.close()

        store = Store(str(tmp_path / "revoked.db"))
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, providers=("a",))
            calls = []

            async def create(workspace, selection):
                calls.append(selection)
                return "unexpected"

            await provision.advance({root}, create, create_native=create)
            assert not calls
            assert not jobs.list()
            assert provision.get(authored["id"])["state"] == "uncertain"
        finally:
            store.close()

    asyncio.run(scenario())
