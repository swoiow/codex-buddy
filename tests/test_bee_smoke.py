"""Real Bee-ASGI lifespan and HTTP route smoke; requires the authorized wheel."""

import asyncio
import hashlib
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from cells import json
from websockets.asyncio.server import serve


pytest.importorskip("beeapi")
httpx = pytest.importorskip("httpx")
from codex_buddy import app as app_module
from codex_buddy.app import create_app
from codex_buddy.config import Config, ConfigurationError
from codex_buddy.domain.workspaces import WorkspaceSpec
from codex_buddy.services.jobs import Jobs
from codex_buddy.wire import encode


def test_read_only_http():
    async def scenario():
        cfg = Config(
            database=":memory:",
            hook_token="a" * 32,
            read_token="b" * 32,
            origins=("http://127.0.0.1:5173",),
        )
        app = create_app(cfg)
        await app.start()
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                health = (await client.get("/health")).json()
                assert health["mode"] == "read-only"
                # Unauthenticated health must not disclose managed thread IDs.
                assert "managed_threads" not in health
                event = {"id": str(uuid4()), "source": "hook", "kind": "Stop", "session_id": "s"}
                assert (await client.post("/api/v1/hooks", json=event)).status_code == 401
                response = await client.post(
                    "/api/v1/hooks", json=event, headers={"Authorization": "Bearer " + "a" * 32}
                )
                assert response.status_code == 200
                assert response.json()["seq"] == 1
                assert (await client.post("/api/v1/jobs", json={})).status_code == 403
                stop = {**event, "id": str(uuid4()), "turn_id": "t", "stop_hook_active": False}
                assert (await client.post("/api/v1/stop", json=stop)).status_code == 401
                response = await client.post(
                    "/api/v1/stop", json=stop, headers={"Authorization": "Bearer " + "a" * 32}
                )
                assert response.status_code == 200
                assert response.json() == {}
                # An independent observation proves Stop was already committed.
                probe = await client.post(
                    "/api/v1/hooks",
                    json={**event, "id": str(uuid4())},
                    headers={"Authorization": "Bearer " + "a" * 32},
                )
                assert probe.json()["seq"] == 3
                # Replaying the observation must find its existing durable cursor.
                response = await client.post(
                    "/api/v1/hooks", json=stop, headers={"Authorization": "Bearer " + "a" * 32}
                )
                assert response.json()["seq"] == 2
        finally:
            await app.stop()

    asyncio.run(scenario())


def test_operator_capability_projection():
    async def scenario():
        cfg = Config(
            database=":memory:",
            hook_token="a" * 32,
            read_token="b" * 32,
            origins=("http://127.0.0.1:32010",),
            enable_write=True,
            operator_token="c" * 32,
        )
        app = create_app(cfg)
        await app.start()
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                assert (await client.get("/api/v1/threads")).status_code == 401
                headers = {"Authorization": "Bearer " + "c" * 32}
                assert (await client.get("/api/v1/capabilities")).status_code == 401
                projection = await client.get("/api/v1/capabilities", headers=headers)
                assert projection.status_code == 200
                assert projection.json()["features"]["dynamic_teams"] is False
                assert projection.json()["features"]["reusable_threads"] is False
                assert (await client.get("/api/v1/planning")).status_code == 401
                assert (await client.get("/api/v1/planning", headers=headers)).status_code == 403
                assert (await client.get("/api/v1/profiles")).status_code == 401
                assert (await client.post("/api/v1/profiles", json={})).status_code == 401
                profile = {
                    "id": str(uuid4()),
                    "kind": "role",
                    "name": "Test role",
                    "expected_revision": 0,
                    "content": {"name": "Reviewer", "base_prompt": "Review evidence."},
                }
                saved = await client.post("/api/v1/profiles", json=profile, headers=headers)
                assert saved.status_code == 200
                assert saved.json()["revision"] == 1
                profile_path = f"/api/v1/profiles/{profile['id']}"
                loaded = await client.get(profile_path, headers=headers)
                assert loaded.status_code == 200
                assert loaded.json()["content"] == profile["content"]
                revision_path = f"/api/v1/plans/{uuid4()}/revision"
                assert (await client.get(revision_path)).status_code == 401
                assert (await client.get(revision_path, headers=headers)).status_code == 409
                control = {"action": "hold", "expected_revision": 1}
                response = await client.post(
                    revision_path + "/control", json=control, headers=headers
                )
                assert response.status_code == 409
                assert (await client.get("/api/v1/sessions")).status_code == 401
                assert (await client.get("/api/v1/sessions", headers=headers)).json() == {
                    "sessions": []
                }
                assert (
                    await client.post("/api/v1/sessions", headers=headers, json={})
                ).status_code == 403
                report_path = f"/api/v1/workflows/{uuid4()}/report"
                assert (await client.get(report_path)).status_code == 401
                assert (await client.get(report_path, headers=headers)).status_code == 404
                summary_path = report_path.removesuffix("report") + "summary"
                assert (await client.post(summary_path, json={})).status_code == 401
                assert (
                    await client.post(summary_path, json={"session": "unknown"}, headers=headers)
                ).status_code == 409
                response = await client.get("/api/v1/threads", headers=headers)
                assert response.status_code == 200
                assert not response.json()["threads"]
                assert not response.json()["configured_threads"]
                assert not response.json()["approvals_enabled"]
        finally:
            await app.stop()

    asyncio.run(scenario())


