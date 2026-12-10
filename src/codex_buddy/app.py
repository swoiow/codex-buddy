"""Bee-ASGI control plane; write routes disabled by default."""

import asyncio
import hmac
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
from uuid import UUID

from beeapi import (
    AsyncApp,
    HTTPError,
    Request,
    Resources,
    ServiceContext,
    StreamingResponse,
    TaskStatus,
    WebSocket,
)
from cells import json

from codex_buddy.config import Config
from codex_buddy.domain.approval import ApprovalDecision
from codex_buddy.domain.composition import SuperTeam
from codex_buddy.domain.conversations import ConversationHistoryRequest
from codex_buddy.domain.errors import (
    BuddyError,
    ConfigurationError,
    FailureKind,
    InputError,
)
from codex_buddy.domain.events import Event, validate_hook
from codex_buddy.domain.interaction import InteractionDecision
from codex_buddy.domain.jobs import JobRequest, JobState, JobTransport
from codex_buddy.domain.models import ModelSelection
from codex_buddy.domain.planning import PlanningRequest
from codex_buddy.domain.profiles import ProfileSaveRequest
from codex_buddy.domain.push import PushSubscription, unsubscribe_endpoint
from codex_buddy.domain.revision import RevisionControl, RevisionRequest
from codex_buddy.domain.sessions import SessionAction, SessionCreateRequest
from codex_buddy.domain.stop import StopSignal, validate_stop_wait
from codex_buddy.domain.team import WorkflowManifest
from codex_buddy.domain.turns import TurnCommand
from codex_buddy.domain.workspaces import select_workspace
from codex_buddy.network import origin_allowed
from codex_buddy.runtime.facts import prepare_providers, retrieve
from codex_buddy.runtime.model_catalog import ModelCatalog, ModelEntry
from codex_buddy.runtime.provisioning import provision_teams
from codex_buddy.runtime.rpc import SupervisionState, discover_models, supervise
from codex_buddy.runtime.turns import ThreadConnections, control_turn
from codex_buddy.services.approval import ApprovalBroker
from codex_buddy.services.capabilities import capabilities
from codex_buddy.services.conversations import ConversationHistory
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.interaction import StopInteractions
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.notifications import Notifications, register_subscription
from codex_buddy.services.outbox import drain_outbox
from codex_buddy.services.planning import Planning
from codex_buddy.services.profiles import Profiles
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.services.replanning import Replanning
from codex_buddy.services.scheduler import prepare, schedule_service
from codex_buddy.services.summary import WorkflowReports
from codex_buddy.services.team import submit_team
from codex_buddy.storage.database import Database
from codex_buddy.storage.outbox import outbox_path
from codex_buddy.wire import encode, project


try:
    # @AI: Optional protocol adapter, loaded once at the composition root.
    # Absence is only an error when push is actually configured.
    from codex_buddy.runtime.web_push import WebPush
except ImportError:
    WebPush = None

log = logging.getLogger(__name__)

BLOCKED_REASONS = {
    "history_unavailable": (
        "Native thread history is unavailable (no rollout found); run a turn "
        "for this thread in Codex first, or remove the thread binding"
    ),
}


def matches(actual: object, expected: str) -> bool:
    """Compare supplied and expected credentials in constant time."""
    return isinstance(actual, str) and hmac.compare_digest(actual.encode(), expected.encode())


def input_record(data: object) -> dict[str, object]:
    """Reject non-object HTTP commands at ingress, not inside services."""
    if not isinstance(data, dict):
        raise InputError("Expected a JSON object")
    return data


def decode_input[T](decoder: Callable[..., T], value: object) -> T:
    """Normalize external decoder failures without catching service implementation faults."""
    try:
        return decoder(value)
    except (ValueError, TypeError, KeyError) as exc:
        raise InputError("Malformed command") from exc


def http_error(exc: BuddyError, fallback: str) -> HTTPError:
    """Translate one classified failure through its declared surface semantics.

    The status always comes from the error model; the message is the
    failure's own only where the model declares it operator-exposable,
    otherwise the handler's generic text. Programming errors are not
    BuddyErrors and keep surfacing as 500s.
    """
    semantics = exc.semantics
    return HTTPError(semantics.status, str(exc) if semantics.exposable else fallback)


