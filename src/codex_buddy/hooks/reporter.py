"""Short-lived hook reporter. No control output in observer mode."""

import os
import sys
import time
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cells import json

from codex_buddy.domain.errors import HookDeliveryError
from codex_buddy.domain.events import Event, project_hook
from codex_buddy.network import hook_base_url
from codex_buddy.wire import encode


# One invocation drains a bounded batch of the backlog, in filename order;
# the bound keeps a huge backlog from stretching a single short-lived hook
# process, while still converging far faster than one file per invocation.
REPLAY_BATCH = 50
# A hook process lives for well under a minute, so a .tmp older than this was
# left behind by a crash between the exclusive create and the atomic rename.
TMP_STALE_SECONDS = 60


def sweep_stale_tmp(outbox: Path) -> None:
    """Remove orphaned .tmp files; fresh ones may belong to a live reporter."""
    cutoff = time.time() - TMP_STALE_SECONDS
    for tmp in outbox.glob("*.tmp"):
        try:
            if tmp.stat().st_mtime < cutoff:
                tmp.unlink(missing_ok=True)
        except OSError:
            continue  # A racing reporter owns it; the next sweep retries.


class NoRedirect(HTTPRedirectHandler):
    """Reject HTTP redirects to keep hook credentials on their intended origin."""

    def redirect_request(self, *args, **kwargs):
        """Decline all redirect requests."""
        return None


def request(
    event: Event,
    endpoint: str,
    *,
    timeout: float = 0.5,
    stop_wait_seconds: int | None = None,
) -> object:
    """Do not forward bearer credentials through redirects."""
    try:
        url = hook_base_url()
        target = urlsplit(url)
        if target.scheme not in ("http", "https") or (
            target.scheme == "http" and target.hostname not in ("127.0.0.1", "::1", "localhost")
        ):
            raise ValueError("Use HTTPS outside loopback")
        token = os.environ.get("BUDDY_HOOK_TOKEN", "")
        if not token:
            raise ValueError("Hook credential is missing")
        req = Request(
            url.rstrip("/") + endpoint,
            data=encode(
                event if stop_wait_seconds is None else {
                    **event.to_dict(), "wait_seconds": stop_wait_seconds
                }
            ).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
            method="POST",
        )
    except ValueError as exc:
        raise HookDeliveryError("Invalid hook destination or credential") from exc
    try:
        with build_opener(NoRedirect()).open(req, timeout=timeout) as response:
            raw = response.read(128001)
    except (OSError, HTTPException) as exc:
        raise HookDeliveryError("Hook transport unavailable") from exc
    if len(raw) > 128000:
        raise HookDeliveryError("Hook response exceeds budget")
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise HookDeliveryError("Invalid hook response") from exc


def send(event: Event) -> bool:
    """Submit an event and check the durable ingress acknowledgment."""
    result = request(event, "/api/v1/hooks")
    return isinstance(result, dict) and type(result.get("seq")) is int and result["seq"] > 0


def outbox_path() -> Path:
    """Resolve the shared per-user observation outbox."""
    return Path(os.getenv("BUDDY_OUTBOX", str(Path.home() / ".codex-buddy" / "outbox")))


def persist_event(event: Event) -> Path:
    """Persist an observation before external delivery."""
    outbox = outbox_path()
    outbox.mkdir(parents=True, exist_ok=True, mode=0o700)
    sweep_stale_tmp(outbox)
    path = outbox / (str(event.id) + ".json")
    # Persist before attempting delivery. Atomic rename prevents partial reads.
    tmp = path.with_suffix(".tmp")
    with tmp.open("x", encoding="utf-8") as f:
        f.write(encode(event))
    tmp.replace(path)
    return path


def report(raw: object) -> None:
    """Persist and deliver a projected event, retaining failed deliveries."""
    event = project_hook(raw, os.getenv("BUDDY_CAPTURE_TEXT") == "1")
    path = persist_event(event)
    if not send(event):
        raise HookDeliveryError("Missing durable hook acknowledgment")
    path.unlink(missing_ok=True)
    for pending in sorted(outbox_path().glob("*.json"))[:REPLAY_BATCH]:
        try:
            stored = Event.from_record(json.loads(pending.read_text(encoding="utf-8")))
        except FileNotFoundError:
            continue  # Another short-lived reporter may have delivered it.
        except (ValueError, TypeError, KeyError):
            # Preserve corrupt evidence without letting it permanently block replay.
            try:
                pending.replace(pending.with_suffix(".invalid"))
            except FileNotFoundError:
                continue
            print("buddy-hook: invalid pending event quarantined", file=sys.stderr)
            continue
        if not send(stored):
            raise HookDeliveryError("Missing durable replay acknowledgment")
        pending.unlink(missing_ok=True)


def main() -> None:
    """Read one hook payload without steering Codex or logging sensitive input."""
    try:
        raw = sys.stdin.buffer.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError("Hook input exceeds budget")
        report(json.loads(raw))
    except (ValueError, OSError, HookDeliveryError):
        print("buddy-hook: observation unavailable", file=sys.stderr)
    except Exception as exc:
        # Process boundary: fail open for the native caller, but surface the fault class.
        print(f"buddy-hook: unexpected {type(exc).__name__}", file=sys.stderr)


if __name__ == "__main__":
    main()