async def wait_for(read, predicate):
    """Wait for an observed business state, never a fixed sleep as a success condition."""
    async with asyncio.timeout(25):
        while True:
            value = await read()
            if predicate(value):
                return value
            await asyncio.sleep(0.05)


@pytest.mark.parametrize("failed_branch", [False, True])
def test_parallel_project_audit_business_flow(tmp_path, failed_branch):
    """Real Bee HTTP, persisted DAG, supervisor and WS; controlled model outputs only."""

    async def scenario():
        allocations = {}
        creators = {}
        turns = {}
        delivered = {}
        responses = {}
        requests = []
        # Unique artifacts prove data transfer, not matching a prewritten UI string.
        findings = {key: str(uuid4()) for key in ("architecture", "frontend", "security")}

        async def runtime(ws):
            async for raw in ws:
                message = json.loads(raw)
                if "id" not in message:
                    continue
                if "method" not in message:
                    responses[message["id"]] = message
                    continue
                method = message["method"]
                params = message["params"]
                requests.append((method, params))
                result = {}
                if method == "thread/start":
                    thread = "thread-" + str(len(allocations) + 1)
                    allocations[thread] = params
                    creators[thread] = ws
                elif method == "thread/resume":
                    thread = params["threadId"]
                    if creators[thread] is not ws and not any(
                        value[1] == thread for value in turns.values()
                    ):
                        await ws.send(
                            encode(
                                {
                                    "id": message["id"],
                                    "error": {"code": -32600, "message": "no rollout found"},
                                }
                            )
                        )
                        continue
                if method in ("thread/start", "thread/resume"):
                    result = {
                        "thread": {"id": thread, "status": {"type": "idle"}},
                        "cwd": allocations[thread]["cwd"],
                        "sandbox": (
                            {"type": "readOnly", "networkAccess": False}
                            if thread == "thread-1"
                            else {"type": "workspaceWrite", "networkAccess": False}
                        ),
                        "approvalPolicy": "never" if thread == "thread-1" else "on-request",
                    }
                elif method == "turn/start":
                    assert creators[params["threadId"]] is ws or any(
                        value[1] == params["threadId"] for value in turns.values()
                    )
                    turn = str(uuid4())
                    turns[turn] = (ws, params["threadId"], params["input"][0]["text"])
                    result = {"turn": {"id": turn}}
                elif method == "thread/items/list":
                    turn = params["turnId"]
                    assert turns[turn][1] == params["threadId"]
                    result = {
                        "data": [
                            {
                                "id": "answer-" + turn,
                                "type": "agentMessage",
                                "phase": "final_answer",
                                "text": delivered[turn],
                            }
                        ],
                        "nextCursor": None,
                    }
                await ws.send(encode({"id": message["id"], "result": result}))

        async def finish(turn, status, output):
            ws, thread, _ = turns[turn]
            delivered[turn] = output
            await ws.send(
                encode(
                    {
                        "method": "turn/completed",
                        "params": {
                            "threadId": thread,
                            "turn": {"id": turn, "status": status},
                        },
                    }
                )
            )

        async with serve(runtime, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            cfg = Config(
                database=str(tmp_path / "audit.db"),
                hook_token="h" * 32,
                read_token="r" * 32,
                origins=(),
                enable_write=True,
                operator_token="o" * 32,
                app_server_url=f"ws://127.0.0.1:{port}",
                capture_text=True,
                enable_approvals=True,
                workspaces=(
                    WorkspaceSpec(id="project", path=str(tmp_path.resolve()), label="Project"),
                ),
            )
            app = create_app(cfg)
            await app.start()
            try:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://test",
                    headers={"Authorization": "Bearer " + "o" * 32},
                ) as client:

                    async def get(path):
                        response = await client.get(path)
                        assert response.status_code == 200
                        return response.json()

                    session = await client.post(
                        "/api/v1/sessions",
                        json={"id": str(uuid4()), "name": "Synthesis", "workspace_id": "project"},
                    )
                    assert session.status_code == 200
                    sessions = await wait_for(
                        lambda: get("/api/v1/sessions"),
                        lambda value: any(item["available"] for item in value["sessions"]),
                    )
                    summary_thread = sessions["sessions"][0]["thread_id"]
                    roles = [
                        {"id": key, "name": key.title(), "base_prompt": "Audit the project."}
                        for key in findings
                    ]
                    assignments = [
                        {
                            "id": key,
                            "agent_id": key,
                            "stage": key,
                            "task": "Report findings for " + key,
                            "acceptance": ["Give actionable evidence."],
                            "depends_on": [],
                            "completion_policy": (
                                "manual" if key == "architecture" else "runtime_completed"
                            ),
                        }
                        for key in findings
                    ]
                    assignments.append(
                        {
                            "id": "recommendation",
                            "agent_id": "architecture",
                            "stage": "recommendation",
                            "task": "Combine architecture and frontend findings.",
                            "acceptance": ["Preserve evidence from both disciplines."],
                            "depends_on": ["architecture", "frontend"],
                            "completion_policy": "runtime_completed",
                        }
                    )
                    plan = {
                        "id": str(uuid4()),
                        "version": 2,
                        "workspace_id": "project",
                        "objective": "Review a project from independent disciplines.",
                        "failure_policy": "continue_independent",
                        "roles": roles,
                        "agents": [{"id": key, "role_id": key} for key in findings],
                        "assignments": assignments,
                    }
                    response = await client.post("/api/v1/plans", json=plan)
                    assert response.status_code == 200
                    report_path = f"/api/v1/workflows/{plan['id']}/report"

                    async def report():
                        return await get(report_path)

                    def entries(value):
                        return {
                            json.loads(item["job"]["assignment"])["assignment_id"]: item
                            for item in value["sources"]
                        }

                    # All three roots must actually reach turn/start before any result is sent.
                    running = await wait_for(
                        report, lambda value: value["source_counts"].get("running") == 3
                    )
                    roots = entries(running)
                    assert len({roots[key]["job"]["session"] for key in findings}) == 3
                    assert len(turns) == 3
                    assert allocations[summary_thread]["sandbox"] == "read-only"
                    assert response.json()["execution_mode"] == "native"
                    native_threads = {roots[key]["job"]["session"] for key in findings}
                    for thread in native_threads:
                        assert not {"sandbox", "approvalPolicy"} & allocations[thread].keys()
                    for method, params in requests:
                        if method in ("thread/resume", "turn/start") and (
                            params.get("threadId") in native_threads
                        ):
                            assert (
                                not {"sandbox", "sandboxPolicy", "approvalPolicy"} & params.keys()
                            )
                    turn = roots["architecture"]["job"]["turn"]
                    ws, thread, _ = turns[turn]
                    await ws.send(
                        encode(
                            {
                                "id": "native-approval",
                                "method": "item/commandExecution/requestApproval",
                                "params": {
                                    "threadId": thread,
                                    "turnId": turn,
                                    "itemId": "command-1",
                                    "command": "echo review",
                                    "cwd": str(tmp_path.resolve()),
                                },
                            }
                        )
                    )
                    pending = await wait_for(
                        lambda: get("/api/v1/approvals"), lambda value: bool(value["pending"])
                    )
                    assert "native-approval" not in responses
                    item = pending["pending"][0]
                    decision = await client.post(
                        "/api/v1/approvals/decide",
                        json={"id": item["id"], "digest": item["digest"], "decision": "decline"},
                    )
                    assert decision.status_code == 200

                    async def approval_result():
                        return responses.get("native-approval")

                    answer = await wait_for(approval_result, bool)
                    assert answer["result"]["decision"] == "decline"
                    for key in ("security", "frontend", "architecture"):
                        state = "failed" if failed_branch and key == "security" else "completed"
                        await finish(roots[key]["job"]["turn"], state, findings[key])

                    settled = await wait_for(
                        report,
                        lambda value: (
                            len(value["sources"]) == 4
                            and all(
                                entries(value)[key]["runtime"]
                                and entries(value)[key]["runtime"]["state"] == "complete"
                                for key in findings
                            )
                        ),
                    )
                    source = entries(settled)
                    assert source["architecture"]["job"]["state"] == "verifying"
                    assert source["frontend"]["job"]["state"] == "accepted"
                    assert source["recommendation"]["job"]["state"] == "queued"
                    assert len(turns) == 3
                    assert source["security"]["job"]["state"] == (
                        "failed" if failed_branch else "accepted"
                    )
                    for key, marker in findings.items():
                        assert source[key]["runtime"]["text"] == marker
                        if key != "architecture":
                            continue
                        key_id = source[key]["job"]["id"]
                        review = await client.post(
                            f"/api/v1/jobs/{key_id}/review",
                            json={"decision": "accepted", "evidence": "Reviewed by operator."},
                        )
                        assert review.status_code == 200

                    continued = await wait_for(
                        report,
                        lambda value: entries(value)["recommendation"]["job"]["state"] == "running",
                    )
                    next_job = entries(continued)["recommendation"]["job"]
                    assert next_job["session"] == source["architecture"]["job"]["session"]
                    prompt = turns[next_job["turn"]][2]
                    # The downstream agent must receive the actual results, not only review text.
                    assert all(findings[key] in prompt for key in ("architecture", "frontend"))
                    assert findings["security"] not in prompt
                    await finish(next_job["turn"], "completed", "Combined recommendations")
                    await wait_for(
                        report,
                        lambda value: (
                            entries(value)["recommendation"]["job"]["state"] == "accepted"
                            and entries(value)["recommendation"]["runtime"]
                            and entries(value)["recommendation"]["runtime"]["state"] == "complete"
                        ),
                    )
                    final = await report()
                    summary = await client.post(
                        report_path.removesuffix("report") + "summary",
                        json={"session": summary_thread},
                    )
                    if failed_branch:
                        assert final["source_counts"] == {"accepted": 3, "failed": 1}
                        assert final["source_state"] == "partial"
                    else:
                        assert final["source_counts"] == {"accepted": 4}
                        assert final["source_state"] == "completed"
                    assert summary.status_code == 200
                    summary_id = summary.json()["id"]
                    running_summary = await wait_for(
                        report,
                        lambda value: (
                            value["summary"] and value["summary"]["job"]["state"] == "running"
                        ),
                    )
                    turn = running_summary["summary"]["job"]["turn"]
                    summary_prompt = turns[turn][2]
                    assert all(
                        marker in summary_prompt
                        for key, marker in findings.items()
                        if not failed_branch or key != "security"
                    )
                    assert "Combined recommendations" in summary_prompt
                    if failed_branch:
                        assert findings["security"] not in summary_prompt
                        assert source["security"]["job"]["id"] in summary_prompt
                    await finish(turn, "completed", "Audit synthesis")
                    await wait_for(
                        report,
                        lambda value: (
                            value["summary"]["job"]["state"] == "verifying"
                            and value["summary"]["runtime"]
                            and value["summary"]["runtime"]["state"] == "complete"
                        ),
                    )
                    accepted = await client.post(
                        f"/api/v1/jobs/{summary_id}/review",
                        json={"decision": "accepted", "evidence": "Delivery checked."},
                    )
                    assert accepted.status_code == 200
                    assert (await report())["summary"]["job"]["state"] == "accepted"
            finally:
                await app.stop()

    asyncio.run(scenario())


