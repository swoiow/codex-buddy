"""Persist dynamic team thread allocation; execution stays in Jobs and Team."""

import asyncio
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, replace
from functools import partial
from sqlite3 import Row
from uuid import UUID

from cells import json

from .approval import ApprovalBroker
from .binding import BindingOwner, ExecutionMode, OwnerKind, RuntimeBinding
from .composition import SuperTeam
from .config import Config
from .errors import (
    ProvisioningConflict,
    RuntimeProtocolError,
    RuntimeRejected,
    RuntimeTransportError,
    SessionConflict,
)
from .evidence import TurnEvidence
from .jobs import Jobs, utcnow
from .models import ModelSelection
from .revision_store import RevisionRepository
from .rpc import RpcConnection, ThreadRuntime, create_workspace_thread, supervise_connection
from .sessions import ManagedSessions, SessionCreateRequest
from .store import Store
from .team import WorkflowManifest, compile_team, submit_team
from .turns import ThreadConnections
from .wire import encode, project
from .workspaces import WorkspaceCatalog, canonical_root


MAX_DYNAMIC_STEPS = 8
MAX_PENDING_THREADS = 16


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkflowRecord:
    """Restored workflow authorization and preparation state."""

    id: UUID
    manifest: WorkflowManifest
    workspace: str
    state: str
    created: str
    updated: str
    selection: ModelSelection | None
    plan: SuperTeam | None
    execution_mode: ExecutionMode
    runtime_url: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ProvisionRecord:
    """One persisted native thread allocation."""

    step: str
    state: str
    thread_id: str | None
    recovery_error: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class PreparingThread:
    """Read-only preparation ownership projection."""

    thread_id: str
    workspace: str
    runtime_url: str | None


