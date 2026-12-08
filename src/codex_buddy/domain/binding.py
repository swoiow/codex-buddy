"""Persistable runtime identity; live transport resources never belong to this model."""

from dataclasses import dataclass
from enum import StrEnum

from codex_buddy.domain.errors import DomainError
from codex_buddy.domain.models import ModelSelection


class OwnerKind(StrEnum):
    """The three distinct durable thread owners."""

    AGENT = "agent"
    LEGACY_STAGE = "legacy_stage"
    SESSION = "session"


class ExecutionMode(StrEnum):
    """Mutually exclusive managed-thread execution postures."""

    NATIVE = "native"
    READ_ONLY = "read-only"


@dataclass(frozen=True, slots=True)
class BindingOwner:
    """Discriminate plan agent, legacy stage and independent reusable session."""

    kind: OwnerKind
    owner_id: str
    workflow_id: str | None = None

    def __post_init__(self) -> None:
        """Reject owners whose discriminant or identity has the wrong type."""
        if (
            not isinstance(self.kind, OwnerKind)
            or not isinstance(self.owner_id, str)
            or not self.owner_id
            or not (self.workflow_id is None or isinstance(self.workflow_id, str))
        ):
            raise DomainError("Invalid binding owner")


@dataclass(frozen=True, slots=True)
class RuntimeBinding:
    """A durable reference to a Codex thread, not a connection or copied history."""

    owner: BindingOwner
    thread_id: str
    runtime_url: str
    workspace_id: str | None
    workspace_root: str
    execution_mode: ExecutionMode
    selection: ModelSelection | None = None

    def __post_init__(self) -> None:
        """Reject bindings whose thread reference or mode has the wrong type."""
        if (
            not isinstance(self.owner, BindingOwner)
            or not isinstance(self.thread_id, str)
            or not self.thread_id
            or not isinstance(self.runtime_url, str)
            or not (self.workspace_id is None or isinstance(self.workspace_id, str))
            or not isinstance(self.workspace_root, str)
            or not isinstance(self.execution_mode, ExecutionMode)
            or not (self.selection is None or isinstance(self.selection, ModelSelection))
        ):
            raise DomainError("Invalid runtime binding")
