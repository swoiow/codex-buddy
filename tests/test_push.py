"""Verify subscription boundaries, redacted policy, and persistent revocation."""

import asyncio
import base64
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from codex_buddy.domain.errors import JobConflict
from codex_buddy.domain.events import Event, EventSource
from codex_buddy.domain.interaction import InteractionStatus
from codex_buddy.domain.push import (
    MAX_PUSH_SUBSCRIPTIONS,
    Delivery,
    PushNotice,
    PushSubscription,
    notice_for,
)
from codex_buddy.services.notifications import Notifications, register_subscription
from codex_buddy.storage.database import Database


def key(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def subscription(endpoint: str = "https://web.push.apple.com/test") -> PushSubscription:
    return PushSubscription(endpoint=endpoint, p256dh=key(b"\x04" + b"a" * 64), auth=key(b"a" * 16))


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://web.push.apple.com/test",
        "https://127.0.0.1/test",
        "https://web.push.apple.com.evil.test/test",
        "https://web.push.apple.com@127.0.0.1/test",
        "https://web.push.apple.com:443/test",
    ],
)
def test_reject_untrusted_endpoint(endpoint: str) -> None:
    with pytest.raises(ValueError):
        subscription(endpoint)


def test_notice_policy_uses_fresh_metadata_only() -> None:
    now = datetime.now(UTC)
    event = Event(
        id=uuid4(),
        source=EventSource.BUDDY,
        kind="interaction.opened",
        session_id="private-session",
        at=now.isoformat(),
        expires_at=(now + timedelta(seconds=20)).isoformat(),
        prompt="private-prompt",
    )
    notice = notice_for(event, now)
    assert notice is not None
    assert 0 < notice.ttl <= 20
    assert "private" not in notice.body
    assert notice_for(event, now + timedelta(seconds=21)) is None


class ExpiredSender:
    def __init__(self) -> None:
        self.notices: list[PushNotice] = []

    def send(self, sub: PushSubscription, notice: PushNotice) -> Delivery:
        self.notices.append(notice)
        return Delivery.EXPIRED


def test_notifications_do_not_replay_and_remove_expired_subscription() -> None:
    asyncio.run(run_notifications())


async def run_notifications() -> None:
    store = Database(":memory:")
    try:
        register_subscription(store.push, subscription())
        historical = Event(
            id=uuid4(),
            source=EventSource.HOOK,
            kind="PermissionRequest",
            session_id="s",
            at=datetime.now(UTC).isoformat(),
        )
        store.events.append(historical)
        sender = ExpiredSender()
        service = Notifications(store.events, store.push, sender)
        await service.tick()
        assert not sender.notices
        fresh = Event(
            id=uuid4(),
            source=EventSource.HOOK,
            kind="PermissionRequest",
            session_id="s",
            at=datetime.now(UTC).isoformat(),
        )
        store.events.append(fresh)
        await service.tick()
        assert len(sender.notices) == 1
        assert not store.push.list()
        await service.tick()
        assert len(sender.notices) == 1
    finally:
        store.close()


def test_subscription_capacity_is_service_policy_and_update_preserves_identity() -> None:
    store = Database(":memory:")
    try:
        for index in range(MAX_PUSH_SUBSCRIPTIONS):
            register_subscription(store.push, subscription(f"https://web.push.apple.com/{index}"))
        register_subscription(store.push, subscription("https://web.push.apple.com/0"))
        with pytest.raises(JobConflict):
            register_subscription(store.push, subscription("https://web.push.apple.com/overflow"))
        assert len(store.push.list()) == MAX_PUSH_SUBSCRIPTIONS
        store.push.remove("https://web.push.apple.com/0")
        register_subscription(store.push, subscription("https://web.push.apple.com/overflow"))
        assert len(store.push.list()) == MAX_PUSH_SUBSCRIPTIONS
    finally:
        store.close()


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (None, True),
        (InteractionStatus.STOPPED, True),
        (InteractionStatus.WAITING, False),
        (InteractionStatus.CLAIMED, False),
        (InteractionStatus.DUPLICATE, False),
    ],
)
def test_stop_notice_follows_observed_disposition(status: str | None, expected: bool) -> None:
    now = datetime.now(UTC)
    event = Event(
        id=uuid4(),
        source=EventSource.HOOK,
        kind="Stop",
        session_id="s",
        at=now.isoformat(),
        status=status,
    )
    assert (notice_for(event, now) is not None) is expected
