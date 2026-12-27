"""Slack notification and operator-decision contracts.

Slack is one notification channel, partitioned like Web Push: this module
owns the bounded message/decision shapes, runtime owns transport, and the
service layer owns allowlist authority and decide routing. A button carries
only an exact live-object identity plus its digest; it never carries a
prompt, command or other execution authority of its own.
"""

import json
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Self
from uuid import UUID

from codex_buddy.domain.approval import ApprovalDecision, ApprovalMethod, ApprovalRequest
from codex_buddy.domain.errors import DomainError, ErrorSemantics, FailureKind, RecoveryPolicy
from codex_buddy.domain.interaction import DEFAULT_CONTINUATION_PROMPT, InteractionAction


# The button prompt is the canonical default continuation prompt.
CONTINUE_PROMPT = DEFAULT_CONTINUATION_PROMPT
MAX_SLACK_USERS = 32
_CHANNEL = re.compile(r"[CG][A-Z0-9]{2,31}")
_USER = re.compile(r"[UW][A-Z0-9]{2,31}")
_NODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_TOKEN = re.compile(r"\S{10,512}")


class SlackError(DomainError):
    """Malformed Slack configuration, message or callback shape."""

    semantics = ErrorSemantics(FailureKind.MALFORMED, 400, False, RecoveryPolicy.TERMINAL)


class SlackAuthorityError(SlackError):
    """A Slack actor or channel is not authorized to decide."""

    semantics = ErrorSemantics(FailureKind.AUTHORITY, 403, False, RecoveryPolicy.OPERATOR_ACTION)


class SlackConflict(SlackError):
    """A valid Slack decision conflicts with the live object's state."""

    semantics = ErrorSemantics(FailureKind.CONFLICT, 409, False, RecoveryPolicy.OPERATOR_ACTION)


@dataclass(frozen=True, slots=True, kw_only=True)
class SlackConfig:
    """Single-node Slack deployment binding; disabled unless explicitly enabled.

    Tokens may live in the local TOML for development convenience (the
    owner's explicit choice); environment values override them at load so
    moving them out of the file later is a config edit, not a code change.
    """

    enabled: bool = False
    node_name: str = ""
    channel_id: str = ""
    allowed_users: tuple[str, ...] = ()
    bot_token: str = field(default="", repr=False)
    app_token: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        """Reject malformed shapes even when the channel is disabled."""
        if type(self.enabled) is not bool:
            raise SlackError("Slack enabled must be a boolean")
        if self.node_name and not _NODE.fullmatch(self.node_name):
            raise SlackError("Invalid Slack node_name")
        if self.channel_id and not _CHANNEL.fullmatch(self.channel_id):
            raise SlackError("Invalid Slack channel_id")
        if (
            type(self.allowed_users) is not tuple
            or len(self.allowed_users) > MAX_SLACK_USERS
            or len(set(self.allowed_users)) != len(self.allowed_users)
            or any(
                type(user) is not str or not _USER.fullmatch(user) for user in self.allowed_users
            )
        ):
            raise SlackError("Invalid Slack allowed_users")
        for token in (self.bot_token, self.app_token):
            if token and (type(token) is not str or not _TOKEN.fullmatch(token)):
                raise SlackError("Invalid Slack token")

    def validate_enabled(self) -> None:
        """Fail closed: an enabled channel needs its full decision boundary."""
        if not self.enabled:
            return
        if not self.node_name or not self.channel_id or not self.allowed_users:
            raise SlackError("Slack requires node_name, channel_id and allowed_users")
        if not self.bot_token.startswith("xoxb-") or not self.app_token.startswith("xapp-"):
            raise SlackError("Slack requires bot (xoxb-) and app-level (xapp-) tokens")
        if self.bot_token == self.app_token:
            raise SlackError("Slack bot and app tokens must differ")


