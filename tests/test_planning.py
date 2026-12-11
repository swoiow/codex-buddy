import asyncio
from copy import deepcopy
from uuid import UUID, uuid4

import pytest

from codex_buddy.domain.jobs import JobRequest
from codex_buddy.domain.planning import PlanningRequest, parse_proposal
from codex_buddy.domain.profiles import ProfileSaveRequest
from codex_buddy.domain.sessions import SessionCreateRequest
from codex_buddy.domain.workspaces import WorkspaceSpec
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.planning import Planning
from codex_buddy.services.profiles import Profiles
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.storage.database import Database
from codex_buddy.wire import encode, project


def proposal():
    return {
        "rationale": "One specialist suffices.",
        "roles": [{"id": "coach", "name": "Coach", "base_prompt": "Teach using examples."}],
        "agents": [{"id": "agent", "role_id": "coach"}],
        "assignments": [
            {
                "id": "practice",
                "agent_id": "agent",
                "stage": "Practice",
                "task": "Design a speaking exercise.",
                "acceptance": ["Include an example."],
                "depends_on": [],
            },
            {
                "id": "review",
                "agent_id": "agent",
                "stage": "Review",
                "task": "Review the exercise.",
                "acceptance": ["Identify an improvement."],
                "depends_on": [],
            },
        ],
    }


def request():
    return {
        "id": str(uuid4()),
        "session": "planner-thread",
        "workspace_id": "learning",
        "objective": "Improve spoken English",
        "max_agents": 1,
        "max_stages": 2,
        "profiles": [],
    }


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p.update(workspace_id="elsewhere"),
        lambda p: p.update(objective="Different task"),
        lambda p: p["agents"][0].update(selection={"model": "x", "provider": None}),
        lambda p: p["agents"][0].update(thread_id="existing"),
        lambda p: p["assignments"][0].update(depends_on=["review"]),
        lambda p: p["assignments"][0].update(acceptance=[]),
        lambda p: p["agents"].append({"id": "extra", "role_id": "coach"}),
        lambda p: p["assignments"].append({**p["assignments"][1], "id": "extra"}),
    ],
)
def test_proposal_rejects_invalid_structure_and_authority(change):
    output = proposal()
    change(output)
    with pytest.raises(ValueError):
        parse_proposal(encode(output), PlanningRequest.from_payload(request()))


def test_parser_accepts_one_agent_and_adds_required_stage_dependency():
    output = proposal()
    parsed = parse_proposal(encode(output), PlanningRequest.from_payload(request()))
    assert len(parsed.composition.agents) == 1
    assert parsed.composition.assignments[1].depends_on == ("practice",)
    for text in ("not JSON", "{}", "```json\n" + encode(output) + "\n```"):
        with pytest.raises((ValueError, TypeError)):
            parse_proposal(text, PlanningRequest.from_payload(request()))


def test_planner_turn_is_not_execution_authorization(tmp_path):
    async def scenario():
        root = str(tmp_path.resolve())
        catalog = {"learning": WorkspaceSpec(id="learning", path=root, label="Learning")}
        url = "ws://127.0.0.1:32008"
        database = str(tmp_path / "planner.db")
        store = Database(database)
        try:
            jobs = Jobs(store)
            evidence = TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, (), catalog, url)
            profiles = Profiles(store)
            planning = Planning(jobs, evidence, provision.sessions, profiles, store.planning)
            data = request()
            provision.enqueue_session(
                SessionCreateRequest.from_payload(
                    {"id": str(uuid4()), "name": "Planner", "workspace_id": "learning"}
                )
            )

            async def create(workspace, selection):
                assert workspace == root
                return data["session"]

            await provision.advance({root}, create)
            asset = {
                "id": str(uuid4()),
                "kind": "role",
                "name": "Coach",
                "expected_revision": 0,
                "content": {"name": "Coach", "base_prompt": "Use examples."},
            }
            saved = project(profiles.save(ProfileSaveRequest.from_payload(asset)))
            data["profiles"] = [{"id": saved["id"], "revision": saved["revision"]}]
            wrong = deepcopy(data)
            wrong["workspace_id"] = "other"
            with pytest.raises(ValueError):
                planning.enqueue(PlanningRequest.from_payload(wrong))
            assert not jobs.list()
            queued = planning.enqueue(PlanningRequest.from_payload(data))
            assert queued["state"] == "queued"
            assert planning.enqueue(PlanningRequest.from_payload(data)) == queued
            assert len(jobs.list()) == 1
            assert not provision.list()
            assert provision.capacity_used() == 1
            with pytest.raises(ValueError):
                planning.enqueue(PlanningRequest.from_payload({**data, "id": str(uuid4())}))
            asset["expected_revision"] = 1
            asset["content"]["base_prompt"] = "New method"
            profiles.save(ProfileSaveRequest.from_payload(asset))
            job = jobs.claim(data["session"], "app-server")
            assert job.kind == "planner"
            assert saved["content"]["base_prompt"] in job.prompt
            assert asset["content"]["base_prompt"] not in job.prompt
            jobs.bind(str(job.id), "plan-turn")
            jobs.completed(job.session, "plan-turn", "completed")
            evidence.register(job.session, "plan-turn", "completed", True)
            assert planning.read(job.id)["state"] == "projecting"

            class Runtime:
                thread = job.session

                async def request(self, method, params):
                    return {
                        "data": [
                            {
                                "id": "answer",
                                "type": "agentMessage",
                                "text": encode(proposal()),
                                "phase": "final_answer",
                            }
                        ],
                        "nextCursor": None,
                    }

            await evidence.project(Runtime(), "plan-turn")
            result = planning.read(job.id)
            assert result["state"] == "proposed"
            assert result["proposal"]["assignments"][1]["depends_on"] == ["practice"]
            assert result["digest"]
            assert not provision.list()
            assert len(jobs.list()) == 1
            with pytest.raises(ValueError):
                jobs.enqueue(
                    JobRequest.from_payload(
                        {
                            "id": str(uuid4()),
                            "session": job.session,
                            "prompt": "Execute",
                            "depends_on": [str(job.id)],
                        }
                    )
                )
        finally:
            store.close()

        store = Database(database)
        try:
            jobs = Jobs(store)
            evidence = TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, (), catalog, url)
            planning = Planning(jobs, evidence, provision.sessions, Profiles(store), store.planning)
            assert planning.read(UUID(data["id"])) == result
            assert planning.list()[0]["id"] == data["id"]
            assert not provision.list()
        finally:
            store.close()

    asyncio.run(scenario())


