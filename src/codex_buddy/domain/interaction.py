"""Live Stop window and authenticated decision contracts."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Self
from uuid import UUID

from codex_buddy.domain.composition import MAX_PROMPT


class InteractionAction(StrEnum):
    """A remote operator may continue or allow native Stop."""

    CONTINUE = "continue"
    STOP = "stop"


class InteractionStatus(StrEnum):
    """State of a native Stop observation or live window."""

    WAITING = "waiting"
    CLAIMED = "claimed"
    STOPPED = "stopped"
    EXPIRED = "expired"
    DISCONNECTED = "disconnected"
    DUPLICATE = "duplicate"


@dataclass(frozen=True, slots=True, kw_only=True)
class InteractionDecision:
    """An exact live window identity, never an arbitrary execution target."""

    id: UUID
    action: InteractionAction
    prompt: str | None = None

    def __post_init__(self) -> None:
        """Establish decision invariants for both HTTP and direct callers."""
        if type(self.id) is not UUID or type(self.action) is not InteractionAction:
            raise ValueError("Invalid interaction identity or action")
        if self.action is InteractionAction.STOP:
            if self.prompt is not None:
                raise ValueError("Stop cannot carry a prompt")
        elif type(self.prompt) is not str or not 0 < len(self.prompt.strip()) <= MAX_PROMPT:
            raise ValueError("Invalid continuation prompt")

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode the two permitted decision shapes at ingress."""
        match data:
            case {"id": str(key), "action": "stop", **extra} if not extra:
                return cls(id=UUID(key), action=InteractionAction.STOP)
            case {"id": str(key), "action": "continue", "prompt": str(prompt), **extra} if (
                not extra
            ):
                return cls(id=UUID(key), action=InteractionAction.CONTINUE, prompt=prompt.strip())
            case _:
                raise ValueError("Invalid interaction decision")
