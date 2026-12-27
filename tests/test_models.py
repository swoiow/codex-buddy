import asyncio
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from cells import json
from websockets.asyncio.server import serve

from codex_buddy.domain.binding import ExecutionMode
from codex_buddy.domain.jobs import JobRequest
from codex_buddy.domain.models import ModelSelection
from codex_buddy.domain.sessions import SessionCreateRequest
from codex_buddy.domain.team import WorkflowManifest
from codex_buddy.domain.workspaces import WorkspaceSpec
from codex_buddy.runtime.errors import verify_selection
from codex_buddy.runtime.model_catalog import ModelCatalog, ModelEntry, read_models
from codex_buddy.runtime.rpc import create_workspace_thread, discover_models
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.services.supervision import run_connection
from codex_buddy.storage.database import Database
from codex_buddy.wire import encode, project


def test_provider_catalog_isolation_expiration_and_no_partial_publish():
    async def scenario():
        now = [0]
        calls = []

        async def discover(provider):
            calls.append(provider)
            if provider == "bad":
                raise RuntimeError()
            return (ModelEntry(model=provider + "-model", label=provider),)

        catalog = ModelCatalog(("a", "b", "bad"), discover, ttl=10, clock=lambda: now[0])
        selected = ModelSelection(model="a-model", provider="a")
        with pytest.raises(ValueError):
            catalog.authorize(selected)
        await asyncio.gather(catalog.list("a"), catalog.list("a"))
        assert calls == ["a"]
        catalog.authorize(selected)
        await catalog.list("b")
        with pytest.raises(ValueError):
            catalog.authorize(ModelSelection(model=selected.model, provider="b"))
        with pytest.raises(ValueError):
            await catalog.list("untrusted")
        with pytest.raises(RuntimeError):
            await catalog.list("bad")
        with pytest.raises(ValueError):
            catalog.authorize(ModelSelection(model="bad-model", provider="bad"))
        now[0] = 11
        with pytest.raises(ValueError):
            catalog.authorize(selected)
        await catalog.list("a")
        assert calls.count("a") == 2
        assert "untrusted" not in calls
        catalog.authorize(selected)

    asyncio.run(scenario())


def test_catalog_pagination_and_hidden_model_filter():
    async def scenario():
        requests = []

        async def request(method, params):
            assert method == "model/list"
            assert params["modelProvider"] == "a"
            requests.append(params)
            if "cursor" not in params:
                return {
                    "data": [{"model": "visible"}, {"model": "secret", "hidden": True}],
                    "nextCursor": "page2",
                }
            return {"data": [{"model": "next"}, {"model": "visible"}], "nextCursor": None}

        models = await read_models(request, "a")
        assert {item.model for item in models} == {"visible", "next"}
        assert len(models) == 2
        assert requests[1]["cursor"] == "page2"

        async def cyclic(_method, _params):
            return {"data": [{"model": "partial"}], "nextCursor": "repeat"}

        with pytest.raises(ValueError):
            await read_models(cyclic, None)

    asyncio.run(scenario())


def test_truthy_hidden_never_surfaces_and_default_stays_strict():
    async def scenario():
        async def request(_method, _params):
            return {
                "data": [
                    {"model": "int-hidden", "hidden": 1},
                    {"model": "str-hidden", "hidden": "true"},
                    {"model": "visible", "hidden": False, "isDefault": 1},
                    {"model": "real-default", "isDefault": True},
                ],
                "nextCursor": None,
            }

        models = {item.model: item for item in await read_models(request, None)}
        assert set(models) == {"visible", "real-default"}
        assert models["visible"].default is False
        assert models["real-default"].default is True

    asyncio.run(scenario())


def test_fresh_read_does_not_wait_for_other_provider_discovery():
    async def scenario():
        calls = []
        started = asyncio.Event()
        release = asyncio.Event()

        async def discover(provider):
            calls.append(provider)
            if provider == "slow":
                started.set()
                await release.wait()
            return (ModelEntry(model=provider + "-model", label=provider),)

        catalog = ModelCatalog(("fast", "slow"), discover, ttl=60)
        await catalog.list("fast")
        slow = asyncio.create_task(catalog.list("slow"))
        await asyncio.wait_for(started.wait(), 1)
        # The fresh "fast" entry is served without queueing on the lock the
        # in-flight "slow" discovery holds.
        fresh = await asyncio.wait_for(catalog.list("fast"), 1)
        assert [item.model for item in fresh.models] == ["fast-model"]
        # A concurrent miss for the same provider shares that one discovery.
        slow_too = asyncio.create_task(catalog.list("slow"))
        release.set()
        await asyncio.gather(slow, slow_too)
        assert calls.count("slow") == 1

    asyncio.run(scenario())


