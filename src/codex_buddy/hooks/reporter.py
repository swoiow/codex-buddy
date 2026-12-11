"""Short-lived hook reporter. No control output in observer mode."""

import sys
from http.client import HTTPException
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cells import json

from codex_buddy.domain.events import Event, project_hook
from codex_buddy.environment import HookEnvironment
from codex_buddy.hooks.errors import HookDeliveryError
from codex_buddy.network import hook_base_url
from codex_buddy.storage.outbox import pending_events, persist_event
from codex_buddy.wire import encode


class NoRedirect(HTTPRedirectHandler):
    """Reject HTTP redirects to keep hook credentials on their intended origin."""

    def redirect_request(self, *args, **kwargs):
        """Decline all redirect requests."""
        return None


def request(
    event: Event,
    endpoint: str,
    *,
    token: str,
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
        if not token:
            raise ValueError("Hook credential is missing")
        req = Request(
            url.rstrip("/") + endpoint,
            data=encode(
                event
                if stop_wait_seconds is None
                else {**event.to_dict(), "wait_seconds": stop_wait_seconds}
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


def send(event: Event, *, token: str) -> bool:
    """Submit an event and check the durable ingress acknowledgment."""
    result = request(event, "/api/v1/hooks", token=token)
    return isinstance(result, dict) and type(result.get("seq")) is int and result["seq"] > 0


def report(raw: object, environment: HookEnvironment) -> None:
    """Persist and deliver a projected event, retaining failed deliveries."""
    event = project_hook(raw, environment.capture_text)
    path = persist_event(event, environment.outbox)
    if not send(event, token=environment.hook_token):
        raise HookDeliveryError("Missing durable hook acknowledgment")
    path.unlink(missing_ok=True)
    # Per-event isolation: one failing stored event must not prevent later
    # pending events in this invocation. Failures are still reported once
    # the batch has had its chance, and failed files stay for replay.
    failed = False
    for pending, stored in pending_events(
        environment.outbox, capture_text=environment.capture_text
    ):
        try:
            if not send(stored, token=environment.hook_token):
                failed = True
                continue
            pending.unlink(missing_ok=True)
        except Exception:
            failed = True
    if failed:
        raise HookDeliveryError("Missing durable replay acknowledgment")


def main() -> None:
    """Read one hook payload without steering Codex or logging sensitive input."""
    try:
        raw = sys.stdin.buffer.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError("Hook input exceeds budget")
        report(json.loads(raw), HookEnvironment.load())
    except (ValueError, OSError, HookDeliveryError):
        print("buddy-hook: observation unavailable", file=sys.stderr)
    except Exception as exc:
        # Process boundary: fail open for the native caller, but surface the fault class.
        print(f"buddy-hook: unexpected {type(exc).__name__}", file=sys.stderr)


if __name__ == "__main__":
    main()
