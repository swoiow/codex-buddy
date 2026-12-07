"""Persistable runtime identity; live transport resources never belong to this model."""

from dataclasses import dataclass
from enum import StrEnum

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
