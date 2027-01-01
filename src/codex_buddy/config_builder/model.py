"""Typed, validated source DTOs for templates, policies and profiles."""

import copy
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


Config = dict[str, Any]
NS = "codex-config-buddy"
RESOURCE = Path(__file__).resolve().parent / "resources"
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
MANAGED_KEYS = {
    "developer_instructions",
    "model_instructions_file",
    "model_catalog_json",
    "experimental_instructions_file",
    "profile",
    "profiles",
    "project_doc_fallback_filenames",
}


def read_toml(path: Path) -> Config:
    """Decode a local TOML source into a configuration mapping."""
    return tomllib.loads(path.read_text(encoding="utf-8-sig"))


def table(data: Config, key: str) -> Config:
    """Read a named TOML table or return an empty table when absent."""
    result = data.get(key, {})
    if not isinstance(result, dict):
        raise ValueError(f"{key} must be a TOML table")
    return result


def keys(data: Config, permitted: set[str], label: str) -> None:
    """Reject unsupported fields at the specified schema boundary."""
    unknown = set(data) - permitted
    if unknown:
        raise ValueError(f"{label}: unknown keys {', '.join(sorted(unknown))}")


def string(value: Any, label: str) -> str:
    """Require a nonblank textual setting."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}: expected nonempty text")
    return value


def sequence(value: Any, label: str) -> tuple[str, ...]:
    """Require a list of distinct nonempty string settings."""
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise ValueError(f"{label}: expected list of nonempty strings")
    if len(set(value)) != len(value):
        raise ValueError(f"{label}: duplicate values")
    return tuple(value)


def slug(value: Any, label: str) -> str:
    """Validate a portable filename-safe identifier."""
    if (
        not isinstance(value, str)
        or not SLUG.fullmatch(value)
        or value.endswith(".")
        or value.split(".")[0].upper() in RESERVED
    ):
        raise ValueError(f"{label}: unsafe identifier {value!r}")
    return value


def profile_ids(namespace: Config) -> tuple[str, ...]:
    """Validate the ordered list of configured profile identifiers."""
    ids = sequence(namespace.get("profiles"), "profiles")
    if not ids or len({profile.casefold() for profile in ids}) != len(ids):
        raise ValueError("Specify distinct profile IDs")
    for profile in ids:
        slug(profile, "profile")
        if profile.casefold() in {"shared", "templates", "policies", "config"}:
            raise ValueError(f"Reserved profile ID: {profile}")
    return ids


def merge(base: Config, overrides: Config) -> Config:
    """Recursively merge tables; scalars and arrays replace, not append."""
    result = copy.deepcopy(base)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def source_file(root: Path, name: str) -> Path:
    """Resolve an existing relative file without escaping or following source aliases."""
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        raise ValueError("Source file references must be relative")
    path = root / name
    if not path.is_relative_to(root) or path.resolve() != path or not path.is_file():
        raise ValueError(f"Missing or unsafe source file: {name}")
    return path


def native_config(data: Config, label: str) -> Config:
    """Get native settings while forbidding builder-owned selector keys."""
    cfg = table(data, "config")
    if MANAGED_KEYS & cfg.keys():
        raise ValueError(
            f"{label}: use Buddy managed fields, not raw native instruction/catalog selectors"
        )
    return cfg


@dataclass(frozen=True, slots=True)
class Section:
    """One independently rendered section in an ordered layout."""

    id: str
    body: str
    heading: str = ""
    required: bool = False

    @classmethod
    def read(cls, name: str, item: Config) -> "Section":
        """Validate a section's layout definition."""
        if not IDENTIFIER.fullmatch(name):
            raise ValueError(f"Invalid section ID: {name}")
        keys(item, {"body", "heading", "required"}, f"Section {name}")
        heading, required = item.get("heading", ""), item.get("required", False)
        if not isinstance(heading, str) or not isinstance(required, bool):
            raise ValueError(f"Section {name}: invalid heading/required")
        return cls(name, string(item.get("body"), f"{name}.body"), heading, required)


@dataclass(frozen=True, slots=True)
class Layout:
    """Ordered set of renderable sections."""

    sections: tuple[Section, ...]

    @classmethod
    def read(cls, data: Config) -> "Layout":
        """Read and validate a document layout."""
        keys(data, {"sections"}, "Layout")
        sections = table(data, "sections")
        if not sections:
            raise ValueError("Layout requires sections")
        return cls(tuple(Section.read(name, table(sections, name)) for name in sections))


@dataclass(frozen=True, slots=True)
class Templates:
    """Shared layout registry for agent and model-base documents."""

    agents: Layout
    instruction: Layout

    @classmethod
    def read(cls, path: Path) -> "Templates":
        """Load both supported document layouts."""
        data = read_toml(path)
        keys(data, {"agents", "instruction"}, "Templates")
        return cls(Layout.read(table(data, "agents")), Layout.read(table(data, "instruction")))


@dataclass(frozen=True, slots=True)
class DocumentInput:
    """Resolved document key and literal section values."""

    key: str
    values: dict[str, str]

    @classmethod
    def read(cls, data: Config, label: str, model: str | None) -> "DocumentInput":
        """Validate source KV and resolve a model filename placeholder."""
        if len(data) != 1:
            raise ValueError(f"{label}: exactly one document key is required")
        raw, values = next(iter(data.items()))
        key = slug(model if raw == "${model}" else raw, label)
        if not isinstance(values, dict):
            raise ValueError(f"{label}: expected section KV table (not whole Markdown text)")
        for name, value in values.items():
            if not IDENTIFIER.fullmatch(name) or not isinstance(value, str):
                raise ValueError(f"{label}: section values must be named strings")
        return cls(key, values)


