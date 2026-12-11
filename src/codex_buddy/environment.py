"""Process-environment boundary for hook entry points and the shared outbox.

Server settings are parsed by config.Config.load and ports/hook URL by
network; every remaining BUDDY_* variable is parsed here, once, and the
values are passed into hooks and storage -- neither layer reads env.
Variable names and defaults are the deployment contract and do not change.
"""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from cells.cli import get_env

from codex_buddy.network import STOP_WAIT


def outbox_path() -> Path:
    """Resolve the trusted per-user outbox path from the environment."""
    return Path(get_env("BUDDY_OUTBOX", default=str(Path.home() / ".codex-buddy" / "outbox")))


@dataclass(frozen=True, slots=True, kw_only=True)
class HookEnvironment:
    """Hook process settings, parsed once at the entry point."""

    capture_text: bool
    hook_token: str
    outbox: Path

    @classmethod
    def load(cls) -> Self:
        """Parse the hook environment exactly once per invocation."""
        return cls(
            capture_text=os.getenv("BUDDY_CAPTURE_TEXT") == "1",
            hook_token=os.environ.get("BUDDY_HOOK_TOKEN", ""),
            outbox=outbox_path(),
        )


def stop_write_enabled() -> bool:
    """Whether the native Stop hook may request a continuation."""
    return os.getenv("BUDDY_STOP_WRITE") == "1"


def stop_wait_seconds() -> int:
    """Bounded interactive Stop wait; parsed only on the enabled path."""
    return STOP_WAIT.convert(get_env("BUDDY_STOP_WAIT_SECONDS", default=0))
