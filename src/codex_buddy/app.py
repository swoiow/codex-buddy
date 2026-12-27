"""Bee-ASGI control plane; write routes disabled by default."""

import asyncio
import hmac
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from enum import StrEnum
from functools import partial, wraps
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

from codex_buddy.config import Config, ConfigurationError
from codex_buddy.domain.approval import ApprovalDecision
from codex_buddy.domain.composition import SuperTeam
from codex_buddy.domain.conversations import ConversationHistoryRequest
from codex_buddy.domain.errors import BuddyError, FailureKind, InputError
from codex_buddy.domain.events import Event, validate_hook
from codex_buddy.domain.interaction import InteractionDecision
from codex_buddy.domain.jobs import JobRequest, JobState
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
from codex_buddy.environment import outbox_path
from codex_buddy.network import origin_allowed
from codex_buddy.runtime.facts import prepare_providers, retrieve
from codex_buddy.runtime.model_catalog import ModelCatalog, ModelEntry
from codex_buddy.runtime.rpc import discover_models
from codex_buddy.runtime.slack import SlackClient
from codex_buddy.runtime.turns import ThreadConnections, control_turn
from codex_buddy.services.approval import ApprovalBroker
from codex_buddy.services.capabilities import ai_planning_enabled, capabilities
from codex_buddy.services.conversations import ConversationHistory
from codex_buddy.services.events import EventLedger
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.interaction import StopInteractions, resolve_stop
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.notifications import Notifications, PushSubscriptions
from codex_buddy.services.outbox import drain_outbox_async
from codex_buddy.services.planning import Planning
from codex_buddy.services.profiles import Profiles
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.services.pruning import RolloutPruning
from codex_buddy.services.replanning import Replanning
from codex_buddy.services.retention import prune_ledger
from codex_buddy.services.scheduler import prepare, schedule_service
from codex_buddy.services.sessions import ManagedSessions
from codex_buddy.services.slack import SlackNotifications
from codex_buddy.services.summary import WorkflowReports
from codex_buddy.services.supervision import SupervisionState, provision_teams, supervise
from codex_buddy.services.team import submit_team
from codex_buddy.storage.database import Database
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
    except BuddyError:
        # Modeled failures keep their declared semantics; DomainError is a
        # ValueError, so this must precede the malformed-input catch below.
        raise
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


class Auth(StrEnum):
    """Auth level declared for every route at registration in create_app.

    The registry is the auth manifest: a route is public, hook-token or
    read-token only where it says so, and OPERATOR must match the guard
    decorator on the handler (register() fails startup otherwise).
    """

    OPERATOR = "operator"
    READ = "read"
    HOOK_TOKEN = "hook-token"
    PUBLIC = "public"


type Handler = Callable[[BuddyController, Request], Awaitable[object]]


def operator_guard(handler: Handler) -> Handler:
    """Require operator auth before the handler body runs.

    For handlers with no modeled-failure surface of their own: BuddyErrors
    keep surfacing exactly as they did before the guard was structural.
    """

    @wraps(handler)
    async def guarded(self: BuddyController, request: Request) -> object:
        self.operator(request)
        return await handler(self, request)

    guarded.auth_level = Auth.OPERATOR
    return guarded


def operator_fallback(fallback: str | tuple[str, str]) -> Callable[[Handler], Handler]:
    """Require operator auth and translate modeled failures via http_error.

    A string is the uniform fallback text; a pair is (malformed-kind text,
    other-kind text) for handlers whose surface forks on FailureKind.
    """

    def decorate(handler: Handler) -> Handler:
        @wraps(handler)
        async def guarded(self: BuddyController, request: Request) -> object:
            self.operator(request)
            try:
                return await handler(self, request)
            except BuddyError as exc:
                if isinstance(fallback, tuple):
                    text = (
                        fallback[0] if exc.semantics.kind is FailureKind.MALFORMED else fallback[1]
                    )
                else:
                    text = fallback
                raise http_error(exc, text) from None

        guarded.auth_level = Auth.OPERATOR
        return guarded

    return decorate


