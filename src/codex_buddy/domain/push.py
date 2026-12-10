"""Bounded browser Push subscription and delivery policy."""

import base64
import binascii
import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Self
from urllib.parse import urlsplit

from codex_buddy.domain.errors import ErrorSemantics, FailureKind, PushError, RecoveryPolicy
from codex_buddy.domain.events import Event, EventSource
from codex_buddy.domain.interaction import InteractionEvent, InteractionStatus


MAX_PUSH_SUBSCRIPTIONS = 8


class PushConflict(PushError):
    """A valid subscription conflicts with current subscription state or capacity."""

    semantics = ErrorSemantics(FailureKind.CONFLICT, 409, False, RecoveryPolicy.OPERATOR_ACTION)


class Delivery(StrEnum):
    """Provider acceptance is not proof of display on the device."""

    ACCEPTED = "accepted"
    EXPIRED = "expired"
    FAILED = "failed"


PUSH_HOSTS = frozenset(
    {
        "web.push.apple.com",
        "fcm.googleapis.com",
        "updates.push.services.mozilla.com",
    }
)


def validate_endpoint(endpoint: str) -> None:
    """Reject arbitrary origins; redirects are independently disabled by the adapter."""
    if type(endpoint) is not str or not 0 < len(endpoint) <= 2048:
        raise PushError("Invalid push endpoint")
    try:
        url = urlsplit(endpoint)
    except ValueError as exc:
        raise PushError("Invalid push endpoint") from exc
    if (
        url.scheme != "https"
        or url.netloc not in PUSH_HOSTS
        or not url.path.startswith("/")
        or url.path == "/"
        or url.fragment
        or any(ord(char) <= 32 or ord(char) >= 127 for char in endpoint)
    ):
        raise PushError("Unsupported push service")


def decode_key(key: str, size: int) -> bytes:
    """Accept only bounded base64url-encoded browser key material."""
    if type(key) is not str or len(key) > 100 or not re.fullmatch(r"[A-Za-z0-9_-]+", key):
        raise PushError("Invalid push key")
    try:
        data = base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))
    except (ValueError, binascii.Error) as exc:
        raise PushError("Invalid push key") from exc
    if len(data) != size:
        raise PushError("Invalid push key length")
    return data


@dataclass(frozen=True, slots=True, kw_only=True)
class PushSubscription:
    """A local operator's browser subscription."""

    endpoint: str
    p256dh: str
    auth: str

    def __post_init__(self) -> None:
        """Validate restored and newly supplied endpoint/key material."""
        validate_endpoint(self.endpoint)
        if decode_key(self.p256dh, 65)[0] != 4:
            raise PushError("Invalid P-256 point")
        decode_key(self.auth, 16)

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode the browser subscription shape."""
        match data:
            case {
                "endpoint": str(endpoint),
                "keys": {"p256dh": str(p256dh), "auth": str(auth), **keys_extra},
                **extra,
            } if not extra and not keys_extra:
                return cls(endpoint=endpoint, p256dh=p256dh, auth=auth)
            case _:
                raise PushError("Invalid push subscription")


def unsubscribe_endpoint(data: object) -> str:
    """Decode the single permitted unsubscribe shape: one validated endpoint."""
    match data:
        case {"endpoint": str(endpoint), **extra} if not extra:
            validate_endpoint(endpoint)
            return endpoint
        case _:
            raise PushError("Invalid push endpoint")


@dataclass(frozen=True, slots=True, kw_only=True)
class PushNotice:
    """A metadata-only user-visible notification with a bounded expiry."""

    kind: str
    body: str
    ttl: int
    tag: str


def notice_for(event: Event, now: datetime) -> PushNotice | None:
    """Select only fresh actionable notifications; no prompt or code on lock screen."""
    try:
        at = datetime.fromisoformat(event.at)
        if at.tzinfo is None:
            return None
        age = (now - at).total_seconds()
    except (ValueError, TypeError, OverflowError):
        return None
    if age < -5 or age >= 60:
        return None
    if event.source is EventSource.BUDDY and event.kind == InteractionEvent.OPENED:
        if not event.expires_at:
            return None
        try:
            expiry = datetime.fromisoformat(event.expires_at)
            if expiry.tzinfo is None:
                return None
            ttl = int((expiry - now).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return None
        if ttl <= 0:
            return None
        return PushNotice(
            kind=InteractionEvent.OPENED,
            body="Codex is waiting for your next instruction.",
            ttl=min(ttl, 60),
            tag=str(event.id),
        )
    if event.source is EventSource.BUDDY and event.kind == InteractionEvent.CLOSED:
        if event.status not in (
            InteractionStatus.EXPIRED,
            InteractionStatus.STOPPED,
            InteractionStatus.DISCONNECTED,
        ):
            return None
        return PushNotice(
            kind=InteractionEvent.CLOSED,
            body="The Codex interaction window closed.",
            ttl=60,
            tag=event.item_id or str(event.id),
        )
    if event.source is EventSource.HOOK and event.kind == "PermissionRequest":
        body = "Codex requested permission. Check the local CLI."
    elif (
        event.source is EventSource.HOOK
        and event.kind == "Stop"
        and event.status
        not in (InteractionStatus.WAITING, InteractionStatus.CLAIMED, InteractionStatus.DUPLICATE)
    ):
        body = "Codex reached Stop. Open Buddy for details."
    else:
        return None
    return PushNotice(kind=event.kind, body=body, ttl=60, tag=str(event.id))
