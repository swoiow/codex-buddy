"""Event ledger facade for producers and replay consumers without an owner."""

from codex_buddy.domain.events import Event
from codex_buddy.storage.database import Database
from codex_buddy.storage.events import StoredEvent


class EventLedger:
    """Append observations and replay committed events through one boundary.

    The event log is multi-producer (hooks, supervision, outbox) and has no
    single owning service; this facade is the application-facing surface so
    handlers never reach the repository through the Database.
    """

    def __init__(self, store: Database) -> None:
        """Bind the shared event repository constructed by Database."""
        self.repository = store.events

    def append(self, event: Event) -> StoredEvent:
        """Commit one observation idempotently and return its stored form."""
        return self.repository.append(event)

    def read(self, after: int = 0, limit: int = 200) -> list[dict[str, object]]:
        """Replay committed events after a cursor as wire projections."""
        return self.repository.read(after, limit)