def test_independent_application_lifespans_keep_credentials_and_events_isolated():
    async def scenario():
        first = create_app(
            Config(database=":memory:", hook_token="a" * 32, read_token="b" * 32, origins=())
        )
        second = create_app(
            Config(database=":memory:", hook_token="c" * 32, read_token="d" * 32, origins=())
        )
        await first.start()
        try:
            await second.start()
            try:
                async with (
                    httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=first), base_url="http://first"
                    ) as left,
                    httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=second), base_url="http://second"
                    ) as right,
                ):
                    for index in range(2):
                        event = {
                            "id": str(uuid4()),
                            "source": "hook",
                            "kind": "Stop",
                            "session_id": "left",
                        }
                        left_auth = {"Authorization": "Bearer " + "a" * 32}
                        right_auth = {"Authorization": "Bearer " + "c" * 32}
                        rejected = await right.post("/api/v1/hooks", json=event, headers=left_auth)
                        assert rejected.status_code == 401
                        accepted = await left.post("/api/v1/hooks", json=event, headers=left_auth)
                        assert accepted.status_code == 200
                        assert accepted.json()["seq"] == index + 1
                        if index == 1:
                            accepted = await right.post(
                                "/api/v1/hooks", json=event, headers=right_auth
                            )
                            assert accepted.status_code == 200
                            assert accepted.json()["seq"] == 1
            finally:
                await second.stop()
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=first), base_url="http://first"
            ) as left:
                accepted = await left.post(
                    "/api/v1/hooks",
                    json={
                        "id": str(uuid4()),
                        "source": "hook",
                        "kind": "Stop",
                        "session_id": "left",
                    },
                    headers={"Authorization": "Bearer " + "a" * 32},
                )
                assert accepted.status_code == 200
                assert accepted.json()["seq"] == 3
        finally:
            await first.stop()

    asyncio.run(scenario())


