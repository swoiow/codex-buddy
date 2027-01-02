"""Native turn commands and live thread observations."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from codex_buddy.domain.errors import TurnConflict


class TurnAction(StrEnum):
    """Supported native turn controls."""

    STEER = "steer"
    INTERRUPT = "interrupt"


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnCommand:
    """Authorize exactly one action against an observed native turn."""

    thread_id: str
    turn_id: str
    action: TurnAction
    text: str | None = None

    def __post_init__(self) -> None:
        """Enforce valid control authority before any native request."""
        if (
            not isinstance(self.thread_id, str)
            or not isinstance(self.turn_id, str)
            or not 0 < len(self.thread_id) <= 256
            or not 0 < len(self.turn_id) <= 256
        ):
            raise TurnConflict("Thread and turn identifiers required")
        if not isinstance(self.action, TurnAction):
            raise TurnConflict("Unsupported turn control")
        if self.action is TurnAction.INTERRUPT and self.text is not None:
            raise TurnConflict("Interrupt cannot carry steering text")
        if self.action is TurnAction.STEER and (
            not isinstance(self.text, str) or not 0 < len(self.text.strip()) <= 16000
        ):
            raise TurnConflict("Invalid steering input")

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode the external command once, before looking up ownership."""
        match data:
            case {"thread_id": str(thread), "turn_id": str(turn), "action": str(action)}:
                try:
                    choice = TurnAction(action)
                except ValueError as exc:
                    raise TurnConflict("Unsupported turn control") from exc
                return cls(thread_id=thread, turn_id=turn, action=choice, text=data.get("text"))
            case _:
                raise TurnConflict("Invalid turn control")


@dataclass(frozen=True, slots=True, kw_only=True)
class NativePermissionProfile:
    """Named profile provenance reported by Codex, not effective ACLs."""

    id: str
    extends: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveThread:
    """An immutable observation of one owned runtime connection."""

    thread_id: str
    busy: bool
    active_turn: str | None
    native_permission_profile: NativePermissionProfile | None = None
    permission_provenance_requested: bool = False