def test_selected_session_and_workflow_bindings_survive_restart(tmp_path):
    async def scenario():
        root = str(tmp_path.resolve())
        db = str(tmp_path / "models.db")
        catalog = {"p": WorkspaceSpec(id="p", path=root, label="Project")}
        url = "ws://127.0.0.1:32008"
        selected = ModelSelection(model="model-a", provider="a")
        other = ModelSelection(model="model-b", provider="b")
        session = {"id": str(uuid4()), "name": "review", "workspace_id": "p"}
        workflow = {
            "id": str(uuid4()),
            "steps": [{"id": "step", "role": "analyst", "prompt": "review"}],
        }
        calls = []

        async def create(path, selection):
            calls.append((path, selection))
            return f"thread-{len(calls)}"

        store = Database(db)
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, (), catalog, url, ("a", "b"))
            provision.enqueue_session(
                SessionCreateRequest.from_payload({**session, "selection": project(selected)})
            )
            provision.enqueue(WorkflowManifest.from_payload(workflow), root, other)
            with pytest.raises(ValueError):
                provision.enqueue_session(
                    SessionCreateRequest.from_payload({**session, "selection": project(other)})
                )
            with pytest.raises(ValueError):
                provision.enqueue(WorkflowManifest.from_payload(workflow), root, selected)
        finally:
            store.close()

        store = Database(db)
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, (), catalog, url, ("a", "b"))
            for _ in range(3):
                await provision.advance({root}, create)
            assert calls == [(root, selected), (root, other)]
            thread = provision.sessions.get(session["id"])["thread_id"]
            assert provision.binding_for_thread(thread).selection == selected
            step_thread = provision.get(workflow["id"])["threads"][0]["thread_id"]
            assert provision.binding_for_thread(step_thread).selection == other
            assert jobs.claim(step_thread, "app-server") is not None
        finally:
            store.close()

        store = Database(db)
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, (), catalog, url, ("b",))
            assert not provision.sessions.eligible(thread)
            assert thread not in provision.sessions.active({root})
            with pytest.raises(ValueError):
                provision.binding_for_thread(thread).selection
        finally:
            store.close()

    asyncio.run(scenario())


def test_runtime_rejects_mismatched_selection_before_dispatch(tmp_path):
    async def scenario():
        selection = ModelSelection(model="selected", provider="allowed")
        responses = []
        mismatch = [False]

        async def handler(ws):
            async for raw in ws:
                frame = json.loads(raw)
                if "id" not in frame:
                    continue
                method, params = frame["method"], frame["params"]
                responses.append((method, params))
                result = {}
                if method == "model/list":
                    result = {"data": [{"model": "selected"}], "nextCursor": None}
                if method in ("thread/start", "thread/resume"):
                    result = {
                        "thread": {"id": "owned", "status": {"type": "idle"}},
                        "model": "fallback" if mismatch[0] else params["model"],
                        "modelProvider": params["modelProvider"],
                        "approvalPolicy": "never",
                        "sandbox": {"type": "readOnly", "networkAccess": False},
                    }
                await ws.send(encode({"id": frame["id"], "result": result}))

        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            cfg = SimpleNamespace(
                app_server_url=f"ws://127.0.0.1:{port}",
                request_timeout=2,
                runtime_root=str(tmp_path),
                thread_id="owned",
                capture_text=False,
                enable_write=True,
            )
            models = await discover_models(cfg, "allowed")
            assert len(models) == 1
            assert [method for method, _ in responses] == ["initialize", "model/list"]
            assert await create_workspace_thread(cfg, selection) == "owned"
            start = responses[-1][1]
            assert start["model"] == selection.model
            assert start["modelProvider"] == selection.provider
            assert start["sandbox"] == "read-only"
            mismatch[0] = True
            with pytest.raises(ValueError):
                await create_workspace_thread(cfg, selection)
            store = Database(":memory:")
            try:
                jobs = Jobs(store)
                job = jobs.enqueue(
                    JobRequest.from_payload(
                        {"id": str(uuid4()), "session": "owned", "prompt": "review"}
                    )
                )
                ctx = SimpleNamespace(stopping=False)
                with pytest.raises(ValueError):
                    await run_connection(
                        ctx,
                        cfg,
                        store.events,
                        jobs,
                        mode=ExecutionMode.READ_ONLY,
                        selection=selection,
                    )
                assert jobs.get(job["id"])["state"] == "queued"
                assert not any(method == "turn/start" for method, _ in responses)
                with pytest.raises(ValueError):
                    verify_selection({"model": "selected", "modelProvider": "other"}, selection)
            finally:
                store.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("payload", [None, False, 0, [], "", {"model": "x"}])
