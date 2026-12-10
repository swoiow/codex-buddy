"""Own the shared local observation outbox, independent of delivery strategy."""

import logging
import time
from collections.abc import Iterator
from pathlib import Path

from cells import json
from cells.cli import get_env

from codex_buddy.domain.events import Event, validate_hook
from codex_buddy.domain.stop import MAX_STOP_WAIT_SECONDS
from codex_buddy.wire import encode


log = logging.getLogger(__name__)
REPLAY_BATCH = 50
TMP_STALE_SECONDS = 60
MAX_EVENT_BYTES = 128000
# Longer than the native timeout: an active Stop must decide its own observation status.
INFLIGHT_STALE_SECONDS = MAX_STOP_WAIT_SECONDS + 20


def outbox_path() -> Path:
    """Resolve the trusted per-user outbox path."""
    return Path(get_env("BUDDY_OUTBOX", default=str(Path.home() / ".codex-buddy" / "outbox")))


def sweep_stale_tmp(outbox: Path) -> None:
    """Remove abandoned temporary writes, leaving fresh writers alone."""
    cutoff = time.time() - TMP_STALE_SECONDS
    for tmp in outbox.glob("*.tmp"):
        try:
            if tmp.stat().st_mtime < cutoff:
                tmp.unlink(missing_ok=True)
        except FileNotFoundError:
            continue


def persist_event(event: Event, *, inflight: bool = False) -> Path:
    """Write an observation atomically before delivery."""
    outbox = outbox_path()
    outbox.mkdir(parents=True, exist_ok=True, mode=0o700)
    sweep_stale_tmp(outbox)
    path = outbox / (str(event.id) + (".inflight" if inflight else ".json"))
    tmp = path.with_suffix(".tmp")
    with tmp.open("x", encoding="utf-8") as stream:
        stream.write(encode(event))
    tmp.replace(path)
    return path


def release_observation(path: Path) -> None:
    """Release a failed or abandoned control observation for non-control replay."""
    try:
        path.replace(path.with_suffix(".json"))
    except FileNotFoundError:
        return


def recover_abandoned_controls(path: Path) -> None:
    """Recover observations after the configured native request budget."""
    cutoff = time.time() - INFLIGHT_STALE_SECONDS
    for pending in path.glob("*.inflight"):
        try:
            if pending.stat().st_mtime < cutoff:
                release_observation(pending)
        except FileNotFoundError:
            continue


def pending_events(path: Path, *, capture_text: bool) -> Iterator[tuple[Path, Event]]:
    """Read one bounded batch; preserve invalid files and reapply capture policy."""
    sweep_stale_tmp(path)
    recover_abandoned_controls(path)
    for pending in sorted(path.glob("*.json"))[:REPLAY_BATCH]:
        try:
            with pending.open("rb") as stream:
                raw = stream.read(MAX_EVENT_BYTES + 1)
            if len(raw) > MAX_EVENT_BYTES:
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
        yield pending, event
