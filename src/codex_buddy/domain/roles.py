"""Deployment-owned legacy routing prompts, separate from custom team roles."""

import tomllib
from collections.abc import Mapping
from importlib.resources import files
from types import MappingProxyType

from codex_buddy.domain.validation import bounded_text


def load_role_prompts(overrides: Mapping[str, str] | None = None) -> Mapping[str, str]:
    """Return immutable role-to-prompt bindings from packaged TOML and local overrides."""
    defaults = tomllib.loads(
        files("codex_buddy.domain").joinpath("roles.toml").read_text(encoding="utf-8")
    )["roles"]
    if overrides is not None:
        if overrides.keys() - defaults.keys():
            raise ValueError("Unknown legacy routing role; use a composed team for custom roles")
        defaults.update(overrides)
    return MappingProxyType(
        {key: bounded_text(value, 8000, ValueError) for key, value in defaults.items()}
    )


DEFAULT_ROLE_PROMPTS = load_role_prompts()


def known_role(value: object) -> bool:
    """Whether a value names a deployment legacy routing role.

    The single role-membership predicate for job and workflow records;
    deployment-configured prompt mappings are checked against their own
    mapping at their own boundary, not through this predicate.
    """
    return isinstance(value, str) and value in DEFAULT_ROLE_PROMPTS