def decode_slack_config(
    raw: object,
    *,
    bot_token_env: str | None = None,
    app_token_env: str | None = None,
) -> SlackConfig:
    """Decode the [slack] table strictly; environment tokens override TOML."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise SlackError("[slack] must be a table")
    known = {"enabled", "node_name", "channel_id", "allowed_users", "bot_token", "app_token"}
    if set(raw) - known:
        raise SlackError("Unknown [slack] keys")
    allowed = raw.get("allowed_users", [])
    if not isinstance(allowed, list) or any(type(user) is not str for user in allowed):
        raise SlackError("Slack allowed_users must be an array of user IDs")
    values: dict[str, object] = {}
    for key in ("enabled", "node_name", "channel_id", "bot_token", "app_token"):
        if key in raw:
            values[key] = raw[key]
    for key in ("node_name", "channel_id", "bot_token", "app_token"):
        if key in values and type(values[key]) is not str:
            raise SlackError(f"Slack {key} must be a string")
    if bot_token_env is not None:
        values["bot_token"] = bot_token_env
    if app_token_env is not None:
        values["app_token"] = app_token_env
    return SlackConfig(allowed_users=tuple(allowed), **values)


class SlackDecisionKind(StrEnum):
    """The two live objects a Slack button may decide."""

    INTERACTION = "interaction"
    APPROVAL = "approval"


@dataclass(frozen=True, slots=True, kw_only=True)
class SlackDecisionBinding:
    """Exact live-object identity plus digest, encoded into a button action_id."""

    kind: SlackDecisionKind
    action: str
    id: UUID
    digest: str

    def __post_init__(self) -> None:
        """Only the four modeled decisions exist; anything else is malformed."""
        valid = {
            SlackDecisionKind.INTERACTION: {item.value for item in InteractionAction},
            SlackDecisionKind.APPROVAL: {item.value for item in ApprovalDecision},
        }
        if (
            not isinstance(self.kind, SlackDecisionKind)
            or self.action not in valid[self.kind]
            or type(self.id) is not UUID
            or not _DIGEST.fullmatch(self.digest)
        ):
            raise SlackError("Invalid Slack decision binding")

    @property
    def action_id(self) -> str:
        """Encode the binding; Slack caps action_id at 255 characters."""
        return f"buddy:{self.kind}:{self.action}:{self.id}:{self.digest}"

    @classmethod
    def from_action_id(cls, value: object) -> Self:
        """Decode one button action_id, rejecting every other shape."""
        if type(value) is not str:
            raise SlackError("Invalid Slack action")
        parts = value.split(":")
        if len(parts) != 5 or parts[0] != "buddy":
            raise SlackError("Invalid Slack action")
        try:
            return cls(
                kind=SlackDecisionKind(parts[1]),
                action=parts[2],
                id=UUID(parts[3]),
                digest=parts[4],
            )
        except ValueError as exc:
            if isinstance(exc, SlackError):
                raise
            raise SlackError("Invalid Slack action") from exc


@dataclass(frozen=True, slots=True, kw_only=True)
class SlackMessage:
    """One bounded Block Kit message; text is the notification fallback."""

    text: str
    blocks: tuple[dict[str, object], ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class SlackMessageRef:
    """Where a posted message lives, for later outcome updates."""

    channel_id: str
    ts: str


@dataclass(frozen=True, slots=True, kw_only=True)
class SlackCallback:
    """One decoded block_actions click; authority is checked by the service."""

    user_id: str
    channel_id: str
    message_ts: str
    binding: SlackDecisionBinding


def decode_callback(payload: object) -> SlackCallback | None:
    """Decode a block_actions payload; other interactive types are ignored.

    Returns None for well-formed non-decision payloads (shortcuts, view
    submissions) so the transport can ack and drop them; malformed decision
    shapes raise SlackError.
    """
    if not isinstance(payload, dict):
        raise SlackError("Invalid Slack payload")
    if payload.get("type") != "block_actions":
        return None
    user = payload.get("user")
    channel = payload.get("channel")
    message = payload.get("message")
    actions = payload.get("actions")
    if (
        not isinstance(user, dict)
        or not isinstance(channel, dict)
        or not isinstance(message, dict)
        or not isinstance(actions, list)
        or len(actions) != 1
        or not isinstance(actions[0], dict)
    ):
        raise SlackError("Invalid Slack callback")
    user_id, channel_id, ts = user.get("id"), channel.get("id"), message.get("ts")
    if (
        type(user_id) is not str
        or not _USER.fullmatch(user_id)
        or type(channel_id) is not str
        or not _CHANNEL.fullmatch(channel_id)
        or type(ts) is not str
        or not ts
        or len(ts) > 64
    ):
        raise SlackError("Invalid Slack callback identity")
    return SlackCallback(
        user_id=user_id,
        channel_id=channel_id,
        message_ts=ts,
        binding=SlackDecisionBinding.from_action_id(actions[0].get("action_id")),
    )


def _binding(
    kind: SlackDecisionKind, action: str, identity: UUID, digest: str
) -> SlackDecisionBinding:
    return SlackDecisionBinding(kind=kind, action=action, id=identity, digest=digest)


def _escape(text: str) -> str:
    """Neutralize mrkdwn control characters in operator-visible values."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _section(text: str) -> dict[str, object]:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text[:2900]}}


