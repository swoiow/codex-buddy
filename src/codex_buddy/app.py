"""Bee-ASGI control plane; write routes disabled by default."""

import asyncio
import hmac
from contextlib import asynccontextmanager
from dataclasses import replace
from uuid import UUID

from beeapi import AsyncApp, HTTPError
from cells import json

from .approval import ApprovalBroker, ApprovalDecision
from .capabilities import capabilities
from .composition import SuperTeam
from .config import Config
from .events import validate_hook
from .evidence import TurnEvidence
from .facts import prepare_providers, retrieve
from .jobs import JobRequest, JobTransport, Jobs, render_prompt
from .model_catalog import ModelCatalog
from .models import ModelSelection
from .network import origin_allowed
from .planning import Planning, PlanningRequest
from .profiles import ProfileConflict, ProfileSaveRequest, Profiles
from .provisioning import ThreadProvisioning, provision_teams
from .replanning import Replanning, RevisionControl, RevisionRequest
from .rpc import discover_models, supervise
from .scheduler import prepare, schedule_service
from .sessions import SessionAction, SessionCreateRequest
from .store import Store, encode, project
from .summary import WorkflowReports
from .team import WorkflowManifest, submit_team
from .turns import ThreadConnections, control_turn
from .workspaces import select_workspace, workspace_catalog


def matches(actual, expected):
    """Compare supplied and expected credentials in constant time."""
    return isinstance(actual, str) and hmac.compare_digest(actual.encode(), expected.encode())


