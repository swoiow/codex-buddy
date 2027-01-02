import asyncio
from uuid import uuid4

import pytest
from cells import json
from websockets.asyncio.server import serve

from codex_buddy.config import Config
from codex_buddy.domain.binding import ExecutionMode
from codex_buddy.domain.errors import SessionConflict
from codex_buddy.domain.jobs import JobRequest
from codex_buddy.domain.models import ModelSelection
from codex_buddy.domain.team import WorkflowManifest
from codex_buddy.domain.workspaces import WorkspaceSpec
from codex_buddy.runtime.errors import RuntimeProtocolError, RuntimeTransportError
from codex_buddy.runtime.rpc import (
    RpcConnection,
    ThreadRuntime,
    create_workspace_thread,
    discover_models,
)
from codex_buddy.runtime.turns import ThreadConnections
from codex_buddy.services import supervision
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.services.supervision import RuntimeOwners, run_connection, supervise_connection
from codex_buddy.storage.database import Database
from codex_buddy.wire import encode, project


class Context:
    stopping = False

    async def wait_or_stop(self, delay):
        await asyncio.sleep(min(delay, 0.01))


def test_creator_connection_and_cancel_before_supervisor_starts(tmp_path):
    async def scenario():
        methods = []
        closed = asyncio.Event()
        thread_id = str(uuid4())

        async def runtime(ws):
            try:
                async for raw in ws:
                    msg = json.loads(raw)
                    if "id" not in msg:
                        continue
                    methods.append(msg["method"])
                    result = {}
                    if msg["method"] == "thread/start":
                        result = {
                            "thread": {"id": thread_id, "status": {"type": "idle"}},
                            "sandbox": {"type": "readOnly", "networkAccess": False},
                            "approvalPolicy": "never",
                        }
                    await ws.send(encode({"id": msg["id"], "result": result}))
            finally:
                closed.set()

        async with serve(runtime, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            cfg = Config(
                database=":memory:",
                hook_token="h" * 32,
                read_token="r" * 32,
                origins=(),
                app_server_url=f"ws://127.0.0.1:{port}",
                dynamic_workspace=str(tmp_path.resolve()),
                enable_write=True,
            )
            connection = RpcConnection(cfg, write_enabled=True)
            owner = ThreadRuntime(connection)
            try:
                assert await create_workspace_thread(cfg, connection=connection) == thread_id
                assert connection.is_open
                assert not closed.is_set()

                async def unexpected(_):
                    pytest.fail("Cancelled supervisor must not run")

                owner.start(unexpected)
                await owner.close()
                await asyncio.wait_for(closed.wait(), 2)
                assert not connection.is_open
                assert methods == ["initialize", "thread/start"]
            finally:
                await owner.close()

    asyncio.run(scenario())


def test_duplicate_owner_conflict_records_orphaned_native_thread(monkeypatch):
    async def scenario():
        closed = []

        class Connection:
            async def close(self):
                closed.append(True)

        async def allocate(*args, **kwargs):
            return "thread-duplicate"

        class Provisioning:
            def is_reserved(self, _thread_id):
                return False

            def owns(self, _thread_id):
                return True

        monkeypatch.setattr(supervision, "RpcConnection", lambda *a, **k: Connection())
        monkeypatch.setattr(supervision, "create_workspace_thread", allocate)
        owners = RuntimeOwners(
            Config(database=":memory:", hook_token="h" * 32, read_token="r" * 32, origins=()),
            None,
            None,
            None,
            Provisioning(),
            None,
        )
        with pytest.raises(SessionConflict):
            await owners.create("/workspace")
        # The local connection is closed, and the server-side thread that
        # closing cannot delete is recorded for later reaping.
        assert closed == [True]
        assert owners.orphaned_threads == ["thread-duplicate"]
        assert not owners.runtimes

    asyncio.run(scenario())


def test_no_rollout_blocks_original_binding_without_replay(tmp_path):
    async def scenario():
        calls = []
        thread_id = str(uuid4())
        root = str(tmp_path.resolve())
        catalog = {"test": WorkspaceSpec(id="test", path=root, label="Test")}

        async def runtime(ws):
            async for raw in ws:
                msg = json.loads(raw)
                if "id" not in msg:
                    continue
                calls.append(msg["method"])
                if msg["method"] == "thread/resume":
                    response = {"error": {"code": -32600, "message": "no rollout found"}}
                else:
                    response = {"result": {}}
                await ws.send(encode({"id": msg["id"], **response}))

        async with serve(runtime, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            url = f"ws://127.0.0.1:{port}"
            cfg = Config(
                database=":memory:",
                hook_token="h" * 32,
                read_token="r" * 32,
                origins=(),
                app_server_url=url,
                dynamic_workspace=root,
                thread_id=thread_id,
                enable_write=True,
            )
            store = Database(str(tmp_path / "runtime.db"))
            jobs = Jobs(store)
            evidence = TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, catalog=catalog, runtime_url=url)
            workflow = {
                "id": str(uuid4()),
                "steps": [{"id": "stage", "role": "analyst", "prompt": "Research"}],
            }

            async def allocated(workspace, selection):
                return thread_id

            try:
                provision.enqueue(WorkflowManifest.from_payload(workflow), root)
                await provision.advance({root}, allocated)
                await provision.advance({root}, allocated)
                job = jobs.workflow_jobs(workflow["id"])[0]
                await asyncio.wait_for(
                    supervise_connection(
                        Context(),
                        cfg,
                        store.events,
                        jobs,
                        ThreadConnections(),
                        evidence=evidence,
                        mode=ExecutionMode.READ_ONLY,
                        on_blocked=provision.mark_recovery_blocked,
                    ),
                    3,
                )
                assert calls == ["initialize", "thread/resume"]
                assert jobs.get(job["id"])["state"] == "queued"
                assert jobs.get(job["id"])["turn"] is None
                assert provision.get(workflow["id"])["threads"][0]["recovery_error"]
                assert provision.capacity_used() == 1
                with pytest.raises(ValueError):
                    provision.binding_for_thread(thread_id)
            finally:
                store.close()

            store = Database(str(tmp_path / "runtime.db"))
            try:
                jobs = Jobs(store)
                TurnEvidence(store)
                provision = ThreadProvisioning(store, jobs, catalog=catalog, runtime_url=url)
                with pytest.raises(ValueError):
                    provision.binding_for_thread(thread_id)
                jobs.review(job["id"], "cancelled", "Do not retry the unavailable thread")
                assert provision.capacity_used() == 0
                assert provision.owns(thread_id)
                assert jobs.get(job["id"])["turn"] is None
            finally:
                store.close()

    asyncio.run(scenario())


def test_workflow_binding_rejects_runtime_drift_and_unknown_provenance(tmp_path):
    async def scenario():
        database = str(tmp_path / "binding.db")
        root = str(tmp_path.resolve())
        catalog = {"test": WorkspaceSpec(id="test", path=root, label="Test")}
        url = "ws://127.0.0.1:32008"
        workflow = {
            "id": str(uuid4()),
            "steps": [{"id": "work", "role": "analyst", "prompt": "Research"}],
        }

        async def create(workspace, selection):
            return "thread-original"

        store = Database(database)
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, catalog=catalog, runtime_url=url)
            provision.enqueue(WorkflowManifest.from_payload(workflow), root)
            await provision.advance({root}, create)
            await provision.advance({root}, create)
            binding = provision.binding_for_thread("thread-original")
            assert binding.owner.owner_id == "work"
            assert binding.owner.workflow_id == workflow["id"]
            assert binding.runtime_url == url
            assert binding.workspace_root == root
        finally:
            store.close()

        store = Database(database)
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(
                store, jobs, catalog=catalog, runtime_url="ws://127.0.0.1:32018"
            )
            with pytest.raises(ValueError):
                provision.binding_for_thread("thread-original")
            assert not provision.get(workflow["id"])["runtime_available"]
            assert provision.get(workflow["id"])["threads"][0]["recovery_error"]
            assert "runtime_url" not in provision.get(workflow["id"])
            assert jobs.workflow_jobs(workflow["id"])[0]["state"] == "queued"
            # Simulate an existing row migrated without a known runtime endpoint.
            with store.db:
                store.db.execute(
                    "UPDATE dynamic_workflows SET runtime_url=NULL WHERE id=?", (workflow["id"],)
                )
            provision = ThreadProvisioning(store, jobs, catalog=catalog, runtime_url=url)
            with pytest.raises(ValueError):
                provision.binding_for_thread("thread-original")
            assert not provision.get(workflow["id"])["runtime_available"]
        finally:
            store.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", [AttributeError, TypeError, KeyError, RuntimeError, ValueError])