class BuddyController:
    """Own one application's configuration and lifespan-bound control-plane services."""

    def __init__(self, cfg: Config) -> None:
        """Build immutable deployment bindings before any resource is started."""
        self.cfg = cfg
        self.catalog = cfg.workspace_catalog
        self.schedules = prepare(cfg)
        self.providers = prepare_providers(cfg.fact_providers)
        self.fact_slots = asyncio.Semaphore(2)
        self.model_catalog = ModelCatalog(cfg.model_providers, self.discover_provider_models)
        self.supervision = SupervisionState()
        self.connections = ThreadConnections()
        self.store: Database
        self.jobs: Jobs
        self.conversations: ConversationHistory
        self.interactions: StopInteractions
        self.push = None
        if cfg.push_key_file:
            if WebPush is None:
                # Configured push with a missing extra fails startup with a
                # classified error rather than silently disabling it.
                raise ConfigurationError(
                    "Web Push is configured but the notifications extra is not installed"
                )
            self.push = WebPush.load(cfg.push_key_file, cfg.push_subject)
        self.approvals: ApprovalBroker
        self.evidence: TurnEvidence
        self.provisioning: ThreadProvisioning
        self.profiles: Profiles
        self.planning: Planning

    async def discover_provider_models(self, provider: str | None) -> tuple[ModelEntry, ...]:
        """Discover only models authorized by the configured runtime."""
        return await discover_models(self.cfg, provider)

    @asynccontextmanager
    async def events_resource(self, resources: Resources) -> AsyncIterator[Database]:
        """Create and release the single ledger and its dependent services."""
        self.store = Database(self.cfg.database)
        # Schema, migrations and restart recovery run exactly once here at
        # startup (Database.initialize is idempotent); repositories never do.
        self.store.initialize()
        try:
            self.jobs = Jobs(self.store)
            self.conversations = ConversationHistory(self.store)
            self.interactions = StopInteractions(
                self.jobs, self.store.events, self.cfg.role_prompts
            )
            self.profiles = Profiles(self.store)
            self.approvals = ApprovalBroker(self.store, self.cfg.approval_timeout)
            self.evidence = TurnEvidence(self.store)
            self.provisioning = ThreadProvisioning(
                self.store,
                self.jobs,
                self.cfg.managed_threads,
                self.catalog,
                self.cfg.app_server_url,
                self.cfg.model_providers,
            )
            self.planning = Planning(
                self.jobs, self.evidence, self.provisioning.sessions, self.profiles
            )
            yield self.store
        finally:
            self.store.close()

    async def health(self, request: Request) -> object:
        """Report only non-sensitive control-plane status without authentication.

        Managed thread identities are ownership keys for other endpoints, so
        they are never part of this unauthenticated payload.
        """
        return {
            "status": "ok",
            "mode": "write-enabled" if self.cfg.enable_write else "read-only",
            # A count only: which threads are blocked is operator data and
            # stays on the authenticated threads projection.
            "blocked_threads": len(self.supervision.blocked),
        }

    async def hook(self, request: Request) -> object:
        """Authenticate and persist a bounded native hook event."""
        if not matches(request.headers.get("authorization"), "Bearer " + self.cfg.hook_token):
            raise HTTPError(401, "Unauthorized")
        try:
            event = validate_hook(await request.json(), self.cfg.capture_text)
        except (ValueError, TypeError):
            raise HTTPError(400, "Invalid event") from None
        return {"seq": self.store.events.append(event).seq}

    def operator(self, request: Request) -> None:
        """Require enabled write mode and the operator credential."""
        if not self.cfg.enable_write:
            raise HTTPError(403, "Write mode disabled")
        if not matches(request.headers.get("authorization"), "Bearer " + self.cfg.operator_token):
            raise HTTPError(401, "Unauthorized")

    async def product_capabilities(self, request: Request) -> object:
        """Return the capabilities authorized for this deployment."""
        self.operator(request)
        return capabilities(self.cfg, self.catalog, self.providers)

    async def models(self, request: Request) -> object:
        """Discover models through the authorized runtime."""
        self.operator(request)
        if not self.catalog:
            raise HTTPError(403, "Model discovery is not enabled")
        data = await request.json()
        if (
            not isinstance(data, dict)
            or set(data) != {"provider"}
            or (data["provider"] is not None and not isinstance(data["provider"], str))
        ):
            raise HTTPError(400, "Specify provider or null")
        try:
            return project(await self.model_catalog.list(data["provider"]))
        except BuddyError as exc:
            raise http_error(exc, "Model discovery failed") from None

    async def threads(self, request: Request) -> object:
        """Return owned live and configured thread metadata."""
        self.operator(request)
        return {
            "threads": self.connections.list(),
            "blocked_threads": {
                thread: BLOCKED_REASONS.get(reason, reason)
                for thread, reason in self.supervision.blocked_threads().items()
            },
            "configured_threads": list(self.cfg.managed_threads),
            "role_threads": dict(self.cfg.role_threads),
            "default_thread": self.cfg.thread_id or None,
            "capture_text": self.cfg.capture_text,
            "approvals_enabled": self.cfg.enable_approvals,
        }

    async def managed_sessions(self, request: Request) -> object:
        """List reusable sessions and observed live state."""
        self.operator(request)
        return {"sessions": self.provisioning.sessions.list(self.connections.snapshots())}

    async def create_session(self, request: Request) -> object:
        """Accept an authorized reusable-session creation command."""
        self.operator(request)
        if not self.catalog:
            raise HTTPError(403, "Reusable sessions are not enabled")
        try:
            command = decode_input(SessionCreateRequest.from_payload, await request.json())
            await self.model_catalog.ensure_authorized(command.selection)
            return self.provisioning.enqueue_session(command)
        except BuddyError as exc:
            raise http_error(exc, "Invalid session") from None

    async def conversation_history(self, request: Request) -> object:
        """Read only Buddy-managed ledger history under the operator boundary."""
        self.operator(request)
        try:
            query = request.query_params
            if set(query) - {"cursor", "limit"} or any(
                len(query.getlist(key)) != 1 for key in query
            ):
                raise InputError("Invalid history query")
            command = ConversationHistoryRequest.from_params(
                request.params["session_id"], query.get("limit", "30"), query.get("cursor")
            )
            page = self.conversations.read(command, capture_text=self.cfg.capture_text)
            if page is None:
                raise HTTPError(404, "Unknown managed session")
            return project(page)
        except BuddyError as exc:
            raise http_error(exc, "Invalid history query") from None

    async def session_lifecycle(self, request: Request) -> object:
        """Apply an explicit session lifecycle transition."""
        self.operator(request)
        try:
            data = await request.json()
            key = request.params["session_id"]
            record = self.provisioning.sessions.view(key)
            if not record:
                raise InputError()
            live = next(
                (
                    item
                    for item in self.connections.snapshots()
                    if item.thread_id == record.thread_id
                ),
                None,
            )
            match data:
                case {"action": str(action), **unexpected} if not unexpected:
                    return self.provisioning.sessions.transition(
                        decode_input(UUID, key), decode_input(SessionAction, action), live
                    )
                case _:
                    raise InputError("Invalid lifecycle action")
        except BuddyError as exc:
            fallback = (
                "Invalid or unknown session lifecycle action"
                if exc.semantics.kind is FailureKind.MALFORMED
                else "Blocked session lifecycle action"
            )
            raise http_error(exc, fallback) from None

    async def turn_control(self, request: Request) -> object:
        """Steer or interrupt the exact observed active turn."""
        self.operator(request)
        try:
            data = await request.json()
            command = TurnCommand.from_payload(data)
            if self.provisioning.sessions.owns(
                command.thread_id
            ) and not self.provisioning.sessions.eligible(command.thread_id):
                raise InputError("Session is not available")
            await control_turn(self.connections, command)
        except BuddyError as exc:
            fallback = (
                "Invalid or stale turn control"
                if exc.semantics.status < 500
                else "Control outcome not confirmed; refresh before retry"
            )
            raise http_error(exc, fallback) from None
        return {"status": "acknowledged"}

    async def turn_evidence(self, request: Request) -> object:
        """Return captured evidence for an authorized terminal turn."""
        self.operator(request)
        data = await request.json()
        if not isinstance(data, dict):
            raise HTTPError(400, "Invalid evidence lookup")
        thread_id, turn_id = data.get("thread_id"), data.get("turn_id")
        if (
            thread_id not in self.cfg.managed_threads and not self.provisioning.owns(thread_id)
        ) or (not isinstance(turn_id, str)):
            raise HTTPError(400, "Invalid evidence target")
        result = self.evidence.get(thread_id, turn_id, capture_text=self.cfg.capture_text)
        if result is None:
            raise HTTPError(404, "No observed terminal turn")
        return result

    async def approval_list(self, request: Request) -> object:
        """Return pending approvals and durable audit metadata."""
        self.operator(request)
        return {
            "pending": self.approvals.list_pending(),
            "history": project(self.approvals.history()),
        }

    async def approval_decide(self, request: Request) -> object:
        """Record an authorized native approval decision."""
        self.operator(request)
        if not self.cfg.enable_approvals:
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
                    self.approvals.decide(
                        approval_id, digest, decode_input(ApprovalDecision, decision)
                    )
                case _:
                    raise InputError("Invalid approval decision payload")
        except BuddyError as exc:
            raise http_error(exc, "Invalid or expired approval") from None
        return {"status": "decision_recorded"}

    async def list_jobs(self, request: Request) -> object:
        """Return the bounded job ledger projection."""
        self.operator(request)
        return {"jobs": self.jobs.list()}

    async def enqueue(self, request: Request) -> object:
        """Authorize and enqueue a standalone job."""
        self.operator(request)
        try:
            data = input_record(await request.json())
            command = decode_input(JobRequest.from_payload, data)
            if command.workflow is not None or "workflow" in data:
                raise InputError("Use the team endpoint")
            if command.transport is JobTransport.APP_SERVER:
                if command.session in self.cfg.managed_threads:
                    role_thread = dict(self.cfg.role_threads).get(command.role)
                    if role_thread and command.session != role_thread:
                        raise InputError("Role binding changed")
                elif not self.provisioning.sessions.eligible(command.session):
                    raise InputError("Session not available")
            elif command.session in self.cfg.managed_threads or self.provisioning.owns(
                command.session
            ):
                raise InputError("Hook cannot target a managed thread")
            return self.jobs.enqueue(command)
        except BuddyError as exc:
            fallback = (
                "Invalid job or target"
                if exc.semantics.kind is FailureKind.MALFORMED
                else "Job identity, dependency or state conflict"
            )
            raise http_error(exc, fallback) from None

    async def facts(self, request: Request) -> object:
        """List deployment-owned fact provider identities."""
        self.operator(request)
        return {
            "providers": [
                {"name": name, "tool": spec.tool} for name, spec in self.providers.items()
            ]
        }

    async def fact(self, request: Request) -> object:
        """Retrieve a bounded result from one authorized provider."""
        self.operator(request)
        name = request.params["provider"]
        spec = self.providers.get(name)
        if not spec:
            raise HTTPError(404, "Unknown fact provider")
        arguments = await request.json()
        if not isinstance(arguments, dict):
            raise HTTPError(400, "Invalid arguments")
        # Acquire with a short timeout instead of a locked() pre-check: the
        # pre-check is a TOCTOU race where callers queue indefinitely instead
        # of receiving the contracted 429.
        try:
            await asyncio.wait_for(self.fact_slots.acquire(), timeout=0.1)
        except TimeoutError:
            raise HTTPError(429, "Fact retrieval busy") from None
        try:
            return project(await retrieve(name, spec, arguments))
        except BuddyError as exc:
            fallback = (
                "Invalid fact arguments"
                if exc.semantics.kind is FailureKind.MALFORMED
                else "Fact retrieval failed; check local configuration and provider"
            )
            raise http_error(exc, fallback) from None
        finally:
            self.fact_slots.release()

    async def dynamic_teams(self, request: Request) -> object:
        """Return dynamic workflow preparation state."""
        self.operator(request)
        return {"enabled": bool(self.catalog), "workflows": self.provisioning.list()}

    async def dynamic_team(self, request: Request) -> object:
        """Authorize a dynamic workflow and its runtime selection."""
        self.operator(request)
        if not self.catalog:
            raise HTTPError(403, "Dynamic teams are not enabled")
        try:
            data = input_record(await request.json())
            workspace = select_workspace(self.catalog, data)
            selection = decode_input(ModelSelection.from_payload, data.pop("selection", {}))
            self.model_catalog.authorize(selection)
            manifest = decode_input(WorkflowManifest.from_payload, data)
            return self.provisioning.enqueue(manifest, workspace, selection)
        except BuddyError as exc:
            raise http_error(exc, "Invalid dynamic workflow or capacity exceeded") from None

    async def list_profiles(self, request: Request) -> object:
        """Return reusable role and team profile metadata."""
        self.operator(request)
        return {"profiles": project(self.profiles.list())}

    async def read_profile(self, request: Request) -> object:
        """Return the current revision of a profile."""
        self.operator(request)
        try:
            result = self.profiles.get(decode_input(UUID, request.params["profile_id"]))
        except BuddyError as exc:
            raise http_error(exc, "Invalid profile identity") from None
        if result is None:
            raise HTTPError(404, "Unknown profile")
        return project(result)

    async def read_profile_revision(self, request: Request) -> object:
        """Return an exact immutable profile revision."""
        self.operator(request)
        try:
            revision = decode_input(int, request.params["revision"])
            result = self.profiles.get(decode_input(UUID, request.params["profile_id"]), revision)
        except BuddyError as exc:
            raise http_error(exc, "Invalid profile revision") from None
        if result is None:
            raise HTTPError(404, "Unknown profile revision")
        return project(result)

    async def save_profile(self, request: Request) -> object:
        """Save an explicitly authorized profile revision."""
        self.operator(request)
        try:
            command = decode_input(ProfileSaveRequest.from_payload, await request.json())
            return project(self.profiles.save(command))
        except BuddyError as exc:
            fallback = (
                "Invalid profile or capacity exceeded"
                if exc.semantics.kind is FailureKind.MALFORMED
                else "Profile revision conflict; reload before editing"
            )
            raise http_error(exc, fallback) from None

    def planner_access(self, request: Request) -> None:
        """Require planning capability and capture authority."""
        self.operator(request)
        if not self.catalog or not self.cfg.capture_text:
            raise HTTPError(403, "Planning requires an authorized workspace and text capture")

    async def list_planning(self, request: Request) -> object:
        """Return current planning requests."""
        self.planner_access(request)
        return {"requests": self.planning.list()}

    async def start_planning(self, request: Request) -> object:
        """Enqueue a bounded non-executable planning request."""
        self.planner_access(request)
        try:
            command = decode_input(PlanningRequest.from_payload, await request.json())
            return self.planning.enqueue(command, self.connections.snapshots())
        except BuddyError as exc:
            raise http_error(exc, "Invalid planning request or session unavailable") from None

    async def read_planning(self, request: Request) -> object:
        """Return the state of an exact planning request."""
        self.planner_access(request)
        try:
            result = self.planning.read(decode_input(UUID, request.params["planning_id"]))
        except BuddyError as exc:
            raise http_error(exc, "Invalid planning identity") from None
        if result is None:
            raise HTTPError(404, "Unknown planning request")
        return result

    async def read_revision(self, request: Request) -> object:
        """Return the current effective plan revision."""
        self.operator(request)
        try:
            return Replanning(self.provisioning).read(
                decode_input(UUID, request.params["workflow_id"])
            )
        except BuddyError as exc:
            raise http_error(exc, "Revision unavailable for this workflow") from None

    async def read_revision_history(self, request: Request) -> object:
        """Return an exact historical revision."""
        self.operator(request)
        try:
            result = Replanning(self.provisioning).history(
                decode_input(UUID, request.params["workflow_id"]),
                decode_input(int, request.params["revision"]),
            )
        except BuddyError as exc:
            raise http_error(exc, "Invalid revision identity") from None
        if result is None:
            raise HTTPError(404, "Unknown plan revision")
        return result

    async def control_revision(self, request: Request) -> object:
        """Apply a bounded plan dispatch-control command."""
        self.operator(request)
        try:
            return Replanning(self.provisioning).control(
                decode_input(UUID, request.params["workflow_id"]),
                decode_input(RevisionControl.from_payload, await request.json()),
            )
        except BuddyError as exc:
            raise http_error(exc, "Revision control blocked") from None

    async def apply_revision(self, request: Request) -> object:
        """Apply an authorized revision against the current boundary."""
        self.operator(request)
        try:
            return Replanning(self.provisioning).apply(
                decode_input(UUID, request.params["workflow_id"]),
                decode_input(RevisionRequest.from_payload, await request.json()),
            )
        except BuddyError as exc:
            raise http_error(exc, "Revision blocked by stale boundary or invalid graph") from None

    async def submit_plan(self, request: Request) -> object:
        """Authorize a composed plan and its model selections."""
        self.operator(request)
        if not self.catalog:
            raise HTTPError(403, "Adaptive composition is not enabled")
        try:
            data = input_record(await request.json())
            workspace = select_workspace(self.catalog, data)
            selection = decode_input(ModelSelection.from_payload, data.pop("selection", {}))
            self.model_catalog.authorize(selection)
            team = decode_input(SuperTeam.from_payload, data)
            choices = {agent.resolve_selection(selection) for agent in team.composition.agents}
            for choice in choices - {selection, None}:
                self.model_catalog.authorize(choice)
            return self.provisioning.enqueue_plan(team, workspace, selection)
        except BuddyError as exc:
            raise http_error(exc, "Invalid execution plan or capacity exceeded") from None

    async def read_plan(self, request: Request) -> object:
        """Return the authorized plan snapshot."""
        self.operator(request)
        result = self.provisioning.read_plan(request.params["workflow_id"])
        if result is None:
            raise HTTPError(404, "Unknown execution plan")
        return result

    async def teams(self, request: Request) -> object:
        """Submit a workflow using configured role threads."""
        self.operator(request)
        try:
            data = input_record(await request.json())
            if {"selection", "model", "provider", "modelProvider"} & data.keys():
                raise InputError("Configured roles use their existing runtime configuration")
            manifest = decode_input(WorkflowManifest.from_payload, data)
            if self.provisioning.get(str(manifest.id)):
                raise InputError("Workflow ID already used for dynamic provisioning")
            return {"jobs": submit_team(self.jobs, self.cfg.role_threads, manifest)}
        except BuddyError as exc:
            raise http_error(exc, "Invalid team workflow") from None

    async def workflow_report(self, request: Request) -> object:
        """Return the current workflow report projection."""
        self.operator(request)
        reports = WorkflowReports(self.jobs, self.evidence, self.provisioning, self.cfg)
        try:
            result = reports.read(decode_input(UUID, request.params["workflow_id"]))
        except BuddyError as exc:
            raise http_error(exc, "Invalid workflow") from None
        if result is None:
            raise HTTPError(404, "Unknown workflow")
        return result

    async def queue_summary(self, request: Request) -> object:
        """Enqueue an acceptance-gated workflow synthesis."""
        self.operator(request)
        data = await request.json()
        reports = WorkflowReports(self.jobs, self.evidence, self.provisioning, self.cfg)
        try:
            if (
                not isinstance(data, dict)
                or set(data) != {"session"}
                or not isinstance(data["session"], str)
            ):
                raise InputError()
            return reports.enqueue(
                decode_input(UUID, request.params["workflow_id"]), data["session"]
            )
        except BuddyError as exc:
            raise http_error(
                exc, "Summary blocked by source acceptance or target authority"
            ) from None

    async def review(self, request: Request) -> object:
        """Record an explicit operator decision and evidence."""
        self.operator(request)
        data = await request.json()
        try:
            match data:
                case {"decision": str(decision), "evidence": str(evidence)}:
                    state = decode_input(JobState, decision)
                case _:
                    raise InputError("Invalid job review")
            return self.jobs.review(request.params["job_id"], state, evidence)
        except BuddyError as exc:
            raise http_error(exc, "Invalid review") from None

    async def stop(self, request: Request) -> object:
        """Resolve an authenticated native Stop signal."""
        if not matches(request.headers.get("authorization"), "Bearer " + self.cfg.hook_token):
            raise HTTPError(401, "Unauthorized")
        try:
            data = await request.json()
            signal = StopSignal.from_event(data)
            event = validate_hook(data, self.cfg.capture_text)
            requested_wait = data.get("wait_seconds", 0)
            if type(requested_wait) is not int:
                raise ValueError("Invalid Stop wait")
            validate_stop_wait(requested_wait)
        except (ValueError, TypeError):
            raise HTTPError(400, "Invalid stop event") from None
        if (
            not self.cfg.enable_write
            or signal.session_id in self.cfg.managed_threads
            or self.provisioning.owns(signal.session_id)
        ):
            # @AI: A successful native allow response must not discard its observation.
            self.store.events.append(event)
            return {}
        seconds = min(requested_wait, self.cfg.stop_wait_seconds)
        if not isinstance(data.get("at"), str):
            # Freshness is judged on the caller timestamp; a missing one
            # cannot open a window. Zero wait still claims prequeued work
            # and records the observation.
            seconds = 0
        if not seconds or signal.already_continued:
            return project(await self.interactions.wait(signal, 0, observation=event))
        # @AI: Bee owns the ASGI receive channel and cancels the producer on
        # peer disconnect. Do not wait inside the ordinary HTTP handler.
        return StreamingResponse(
            self.stop_stream(signal, event, seconds),
            content_type=b"application/json",
            watch_disconnect=True,
        )

    async def stop_stream(
        self,
        signal: StopSignal,
        event: Event,
        seconds: int,
    ) -> AsyncIterator[bytes]:
        """Emit one native JSON decision under Bee's disconnect-aware response lifecycle."""
        reply = await self.interactions.wait(signal, seconds, observation=event)
        yield encode(reply).encode("utf-8")

    async def push_info(self, request: Request) -> object:
        """Expose only the derived public VAPID key to authorized operators."""
        self.operator(request)
        if self.push is None:
            raise HTTPError(403, "Web Push disabled")
        return {"public_key": self.push.public_key}

    async def push_subscribe(self, request: Request) -> object:
        """Register a validated browser subscription."""
        self.operator(request)
        if self.push is None:
            raise HTTPError(403, "Web Push disabled")
        try:
            subscription = decode_input(PushSubscription.from_payload, await request.json())
            register_subscription(self.store.push, subscription)
        except BuddyError as exc:
            raise http_error(exc, "Invalid push subscription") from None
        return {"status": "registered"}

    async def push_unsubscribe(self, request: Request) -> object:
        """Revoke one subscription without returning any subscription credentials."""
        self.operator(request)
        try:
            endpoint = decode_input(unsubscribe_endpoint, await request.json())
            self.store.push.remove(endpoint)
        except BuddyError as exc:
            raise http_error(exc, "Invalid push endpoint") from None
        return {"status": "removed"}

    async def pending_interactions(self, request: Request) -> object:
        """Return authoritative live windows, not historical event replays."""
        self.operator(request)
        return {"interactions": project(self.interactions.pending())}

    async def decide_interaction(self, request: Request) -> object:
        """Allow an authenticated operator to resolve one exact live window."""
        self.operator(request)
        try:
            command = decode_input(InteractionDecision.from_payload, await request.json())
            self.interactions.decide(command)
        except BuddyError as exc:
            raise http_error(exc, "Invalid or closed interaction") from None
        return {"status": "decision_recorded"}

    async def stream(self, ws: WebSocket) -> None:
        """Replay committed events and stream subsequent events."""
        if not origin_allowed(ws.scope.get("headers", []), self.cfg.origins):
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            first = await asyncio.wait_for(ws.receive_text(), 5)
            if len(first) > 4096:
                await ws.close(code=1008)
                return
            auth = json.loads(first)
            if not isinstance(auth, dict) or not matches(auth.get("token"), self.cfg.read_token):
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
            batch = self.store.events.read(after)
            await asyncio.wait_for(ws.send_text(encode({"events": batch})), 5)
            if batch:
                after = batch[-1]["seq"]
            else:
                await asyncio.sleep(0.5)

    async def codex_service(
        self,
        ctx: ServiceContext,
        status: TaskStatus[None],
        *,
        owned: Config,
    ) -> None:
        """Supervise one explicitly bound native thread."""
        await supervise(
            ctx,
            status,
            owned,
            self.store,
            self.jobs,
            self.connections,
            self.approvals if self.cfg.enable_approvals else None,
            self.evidence,
            state=self.supervision,
        )

    async def dynamic_team_service(self, ctx: ServiceContext, status: TaskStatus[None]) -> None:
        """Supervise allocation through the shared job ledger."""
        await provision_teams(
            ctx,
            status,
            self.cfg,
            self.store,
            self.jobs,
            self.connections,
            self.evidence,
            self.provisioning,
            approvals=self.approvals if self.cfg.enable_approvals else None,
        )

    async def notification_service(self, ctx: ServiceContext, status: TaskStatus[None]) -> None:
        """Deliver best-effort Web Push under the existing Bee-ASGI lifecycle."""
        if self.push is None:
            raise RuntimeError("Web Push service requires a sender")
        notifications = Notifications(
            self.store.events,
            self.store.push,
            self.push,
        )
        status.started(None)
        while not ctx.stopping:
            try:
                await notifications.tick()
            except Exception as exc:
                # Best-effort delivery must survive a bad tick; cancellation
                # is a BaseException and still propagates.
                log.warning("notification.tick_failed error=%s", type(exc).__name__)
            await ctx.wait_or_stop(0.5)

    async def outbox_service(self, ctx: ServiceContext, status: TaskStatus[None]) -> None:
        """Drain the explicitly shared local observation directory."""
        status.started(None)
        path = outbox_path()
        while not ctx.stopping:
            try:
                drain_outbox(path, self.store.events, self.cfg.capture_text)
            except Exception as exc:
                log.warning("outbox.drain_failed error=%s", type(exc).__name__)
            await ctx.wait_or_stop(2)

    async def scheduler(self, ctx: ServiceContext, status: TaskStatus[None]) -> None:
        """Drive configured schedules through the existing ledger."""
        await schedule_service(ctx, status, self.jobs, self.schedules)


