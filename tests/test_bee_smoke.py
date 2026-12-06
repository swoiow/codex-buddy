"""Real Bee-ASGI lifespan and HTTP route smoke; requires the authorized wheel."""

import asyncio
from uuid import uuid4

import pytest


pytest.importorskip("beeapi")
httpx = pytest.importorskip("httpx")
from codex_buddy.app import create_app
from codex_buddy.config import Config


def test_read_only_http():
    async def scenario():
        cfg = Config(":memory:", "a" * 32, "b" * 32, ("http://127.0.0.1:5173",))
        app = create_app(cfg)
        await app.start()
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                assert (await client.get("/health")).json()["mode"] == "read-only"
                event = {"id": str(uuid4()), "source": "hook", "kind": "Stop", "session_id": "s"}
                assert (await client.post("/api/v1/hooks", json=event)).status_code == 401
                response = await client.post(
                    "/api/v1/hooks", json=event, headers={"Authorization": "Bearer " + "a" * 32}
                )
                assert response.status_code == 200
                assert response.json()["seq"] == 1
                assert (await client.post("/api/v1/jobs", json={})).status_code == 403
                assert (await client.post("/api/v1/stop", json=event)).json() == {}
        finally:
            await app.stop()

    asyncio.run(scenario())


def test_operator_capability_projection():
    async def scenario():
        cfg = Config(
            ":memory:",
            "a" * 32,
            "b" * 32,
            ("http://127.0.0.1:32010",),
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
