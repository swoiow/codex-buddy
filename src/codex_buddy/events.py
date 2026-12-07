"""Strict event projection; no tool arguments, environment or transcript paths."""

from datetime import UTC, datetime
from uuid import UUID, uuid7


HOOKS = frozenset(
    {
        "SessionStart",
        "SessionEnd",
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "SubagentStart",
        "SubagentStop",
        "Stop",
        "Interrupt",
        "PermissionRequest",
        "PreCompact",
        "PostCompact",
        "PreModelRequest",
        "PostModelRequest",
    }
)
FIELDS = ("session_id", "turn_id", "agent_id", "agent_type", "tool_name", "model")
TEXT_FIELDS = ("prompt", "last_assistant_message", "delta")


def project_hook(
    raw: object, capture_text: bool = False, event_id: UUID | None = None
) -> dict[str, object]:
    """Project a Codex hook payload onto the permitted event fields."""
    if not isinstance(raw, dict) or raw.get("hook_event_name") not in HOOKS:
        raise ValueError("unsupported hook")
    event = {
        "id": str(event_id if event_id is not None else uuid7()),
        "source": "hook",
        "kind": raw["hook_event_name"],
        "at": datetime.now(UTC).isoformat(),
    }
    for key in FIELDS:
        value = raw.get(key)
        if isinstance(value, str):
            event[key] = value[:256]
    if not event.get("session_id"):
        raise ValueError("missing session")
    if capture_text:
        for key in TEXT_FIELDS:
            if isinstance(raw.get(key), str):
                event[key] = raw[key][:16000]
    match raw.get("stop_hook_active"):
        case True | False as active:
            event["stop_hook_active"] = active
    return event


def validate_hook(event, capture_text=False):
    """Validate an incoming hook envelope and reapply capture policy."""
    if not isinstance(event, dict) or event.get("source") != "hook":
        raise ValueError("invalid hook envelope")
    raw = {**event, "hook_event_name": event.get("kind")}
    if not isinstance(event.get("id"), str):
        raise ValueError("missing event id")
    return project_hook(raw, capture_text, UUID(event["id"]))
