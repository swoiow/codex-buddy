"""Reusable session identities and lifecycle contracts."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Self
from uuid import UUID

from codex_buddy.domain.errors import SessionConflict
from codex_buddy.domain.models import ModelSelection
from codex_buddy.domain.validation import bounded_text, identity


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
            raise SessionConflict("Session identity must be a UUID object")
        object.__setattr__(self, "name", bounded_text(self.name, 100, SessionConflict))
        identity(self.workspace_id, SessionConflict)
        if self.selection is not None and not isinstance(self.selection, ModelSelection):
            raise SessionConflict("Invalid session model selection")

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode the session request and its optional model choice once."""
        match data:
            case {"id": str(key), "name": str(name), "workspace_id": str(workspace), **extra} if (
                not extra.keys() - {"selection"}
            ):
                selection = extra.get("selection")
                try:
                    session_id = UUID(key)
                except ValueError as exc:
                    raise SessionConflict("Invalid session identity") from exc
                return cls(
                    id=session_id,
                    name=name,
                    workspace_id=workspace,
                    selection=None if selection is None else ModelSelection.from_payload(selection),
                )
            case _:
                raise SessionConflict("Invalid session creation request")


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

    def __post_init__(self) -> None:
        """Reject restored rows whose field types cannot be a session binding."""
        if (
            not isinstance(self.id, str)
            or not self.id
            or not isinstance(self.name, str)
            or not isinstance(self.workspace_id, str)
            or not self.workspace_id
            or not isinstance(self.root, str)
            or not isinstance(self.runtime_url, str)
            or not (self.thread_id is None or isinstance(self.thread_id, str))
            or not isinstance(self.state, str)
            or not self.state
            or not isinstance(self.created, str)
            or not isinstance(self.updated, str)
            or not (self.selection is None or isinstance(self.selection, ModelSelection))
            or not (self.recovery_error is None or isinstance(self.recovery_error, str))
        ):
            raise SessionConflict("Invalid restored session record")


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
    can_prune: bool = False

    def permits(self, action: SessionAction) -> bool:
        """Resolve lifecycle authority without deriving dynamic field names."""
        return {
            SessionAction.PAUSE: self.can_pause,
            SessionAction.RESUME: self.can_resume,
            SessionAction.RETIRE: self.can_retire,
        }[action]
