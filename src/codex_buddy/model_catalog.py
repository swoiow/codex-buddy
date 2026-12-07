"""Provider-scoped model discovery and bounded runtime catalog."""

import asyncio
from time import monotonic

from .errors import RuntimeAuthorityError, RuntimeProtocolError, RuntimeTransportError
from .models import ModelSelection, validate_providers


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
            raise RuntimeProtocolError("Invalid model catalog")
        if len(page["data"]) > 64:
            raise RuntimeProtocolError("Model page exceeds limit")
        for item in page["data"]:
            if not isinstance(item, dict):
                raise RuntimeProtocolError("Invalid model entry")
            if item.get("hidden") is True:
                continue
            model = item.get("model")
            if not isinstance(model, str) or not 0 < len(model) <= 200:
                raise RuntimeProtocolError("Invalid model identity")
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
            raise RuntimeProtocolError("Invalid model catalog cursor")
        cursors.add(cursor)
        params["cursor"] = cursor
    raise RuntimeProtocolError("Model catalog exceeds page budget")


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
            raise RuntimeAuthorityError("Provider is not authorized")
        async with self.lock:
            models = self._fresh(provider)
            if models is None:
                self.cache.pop(provider, None)
                try:
                    async with asyncio.timeout(15):
                        models = await self.discover(provider)
                except TimeoutError as exc:
                    raise RuntimeTransportError("Model discovery timed out") from exc
                self.cache[provider] = (self.clock(), models)
            return {"provider": provider, "models": models}

    def authorize(self, selection: ModelSelection | None) -> None:
        """Require an explicit choice to belong to its fresh provider catalog."""
        if selection is None:
            return
        selection.authorize(self.providers)
        models = self._fresh(selection.provider)
        if models is None or not any(m["model"] == selection.model for m in models):
            raise RuntimeAuthorityError("Discover the selected provider/model before submitting")