class WorkflowRepository:
    """Own workflow and allocation SQL, including cross-domain read projections."""

    def __init__(self, store: Store) -> None:
        """Initialize and recover preparation storage."""
        self.db = store.db
        with self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS dynamic_workflows (
                    id TEXT PRIMARY KEY, manifest TEXT NOT NULL, workspace TEXT NOT NULL,
                    state TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS thread_provisions (
                    workflow TEXT NOT NULL, step TEXT NOT NULL, state TEXT NOT NULL,
                    thread_id TEXT UNIQUE, PRIMARY KEY(workflow,step)
                );
            """)
            if not any(
                row[1] == "selection"
                for row in self.db.execute("PRAGMA table_info(dynamic_workflows)")
            ):
                self.db.execute(
                    "ALTER TABLE dynamic_workflows ADD COLUMN selection TEXT NOT NULL DEFAULT '{}'"
                )
            if not any(
                row[1] == "plan" for row in self.db.execute("PRAGMA table_info(dynamic_workflows)")
            ):
                self.db.execute("ALTER TABLE dynamic_workflows ADD COLUMN plan TEXT")
            if not any(
                row[1] == "execution_mode"
                for row in self.db.execute("PRAGMA table_info(dynamic_workflows)")
            ):
                self.db.execute(
                    "ALTER TABLE dynamic_workflows ADD COLUMN execution_mode "
                    "TEXT NOT NULL DEFAULT 'read-only'"
                )
            # Existing rows have unknown runtime provenance; do not invent it on migration.
            if not any(
                row[1] == "runtime_url"
                for row in self.db.execute("PRAGMA table_info(dynamic_workflows)")
            ):
                self.db.execute("ALTER TABLE dynamic_workflows ADD COLUMN runtime_url TEXT")
            if not any(
                row[1] == "recovery_error"
                for row in self.db.execute("PRAGMA table_info(thread_provisions)")
            ):
                self.db.execute("ALTER TABLE thread_provisions ADD COLUMN recovery_error TEXT")
            self.db.execute(
                "UPDATE dynamic_workflows SET state='uncertain',updated=? WHERE id IN "
                "(SELECT workflow FROM thread_provisions WHERE state='creating')",
                (utcnow(),),
            )
            self.db.execute("UPDATE thread_provisions SET state='uncertain' WHERE state='creating'")

    @staticmethod
    def restore(row: Row) -> WorkflowRecord:
        """Restore authorization objects at the persistence boundary."""
        return WorkflowRecord(
            id=UUID(row["id"]),
            manifest=WorkflowManifest.from_payload(json.loads(row["manifest"])),
            workspace=row["workspace"],
            state=row["state"],
            created=row["created"],
            updated=row["updated"],
            selection=ModelSelection.from_payload(json.loads(row["selection"])),
            plan=SuperTeam.from_payload(json.loads(row["plan"])) if row["plan"] else None,
            execution_mode=ExecutionMode(row["execution_mode"]),
            runtime_url=row["runtime_url"],
        )

    def get(self, key: str) -> WorkflowRecord | None:
        """Restore an exact workflow by its external key."""
        row = self.db.execute("SELECT * FROM dynamic_workflows WHERE id=?", (key,)).fetchone()
        return self.restore(row) if row is not None else None

    def next_queued(self) -> WorkflowRecord | None:
        """Restore the next queued allocation authorization."""
        row = self.db.execute(
            "SELECT * FROM dynamic_workflows WHERE state='queued' ORDER BY created LIMIT 1"
        ).fetchone()
        return self.restore(row) if row is not None else None

    def recent_ids(self) -> tuple[str, ...]:
        """Read the bounded workflow projection identities."""
        return tuple(
            row["id"]
            for row in self.db.execute(
                "SELECT id FROM dynamic_workflows ORDER BY created DESC LIMIT 50"
            )
        )

    def allocations(self, key: str) -> tuple[ProvisionRecord, ...]:
        """Restore all native allocation records of one workflow."""
        return tuple(
            ProvisionRecord(**dict(row))
            for row in self.db.execute(
                "SELECT step,state,thread_id,recovery_error FROM thread_provisions "
                "WHERE workflow=?",
                (key,),
            )
        )

    def owns(self, thread: str) -> bool:
        """Read persistent thread ownership regardless of workflow state."""
        return (
            self.db.execute(
                "SELECT 1 FROM thread_provisions WHERE thread_id=?", (thread,)
            ).fetchone()
            is not None
        )

    def active_threads(self, workspace: str | None) -> list[str]:
        """Read the active workflow dispatch/evidence projection without changing other domains."""
        return [
            row["thread_id"]
            for row in self.db.execute(
                """
            SELECT DISTINCT p.thread_id FROM thread_provisions p
            JOIN dynamic_workflows w ON w.id=p.workflow
            JOIN jobs j ON j.workflow=w.id AND j.session=p.thread_id
            WHERE w.state='submitted' AND p.state='ready'
            AND (? IS NULL OR w.workspace=?)
            AND (
                j.state NOT IN ('accepted','failed','cancelled')
                OR EXISTS (
                    SELECT 1 FROM turn_evidence e WHERE e.thread_id=p.thread_id
                    AND e.state='queued'
                )
            )
        """,
                (workspace, workspace),
            )
        ]

    def preparing_threads(self) -> tuple[PreparingThread, ...]:
        """Restore ready-but-not-submitted allocation bindings."""
        return tuple(
            PreparingThread(**dict(row))
            for row in self.db.execute(
                "SELECT p.thread_id,w.workspace,w.runtime_url FROM thread_provisions p "
                "JOIN dynamic_workflows w ON w.id=p.workflow "
                "WHERE w.state='queued' AND p.state='ready'"
            )
        )

    def preparing_count(self) -> int:
        """Count allocated/reserved records awaiting workflow submission."""
        return self.db.execute("""
            SELECT COUNT(*) FROM thread_provisions p
            JOIN dynamic_workflows w ON w.id=p.workflow
            WHERE w.state IN ('queued','uncertain')
        """).fetchone()[0]

    def insert(
        self,
        manifest: WorkflowManifest,
        workspace: str,
        selection: ModelSelection | None,
        team: SuperTeam | None,
        runtime_url: str,
        owners: list[str],
    ) -> None:
        """Persist the already-authorized immutable plan and allocation reservations."""
        key = str(manifest.id)
        now = utcnow()
        self.db.execute(
            "INSERT INTO dynamic_workflows "
            "(id,manifest,workspace,state,created,updated,selection,plan,"
            "execution_mode,runtime_url) VALUES(?,?,?,'queued',?,?,?,?,?,?)",
            (
                key,
                encode(manifest),
                workspace,
                now,
                now,
                encode(selection if selection is not None else {}),
                encode(team) if team is not None else None,
                (ExecutionMode.NATIVE if team is not None else ExecutionMode.READ_ONLY).value,
                runtime_url,
            ),
        )
        self.db.executemany(
            "INSERT INTO thread_provisions(workflow,step,state,thread_id) "
            "VALUES(?,?,'queued',NULL)",
            [(key, owner) for owner in owners],
        )

    def state(self, key: str, state: str) -> None:
        """Persist the service-selected preparation state."""
        self.db.execute(
            "UPDATE dynamic_workflows SET state=?,updated=? WHERE id=?", (state, utcnow(), key)
        )

    def allocation_state(self, key: str, step: str, state: str) -> None:
        """Persist the durable allocation transition before an external call."""
        self.db.execute(
            "UPDATE thread_provisions SET state=? WHERE workflow=? AND step=?", (state, key, step)
        )

    def bind(self, key: str, step: str, thread: str) -> None:
        """Persist the successful native thread allocation."""
        self.db.execute(
            "UPDATE thread_provisions SET state='ready',thread_id=? WHERE workflow=? AND step=?",
            (thread, key, step),
        )

    def block(self, thread: str, reason: str) -> None:
        """Persist native recovery failure without altering ledger history."""
        self.db.execute(
            "UPDATE thread_provisions SET recovery_error=? WHERE thread_id=?", (reason, thread)
        )

    def binding(self, thread: str) -> tuple[WorkflowRecord, ProvisionRecord] | None:
        """Restore workflow authorization and exact allocation owner."""
        row = self.db.execute(
            "SELECT workflow,step,state,thread_id,recovery_error FROM thread_provisions "
            "WHERE thread_id=?",
            (thread,),
        ).fetchone()
        if row is None:
            return None
        workflow = self.get(row["workflow"])
        if workflow is None:
            raise RuntimeError("Allocation has no persisted workflow")
        return workflow, ProvisionRecord(
            step=row["step"],
            state=row["state"],
            thread_id=row["thread_id"],
            recovery_error=row["recovery_error"],
        )


type ThreadAllocator = Callable[[str, ModelSelection | None], Awaitable[str]]


class ThreadProvisioning:
    """Authorize and coordinate thread allocation without accessing raw SQL."""

    def __init__(
        self,
        store: Store,
        jobs: Jobs,
        reserved_threads: Collection[str] = (),
        catalog: WorkspaceCatalog | None = None,
        runtime_url: str = "",
        providers: Collection[str] = (),
    ) -> None:
        """Bind shared persistence and explicit deployment authority."""
        self.repository = WorkflowRepository(store)
        self.revisions = RevisionRepository(store)
        self.transaction = store.transaction
        self.jobs = jobs
        self.providers = providers
        self.runtime_url = runtime_url
        self.reserved_threads = frozenset(reserved_threads)
        self.workspace_ids = {item.path: key for key, item in (catalog or {}).items()}
        self.sessions = ManagedSessions(store, catalog or {}, runtime_url, providers)
        if any(self.owns(thread_id) for thread_id in self.reserved_threads):
            raise ProvisioningConflict("Static and provisioned thread ownership overlap")

    def load_effective_team(
        self, workflow: str, original: SuperTeam | None
    ) -> tuple[SuperTeam | None, int]:
        """Restore the latest authorized domain snapshot without mutating history."""
        return self.revisions.latest_team(workflow, original)

    def held(self, workflow: str) -> bool:
        """Report the durable claim gate for a workflow."""
        return self.jobs.workflow_held(workflow)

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
        self, workspace: str, selection: ModelSelection | None, *, create: ThreadAllocator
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
        self, team: SuperTeam, workspace: str, selection: ModelSelection | None = None
    ) -> dict[str, object]:
        """Persist a validated team and execution projection together."""
        return self._enqueue_prepared(compile_team(team), workspace, selection, team=team)

    def enqueue(
        self, manifest: WorkflowManifest, workspace: str, selection: ModelSelection | None = None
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
        except ValueError:
            allowed = False
        if not allowed:
            with self.transaction():
                self.repository.state(workflow, "uncertain")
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
                self.repository.state(workflow, "submitted")
        except ValueError:
            with self.transaction():
                self.repository.state(workflow, "failed")

    def _mark_uncertain(self, workflow: str, step: str) -> None:
        with self.transaction():
            self.repository.allocation_state(workflow, step, "uncertain")
            self.repository.state(workflow, "uncertain")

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


class RuntimeOwners:
    """Own prepared native connections until their supervisor assumes the runtime."""

    def __init__(
        self,
        cfg: Config,
        store: Store,
        jobs: Jobs,
        evidence: TurnEvidence,
        provisioning: ThreadProvisioning,
        approvals: ApprovalBroker | None,
    ) -> None:
        """Retain the exact resource authorities used for native allocation."""
        self.cfg, self.store, self.jobs = cfg, store, jobs
        self.evidence, self.provisioning, self.approvals = evidence, provisioning, approvals
        self.runtimes: dict[str, ThreadRuntime] = {}

    async def create(
        self,
        workspace: str,
        selection: ModelSelection | None = None,
        *,
        mode: ExecutionMode = ExecutionMode.READ_ONLY,
    ) -> str:
        """Allocate and retain the creator connection; never replace a current owner."""
        owned = replace(self.cfg, execution_root=workspace)
        connection = RpcConnection(
            owned,
            self.store,
            self.jobs,
            self.approvals if mode is ExecutionMode.NATIVE else None,
            self.evidence,
            write_enabled=True,
        )
        thread_id = await create_workspace_thread(
            owned, selection, mode=mode, connection=connection
        )
        if (
            thread_id in self.runtimes
            or thread_id in self.provisioning.reserved_threads
            or self.provisioning.owns(thread_id)
        ):
            await connection.close()
            raise SessionConflict("Provisioned thread already has an owner")
        self.runtimes[thread_id] = ThreadRuntime(connection)
        return thread_id


async def supervise_bound_thread(
    connection: RpcConnection | None,
    *,
    ctx,
    cfg: Config,
    store: Store,
    jobs: Jobs,
    connections: ThreadConnections,
    evidence: TurnEvidence,
    binding: RuntimeBinding,
    provisioning: ThreadProvisioning,
    approvals: ApprovalBroker | None,
) -> None:
    """Supervise one explicitly bound runtime using its original creator connection."""
    await supervise_connection(
        ctx,
        cfg,
        store,
        jobs,
        connections,
        approvals if binding.execution_mode is ExecutionMode.NATIVE else None,
        evidence,
        mode=binding.execution_mode,
        selection=binding.selection,
        initial_connection=connection,
        on_blocked=provisioning.mark_recovery_blocked,
    )


async def provision_teams(
    ctx,
    status,
    cfg: Config,
    store: Store,
    jobs: Jobs,
    connections: ThreadConnections,
    evidence: TurnEvidence,
    provisioning: ThreadProvisioning,
    *,
    approvals: ApprovalBroker | None = None,
) -> None:
    """Own one runtime object per thread from creation through supervision."""
    owners = RuntimeOwners(cfg, store, jobs, evidence, provisioning, approvals)
    runtimes = owners.runtimes
    status.started(None)

    try:
        while not ctx.stopping:
            allowed = set()
            for root in provisioning.workspace_ids:
                try:
                    if canonical_root(root) == root:
                        allowed.add(root)
                except ValueError:
                    continue
            await provisioning.advance(
                allowed,
                owners.create,
                create_native=partial(owners.create, mode=ExecutionMode.NATIVE),
            )
            active = {
                thread: root for root in allowed for thread in provisioning.active_threads(root)
            }
            active.update(provisioning.sessions.active(allowed))
            bindings = {}
            for thread in tuple(active):
                try:
                    bindings[thread] = provisioning.binding_for_thread(thread)
                except ValueError:
                    active.pop(thread)
            preparing = provisioning.preparing_threads(allowed)
            for thread_id, runtime in tuple(runtimes.items()):
                if thread_id not in active and thread_id not in preparing:
                    await runtime.close()
                    runtimes.pop(thread_id)
                elif runtime.task is not None and runtime.task.done():
                    # Unexpected task errors must not leave a silently dead runtime.
                    await runtime.task
            for thread_id in active:
                runtime = runtimes.setdefault(thread_id, ThreadRuntime())
                if runtime.task is not None:
                    continue
                binding = bindings[thread_id]
                owned = replace(
                    cfg, thread_id=binding.thread_id, execution_root=binding.workspace_root
                )

                runtime.start(
                    partial(
                        supervise_bound_thread,
                        ctx=ctx,
                        cfg=owned,
                        store=store,
                        jobs=jobs,
                        connections=connections,
                        evidence=evidence,
                        binding=binding,
                        provisioning=provisioning,
                        approvals=approvals,
                    )
                )
            await ctx.wait_or_stop(0.5)
    finally:
        await asyncio.gather(
            *(runtime.close() for runtime in runtimes.values()), return_exceptions=True
        )
