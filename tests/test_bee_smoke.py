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
