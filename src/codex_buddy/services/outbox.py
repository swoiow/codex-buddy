"""Recover local Hook observations independently of later CLI invocations."""

import logging
from pathlib import Path

from codex_buddy.storage.events import EventRepository
from codex_buddy.storage.outbox import pending_events


log = logging.getLogger(__name__)


def drain_outbox(path: Path, events: EventRepository, capture_text: bool) -> int:
    """Commit one bounded batch, never replaying native control decisions.

    A locally valid event whose append fails is quarantined instead of
    blocking every later event on every subsequent scan: filenames are
    time-ordered, so head-of-line failure would otherwise be permanent.
    """
    delivered = 0
    for pending, event in pending_events(path, capture_text=capture_text):
        try:
            events.append(event)
        except Exception as exc:
            log.warning("outbox.append_failed error=%s", type(exc).__name__)
            try:
                pending.replace(pending.with_suffix(".invalid"))
            except OSError as rename_exc:
                log.warning("outbox.quarantine_failed error=%s", type(rename_exc).__name__)
            continue
        try:
            pending.unlink(missing_ok=True)
        except OSError as exc:
            # Already committed; a later scan replays idempotently and
            # retries the unlink. Never quarantine a delivered event.
            log.warning("outbox.unlink_failed error=%s", type(exc).__name__)
        delivered += 1
    return delivered
