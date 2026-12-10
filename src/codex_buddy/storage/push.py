"""SQLite repository for local browser Push subscriptions."""

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from sqlite3 import Connection

from codex_buddy.domain.errors import PushError
from codex_buddy.domain.push import PushSubscription


log = logging.getLogger(__name__)


class PushRepository:
    """Store a bounded device set without exposing subscription secrets."""

    def __init__(
        self,
        db: Connection,
        transaction: Callable[[], AbstractContextManager[None]],
    ) -> None:
        """Bind the existing database resource."""
        self.db = db
        self.transaction = transaction

    def count_other(self, endpoint: str) -> int:
        """Count subscriptions other than the supplied identity."""
        return self.db.execute(
            "SELECT COUNT(*) FROM push_subscriptions WHERE endpoint<>?", (endpoint,)
        ).fetchone()[0]

    def save(self, subscription: PushSubscription) -> None:
        """Upsert one subscription under the caller's admission policy."""
        with self.transaction():
            self.db.execute(
                "INSERT INTO push_subscriptions(endpoint,p256dh,auth) VALUES(?,?,?) "
                "ON CONFLICT(endpoint) DO UPDATE SET p256dh=excluded.p256dh,auth=excluded.auth",
                (subscription.endpoint, subscription.p256dh, subscription.auth),
            )

    def list(self) -> tuple[PushSubscription, ...]:
        """Restore bounded typed records for delivery.

        A corrupt or legacy row is skipped and deleted, never raised: one
        poison subscription must not permanently kill all delivery. The
        endpoint itself is subscription material, so only the count is
        logged.
        """
        subscriptions: list[PushSubscription] = []
        invalid: list[int] = []
        for row in self.db.execute("SELECT rowid,endpoint,p256dh,auth FROM push_subscriptions"):
            try:
                subscriptions.append(
                    PushSubscription(
                        endpoint=row["endpoint"], p256dh=row["p256dh"], auth=row["auth"]
                    )
                )
            except PushError:
                invalid.append(row["rowid"])
        if invalid:
            log.warning("push.invalid_subscriptions_expired count=%d", len(invalid))
            with self.transaction():
                self.db.executemany(
                    "DELETE FROM push_subscriptions WHERE rowid=?",
                    [(rowid,) for rowid in invalid],
                )
        return tuple(subscriptions)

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
