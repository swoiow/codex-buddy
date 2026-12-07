"""Dynamic workflow authorization and allocation contracts."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from codex_buddy.domain.binding import ExecutionMode
from codex_buddy.domain.composition import SuperTeam
from codex_buddy.domain.models import ModelSelection
from codex_buddy.domain.team import WorkflowManifest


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


type ThreadAllocator = Callable[[str, ModelSelection | None], Awaitable[str]]
