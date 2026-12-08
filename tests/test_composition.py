import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from cells import json

from codex_buddy.domain.composition import CompletionPolicy, ModelChoice, SuperTeam, TeamComposition
from codex_buddy.domain.jobs import JobRequest, render_prompt
from codex_buddy.domain.models import ModelSelection
from codex_buddy.domain.team import compile_team
from codex_buddy.domain.workspaces import WorkspaceSpec
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.storage.database import Database
from codex_buddy.wire import project


def plan():
    return {
        "id": str(uuid4()),
        "version": 2,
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
        team = SuperTeam.from_payload(authored)
        store = Database(db)
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs)
            provision.enqueue_plan(team, root)
            provision.enqueue_plan(team, root)
            assert provision.capacity_used() == 2
            changed = deepcopy(authored)
            changed["roles"][0]["base_prompt"] = "Different responsibility"
            revised = SuperTeam.from_payload(changed)
            with pytest.raises(ValueError):
                provision.enqueue_plan(revised, root)
            with pytest.raises(ValueError):
                provision.enqueue(compile_team(team), root)
            assert len(provision.list()) == 1
        finally:
            store.close()

        store = Database(db)
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs)
            saved = provision.read_plan(authored["id"])["plan"]
            assert saved["roles"] == authored["roles"]
            assert saved["assignments"] == project(team)["assignments"]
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
            jobs.bind(str(claimed.id), "turn-a")
            jobs.completed(first["session"], "turn-a", "completed")
            assert jobs.claim(second["session"], "app-server") is None
            jobs.review(first["id"], "accepted", "Exercise independently verified.")
            next_job = jobs.claim(second["session"], "app-server")
            assert str(next_job.id) == second["id"]
            handoff = jobs.handoff(next_job)
            assert str(handoff[0].job_id) == first["id"]
            assert handoff[0].assignment.agent_id == "coach-a"
            assert handoff[0].assignment.role_id == "language-coach"
            assert handoff[0].evidence == jobs.get(first["id"])["evidence"]
            assert next_job.assignment.agent_id == "coach-b"
        finally:
            store.close()

    asyncio.run(scenario())


def test_single_custom_agent_needs_no_registry():
    authored = plan()
    authored["agents"].pop()
    authored["assignments"].pop()
    team = SuperTeam.from_payload(authored)
    manifest = compile_team(team)
    assert len(manifest.steps) == len(team.composition.agents) == 1
    assert not manifest.steps[0].depends_on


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
        SuperTeam.from_payload(authored)


