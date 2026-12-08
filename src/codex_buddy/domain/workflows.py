"""Dynamic workflow authorization and allocation contracts."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from codex_buddy.domain.binding import ExecutionMode
from codex_buddy.domain.composition import SuperTeam
from codex_buddy.domain.errors import WorkflowError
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

    def __post_init__(self) -> None:
        """Reject restored workflows whose typed fields have the wrong type."""
        if (
            type(self.id) is not UUID
            or not isinstance(self.manifest, WorkflowManifest)
            or not isinstance(self.workspace, str)
            or not self.workspace
            or not isinstance(self.state, str)
            or not self.state
            or not isinstance(self.created, str)
            or not isinstance(self.updated, str)
            or not (self.selection is None or isinstance(self.selection, ModelSelection))
            or not (self.plan is None or isinstance(self.plan, SuperTeam))
            or not isinstance(self.execution_mode, ExecutionMode)
            or not (self.runtime_url is None or isinstance(self.runtime_url, str))
        ):
            raise WorkflowError("Invalid restored workflow record")


@dataclass(frozen=True, slots=True, kw_only=True)
class ProvisionRecord:
    """One persisted native thread allocation."""

    step: str
    state: str
    thread_id: str | None
    recovery_error: str | None

    def __post_init__(self) -> None:
        """Reject restored allocations whose fields have the wrong type."""
        if (
            not isinstance(self.step, str)
            or not self.step
            or not isinstance(self.state, str)
            or not self.state
            or not (self.thread_id is None or isinstance(self.thread_id, str))
            or not (self.recovery_error is None or isinstance(self.recovery_error, str))
        ):
            raise WorkflowError("Invalid restored provision record")


@dataclass(frozen=True, slots=True, kw_only=True)
class PreparingThread:
    """Read-only preparation ownership projection."""

    thread_id: str
    workspace: str
    runtime_url: str | None


type ThreadAllocator = Callable[[str, ModelSelection | None], Awaitable[str]]
