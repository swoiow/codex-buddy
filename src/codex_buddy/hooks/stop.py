"""One-shot synchronous native Stop hook; no retries.

Known failures allow native stop with a diagnostic; the last-resort guard
mirrors the reporter: it logs only the fault class and still allows stop.
"""

import os
import sys
from collections.abc import Callable
from functools import partial
from urllib.error import URLError

from cells import json

from codex_buddy.domain.errors import HookDeliveryError
from codex_buddy.domain.events import Event, project_hook
from codex_buddy.domain.stop import StopReply, StopSignal
from codex_buddy.hooks.reporter import persist_event, report, request
from codex_buddy.wire import encode


def continue_once(
    raw: object,
    *,
    enabled: bool,
    capture_text: bool = False,
    send: Callable[[Event, str], object] = request,
) -> StopReply:
    """Send an explicitly enabled first Stop signal, and decode the single response."""
    if not enabled:
        return StopReply()
    signal = StopSignal.from_native(raw)
    if signal.already_continued:
        return StopReply()
    return StopReply.from_response(send(project_hook(raw, capture_text), "/api/v1/stop"))


def send_stop(event: Event, endpoint: str, *, wait: int) -> object:
    """Retain a failed Stop observation, but never replay a control request."""
    pending = persist_event(event)
    response = request(
        event, endpoint, timeout=wait + 5 if wait else 0.5, stop_wait_seconds=wait
    )
    StopReply.from_response(response)
    pending.unlink(missing_ok=True)
    return response


def main() -> None:
    """Emit exactly one JSON decision; transport/validation failures allow native stop."""
    reply = StopReply()
    try:
        raw = sys.stdin.buffer.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError("Stop input exceeds budget")
        data = json.loads(raw)
        enabled = os.getenv("BUDDY_STOP_WRITE") == "1"
        if not enabled or StopSignal.from_native(data).already_continued:
            report(data)
        else:
            wait = int(os.getenv("BUDDY_STOP_WAIT_SECONDS", "0"))
            if not 0 <= wait <= 120:
                raise ValueError("Invalid Stop wait")
            reply = continue_once(
                data,
                enabled=True,
                capture_text=os.getenv("BUDDY_CAPTURE_TEXT") == "1",
                send=partial(send_stop, wait=wait),
            )
    except (ValueError, TypeError, KeyError, OSError, URLError, HookDeliveryError):
        print("buddy-stop: continuation unavailable; native stop allowed", file=sys.stderr)
    except Exception as exc:
        # Process boundary: never emit an unverified continuation.
        print(f"buddy-stop: unexpected {type(exc).__name__}", file=sys.stderr)
    try:
        print(encode(reply))
    except Exception as exc:
        print(f"buddy-stop: unexpected {type(exc).__name__}", file=sys.stderr)


if __name__ == "__main__":
    main()
