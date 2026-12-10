"""Live Stop window and authenticated decision contracts."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Self
from uuid import UUID


class InteractionAction(StrEnum):
    """A remote operator may continue or allow native Stop."""

    CONTINUE = "continue"
    STOP = "stop"


@dataclass(frozen=True, slots=True, kw_only=True)
class InteractionDecision:
    """An exact live window identity, never an arbitrary execution target."""

    id: UUID
    action: InteractionAction
    prompt: str | None = None

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode the two permitted decision shapes at ingress."""
        match data:
            case {"id": str(key), "action": "stop", **extra} if not extra:
                return cls(id=UUID(key), action=InteractionAction.STOP)
            case {"id": str(key), "action": "continue", "prompt": str(prompt), **extra} if (
                not extra and 0 < len(prompt.strip()) <= 16000
            ):
                return cls(id=UUID(key), action=InteractionAction.CONTINUE, prompt=prompt.strip())
            case _:
                raise ValueError("Invalid interaction decision")
