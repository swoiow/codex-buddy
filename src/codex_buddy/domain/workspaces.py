"""Deployment-owned workspace identities and canonical execution roots."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from codex_buddy.domain.errors import WorkspaceError
from codex_buddy.wire import construct_record, project


def canonical_root(value: str) -> str:
    """Resolve an existing absolute directory; never accept client paths."""
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise WorkspaceError("Workspace root must be an absolute directory")
    try:
        path = Path(value).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise WorkspaceError("Workspace root cannot be resolved") from exc
    if not path.is_dir():
        raise WorkspaceError("Workspace root must be a directory")
    return str(path)


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkspaceSpec:
    """Deployment-owned workspace identity, canonical directory and display label."""

    id: str
    path: str
    label: str

    def __post_init__(self) -> None:
        """Establish one safe identity and canonical existing root."""
        if not isinstance(self.id, str) or not re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", self.id
        ):
            raise WorkspaceError("Invalid workspace identity")
        if not isinstance(self.label, str) or not 0 < len(self.label.strip()) <= 100:
            raise WorkspaceError("Invalid workspace label")
        object.__setattr__(self, "path", canonical_root(self.path))
        object.__setattr__(self, "label", self.label.strip())


type WorkspaceCatalog = Mapping[str, WorkspaceSpec]


def decode_workspace_specs(data: Mapping[str, object]) -> tuple[WorkspaceSpec, ...]:
    """Decode TOML workspace tables into immutable workspace declarations."""

    def decode(key: str, *, path: str, label: str | None = None) -> WorkspaceSpec:
        return WorkspaceSpec(id=key, path=path, label=key if label is None else label)

    return tuple(
        construct_record(lambda **fields: decode(key, **fields), spec) for key, spec in data.items()
    )


def build_workspace_catalog(
    entries: tuple[WorkspaceSpec, ...],
    default_root: str = "",
) -> WorkspaceCatalog:
    """Return a read-only ID index; reject duplicate identities, roots or excess capacity."""
    if default_root:
        entries = (
            WorkspaceSpec(id="default", path=default_root, label="Default workspace"),
            *entries,
        )
    if len(entries) > 32:
        raise WorkspaceError("At most 32 workspaces are supported")
    catalog = {entry.id: entry for entry in entries}
    if len(catalog) != len(entries):
        raise WorkspaceError("Workspace identities must be distinct")
    if len({entry.path for entry in entries}) != len(entries):
        raise WorkspaceError("Workspace roots must be distinct")
    return MappingProxyType(catalog)


def select_workspace(catalog: WorkspaceCatalog, data: object) -> str:
    """Decode the HTTP workspace selector and return its authorized canonical path."""
    if not isinstance(data, dict) or "workspace" in data or "cwd" in data:
        raise WorkspaceError("Select a configured workspace_id")
    key = data.get("workspace_id")
    if key is not None and not isinstance(key, str):
        raise WorkspaceError("Unknown or missing workspace_id")
    return resolve_workspace(catalog, key)


def resolve_workspace(catalog: WorkspaceCatalog, key: str | None) -> str:
    """Return the configured canonical directory; fail if deployment authority changed."""
    if key is None and len(catalog) == 1:
        key = next(iter(catalog))
    if key is None or key not in catalog:
        raise WorkspaceError("Unknown or missing workspace_id")
    path = catalog[key].path
    if canonical_root(path) != path:
        raise WorkspaceError("Workspace root changed; restart with verified configuration")
    return path


@dataclass(frozen=True, slots=True, kw_only=True)
class PublicWorkspace:
    """Safe browser-facing workspace metadata, deliberately excluding server paths."""

    id: str
    label: str
    policy: str = "read-only"


def public_workspaces(catalog: WorkspaceCatalog) -> list[dict[str, str]]:
    """Return the browser projection of workspace identities, labels and policy."""
    return project(
        tuple(PublicWorkspace(id=item.id, label=item.label) for item in catalog.values())
    )
