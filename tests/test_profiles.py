import asyncio
from copy import deepcopy
from uuid import UUID, uuid4

import pytest

from codex_buddy.domain.composition import SuperTeam
from codex_buddy.domain.events import project_hook
from codex_buddy.domain.profiles import ProfileConflict, ProfileSaveRequest
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.profiles import Profiles
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.storage.database import Database
from codex_buddy.wire import project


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
    store = Database(db)
    other = Database(db)
    try:
        library = Profiles(store)
        concurrent = Profiles(other)
        first = library.save(ProfileSaveRequest.from_payload(original))
        assert library.save(ProfileSaveRequest.from_payload(original)).revision == first.revision
        edit = deepcopy(original)
        edit["expected_revision"] = first.revision
        edit["content"]["base_prompt"] = "Give evidence."
        second = library.save(ProfileSaveRequest.from_payload(edit))
        assert second.revision == first.revision + 1
        assert concurrent.save(ProfileSaveRequest.from_payload(edit)).revision == second.revision
        stale = deepcopy(edit)
        stale["content"]["base_prompt"] = "Overwrite without checking."
        with pytest.raises(ProfileConflict):
            concurrent.save(ProfileSaveRequest.from_payload(stale))
        assert len(library.list()) == 1
        assert library.list()[0].revision == second.revision
        assert "content" not in project(library.list()[0])
    finally:
        other.close()
        store.close()

    store = Database(db)
    try:
        library = Profiles(store)
        assert project(library.get(UUID(original["id"])).content) == edit["content"]
        assert (
            project(library.get(UUID(original["id"]), first.revision).content)
            == original["content"]
        )
    finally:
        store.close()


def test_profile_edits_do_not_change_authorized_plan(tmp_path):
    async def scenario():
        store = Database(":memory:")
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs)
            library = Profiles(store)
            asset = request("team", team_content())
            saved = project(library.save(ProfileSaveRequest.from_payload(asset)))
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
            library.save(ProfileSaveRequest.from_payload(revision))
            assert provision.read_plan(str(team.id))["plan"] == project(team)
            allocated = []

            async def create(workspace, selection):
                allocated.append((workspace, selection))
                return "owned-thread"

            await provision.advance({root}, create, create_native=create)
            await provision.advance({root}, create, create_native=create)
            assert len(allocated) == 1
            first = jobs.claim("owned-thread", "app-server")
            assert asset["content"]["roles"][0]["base_prompt"] in first.prompt
            assert revision["content"]["roles"][0]["base_prompt"] not in first.prompt
            assert jobs.claim("owned-thread", "app-server") is None
            jobs.bind(str(first.id), "first-turn")
            jobs.completed(first.session, "first-turn", "completed")
            jobs.review(str(first.id), "accepted", "Practice reviewed")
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
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        TurnEvidence(store)
        provision = ThreadProvisioning(store, jobs)
        library = Profiles(store)
        content = team_content()
        change(content)
        with pytest.raises(ValueError):
            library.save(ProfileSaveRequest.from_payload(request("team", content)))
        assert not library.list()
        assert not jobs.list()
        assert provision.capacity_used() == 0
    finally:
        store.close()


def test_profile_command_detaches_input_and_serializes_typed_revision():
    store = Database(":memory:")
    try:
        data = request("role", {"name": "Coach", "base_prompt": "Use examples."})
        command = ProfileSaveRequest.from_payload(data)
        data["content"]["base_prompt"] = "Mutated"
        saved = Profiles(store).save(command)
        assert saved.id == UUID(data["id"])
        assert saved.content.base_prompt == "Use examples."
        assert project(saved)["content"] == {"name": "Coach", "base_prompt": "Use examples."}
        assert Profiles(store).get(saved.id) == saved
    finally:
        store.close()


@pytest.mark.parametrize("expected", [True, "0", -1, 65, None])
def test_profile_command_rejects_invalid_revision(expected):
    data = request("role", {"name": "Coach", "base_prompt": "Use examples."})
    data["expected_revision"] = expected
    with pytest.raises(ValueError):
        ProfileSaveRequest.from_payload(data)


def test_outer_transaction_rolls_back_profile_and_event(tmp_path):
    path = str(tmp_path / "shared.db")
    store = Database(path)
    command = ProfileSaveRequest.from_payload(
        request("role", {"name": "Coach", "base_prompt": "Use examples."})
    )
    event = project_hook({"hook_event_name": "Stop", "session_id": "owned"})
    try:
        profiles = Profiles(store)
        with pytest.raises(RuntimeError):
            with store.transaction(immediate=True):
                profiles.save(command)
                store.events.append(event)
                raise RuntimeError("Abort the combined write")
    finally:
        store.close()
    store = Database(path)
    try:
        profiles = Profiles(store)
        assert profiles.get(command.id) is None
        assert not store.events.read_records()
        with store.transaction(immediate=True):
            profiles.save(command)
            store.events.append(event)
        assert profiles.get(command.id) is not None
        assert store.events.read_records()[0].event == event
    finally:
        store.close()


from codex_buddy.domain.errors import ProfileError
from codex_buddy.domain.profiles import ProfileReference


def test_profile_payload_errors_use_profile_domain():
    role_content = {"name": "Coach", "base_prompt": "Use examples."}
    with pytest.raises(ProfileError):
        ProfileSaveRequest.from_payload({**request("role", role_content), "id": "not-a-uuid"})
    with pytest.raises(ProfileError):
        ProfileSaveRequest.from_payload({**request("role", role_content), "kind": "bogus"})
    with pytest.raises(ProfileError):
        ProfileSaveRequest.from_payload({**request("role", role_content), "name": "  "})
    with pytest.raises(ProfileError):
        ProfileReference.from_payload({"id": "not-a-uuid", "revision": 1})
    with pytest.raises(ProfileError):
        ProfileSaveRequest(
            id=uuid4(),
            kind="role",
            name="Reusable asset",
            content=None,
            expected_revision=0,
        )
