import asyncio
from uuid import UUID, uuid4

import pytest

from codex_buddy.domain.jobs import JobRequest
from codex_buddy.domain.sessions import SessionAction, SessionCreateRequest
from codex_buddy.domain.team import WorkflowManifest
from codex_buddy.domain.turns import LiveThread
from codex_buddy.domain.workflows import MAX_PENDING_THREADS
from codex_buddy.domain.workspaces import WorkspaceSpec
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.storage.database import Database


def setup(path, root, url="ws://127.0.0.1:32008"):
    store = Database(path)
    jobs = Jobs(store)
    TurnEvidence(store)
    catalog = {"project": WorkspaceSpec(id="project", path=root, label="Project")}
    return store, jobs, ThreadProvisioning(store, jobs, ("static",), catalog, url)


def request():
    return {"id": str(uuid4()), "name": "Research session", "workspace_id": "project"}


def test_session_lifecycle_preserves_thread_and_acceptance(tmp_path):
    async def scenario():
        root = str(tmp_path.resolve())
        database = str(tmp_path / "sessions.db")
        data = request()
        store, jobs, provision = setup(database, root)
        calls = []

        async def create(path, selection):
            calls.append(path)
            return "owned-thread"

        try:
            initial = provision.enqueue_session(SessionCreateRequest.from_payload(data))
            assert initial["state"] == "queued"
            assert (
                provision.enqueue_session(SessionCreateRequest.from_payload(data))["id"]
                == initial["id"]
            )
            assert provision.sessions.capacity() == 1
            await provision.advance({root}, create)
            ready = provision.sessions.get(data["id"])
            assert ready["available"]
            assert ready["thread_id"] == "owned-thread"
            assert provision.owns("owned-thread")
            assert provision.sessions.active({root}) == {"owned-thread": root}
            assert "root" not in ready and "runtime_url" not in ready
            assert provision.sessions.eligible("owned-thread")
            for index in range(2):
                job = jobs.enqueue(
                    JobRequest.from_payload(
                        {
                            "id": str(uuid4()),
                            "session": "owned-thread",
                            "prompt": f"Work {index}",
                        }
                    )
                )
                with pytest.raises(ValueError):
                    provision.sessions.transition(UUID(data["id"]), SessionAction.PAUSE)
                assert str(jobs.claim("owned-thread", "app-server").id) == job["id"]
                jobs.bind(job["id"], f"turn-{index}")
                jobs.completed("owned-thread", f"turn-{index}", "completed")
                assert jobs.get(job["id"])["state"] == "verifying"
                with pytest.raises(ValueError):
                    provision.sessions.transition(UUID(data["id"]), SessionAction.RETIRE)
                jobs.review(job["id"], "accepted", "verified")
            with pytest.raises(ValueError):
                provision.sessions.transition(
                    UUID(data["id"]),
                    SessionAction.PAUSE,
                    LiveThread(thread_id="owned-thread", busy=True, active_turn="external"),
                )
            assert (
                provision.sessions.transition(UUID(data["id"]), SessionAction.PAUSE)["state"]
                == "paused"
            )
            assert not provision.sessions.eligible("owned-thread")
            assert not provision.sessions.active({root})
        finally:
            store.close()

        store, _, provision = setup(database, root)
        try:
            assert provision.sessions.get(data["id"])["state"] == "paused"
            assert (
                provision.sessions.transition(UUID(data["id"]), SessionAction.RESUME)["thread_id"]
                == "owned-thread"
            )
            await provision.advance({root}, create)
            assert calls == [root]
            assert (
                provision.sessions.transition(UUID(data["id"]), SessionAction.RETIRE)["state"]
                == "retired"
            )
            assert provision.owns("owned-thread")
            assert not provision.sessions.eligible("owned-thread")
            with pytest.raises(ValueError):
                provision.sessions.transition(UUID(data["id"]), SessionAction.RESUME)
        finally:
            store.close()

    asyncio.run(scenario())


