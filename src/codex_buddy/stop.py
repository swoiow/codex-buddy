"""Opt-in synchronous Stop continuation. Fail open and never retry decisions."""

import os
import sys

from cells import json

from .events import project_hook
from .hook import request
from .store import encode


def main():
    """Return an explicitly authorized Stop continuation or an empty decision."""
    result = {}
    try:
        raw = json.loads(sys.stdin.buffer.read(2_000_001))
        if (
            os.getenv("BUDDY_STOP_WRITE") == "1"
            and raw.get("hook_event_name") == "Stop"
            and raw.get("stop_hook_active") is False
        ):
            response = request(project_hook(raw), "/api/v1/stop")
            if response.get("decision") == "block" and isinstance(response.get("reason"), str):
                result = {"decision": "block", "reason": response["reason"]}
    except Exception:
        pass
    print(encode(result))


if __name__ == "__main__":
    main()
