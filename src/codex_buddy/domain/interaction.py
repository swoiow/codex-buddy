"""Live Stop window and authenticated decision contracts."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Self
from uuid import UUID

from codex_buddy.domain.composition import MAX_PROMPT
from codex_buddy.domain.errors import (
    ErrorSemantics,
    FailureKind,
    InteractionError,
    RecoveryPolicy,
)


class InteractionConflict(InteractionError):
    """A valid decision conflicts with the live window's current state."""

    semantics = ErrorSemantics(FailureKind.CONFLICT, 409, False, RecoveryPolicy.OPERATOR_ACTION)


# Sent when Continue carries no operator prompt (Slack buttons, or an
# empty Web prompt). One canonical text so both surfaces mean the same.
DEFAULT_CONTINUATION_PROMPT = "Continue with the current task."


class InteractionSource(StrEnum):
    """Which dispatch path completed the turn a window answers."""

    HOOK = "hook"
    APP_SERVER = "app-server"


class InteractionAction(StrEnum):
    """A remote operator may continue or allow native Stop."""

    CONTINUE = "continue"
    STOP = "stop"


class InteractionEvent(StrEnum):
    """Durable window lifecycle event kinds."""

    OPENED = "interaction.opened"
    CLOSED = "interaction.closed"


class InteractionStatus(StrEnum):
    """State of a native Stop observation or live window."""

    WAITING = "waiting"
    CLAIMED = "claimed"
    STOPPED = "stopped"
    EXPIRED = "expired"
    DISCONNECTED = "disconnected"
    FAILED = "failed"
    DUPLICATE = "duplicate"
    CAPPED = "capped"


@dataclass(frozen=True, slots=True, kw_only=True)
class InteractionDecision:
    """An exact live window identity, never an arbitrary execution target."""

    id: UUID
    action: InteractionAction
    prompt: str = ""

    def __post_init__(self) -> None:
        """Establish decision invariants for both HTTP and direct callers."""
        if type(self.id) is not UUID or type(self.action) is not InteractionAction:
            raise InteractionError("Invalid interaction identity or action")
        if type(self.prompt) is not str:
            raise InteractionError("Invalid continuation prompt")
        if self.action is InteractionAction.STOP:
            if self.prompt:
                raise InteractionError("Stop cannot carry a prompt")
        else:
            # Empty means the canonical default prompt; the decide path
            # substitutes it so the ledger records what actually ran.
            prompt = self.prompt.strip()
            if len(prompt) > MAX_PROMPT:
                raise InteractionError("Invalid continuation prompt")
            object.__setattr__(self, "prompt", prompt)

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode the two permitted decision shapes at ingress."""
        try:
            match data:
                case {"id": str(key), "action": "stop", **extra} if not extra:
                    return cls(id=UUID(key), action=InteractionAction.STOP)
                case {"id": str(key), "action": "continue", **extra} if set(extra) <= {"prompt"}:
                    prompt = extra.get("prompt", "")
                    if not isinstance(prompt, str):
                        raise InteractionError("Invalid interaction decision")
                    return cls(id=UUID(key), action=InteractionAction.CONTINUE, prompt=prompt)
                case _:
                    raise InteractionError("Invalid interaction decision")
        except ValueError as exc:
            # UUID parsing is the only bare ValueError left; modeled errors
            # (a ValueError subclass) pass through unchanged.
            if isinstance(exc, InteractionError):
                raise
            raise InteractionError("Invalid interaction decision") from exc
