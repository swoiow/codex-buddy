"""Recover local Hook observations independently of further CLI invocations."""

import logging
from pathlib import Path

from cells import json

from codex_buddy.domain.events import validate_hook
from codex_buddy.hooks.reporter import REPLAY_BATCH, sweep_stale_tmp
from codex_buddy.storage.events import EventRepository


log = logging.getLogger(__name__)


def drain_outbox(path: Path, events: EventRepository, capture_text: bool) -> int:
    """Commit a bounded batch, reapply capture policy, and never dispatch a job."""
    sweep_stale_tmp(path)
    delivered = 0
    for pending in sorted(path.glob("*.json"))[:REPLAY_BATCH]:
        try:
            with pending.open("rb") as stream:
                raw = stream.read(128001)
            if len(raw) > 128000:
                raise ValueError("Oversized pending observation")
            event = validate_hook(json.loads(raw), capture_text)
        except FileNotFoundError:
            continue
        except (ValueError, TypeError, KeyError, UnicodeError):
            try:
                pending.replace(pending.with_suffix(".invalid"))
            except FileNotFoundError:
                continue
            log.warning("Invalid pending Hook observation quarantined")
            continue
        events.append(event)
        pending.unlink(missing_ok=True)
        delivered += 1
    return delivered