def create_app(config=None):
    """Construct the Bee-ASGI application with configured lifecycle and routes."""
    cfg = (config or Config.load()).validated()
    catalog = workspace_catalog(cfg)
    schedules = prepare(cfg)
    providers = prepare_providers(cfg.fact_providers)
    fact_slots = asyncio.Semaphore(2)
    model_catalog = ModelCatalog(
        cfg.model_providers, lambda provider: discover_models(cfg, provider)
    )
    app = AsyncApp(max_body_bytes=128_000)
    store = None
    jobs = None
    approvals = None
    evidence = None
    provisioning = None
    profiles = None
    planning = None
    connections = ThreadConnections()

    @app.resource("events")
    @asynccontextmanager
    async def events_resource(resources):
        nonlocal store, jobs, approvals, evidence, provisioning, profiles, planning
        store = Store(cfg.database)
        try:
            jobs = Jobs(store)
            profiles = Profiles(store)
            approvals = ApprovalBroker(store, cfg.approval_timeout)
            evidence = TurnEvidence(store)
            provisioning = ThreadProvisioning(
                store, jobs, cfg.managed_threads, catalog, cfg.app_server_url, cfg.model_providers
            )
            planning = Planning(jobs, evidence, provisioning.sessions, profiles)
            yield store
        finally:
            store.close()

    @app.get("/health")
    async def health(request):
        return {
            "status": "ok",
            "mode": "write-enabled" if cfg.enable_write else "read-only",
            "managed_threads": list(cfg.managed_threads),
        }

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

    @app.get("/api/v1/capabilities")
    async def product_capabilities(request):
        operator(request)
        return capabilities(cfg, catalog, providers)

    @app.post("/api/v1/models/discover")
    async def models(request):
        operator(request)
        if not catalog:
            raise HTTPError(403, "Model discovery is not enabled")
        data = await request.json()
        if not isinstance(data, dict) or set(data) != {"provider"}:
            raise HTTPError(400, "Specify provider or null")
        try:
            return await model_catalog.list(data["provider"])
        except (ValueError, TypeError):
            raise HTTPError(400, "Invalid provider or model catalog") from None
        except Exception:
            raise HTTPError(502, "Model discovery failed") from None

    @app.get("/api/v1/threads")
    async def threads(request):
        operator(request)
        return {
            "threads": connections.list(),
            "configured_threads": list(cfg.managed_threads),
            "role_threads": dict(cfg.role_threads),
            "default_thread": cfg.thread_id or None,
            "capture_text": cfg.capture_text,
            "approvals_enabled": cfg.enable_approvals,
        }

    @app.get("/api/v1/sessions")
    async def managed_sessions(request):
        operator(request)
        return {"sessions": provisioning.sessions.list(connections.list())}

    @app.post("/api/v1/sessions")
    async def create_session(request):
        operator(request)
        if not catalog:
            raise HTTPError(403, "Reusable sessions are not enabled")
        try:
            command = SessionCreateRequest.from_payload(await request.json())
            model_catalog.authorize(command.selection)
            return provisioning.enqueue_session(command)
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(400, "Invalid session or capacity exceeded") from None

    @app.post("/api/v1/sessions/{session_id}/lifecycle")
    async def session_lifecycle(request):
        operator(request)
        try:
            data = await request.json()
            key = request.params["session_id"]
            record = provisioning.sessions.get(key)
            if not record:
                raise ValueError()
            live = next(
                (item for item in connections.list() if item["thread_id"] == record["thread_id"]),
                None,
            )
            match data:
                case {"action": str(action), **unexpected} if not unexpected:
                    return provisioning.sessions.transition(key, SessionAction(action), live)
                case _:
                    raise ValueError("Invalid lifecycle action")
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(409, "Invalid or blocked session lifecycle action") from None

    @app.post("/api/v1/turns/control")
    async def turn_control(request):
        operator(request)
        try:
            data = await request.json()
            if provisioning.sessions.owns(data["thread_id"]) and not provisioning.sessions.eligible(
                data["thread_id"]
            ):
                raise ValueError("Session is not available")
            await control_turn(
                connections,
                data["thread_id"],
                data["turn_id"],
                data["action"],
                data.get("text"),
            )
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(409, "Invalid or stale turn control") from None
        except (RuntimeError, OSError, TimeoutError):
            raise HTTPError(502, "Control outcome not confirmed; refresh before retry") from None
        return {"status": "acknowledged"}

    @app.post("/api/v1/turns/evidence")
    async def turn_evidence(request):
        operator(request)
        data = await request.json()
        if not isinstance(data, dict):
            raise HTTPError(400, "Invalid evidence lookup")
        thread_id, turn_id = data.get("thread_id"), data.get("turn_id")
        if (thread_id not in cfg.managed_threads and not provisioning.owns(thread_id)) or (
            not isinstance(turn_id, str)
        ):
            raise HTTPError(400, "Invalid evidence target")
        result = evidence.get(thread_id, turn_id, capture_text=cfg.capture_text)
        if result is None:
            raise HTTPError(404, "No observed terminal turn")
        return result

    @app.get("/api/v1/approvals")
    async def approval_list(request):
        operator(request)
        return {"pending": approvals.list_pending(), "history": project(approvals.history())}

    @app.post("/api/v1/approvals/decide")
    async def approval_decide(request):
        operator(request)
        if not cfg.enable_approvals:
            raise HTTPError(403, "Manual approval mode disabled")
        try:
            data = await request.json()
            match data:
                case {
                    "id": str(approval_id),
                    "digest": str(digest),
                    "decision": str(decision),
                    **unexpected,
                } if not unexpected:
                    approvals.decide(approval_id, digest, ApprovalDecision(decision))
                case _:
                    raise ValueError("Invalid approval decision payload")
        except ValueError:
            raise HTTPError(409, "Invalid or expired approval") from None
        return {"status": "decision_recorded"}

    @app.get("/api/v1/jobs")
    async def list_jobs(request):
        operator(request)
        return {"jobs": jobs.list()}

    @app.post("/api/v1/jobs")
    async def enqueue(request):
        operator(request)
        data = await request.json()
        try:
            command = JobRequest.from_payload(data)
            if command.workflow is not None or "workflow" in data:
                raise ValueError("Use the team endpoint")
            if command.transport is JobTransport.APP_SERVER:
                if command.session in cfg.managed_threads:
                    role_thread = dict(cfg.role_threads).get(command.role)
                    if role_thread and command.session != role_thread:
                        raise ValueError("Role binding changed")
                elif not provisioning.sessions.eligible(command.session):
                    raise ValueError("Session not available")
            elif command.session in cfg.managed_threads or provisioning.owns(command.session):
                raise ValueError("Hook cannot target a managed thread")
            return jobs.enqueue(command)
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(400, "Invalid job or target") from None

    @app.get("/api/v1/facts")
    async def facts(request):
        operator(request)
        return {
            "providers": [{"name": name, "tool": spec["tool"]} for name, spec in providers.items()]
        }

    @app.post("/api/v1/facts/{provider}")
    async def fact(request):
        operator(request)
        name = request.params["provider"]
        spec = providers.get(name)
        if not spec:
            raise HTTPError(404, "Unknown fact provider")
        arguments = await request.json()
        if not isinstance(arguments, dict):
            raise HTTPError(400, "Invalid arguments")
        if fact_slots.locked():
            raise HTTPError(429, "Fact retrieval busy")
        async with fact_slots:
            try:
                return await retrieve(name, spec, arguments)
            except ImportError:
                raise HTTPError(503, "Install the optional facts extra") from None
            except Exception:
                raise HTTPError(
                    502, "Fact retrieval failed; check local configuration and provider"
                ) from None

    @app.get("/api/v1/teams/dynamic")
    async def dynamic_teams(request):
        operator(request)
        return {"enabled": bool(catalog), "workflows": provisioning.list()}

    @app.post("/api/v1/teams/dynamic")
    async def dynamic_team(request):
        operator(request)
        if not catalog:
            raise HTTPError(403, "Dynamic teams are not enabled")
        try:
            data = await request.json()
            workspace = select_workspace(catalog, data)
            selection = ModelSelection.from_payload(data.pop("selection", {}))
            model_catalog.authorize(selection)
            manifest = WorkflowManifest.from_payload(data)
            return provisioning.enqueue(manifest, workspace, selection)
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(400, "Invalid dynamic workflow or capacity exceeded") from None

    @app.get("/api/v1/profiles")
    async def list_profiles(request):
        operator(request)
        return {"profiles": project(profiles.list())}

    @app.get("/api/v1/profiles/{profile_id}")
    async def read_profile(request):
        operator(request)
        try:
            result = profiles.get(UUID(request.params["profile_id"]))
        except (ValueError, TypeError, AttributeError):
            raise HTTPError(400, "Invalid profile identity") from None
        if result is None:
            raise HTTPError(404, "Unknown profile")
        return project(result)

    @app.get("/api/v1/profiles/{profile_id}/revisions/{revision}")
    async def read_profile_revision(request):
        operator(request)
        try:
            revision = int(request.params["revision"])
            result = profiles.get(UUID(request.params["profile_id"]), revision)
        except (ValueError, TypeError, AttributeError):
            raise HTTPError(400, "Invalid profile revision") from None
        if result is None:
            raise HTTPError(404, "Unknown profile revision")
        return project(result)

    @app.post("/api/v1/profiles")
    async def save_profile(request):
        operator(request)
        try:
            command = ProfileSaveRequest.from_payload(await request.json())
            return project(profiles.save(command))
        except ProfileConflict:
            raise HTTPError(409, "Profile revision conflict; reload before editing") from None
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(400, "Invalid profile or capacity exceeded") from None

    def planner_access(request):
        operator(request)
        if not catalog or not cfg.capture_text:
            raise HTTPError(403, "Planning requires an authorized workspace and text capture")

    @app.get("/api/v1/planning")
    async def list_planning(request):
        planner_access(request)
        return {"requests": planning.list()}

    @app.post("/api/v1/planning")
    async def start_planning(request):
        planner_access(request)
        try:
            command = PlanningRequest.from_payload(await request.json())
            return planning.enqueue(command, connections.list())
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(400, "Invalid planning request or session unavailable") from None

    @app.get("/api/v1/planning/{planning_id}")
    async def read_planning(request):
        planner_access(request)
        try:
            result = planning.read(request.params["planning_id"])
        except (ValueError, TypeError, AttributeError):
            raise HTTPError(400, "Invalid planning identity") from None
        if result is None:
            raise HTTPError(404, "Unknown planning request")
        return result

    @app.get("/api/v1/plans/{workflow_id}/revision")
    async def read_revision(request):
        operator(request)
        try:
            return Replanning(provisioning).read(request.params["workflow_id"])
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(409, "Revision unavailable for this workflow") from None

    @app.get("/api/v1/plans/{workflow_id}/revisions/{revision}")
    async def read_revision_history(request):
        operator(request)
        try:
            result = Replanning(provisioning).history(
                request.params["workflow_id"], int(request.params["revision"])
            )
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(400, "Invalid revision identity") from None
        if result is None:
            raise HTTPError(404, "Unknown plan revision")
        return result

    @app.post("/api/v1/plans/{workflow_id}/revision/control")
    async def control_revision(request):
        operator(request)
        try:
            return Replanning(provisioning).control(
                UUID(request.params["workflow_id"]),
                RevisionControl.from_payload(await request.json()),
            )
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(409, "Revision control blocked") from None

    @app.post("/api/v1/plans/{workflow_id}/revision")
    async def apply_revision(request):
        operator(request)
        try:
            return Replanning(provisioning).apply(
                UUID(request.params["workflow_id"]),
                RevisionRequest.from_payload(await request.json()),
            )
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(409, "Revision blocked by stale boundary or invalid graph") from None

    @app.post("/api/v1/plans")
    async def submit_plan(request):
        operator(request)
        if not catalog:
            raise HTTPError(403, "Adaptive composition is not enabled")
        try:
            data = await request.json()
            workspace = select_workspace(catalog, data)
            selection = ModelSelection.from_payload(data.pop("selection", {}))
            model_catalog.authorize(selection)
            team = SuperTeam.from_payload(data)
            choices = {agent.resolve_selection(selection) for agent in team.composition.agents}
            for choice in choices - {selection, None}:
                model_catalog.authorize(choice)
            return provisioning.enqueue_plan(team, workspace, selection)
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(400, "Invalid execution plan or capacity exceeded") from None

    @app.get("/api/v1/plans/{workflow_id}")
    async def read_plan(request):
        operator(request)
        result = provisioning.read_plan(request.params["workflow_id"])
        if result is None:
            raise HTTPError(404, "Unknown execution plan")
        return result

    @app.post("/api/v1/teams")
    async def teams(request):
        operator(request)
        try:
            data = await request.json()
            if {"selection", "model", "provider", "modelProvider"} & data.keys():
                raise ValueError("Configured roles use their existing runtime configuration")
            manifest = WorkflowManifest.from_payload(data)
            if provisioning.get(str(manifest.id)):
                raise ValueError("Workflow ID already used for dynamic provisioning")
            return {"jobs": submit_team(jobs, cfg.role_threads, manifest)}
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(400, "Invalid team workflow") from None

    @app.get("/api/v1/workflows/{workflow_id}/report")
    async def workflow_report(request):
        operator(request)
        reports = WorkflowReports(jobs, evidence, provisioning, cfg)
        try:
            result = reports.read(request.params["workflow_id"])
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(400, "Invalid workflow") from None
        if result is None:
            raise HTTPError(404, "Unknown workflow")
        return result

    @app.post("/api/v1/workflows/{workflow_id}/summary")
    async def queue_summary(request):
        operator(request)
        data = await request.json()
        reports = WorkflowReports(jobs, evidence, provisioning, cfg)
        try:
            if not isinstance(data, dict) or set(data) != {"session"}:
                raise ValueError()
            return reports.enqueue(request.params["workflow_id"], data["session"])
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(
                409, "Summary blocked by source acceptance or target authority"
            ) from None

    @app.post("/api/v1/jobs/{job_id}/review")
    async def review(request):
        operator(request)
        data = await request.json()
        try:
            return jobs.review(request.params["job_id"], data["decision"], data["evidence"])
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPError(400, "Invalid review") from None

    @app.post("/api/v1/stop")
    async def stop(request):
        if not cfg.enable_write:
            return {}
        if not matches(request.headers.get("authorization"), "Bearer " + cfg.hook_token):
            raise HTTPError(401, "Unauthorized")
        try:
            event = validate_hook(await request.json(), False)
        except (ValueError, TypeError):
            raise HTTPError(400, "Invalid stop event") from None
        if (
            event["kind"] != "Stop"
            or event.get("stop_hook_active")
            or not event.get("turn_id")
            or event["session_id"] in cfg.managed_threads
            or provisioning.owns(event["session_id"])
        ):
            return {}
        job = jobs.claim(event["session_id"], "hook", event["turn_id"])
        if not job:
            return {}
        # A hook response is not a runtime ACK; resolve manually.
        jobs.uncertain(job["id"])
        return {"decision": "block", "reason": render_prompt(job, jobs.handoff(job))}

    def register_thread(index, thread):
        owned = replace(cfg, thread_id=thread)

        @app.service(f"codex-{index}", depends_on=("events",))
        async def codex(ctx, status):
            await supervise(
                ctx,
                status,
                owned,
                store,
                jobs,
                connections,
                approvals if cfg.enable_approvals else None,
                evidence,
            )

    for index, thread in enumerate(cfg.managed_threads):
        register_thread(index, thread)

    if catalog:

        @app.service("dynamic-team-provisioning", depends_on=("events",))
        async def dynamic_team_service(ctx, status):
            await provision_teams(
                ctx,
                status,
                cfg,
                store,
                jobs,
                connections,
                evidence,
                provisioning,
                approvals=approvals if cfg.enable_approvals else None,
            )

    if schedules:

        @app.service("scheduler", depends_on=("events",))
        async def scheduler(ctx, status):
            await schedule_service(ctx, status, cfg, jobs, schedules)

    @app.websocket("/ws/v1/events")
    async def stream(ws):
        if not origin_allowed(ws.scope.get("headers", []), cfg.origins):
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            first = await asyncio.wait_for(ws.receive_text(), 5)
            if len(first) > 4096:
                await ws.close(code=1008)
                return
            auth = json.loads(first)
            if not isinstance(auth, dict) or not matches(auth.get("token"), cfg.read_token):
                await ws.close(code=1008)
                return
            after = auth.get("after", 0)
            if type(after) is not int or after < 0 or after > 2**63 - 1:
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
