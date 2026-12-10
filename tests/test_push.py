"""Verify subscription boundaries, redacted policy, and persistent revocation."""

import asyncio
import base64
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event as ThreadEvent
from uuid import uuid4

import pytest


# cryptography ships with the optional notifications extra, not [test].
pytest.importorskip("cryptography")
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from codex_buddy.domain.errors import PushError
from codex_buddy.domain.events import Event, EventSource
from codex_buddy.domain.interaction import InteractionStatus
from codex_buddy.domain.push import (
    MAX_PUSH_SUBSCRIPTIONS,
    Delivery,
    PushConflict,
    PushNotice,
    PushSubscription,
    notice_for,
    unsubscribe_endpoint,
)
from codex_buddy.services.notifications import Notifications, PushSubscriptions
from codex_buddy.storage.database import Database


def key(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def subscription(endpoint: str = "https://web.push.apple.com/test") -> PushSubscription:
    point = (
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    )
    return PushSubscription(endpoint=endpoint, p256dh=key(point), auth=key(b"a" * 16))


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://web.push.apple.com/test",
        "https://127.0.0.1/test",
        "https://web.push.apple.com.evil.test/test",
        "https://web.push.apple.com@127.0.0.1/test",
        "https://web.push.apple.com:443/test",
        "https://[broken",
    ],
)
def test_reject_untrusted_endpoint(endpoint: str) -> None:
    with pytest.raises(PushError):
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
        PushSubscriptions(store).register(subscription())
        historical = Event(
            id=uuid4(),
            source=EventSource.HOOK,
            kind="PermissionRequest",
            session_id="s",
            at=datetime.now(UTC).isoformat(),
        )
        store.events.append(historical)
        sender = ExpiredSender()
        service = Notifications(store.events, PushSubscriptions(store), sender)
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
            PushSubscriptions(store).register(subscription(f"https://web.push.apple.com/{index}"))
        PushSubscriptions(store).register(subscription("https://web.push.apple.com/0"))
        with pytest.raises(PushConflict):
            PushSubscriptions(store).register(subscription("https://web.push.apple.com/overflow"))
        assert len(store.push.list()) == MAX_PUSH_SUBSCRIPTIONS
        store.push.remove("https://web.push.apple.com/0")
        PushSubscriptions(store).register(subscription("https://web.push.apple.com/overflow"))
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


class BlockingSender:
    def __init__(self) -> None:
        self.started = ThreadEvent()
        self.release = ThreadEvent()
        self.finished = ThreadEvent()

    def send(self, sub: PushSubscription, notice: PushNotice) -> Delivery:
        self.started.set()
        try:
            if not self.release.wait(3):
                return Delivery.FAILED
            return Delivery.EXPIRED
        finally:
            self.finished.set()


def test_stale_provider_result_cannot_revoke_replaced_subscription() -> None:
    asyncio.run(run_subscription_replacement())


async def run_subscription_replacement() -> None:
    store = Database(":memory:")
    sender = BlockingSender()
    original = subscription()
    try:
        PushSubscriptions(store).register(original)
        service = Notifications(store.events, PushSubscriptions(store), sender)
        store.events.append(
            Event(
                id=uuid4(),
                source=EventSource.HOOK,
                kind="PermissionRequest",
                session_id="s",
                at=datetime.now(UTC).isoformat(),
            )
        )
        delivery = asyncio.create_task(service.tick())
        try:
            assert await asyncio.to_thread(sender.started.wait, 2)
            replacement = replace(original, auth=key(b"b" * 16))
            PushSubscriptions(store).register(replacement)
            sender.release.set()
            await delivery
            assert store.push.list() == (replacement,)
        finally:
            sender.release.set()
            await asyncio.gather(delivery, return_exceptions=True)
    finally:
        store.close()


def test_cancelled_notification_does_not_touch_closed_store() -> None:
    asyncio.run(run_cancelled_delivery())


