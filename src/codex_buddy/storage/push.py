"""SQLite repository for local browser Push subscriptions."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from sqlite3 import Connection

from codex_buddy.domain.errors import JobConflict
from codex_buddy.domain.push import PushSubscription


class PushRepository:
    """Store a bounded device set without exposing subscription secrets."""

    def __init__(
        self, db: Connection, transaction: Callable[[], AbstractContextManager[None]]
    ) -> None:
        """Bind the existing database resource."""
        self.db = db
        self.transaction = transaction

    def save(self, subscription: PushSubscription) -> None:
        """Upsert one browser; cap the local operator's device count."""
        with self.transaction():
            count = self.db.execute(
                "SELECT COUNT(*) FROM push_subscriptions WHERE endpoint<>?",
                (subscription.endpoint,),
            ).fetchone()[0]
            if count >= 8:
                raise JobConflict("Push subscription capacity exceeded")
            self.db.execute(
                "INSERT INTO push_subscriptions(endpoint,p256dh,auth) VALUES(?,?,?) "
                "ON CONFLICT(endpoint) DO UPDATE SET p256dh=excluded.p256dh,auth=excluded.auth",
                (subscription.endpoint, subscription.p256dh, subscription.auth),
            )

    def list(self) -> tuple[PushSubscription, ...]:
        """Restore bounded typed records for delivery."""
        return tuple(
            PushSubscription(endpoint=row["endpoint"], p256dh=row["p256dh"], auth=row["auth"])
            for row in self.db.execute("SELECT endpoint,p256dh,auth FROM push_subscriptions")
        )

    def remove(self, endpoint: str) -> None:
        """Remove one explicitly unsubscribed endpoint."""
        with self.transaction():
            self.db.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (endpoint,))

    def expire(self, subscription: PushSubscription) -> None:
        """Remove only the exact rejected subscription, not a newer replacement."""
        with self.transaction():
            self.db.execute(
                "DELETE FROM push_subscriptions WHERE endpoint=? AND p256dh=? AND auth=?",
                (subscription.endpoint, subscription.p256dh, subscription.auth),
            )
