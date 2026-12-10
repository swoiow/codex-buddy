"""Recover local Hook observations independently of later CLI invocations."""

import asyncio
import logging
from pathlib import Path

from codex_buddy.domain.events import Event
from codex_buddy.storage.errors import StorageConstraintError
from codex_buddy.storage.events import EventRepository
from codex_buddy.storage.outbox import pending_events


log = logging.getLogger(__name__)


def _deliver(pending: Path, event: Event, events: EventRepository) -> bool:
    """Append one observation with per-event failure isolation.

    Quarantine deterministic constraint failures; retain observations on
    transient or unclassified persistence failures for a later scan.
    Neither failure blocks the remaining records in the batch, and a
    delivered observation is never quarantined by a failed unlink: a
    later scan replays it idempotently and retries the unlink.
    """
    try:
        events.append(event)
    except StorageConstraintError as exc:
        log.warning("outbox.constraint_failed error=%s", type(exc).__name__)
        try:
            pending.replace(pending.with_suffix(".invalid"))
        except OSError as rename_exc:
            log.warning("outbox.quarantine_failed error=%s", type(rename_exc).__name__)
        return False
    except Exception as exc:
        # A storage outage or unknown fault is not proof of invalid data.
        log.warning("outbox.append_failed error=%s", type(exc).__name__)
        return False
    try:
        pending.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("outbox.unlink_failed error=%s", type(exc).__name__)
    return True


def drain_outbox(path: Path, events: EventRepository, capture_text: bool) -> int:
    """Commit one bounded batch, never replaying native control decisions."""
    delivered = 0
    for pending, event in pending_events(path, capture_text=capture_text):
        delivered += _deliver(pending, event, events)
    return delivered


def _scan_pending(path: Path, capture_text: bool) -> list[tuple[Path, Event]]:
    """Materialize one batch off-loop; filesystem and parsing only, no DB."""
    return list(pending_events(path, capture_text=capture_text))


async def drain_outbox_async(path: Path, events: EventRepository, capture_text: bool) -> int:
    """Drain one batch without occupying the event loop for its whole span.

    @AI/HUMAN: the scan/parse phase (glob, sort, up to 50 file reads and
    validations, invalid-file quarantine renames) runs in a worker thread,
    but appends stay on the loop: the SQLite connection is shared with
    every other loop task and must not be touched from a thread. Ordering,
    per-event isolation, quarantine and idempotent replay are identical
    to drain_outbox(); the loop also yields between appends so a full
    batch cannot starve other tasks behind 50 synchronous commits.
    """
    batch = await asyncio.to_thread(_scan_pending, path, capture_text)
    delivered = 0
    for pending, event in batch:
        delivered += _deliver(pending, event, events)
        await asyncio.sleep(0)
    return delivered
