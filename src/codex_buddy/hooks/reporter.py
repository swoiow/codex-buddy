"""Short-lived hook reporter. No control output in observer mode."""

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cells import json

from codex_buddy.domain.events import Event, project_hook
from codex_buddy.network import hook_base_url
from codex_buddy.wire import encode


class NoRedirect(HTTPRedirectHandler):
    """Reject HTTP redirects to keep hook credentials on their intended origin."""

    def redirect_request(self, *args, **kwargs):
        """Decline all redirect requests."""
        return None


def request(event: Event, endpoint: str) -> object:
    """Do not forward bearer credentials through redirects."""
    url = hook_base_url()
    target = urlsplit(url)
    if target.scheme not in ("http", "https") or (
        target.scheme == "http" and target.hostname not in ("127.0.0.1", "::1", "localhost")
    ):
        raise ValueError("Use HTTPS outside loopback")
    req = Request(
        url.rstrip("/") + endpoint,
        data=encode(event).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + os.environ["BUDDY_HOOK_TOKEN"],
        },
        method="POST",
    )
    with build_opener(NoRedirect()).open(req, timeout=0.5) as response:
        return json.loads(response.read(128001))


def send(event: Event) -> bool:
    """Submit an event and check the durable ingress acknowledgment."""
    result = request(event, "/api/v1/hooks")
    return isinstance(result, dict) and type(result.get("seq")) is int


def report(raw: object) -> None:
    """Persist and deliver a projected event, retaining failed deliveries."""
    event = project_hook(raw, os.getenv("BUDDY_CAPTURE_TEXT") == "1")
    outbox = Path(os.getenv("BUDDY_OUTBOX", str(Path.home() / ".codex-buddy" / "outbox")))
    outbox.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = outbox / (str(event.id) + ".json")
    # Persist before attempting delivery. Atomic rename prevents partial reads.
    tmp = path.with_suffix(".tmp")
    with tmp.open("x", encoding="utf-8") as f:
        f.write(encode(event))
    tmp.replace(path)
    try:
        if send(event):
            path.unlink(missing_ok=True)
        else:
            return
        for pending in sorted(outbox.glob("*.json"))[:1]:
            if send(Event.from_record(json.loads(pending.read_text(encoding="utf-8")))):
                pending.unlink(missing_ok=True)
    except Exception:
        # @AI: Delivery failure must never steer Codex or print secrets.
        return


def main():
    """Read one hook payload from standard input without steering Codex."""
    try:
        raw = json.loads(sys.stdin.buffer.read(2_000_001))
        report(raw)
    except Exception:
        pass


if __name__ == "__main__":
    main()
