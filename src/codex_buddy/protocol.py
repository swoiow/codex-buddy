"""Explicit App Server request policy, independent of transport availability."""

from .workspaces import canonical_root


# Source: supplied Codex WebSocket API inventory, 2026-12-02.
# A stable protocol method is not automatically an authorized Buddy capability.
SESSION_REQUESTS = frozenset({"initialize", "thread/resume"})
READ_REQUESTS = frozenset({"thread/items/list", "model/list"})
WRITE_REQUESTS = frozenset({"thread/start", "turn/start", "turn/steer", "turn/interrupt"})
READ_CANDIDATES = frozenset(
    {
        "server/diagnostics",
        "thread/list",
        "thread/loaded/list",
        "thread/read",
        "thread/turns/list",
        "thread/goal/get",
        "hooks/list",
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


def verify_readonly_thread(response):
    """Require the App Server to report the requested restricted execution posture."""
    sandbox = response.get("sandbox")
    if (
        response.get("approvalPolicy") != "never"
        or not isinstance(sandbox, dict)
        or sandbox.get("type") != "readOnly"
        or sandbox.get("networkAccess") is not False
    ):
        raise ValueError("App Server did not confirm read-only/no-escalation policy")
    thread = response.get("thread")
    if not isinstance(thread, dict) or not isinstance(thread.get("id"), str):
        raise ValueError("Missing thread identifier")
    return thread


def verify_native_thread(response, workspace):
    """Check workspace identity without substituting a Buddy permission policy."""
    thread = response.get("thread")
    if (
        not isinstance(thread, dict)
        or not isinstance(thread.get("id"), str)
        or canonical_root(response.get("cwd")) != workspace
        or not isinstance(response.get("sandbox"), dict)
        or response.get("approvalPolicy") is None
    ):
        raise ValueError("App Server did not confirm the native workspace thread")
    return thread
