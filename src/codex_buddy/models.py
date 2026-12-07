"""Bounded runtime catalog and explicit model/provider selection."""

import asyncio
import re
from dataclasses import dataclass
from time import monotonic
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
            or (self.provider is not None and (
                not isinstance(self.provider, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", self.provider)
            ))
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


async def read_models(request, provider):
    """Read a complete, bounded catalog with opaque cursor handling."""
    result = {}
    cursors = set()
    params = {"limit": 64, "includeHidden": False}
    if provider is not None:
        params["modelProvider"] = provider
    for _ in range(8):
        page = await request("model/list", dict(params))
        if not isinstance(page, dict) or not isinstance(page.get("data"), list):
            raise ValueError("Invalid model catalog")
        if len(page["data"]) > 64:
            raise ValueError("Model page exceeds limit")
        for item in page["data"]:
            if not isinstance(item, dict):
                raise ValueError("Invalid model entry")
            if item.get("hidden") is True:
                continue
            model = item.get("model")
            if not isinstance(model, str) or not 0 < len(model) <= 200:
                raise ValueError("Invalid model identity")
            label = item.get("displayName")
            result[model] = {
                "model": model,
                "label": label[:200] if isinstance(label, str) and label else model,
                "default": item.get("isDefault") is True,
            }
        cursor = page.get("nextCursor")
        if cursor is None:
            return list(result.values())
        if not isinstance(cursor, str) or not cursor or len(cursor) > 4096 or cursor in cursors:
            raise ValueError("Invalid model catalog cursor")
        cursors.add(cursor)
        params["cursor"] = cursor
    raise ValueError("Model catalog exceeds page budget")


class ModelCatalog:
    """Provider-scoped cache; discovery is not an inference entitlement check."""

    def __init__(self, providers, discover, *, ttl=120, clock=monotonic):
        """Bind the deployment allowlist, discovery transport and cache clock."""
        self.providers = tuple(providers)
        validate_providers(self.providers)
        self.discover = discover
        self.ttl = ttl
        self.clock = clock
        self.cache = {}
        self.lock = asyncio.Lock()

    def _fresh(self, provider):
        record = self.cache.get(provider)
        if record and self.clock() - record[0] < self.ttl:
            return record[1]
        return None

    async def list(self, provider):
        """Share discovery calls and never publish incomplete results."""
        if provider is not None and provider not in self.providers:
            raise ValueError("Provider is not authorized")
        async with self.lock:
            models = self._fresh(provider)
            if models is None:
                self.cache.pop(provider, None)
                async with asyncio.timeout(15):
                    models = await self.discover(provider)
                self.cache[provider] = (self.clock(), models)
            return {"provider": provider, "models": models}

    def authorize(self, selection):
        """Require membership in the fresh provider-specific catalog."""
        selected = validate_selection(selection, self.providers)
        if selected:
            models = self._fresh(selected["provider"])
            if models is None or not any(m["model"] == selected["model"] for m in models):
                raise ValueError("Discover the selected provider/model before submitting")
        return selected