async def run_cancelled_delivery() -> None:
    store = Database(":memory:")
    sender = BlockingSender()
    original = subscription()
    PushSubscriptions(store).register(original)
    service = Notifications(store.events, PushSubscriptions(store), sender)
    store.events.append(
        Event(
            id=uuid4(),
            source=EventSource.HOOK,
            kind="PermissionRequest",
            session_id="s",
            at=datetime.now(UTC).isoformat(),
        )
    )
    delivery = asyncio.create_task(service.tick())
    try:
        assert await asyncio.to_thread(sender.started.wait, 2)
        delivery.cancel()
        with pytest.raises(asyncio.CancelledError):
            await delivery
        assert store.push.list() == (original,)
    finally:
        # The worker owns network I/O, never the repository. Release it after closing SQLite.
        store.close()
        sender.release.set()
        assert await asyncio.to_thread(sender.finished.wait, 2)


def test_push_failures_are_modeled() -> None:
    with pytest.raises(PushError):
        PushSubscription.from_payload({"endpoint": "https://evil.example/x", "keys": {}})
    with pytest.raises(PushError):
        unsubscribe_endpoint({"endpoint": "https://web.push.apple.com/x", "extra": 1})
    with pytest.raises(PushError):
        unsubscribe_endpoint({})
    with pytest.raises(PushError):
        unsubscribe_endpoint({"endpoint": 42})
    assert (
        unsubscribe_endpoint({"endpoint": "https://web.push.apple.com/x"})
        == "https://web.push.apple.com/x"
    )


def test_invalid_restored_subscription_is_skipped_and_expired(caplog) -> None:
    store = Database(":memory:")
    try:
        valid = subscription()
        PushSubscriptions(store).register(valid)
        store.db.execute(
            "INSERT INTO push_subscriptions(endpoint,p256dh,auth) VALUES(?,?,?)",
            ("https://web.push.apple.com/poison", "not-a-key", "not-a-key"),
        )
        store.db.commit()
        with caplog.at_level("WARNING"):
            assert store.push.list() == (valid,)
        assert "poison" not in caplog.text
        # The poison row is gone, so later delivery never sees it again.
        assert store.push.list() == (valid,)
        rows = store.db.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0]
        assert rows == 1
    finally:
        store.close()


class FlakySender:
    """Raise for one endpoint, expire the other; record every attempt."""

    def __init__(self, failing_endpoint: str) -> None:
        self.failing_endpoint = failing_endpoint
        self.attempts: list[str] = []

    def send(self, sub: PushSubscription, notice: PushNotice) -> Delivery:
        self.attempts.append(sub.endpoint)
        if sub.endpoint == self.failing_endpoint:
            raise RuntimeError("provider exploded")
        return Delivery.EXPIRED


def test_sender_failure_is_isolated_and_cursor_advances() -> None:
    asyncio.run(run_sender_failure())


async def run_sender_failure() -> None:
    store = Database(":memory:")
    try:
        failing = subscription("https://web.push.apple.com/failing")
        expiring = subscription("https://web.push.apple.com/expiring")
        PushSubscriptions(store).register(failing)
        PushSubscriptions(store).register(expiring)
        sender = FlakySender(failing.endpoint)
        service = Notifications(store.events, PushSubscriptions(store), sender)
        for _ in range(2):
            store.events.append(
                Event(
                    id=uuid4(),
                    source=EventSource.HOOK,
                    kind="PermissionRequest",
                    session_id="s",
                    at=datetime.now(UTC).isoformat(),
                )
            )
        # Neither record is lost to the sender exception, the expired
        # subscription is still removed, and the tick does not raise.
        await service.tick()
        assert sender.attempts.count(failing.endpoint) == 2
        assert sender.attempts.count(expiring.endpoint) == 1
        assert store.push.list() == (failing,)
        # Cursor advanced past both records: nothing is redelivered.
        await service.tick()
        assert len(sender.attempts) == 3
    finally:
        store.close()


def test_malformed_restored_url_does_not_block_valid_subscription() -> None:
    store = Database(":memory:")
    try:
        valid = subscription()
        PushSubscriptions(store).register(valid)
        store.db.execute(
            "INSERT INTO push_subscriptions(endpoint,p256dh,auth) VALUES(?,?,?)",
            ("https://[broken", valid.p256dh, valid.auth),
        )
        assert store.push.list() == (valid,)
        assert store.db.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0] == 1
    finally:
        store.close()