def test_http_error_boundary_preserves_internal_failures(monkeypatch):
    async def scenario():
        cfg = Config(
            database=":memory:",
            hook_token="a" * 32,
            read_token="b" * 32,
            origins=("http://127.0.0.1:5173",),
            enable_write=True,
            operator_token="c" * 32,
        )
        app = create_app(cfg)
        await app.start()
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://test",
                headers={"Authorization": "Bearer " + "c" * 32},
            ) as client:
                path = "/api/v1/jobs"
                assert (await client.post(path, json=[])).status_code == 400
                command = {
                    "id": str(uuid4()),
                    "session": "unmanaged",
                    "prompt": "First task",
                    "transport": "hook",
                    "after_turn": "predecessor",
                }
                assert (await client.post(path, json=command)).status_code == 200
                conflicting = {**command, "prompt": "Conflicting task"}
                # An idempotency conflict is a JobConflict, which the S-M1
                # error mapping now classifies as 409, not malformed 400.
                assert (await client.post(path, json=conflicting)).status_code == 409

                def broken_enqueue(self, request):
                    raise AttributeError("Injected programming failure")

                monkeypatch.setattr(Jobs, "enqueue", broken_enqueue)
                response = await client.post(path, json={**command, "id": str(uuid4())})
                assert response.status_code == 500
                assert "Injected programming failure" not in response.text
                assert len((await client.get(path)).json()["jobs"]) == 1
        finally:
            await app.stop()

    asyncio.run(scenario())