def create_app(config: Config | None = None) -> AsyncApp:
    """Register explicit bound handlers on a fresh Bee-ASGI application."""
    cfg = (config or Config.load()).validated()
    controller = BuddyController(cfg)
    app = AsyncApp(max_body_bytes=128_000)
    app.resource("events")(controller.events_resource)
    app.get("/health")(controller.health)
    app.post("/api/v1/hooks")(controller.hook)
    app.get("/api/v1/capabilities")(controller.product_capabilities)
    app.post("/api/v1/models/discover")(controller.models)
    app.get("/api/v1/threads")(controller.threads)
    app.get("/api/v1/sessions")(controller.managed_sessions)
    app.get("/api/v1/sessions/{session_id}/history")(controller.conversation_history)
    app.post("/api/v1/sessions")(controller.create_session)
    app.post("/api/v1/sessions/{session_id}/lifecycle")(controller.session_lifecycle)
    app.post("/api/v1/turns/control")(controller.turn_control)
    app.post("/api/v1/turns/evidence")(controller.turn_evidence)
    app.get("/api/v1/approvals")(controller.approval_list)
    app.post("/api/v1/approvals/decide")(controller.approval_decide)
    app.get("/api/v1/jobs")(controller.list_jobs)
    app.post("/api/v1/jobs")(controller.enqueue)
    app.get("/api/v1/facts")(controller.facts)
    app.post("/api/v1/facts/{provider}")(controller.fact)
    app.get("/api/v1/teams/dynamic")(controller.dynamic_teams)
    app.post("/api/v1/teams/dynamic")(controller.dynamic_team)
    app.get("/api/v1/profiles")(controller.list_profiles)
    app.get("/api/v1/profiles/{profile_id}")(controller.read_profile)
    app.get("/api/v1/profiles/{profile_id}/revisions/{revision}")(controller.read_profile_revision)
    app.post("/api/v1/profiles")(controller.save_profile)
    app.get("/api/v1/planning")(controller.list_planning)
    app.post("/api/v1/planning")(controller.start_planning)
    app.get("/api/v1/planning/{planning_id}")(controller.read_planning)
    app.get("/api/v1/plans/{workflow_id}/revision")(controller.read_revision)
    app.get("/api/v1/plans/{workflow_id}/revisions/{revision}")(controller.read_revision_history)
    app.post("/api/v1/plans/{workflow_id}/revision/control")(controller.control_revision)
    app.post("/api/v1/plans/{workflow_id}/revision")(controller.apply_revision)
    app.post("/api/v1/plans")(controller.submit_plan)
    app.get("/api/v1/plans/{workflow_id}")(controller.read_plan)
    app.post("/api/v1/teams")(controller.teams)
    app.get("/api/v1/workflows/{workflow_id}/report")(controller.workflow_report)
    app.post("/api/v1/workflows/{workflow_id}/summary")(controller.queue_summary)
    app.post("/api/v1/jobs/{job_id}/review")(controller.review)
    app.post("/api/v1/stop")(controller.stop)
    app.get("/api/v1/notifications/key")(controller.push_info)
    app.post("/api/v1/notifications/subscribe")(controller.push_subscribe)
    app.post("/api/v1/notifications/unsubscribe")(controller.push_unsubscribe)
    app.get("/api/v1/stop/interactions")(controller.pending_interactions)
    app.post("/api/v1/stop/decide")(controller.decide_interaction)
    app.websocket("/ws/v1/events")(controller.stream)
    for index, thread in enumerate(cfg.managed_threads):
        app.service(f"codex-{index}", depends_on=("events",))(
            partial(controller.codex_service, owned=replace(cfg, thread_id=thread))
        )
    if controller.catalog:
        app.service("dynamic-team-provisioning", depends_on=("events",))(
            controller.dynamic_team_service
        )
    if controller.push is not None:
        app.service("web-push", depends_on=("events",))(controller.notification_service)
    if cfg.drain_outbox:
        app.service("hook-outbox", depends_on=("events",))(controller.outbox_service)
    if controller.schedules:
        app.service("scheduler", depends_on=("events",))(controller.scheduler)
    return app
