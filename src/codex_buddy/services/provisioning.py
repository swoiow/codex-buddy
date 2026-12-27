"""Dynamic workflow preparation and allocation policy."""

from collections.abc import Collection, Mapping
from dataclasses import replace
from functools import partial

from codex_buddy.domain.binding import BindingOwner, ExecutionMode, OwnerKind, RuntimeBinding
from codex_buddy.domain.composition import ModelChoice, SuperTeam
from codex_buddy.domain.errors import (
    DomainError,
    InputError,
    PolicyAuthorityError,
    ProvisioningConflict,
    RevisionConflict,
    SessionConflict,
    WorkspaceError,
)
from codex_buddy.domain.jobs import JobRequest, JobTransport
from codex_buddy.domain.models import ModelSelection
from codex_buddy.domain.sessions import SessionCreateRequest
from codex_buddy.domain.team import WorkflowManifest, compile_team
from codex_buddy.domain.workflows import (
    MAX_DYNAMIC_STEPS,
    MAX_PENDING_THREADS,
    ProvisionRecord,
    ThreadAllocator,
    WorkflowRecord,
)
from codex_buddy.domain.workspaces import WorkspaceCatalog, canonical_root
from codex_buddy.runtime.errors import (
    RuntimeProtocolError,
    RuntimeRejected,
    RuntimeTransportError,
)
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.sessions import ManagedSessions
from codex_buddy.services.team import submit_team
from codex_buddy.storage.database import Database
from codex_buddy.wire import project


