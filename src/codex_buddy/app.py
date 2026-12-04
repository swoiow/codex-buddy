"""Bee-ASGI control plane; write routes disabled by default."""
import asyncio
import hmac
from contextlib import asynccontextmanager
from beeapi import AsyncApp, HTTPError
from cells import json
from .config import Config
from .events import validate_hook
from .store import Store, encode
from .jobs import Jobs, render_prompt
from .rpc import supervise
from .scheduler import prepare, schedule_service

def matches(actual, expected):
    return isinstance(actual, str) and hmac.compare_digest(actual.encode(), expected.encode())

def create_app(config=None):
    cfg = (config or Config.load()).validated()
    schedules = prepare(cfg)
    app = AsyncApp(max_body_bytes=128_000)
    store = None
    jobs = None

    @app.resource("events")
    @asynccontextmanager
    async def events_resource(resources):
        nonlocal store, jobs
        store = Store(cfg.database)
        try:
            jobs = Jobs(store)
            yield store
        finally:
            store.close()

    @app.get("/health")
    async def health(request):
        return {"status": "ok", "mode": "write-enabled" if cfg.enable_write else "read-only", "managed_thread": cfg.thread_id or None}

    @app.post("/api/v1/hooks")
    async def hook(request):
        if not matches(request.headers.get("authorization"), "Bearer " + cfg.hook_token):
            raise HTTPError(401, "Unauthorized")
        try:
            event = validate_hook(await request.json(), cfg.capture_text)
        except (ValueError, TypeError):
            raise HTTPError(400, "Invalid event") from None
        return {"seq": store.append(event)["seq"]}

    def operator(request):
        if not cfg.enable_write:
            raise HTTPError(403, "Write mode disabled")
        if not matches(request.headers.get("authorization"), "Bearer " + cfg.operator_token):
            raise HTTPError(401, "Unauthorized")

    @app.get("/api/v1/jobs")
    async def list_jobs(request):
        operator(request)
        return {"jobs":jobs.list()}

    @app.post("/api/v1/jobs")
    async def enqueue(request):
        operator(request)
        data = await request.json()
        try:
            if not isinstance(data,dict):
                raise ValueError()
            if data.get("transport","app-server")=="app-server":
                if not cfg.thread_id or data.get("session")!=cfg.thread_id:
                    raise ValueError()
            elif data.get("session")==cfg.thread_id:
                raise ValueError()
            return jobs.enqueue(data)
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(400,"Invalid job or target") from None

    @app.post("/api/v1/jobs/{job_id}/review")
    async def review(request):
        operator(request)
        data=await request.json()
        try:
            return jobs.review(request.params["job_id"],data["decision"],data["evidence"])
        except (ValueError,TypeError,KeyError,AttributeError):
            raise HTTPError(400,"Invalid review") from None

    @app.post("/api/v1/stop")
    async def stop(request):
        if not cfg.enable_write:
            return {}
        if not matches(request.headers.get("authorization"),"Bearer "+cfg.hook_token):
            raise HTTPError(401,"Unauthorized")
        try:
            event=validate_hook(await request.json(),False)
        except (ValueError,TypeError):
            raise HTTPError(400,"Invalid stop event") from None
        if event["kind"]!="Stop" or event.get("stop_hook_active") or not event.get("turn_id") or event["session_id"]==cfg.thread_id:
            return {}
        job=jobs.claim(event["session_id"],"hook",event["turn_id"])
        if not job:
            return {}
        # A hook response is not a runtime ACK; resolve manually.
        jobs.uncertain(job["id"])
        return {"decision":"block","reason":render_prompt(job)}

    if cfg.app_server_url:
        @app.service("codex",depends_on=("events",))
        async def codex(ctx,status):
            await supervise(ctx,status,cfg,store,jobs)

    if schedules:
        @app.service("scheduler",depends_on=("events",))
        async def scheduler(ctx,status):
            await schedule_service(ctx,status,cfg,jobs,schedules)

    @app.websocket("/ws/v1/events")
    async def stream(ws):
        origins = [v.decode("latin1") for k,v in ws.scope.get("headers", []) if k.lower() == b"origin"]
        if len(origins) != 1 or origins[0] not in cfg.origins:
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            first = await asyncio.wait_for(ws.receive_text(), 5)
            if len(first)>4096:
                await ws.close(code=1008)
                return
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