@dataclass(frozen=True, slots=True)
class Policy:
    """Declarative provider constraints, required inputs, and enforced native overlay."""

    name: str
    provider: str
    catalog: str
    required_agents: tuple[str, ...]
    required_instruction: tuple[str, ...]
    required_mcp: tuple[str, ...]
    permission: str
    enforce: Config

    @classmethod
    def read(cls, name: str, data: Config) -> "Policy":
        """Decode a named policy and reject unsupported configuration modes."""
        slug(name, "policy")
        keys(
            data,
            {
                "provider",
                "catalog",
                "required_agents",
                "required_instruction",
                "required_mcp",
                "permission",
                "enforce",
            },
            name,
        )
        provider = data.get("provider", "any")
        catalog = data.get("catalog", "optional")
        if provider not in ("native", "custom", "any") or catalog not in (
            "required",
            "forbidden",
            "optional",
        ):
            raise ValueError(f"{name}: invalid provider/catalog mode")
        permission = data.get("permission", "any")
        if permission not in ("any", "named"):
            raise ValueError(f"{name}: invalid permission policy")
        enforce = table(data, "enforce")
        if MANAGED_KEYS & enforce.keys() or {"model", "model_provider"} & enforce.keys():
            raise ValueError(f"{name}: policy cannot set model identity or managed native fields")
        platform_keys = {
            "default_permissions",
            "permissions",
            "windows",
            "sandbox_mode",
            "sandbox_workspace_write",
        }
        if platform_keys & enforce.keys() or "prefer_mxc" in table(enforce, "features"):
            raise ValueError(
                f"{name}: move platform permission/backend settings from policy.enforce to [config]"
            )
        return cls(
            name,
            provider,
            catalog,
            sequence(data.get("required_agents", []), name),
            sequence(data.get("required_instruction", []), name),
            sequence(data.get("required_mcp", []), name),
            permission,
            enforce,
        )


@dataclass(frozen=True, slots=True)
class Profile:
    """One model profile and its selected policy and documents."""

    id: str
    config: Config
    agents: DocumentInput
    instruction: DocumentInput | None
    policy: Policy
    catalog_file: str | None

    @classmethod
    def read(cls, root: Path, id: str, policies: dict[str, Policy]) -> "Profile":
        """Read a declared profile from its source TOML."""
        data = read_toml(source_file(root, f"{id}.toml"))
        keys(data, {NS, "config", "catalog"}, id)
        cfg = native_config(data, id)
        for field in ("model", "model_provider", "model_reasoning_effort"):
            string(cfg.get(field), f"{id}.{field}")
        ns = table(data, NS)
        keys(ns, {"policy", "agents", "instruction"}, id)
        policy_id = string(ns.get("policy"), f"{id}.policy")
        if policy_id not in policies:
            raise ValueError(f"{id}: unknown policy {policy_id}")
        agents, instruction = documents(ns, id, cfg["model"])
        if agents.key.casefold() == "shared":
            raise ValueError("Profile document key cannot be shared")
        catalog = table(data, "catalog")
        keys(catalog, {"file"}, f"{id}.catalog")
        file = catalog.get("file")
        if file is not None:
            string(file, f"{id}.catalog.file")
        return cls(id, cfg, agents, instruction, policies[policy_id], file)


def documents(
    ns: Config, label: str, model: str | None
) -> tuple[DocumentInput, DocumentInput | None]:
    """Read and reconcile the agent and model-base document keys."""
    agents = table(ns, "agents")
    keys(agents, {"md"}, label)
    a = DocumentInput.read(table(agents, "md"), label, model)
    i = DocumentInput.read(table(ns, "instruction"), label, model) if "instruction" in ns else None
    if i is not None and i.key != a.key:
        raise ValueError(f"{label}: AGENTS and instruction need the same resolved key")
    return a, i


@dataclass(frozen=True, slots=True)
class Blueprint:
    """Validated source composition and its input file inventory."""

    root: Path
    shared: Config
    agents: DocumentInput
    instruction: DocumentInput | None
    profiles: tuple[Profile, ...]
    templates: Templates
    inputs: tuple[Path, ...]
    target_platform: str | None

    @classmethod
    def read(cls, root: Path) -> "Blueprint":
        """Load shared data, profile DTOs, templates and policies."""
        shared_path = source_file(root, "shared.toml")
        data = read_toml(shared_path)
        keys(data, {NS, "config"}, "shared.toml")
        ns = table(data, NS)
        keys(ns, {"profiles", "agents", "instruction", "target_platform"}, "shared namespace")
        ids = profile_ids(ns)
        a, i = documents(ns, "shared", None)
        if a.key != "shared":
            raise ValueError("Shared AGENTS key must be shared")

        def resource(name: str) -> Path:
            if (root / name).exists() or (root / name).is_symlink():
                return source_file(root, name)
            return source_file(RESOURCE, name)

        tpl, pol = resource("templates.toml"), resource("policies.toml")
        policy_doc = read_toml(pol)
        keys(policy_doc, {"policies"}, "policies.toml")
        items = table(policy_doc, "policies")
        policies = {name: Policy.read(name, table(items, name)) for name in items}
        profiles = tuple(Profile.read(root, id, policies) for id in ids)
        return cls(
            root,
            native_config(data, "shared"),
            a,
            i,
            profiles,
            Templates.read(tpl),
            (shared_path, tpl, pol, *(source_file(root, f"{id}.toml") for id in ids)),
            ns.get("target_platform"),
        )
