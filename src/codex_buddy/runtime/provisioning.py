"""Native runtime connection ownership and supervision."""

import asyncio
from dataclasses import replace
from functools import partial

from codex_buddy.config import Config
from codex_buddy.domain.binding import ExecutionMode, RuntimeBinding
from codex_buddy.domain.errors import (
    ProvisioningConflict,
    RuntimeAuthorityError,
    SessionConflict,
    WorkspaceError,
)
from codex_buddy.domain.models import ModelSelection
from codex_buddy.domain.workspaces import canonical_root
from codex_buddy.runtime.rpc import (
    RpcConnection,
    ThreadRuntime,
    create_workspace_thread,
    supervise_connection,
)
from codex_buddy.runtime.turns import ThreadConnections
from codex_buddy.services.approval import ApprovalBroker
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.storage.database import Database


class RuntimeOwners:
    """Own prepared native connections until their supervisor assumes the runtime."""

    def __init__(
        self,
        cfg: Config,
        store: Database,
        jobs: Jobs,
        evidence: TurnEvidence,
        provisioning: ThreadProvisioning,
        approvals: ApprovalBroker | None,
    ) -> None:
        """Retain the exact resource authorities used for native allocation."""
        self.cfg, self.store, self.jobs = cfg, store, jobs
        self.evidence, self.provisioning, self.approvals = evidence, provisioning, approvals
        self.runtimes: dict[str, ThreadRuntime] = {}
        # Native thread ids that were allocated server-side but rejected here
        # for already having an owner; see create() for why they are kept.
        self.orphaned_threads: list[str] = []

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
            # The thread id is assigned by the native server during
            # allocation, so ownership cannot be checked beforehand. Closing
            # our connection does not delete the server-side thread, so record
            # its id explicitly: without this list the orphan is invisible and
            # can never be reaped or reconciled later.
            self.orphaned_threads.append(thread_id)
            await connection.close()
            raise SessionConflict("Provisioned thread already has an owner")
        self.runtimes[thread_id] = ThreadRuntime(connection)
        return thread_id


async def supervise_bound_thread(
    connection: RpcConnection | None,
    *,
    ctx,
    cfg: Config,
    store: Database,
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
    store: Database,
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
                except WorkspaceError:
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
                except (
                    ProvisioningConflict,
                    SessionConflict,
                    RuntimeAuthorityError,
                    WorkspaceError,
                ):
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