def multi_stage_plan():
    authored = plan()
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
        team = SuperTeam.from_payload(authored)
        root = str(tmp_path.resolve())
        db = str(tmp_path / "agents.db")
        catalog = {"learning": WorkspaceSpec(id="learning", path=root, label="Learning")}
        allocations = []

        async def create(workspace, selection):
            assert workspace == root
            allocations.append(selection)
            return f"thread-{len(allocations)}"

        store = Database(db)
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, catalog=catalog, providers=("a", "b"))
            provision.enqueue_plan(team, root)
            assert provision.capacity_used() == 2
            await provision.advance({root}, create, create_native=create)
            assert not jobs.list()
        finally:
            store.close()

        store = Database(db)
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, catalog=catalog, providers=("a", "b"))
            await provision.advance({root}, create, create_native=create)
            await provision.advance({root}, create, create_native=create)
            assert allocations == [
                ModelSelection.from_payload(agent["selection"]) for agent in authored["agents"]
            ]
            by_stage = {
                json.loads(job["assignment"])["assignment_id"]: job
                for job in jobs.workflow_jobs(authored["id"])
            }
            practice, review, followup = (by_stage[k] for k in ("practice", "review", "followup"))
            assert practice["session"] == followup["session"] != review["session"]
            assert provision.binding_for_thread(practice["session"]).selection == allocations[0]
            assert provision.binding_for_thread(review["session"]).selection == allocations[1]
            projection = provision.get(authored["id"])
            assert len(projection["threads"]) == 2
            assert sorted(len(thread["assignments"]) for thread in projection["threads"]) == [1, 2]
            assert set(json.loads(followup["dependencies"])) == {practice["id"], review["id"]}
            assert str(jobs.claim(practice["session"], "app-server").id) == practice["id"]
            assert jobs.claim(practice["session"], "app-server") is None
            assert jobs.claim(review["session"], "app-server") is None
            jobs.bind(practice["id"], "practice-turn")
            jobs.completed(practice["session"], "practice-turn", "completed")
            assert jobs.claim(practice["session"], "app-server") is None
            jobs.review(practice["id"], "accepted", "Practice verified")
            assert jobs.claim(practice["session"], "app-server") is None
            assert str(jobs.claim(review["session"], "app-server").id) == review["id"]
            jobs.bind(review["id"], "review-turn")
            jobs.completed(review["session"], "review-turn", "completed")
            jobs.review(review["id"], "accepted", "Review verified")
            assert str(jobs.claim(practice["session"], "app-server").id) == followup["id"]
            assert len(allocations) == 2
            changed = deepcopy(authored)
            changed["agents"][0]["selection"] = changed["agents"][1]["selection"]
            revised = SuperTeam.from_payload(changed)
            with pytest.raises(ValueError):
                provision.enqueue_plan(revised, root)
        finally:
            store.close()

        store = Database(db)
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, catalog=catalog, providers=("b",))
            with pytest.raises(ValueError):
                provision.binding_for_thread(practice["session"]).selection
            assert provision.binding_for_thread(review["session"]).selection == allocations[1]
            assert jobs.get(followup["id"])["state"] == "uncertain"
        finally:
            store.close()

    asyncio.run(scenario())


def test_stage_chain_rejects_cycle_and_agent_budget():
    authored = multi_stage_plan()
    authored["assignments"][0]["depends_on"] = ["followup"]
    with pytest.raises(ValueError):
        SuperTeam.from_payload(authored)
    authored = multi_stage_plan()
    authored["assignments"][2]["depends_on"] = []
    team = SuperTeam.from_payload(authored)
    followup = team.composition.assignment("followup")
    assert followup.depends_on == ("practice",)
    assert len(team.composition.agents) == 2
    for i in range(30):
        authored["assignments"].append({**authored["assignments"][2], "id": f"stage-{i}"})
    with pytest.raises(ValueError):
        SuperTeam.from_payload(authored)


def test_revoked_provider_blocks_preparation_before_allocation(tmp_path):
    async def scenario():
        authored = multi_stage_plan()
        team = SuperTeam.from_payload(authored)
        root = str(tmp_path.resolve())
        store = Database(str(tmp_path / "revoked.db"))
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, providers=("a", "b"))
            provision.enqueue_plan(team, root)
        finally:
            store.close()

        store = Database(str(tmp_path / "revoked.db"))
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


def test_domain_snapshot_detaches_inputs_and_resolves_all_three_selection_states():
    authored = multi_stage_plan()
    authored["agents"][0].pop("selection")
    authored["agents"][1]["selection"] = {}
    team = SuperTeam.from_payload(authored)
    shared = ModelSelection(model="shared", provider="a")
    choices = team.composition.allocation_selections(shared, providers=("a", "b"))
    assert choices == {"coach-a": shared, "coach-b": None}
    authored["roles"][0]["base_prompt"] = "Changed after authorization"
    authored["assignments"][0]["acceptance"].clear()
    payload = project(team)
    assert payload["roles"][0]["base_prompt"] != authored["roles"][0]["base_prompt"]
    assert team.composition.assignment("practice").acceptance
    payload["assignments"][0]["depends_on"].append("review")
    assert not team.composition.assignment("practice").depends_on
    assert team.composition.assignment("followup").agent_id == "coach-a"
    assert team == SuperTeam.from_payload(project(team))


