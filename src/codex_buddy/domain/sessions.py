"""Reusable session identities and lifecycle contracts."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Self
from uuid import UUID

from codex_buddy.domain.composition import bounded_text, identity
from codex_buddy.domain.models import ModelSelection


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionCreateRequest:
    """Create an explicitly selected reusable thread; never supply a raw path."""

    id: UUID
    name: str
    workspace_id: str
    selection: ModelSelection | None = None

    def __post_init__(self) -> None:
        """Normalize the name and validate the configured identity syntax."""
        if type(self.id) is not UUID:
            raise ValueError("Session identity must be a UUID object")
        object.__setattr__(self, "name", bounded_text(self.name, 100))
        identity(self.workspace_id)

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode the session request and its optional model choice once."""
        match data:
            case {"id": str(key), "name": str(name), "workspace_id": str(workspace), **extra} if (
                not extra.keys() - {"selection"}
            ):
                return cls(
                    id=UUID(key),
                    name=name,
                    workspace_id=workspace,
                    selection=ModelSelection.from_payload(extra.get("selection", {})),
                )
            case _:
                raise ValueError("Invalid session creation request")


class SessionAction(StrEnum):
    """Local lifecycle actions, independent of the Codex history."""

    PAUSE = "pause"
    RESUME = "resume"
    RETIRE = "retire"

    @property
    def target_state(self) -> str:
        """Return the durable state corresponding to this action."""
        return {self.PAUSE: "paused", self.RESUME: "ready", self.RETIRE: "retired"}[self]


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionRecord:
    """Restored session identity and deployment binding."""

    id: str
    name: str
    workspace_id: str
    root: str
    runtime_url: str
    thread_id: str | None
    state: str
    created: str
    updated: str
    selection: ModelSelection | None
    recovery_error: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionView:
    """Public session metadata and authorized lifecycle capabilities."""

    id: str
    name: str
    workspace_id: str
    thread_id: str | None
    selection: dict[str, object]
    state: str
    created: str
    updated: str
    available: bool
    configuration_available: bool
    recovery_error: str | None
    connected: bool
    busy: bool
    can_pause: bool
    can_resume: bool
    can_retire: bool

    def permits(self, action: SessionAction) -> bool:
        """Resolve lifecycle authority without deriving dynamic field names."""
        return {
            SessionAction.PAUSE: self.can_pause,
            SessionAction.RESUME: self.can_resume,
            SessionAction.RETIRE: self.can_retire,
        }[action]
