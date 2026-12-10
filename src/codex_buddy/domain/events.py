"""Strict event projection; no tool arguments, environment or transcript paths."""

from dataclasses import dataclass, fields
from datetime import UTC, datetime
from enum import StrEnum
from typing import Self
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


class EventSource(StrEnum):
    """Origin of an observed event."""

    HOOK = "hook"
    APP_SERVER = "app-server"
    BUDDY = "buddy"


@dataclass(frozen=True, slots=True, kw_only=True)
class Event:
    """Bounded observation; absent fields remain absent on the wire."""

    id: UUID
    source: EventSource
    kind: str
    session_id: str
    at: str
    turn_id: str | None = None
    agent_id: str | None = None
    agent_type: str | None = None
    tool_name: str | None = None
    model: str | None = None
    prompt: str | None = None
    last_assistant_message: str | None = None
    delta: str | None = None
    stop_hook_active: bool | None = None
    status: str | None = None
    item_id: str | None = None
    item_type: str | None = None
    expires_at: str | None = None
    # Buddy interaction binding: the exact Stop observation a window was
    # opened for, and a digest of the context text the operator is shown.
    # Hook ingress projection never populates these; only Buddy does.
    observation_id: UUID | None = None
    context_digest: str | None = None

    def __post_init__(self) -> None:
        """Ensure an observation has a valid identity and nonempty kind/session."""
        if type(self.id) is not UUID or not isinstance(self.source, EventSource):
            raise ValueError("Invalid event identity")
        if self.observation_id is not None and type(self.observation_id) is not UUID:
            raise ValueError("Invalid observation identity")
        if self.context_digest is not None and type(self.context_digest) is not str:
            raise ValueError("Invalid context digest")
        if (
            not isinstance(self.kind, str)
            or not self.kind
            or not isinstance(self.session_id, str)
            or not self.session_id
        ):
            raise ValueError("Invalid event kind or session")

    def to_dict(self) -> dict[str, object]:
        """Preserve the existing sparse flat envelope."""
        return {
            field.name: value
            for field in fields(self)
            if (value := getattr(self, field.name)) is not None
        }

    @classmethod
    def from_record(cls, data: object) -> Self:
        """Restore persisted metadata without regenerating the timestamp or identity."""
        if not isinstance(data, dict):
            raise ValueError("Invalid persisted event")
        known = {field.name for field in fields(cls)}
        if not set(data) <= known or not {"id", "source"} <= set(data):
            raise ValueError("Invalid persisted event fields")
        try:
            restored = data | {
                "id": UUID(data["id"]) if isinstance(data["id"], str) else data["id"],
                "source": EventSource(data["source"]),
            }
            if isinstance(restored.get("observation_id"), str):
                restored["observation_id"] = UUID(restored["observation_id"])
            return cls(**restored)
        except (ValueError, TypeError) as exc:
            raise ValueError("Invalid persisted event") from exc


def project_hook(
    raw: object,
    capture_text: bool = False,
    event_id: UUID | None = None,
    *,
    at: str | None = None,
) -> Event:
    """Project a Codex hook payload onto the permitted event fields."""
    if not isinstance(raw, dict):
        raise ValueError("unsupported hook")
    kind = raw.get("hook_event_name")
    if not isinstance(kind, str) or kind not in HOOKS:
        raise ValueError("unsupported hook")
    event = {
        "id": event_id if event_id is not None else uuid7(),
        "source": EventSource.HOOK,
        "kind": raw["hook_event_name"],
        "at": at if at is not None else datetime.now(UTC).isoformat(),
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
    return Event(**event)


def validate_hook(event: object, capture_text: bool = False) -> Event:
    """Validate an incoming hook envelope and reapply capture policy."""
    if not isinstance(event, dict) or event.get("source") != "hook":
        raise ValueError("invalid hook envelope")
    raw = {**event, "hook_event_name": event.get("kind")}
    if not isinstance(event.get("id"), str):
        raise ValueError("missing event id")
    try:
        event_id = UUID(event["id"])
    except ValueError as exc:
        raise ValueError("invalid event id") from exc
    at = event.get("at")
    return project_hook(raw, capture_text, event_id, at=at if isinstance(at, str) else None)
