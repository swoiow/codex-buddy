import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from codex_buddy.composition import SuperTeam
from codex_buddy.evidence import TurnEvidence
from codex_buddy.jobs import Jobs
from codex_buddy.profiles import ProfileConflict, Profiles
from codex_buddy.provisioning import ThreadProvisioning
from codex_buddy.store import Store


def team_content():
    return {
        "roles": [{"id": "coach", "name": "Coach", "base_prompt": "Use examples."}],
        "agents": [{"id": "a", "role_id": "coach"}],
        "assignments": [
            {
                "id": "practice",
                "agent_id": "a",
                "stage": "Practice",
                "task": "Practice an answer.",
                "acceptance": ["Provide an example."],
                "depends_on": [],
            },
            {
                "id": "review",
                "agent_id": "a",
                "stage": "Review",
                "task": "Review the answer.",
                "acceptance": ["Identify an improvement."],
                "depends_on": [],
            },
        ],
    }


def request(kind, content):
    return {
        "id": str(uuid4()),
        "kind": kind,
        "name": "Reusable asset",
        "expected_revision": 0,
        "content": content,
    }


def test_revision_compare_and_swap_is_durable(tmp_path):
    db = str(tmp_path / "profiles.db")
    original = request("role", {"name": "Coach", "base_prompt": "Use examples."})
    store = Store(db)
    other = Store(db)
    try:
        library = Profiles(store)
        concurrent = Profiles(other)
        first = library.save(original)
        assert library.save(original)["revision"] == first["revision"]
        edit = deepcopy(original)
        edit["expected_revision"] = first["revision"]
        edit["content"]["base_prompt"] = "Give evidence."
        second = library.save(edit)
        assert second["revision"] == first["revision"] + 1
        assert concurrent.save(edit)["revision"] == second["revision"]
        stale = deepcopy(edit)
        stale["content"]["base_prompt"] = "Overwrite without checking."
        with pytest.raises(ProfileConflict):
            concurrent.save(stale)
        assert len(library.list()) == 1
        assert library.list()[0]["revision"] == second["revision"]
        assert "content" not in library.list()[0]
    finally:
        other.close()
        store.close()

    store = Store(db)
    try:
        library = Profiles(store)
        assert library.get(original["id"])["content"] == edit["content"]
        assert library.get(original["id"], first["revision"])["content"] == original["content"]
    finally:
        store.close()


def test_profile_edits_do_not_change_authorized_plan(tmp_path):
    async def scenario():
        store = Store(":memory:")
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs)
            library = Profiles(store)
            asset = request("team", team_content())
            saved = library.save(asset)
            assert not provision.list()
            assert not jobs.list()
            assert provision.capacity_used() == 0
            authored = {
                "id": str(uuid4()),
                "version": 2,
                "workspace_id": "learning",
                "objective": "Improve a speaking response",
                **saved["content"],
            }
            team = SuperTeam.from_payload(authored)
            root = str(tmp_path.resolve())
            provision.enqueue_plan(team, root)
            revision = deepcopy(asset)
            revision["expected_revision"] = saved["revision"]
            revision["content"]["roles"][0]["base_prompt"] = "Use a different method."
            library.save(revision)
            assert provision.read_plan(str(team.id))["plan"] == team.to_payload()
            allocated = []

            async def create(workspace, selection):
                allocated.append((workspace, selection))
                return "owned-thread"

            await provision.advance({root}, create, create_native=create)
            await provision.advance({root}, create, create_native=create)
            assert len(allocated) == 1
            first = jobs.claim("owned-thread", "app-server")
            assert asset["content"]["roles"][0]["base_prompt"] in first["prompt"]
            assert revision["content"]["roles"][0]["base_prompt"] not in first["prompt"]
            assert jobs.claim("owned-thread", "app-server") is None
            jobs.bind(first["id"], "first-turn")
            jobs.completed(first["session"], "first-turn", "completed")
            jobs.review(first["id"], "accepted", "Practice reviewed")
            assert jobs.claim("owned-thread", "app-server") is not None
            assert len(library.list()) == 1
        finally:
            store.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p.update(workspace_id="private"),
        lambda p: p.update(objective="Specific user task"),
        lambda p: p["agents"][0].update(selection={"provider": "x", "model": "y"}),
        lambda p: p["agents"][0].update(thread_id="existing"),
        lambda p: p["assignments"][0].update(depends_on=["review"]),
        lambda p: p["assignments"][0].update(acceptance=[]),
    ],
)
def test_invalid_profile_does_not_persist_or_allocate(change):
    store = Store(":memory:")
    try:
        jobs = Jobs(store)
        TurnEvidence(store)
        provision = ThreadProvisioning(store, jobs)
        library = Profiles(store)
        content = team_content()
        change(content)
        with pytest.raises(ValueError):
            library.save(request("team", content))
        assert not library.list()
        assert not jobs.list()
        assert provision.capacity_used() == 0
    finally:
        store.close()