def test_blocked_dedicated_thread_parks_and_api_keeps_serving(tmp_path):
    """A no-rollout dedicated thread is a visible state, not an API outage."""

    async def scenario():
        thread_id = str(uuid4())

        async def runtime(ws):
            async for raw in ws:
                msg = json.loads(raw)
                if "id" not in msg:
                    continue
                if msg["method"] == "thread/resume":
                    response = {"error": {"code": -32600, "message": "no rollout found"}}
                else:
                    response = {"result": {}}
                await ws.send(encode({"id": msg["id"], **response}))

        async with serve(runtime, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            cfg = Config(
                database=str(tmp_path / "blocked.db"),
                hook_token="h" * 32,
                read_token="r" * 32,
                origins=(),
                enable_write=True,
                operator_token="op" * 16,
                app_server_url=f"ws://127.0.0.1:{port}",
                thread_id=thread_id,
            )
            app = create_app(cfg)
            await app.start()
            try:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://test",
                    headers={"Authorization": "Bearer " + "op" * 16},
                ) as client:

                    async def blocked():
                        response = await client.get("/api/v1/threads")
                        return response.json()

                    # The supervisor reaches the blocked state and parks there.
                    state = await wait_for(
                        blocked, lambda value: thread_id in value["blocked_threads"]
                    )
                    assert "no rollout" in state["blocked_threads"][thread_id]

                    # The rest of the API keeps serving: no blanket 503.
                    health = await client.get("/health")
                    assert health.status_code == 200
                    assert health.json()["blocked_threads"] == 1
                    # Unauthenticated health carries the count, never identities.
                    assert thread_id not in health.text
                    sessions = await client.get("/api/v1/sessions")
                    assert sessions.status_code == 200
                    jobs = await client.get("/api/v1/jobs")
                    assert jobs.status_code == 200
            finally:
                await app.stop()

    asyncio.run(scenario())


