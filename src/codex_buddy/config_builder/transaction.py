"""Review plan, drift check, backup and explicit application."""

import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .compiler import compile_blueprint
from .model import Blueprint
from .toml_codec import dump_toml, materialize


PLAN = "plan.json"


def digest(blob: bytes) -> str:
    """Return a stable SHA-256 content digest."""
    return hashlib.sha256(blob).hexdigest()


def target(root: Path, relative: str) -> Path:
    """Resolve a generated target path within the requested home."""
    path = root / relative
    if Path(relative).is_absolute() or not path.is_relative_to(root) or path.resolve() != path:
        raise ValueError(f"Unsafe destination: {relative}")
    return path


def current(path: Path) -> str | None:
    """Hash an existing regular destination, rejecting linked targets."""
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise ValueError(f"Linked destination: {path.name}")
    return digest(path.read_bytes()) if path.exists() else None


def canonical_json(data: object) -> bytes:
    """Encode deterministic review data as UTF-8 JSON."""
    return (
        json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode("utf-8")


def compile_plan(source: Path, home: Path, overrides: dict[str, Path]) -> dict:
    """Compile and hash inputs without writing native files."""
    if (home / "AGENTS.override.md").is_file() and (home / "AGENTS.override.md").stat().st_size:
        raise ValueError(
            "Nonempty AGENTS.override.md can shadow shared instructions; review before proceeding"
        )
    blueprint = Blueprint.read(source)
    compilation = compile_blueprint(blueprint, home, overrides)
    for config in compilation.configs.values():
        dump_toml(config)
    inputs = {str(path): digest(path.read_bytes()) for path in compilation.inputs}
    return {
        "format": 4,
        "source": str(source),
        "home": str(home),
        "catalog_overrides": {key: str(value) for key, value in overrides.items()},
        "inputs": inputs,
        "target_platform": compilation.target,
        "catalog_references": {k: str(v) for k, v in compilation.catalogs.items()},
        "profile_policies": {p.id: p.policy.name for p in blueprint.profiles},
        "configs": compilation.configs,
        "documents": compilation.documents,
        "sections": compilation.sections,
    }


def build(source: Path, home: Path, output: Path, overrides: dict[str, Path]) -> None:
    """Save a review-only plan and destination baselines."""
    if output == home:
        raise ValueError("Review output must not be CODEX_HOME itself")
    plan = compile_plan(source, home, overrides)
    plan["previous"] = {
        name: current(target(home, name))
        for name in sorted(set(plan["configs"]) | set(plan["documents"]))
    }
    for name in plan["previous"]:
        dest = target(home, name)
        if str(dest) in plan["inputs"]:
            raise ValueError(f"Managed destination overlaps source input: {name}")
    if any(
        output == target(home, name) or output.is_relative_to(target(home, name))
        for name in plan["previous"]
    ):
        raise ValueError("Review output overlaps a managed path")
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    (output / PLAN).write_bytes(canonical_json(plan))
    print(f"Built review plan: {output / PLAN}")
    print(f"Target: {home}\nNo Codex runtime files written.")


def check(output: Path) -> tuple[dict, dict[str, bytes]]:
    """Recompile a plan and reject source, target or serialization drift."""
    path = target(output, PLAN)
    plan = json.loads(path.read_bytes())
    if not isinstance(plan, dict) or plan.get("format") != 4:
        raise ValueError("Unknown plan format")
    home, source = (Path(plan[key]) for key in ("home", "source"))
    overrides = {key: Path(value) for key, value in plan["catalog_overrides"].items()}
    if any(not p.is_absolute() or p.resolve() != p for p in (home, source, *overrides.values())):
        raise ValueError("Invalid plan paths")
    expected = compile_plan(source, home, overrides)
    if {k: v for k, v in plan.items() if k != "previous"} != expected:
        raise ValueError("Plan or source changed; rebuild")
    # Validate serialization in memory. Never write native files during check.
    files = materialize(plan["configs"], plan["documents"])
    previous = plan.get("previous")
    if not isinstance(previous, dict) or set(previous) != set(files):
        raise ValueError("Invalid target baseline")
    for name, blob in files.items():
        before = previous[name]
        if before is not None and (
            not isinstance(before, str)
            or len(before) != 64
            or any(c not in "0123456789abcdef" for c in before)
        ):
            raise ValueError("Invalid baseline digest")
        if current(target(home, name)) not in (before, digest(blob)):
            raise ValueError(f"Destination changed: {name}; rebuild and review")
    return plan, files


def replace(path: Path, blob: bytes) -> None:
    """Atomically replace a single file with bytes staged beside it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(blob)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def apply_lock(home: Path) -> Iterator[None]:
    """Serialize this builder's applies to one home; not a lock against Codex itself."""
    home.mkdir(parents=True, exist_ok=True)
    path = target(home, ".buddy-config.apply.lock")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as error:
        raise ValueError(
            "Another apply is active or left a lock; inspect before removing it"
        ) from error
    marker = f"pid={os.getpid()} time={datetime.now(timezone.utc).isoformat()}\n"
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(marker)
        yield
    finally:
        if path.is_file() and not path.is_symlink() and path.read_text(encoding="utf-8") == marker:
            path.unlink()


def apply(output: Path) -> None:
    """Check the review plan and install it under a local per-home lock."""
    plan, _ = check(output)
    home = Path(plan["home"])
    host = "windows" if os.name == "nt" else "posix"
    if plan["target_platform"] != host:
        raise ValueError(
            "Target platform differs from local host; "
            "build/check are review-only for cross-target plans"
        )
    with apply_lock(home):
        plan, files = check(output)
        install(output, home, plan, files)


def install(output: Path, home: Path, plan: dict, files: dict[str, bytes]) -> None:
    """Back up, replace, verify and roll back changed native files."""
    changes = {
        name: blob for name, blob in files.items() if current(target(home, name)) != digest(blob)
    }
    if not changes:
        print("Already applied; nothing changed.")
        return
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    backup = output / "backups" / stamp
    backup.mkdir(parents=True, mode=0o700)
    shutil.copy2(output / PLAN, backup / PLAN)
    for name in changes:
        path = target(home, name)
        if current(path) != plan["previous"][name]:
            raise ValueError(f"Destination changed: {name}")
        if path.exists():
            saved = target(backup, name)
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, saved)
            if current(saved) != plan["previous"][name]:
                raise ValueError(f"Backup verification failed: {name}")
    installed = []
    try:
        # All documents first, then config and profile files.
        for name in sorted(changes, key=lambda n: n.endswith(".toml")):
            path = target(home, name)
            if current(path) != plan["previous"][name]:
                raise ValueError(f"Destination changed: {name}")
            replace(path, changes[name])
            installed.append(name)
            if current(path) != digest(changes[name]):
                raise ValueError(f"Write verification failed: {name}")
    except BaseException:
        conflicts = []
        for name in reversed(installed):
            path = target(home, name)
            try:
                if current(path) != digest(changes[name]):
                    conflicts.append(name)
                    continue
                if plan["previous"][name] is None:
                    path.unlink()
                else:
                    replace(path, target(backup, name).read_bytes())
            except (OSError, ValueError):
                conflicts.append(name)
        if conflicts:
            raise RuntimeError(f"Rollback incomplete for {conflicts}; see backup {backup}")
        raise
    print(f"Applied {len(installed)} native files to {home}\nBackup: {backup}")
