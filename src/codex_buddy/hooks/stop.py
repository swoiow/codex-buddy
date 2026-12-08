"""One-shot synchronous native Stop hook; no retries.

Known failures allow native stop with a diagnostic; the last-resort guard
mirrors the reporter: it logs only the fault class and still allows stop.
"""

import os
import sys
from collections.abc import Callable
from urllib.error import URLError

from cells import json

from codex_buddy.domain.errors import HookDeliveryError
from codex_buddy.domain.events import Event, project_hook
from codex_buddy.domain.stop import StopReply, StopSignal
from codex_buddy.hooks.reporter import request
from codex_buddy.wire import encode


def continue_once(
    raw: object,
    *,
    enabled: bool,
    send: Callable[[Event, str], object] = request,
) -> StopReply:
    """Send an explicitly enabled first Stop signal, and decode the single response."""
    if not enabled:
        return StopReply()
    signal = StopSignal.from_native(raw)
    if signal.already_continued:
        return StopReply()
    return StopReply.from_response(send(project_hook(raw), "/api/v1/stop"))


def main() -> None:
    """Emit exactly one JSON decision; transport/validation failures allow native stop."""
    reply = StopReply()
    if os.getenv("BUDDY_STOP_WRITE") == "1":
        try:
            raw = sys.stdin.buffer.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError("Stop input exceeds budget")
            reply = continue_once(json.loads(raw), enabled=True)
        except (ValueError, TypeError, KeyError, OSError, URLError, HookDeliveryError):
            # Only diagnostic class information; never log raw input, prompt or token.
            print("buddy-stop: continuation unavailable; native stop allowed", file=sys.stderr)
        except Exception as exc:
            # Last-resort guard, as in the reporter: an unexpected fault must
            # not surface as a traceback with no decision on stdout. The reply
            # stays the default, so native stop is allowed and no continuation
            # can be manufactured by a failure.
            print(f"buddy-stop: unexpected {type(exc).__name__}", file=sys.stderr)
    try:
        print(encode(reply))
    except Exception as exc:
        print(f"buddy-stop: unexpected {type(exc).__name__}", file=sys.stderr)


if __name__ == "__main__":
    main()
