"""Bee-ASGI observer; no write/control routes in this milestone."""
import asyncio
import hmac
from contextlib import asynccontextmanager
from beeapi import AsyncApp, HTTPError
from cells import json
from .config import Config
from .events import validate_hook
from .store import Store, encode

def matches(actual, expected):
    return isinstance(actual, str) and hmac.compare_digest(actual.encode(), expected.encode())

def create_app(config=None):
    cfg = config or Config.load()
    app = AsyncApp(max_body_bytes=128_000)
    store = None

    @app.resource("events")
    @asynccontextmanager
    async def events_resource():
        nonlocal store
        store = Store(cfg.database)
        try:
            yield store
        finally:
            store.close()

    @app.get("/health")
    async def health(request):
        return {"status": "ok", "mode": "read-only"}

    @app.post("/api/v1/hooks")
    async def hook(request):
        if not matches(request.headers.get("authorization"), "Bearer " + cfg.hook_token):
            raise HTTPError(401, "Unauthorized")
        try:
            event = validate_hook(await request.json(), cfg.capture_text)
        except (ValueError, TypeError):
            raise HTTPError(400, "Invalid event") from None
        return {"seq": store.append(event)["seq"]}

    @app.websocket("/ws/v1/events")
    async def stream(ws):
        origins = [v.decode("latin1") for k,v in ws.scope.get("headers", []) if k.lower() == b"origin"]
        if len(origins) != 1 or origins[0] not in cfg.origins:
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            first = await asyncio.wait_for(ws.receive_text(), 5)
            auth = json.loads(first)
            if not isinstance(auth, dict) or not matches(auth.get("token"), cfg.read_token):
                await ws.close(code=1008)
                return
            after = auth.get("after", 0)
            if type(after) is not int or after < 0 or after > 2**63-1:
                await ws.close(code=1008)
                return
        except (ValueError, TypeError, TimeoutError):
            await ws.close(code=1008)
            return
        # Read committed rows directly, so replay and live delivery share one cursor.
        # Bounded batches and send timeout isolate slow clients.
        while True:
            batch = store.read(after)
            await asyncio.wait_for(ws.send_text(encode({"events": batch})), 5)
            if batch:
                after = batch[-1]["seq"]
            else:
                await asyncio.sleep(0.5)

    return app
