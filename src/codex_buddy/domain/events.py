"""Strict event projection; no tool arguments, environment or transcript paths."""

import re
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

_SECRET_PATTERNS = (
    re.compile(
        r"(?i)\b(bearer|api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret)\b(\s*[:=]\s*|\s+)[^\s,;]+"
    ),
    re.compile(r"\b(?:sk|xox[baprs]|gh[pousr])-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?i)([a-z][a-z0-9+.-]*://)[^/@\s]+@"),
)
_URL_QUERY = re.compile(r"(?i)(https?://[^\s?#]+)\?[^\s#]+")
_CONTROL = re.compile(r"[^\S\n]+")


def _safe_error_text(value: object, limit: int = 2000) -> str | None:
    """Bound one native error string and strip credential-shaped fragments.

    Error text is operator-facing evidence, not transcript capture. Paths and
    provider wording remain useful, but credentials, URL userinfo/query data,
    and control characters never belong in the ledger or a notification.
    """
    if not isinstance(value, str):
        return None
    text = "".join(ch if ch in "\n\t" or ord(ch) >= 32 else " " for ch in value)
    text = _SECRET_PATTERNS[0].sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", text)
    text = _SECRET_PATTERNS[1].sub("[redacted]", text)
    text = _SECRET_PATTERNS[2].sub(r"\1[redacted]@", text)
    text = _URL_QUERY.sub(r"\1?[redacted]", text)
    text = "\n".join(_CONTROL.sub(" ", line).strip() for line in text.splitlines())
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:limit] or None


def _safe_error_info(value: object) -> str | None:
    """Project CodexErrorInfo's string/object variants to one bounded label."""
    if isinstance(value, str):
        return _safe_error_text(value, 128)
    if not isinstance(value, dict) or len(value) != 1:
        return None
    name, detail = next(iter(value.items()))
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,127}", name):
        return None
    if isinstance(detail, dict):
        status = detail.get("httpStatusCode")
        if type(status) is int and 100 <= status <= 599:
            return f"{name} (HTTP {status})"
        kind = detail.get("turnKind")
        if isinstance(kind, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,63}", kind):
            return f"{name} ({kind})"
    return name


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnError:
    """Bounded native turn failure reason safe for ledger and operator UI."""

    message: str
    info: str | None = None

    @classmethod
    def from_payload(cls, value: object) -> "TurnError | None":
        """Decode TurnError defensively; malformed shapes degrade to no detail."""
        if not isinstance(value, dict):
            return None
        parts = [_safe_error_text(value.get("message"))]
        details = _safe_error_text(value.get("additionalDetails"))
        if details and details not in parts:
            parts.append(details)
        misalignment = value.get("misalignment")
        if isinstance(misalignment, dict):
            explanation = _safe_error_text(misalignment.get("detailedExplanation"))
            if explanation and explanation not in parts:
                parts.append(explanation)
        message = "\n".join(part for part in parts if part)[:2000].strip()
        if not message:
            return None
        return cls(message=message, info=_safe_error_info(value.get("codexErrorInfo")))


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnUsage:
    """Per-turn token usage from thread/tokenUsage/updated.

    ``input_tokens``/``output_tokens`` describe the turn's last model
    response, so input against ``context_window`` is context occupancy;
    ``total_tokens`` is cumulative thread usage at that point. Recorded
    now so a future context-threshold compaction trigger has its signal;
    nothing acts on it yet.
    """

    input_tokens: int
    output_tokens: int
    total_tokens: int
    context_window: int | None = None

    @classmethod
    def from_payload(cls, value: object) -> "TurnUsage | None":
        """Decode tokenUsage defensively; malformed shapes yield None."""
        if not isinstance(value, dict):
            return None
        last, total = value.get("last"), value.get("total")
        if not isinstance(last, dict) or not isinstance(total, dict):
            return None

        def count(source: dict, key: str) -> int | None:
            number = source.get(key)
            return number if type(number) is int and 0 <= number <= 10**12 else None

        input_tokens = count(last, "inputTokens")
        output_tokens = count(last, "outputTokens")
        total_tokens = count(total, "totalTokens")
        if input_tokens is None or output_tokens is None or total_tokens is None:
            return None
        window = value.get("modelContextWindow")
        return cls(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            context_window=window if type(window) is int and 0 < window <= 10**9 else None,
        )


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
    error_message: str | None = None
    error_info: str | None = None
    error_will_retry: bool | None = None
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
        if any(
            value is not None and type(value) is not str
            for value in (self.error_message, self.error_info)
        ) or self.error_will_retry not in (None, True, False):
            raise ValueError("Invalid event error detail")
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
