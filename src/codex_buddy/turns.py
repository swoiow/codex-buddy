"""Typed controls for an explicitly owned, connected Codex thread."""

from .errors import TurnConflict


class ThreadConnections:
    """Track live connection owners without creating a second dispatch engine."""

    def __init__(self):
        """Initialize a live registry; the durable job ledger remains authoritative."""
        self._connections = {}

    def attach(self, thread_id, rpc):
        """Register at most one connection per owned thread."""
        if thread_id in self._connections:
            raise RuntimeError("Thread already connected")
        self._connections[thread_id] = rpc

    def detach(self, thread_id, rpc):
        """Remove only the connection that still owns this entry."""
        if self._connections.get(thread_id) is rpc:
            self._connections.pop(thread_id)

    def get(self, thread_id):
        """Resolve an owned connected thread or reject the operation."""
        rpc = self._connections.get(thread_id)
        if rpc is None:
            raise TurnConflict("Thread is not connected")
        return rpc

    def list(self):
        """Project owned live state; never expose other App Server sessions."""
        return [
            {"thread_id": key, "busy": rpc.busy, "active_turn": rpc.active_turn}
            for key, rpc in self._connections.items()
        ]


async def control_turn(connections, thread_id, turn_id, action, text=None):
    """Steer or interrupt exactly one observed active turn."""
    if not isinstance(thread_id, str) or not isinstance(turn_id, str) or not turn_id:
        raise TurnConflict("Thread and turn identifiers required")
    rpc = connections.get(thread_id)
    if not rpc.busy or rpc.active_turn != turn_id:
        raise TurnConflict("Active turn changed; refresh before issuing a new command")
    if action == "steer":
        if not isinstance(text, str) or not 0 < len(text.strip()) <= 16000:
            raise TurnConflict("Invalid steering input")
        return await rpc.request(
            "turn/steer",
            {
                "threadId": thread_id,
                "expectedTurnId": turn_id,
                "input": [{"type": "text", "text": text}],
            },
        )
    if action == "interrupt":
        return await rpc.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id})
    raise TurnConflict("Unsupported turn control")