def test_session_uncertain_and_runtime_binding(tmp_path):
    async def scenario():
        root = str(tmp_path.resolve())
        database = str(tmp_path / "sessions.db")
        data = request()
        store, _, provision = setup(database, root)
        try:
            provision.enqueue_session(SessionCreateRequest.from_payload(data))

            async def create(_, selection):
                return "owned-thread"

            await provision.advance({root}, create)
            second = request()
            provision.enqueue_session(SessionCreateRequest.from_payload(second))

            async def duplicate(_, selection):
                return "owned-thread"

            await provision.advance({root}, duplicate)
            assert provision.sessions.get(second["id"])["state"] == "uncertain"
            third = request()
            provision.enqueue_session(SessionCreateRequest.from_payload(third))
            with store.db:
                store.db.execute(
                    "UPDATE managed_sessions SET state='creating' WHERE id=?", (third["id"],)
                )
        finally:
            store.close()

        store, _, provision = setup(database, root, "ws://127.0.0.1:32108")
        try:
            assert provision.sessions.get(third["id"])["state"] == "uncertain"
            assert not provision.sessions.eligible("owned-thread")
            assert not provision.sessions.active({root})
            with pytest.raises(ValueError):
                provision.enqueue_session(SessionCreateRequest.from_payload(data))
            with pytest.raises(ValueError):
                provision.sessions.transition(UUID(second["id"]), SessionAction.RETIRE)
            assert provision.owns("owned-thread")
        finally:
            store.close()

    asyncio.run(scenario())


def test_capacity_shared_with_dynamic_workflows(tmp_path):
    root = str(tmp_path.resolve())
    store, _, provision = setup(":memory:", root)
    try:
        for _ in range(MAX_PENDING_THREADS - 1):
            provision.enqueue_session(SessionCreateRequest.from_payload(request()))
        workflow = {
            "id": str(uuid4()),
            "steps": [{"id": "one", "role": "analyst", "prompt": "review"}],
        }
        provision.enqueue(WorkflowManifest.from_payload(workflow), root)
        assert provision.capacity_used() == MAX_PENDING_THREADS
        with pytest.raises(ValueError):
            provision.enqueue_session(SessionCreateRequest.from_payload(request()))
        with pytest.raises(ValueError):
            provision.enqueue(WorkflowManifest.from_payload({**workflow, "id": str(uuid4())}), root)
    finally:
        store.close()


def test_recovery_block_preserves_reusable_identity_and_prevents_new_work(tmp_path):
    async def scenario():
        root = str(tmp_path.resolve())
        db = str(tmp_path / "blocked.db")
        store, _, provision = setup(db, root)
        data = request()

        async def create(workspace, selection):
            return "blocked-thread"

        try:
            provision.enqueue_session(SessionCreateRequest.from_payload(data))
            await provision.advance({root}, create)
            provision.mark_recovery_blocked("blocked-thread", "history_unavailable")
            assert not provision.sessions.eligible("blocked-thread")
            assert not provision.sessions.active({root})
        finally:
            store.close()

        store, _, provision = setup(db, root)
        try:
            record = provision.sessions.get(data["id"])
            assert record["thread_id"] == "blocked-thread"
            assert record["configuration_available"]
            assert not record["available"]
            assert record["recovery_error"] == "history_unavailable"
            assert (
                provision.sessions.transition(UUID(data["id"]), SessionAction.RETIRE)["state"]
                == "retired"
            )
            assert provision.sessions.capacity() == 0
            assert provision.owns("blocked-thread")
        finally:
            store.close()

    asyncio.run(scenario())


from codex_buddy.domain.binding import BindingOwner, ExecutionMode, OwnerKind, RuntimeBinding
from codex_buddy.domain.errors import DomainError, SessionConflict


def test_session_request_errors_use_session_domain_and_null_selection_is_none():
    payload = {
        "id": str(uuid4()),
        "name": "Research",
        "workspace_id": "learning",
        "selection": None,
    }
    assert SessionCreateRequest.from_payload(payload).selection is None
    with pytest.raises(SessionConflict):
        SessionCreateRequest.from_payload({**payload, "name": "  "})
    with pytest.raises(SessionConflict):
        SessionCreateRequest.from_payload({**payload, "id": "not-a-uuid"})
    with pytest.raises(SessionConflict):
        SessionCreateRequest.from_payload({**payload, "workspace_id": "bad id!!"})


def test_binding_records_reject_wrong_typed_fields():
    with pytest.raises(DomainError):
        BindingOwner(kind="session", owner_id="s1")
    with pytest.raises(DomainError):
        BindingOwner(kind=OwnerKind.SESSION, owner_id="")
    with pytest.raises(DomainError):
        RuntimeBinding(
            owner=BindingOwner(kind=OwnerKind.SESSION, owner_id="s1"),
            thread_id="",
            runtime_url="http://127.0.0.1:1",
            workspace_id=None,
            workspace_root="/tmp",
            execution_mode=ExecutionMode.NATIVE,
        )
    with pytest.raises(DomainError):
        RuntimeBinding(
            owner=BindingOwner(kind=OwnerKind.SESSION, owner_id="s1"),
            thread_id="t1",
            runtime_url="http://127.0.0.1:1",
            workspace_id=None,
            workspace_root="/tmp",
            execution_mode="native",
        )
