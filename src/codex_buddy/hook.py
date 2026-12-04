"""Short-lived hook reporter. No control output in observer mode."""
import os
import sys
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlsplit
from cells import json
from .events import project_hook
from .store import encode

def send(event):
    url = os.getenv("BUDDY_URL", "http://127.0.0.1:32009")
    target = urlsplit(url)
    if target.scheme not in ("http", "https") or (target.scheme == "http" and target.hostname not in ("127.0.0.1", "::1", "localhost")):
        raise ValueError("Use HTTPS outside loopback")
    req = Request(url.rstrip("/") + "/api/v1/hooks", data=encode(event).encode(),
                  headers={"Content-Type": "application/json",
                           "Authorization": "Bearer " + os.environ["BUDDY_HOOK_TOKEN"]},
                  method="POST")
    with urlopen(req, timeout=0.5) as response:
        return response.status == 200

def report(raw):
    event = project_hook(raw, os.getenv("BUDDY_CAPTURE_TEXT") == "1")
    outbox = Path(os.getenv("BUDDY_OUTBOX", str(Path.home() / ".codex-buddy" / "outbox")))
    outbox.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = outbox / (event["id"] + ".json")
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
        for pending in sorted(outbox.glob("*.json"))[:4]:
            if send(json.loads(pending.read_text(encoding="utf-8"))):
                pending.unlink(missing_ok=True)
    except Exception:
        # @AI: Delivery failure must never steer Codex or print secrets.
        return

def main():
    try:
        raw = json.loads(sys.stdin.buffer.read(2_000_001))
        report(raw)
    except Exception:
        pass

if __name__ == "__main__":
    main()