def test_invalid_selection_is_not_silently_interpreted_as_runtime_default(payload):
    with pytest.raises(ValueError):
        ModelSelection.from_payload(payload)


from codex_buddy.domain.models import validate_providers


def test_validate_providers_rejects_bare_string_and_none():
    with pytest.raises(ValueError):
        validate_providers("openai")
    with pytest.raises(ValueError):
        validate_providers(None)
    with pytest.raises(ValueError):
        validate_providers(123)
    validate_providers(["openai", "local"])
    validate_providers(("openai",))


from codex_buddy.domain.errors import CompositionError
from codex_buddy.domain.roles import load_role_prompts


def test_role_prompt_override_errors_are_plain_value_errors():
    with pytest.raises(ValueError) as caught:
        load_role_prompts({"operator": "  "})
    assert not isinstance(caught.value, CompositionError)


def test_catalog_effort_projection_and_authorization():
    async def scenario():
        async def request(_method, _params):
            return {
                "data": [
                    {
                        "model": "reasoner",
                        "supportedReasoningEfforts": [
                            {"reasoningEffort": "low", "description": "fast"},
                            {"reasoningEffort": "high"},
                            {"reasoningEffort": "high"},
                            {"reasoningEffort": "not a token!"},
                            {"unexpected": True},
                            42,
                        ],
                        "defaultReasoningEffort": "high",
                    },
                    {"model": "plain"},
                    {
                        "model": "malformed",
                        "supportedReasoningEfforts": "high",
                        "defaultReasoningEffort": {"level": "high"},
                    },
                ],
                "nextCursor": None,
            }

        entries = {item.model: item for item in await read_models(request, None)}
        assert entries["reasoner"].efforts == ("low", "high")
        assert entries["reasoner"].default_effort == "high"
        assert entries["plain"].efforts == ()
        assert entries["plain"].default_effort is None
        assert entries["malformed"].efforts == ()
        assert entries["malformed"].default_effort is None

        async def discover(_provider):
            return tuple(entries.values())

        catalog = ModelCatalog((), discover, ttl=60)
        await catalog.list(None)
        catalog.authorize(ModelSelection(model="reasoner", provider=None, effort="low"))
        catalog.authorize(ModelSelection(model="reasoner", provider=None))
        with pytest.raises(ValueError):
            catalog.authorize(ModelSelection(model="reasoner", provider=None, effort="xhigh"))
        with pytest.raises(ValueError):
            catalog.authorize(ModelSelection(model="plain", provider=None, effort="low"))

    asyncio.run(scenario())


def test_selection_payload_effort_roundtrip_and_legacy_decode():
    selected = ModelSelection(model="m", provider="p", effort="high")
    assert ModelSelection.from_payload(project(selected)) == selected
    legacy = ModelSelection.from_payload({"model": "m", "provider": "p"})
    assert legacy == ModelSelection(model="m", provider="p", effort=None)
    assert selected.turn_params() == {"model": "m", "effort": "high"}
    assert legacy.turn_params() == {"model": "m"}
    # Effort never leaks into thread-level params or its confirmation.
    assert "effort" not in selected.runtime_params()
    with pytest.raises(ValueError):
        ModelSelection.from_payload({"model": "m", "provider": "p", "effort": "not a token!"})
    with pytest.raises(ValueError):
        ModelSelection.from_payload({"model": "m", "provider": "p", "effort": "high", "x": 1})