class ThreadProvisioning:
    """Authorize and coordinate thread allocation without accessing raw SQL."""

    def __init__(
        self,
        store: Database,
        jobs: Jobs,
        reserved_threads: Collection[str] = (),
        catalog: WorkspaceCatalog | None = None,
        runtime_url: str = "",
        providers: Collection[str] = (),
        sessions: ManagedSessions | None = None,
    ) -> None:
        """Bind shared persistence and explicit deployment authority.

        The composition root constructs ManagedSessions once and injects the
        shared instance; standalone construction (tests) lets provisioning
        own its sessions service instead. Either way callers go through the
        facade methods below, never through ``provisioning.sessions``.
        """
        self.repository = store.workflows
        self.revisions = store.revisions
        self.transaction = store.transaction
        self.jobs = jobs
        self.providers = providers
        self.runtime_url = runtime_url
        self.reserved_threads = frozenset(reserved_threads)
        self.workspace_ids = {item.path: key for key, item in (catalog or {}).items()}
        self.sessions = sessions or ManagedSessions(store, catalog or {}, runtime_url, providers)
        if any(self.owns(thread_id) for thread_id in self.reserved_threads):
            raise ProvisioningConflict("Static and provisioned thread ownership overlap")

    def load_effective_team(
        self,
        workflow: str,
        original: SuperTeam | None,
    ) -> tuple[SuperTeam | None, int]:
        """Restore the latest authorized domain snapshot without mutating history."""
        return self.revisions.latest_team(workflow, original)

    def held(self, workflow: str) -> bool:
        """Report the durable claim gate for a workflow."""
        return self.jobs.workflow_held(workflow)

    def workflow_record(self, workflow: str) -> WorkflowRecord | None:
        """Return the durable workflow row for revision checks."""
        return self.repository.get(workflow)

    def allocations(self, workflow: str) -> tuple[ProvisionRecord, ...]:
        """Return the durable thread allocations for one workflow."""
        return self.repository.allocations(workflow)

    def workspace_roots(self) -> tuple[str, ...]:
        """Return the authorized workspace roots supervision may allocate in."""
        return tuple(self.workspace_ids)

    def is_reserved(self, thread_id: str) -> bool:
        """Report whether a thread is statically configured, not provisioned."""
        return thread_id in self.reserved_threads

    def active_sessions(self, allowed_roots: Collection[str]) -> dict[str, str]:
        """Return ready reusable sessions under the allowed roots."""
        return self.sessions.active(allowed_roots)

    def authorize_revision(self, row: WorkflowRecord, team: SuperTeam) -> None:
        """Require the persisted plan's workspace and runtime authority to hold."""
        root = row.workspace
        if (
            row.runtime_url != self.runtime_url
            or self.workspace_ids.get(root) != team.workspace_id
            or canonical_root(root) != root
        ):
            raise RevisionConflict("Workspace authority changed")
        team.composition.allocation_selections(row.selection, providers=self.providers)

    def require_turn_control_eligible(self, thread_id: str) -> None:
        """Reject steering a managed session that is not currently eligible."""
        if self.sessions.owns(thread_id) and not self.sessions.eligible(thread_id):
            raise InputError("Session is not available")

    def enqueue_standalone(
        self,
        command: JobRequest,
        *,
        workflow_declared: bool,
        managed_threads: Collection[str],
        role_threads: Mapping[str, str],
    ) -> dict[str, object]:
        """Route one standalone job to its authorized target or reject it.

        App-server jobs may target a configured thread (subject to its role
        binding) or an eligible managed session; hook jobs may target neither
        a configured nor a provisioned thread. Workflow jobs belong to the
        team endpoint, never to this route.
        """
        if command.workflow is not None or workflow_declared:
            raise InputError("Use the team endpoint")
        if command.transport is JobTransport.APP_SERVER:
            if command.session in managed_threads:
                role_thread = role_threads.get(command.role)
                if role_thread and command.session != role_thread:
                    raise InputError("Role binding changed")
                inherited: ModelSelection | ModelChoice = ModelChoice.NATIVE_DEFAULT
            elif self.sessions.eligible(command.session):
                inherited = (
                    self.sessions.selection_for_thread(command.session)
                    or ModelChoice.NATIVE_DEFAULT
                )
            else:
                raise InputError("Session not available")
            if command.selection is ModelChoice.INHERIT:
                # Resolve now, not at dispatch: the ledger records the
                # model and effort this turn actually runs under, even
                # if the session default changes before it is claimed.
                command = replace(command, selection=inherited)
        elif command.session in managed_threads or self.owns(command.session):
            raise InputError("Hook cannot target a managed thread")
        return self.jobs.enqueue(command)

    def get(self, workflow: str) -> dict[str, object] | None:
        """Project preparation state without leaking prompts or runtime paths."""
        row = self.repository.get(workflow)
        if row is None:
            return None
        result = {
            "id": str(row.id),
            "state": row.state,
            "created": row.created,
            "updated": row.updated,
            "workspace_id": self.workspace_ids.get(row.workspace),
            "runtime_available": row.runtime_url == self.runtime_url,
            "selection": project(row.selection) if row.selection is not None else {},
            "execution_mode": row.execution_mode.value,
        }
        team, revision = self.load_effective_team(workflow, row.plan)
        if team is not None:
            result.update(plan_revision=revision, held=self.held(workflow))
        threads = project(self.repository.allocations(workflow))
        for thread in threads:
            if not result["runtime_available"] and not thread["recovery_error"]:
                thread["recovery_error"] = (
                    "runtime_unverified" if row.runtime_url is None else "runtime_changed"
                )
            if team is not None:
                composition = team.composition
                owner = thread["step"]
                selected = composition.agent(owner).resolve_selection(row.selection)
                thread.update(
                    agent_id=owner,
                    role_name=composition.role_for(owner).name,
                    assignments=[item.id for item in composition.assignments_for(owner)],
                    selection=project(selected) if selected is not None else {},
                )
        result["threads"] = threads
        return result

    def list(self) -> list[dict[str, object]]:
        """Return a bounded list of dynamic workflows."""
        return [self.get(key) for key in self.repository.recent_ids()]

    def owns(self, thread_id: str) -> bool:
        """Identify owned threads, including inactive workflows."""
        return self.sessions.owns(thread_id) or (
            isinstance(thread_id, str) and self.repository.owns(thread_id)
        )

    def active_threads(self, workspace: str | None = None) -> list[str]:
        """Find submitted allocations requiring a supervisor."""
        return self.repository.active_threads(workspace)

    def preparing_threads(self, allowed_roots: Collection[str]) -> set[str]:
        """Keep fresh threads attached until the jobs are atomically submitted."""
        return {
            row.thread_id
            for row in self.repository.preparing_threads()
            if row.workspace in allowed_roots and row.runtime_url == self.runtime_url
        }

    def capacity_used(self) -> int:
        """Count workflow and reusable allocations against the one shared capacity."""
        return (
            self.repository.preparing_count()
            + len(self.active_threads())
            + self.sessions.capacity()
        )

    def enqueue_session(self, request: SessionCreateRequest) -> dict[str, object]:
        """Reserve a reusable thread inside the same provisioning capacity."""
        return self.sessions.enqueue(
            request, capacity_available=self.capacity_used() < MAX_PENDING_THREADS
        )

    async def allocate(
        self,
        workspace: str,
        selection: ModelSelection | None,
        *,
        create: ThreadAllocator,
    ) -> str:
        """Validate the exact native identity returned by the authorized allocator."""
        thread_id = await create(workspace, selection)
        if (
            not isinstance(thread_id, str)
            or not 0 < len(thread_id) <= 256
            or thread_id in self.reserved_threads
            or self.owns(thread_id)
        ):
            raise SessionConflict("Invalid or duplicate provisioned thread")
        return thread_id

    def enqueue_plan(
        self,
        team: SuperTeam,
        workspace: str,
        selection: ModelSelection | None = None,
    ) -> dict[str, object]:
        """Persist a validated team and execution projection together."""
        return self._enqueue_prepared(compile_team(team), workspace, selection, team=team)

    def enqueue(
        self,
        manifest: WorkflowManifest,
        workspace: str,
        selection: ModelSelection | None = None,
    ) -> dict[str, object]:
        """Persist an explicit workflow with independent per-step threads."""
        if len(manifest.steps) > MAX_DYNAMIC_STEPS:
            raise ProvisioningConflict("Dynamic workflow exceeds step capacity")
        return self._enqueue_prepared(manifest, workspace, selection, team=None)

    def _enqueue_prepared(
        self,
        manifest: WorkflowManifest,
        workspace: str,
        selection: ModelSelection | None,
        *,
        team: SuperTeam | None,
    ) -> dict[str, object]:
        workflow = str(manifest.id)
        if team is not None:
            if self.workspace_ids and self.workspace_ids.get(workspace) != team.workspace_id:
                raise ProvisioningConflict("Plan workspace binding changed")
            team.composition.allocation_selections(selection, providers=self.providers)
            owners = list(dict.fromkeys(team.composition.allocation_map().values()))
        else:
            if selection is not None:
                selection.authorize(self.providers)
            owners = [step.id for step in manifest.steps]
        with self.transaction():
            existing = self.repository.get(workflow)
            if existing is not None:
                if (
                    existing.manifest,
                    existing.workspace,
                    existing.selection,
                    existing.plan,
                    existing.runtime_url,
                ) != (manifest, workspace, selection, team, self.runtime_url):
                    raise ProvisioningConflict("Dynamic workflow idempotency conflict")
                return self.get(workflow)
            if self.jobs.workflow_count(manifest.id):
                raise ProvisioningConflict("Workflow ID already used by a submitted team")
            if self.capacity_used() + len(owners) > MAX_PENDING_THREADS:
                raise ProvisioningConflict("Dynamic thread capacity exceeded")
            self.repository.insert(manifest, workspace, selection, team, self.runtime_url, owners)
        return self.get(workflow)

    def read_plan(self, workflow: str) -> dict[str, object] | None:
        """Read the immutable authorized plan without exposing local roots."""
        row = self.repository.get(workflow)
        if row is None or row.plan is None:
            return None
        return {
            "plan": project(row.plan),
            "selection": project(row.selection) if row.selection is not None else {},
        }

    async def advance(
        self,
        allowed_roots: Collection[str],
        create: ThreadAllocator,
        *,
        create_native: ThreadAllocator | None = None,
    ) -> None:
        """Advance reusable or workflow preparation with durable uncertainty on failure."""
        if await self.sessions.advance(allowed_roots, partial(self.allocate, create=create)):
            return
        row = self.repository.next_queued()
        if row is None:
            return
        workflow, workspace = str(row.id), row.workspace
        team, mode, manifest, shared = row.plan, row.execution_mode, row.manifest, row.selection
        try:
            if manifest.id != row.id:
                raise ProvisioningConflict("Stored manifest identity mismatch")
            if team is not None:
                bindings = team.composition.allocation_selections(shared, providers=self.providers)
            else:
                if shared is not None:
                    shared.authorize(self.providers)
                bindings = {}
            allowed = (
                row.runtime_url == self.runtime_url
                and workspace in allowed_roots
                and canonical_root(workspace) == workspace
            )
        except (ProvisioningConflict, PolicyAuthorityError, WorkspaceError):
            allowed = False
        if not allowed:
            with self.transaction():
                self.repository.state(workflow, "uncertain", expected="queued")
            return
        allocations = self.repository.allocations(workflow)
        queued = {item.step for item in allocations if item.state == "queued"}
        mapping = (
            team.composition.allocation_map()
            if team is not None
            else {item.id: item.id for item in manifest.steps}
        )
        step = next((owner for owner in mapping.values() if owner in queued), None)
        if step is not None:
            with self.transaction():
                self.repository.allocation_state(workflow, step, "creating")
            try:
                allocator = create_native if mode is ExecutionMode.NATIVE else create
                if allocator is None:
                    raise ProvisioningConflict("Native allocation is not configured")
                selected = bindings.get(step, shared)
                thread_id = await self.allocate(workspace, selected, create=allocator)
                with self.transaction():
                    self.repository.bind(workflow, step, thread_id)
            except (
                RuntimeTransportError,
                RuntimeRejected,
                RuntimeProtocolError,
                SessionConflict,
                ProvisioningConflict,
            ):
                self._mark_uncertain(workflow, step)
            except BaseException:
                self._mark_uncertain(workflow, step)
                raise
            return
        assignments = {
            item.step: item.thread_id
            for item in allocations
            if item.state == "ready" and item.thread_id is not None
        }
        try:
            with self.transaction():
                if any(owner not in assignments for owner in mapping.values()):
                    raise ProvisioningConflict("Missing ready allocation")
                self.jobs.authorize_failure_policy(
                    workflow, team.failure_policy if team is not None else None
                )
                submit_team(
                    self.jobs,
                    (),
                    manifest,
                    step_threads={key: assignments[owner] for key, owner in mapping.items()},
                    commit=False,
                    assignments=(team.composition.assignment_metadata() if team else None),
                )
                self.repository.state(workflow, "submitted", expected="queued")
        except DomainError:
            with self.transaction():
                self.repository.state(workflow, "failed", expected="queued")

    def _mark_uncertain(self, workflow: str, step: str) -> None:
        with self.transaction():
            self.repository.allocation_state(workflow, step, "uncertain")
            self.repository.state(workflow, "uncertain", expected="queued")

    def mark_recovery_blocked(self, thread: str, reason: str) -> None:
        """Persist recovery failure without changing job history."""
        if self.sessions.owns(thread):
            self.sessions.mark_recovery_blocked(thread, reason)
        else:
            with self.transaction():
                self.repository.block(thread, reason)

    def binding_for_thread(self, thread: str) -> RuntimeBinding:
        """Resolve a typed native binding from its existing durable ownership."""
        session = self.sessions.binding_for_thread(thread)
        if session is not None:
            return session
        binding = self.repository.binding(thread)
        if binding is None:
            raise ProvisioningConflict("Runtime binding unavailable")
        row, allocation = binding
        if row.runtime_url != self.runtime_url or allocation.recovery_error:
            raise ProvisioningConflict("Runtime binding unavailable")
        selection = row.selection
        owner_id, owner_kind = allocation.step, OwnerKind.LEGACY_STAGE
        if row.plan is not None:
            team = row.plan
            if self.workspace_ids.get(row.workspace) != team.workspace_id:
                raise ProvisioningConflict("Plan workspace binding changed")
            owner_kind = OwnerKind.AGENT
            selection = team.composition.agent(owner_id).resolve_selection(selection)
        if selection is not None:
            selection.authorize(self.providers)
        return RuntimeBinding(
            BindingOwner(owner_kind, owner_id, str(row.id)),
            thread,
            row.runtime_url,
            self.workspace_ids.get(row.workspace),
            row.workspace,
            row.execution_mode,
            selection,
        )
