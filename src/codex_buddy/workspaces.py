"""Deployment-owned workspace identities and canonical execution roots."""

import re
from pathlib import Path


def canonical_root(value):
    """Resolve an existing absolute directory; never accept client paths."""
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError("Workspace root must be an absolute directory")
    try:
        path = Path(value).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("Workspace root cannot be resolved") from exc
    if not path.is_dir():
        raise ValueError("Workspace root must be a directory")
    return str(path)


def workspace_catalog(cfg):
    """Validate configured IDs, labels and roots, including the legacy workspace."""
    entries = list(cfg.workspaces)
    if cfg.dynamic_workspace:
        entries.insert(
            0, ("default", {"path": cfg.dynamic_workspace, "label": "Default workspace"})
        )
    if len(entries) > 32:
        raise ValueError("At most 32 workspaces are supported")
    result = {}
    roots = set()
    for key, spec in entries:
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", key)
            or key in result
            or not isinstance(spec, dict)
            or set(spec) - {"path", "label"}
        ):
            raise ValueError("Invalid workspace declaration")
        label = spec.get("label", key)
        if not isinstance(label, str) or not 0 < len(label.strip()) <= 100:
            raise ValueError("Invalid workspace label")
        root = canonical_root(spec.get("path"))
        if root in roots:
            raise ValueError("Workspace roots must be distinct")
        roots.add(root)
        result[key] = {"path": root, "label": label.strip()}
    return result


def select_workspace(catalog, data):
    """Select an authorized ID, not an arbitrary filesystem path."""
    if not isinstance(data, dict) or "workspace" in data or "cwd" in data:
        raise ValueError("Select a configured workspace_id")
    key = data.get("workspace_id")
    if key is not None and not isinstance(key, str):
        raise ValueError("Unknown or missing workspace_id")
    return resolve_workspace(catalog, key)


def resolve_workspace(catalog: dict, key: str | None) -> str:
    """Resolve a configured workspace identity at the deployment authority boundary."""
    if key is None and len(catalog) == 1:
        key = next(iter(catalog))
    if key is None or key not in catalog:
        raise ValueError("Unknown or missing workspace_id")
    path = catalog[key]["path"]
    if canonical_root(path) != path:
        raise ValueError("Workspace root changed; restart with verified configuration")
    return path


def public_workspaces(catalog):
    """Project labels and policy without leaking server filesystem paths."""
    return [
        {"id": key, "label": item["label"], "policy": "read-only"} for key, item in catalog.items()
    ]