def register(
    registrar: Callable[[Callable[..., Awaitable[object]]], object],
    handler: Callable[..., Awaitable[object]],
    auth: Auth,
) -> None:
    """Register one route under its declared auth level, failing closed.

    An OPERATOR declaration requires the handler's guard decorator, and a
    guarded handler may not be registered as anything else, so a forgotten
    guard fails startup instead of silently publishing the route.
    """
    if (auth is Auth.OPERATOR) != (getattr(handler, "auth_level", None) is Auth.OPERATOR):
        raise RuntimeError(f"Route auth declaration mismatch: {handler.__name__} as {auth}")
    registrar(handler)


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
        self.ledger: EventLedger
        self.subscriptions: PushSubscriptions
        self.sessions: ManagedSessions
        self.provisioning: ThreadProvisioning
        self.profiles: Profiles
        self.planning: Planning
        self.pruning: RolloutPruning
        self.replanning: Replanning
        self.reports: WorkflowReports
        self.slack: SlackNotifications | None = None
        self.slack_client: SlackClient | None = None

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
        # Retention is housekeeping: a prune failure is logged and never
        # blocks startup, and the periodic service retries within the hour.
        try:
            prune_ledger(self.store, self.cfg.retention_days)
        except Exception as exc:
            log.warning("retention.startup_failed error=%s", type(exc).__name__)
        try:
            # Composition root: Database constructed every repository once;
            # services bind theirs from it, and the root injects the shared
            # collaborators (sessions, revisions, events) explicitly. Every
            # service below is lifespan-bound, none is built per request.
            self.ledger = EventLedger(self.store)
            self.subscriptions = PushSubscriptions(self.store)
            self.jobs = Jobs(self.store)
            self.evidence = TurnEvidence(self.store)
            self.conversations = ConversationHistory(self.store, self.evidence)
            self.interactions = StopInteractions(
                self.jobs,
                self.store.events,
                self.cfg.role_prompts,
                stop_wait_seconds=self.cfg.stop_wait_seconds,
            )
            self.profiles = Profiles(self.store)
            self.approvals = ApprovalBroker(self.store, self.cfg.approval_timeout)
            self.sessions = ManagedSessions(
                self.store, self.catalog or {}, self.cfg.app_server_url, self.cfg.model_providers
            )
            self.provisioning = ThreadProvisioning(
                self.store,
                self.jobs,
                self.cfg.managed_threads,
                self.catalog,
                self.cfg.app_server_url,
                self.cfg.model_providers,
                sessions=self.sessions,
            )
            self.planning = Planning(
                self.jobs, self.evidence, self.sessions, self.profiles, self.store.planning
            )
            self.pruning = RolloutPruning(self.cfg, self.store, self.sessions)
            self.replanning = Replanning(
                self.jobs, self.store.revisions, self.store.transaction, self.provisioning
            )
            self.reports = WorkflowReports(
                self.jobs, self.evidence, self.provisioning, self.sessions, self.cfg
            )
            if self.cfg.slack.enabled:
                self.slack_client = SlackClient(self.cfg.slack)
                self.slack = SlackNotifications(
                    self.cfg.slack,
                    self.store.events,
                    self.interactions,
                    self.approvals,
                    self.slack_client,
                )
                self.approvals.on_register = self.slack.approval_requested
            yield self.store
        finally:
            if self.slack is not None:
                await self.slack.close()
            await self.interactions.close()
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
            # App Server version lock verdict (ADR-0009); null until the
            # first connection initializes. Version/platform only.
            "codex": self.cfg.codex_version_state.snapshot(),
        }

    async def hook(self, request: Request) -> object:
        """Authenticate and persist a bounded native hook event."""
        self.require_hook_token(request)
        try:
            event = validate_hook(await request.json(), self.cfg.capture_text)
        except (ValueError, TypeError):
            raise HTTPError(400, "Invalid event") from None
        return {"seq": self.ledger.append(event).seq}

    def operator(self, request: Request) -> None:
        """Require enabled write mode and the operator credential."""
        if not self.cfg.enable_write:
            raise HTTPError(403, "Write mode disabled")
        if not matches(request.headers.get("authorization"), "Bearer " + self.cfg.operator_token):
            raise HTTPError(401, "Unauthorized")

    def require_hook_token(self, request: Request) -> None:
        """Require the native hook credential before any body is parsed."""
        if not matches(request.headers.get("authorization"), "Bearer " + self.cfg.hook_token):
            raise HTTPError(401, "Unauthorized")

    @operator_guard
    async def product_capabilities(self, request: Request) -> object:
        """Return the capabilities authorized for this deployment."""
        return capabilities(self.cfg, self.catalog, self.providers)

    @operator_fallback("Model discovery failed")
    async def models(self, request: Request) -> object:
        """Discover models through the authorized runtime."""
        if not self.catalog:
            raise HTTPError(403, "Model discovery is not enabled")
        data = await request.json()
        if (
            not isinstance(data, dict)
            or set(data) != {"provider"}
            or (data["provider"] is not None and not isinstance(data["provider"], str))
        ):
            raise HTTPError(400, "Specify provider or null")
        return project(await self.model_catalog.list(data["provider"]))

    @operator_guard
    async def threads(self, request: Request) -> object:
        """Return owned live and configured thread metadata."""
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

    @operator_guard
    async def managed_sessions(self, request: Request) -> object:
        """List reusable sessions and observed live state."""
        return {"sessions": self.sessions.list(self.connections.snapshots())}

    @operator_fallback("Invalid session")
    async def create_session(self, request: Request) -> object:
        """Accept an authorized reusable-session creation command."""
        if not self.catalog:
            raise HTTPError(403, "Reusable sessions are not enabled")
        command = decode_input(SessionCreateRequest.from_payload, await request.json())
        await self.model_catalog.ensure_authorized(command.selection)
        return self.provisioning.enqueue_session(command)

    @operator_fallback("Invalid history query")
    async def conversation_history(self, request: Request) -> object:
        """Read only Buddy-managed ledger history under the operator boundary."""
        query = request.query_params
        if set(query) - {"cursor", "limit"} or any(len(query.getlist(key)) != 1 for key in query):
            raise InputError("Invalid history query")
        command = ConversationHistoryRequest.from_params(
            request.params["session_id"], query.get("limit", "30"), query.get("cursor")
        )
        page = self.conversations.read(command, capture_text=self.cfg.capture_text)
        if page is None:
            raise HTTPError(404, "Unknown managed session")
        return project(page)

    @operator_fallback(
        ("Invalid or unknown session lifecycle action", "Blocked session lifecycle action")
    )
    async def session_lifecycle(self, request: Request) -> object:
        """Apply an explicit session lifecycle transition."""
        data = await request.json()
        key = request.params["session_id"]
        record = self.sessions.view(key)
        if not record:
            raise InputError()
        live = next(
            (item for item in self.connections.snapshots() if item.thread_id == record.thread_id),
            None,
        )
        match data:
            case {"action": str(action), **unexpected} if not unexpected:
                return self.sessions.transition(
                    decode_input(UUID, key), decode_input(SessionAction, action), live
                )
            case _:
                raise InputError("Invalid lifecycle action")

    def _live_for_session(self, session_id: str):
        """Return the live observation for one session's thread, if any."""
        record = self.sessions.view(session_id)
        if record is None:
            return None
        return next(
            (item for item in self.connections.snapshots() if item.thread_id == record.thread_id),
            None,
        )

    @operator_fallback("Pruning refused")
    async def prune_preview(self, request: Request) -> object:
        """Preview manual rollout pruning without changing any binding."""
        key = request.params["session_id"]
        return await self.pruning.preview(key, self._live_for_session(key))

    @operator_fallback("Pruning refused")
    async def prune_execute(self, request: Request) -> object:
        """Apply previewed pruning; the source identity must still match."""
        data = await request.json()
        if (
            not isinstance(data, dict)
            or set(data) != {"source_thread_id"}
            or not isinstance(data["source_thread_id"], str)
        ):
            raise InputError("Specify the previewed source_thread_id")
        key = request.params["session_id"]
        return await self.pruning.execute(
            key, data["source_thread_id"], self._live_for_session(key)
        )

    @operator_guard
    async def turn_control(self, request: Request) -> object:
        """Steer or interrupt the exact observed active turn."""
        # @AI: Sole inner-except exception: this fallback forks on status,
        # not kind, so it cannot ride @operator_fallback's kind pair.
        try:
            data = await request.json()
            command = TurnCommand.from_payload(data)
            self.provisioning.require_turn_control_eligible(command.thread_id)
            await control_turn(self.connections, command)
        except BuddyError as exc:
            fallback = (
                "Invalid or stale turn control"
                if exc.semantics.status < 500
                else "Control outcome not confirmed; refresh before retry"
            )
            raise http_error(exc, fallback) from None
        return {"status": "acknowledged"}

    @operator_guard
    async def turn_evidence(self, request: Request) -> object:
        """Return captured evidence for an authorized terminal turn."""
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

    @operator_guard
    async def approval_list(self, request: Request) -> object:
        """Return pending approvals and durable audit metadata."""
        return {
            "pending": self.approvals.list_pending(),
            "history": project(self.approvals.history()),
        }

    @operator_fallback("Invalid or expired approval")
    async def approval_decide(self, request: Request) -> object:
        """Record an authorized native approval decision."""
        if not self.cfg.enable_approvals:
            raise HTTPError(403, "Manual approval mode disabled")
        data = await request.json()
        match data:
            case {
                "id": str(approval_id),
                "digest": str(digest),
                "decision": str(decision),
                **unexpected,
            } if not unexpected:
                self.approvals.decide(approval_id, digest, decode_input(ApprovalDecision, decision))
            case _:
                raise InputError("Invalid approval decision payload")
        return {"status": "decision_recorded"}

    @operator_guard
    async def list_jobs(self, request: Request) -> object:
        """Return the bounded job ledger projection."""
        return {"jobs": self.jobs.list()}

    @operator_fallback(("Invalid job or target", "Job identity, dependency or state conflict"))
    async def enqueue(self, request: Request) -> object:
        """Authorize and enqueue a standalone job."""
        data = input_record(await request.json())
        command = decode_input(JobRequest.from_payload, data)
        if isinstance(command.selection, ModelSelection):
            # Per-turn override: same catalog precondition as session
            # creation, including published-effort membership.
            if not self.catalog:
                raise HTTPError(403, "Model selection is not enabled")
            await self.model_catalog.ensure_authorized(command.selection)
        return self.provisioning.enqueue_standalone(
            command,
            workflow_declared="workflow" in data,
            managed_threads=self.cfg.managed_threads,
            role_threads=dict(self.cfg.role_threads),
        )

    @operator_guard
    async def facts(self, request: Request) -> object:
        """List deployment-owned fact provider identities."""
        return {
            "providers": [
                {"name": name, "tool": spec.tool} for name, spec in self.providers.items()
            ]
        }

    @operator_fallback(
        ("Invalid fact arguments", "Fact retrieval failed; check local configuration and provider")
    )
    async def fact(self, request: Request) -> object:
        """Retrieve a bounded result from one authorized provider."""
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
        finally:
            self.fact_slots.release()

    @operator_guard
    async def dynamic_teams(self, request: Request) -> object:
        """Return dynamic workflow preparation state."""
        return {"enabled": bool(self.catalog), "workflows": self.provisioning.list()}

    @operator_fallback("Invalid dynamic workflow or capacity exceeded")
    async def dynamic_team(self, request: Request) -> object:
        """Authorize a dynamic workflow and its runtime selection."""
        if not self.catalog:
            raise HTTPError(403, "Dynamic teams are not enabled")
        data = input_record(await request.json())
        workspace, selection = self.authorized_selection(data)
        manifest = decode_input(WorkflowManifest.from_payload, data)
        return self.provisioning.enqueue(manifest, workspace, selection)

    @operator_guard
    async def list_profiles(self, request: Request) -> object:
        """Return reusable role and team profile metadata."""
        return {"profiles": project(self.profiles.list())}

    @operator_fallback("Invalid profile identity")
    async def read_profile(self, request: Request) -> object:
        """Return the current revision of a profile."""
        result = self.profiles.get(decode_input(UUID, request.params["profile_id"]))
        if result is None:
            raise HTTPError(404, "Unknown profile")
        return project(result)

    @operator_fallback("Invalid profile revision")
    async def read_profile_revision(self, request: Request) -> object:
        """Return an exact immutable profile revision."""
        revision = decode_input(int, request.params["revision"])
        result = self.profiles.get(decode_input(UUID, request.params["profile_id"]), revision)
        if result is None:
            raise HTTPError(404, "Unknown profile revision")
        return project(result)

    @operator_fallback(
        ("Invalid profile", "Profile conflict or capacity exceeded; reload before editing")
    )
    async def save_profile(self, request: Request) -> object:
        """Save an explicitly authorized profile revision."""
        command = decode_input(ProfileSaveRequest.from_payload, await request.json())
        return project(self.profiles.save(command))

    def authorized_selection(self, data: dict[str, object]) -> tuple[str, ModelSelection | None]:
        """Resolve the workspace and authorize the declared model selection.

        Consumes the ``selection`` member so the remaining payload decodes as
        the manifest or plan alone; check order matches the handlers this
        was extracted from (workspace, selection decode, authorization).
        """
        workspace = select_workspace(self.catalog, data)
        selection = decode_input(ModelSelection.from_payload, data.pop("selection", {}))
        self.model_catalog.authorize(selection)
        return workspace, selection

    def require_planning_capability(self) -> None:
        """Require planning capability; operator auth is the decorator's."""
        if not ai_planning_enabled(self.cfg, self.catalog):
            raise HTTPError(403, "Planning requires an authorized workspace and text capture")

    @operator_guard
    async def list_planning(self, request: Request) -> object:
        """Return current planning requests."""
        self.require_planning_capability()
        return {"requests": self.planning.list()}

    @operator_fallback(
        ("Invalid planning request", "Planning request conflicts with current state or capacity")
    )
    async def start_planning(self, request: Request) -> object:
        """Enqueue a bounded non-executable planning request."""
        self.require_planning_capability()
        command = decode_input(PlanningRequest.from_payload, await request.json())
        return self.planning.enqueue(command, self.connections.snapshots())

    @operator_fallback("Invalid planning identity")
    async def read_planning(self, request: Request) -> object:
        """Return the state of an exact planning request."""
        self.require_planning_capability()
        result = self.planning.read(decode_input(UUID, request.params["planning_id"]))
        if result is None:
            raise HTTPError(404, "Unknown planning request")
        return result

    @operator_fallback("Revision unavailable for this workflow")
    async def read_revision(self, request: Request) -> object:
        """Return the current effective plan revision."""
        return self.replanning.read(decode_input(UUID, request.params["workflow_id"]))

    @operator_fallback("Invalid revision identity")
    async def read_revision_history(self, request: Request) -> object:
        """Return an exact historical revision."""
        result = self.replanning.history(
            decode_input(UUID, request.params["workflow_id"]),
            decode_input(int, request.params["revision"]),
        )
        if result is None:
            raise HTTPError(404, "Unknown plan revision")
        return result

    @operator_fallback("Revision control blocked")
    async def control_revision(self, request: Request) -> object:
        """Apply a bounded plan dispatch-control command."""
        return self.replanning.control(
            decode_input(UUID, request.params["workflow_id"]),
            decode_input(RevisionControl.from_payload, await request.json()),
        )

    @operator_fallback("Revision blocked by stale boundary or invalid graph")
    async def apply_revision(self, request: Request) -> object:
        """Apply an authorized revision against the current boundary."""
        return self.replanning.apply(
            decode_input(UUID, request.params["workflow_id"]),
            decode_input(RevisionRequest.from_payload, await request.json()),
        )

    @operator_fallback("Invalid execution plan or capacity exceeded")
    async def submit_plan(self, request: Request) -> object:
        """Authorize a composed plan and its model selections."""
        if not self.catalog:
            raise HTTPError(403, "Adaptive composition is not enabled")
        data = input_record(await request.json())
        workspace, selection = self.authorized_selection(data)
        team = decode_input(SuperTeam.from_payload, data)
        choices = {agent.resolve_selection(selection) for agent in team.composition.agents}
        for choice in choices - {selection, None}:
            self.model_catalog.authorize(choice)
        return self.provisioning.enqueue_plan(team, workspace, selection)

    @operator_guard
    async def read_plan(self, request: Request) -> object:
        """Return the authorized plan snapshot."""
        result = self.provisioning.read_plan(request.params["workflow_id"])
        if result is None:
            raise HTTPError(404, "Unknown execution plan")
        return result

    @operator_fallback("Invalid team workflow")
    async def teams(self, request: Request) -> object:
        """Submit a workflow using configured role threads."""
        data = input_record(await request.json())
        if {"selection", "model", "provider", "modelProvider"} & data.keys():
            raise InputError("Configured roles use their existing runtime configuration")
        manifest = decode_input(WorkflowManifest.from_payload, data)
        if self.provisioning.get(str(manifest.id)):
            raise InputError("Workflow ID already used for dynamic provisioning")
        return {"jobs": submit_team(self.jobs, self.cfg.role_threads, manifest)}

    @operator_fallback("Invalid workflow")
    async def workflow_report(self, request: Request) -> object:
        """Return the current workflow report projection."""
        result = self.reports.read(decode_input(UUID, request.params["workflow_id"]))
        if result is None:
            raise HTTPError(404, "Unknown workflow")
        return result

    @operator_fallback("Summary blocked by source acceptance or target authority")
    async def queue_summary(self, request: Request) -> object:
        """Enqueue an acceptance-gated workflow synthesis."""
        data = await request.json()
        if (
            not isinstance(data, dict)
            or set(data) != {"session"}
            or not isinstance(data["session"], str)
        ):
            raise InputError()
        return self.reports.enqueue(
            decode_input(UUID, request.params["workflow_id"]), data["session"]
        )

    @operator_fallback(("Invalid review", "Review conflicts with current job state"))
    async def review(self, request: Request) -> object:
        """Record an explicit operator decision and evidence."""
        data = await request.json()
        match data:
            case {"decision": str(decision), "evidence": str(evidence)}:
                state = decode_input(JobState, decision)
            case _:
                raise InputError("Invalid job review")
        return self.jobs.review(request.params["job_id"], state, evidence)

    async def stop(self, request: Request) -> object:
        """Resolve an authenticated native Stop signal."""
        self.require_hook_token(request)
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
        outcome = await resolve_stop(
            self.interactions,
            self.provisioning,
            self.ledger,
            signal,
            event,
            write_enabled=self.cfg.enable_write,
            managed_threads=self.cfg.managed_threads,
            requested_wait=requested_wait,
            max_wait=self.cfg.stop_wait_seconds,
            has_caller_timestamp=isinstance(data.get("at"), str),
        )
        if outcome.stream_seconds:
            # @AI: Bee owns the ASGI receive channel and cancels the producer
            # on peer disconnect. Do not wait inside the ordinary HTTP handler.
            return StreamingResponse(
                self.stop_stream(signal, event, outcome.stream_seconds),
                content_type=b"application/json",
                watch_disconnect=True,
            )
        if outcome.reply is None:
            return {}
        return project(outcome.reply)

    async def stop_stream(
        self,
        signal: StopSignal,
        event: Event,
        seconds: int,
    ) -> AsyncIterator[bytes]:
        """Emit one native JSON decision under Bee's disconnect-aware response lifecycle."""
        reply = await self.interactions.wait(signal, seconds, observation=event)
        yield encode(reply).encode("utf-8")

    @operator_guard
    async def push_info(self, request: Request) -> object:
        """Expose only the derived public VAPID key to authorized operators."""
        if self.push is None:
            raise HTTPError(403, "Web Push disabled")
        return {"public_key": self.push.public_key}

    @operator_fallback(("Invalid push subscription", "Push subscription capacity exceeded"))
    async def push_subscribe(self, request: Request) -> object:
        """Register a validated browser subscription."""
        if self.push is None:
            raise HTTPError(403, "Web Push disabled")
        subscription = decode_input(PushSubscription.from_payload, await request.json())
        self.subscriptions.register(subscription)
        return {"status": "registered"}

    @operator_fallback("Invalid push endpoint")
    async def push_unsubscribe(self, request: Request) -> object:
        """Revoke one subscription without returning any subscription credentials."""
        endpoint = decode_input(unsubscribe_endpoint, await request.json())
        self.subscriptions.remove(endpoint)
        return {"status": "removed"}

    @operator_guard
    async def pending_interactions(self, request: Request) -> object:
        """Return authoritative live windows, not historical event replays."""
        return {"interactions": project(self.interactions.pending())}

    @operator_fallback(
        ("Invalid interaction decision", "Interaction is no longer active or already decided")
    )
    async def decide_interaction(self, request: Request) -> object:
        """Allow an authenticated operator to resolve one exact live window."""
        command = decode_input(InteractionDecision.from_payload, await request.json())
        self.interactions.decide(command)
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
            batch = self.ledger.read(after)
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
            self.store.events,
            self.jobs,
            self.connections,
            self.approvals if self.cfg.enable_approvals else None,
            self.evidence,
            state=self.supervision,
            on_completed=self.interactions.schedule_app_server,
        )

    async def dynamic_team_service(self, ctx: ServiceContext, status: TaskStatus[None]) -> None:
        """Supervise allocation through the shared job ledger."""
        await provision_teams(
            ctx,
            status,
            self.cfg,
            self.store.events,
            self.jobs,
            self.connections,
            self.evidence,
            self.provisioning,
            self.store.orphans,
            approvals=self.approvals if self.cfg.enable_approvals else None,
            on_completed=self.interactions.schedule_app_server,
        )

    async def notification_service(self, ctx: ServiceContext, status: TaskStatus[None]) -> None:
        """Deliver best-effort Web Push under the existing Bee-ASGI lifecycle."""
        if self.push is None:
            raise RuntimeError("Web Push service requires a sender")
        notifications = Notifications(
            self.store.events,
            self.subscriptions,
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

    async def slack_service(self, ctx: ServiceContext, status: TaskStatus[None]) -> None:
        """Run the Slack socket + trigger tick under the Bee-ASGI lifecycle.

        The socket loop reconnects transport loss itself; the tick projects
        interaction windows and retires stale posts. Either failing must not
        take down the control plane, so tick failures are isolated like
        Web Push and the socket task is only cancelled at shutdown.
        """
        if self.slack is None or self.slack_client is None:
            raise RuntimeError("Slack service requires an enabled Slack channel")
        status.started(None)
        socket = asyncio.create_task(self.slack_client.run(self.slack.handle_payload))
        try:
            while not ctx.stopping:
                try:
                    await self.slack.tick()
                except Exception as exc:
                    log.warning("slack.tick_failed error=%s", type(exc).__name__)
                await ctx.wait_or_stop(0.5)
        finally:
            socket.cancel()
            await asyncio.gather(socket, return_exceptions=True)

    async def outbox_service(self, ctx: ServiceContext, status: TaskStatus[None]) -> None:
        """Drain the explicitly shared local observation directory."""
        status.started(None)
        path = outbox_path()
        while not ctx.stopping:
            try:
                await drain_outbox_async(path, self.store.events, self.cfg.capture_text)
            except Exception as exc:
                log.warning("outbox.drain_failed error=%s", type(exc).__name__)
            await ctx.wait_or_stop(2)

    async def scheduler(self, ctx: ServiceContext, status: TaskStatus[None]) -> None:
        """Drive configured schedules through the existing ledger."""
        await schedule_service(ctx, status, self.jobs, self.schedules)

    async def retention_service(self, ctx: ServiceContext, status: TaskStatus[None]) -> None:
        """Prune terminal ledger rows past the retention window, hourly."""
        status.started(None)
        while not ctx.stopping:
            await ctx.wait_or_stop(3600)
            if ctx.stopping:
                break
            try:
                prune_ledger(self.store, self.cfg.retention_days)
            except Exception as exc:
                log.warning("retention.tick_failed error=%s", type(exc).__name__)


def create_app(config: Config | None = None) -> AsyncApp:
    """Register explicit bound handlers on a fresh Bee-ASGI application."""
    cfg = (config or Config.load()).validated()
    controller = BuddyController(cfg)
    app = AsyncApp(max_body_bytes=128_000)
    app.resource("events")(controller.events_resource)
    register(app.get("/health"), controller.health, Auth.PUBLIC)
    register(app.post("/api/v1/hooks"), controller.hook, Auth.HOOK_TOKEN)
    register(app.get("/api/v1/capabilities"), controller.product_capabilities, Auth.OPERATOR)
    register(app.post("/api/v1/models/discover"), controller.models, Auth.OPERATOR)
    register(app.get("/api/v1/threads"), controller.threads, Auth.OPERATOR)
    register(app.get("/api/v1/sessions"), controller.managed_sessions, Auth.OPERATOR)
    register(
        app.get("/api/v1/sessions/{session_id}/history"),
        controller.conversation_history,
        Auth.OPERATOR,
    )
    register(app.post("/api/v1/sessions"), controller.create_session, Auth.OPERATOR)
    register(
        app.post("/api/v1/sessions/{session_id}/lifecycle"),
        controller.session_lifecycle,
        Auth.OPERATOR,
    )
    register(
        app.post("/api/v1/sessions/{session_id}/prune/preview"),
        controller.prune_preview,
        Auth.OPERATOR,
    )
    register(
        app.post("/api/v1/sessions/{session_id}/prune"),
        controller.prune_execute,
        Auth.OPERATOR,
    )
    register(app.post("/api/v1/turns/control"), controller.turn_control, Auth.OPERATOR)
    register(app.post("/api/v1/turns/evidence"), controller.turn_evidence, Auth.OPERATOR)
    register(app.get("/api/v1/approvals"), controller.approval_list, Auth.OPERATOR)
    register(app.post("/api/v1/approvals/decide"), controller.approval_decide, Auth.OPERATOR)
    register(app.get("/api/v1/jobs"), controller.list_jobs, Auth.OPERATOR)
    register(app.post("/api/v1/jobs"), controller.enqueue, Auth.OPERATOR)
    register(app.get("/api/v1/facts"), controller.facts, Auth.OPERATOR)
    register(app.post("/api/v1/facts/{provider}"), controller.fact, Auth.OPERATOR)
    register(app.get("/api/v1/teams/dynamic"), controller.dynamic_teams, Auth.OPERATOR)
    register(app.post("/api/v1/teams/dynamic"), controller.dynamic_team, Auth.OPERATOR)
    register(app.get("/api/v1/profiles"), controller.list_profiles, Auth.OPERATOR)
    register(app.get("/api/v1/profiles/{profile_id}"), controller.read_profile, Auth.OPERATOR)
    register(
        app.get("/api/v1/profiles/{profile_id}/revisions/{revision}"),
        controller.read_profile_revision,
        Auth.OPERATOR,
    )
    register(app.post("/api/v1/profiles"), controller.save_profile, Auth.OPERATOR)
    register(app.get("/api/v1/planning"), controller.list_planning, Auth.OPERATOR)
    register(app.post("/api/v1/planning"), controller.start_planning, Auth.OPERATOR)
    register(app.get("/api/v1/planning/{planning_id}"), controller.read_planning, Auth.OPERATOR)
    register(
        app.get("/api/v1/plans/{workflow_id}/revision"), controller.read_revision, Auth.OPERATOR
    )
    register(
        app.get("/api/v1/plans/{workflow_id}/revisions/{revision}"),
        controller.read_revision_history,
        Auth.OPERATOR,
    )
    register(
        app.post("/api/v1/plans/{workflow_id}/revision/control"),
        controller.control_revision,
        Auth.OPERATOR,
    )
    register(
        app.post("/api/v1/plans/{workflow_id}/revision"), controller.apply_revision, Auth.OPERATOR
    )
    register(app.post("/api/v1/plans"), controller.submit_plan, Auth.OPERATOR)
    register(app.get("/api/v1/plans/{workflow_id}"), controller.read_plan, Auth.OPERATOR)
    register(app.post("/api/v1/teams"), controller.teams, Auth.OPERATOR)
    register(
        app.get("/api/v1/workflows/{workflow_id}/report"), controller.workflow_report, Auth.OPERATOR
    )
    register(
        app.post("/api/v1/workflows/{workflow_id}/summary"), controller.queue_summary, Auth.OPERATOR
    )
    register(app.post("/api/v1/jobs/{job_id}/review"), controller.review, Auth.OPERATOR)
    register(app.post("/api/v1/stop"), controller.stop, Auth.HOOK_TOKEN)
    register(app.get("/api/v1/notifications/key"), controller.push_info, Auth.OPERATOR)
    register(app.post("/api/v1/notifications/subscribe"), controller.push_subscribe, Auth.OPERATOR)
    register(
        app.post("/api/v1/notifications/unsubscribe"), controller.push_unsubscribe, Auth.OPERATOR
    )
    register(app.get("/api/v1/stop/interactions"), controller.pending_interactions, Auth.OPERATOR)
    register(app.post("/api/v1/stop/decide"), controller.decide_interaction, Auth.OPERATOR)
    register(app.websocket("/ws/v1/events"), controller.stream, Auth.READ)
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
    if cfg.slack.enabled:
        app.service("slack", depends_on=("events",))(controller.slack_service)
    if cfg.drain_outbox:
        app.service("hook-outbox", depends_on=("events",))(controller.outbox_service)
    if controller.schedules:
        app.service("scheduler", depends_on=("events",))(controller.scheduler)
    if cfg.retention_days:
        app.service("retention", depends_on=("events",))(controller.retention_service)
    return app
