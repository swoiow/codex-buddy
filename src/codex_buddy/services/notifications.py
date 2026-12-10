"""Best-effort notifications projected from committed observations."""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Protocol

from codex_buddy.domain.push import (
    MAX_PUSH_SUBSCRIPTIONS,
    Delivery,
    PushConflict,
    PushNotice,
    PushSubscription,
    notice_for,
)
from codex_buddy.storage.database import Database
from codex_buddy.storage.events import EventRepository


log = logging.getLogger(__name__)


class PushSender(Protocol):
    """Only the external delivery boundary is replaceable in tests."""

    def send(self, subscription: PushSubscription, notice: PushNotice) -> Delivery:
        """Return provider delivery classification."""


class PushSubscriptions:
    """Own the subscription set: admission budget, revocation and expiry.

    Push subscriptions have no other service owner; this facade is the one
    writer surface for handlers and the notification loop alike, so the
    device budget cannot be bypassed by reaching the repository directly.
    """

    def __init__(self, store: Database) -> None:
        """Bind the shared push repository constructed by Database."""
        self.repository = store.push

    def register(self, subscription: PushSubscription) -> None:
        """Enforce the device budget atomically with the subscription write."""
        with self.repository.transaction():
            if self.repository.count_other(subscription.endpoint) >= MAX_PUSH_SUBSCRIPTIONS:
                raise PushConflict("Push subscription capacity exceeded")
            self.repository.save(subscription)

    def remove(self, endpoint: str) -> None:
        """Revoke one subscription by endpoint."""
        self.repository.remove(endpoint)

    def list(self) -> tuple[PushSubscription, ...]:
        """Return the current subscription set for delivery."""
        return self.repository.list()

    def expire(self, subscription: PushSubscription) -> None:
        """Drop a subscription the provider reported expired, if unchanged."""
        self.repository.expire(subscription)


class Notifications:
    """Consume the existing event cursor without affecting dispatch."""

    def __init__(
        self,
        events: EventRepository,
        subscriptions: PushSubscriptions,
        sender: PushSender,
    ) -> None:
        """Do not replay historical notifications after a process restart."""
        self.events = events
        self.subscriptions = subscriptions
        self.sender = sender
        self.cursor = events.latest_sequence()

    async def tick(self) -> None:
        """Deliver fresh selected events, with network I/O outside the event loop.

        Failures are isolated per subscription and per record: a sender
        exception neither kills the tick nor loses later records, and the
        cursor advances only after a record has been processed.
        Cancellation of the tick itself still propagates.
        """
        for record in self.events.read_records(self.cursor, limit=32):
            notice = notice_for(record.event, datetime.now(UTC))
            if notice is not None:
                subscriptions = self.subscriptions.list()
                results = await asyncio.gather(
                    *(asyncio.to_thread(self.sender.send, sub, notice) for sub in subscriptions),
                    return_exceptions=True,
                )
                for subscription, result in zip(subscriptions, results, strict=True):
                    if isinstance(result, asyncio.CancelledError):
                        raise result
                    if isinstance(result, BaseException):
                        # Class only: endpoints are subscription material.
                        log.warning("push.send_failed error=%s", type(result).__name__)
                        continue
                    if result is Delivery.EXPIRED:
                        try:
                            self.subscriptions.expire(subscription)
                        except Exception as exc:
                            log.warning("push.expire_failed error=%s", type(exc).__name__)
            self.cursor = record.seq
