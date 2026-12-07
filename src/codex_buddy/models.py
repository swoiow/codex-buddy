"""Pure model/provider identity, authority checks and protocol projection."""

import re
from dataclasses import dataclass
from typing import Self


def validate_providers(providers):
    """Reject ambiguous or unbounded deployment provider configuration."""
    if (
        len(providers) > 16
        or any(
            not isinstance(p, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", p) for p in providers
        )
        or len(set(providers)) != len(providers)
    ):
        raise ValueError("Invalid model provider allowlist")


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelSelection:
    """An explicit model/provider choice, independent of deployment authority."""

    model: str
    provider: str | None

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
        ):
            raise ValueError("Invalid model or provider")

    @classmethod
    def from_payload(cls, data: object) -> Self | None:
        """An explicit empty object means native defaults."""
        if data == {}:
            return None
        if not isinstance(data, dict) or set(data) != {"model", "provider"}:
            raise ValueError("Invalid model selection")
        return cls(model=data["model"], provider=data["provider"])

    def authorize(self, providers) -> None:
        """Check the current deployment independently of snapshot parsing."""
        if self.provider is not None and self.provider not in providers:
            raise ValueError("Provider is not authorized")

    def as_dict(self) -> dict[str, str | None]:
        """Return the wire representation."""
        return {"model": self.model, "provider": self.provider}

    def runtime_params(self) -> dict[str, str]:
        """Map explicit selection to Codex fields."""
        params = {"model": self.model}
        if self.provider is not None:
            params["modelProvider"] = self.provider
        return params


def validate_selection(selection, providers):
    """Validate selection at an execution boundary."""
    selected = ModelSelection.from_payload(selection)
    if selected is None:
        return {}
    selected.authorize(providers)
    return selected.as_dict()


def runtime_params(selection):
    """Map optional explicit selection to native protocol fields."""
    selected = ModelSelection.from_payload(selection or {})
    return selected.runtime_params() if selected else {}


def verify_selection(response, selection):
    """Block explicit selection mismatch before attaching an execution connection."""
    if any(response.get(key) != value for key, value in runtime_params(selection).items()):
        raise ValueError("App Server did not confirm model/provider selection")
