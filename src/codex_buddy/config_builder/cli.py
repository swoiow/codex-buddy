"""Local-only config builder: help, init/import, build, check, apply."""

import argparse
import os
import sys
from pathlib import Path

from .model import MANAGED_KEYS, NS, RESOURCE, profile_ids, read_toml, slug, source_file, table
from .toml_codec import dump_toml
from .transaction import apply, build, check


def source_names(origin: Path) -> tuple[str, ...]:
    """Return source files declared by a scaffold's validated profile list."""
    shared = read_toml(source_file(origin, "shared.toml"))
    ids = profile_ids(table(shared, NS))
    return ("shared.toml", *(f"{id}.toml" for id in ids))


def create_source(source: Path, origin: Path, home: Path | None = None) -> None:
    """Initialize editable sources, or import native settings into a NEW directory."""
    if source.exists():
        raise ValueError("Destination source directory must be new")
    files = source_names(origin)
    prepared = {}
    for filename in files:
        src = source_file(origin, filename)
        item = read_toml(src)
        if home is not None:
            native_name = (
                "config.toml"
                if filename == "shared.toml"
                else filename.removesuffix(".toml") + ".config.toml"
            )
            cfg = read_toml(home / native_name)
            for key in MANAGED_KEYS:
                cfg.pop(key, None)
            item["config"] = cfg
        prepared[filename] = (
            dump_toml(item, schema=False, multiline=True) if home else src.read_bytes()
        )
    for filename in ("templates.toml", "policies.toml"):
        path = origin / filename
        if not path.exists():
            path = RESOURCE / filename
        prepared[filename] = source_file(path.parent, filename).read_bytes()
    source.mkdir(parents=True, mode=0o700)
    created = []
    try:
        for filename, content in prepared.items():
            path = source / filename
            with path.open("xb") as stream:
                created.append(path)
                stream.write(content)
    except BaseException:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        if not any(source.iterdir()):
            source.rmdir()
        raise
    print(f"Created editable source at {source}")
    if home:
        print(
            "Imported native settings only. Existing custom instruction selectors are not imported."
        )
        print("Review locally; imported config may contain secrets. No CODEX_HOME edits.")


def catalog_args(items: list[str]) -> dict[str, Path]:
    """Parse repeated PROFILE=PATH arguments into resolved catalog references."""
    result = {}
    for item in items:
        key, sep, path = item.partition("=")
        if not sep or not path or key in result:
            raise ValueError("Use --catalog PROFILE=PATH, once per profile")
        result[slug(key, "catalog profile")] = Path(path).resolve()
    return result


def main() -> None:
    """Parse and dispatch the local builder commands."""
    parser = argparse.ArgumentParser(
        description=__doc__, epilog="Run buddy-config help for the complete operator guide."
    )
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("help", help="Print the bundled AI operator guide")
    generator = commands.add_parser("build")
    generator.add_argument("--source", type=Path, required=True)
    generator.add_argument(
        "--home", type=Path, default=Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    )
    generator.add_argument("--out", type=Path, required=True)
    generator.add_argument("--catalog", action="append", default=[], metavar="PROFILE=PATH")
    for action in ("check", "apply"):
        sub = commands.add_parser(action)
        sub.add_argument("--out", type=Path, required=True)
    for action in ("init", "import"):
        sub = commands.add_parser(action)
        sub.add_argument("--source", type=Path, required=True)
        sub.add_argument("--template-dir", type=Path, default=RESOURCE)
        if action == "import":
            sub.add_argument("--home", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "help":
            print((RESOURCE / "OPERATOR-GUIDE.md").read_text(encoding="utf-8"), end="")
        elif args.action == "build":
            build(
                args.source.resolve(),
                args.home.resolve(),
                args.out.resolve(),
                catalog_args(args.catalog),
            )
        elif args.action in ("init", "import"):
            create_source(
                args.source.resolve(),
                args.template_dir.resolve(),
                args.home.resolve() if args.action == "import" else None,
            )
        elif args.action == "check":
            plan, files = check(args.out.resolve())
            print(f"Checked {len(files)} planned files for {plan['home']}")
            print(f"Target platform: {plan['target_platform']}")
            for profile, path in plan["catalog_references"].items():
                print(f"  {profile} catalog reference (not an output): {path}")
            for name in sorted(files):
                print(f"  {name}")
            for name, state in plan["sections"].items():
                print(
                    f"  {name}: {len(state['included'])} sections, {len(state['omitted'])} omitted"
                )
        else:
            apply(args.out.resolve())
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as error:
        sys.exit(f"{type(error).__name__}: {error}")