def test_job_selection_persistence_and_standalone_inheritance(tmp_path):
    root = str(tmp_path.resolve())
    catalog = {"p": WorkspaceSpec(id="p", path=root, label="Project")}
    url = "ws://127.0.0.1:32008"
    session_selection = ModelSelection(model="model-a", provider="a", effort="low")
    store = Database(str(tmp_path / "jobs.db"))
    try:
        jobs = Jobs(store)
        TurnEvidence(store)
        provision = ThreadProvisioning(store, jobs, (), catalog, url, ("a",))
        session_id = str(uuid4())
        provision.enqueue_session(
            SessionCreateRequest.from_payload(
                {
                    "id": session_id,
                    "name": "chat",
                    "workspace_id": "p",
                    "selection": project(session_selection),
                }
            )
        )

        async def create(_path, _selection):
            return "thread-chat"

        asyncio.run(provision.advance({root}, create))

        def submit(payload):
            return provision.enqueue_standalone(
                JobRequest.from_payload(payload),
                workflow_declared=False,
                managed_threads=(),
                role_threads={},
            )

        inherited = submit({"id": str(uuid4()), "session": "thread-chat", "prompt": "inherit"})
        assert inherited["selection"] == {
            "model": "model-a",
            "provider": "a",
            "effort": "low",
        }
        override = submit(
            {
                "id": str(uuid4()),
                "session": "thread-chat",
                "prompt": "override",
                "selection": {"model": "model-b", "provider": "a", "effort": "high"},
            }
        )
        assert override["selection"]["effort"] == "high"
        native = submit(
            {
                "id": str(uuid4()),
                "session": "thread-chat",
                "prompt": "native",
                "selection": {},
            }
        )
        assert native["selection"] == {}
        # Idempotent replay of the same override is accepted; a changed
        # selection under the same identity conflicts.
        replay = {
            "id": override["id"],
            "session": "thread-chat",
            "prompt": "override",
            "selection": {"model": "model-b", "provider": "a", "effort": "high"},
        }
        assert submit(replay)["id"] == override["id"]
        with pytest.raises(ValueError):
            submit({**replay, "selection": {}})
        record = jobs.get_record(UUID(override["id"]))
        assert record.selection == ModelSelection(model="model-b", provider="a", effort="high")
        assert record.effective_selection(session_selection) == record.selection
        assert jobs.get_record(UUID(native["id"])).effective_selection(session_selection) is None
    finally:
        store.close()


def test_dispatch_sends_job_model_and_effort(tmp_path):
    async def scenario():
        responses = []

        async def handler(ws):
            async for raw in ws:
                frame = json.loads(raw)
                if "id" not in frame:
                    continue
                method, params = frame["method"], frame["params"]
                responses.append((method, params))
                result = {}
                if method in ("thread/start", "thread/resume"):
                    result = {
                        "thread": {"id": "owned", "status": {"type": "idle"}},
                        "model": params.get("model", "native"),
                        "modelProvider": params.get("modelProvider", "native"),
                        "approvalPolicy": "never",
                        "sandbox": {"type": "readOnly", "networkAccess": False},
                    }
                if method == "turn/start":
                    result = {"turn": {"id": "turn-1"}}
                await ws.send(encode({"id": frame["id"], "result": result}))

        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            cfg = SimpleNamespace(
                app_server_url=f"ws://127.0.0.1:{port}",
                request_timeout=2,
                runtime_root=str(tmp_path),
                thread_id="owned",
                capture_text=False,
                enable_write=True,
                role_prompts={"operator": "Operate."},
            )
            store = Database(":memory:")
            try:
                jobs = Jobs(store)
                jobs.enqueue(
                    JobRequest.from_payload(
                        {
                            "id": str(uuid4()),
                            "session": "owned",
                            "prompt": "think harder",
                            "selection": {
                                "model": "model-b",
                                "provider": "a",
                                "effort": "high",
                            },
                        }
                    )
                )

                class Context:
                    stopping = False

                    async def wait_or_stop(self, delay):
                        await asyncio.sleep(min(delay, 0.01))

                task = asyncio.create_task(
                    run_connection(
                        Context(),
                        cfg,
                        store.events,
                        jobs,
                        mode=ExecutionMode.READ_ONLY,
                        selection=ModelSelection(model="model-a", provider="a", effort="low"),
                    )
                )
                for _ in range(100):
                    if any(method == "turn/start" for method, _ in responses):
                        break
                    await asyncio.sleep(0.05)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                turn = next(params for method, params in responses if method == "turn/start")
                assert turn["model"] == "model-b"
                assert turn["effort"] == "high"
            finally:
                store.close()

    asyncio.run(scenario())