def test_instructions_shaped_proposal_parses_cleanly():
    # Written exactly as INSTRUCTIONS prescribe: acceptance is a list of
    # strings and depends_on references assignment ids, not stage labels.
    output = {
        "rationale": "Two specialists split build and review.",
        "roles": [
            {"id": "builder", "name": "Builder", "base_prompt": "Implement carefully."},
            {"id": "reviewer", "name": "Reviewer", "base_prompt": "Review critically."},
        ],
        "agents": [
            {"id": "agent-1", "role_id": "builder"},
            {"id": "agent-2", "role_id": "reviewer"},
        ],
        "assignments": [
            {
                "id": "build",
                "agent_id": "agent-1",
                "stage": "Build",
                "task": "Implement the change.",
                "acceptance": ["Tests pass.", "No regressions."],
                "depends_on": [],
            },
            {
                "id": "review",
                "agent_id": "agent-2",
                "stage": "Review",
                "task": "Review the change.",
                "acceptance": ["Findings are recorded."],
                "depends_on": ["build"],
            },
        ],
    }
    data = {**request(), "max_agents": 2, "max_stages": 2}
    parsed = parse_proposal(encode(output), PlanningRequest.from_payload(data))
    assert [item.id for item in parsed.composition.assignments] == ["build", "review"]
    assert parsed.composition.assignments[1].depends_on == ("build",)


@pytest.mark.parametrize(
    ("phase", "text", "expected"),
    [
        # Provider chains without phase=final_answer: the completed turn's
        # last agent message is the proposal source.
        (None, encode(proposal()), "proposed"),
        (None, "not JSON", "invalid"),
        ("final_answer", "not JSON", "invalid"),
        ("final_answer", "x" * 16001, "unavailable"),
    ],
)
def test_planner_output_selection_and_invalid_output(tmp_path, phase, text, expected):
    async def scenario():
        root = str(tmp_path.resolve())
        store = Database(":memory:")
        try:
            jobs = Jobs(store)
            evidence = TurnEvidence(store)
            provision = ThreadProvisioning(
                store,
                jobs,
                (),
                {"learning": WorkspaceSpec(id="learning", path=root, label="Learning")},
                "ws://127.0.0.1:32008",
            )
            data = request()
            provision.enqueue_session(
                SessionCreateRequest.from_payload(
                    {"id": str(uuid4()), "name": "Planner", "workspace_id": "learning"}
                )
            )

            async def create(workspace, selection):
                return data["session"]

            await provision.advance({root}, create)
            planning = Planning(jobs, evidence, provision.sessions, Profiles(store), store.planning)
            planning.enqueue(PlanningRequest.from_payload(data))
            job = jobs.claim(data["session"], "app-server")
            jobs.bind(str(job.id), "turn")
            jobs.completed(job.session, "turn", "completed")
            evidence.register(job.session, "turn", "completed", True)

            class Runtime:
                thread = job.session

                async def request(self, method, params):
                    item = {"id": "answer", "type": "agentMessage", "text": text}
                    if phase is not None:
                        item["phase"] = phase
                    return {"data": [item], "nextCursor": None}

            await evidence.project(Runtime(), "turn")
            result = planning.read(job.id)
            assert result["state"] == expected
            if expected == "proposed":
                assert result["proposal"]["assignments"]
                assert result["digest"]
            else:
                assert result["proposal"] is None
            assert not provision.list()
        finally:
            store.close()

    asyncio.run(scenario())


def test_planning_request_round_trip_and_strict_budget():
    data = request()
    command = PlanningRequest.from_payload(data)
    assert project(command) == data
    data["max_agents"] = True
    with pytest.raises(ValueError):
        PlanningRequest.from_payload(data)


from codex_buddy.domain.errors import PlanningError


def test_planning_request_errors_use_planning_domain():
    base = request()
    with pytest.raises(PlanningError):
        PlanningRequest.from_payload({**base, "objective": "  "})
    with pytest.raises(PlanningError):
        PlanningRequest.from_payload({**base, "workspace_id": "bad id!!"})
    with pytest.raises(PlanningError):
        PlanningRequest.from_payload({**base, "id": "not-a-uuid"})
    fields = {
        "id": uuid4(),
        "session": "planner-session",
        "workspace_id": "learning",
        "objective": "Plan a team",
        "max_agents": 2,
        "max_stages": 4,
        "profiles": (),
    }
    with pytest.raises(PlanningError):
        PlanningRequest(**{**fields, "session": 123})