def test_supervisor_does_not_retry_programming_errors(monkeypatch, failure):
    async def scenario():
        ctx = Context()
        store = Database(":memory:")
        cfg = Config(database=":memory:", hook_token="h" * 32, read_token="r" * 32, origins=())
        calls = []

        async def fail(*args, **kwargs):
            calls.append(1)
            raise failure("fault")

        monkeypatch.setattr(supervision, "run_connection", fail)
        try:
            with pytest.raises(failure):
                await asyncio.wait_for(supervise_connection(ctx, cfg, store.events, Jobs(store)), 1)
            assert len(calls) == 1
            assert not store.events.read()
        finally:
            store.close()

    asyncio.run(scenario())


def test_supervisor_retries_classified_transport_loss(monkeypatch):
    async def scenario():
        ctx = Context()
        store = Database(":memory:")
        cfg = Config(
            database=":memory:",
            hook_token="h" * 32,
            read_token="r" * 32,
            origins=(),
            thread_id="owned-thread",
        )
        calls = []

        async def reconnect(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeTransportError("disconnect")
            ctx.stopping = True

        monkeypatch.setattr(supervision, "run_connection", reconnect)
        try:
            await asyncio.wait_for(supervise_connection(ctx, cfg, store.events, Jobs(store)), 1)
            assert len(calls) == 2
            assert len(store.events.read()) == 1
            assert store.events.read()[0]["kind"] == "connection/retry"
        finally:
            store.close()

    asyncio.run(scenario())


def test_dead_prepared_reader_does_not_become_transport_retry():
    async def scenario():
        store = Database(":memory:")
        cfg = Config(
            database=":memory:",
            hook_token="h" * 32,
            read_token="r" * 32,
            origins=(),
            thread_id="owned",
        )
        connection = RpcConnection(cfg)

        async def failed_reader():
            raise RuntimeProtocolError("Malformed native envelope")

        connection.reader = asyncio.create_task(failed_reader())
        await asyncio.gather(connection.reader, return_exceptions=True)
        try:
            with pytest.raises(RuntimeProtocolError):
                await run_connection(
                    Context(), cfg, store.events, Jobs(store), initial_connection=connection
                )
            assert not store.events.read()
        finally:
            store.close()

    asyncio.run(scenario())


def test_clean_native_close_is_classified_as_transport_loss():
    async def scenario():
        async def runtime(ws):
            async for raw in ws:
                message = json.loads(raw)
                if "id" not in message:
                    continue
                result = {}
                if message["method"] == "thread/resume":
                    result = {"thread": {"id": "owned", "status": {"type": "idle"}}}
                await ws.send(encode({"id": message["id"], "result": result}))
                if message["method"] == "thread/resume":
                    await ws.close()
                    return

        async with serve(runtime, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            cfg = Config(
                database=":memory:",
                hook_token="h" * 32,
                read_token="r" * 32,
                origins=(),
                thread_id="owned",
                app_server_url=f"ws://127.0.0.1:{port}",
            )
            store = Database(":memory:")
            try:
                with pytest.raises(RuntimeTransportError):
                    await asyncio.wait_for(
                        run_connection(Context(), cfg, store.events, Jobs(store)), 2
                    )
            finally:
                store.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("mode", "observe_profile", "reported_profile", "effort", "observed"),
    [
        (ExecutionMode.READ_ONLY, True, None, None, None),
        (ExecutionMode.NATIVE, False, None, None, None),
        (
            ExecutionMode.NATIVE,
            True,
            {"id": "custom", "extends": ":workspace"},
            "custom-high",
            {"id": "custom", "extends": ":workspace"},
        ),
        (ExecutionMode.NATIVE, True, None, "custom-high", None),
        (ExecutionMode.NATIVE, True, {"id": 42}, "custom-high", None),
    ],
)
def test_native_resume_and_dispatch_contract(
    tmp_path, mode, observe_profile, reported_profile, effort, observed
):
    async def scenario():
        root = str(tmp_path.resolve())
        thread_id = str(uuid4())
        turn_id = str(uuid4())
        requests = []
        dispatched = asyncio.Event()
        expected_opt_in = bool(observe_profile and mode is ExecutionMode.NATIVE)

        async def runtime(ws):
            experimental = False
            async for raw in ws:
                frame = json.loads(raw)
                if "id" not in frame:
                    continue
                method, params = frame["method"], frame["params"]
                requests.append((method, params))
                result = {}
                if method == "initialize":
                    experimental = params.get("capabilities", {}).get("experimentalApi", False)
                elif method == "model/list":
                    result = {"data": [{"model": "selected"}], "nextCursor": None}
                elif method in ("thread/start", "thread/resume"):
                    # A server that hydrates the old history would exceed
                    # Buddy's 4 MiB receive limit. Resume returns only metadata
                    # when excludeTurns is requested.
                    turns = []
                    if method == "thread/resume" and not params.get("excludeTurns"):
                        turns = [{"id": "old", "items": [{"text": "x" * (5 * 1024 * 1024)}]}]
                    result = {
                        "thread": {"id": thread_id, "status": {"type": "idle"}, "turns": turns},
                        "cwd": root,
                        "model": "selected",
                        "modelProvider": "provider",
                        "approvalPolicy": "never"
                        if mode is ExecutionMode.READ_ONLY
                        else "on-request",
                        "sandbox": {
                            "type": "readOnly"
                            if mode is ExecutionMode.READ_ONLY
                            else "workspaceWrite",
                            "networkAccess": False,
                        },
                    }
                    if experimental:
                        result["activePermissionProfile"] = reported_profile
                elif method == "turn/start":
                    result = {"turn": {"id": turn_id}}
                    dispatched.set()
                await ws.send(encode({"id": frame["id"], "result": result}))

        async with serve(runtime, "127.0.0.1", 0) as server:
            cfg = Config(
                database=":memory:",
                hook_token="h" * 32,
                read_token="r" * 32,
                origins=(),
                app_server_url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}",
                dynamic_workspace=root,
                thread_id=thread_id,
                enable_write=True,
                observe_native_permission_profile=observe_profile,
            )
            selection = ModelSelection(model="selected", provider="provider", effort=effort)
            # Discovery never negotiates experimental fields, even when the
            # operator has explicitly enabled native provenance observation.
            await discover_models(cfg, "provider")
            assert "capabilities" not in requests[0][1]
            requests.clear()
            creator = RpcConnection(cfg, write_enabled=True, permission_provenance=expected_opt_in)
            try:
                assert (
                    await create_workspace_thread(cfg, selection, mode=mode, connection=creator)
                    == thread_id
                )
                profile = creator.rpc.native_permission_profile
                assert (project(profile) if profile else None) == observed
            finally:
                await creator.close()
            assert (
                requests[0][1].get("capabilities", {}).get("experimentalApi", False)
                is expected_opt_in
            )
            start = requests[1][1]
            assert "effort" not in start
            assert "config" not in start
            assert ("sandbox" in start) is (mode is ExecutionMode.READ_ONLY)

            requests.clear()
            state = Database(":memory:")
            try:
                jobs = Jobs(state)
                job = jobs.enqueue(
                    JobRequest.from_payload(
                        {"id": str(uuid4()), "session": thread_id, "prompt": "Review"}
                    )
                )
                ctx = Context()
                registry = ThreadConnections()

                async def stop_on_dispatch():
                    await dispatched.wait()
                    # Wait for the dispatch loop to bind the returned turn.
                    while jobs.get(job["id"])["turn"] != turn_id:
                        await asyncio.sleep(0.001)
                    try:
                        snapshot = registry.list()[0]
                        assert snapshot["native_permission_profile"] == observed
                        assert snapshot["permission_provenance_requested"] is expected_opt_in
                    finally:
                        ctx.stopping = True

                stopper = asyncio.create_task(stop_on_dispatch())
                try:
                    await asyncio.wait_for(
                        supervise_connection(
                            ctx,
                            cfg,
                            state.events,
                            jobs,
                            connections=registry,
                            mode=mode,
                            selection=selection,
                        ),
                        5,
                    )
                    await stopper
                finally:
                    if not stopper.done():
                        stopper.cancel()
                    await asyncio.gather(stopper, return_exceptions=True)
                assert (
                    requests[0][1].get("capabilities", {}).get("experimentalApi", False)
                    is expected_opt_in
                )
                resume = requests[1][1]
                assert resume["excludeTurns"] is True
                assert "effort" not in resume
                assert ("sandbox" in resume) is (mode is ExecutionMode.READ_ONLY)
                turns = [params for method, params in requests if method == "turn/start"]
                assert len(turns) == 1
                assert turns[0].get("effort") == effort
                assert ("sandboxPolicy" in turns[0]) is (mode is ExecutionMode.READ_ONLY)
                assert jobs.get(job["id"])["turn"] == turn_id
                assert registry.list() == []
            finally:
                state.close()

    asyncio.run(scenario())
