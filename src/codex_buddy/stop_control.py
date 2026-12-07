"""The native Stop signal and a one-shot continuation authorization."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from .jobs import Jobs, render_prompt


@dataclass(frozen=True, slots=True, kw_only=True)
class StopSignal:
    """An exact native session/turn pair and recursion guard."""

    session_id: str
    turn_id: str
    already_continued: bool

    @classmethod
    def from_native(cls, data: object) -> Self:
        """Decode a Codex Stop hook; reject missing or malformed identities."""
        match data:
            case {
                "hook_event_name": "Stop",
                "session_id": str(session),
                "turn_id": str(turn),
                "stop_hook_active": True | False as active,
            } if 0 < len(session) <= 256 and 0 < len(turn) <= 256:
                return cls(session_id=session, turn_id=turn, already_continued=active)
            case _:
                raise ValueError("Invalid Stop signal")

    @classmethod
    def from_event(cls, event: object) -> Self:
        """Decode the authenticated Buddy hook envelope without guessing the guard."""
        match event:
            case {
                "source": "hook",
                "kind": "Stop",
                "session_id": str(session),
                "turn_id": str(turn),
                "stop_hook_active": True | False as active,
            } if 0 < len(session) <= 256 and 0 < len(turn) <= 256:
                return cls(session_id=session, turn_id=turn, already_continued=active)
            case _:
                raise ValueError("Invalid Stop event")


class StopDisposition(StrEnum):
    """Allow native stop or request one authorized continuation."""

    ALLOW = "allow"
    CONTINUE = "block"


@dataclass(frozen=True, slots=True, kw_only=True)
class StopReply:
    """Native Stop output, never a claim that Codex has acknowledged delivery."""

    disposition: StopDisposition = StopDisposition.ALLOW
    reason: str | None = None

    def __post_init__(self) -> None:
        """Enforce an empty allow or a bounded explicit continuation prompt."""
        if self.disposition is StopDisposition.CONTINUE:
            if not self.reason or not self.reason.strip() or len(self.reason) > 64000:
                raise ValueError("Invalid continuation prompt")
        elif self.reason is not None:
            raise ValueError("Allowing stop cannot supply a continuation prompt")

    @classmethod
    def from_response(cls, data: object) -> Self:
        """Decode only the supported native responses."""
        match data:
            case {} as empty if not empty:
                return cls()
            case {"decision": "block", "reason": str(reason), **extra} if not extra:
                return cls(disposition=StopDisposition.CONTINUE, reason=reason)
            case _:
                raise ValueError("Invalid Stop response")

    def to_dict(self) -> dict[str, object]:
        """Adapt the semantic decision to Codex's exact JSON output contract."""
        if self.disposition is StopDisposition.ALLOW:
            return {}
        return {"decision": self.disposition, "reason": self.reason}


def decide_continuation(
    signal: StopSignal,
    jobs: Jobs,
    *,
    managed: bool,
    role_prompts: Mapping[str, str],
) -> StopReply:
    """Use the durable ledger to authorize at most one continuation for this turn."""
    if signal.already_continued or managed:
        return StopReply()
    job = jobs.claim(signal.session_id, "hook", signal.turn_id)
    if job is None:
        return StopReply()
    # @AI: Native Stop output is not a delivery acknowledgement. Never retry uncertainty.
    jobs.uncertain(job["id"])
    return StopReply(
        disposition=StopDisposition.CONTINUE,
        reason=render_prompt(job, jobs.handoff(job), role_prompts=role_prompts),
    )
