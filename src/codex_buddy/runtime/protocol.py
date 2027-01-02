"""Explicit App Server request policy, independent of transport availability."""

from dataclasses import dataclass
from typing import Self

from codex_buddy.domain.errors import PolicyAuthorityError, WorkspaceError
from codex_buddy.domain.turns import NativePermissionProfile
from codex_buddy.domain.workspaces import canonical_root
from codex_buddy.runtime.errors import RuntimeProtocolError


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
    raise PolicyAuthorityError("App Server request is not enabled by Buddy policy")


@dataclass(frozen=True, slots=True)
class ThreadSnapshot:
    """Validated native thread identity and conservative readiness projection."""

    id: str
    busy: bool

    @classmethod
    def from_response(cls, response: object) -> Self:
        """Decode once at the untrusted App Server boundary; unknown means busy."""
        if not isinstance(response, dict):
            raise RuntimeProtocolError("Invalid thread response")
        thread = response.get("thread")
        if not isinstance(thread, dict):
            raise RuntimeProtocolError("Missing thread")
        key = thread.get("id")
        if not isinstance(key, str) or not 0 < len(key) <= 256:
            raise RuntimeProtocolError("Missing or invalid thread identifier")
        status = thread.get("status")
        busy = not isinstance(status, dict) or status.get("type") != "idle"
        return cls(id=key, busy=busy)


def verify_readonly_thread(response: object) -> ThreadSnapshot:
    """Require the App Server to report the requested restricted execution posture."""
    thread = ThreadSnapshot.from_response(response)
    sandbox = response.get("sandbox")
    if (
        response.get("approvalPolicy") != "never"
        or not isinstance(sandbox, dict)
        or sandbox.get("type") != "readOnly"
        or sandbox.get("networkAccess") is not False
    ):
        raise RuntimeProtocolError("App Server did not confirm read-only/no-escalation policy")
    return thread


def verify_native_thread(response: object, workspace: str) -> ThreadSnapshot:
    """Check workspace identity without substituting a Buddy permission policy."""
    thread = ThreadSnapshot.from_response(response)
    try:
        cwd = canonical_root(response.get("cwd"))
    except WorkspaceError as exc:
        raise RuntimeProtocolError("Invalid native workspace response") from exc
    if (
        cwd != workspace
        or not isinstance(response.get("sandbox"), dict)
        or response.get("approvalPolicy") is None
    ):
        raise RuntimeProtocolError("App Server did not confirm the native workspace thread")
    return thread


def read_permission_profile(response: object) -> NativePermissionProfile | None:
    """Decode optional provenance without changing native authorization decisions."""
    if not isinstance(response, dict):
        return None
    profile = response.get("activePermissionProfile")
    if not isinstance(profile, dict):
        return None
    key, parent = profile.get("id"), profile.get("extends")
    if (
        not isinstance(key, str)
        or not 0 < len(key) <= 200
        or not key.isprintable()
        or (
            parent is not None
            and (
                not isinstance(parent, str)
                or not 0 < len(parent) <= 200
                or not parent.isprintable()
            )
        )
    ):
        return None
    return NativePermissionProfile(id=key, extends=parent)


@dataclass(frozen=True, slots=True, kw_only=True)
class RpcResponse:
    """One correlated response, retaining the distinction between error and result."""

    id: str | int
    result: object
    error: object
    rejected: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class RpcServerRequest:
    """Native request requiring a correlated client response."""

    id: str | int
    method: str
    params: object


@dataclass(frozen=True, slots=True, kw_only=True)
class RpcNotification:
    """Native notification carrying no correlation ID."""

    method: str
    params: dict[str, object]


type RpcEnvelope = RpcResponse | RpcServerRequest | RpcNotification


def decode_envelope(data: object) -> RpcEnvelope | None:
    """Classify untrusted frames once; ignore unsupported uncorrelated notifications."""
    if not isinstance(data, dict):
        raise RuntimeProtocolError("Invalid RPC envelope")
    if "id" in data:
        key = data["id"]
        if type(key) not in (str, int):
            raise RuntimeProtocolError("Invalid RPC correlation ID")
        has_result, has_error = "result" in data, "error" in data
        if "method" in data:
            method = data["method"]
            if not isinstance(method, str) or not method or has_result or has_error:
                raise RuntimeProtocolError("Invalid native request envelope")
            return RpcServerRequest(id=key, method=method, params=data.get("params"))
        if has_result == has_error:
            raise RuntimeProtocolError("Response must have exactly one result or error")
        if has_error:
            error = data["error"]
            if (
                not isinstance(error, dict)
                or type(error.get("code")) is not int
                or not isinstance(error.get("message"), str)
            ):
                raise RuntimeProtocolError("Malformed native error response")
        return RpcResponse(
            id=key,
            result=data.get("result"),
            error=data.get("error"),
            rejected=has_error,
        )
    method = data.get("method")
    params = data.get("params", {})
    if not isinstance(method, str) or not method or not isinstance(params, dict):
        return None
    return RpcNotification(method=method, params=params)
