"""Recover local Hook observations independently of later CLI invocations."""

from pathlib import Path

from codex_buddy.storage.events import EventRepository
from codex_buddy.storage.outbox import pending_events


def drain_outbox(path: Path, events: EventRepository, capture_text: bool) -> int:
    """Commit one bounded batch, never replaying native control decisions."""
    delivered = 0
    for pending, event in pending_events(path, capture_text=capture_text):
        events.append(event)
        pending.unlink(missing_ok=True)
        delivered += 1
    return delivered
