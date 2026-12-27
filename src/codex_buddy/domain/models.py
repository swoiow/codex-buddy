"""Pure model/provider identity, authority checks and protocol projection."""

import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Self

from codex_buddy.domain.errors import PolicyAuthorityError


def validate_providers(providers):
    """Reject ambiguous or unbounded deployment provider configuration."""
    if (
        providers is None
        or isinstance(providers, (str, bytes))
        or not isinstance(providers, Collection)
    ):
        raise ValueError("Invalid model provider allowlist")
    if (
        len(providers) > 16
        or any(
            not isinstance(p, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", p) for p in providers
        )
        or len(set(providers)) != len(providers)
    ):
        raise ValueError("Invalid model provider allowlist")


EFFORT_PATTERN = r"[A-Za-z0-9_-]{1,32}"


def valid_effort(value: object) -> bool:
    """One reasoning-effort token; catalog membership is checked separately."""
    return isinstance(value, str) and re.fullmatch(EFFORT_PATTERN, value) is not None


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelSelection:
    """An explicit model/provider choice, independent of deployment authority.

    ``effort`` is the reasoning level for turns dispatched under this
    selection; None inherits the Codex configuration default. Effort is
    bound to the model because the catalog publishes supported levels
    per model, never as a free-standing deployment setting.
    """

    model: str
    provider: str | None
    effort: str | None = None

    def __post_init__(self) -> None:
        """Require valid structural identity without consulting the deployment."""
        if (
            not isinstance(self.model, str)
            or not 0 < len(self.model) <= 200
            or self.model != self.model.strip()
            or (
                self.provider is not None
                and (
                    not isinstance(self.provider, str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", self.provider)
                )
            )
            or (self.effort is not None and not valid_effort(self.effort))
        ):
            raise ValueError("Invalid model or provider")

    @classmethod
    def from_payload(cls, data: object) -> Self | None:
        """An explicit empty object means native defaults.

        The effort key is optional on decode so selections persisted
        before effort existed restore as inherit-default; every writer
        emits the full three-key shape.
        """
        if not isinstance(data, dict):
            raise ValueError("Invalid model selection")
        if not data:
            return None
        if set(data) not in ({"model", "provider"}, {"model", "provider", "effort"}):
            raise ValueError("Invalid model selection")
        return cls(model=data["model"], provider=data["provider"], effort=data.get("effort"))

    def authorize(self, providers: Collection[str]) -> None:
        """Check the current deployment independently of snapshot parsing."""
        if self.provider is not None and self.provider not in providers:
            raise PolicyAuthorityError("Provider is not authorized")

    def runtime_params(self) -> dict[str, str]:
        """Map explicit selection to thread-level Codex fields.

        Effort is deliberately absent: it is a per-turn field, and the
        thread resume/start response does not echo it back for the
        selection confirmation check.
        """
        params = {"model": self.model}
        if self.provider is not None:
            params["modelProvider"] = self.provider
        return params

    def turn_params(self) -> dict[str, str]:
        """Map explicit selection to turn/start fields."""
        params = {"model": self.model}
        if self.effort is not None:
            params["effort"] = self.effort
        return params


def runtime_params(selection: ModelSelection | None) -> dict[str, str]:
    """Project the validated selection directly to the native protocol."""
    return selection.runtime_params() if selection is not None else {}
