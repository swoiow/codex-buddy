"""Typed controls for an explicitly owned, connected Codex thread."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, Self

from .errors import TurnConflict
from .wire import project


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
            or not self.thread_id
            or not self.turn_id
        ):
            raise TurnConflict("Thread and turn identifiers required")
        if not isinstance(self.action, TurnAction):
            raise TurnConflict("Unsupported turn control")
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


class TurnConnection(Protocol):
    """Minimal native connection capability consumed by turn controls."""

    busy: bool
    active_turn: str | None

    async def request(self, method: str, params: dict[str, object]) -> object:
        """Send a native request and return its correlated result."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveThread:
    """An immutable observation of one owned runtime connection."""

    thread_id: str
    busy: bool
    active_turn: str | None


class ThreadConnections:
    """Track live connection owners without creating a second dispatch engine."""

    def __init__(self) -> None:
        """Initialize the single registry of owned live connections."""
        self._connections: dict[str, TurnConnection] = {}

    def attach(self, thread_id: str, rpc: TurnConnection) -> None:
        """Register at most one connection per owned thread."""
        if thread_id in self._connections:
            raise RuntimeError("Thread already connected")
        self._connections[thread_id] = rpc

    def detach(self, thread_id: str, rpc: TurnConnection) -> None:
        """Remove only the connection that still owns this entry."""
        if self._connections.get(thread_id) is rpc:
            self._connections.pop(thread_id)

    def get(self, thread_id: str) -> TurnConnection:
        """Resolve an owned connected thread or reject the operation."""
        rpc = self._connections.get(thread_id)
        if rpc is None:
            raise TurnConflict("Thread is not connected")
        return rpc

    def snapshots(self) -> tuple[LiveThread, ...]:
        """Observe owned live state without exposing connection handles."""
        return tuple(
            LiveThread(thread_id=key, busy=rpc.busy, active_turn=rpc.active_turn)
            for key, rpc in self._connections.items()
        )

    def list(self) -> list[dict[str, object]]:
        """Project the established external response shape."""
        return project(self.snapshots())


async def control_turn(connections: ThreadConnections, command: TurnCommand) -> object:
    """Steer or interrupt exactly one observed active turn."""
    rpc = connections.get(command.thread_id)
    if not rpc.busy or rpc.active_turn != command.turn_id:
        raise TurnConflict("Active turn changed; refresh before issuing a new command")
    if command.action is TurnAction.STEER:
        return await rpc.request(
            "turn/steer",
            {
                "threadId": command.thread_id,
                "expectedTurnId": command.turn_id,
                "input": [{"type": "text", "text": command.text}],
            },
        )
    return await rpc.request(
        "turn/interrupt", {"threadId": command.thread_id, "turnId": command.turn_id}
    )