def test_stop_operator_authority_and_simultaneous_decisions() -> None:
    asyncio.run(run_stop_operator_authority())


async def read_live_stop(client, headers):
    response = await client.get("/api/v1/stop/interactions", headers=headers)
    assert response.status_code == 200
    return response.json()["interactions"]


async def run_stop_operator_authority() -> None:
    cfg = Config(
        database=":memory:",
        hook_token="a" * 32,
        read_token="b" * 32,
        origins=(),
        enable_write=True,
        operator_token="c" * 32,
        stop_wait_seconds=5,
    )
    hook = {"Authorization": "Bearer " + cfg.hook_token}
    observer = {"Authorization": "Bearer " + cfg.read_token}
    operator = {"Authorization": "Bearer " + cfg.operator_token}
    app = create_app(cfg)
    await app.start()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            seed = {
                "id": str(uuid4()),
                "source": "hook",
                "kind": "SessionStart",
                "session_id": "cli",
                "at": datetime.now(UTC).isoformat(),
            }
            assert (await client.post("/api/v1/hooks", json=seed, headers=hook)).status_code == 200
            event = {
                "id": str(uuid4()),
                "source": "hook",
                "kind": "Stop",
                "session_id": "cli",
                "turn_id": "t",
                "stop_hook_active": False,
                "wait_seconds": 5,
                "at": datetime.now(UTC).isoformat(),
            }
            waiting = asyncio.create_task(client.post("/api/v1/stop", json=event, headers=hook))
            try:
                (window,) = await wait_for(lambda: read_live_stop(client, operator), bool)
                # The window is bound to this exact observation and context.
                assert window["observation_id"] == event["id"]
                assert window["context_digest"] == hashlib.sha256(b"").hexdigest()
                command = {"id": window["id"], "action": "continue", "prompt": "Review the result"}
                assert (
                    await client.get("/api/v1/stop/interactions", headers=observer)
                ).status_code == 401
                assert (
                    await client.post("/api/v1/stop/decide", json=command, headers=observer)
                ).status_code == 401
                assert (
                    await client.post(
                        "/api/v1/stop/decide",
                        json={**command, "id": str(uuid4())},
                        headers=operator,
                    )
                ).status_code == 409
                assert not (await client.get("/api/v1/jobs", headers=operator)).json()["jobs"]
                first, second = await asyncio.gather(
                    client.post("/api/v1/stop/decide", json=command, headers=operator),
                    client.post("/api/v1/stop/decide", json=command, headers=operator),
                )
                assert sorted([first.status_code, second.status_code]) == [200, 409]
                result = await waiting
                assert result.status_code == 200
                assert result.json()["decision"] == "block"
                assert command["prompt"] in result.json()["reason"]
                assert not await read_live_stop(client, operator)
                (job,) = (await client.get("/api/v1/jobs", headers=operator)).json()["jobs"]
                assert job["state"] == "uncertain"
                assert job["after_turn"] == event["turn_id"]
            finally:
                if not waiting.done():
                    waiting.cancel()
                    await asyncio.gather(waiting, return_exceptions=True)
    finally:
        await app.stop()


