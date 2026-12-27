"""Codex rollout file access for pruning synthesis.

@AI/HUMAN: this is the one place Buddy touches Codex's on-disk session
layout. The App Server protocol can read thread items but cannot create
a thread with arbitrary history, so a pruned conversation is synthesized
as a new rollout file under the Codex home sessions directory and then
loaded through thread/resume (ADR-0007). The original rollout is only
ever read, never edited. If Codex changes its layout, pruning fails
closed here instead of corrupting history.
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from codex_buddy.domain.errors import PruningError


MAX_ROLLOUT_BYTES = 256 * 1024 * 1024


def codex_home(configured: str) -> Path:
    """Resolve the Codex home: explicit config, CODEX_HOME, then ~/.codex."""
    if configured:
        return Path(configured).expanduser()
    env = os.getenv("CODEX_HOME")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".codex"


def find_rollout(home: Path, thread_id: str) -> Path:
    """Locate one thread's rollout file, refusing ambiguity.

    Codex names files rollout-<timestamp>-<thread_id>.jsonl under
    sessions/YYYY/MM/DD/. Exactly one match is required.
    """
    sessions = home / "sessions"
    if not sessions.is_dir():
        raise PruningError("Codex sessions directory not found")
    matches = sorted(sessions.glob(f"*/*/*/rollout-*-{thread_id}.jsonl"))
    if not matches:
        raise PruningError("Rollout file for this conversation not found")
    if len(matches) > 1:
        raise PruningError("Multiple rollout files match this conversation")
    return matches[0]


def read_rollout(path: Path) -> list[dict[str, object]]:
    """Read and strictly decode a rollout; any bad line fails closed."""
    if path.stat().st_size > MAX_ROLLOUT_BYTES:
        raise PruningError("Rollout exceeds the pruning size bound")
    records: list[dict[str, object]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError as exc:
                raise PruningError("Rollout contains an undecodable record") from exc
            if not isinstance(record, dict):
                raise PruningError("Rollout record is not an object")
            records.append(record)
    return records


def write_rollout(home: Path, thread_id: str, records: tuple[dict[str, object], ...]) -> Path:
    """Write a synthesized rollout atomically, refusing to overwrite.

    The file lands in today's sessions partition under the new thread
    identity, via a same-directory temporary file and rename, so a
    crash never leaves a partial rollout Codex might load.
    """
    now = datetime.now(UTC)
    directory = home / "sessions" / now.strftime("%Y/%m/%d")
    directory.mkdir(parents=True, exist_ok=True)
    name = f"rollout-{now.strftime('%Y-%m-%dT%H-%M-%S')}-{thread_id}.jsonl"
    target = directory / name
    if target.exists():
        raise PruningError("Synthesized rollout path already exists")
    temporary = directory / (name + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.rename(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return target
