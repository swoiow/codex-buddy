"""Compose native profile configurations and documents without writing them."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .model import Blueprint, Config, DocumentInput, Profile, merge, source_file, table
from .platform import permission_filesystem, target_platform, validate_platform
from .render import Rendered, render


@dataclass(frozen=True, slots=True)
class Compilation:
    """Read-only native artifact plan and input references."""

    configs: dict[str, Config]
    documents: dict[str, str]
    inputs: tuple[Path, ...]
    sections: dict[str, dict[str, list[str]]]
    catalogs: dict[str, Path]
    target: str


def catalog_path(profile: Profile, root: Path, home: Path, explicit: Path | None) -> Path | None:
    """Resolve a policy-permitted existing catalog without taking ownership of it."""
    mode = profile.policy.catalog
    if mode == "forbidden":
        if explicit is not None or profile.catalog_file is not None:
            raise ValueError(f"{profile.id}: selected policy forbids custom model catalog")
        return None
    path = explicit
    if path is None and profile.catalog_file is not None:
        path = source_file(root, profile.catalog_file)
    if path is None and mode == "required":
        path = home / f"model-catalogs/{profile.id}.json"
    if path is not None:
        path = path.resolve()
        if not path.is_file():
            raise ValueError(
                f"{profile.id}: missing model catalog; supply --catalog {profile.id}=PATH"
            )
    return path


def validate_effective(profile: Profile, effective: Config) -> None:
    """Validate a composed profile's provider, permissions and MCP transport constraints."""
    id, policy = profile.id, profile.policy
    provider = effective["model_provider"]
    if policy.provider == "native" and provider != "openai":
        raise ValueError(f"{id}: policy requires native OpenAI provider")
    if policy.provider == "custom" and provider == "openai":
        raise ValueError(f"{id}: policy requires custom provider")
    if provider != "openai" and provider not in table(effective, "model_providers"):
        raise ValueError(f"{id}: provider {provider} is not configured")
    servers = table(effective, "mcp_servers")
    if set(policy.required_mcp) - set(servers):
        raise ValueError(f"{id}: missing required MCP servers")
    for name, server in servers.items():
        if not isinstance(server, dict) or bool(server.get("command")) == bool(server.get("url")):
            raise ValueError(f"{id}: {name} requires exactly one MCP transport")
        if not re.fullmatch(r"[\w.-]+", name):
            raise ValueError(f"{id}: invalid MCP server name")
    filesystem = permission_filesystem(effective, id)
    if policy.permission == "named" and not filesystem:
        raise ValueError(
            f"{id}: policy requires a named managed permission profile; "
            "legacy sandbox_mode or built-in preset cannot substitute"
        )
    if "memory_tool" in table(effective, "features"):
        raise ValueError(f"{id}: legacy memory_tool feature")


def compile_blueprint(blueprint: Blueprint, home: Path, overrides: dict[str, Path]) -> Compilation:
    """Render source documents and compile native layers for the requested home."""
    if set(overrides) - {profile.id for profile in blueprint.profiles}:
        raise ValueError("Catalog override references an unknown profile")
    configs = {"config.toml": blueprint.shared}
    documents: dict[str, str] = {}
    inputs = list(blueprint.inputs)
    sections: dict[str, dict[str, list[str]]] = {}
    used_paths = {"config.toml"}
    catalogs: dict[str, Path] = {}
    target = target_platform(
        blueprint.target_platform,
        blueprint.shared,
        tuple(merge(p.config, p.policy.enforce) for p in blueprint.profiles),
    )
    validate_platform(blueprint.shared, target, "shared/default")

    def register(name: str, text: str) -> None:
        if name.casefold() in used_paths:
            raise ValueError(f"Generated destination collision: {name}")
        used_paths.add(name.casefold())
        documents[name] = text

    def doc(name: str, result: Rendered) -> None:
        sections[name] = {"included": list(result.included), "omitted": list(result.omitted)}
        if result.text:
            register(name, result.text)

    shared = render(blueprint.templates.agents, blueprint.agents)
    if not shared.text:
        raise ValueError("Shared AGENTS document cannot be empty")
    doc("AGENTS.md", shared)
    for profile in blueprint.profiles:
        id = profile.id
        key = profile.agents.key
        layer = merge(profile.config, profile.policy.enforce)
        effective = merge(blueprint.shared, layer)
        validate_effective(profile, effective)
        validate_platform(effective, target, id)
        # Codex validates the writable profile before merging the shared layer.
        # Materialize only overridden MCP objects so each has its native transport.
        if "mcp_servers" in layer:
            layer["mcp_servers"] = {
                name: effective["mcp_servers"][name] for name in table(layer, "mcp_servers")
            }
        agents = render(blueprint.templates.agents, profile.agents, profile.policy.required_agents)
        doc(f"AGENTS.{key}.md", agents)
        if agents.text:
            layer["developer_instructions"] = agents.text
        instruction = profile.instruction
        if instruction is None:
            instruction = DocumentInput(
                key, blueprint.instruction.values if blueprint.instruction else {}
            )
        base = render(
            blueprint.templates.instruction, instruction, profile.policy.required_instruction
        )
        base_name = f"instructions/{key}.md"
        doc(base_name, base)
        if base.text:
            layer["model_instructions_file"] = (home / base_name).as_posix()
        path = catalog_path(profile, blueprint.root, home, overrides.get(id))
        if path is not None:
            catalog = path.read_bytes().decode("utf-8")
            payload = json.loads(catalog.lstrip("\ufeff"))
            if not isinstance(payload, dict):
                raise ValueError(f"{id}: expected catalog object")
            models = payload.get("models")
            if (
                not isinstance(models, list)
                or sum(isinstance(m, dict) and m.get("slug") == layer["model"] for m in models) != 1
            ):
                raise ValueError(f"{id}: catalog must contain selected model exactly once")
            layer["model_catalog_json"] = path.as_posix()
            catalogs[id] = path
            inputs.append(path)
        filename = f"{id}.config.toml"
        if filename.casefold() in used_paths:
            raise ValueError(f"Generated destination collision: {filename}")
        used_paths.add(filename.casefold())
        configs[filename] = layer
    # Detect colliding document keys even when one document is empty: filename
    # ownership must remain unambiguous for later edits.
    if len({p.agents.key.casefold() for p in blueprint.profiles}) != len(blueprint.profiles):
        raise ValueError("Profile document keys collide")
    return Compilation(configs, documents, tuple(dict.fromkeys(inputs)), sections, catalogs, target)
