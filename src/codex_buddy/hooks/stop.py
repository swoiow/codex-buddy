"""One-shot synchronous native Stop hook; no retries.

Known failures allow native stop with a diagnostic; the last-resort guard
mirrors the reporter: it logs only the fault class and still allows stop.
"""

import sys
from collections.abc import Callable
from functools import partial
from urllib.error import URLError

from cells import json

from codex_buddy.domain.events import Event, project_hook
from codex_buddy.domain.stop import StopReply, StopSignal
from codex_buddy.environment import HookEnvironment, stop_wait_seconds, stop_write_enabled
from codex_buddy.hooks.errors import HookDeliveryError
from codex_buddy.hooks.reporter import report, request
from codex_buddy.storage.outbox import persist_event, release_observation
from codex_buddy.wire import encode


def continue_once(
    raw: object,
    *,
    enabled: bool,
    capture_text: bool = False,
    send: Callable[[Event, str], object],
) -> StopReply:
    """Send an explicitly enabled first Stop signal, and decode the single response."""
    if not enabled:
        return StopReply()
    signal = StopSignal.from_native(raw)
    if signal.already_continued:
        return StopReply()
    return StopReply.from_response(send(project_hook(raw, capture_text), "/api/v1/stop"))


def send_stop(event: Event, endpoint: str, *, wait: int, environment: HookEnvironment) -> object:
    """Retain a failed Stop observation, but never replay a control request."""
    pending = persist_event(event, environment.outbox, inflight=True)
    try:
        response = request(
            event,
            endpoint,
            token=environment.hook_token,
            timeout=wait + 5 if wait else 0.5,
            stop_wait_seconds=wait,
        )
        StopReply.from_response(response)
    except (HookDeliveryError, ValueError):
        try:
            release_observation(pending)
        except OSError:
            # A later outbox scan recovers the abandoned observation.
            print("buddy-stop: observation retained for recovery", file=sys.stderr)
        raise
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
        environment = HookEnvironment.load()
        if not stop_write_enabled() or StopSignal.from_native(data).already_continued:
            report(data, environment)
        else:
            reply = continue_once(
                data,
                enabled=True,
                capture_text=environment.capture_text,
                send=partial(send_stop, wait=stop_wait_seconds(), environment=environment),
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