def _buttons(*buttons: tuple[str, SlackDecisionBinding, str]) -> dict[str, object]:
    return {
        "type": "actions",
        "elements": [
            {
                "type": "button",
                "text": {"type": "plain_text", "text": label},
                "action_id": binding.action_id,
                "style": style,
            }
            for label, binding, style in buttons
        ],
    }


def interaction_message(
    node_name: str,
    interaction_id: UUID,
    digest: str,
    *,
    session_id: str,
    expires_at: str,
) -> SlackMessage:
    """Build the Stop-window decision message.

    Continue carries the fixed CONTINUE_PROMPT: a button cannot collect a
    free-text prompt, so the message states exactly what Continue sends.
    """
    text = f"[{node_name}] Codex is waiting for a continuation decision."
    return SlackMessage(
        text=text,
        blocks=(
            _section(
                f"*[{_escape(node_name)}] Codex is waiting for a continuation decision*\n"
                f"Session `{_escape(session_id[:64])}` · expires {expires_at}\n"
                f"Continue sends: “{CONTINUE_PROMPT}”"
            ),
            _buttons(
                (
                    "Continue",
                    _binding(
                        SlackDecisionKind.INTERACTION,
                        InteractionAction.CONTINUE.value,
                        interaction_id,
                        digest,
                    ),
                    "primary",
                ),
                (
                    "Allow stop",
                    _binding(
                        SlackDecisionKind.INTERACTION,
                        InteractionAction.STOP.value,
                        interaction_id,
                        digest,
                    ),
                    "danger",
                ),
            ),
        ),
    )


def _approval_summary(request: ApprovalRequest) -> str:
    """Bounded operator context; the exact payload stays in Buddy's review UI."""
    try:
        params = json.loads(request.payload)
    except ValueError:
        params = {}
    if not isinstance(params, dict):
        params = {}
    lines = [f"Method `{request.method.value}`"]
    reason = params.get("reason")
    if isinstance(reason, str) and reason.strip():
        lines.append(f"Reason: {_escape(reason.strip()[:300])}")
    if request.method is ApprovalMethod.COMMAND:
        command = params.get("command")
        if isinstance(command, str) and command.strip():
            lines.append(f"Command: `{_escape(command.strip()[:500])}`")
        cwd = params.get("cwd")
        if isinstance(cwd, str) and cwd.strip():
            lines.append(f"Directory: `{_escape(cwd.strip()[:200])}`")
    elif request.method is ApprovalMethod.FILE:
        root = params.get("grantRoot")
        if isinstance(root, str) and root.strip():
            lines.append(f"Grant root: `{_escape(root.strip()[:200])}`")
    elif request.method is ApprovalMethod.PERMISSION:
        permissions = params.get("permissions")
        if isinstance(permissions, dict) and permissions:
            keys = ", ".join(sorted(str(key)[:40] for key in permissions))
            lines.append(f"Permissions: {_escape(keys[:200])}")
    if request.accept_error:
        lines.append(f"Accept unavailable: {_escape(request.accept_error[:200])}")
    return "\n".join(lines)


def approval_message(
    node_name: str,
    approval_id: UUID,
    request: ApprovalRequest,
    *,
    expires_in: int,
) -> SlackMessage:
    """Build the approval decision message; decline-only when accept is barred."""
    buttons: list[tuple[str, SlackDecisionBinding, str]] = []
    if request.accept_error is None:
        buttons.append(
            (
                "Approve",
                _binding(
                    SlackDecisionKind.APPROVAL,
                    ApprovalDecision.ACCEPT.value,
                    approval_id,
                    request.digest,
                ),
                "primary",
            )
        )
    buttons.append(
        (
            "Decline",
            _binding(
                SlackDecisionKind.APPROVAL,
                ApprovalDecision.DECLINE.value,
                approval_id,
                request.digest,
            ),
            "danger",
        )
    )
    return SlackMessage(
        text=f"[{node_name}] Codex approval requested.",
        blocks=(
            _section(
                f"*[{_escape(node_name)}] Codex approval requested*\n"
                f"{_approval_summary(request)}\n"
                f"Thread `{_escape(request.thread_id[:64])}` · expires in {expires_in}s"
            ),
            _buttons(*buttons),
        ),
    )


def outcome_message(node_name: str, title: str, detail: str) -> SlackMessage:
    """Terminal replacement for a decision message: outcome, no buttons."""
    return SlackMessage(
        text=f"[{node_name}] {title}",
        blocks=(_section(f"*[{_escape(node_name)}] {_escape(title)}*\n{_escape(detail)}"),),
    )
