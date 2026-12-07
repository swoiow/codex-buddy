"""Persist dynamic team thread allocation; execution stays in Jobs and Team."""

import asyncio
from dataclasses import replace

from cells import json

from .binding import BindingOwner, RuntimeBinding
from .composition import SuperTeam
from .jobs import utcnow
from .models import ModelSelection, validate_selection
from .rpc import RpcConnection, ThreadRuntime, create_workspace_thread, supervise_connection
from .sessions import ManagedSessions
from .store import encode
from .team import WorkflowManifest, compile_team, submit_team, validate_workflow
from .workspaces import canonical_root


MAX_DYNAMIC_STEPS = 8
MAX_PENDING_THREADS = 16


class ThreadProvisioning:
    """Persist workflow preparation and never replay ambiguous thread creation."""

    def __init__(
        self, store, jobs, reserved_threads=(), catalog=None, runtime_url="", providers=()
    ):
        """Recover durable allocations without repeating external side effects."""
        self.db = store.db
        self.jobs = jobs
        self.providers = providers
        self.runtime_url = runtime_url
        self.reserved_threads = frozenset(reserved_threads)
        self.workspace_ids = {item["path"]: key for key, item in (catalog or {}).items()}
        with self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS dynamic_workflows (
                    id TEXT PRIMARY KEY, manifest TEXT NOT NULL, workspace TEXT NOT NULL,
                    state TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS plan_revisions (
                    workflow TEXT NOT NULL, revision INTEGER NOT NULL,
                    request_id TEXT NOT NULL UNIQUE, request TEXT NOT NULL,
                    plan TEXT NOT NULL, evidence TEXT NOT NULL, created TEXT NOT NULL,
                    PRIMARY KEY(workflow,revision)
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

        self.sessions = ManagedSessions(self.db, catalog or {}, runtime_url, providers)
        if any(self.owns(thread_id) for thread_id in self.reserved_threads):
            raise ValueError("Static and provisioned thread ownership overlap")

    def load_effective_team(
        self, workflow: str, original: SuperTeam | None
    ) -> tuple[SuperTeam | None, int]:
        """Restore the latest authorized domain snapshot without mutating history."""
        row = self.db.execute(
            "SELECT revision,plan FROM plan_revisions WHERE workflow=? "
            "ORDER BY revision DESC LIMIT 1",
            (workflow,),
        ).fetchone()
        return (
            (SuperTeam.from_payload(json.loads(row["plan"])), row["revision"])
            if row
            else (original, 1)
        )

    def held(self, workflow):
        """Report the durable claim gate for a workflow."""
        return self.jobs.workflow_held(workflow)

    def get(self, workflow):
        """Return preparation state and step assignments without prompt content."""
        row = self.db.execute(
            "SELECT id,state,created,updated,workspace,selection,plan,execution_mode,runtime_url "
            "FROM dynamic_workflows WHERE id=?",
            (workflow,),
        ).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["workspace_id"] = self.workspace_ids.get(result.pop("workspace"))
        runtime_url = result.pop("runtime_url")
        result["runtime_available"] = runtime_url == self.runtime_url
        result["selection"] = json.loads(result["selection"])
        snapshot = result.pop("plan")
        original = SuperTeam.from_payload(json.loads(snapshot)) if snapshot else None
        team, revision = self.load_effective_team(workflow, original)
        if team is not None:
            result.update(plan_revision=revision, held=self.held(workflow))
        result["threads"] = [
            dict(item)
            for item in self.db.execute(
                "SELECT step,state,thread_id,recovery_error FROM thread_provisions "
                "WHERE workflow=?",
                (workflow,),
            )
        ]
        for thread in result["threads"]:
            if not result["runtime_available"] and not thread["recovery_error"]:
                thread["recovery_error"] = (
                    "runtime_unverified" if runtime_url is None else "runtime_changed"
                )
        if team is not None:
            composition = team.composition
            shared = ModelSelection.from_payload(result["selection"])
            for thread in result["threads"]:
                owner = thread["step"]
                selected = composition.agent(owner).resolve_selection(shared)
                thread.update(
                    agent_id=owner,
                    role_name=composition.role_for(owner).name,
                    assignments=[item.id for item in composition.assignments_for(owner)],
                    selection=selected.as_dict() if selected else {},
                )
        return result

    def list(self):
        """Return a bounded list of dynamic workflows."""
        return [
            self.get(row["id"])
            for row in self.db.execute(
                "SELECT id FROM dynamic_workflows ORDER BY created DESC LIMIT 50"
            )
        ]

    def owns(self, thread_id):
        """Identify persistently allocated threads, including inactive workflows."""
        return self.sessions.owns(thread_id) or (
            isinstance(thread_id, str)
            and self.db.execute(
                "SELECT 1 FROM thread_provisions WHERE thread_id=?", (thread_id,)
            ).fetchone()
            is not None
        )

    def is_native_thread(self, thread_id):
        """Keep the authorized execution mode durable across reconnects and upgrades."""
        return (
            self.db.execute(
                "SELECT 1 FROM thread_provisions p JOIN dynamic_workflows w ON w.id=p.workflow "
                "WHERE p.thread_id=? AND w.execution_mode='native'",
                (thread_id,),
            ).fetchone()
            is not None
        )

    def active_threads(self, workspace=None):
        """Find submitted allocations still requiring the existing job supervisor."""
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

    def preparing_threads(self, allowed_roots):
        """Keep fresh threads attached until their jobs are submitted atomically."""
        return {
            row["thread_id"]
            for row in self.db.execute(
                "SELECT p.thread_id,w.workspace,w.runtime_url FROM thread_provisions p "
                "JOIN dynamic_workflows w ON w.id=p.workflow "
                "WHERE w.state='queued' AND p.state='ready'"
            )
            if row["workspace"] in allowed_roots and row["runtime_url"] == self.runtime_url
        }

    def capacity_used(self):
        """Count workflow allocations and reusable reservations against one limit."""
        preparing = self.db.execute("""
            SELECT COUNT(*) FROM thread_provisions p
            JOIN dynamic_workflows w ON w.id=p.workflow
            WHERE w.state IN ('queued','uncertain')
        """).fetchone()[0]
        return preparing + len(self.active_threads()) + self.sessions.capacity()

    def enqueue_session(self, data, selection=None):
        """Reserve a reusable thread within the same provisioning capacity."""
        return self.sessions.enqueue(
            data,
            capacity_available=self.capacity_used() < MAX_PENDING_THREADS,
            selection=selection,
        )

    async def allocate(self, workspace, create, selection):
        """Validate identity once for either allocation purpose."""
        thread_id = await create(workspace, selection)
        if (
            not isinstance(thread_id, str)
            or not 0 < len(thread_id) <= 256
            or thread_id in self.reserved_threads
            or self.owns(thread_id)
        ):
            raise ValueError("Invalid or duplicate provisioned thread")
        return thread_id

    def enqueue_plan(self, team: SuperTeam, workspace: str, selection=None):
        """Persist a validated team and its execution projection together."""
        return self._enqueue_prepared(compile_team(team), workspace, selection, team=team)

    def enqueue(self, data, workspace, selection=None):
        """Persist an explicit legacy workflow with independent per-step threads."""
        workflow, steps = validate_workflow(data, max_steps=MAX_DYNAMIC_STEPS)
        return self._enqueue_prepared(
            {"id": workflow, "steps": steps}, workspace, selection, team=None
        )

    def _enqueue_prepared(
        self, data: WorkflowManifest, workspace: str, selection, *, team: SuperTeam | None
    ):
        """Own allocation capacity and the immutable authorization transaction."""
        workflow = data["id"]
        shared = ModelSelection.from_payload(selection if selection is not None else {})
        if shared is not None:
            shared.authorize(self.providers)
        if team is not None:
            if self.workspace_ids and self.workspace_ids.get(workspace) != team.workspace_id:
                raise ValueError("Plan workspace binding changed")
            team.composition.allocation_selections(shared, providers=self.providers)
            owners = list(dict.fromkeys(team.composition.allocation_map().values()))
        else:
            owners = [step["id"] for step in data["steps"]]
        manifest = encode(data)
        selected = encode(shared.as_dict() if shared else {})
        snapshot = encode(team.to_payload()) if team is not None else None
        with self.db:
            existing = self.db.execute(
                "SELECT manifest,workspace,selection,plan,runtime_url "
                "FROM dynamic_workflows WHERE id=?",
                (workflow,),
            ).fetchone()
            if existing:
                if (
                    json.loads(existing["manifest"]),
                    existing["workspace"],
                    json.loads(existing["selection"]),
                    json.loads(existing["plan"]) if existing["plan"] else None,
                    existing["runtime_url"],
                ) != (
                    data,
                    workspace,
                    shared.as_dict() if shared else {},
                    team.to_payload() if team is not None else None,
                    self.runtime_url,
                ):
                    raise ValueError("Dynamic workflow idempotency conflict")
                return self.get(workflow)
            if self.db.execute("SELECT 1 FROM jobs WHERE workflow=?", (workflow,)).fetchone():
                raise ValueError("Workflow ID already used by a submitted team")
            if self.capacity_used() + len(owners) > MAX_PENDING_THREADS:
                raise ValueError("Dynamic thread capacity exceeded")
            now = utcnow()
            self.db.execute(
                "INSERT INTO dynamic_workflows "
                "(id,manifest,workspace,state,created,updated,selection,plan,"
                "execution_mode,runtime_url) VALUES(?,?,?,'queued',?,?,?,?,?,?)",
                (
                    workflow,
                    manifest,
                    workspace,
                    now,
                    now,
                    selected,
                    snapshot,
                    "native" if team is not None else "read-only",
                    self.runtime_url,
                ),
            )
            self.db.executemany(
                "INSERT INTO thread_provisions(workflow,step,state,thread_id) "
                "VALUES(?,?,'queued',NULL)",
                [(workflow, owner) for owner in owners],
            )
        return self.get(workflow)

    def read_plan(self, workflow):
        """Read the immutable authored plan without exposing local roots."""
        row = self.db.execute(
            "SELECT plan,selection FROM dynamic_workflows WHERE id=?", (workflow,)
        ).fetchone()
        if row is None or row["plan"] is None:
            return None
        return {"plan": json.loads(row["plan"]), "selection": json.loads(row["selection"])}

    async def advance(self, allowed_roots, create, *, create_native=None):
        """Advance reusable or workflow provisioning through one allocator."""

        async def allocate(workspace, selection):
            return await self.allocate(workspace, create, selection)

        if await self.sessions.advance(allowed_roots, allocate):
            return
        row = self.db.execute(
            "SELECT * FROM dynamic_workflows WHERE state='queued' ORDER BY created LIMIT 1"
        ).fetchone()
        if row is None:
            return
        workflow = row["id"]
        workspace = row["workspace"]
        try:
            team = SuperTeam.from_payload(json.loads(row["plan"])) if row["plan"] else None
            selection = validate_selection(json.loads(row["selection"]), self.providers)
            shared = ModelSelection.from_payload(selection)
            bindings = (
                team.composition.allocation_selections(shared, providers=self.providers)
                if team is not None
                else {}
            )
            allowed = (
                row["runtime_url"] == self.runtime_url
                and workspace in allowed_roots
                and canonical_root(workspace) == workspace
            )
        except ValueError:
            allowed = False
        if not allowed:
            with self.db:
                self.db.execute(
                    "UPDATE dynamic_workflows SET state='uncertain',updated=? WHERE id=?",
                    (utcnow(), workflow),
                )
            return
        queued = {
            item["step"]
            for item in self.db.execute(
                "SELECT step FROM thread_provisions WHERE workflow=? AND state='queued'",
                (workflow,),
            )
        }
        manifest = json.loads(row["manifest"])
        mapping = (
            team.composition.allocation_map()
            if team is not None
            else {item["id"]: item["id"] for item in manifest["steps"]}
        )
        step = next((owner for owner in mapping.values() if owner in queued), None)
        if step is not None:
            with self.db:
                self.db.execute(
                    "UPDATE thread_provisions SET state='creating' WHERE workflow=? AND step=?",
                    (workflow, step),
                )
            try:
                allocator = create_native if row["execution_mode"] == "native" else create
                if allocator is None:
                    raise ValueError("Native allocation is not configured")
                selected = bindings.get(step, shared)
                thread_id = await self.allocate(
                    workspace, allocator, selected.as_dict() if selected else {}
                )
                with self.db:
                    self.db.execute(
                        "UPDATE thread_provisions SET state='ready',thread_id=? "
                        "WHERE workflow=? AND step=?",
                        (thread_id, workflow, step),
                    )
            except (asyncio.CancelledError, Exception) as exc:
                with self.db:
                    self.db.execute(
                        "UPDATE thread_provisions SET state='uncertain' "
                        "WHERE workflow=? AND step=?",
                        (workflow, step),
                    )
                    self.db.execute(
                        "UPDATE dynamic_workflows SET state='uncertain',updated=? WHERE id=?",
                        (utcnow(), workflow),
                    )
                if isinstance(exc, asyncio.CancelledError):
                    raise
            return
        assignments = {
            entry["step"]: entry["thread_id"]
            for entry in self.db.execute(
                "SELECT step,thread_id FROM thread_provisions WHERE workflow=? AND state='ready'",
                (workflow,),
            )
        }
        try:
            with self.db:
                self.jobs.authorize_failure_policy(
                    workflow, team.failure_policy.value if team and team.failure_policy else None
                )
                submit_team(
                    self.jobs,
                    (),
                    manifest,
                    step_threads={key: assignments[owner] for key, owner in mapping.items()},
                    commit=False,
                    assignments=(team.composition.assignment_metadata() if team else None),
                )
                self.db.execute(
                    "UPDATE dynamic_workflows SET state='submitted',updated=? WHERE id=?",
                    (utcnow(), workflow),
                )
        except (ValueError, TypeError, KeyError):
            with self.db:
                self.db.execute(
                    "UPDATE dynamic_workflows SET state='failed',updated=? WHERE id=?",
                    (utcnow(), workflow),
                )

    def mark_recovery_blocked(self, thread, reason):
        """Persist a native recovery failure without changing job history."""
        if self.sessions.owns(thread):
            self.sessions.mark_recovery_blocked(thread, reason)
        else:
            with self.db:
                self.db.execute(
                    "UPDATE thread_provisions SET recovery_error=? WHERE thread_id=?",
                    (reason, thread),
                )

    def binding_for_thread(self, thread):
        """Resolve one typed binding from existing durable ownership records."""
        session = self.sessions.binding_for_thread(thread)
        if session is not None:
            return session
        row = self.db.execute(
            "SELECT w.*,p.step,p.recovery_error FROM dynamic_workflows w "
            "JOIN thread_provisions p ON p.workflow=w.id WHERE p.thread_id=?",
            (thread,),
        ).fetchone()
        if row is None or row["runtime_url"] != self.runtime_url or row["recovery_error"]:
            raise ValueError("Runtime binding unavailable")
        selection = ModelSelection.from_payload(json.loads(row["selection"]))
        owner_id, owner_kind = row["step"], "legacy_stage"
        if row["plan"]:
            team = SuperTeam.from_payload(json.loads(row["plan"]))
            if self.workspace_ids.get(row["workspace"]) != team.workspace_id:
                raise ValueError("Plan workspace binding changed")
            owner_kind = "agent"
            selection = team.composition.agent(owner_id).resolve_selection(selection)
        if selection is not None:
            selection.authorize(self.providers)
        return RuntimeBinding(
            BindingOwner(owner_kind, owner_id, row["id"]),
            thread,
            row["runtime_url"],
            self.workspace_ids.get(row["workspace"]),
            row["workspace"],
            row["execution_mode"],
            selection,
        )

    def selection_for_thread(self, thread):
        """Restore the immutable selection for an owned thread."""
        return self.binding_for_thread(thread).selection_params()


async def provision_teams(
    ctx, status, cfg, store, jobs, connections, evidence, provisioning, *, approvals=None
):
    """Own one runtime object per thread from creation through supervision."""
    runtimes = {}
    status.started(None)

    async def create(workspace, selection=None, *, native=False):
        owned = replace(cfg, dynamic_workspace=workspace)
        connection = RpcConnection(
            owned, store, jobs, approvals if native else None, evidence, write_enabled=True
        )
        thread_id = await create_workspace_thread(
            owned, selection, native=native, connection=connection
        )
        if (
            thread_id in runtimes
            or thread_id in provisioning.reserved_threads
            or provisioning.owns(thread_id)
        ):
            await connection.close()
            raise ValueError("Provisioned thread already has an owner")
        runtimes[thread_id] = ThreadRuntime(connection)
        return thread_id

    async def create_native(workspace, selection=None):
        return await create(workspace, selection, native=True)

    try:
        while not ctx.stopping:
            allowed = set()
            for root in provisioning.workspace_ids:
                try:
                    if canonical_root(root) == root:
                        allowed.add(root)
                except ValueError:
                    continue
            await provisioning.advance(allowed, create, create_native=create_native)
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
                    cfg, thread_id=binding.thread_id, dynamic_workspace=binding.workspace_root
                )
                native = binding.execution_mode == "native"

                def supervisor(
                    connection, owned=owned, native=native, selection=binding.selection_params()
                ):
                    return supervise_connection(
                        ctx,
                        owned,
                        store,
                        jobs,
                        connections,
                        approvals if native else None,
                        evidence,
                        readonly_thread=not native,
                        native_workspace=native,
                        selection=selection,
                        initial_connection=connection,
                        on_blocked=provisioning.mark_recovery_blocked,
                    )

                runtime.start(supervisor)
            await ctx.wait_or_stop(0.5)
    finally:
        await asyncio.gather(
            *(runtime.close() for runtime in runtimes.values()), return_exceptions=True
        )