def test_reusable_structure_needs_no_execution_identity_or_model_authority():
    authored = plan()
    content = {key: authored[key] for key in ("roles", "agents", "assignments")}
    composition = TeamComposition.from_payload(content, allow_selection=False)
    team = SuperTeam.from_payload(authored)
    assert composition == team.composition
    assert project(composition) == {
        key: project(team)[key] for key in ("roles", "agents", "assignments")
    }
    content["agents"][0]["selection"] = {}
    with pytest.raises(ValueError):
        TeamComposition.from_payload(content, allow_selection=False)


def test_combined_prompt_budget_rejects_individually_valid_fields():
    authored = plan()
    authored["roles"][0]["base_prompt"] = "a" * 8000
    authored["objective"] = "b" * 8000
    with pytest.raises(ValueError):
        SuperTeam.from_payload(authored)


def test_selection_modes_and_completion_policy_have_one_authority():
    authored = multi_stage_plan()
    authored["agents"][0].pop("selection")
    authored["agents"][1]["selection"] = {}
    authored["assignments"][0]["completion_policy"] = "runtime_completed"
    team = SuperTeam.from_payload(authored)
    assert team.composition.agent("coach-a").selection is ModelChoice.INHERIT
    assert team.composition.agent("coach-b").selection is ModelChoice.NATIVE_DEFAULT
    metadata = team.composition.assignment_metadata()["practice"]
    assert metadata.completion_policy is CompletionPolicy.RUNTIME_COMPLETED

    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        with pytest.raises(ValueError):
            jobs.enqueue(
                JobRequest(
                    id=uuid4(),
                    session="owned",
                    workflow=team.id,
                    prompt="Execute the stage",
                    completion_policy=CompletionPolicy.MANUAL,
                    assignment=metadata,
                )
            )
        assert jobs.list() == []
    finally:
        store.close()


from codex_buddy.domain.composition import Assignment
from codex_buddy.domain.errors import CompositionError


def _assignment(**overrides):
    fields = {
        "id": "practice",
        "agent_id": "coach-a",
        "stage": "Practice",
        "task": "Give a speaking exercise.",
        "acceptance": ("Include an example.",),
        "depends_on": (),
    }
    fields.update(overrides)
    return Assignment(**fields)


def test_assignment_rejects_raw_string_policy_but_payload_boundary_converts():
    with pytest.raises(CompositionError):
        _assignment(completion_policy="manual")
    parsed = Assignment.from_payload(
        {
            "id": "practice",
            "agent_id": "coach-a",
            "stage": "Practice",
            "task": "Give a speaking exercise.",
            "acceptance": ["Include an example."],
            "depends_on": [],
            "completion_policy": "manual",
        }
    )
    assert parsed.completion_policy is CompletionPolicy.MANUAL
    with pytest.raises(CompositionError):
        Assignment.from_payload(
            {
                "id": "practice",
                "agent_id": "coach-a",
                "stage": "Practice",
                "task": "Give a speaking exercise.",
                "acceptance": ["Include an example."],
                "depends_on": [],
                "completion_policy": "bogus",
            }
        )


def test_assignment_rejects_invalid_dependency_identity_at_construction():
    with pytest.raises(CompositionError):
        _assignment(depends_on=("not a valid id!!",))


def test_super_team_rejects_raw_string_failure_policy_but_payload_converts():
    authored = plan()
    team = SuperTeam.from_payload(authored)
    with pytest.raises(CompositionError):
        SuperTeam(
            id=team.id,
            workspace_id=team.workspace_id,
            objective=team.objective,
            composition=team.composition,
            failure_policy="stop_pending",
        )
    converted = SuperTeam.from_payload({**authored, "failure_policy": "stop_pending"})
    assert converted.failure_policy is not None
    with pytest.raises(CompositionError):
        SuperTeam.from_payload({**authored, "failure_policy": "bogus"})


def test_agent_explicit_null_selection_means_inherit():
    authored = plan()
    authored["agents"][0]["selection"] = None
    team = SuperTeam.from_payload(authored)
    assert team.composition.agent("coach-a").selection is ModelChoice.INHERIT
