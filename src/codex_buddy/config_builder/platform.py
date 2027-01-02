"""Static target/backend compatibility checks, separate from provider policy."""

import os

from .model import Config, table


def target_platform(explicit: str | None, shared: Config, profiles: tuple[Config, ...]) -> str:
    """Resolve the deployment target, not the build host alone."""
    if explicit is not None:
        if explicit not in ("windows", "posix"):
            raise ValueError("target_platform must be windows or posix")
        return explicit
    if os.name == "nt" or any(
        "sandbox" in table(config, "windows") for config in (shared, *profiles)
    ):
        return "windows"
    return "posix"


def permission_filesystem(config: Config, label: str) -> Config | None:
    """Return a named custom filesystem profile, or None for native defaults."""
    if "sandbox_mode" in config:
        if config["sandbox_mode"] not in ("read-only", "workspace-write", "danger-full-access"):
            raise ValueError(f"{label}: unknown legacy sandbox_mode")
        return None
    name = config.get("default_permissions")
    if name is None or name in (":workspace", ":read-only", ":danger-full-access"):
        return None
    if not isinstance(name, str) or name not in table(config, "permissions"):
        raise ValueError(f"{label}: unknown default_permissions {name!r}")
    return table(table(table(config, "permissions"), name), "filesystem")


def access_at_root(filesystem: Config) -> object:
    """Conservatively evaluate the portable symbolic root entry."""
    root = filesystem.get(":root")
    if isinstance(root, dict):
        return root.get(".")
    return root


def has_denied_reads(filesystem: Config) -> bool:
    """Identify deny entries even inside workspace-scoped subtrees."""
    return any(
        value == "deny" or isinstance(value, dict) and has_denied_reads(value)
        for value in filesystem.values()
    )


def validate_platform(config: Config, target: str, label: str) -> None:
    """Reject known unsupported policies before emitting a review plan.

    Native Windows elevated requires effective root read. This static check
    checks the necessary portable symbolic root grant, not device setup or
    every runtime-specific path. Never auto-grant broader permissions.
    """
    filesystem = permission_filesystem(config, label)
    if target != "windows":
        return
    backend = table(config, "windows").get("sandbox", "elevated")
    if backend not in ("elevated", "unelevated", "mxc"):
        raise ValueError(f"{label}: unknown Windows sandbox backend {backend!r}")
    if filesystem is None or backend == "mxc":
        return
    if backend in ("elevated", "unelevated") and access_at_root(filesystem) not in (
        "read",
        "write",
    ):
        raise ValueError(
            f"{label}: Windows {backend} cannot use this narrow read profile; "
            "effective portable :root read access is required. Select a compatible explicit "
            "permission profile or another supported target; Buddy will not widen access."
        )
    if backend == "unelevated" and has_denied_reads(filesystem):
        raise ValueError(
            f"{label}: Windows unelevated cannot enforce deny-read entries. "
            "Select a supported backend or another explicit profile."
        )
