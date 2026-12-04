"""Explicit App Server request policy, independent of transport availability."""

# Source: supplied Codex WebSocket API inventory, 2026-12-02.
# A stable protocol method is not automatically an authorized Buddy capability.
SESSION_REQUESTS = frozenset({"initialize", "thread/resume"})
READ_REQUESTS = frozenset({"thread/items/list"})
WRITE_REQUESTS = frozenset({"turn/start", "turn/steer", "turn/interrupt"})
READ_CANDIDATES = frozenset(
    {
        "server/diagnostics",
        "thread/list",
        "thread/loaded/list",
        "thread/read",
        "thread/turns/list",
        "thread/items/list",
        "thread/goal/get",
        "hooks/list",
        "model/list",
        "mcpServerStatus/list",
    }
)


def require_request(method: str, *, write_enabled: bool) -> None:
    """Reject all RPC methods outside the currently implemented capability set."""
    if method in SESSION_REQUESTS or method in READ_REQUESTS:
        return
    if write_enabled and method in WRITE_REQUESTS:
        return
    raise ValueError("App Server request is not enabled by Buddy policy")