def test_stop_http_peer_disconnect_revokes_live_window() -> None:
    """Real Bee HTTP admission with a controlled ASGI disconnect, not CLI acceptance."""
    asyncio.run(run_stop_http_peer_disconnect())


async def run_stop_http_peer_disconnect() -> None:
    cfg = Config(
        database=":memory:",
        hook_token="a" * 32,
        read_token="b" * 32,
        origins=(),
        enable_write=True,
        operator_token="c" * 32,
        stop_wait_seconds=5,
    )
    app = create_app(cfg)
    await app.start()
    incoming = asyncio.Queue()
    outgoing = asyncio.Queue()
    event = {
        "id": str(uuid4()),
        "source": "hook",
        "kind": "Stop",
        "session_id": "cli",
        "turn_id": "disconnect",
        "stop_hook_active": False,
        "wait_seconds": 5,
        "at": datetime.now(UTC).isoformat(),
    }
    body = encode(event).encode()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "root_path": "",
        "path": "/api/v1/stop",
        "raw_path": b"/api/v1/stop",
        "query_string": b"",
        "headers": [
            (b"authorization", ("Bearer " + cfg.hook_token).encode()),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 32102),
    }
    await incoming.put({"type": "http.request", "body": body, "more_body": False})
    waiting = None
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            operator = {"Authorization": "Bearer " + cfg.operator_token}
            seed = {
                "id": str(uuid4()),
                "source": "hook",
                "kind": "SessionStart",
                "session_id": "cli",
                "at": datetime.now(UTC).isoformat(),
            }
            hook = {"Authorization": "Bearer " + cfg.hook_token}
            assert (await client.post("/api/v1/hooks", json=seed, headers=hook)).status_code == 200
            waiting = asyncio.create_task(app(scope, incoming.get, outgoing.put))
            (window,) = await wait_for(lambda: read_live_stop(client, operator), bool)
            await incoming.put({"type": "http.disconnect"})
            # A dead connection must revoke authority before the five-second native deadline.
            async with asyncio.timeout(1):
                await wait_for(lambda: read_live_stop(client, operator), lambda rows: not rows)
                await waiting
            frames = []
            while not outgoing.empty():
                frames.append(outgoing.get_nowait())
            assert not any(
                frame["type"] == "http.response.body" and frame.get("body") for frame in frames
            )
            response = await client.post(
                "/api/v1/stop/decide",
                headers=operator,
                json={"id": window["id"], "action": "continue", "prompt": "Must not dispatch"},
            )
            assert response.status_code == 409
            assert not (await client.get("/api/v1/jobs", headers=operator)).json()["jobs"]
    finally:
        if waiting is not None:
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)
        await app.stop()


def test_push_unsubscribe_single_shape() -> None:
    asyncio.run(run_push_unsubscribe())


async def run_push_unsubscribe() -> None:
    cfg = Config(
        database=":memory:",
        hook_token="a" * 32,
        read_token="b" * 32,
        origins=(),
        enable_write=True,
        operator_token="c" * 32,
    )
    app = create_app(cfg)
    await app.start()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            operator = {"Authorization": "Bearer " + cfg.operator_token}
            path = "/api/v1/notifications/unsubscribe"
            valid = {"endpoint": "https://web.push.apple.com/device"}
            assert (await client.post(path, json=valid, headers=operator)).status_code == 200
            for payload in (
                {**valid, "extra": 1},
                {},
                {"endpoint": 42},
                {"endpoint": "https://evil.example/device"},
                ["endpoint"],
            ):
                response = await client.post(path, json=payload, headers=operator)
                assert response.status_code == 400, payload
            malformed = await client.post(
                path,
                content=b"{",
                headers={**operator, "Content-Type": "application/json"},
            )
            assert malformed.status_code == 400
    finally:
        await app.stop()


def test_configured_push_without_notifications_extra_fails_classified(monkeypatch) -> None:
    monkeypatch.setattr(app_module, "WebPush", None)
    cfg = Config(
        database=":memory:",
        hook_token="a" * 32,
        read_token="b" * 32,
        origins=(),
        enable_write=True,
        operator_token="c" * 32,
        push_key_file="vapid.pem",
        push_subject="mailto:operator@example.com",
    )
    with pytest.raises(ConfigurationError):
        create_app(cfg)
