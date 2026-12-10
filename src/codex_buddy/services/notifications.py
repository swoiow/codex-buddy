"""Best-effort notifications projected from committed observations."""

import asyncio
from datetime import UTC, datetime
from typing import Protocol

from codex_buddy.domain.errors import JobConflict
from codex_buddy.domain.push import (
    MAX_PUSH_SUBSCRIPTIONS,
    Delivery,
    PushNotice,
    PushSubscription,
    notice_for,
)
from codex_buddy.storage.events import EventRepository
from codex_buddy.storage.push import PushRepository


class PushSender(Protocol):
    """Only the external delivery boundary is replaceable in tests."""

    def send(self, subscription: PushSubscription, notice: PushNotice) -> Delivery:
        """Return provider delivery classification."""


def register_subscription(repository: PushRepository, subscription: PushSubscription) -> None:
    """Enforce the device budget atomically with the subscription write."""
    with repository.transaction():
        if repository.count_other(subscription.endpoint) >= MAX_PUSH_SUBSCRIPTIONS:
            raise JobConflict("Push subscription capacity exceeded")
        repository.save(subscription)


class Notifications:
    """Consume the existing event cursor without affecting dispatch."""

    def __init__(
        self,
        events: EventRepository,
        subscriptions: PushRepository,
        sender: PushSender,
    ) -> None:
        """Do not replay historical notifications after a process restart."""
        self.events = events
        self.subscriptions = subscriptions
        self.sender = sender
        self.cursor = events.latest_sequence()

    async def tick(self) -> None:
        """Deliver fresh selected events, with network I/O outside the event loop."""
        for record in self.events.read_records(self.cursor, limit=32):
            self.cursor = record.seq
            notice = notice_for(record.event, datetime.now(UTC))
            if notice is None:
                continue
            subscriptions = self.subscriptions.list()
            results = await asyncio.gather(
                *(asyncio.to_thread(self.sender.send, sub, notice) for sub in subscriptions)
            )
            for subscription, result in zip(subscriptions, results, strict=True):
                if result is Delivery.EXPIRED:
                    self.subscriptions.expire(subscription)
