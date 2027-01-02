"""Provider-scoped model discovery and bounded runtime catalog."""

import asyncio
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from time import monotonic

from codex_buddy.domain.errors import PolicyAuthorityError
from codex_buddy.domain.models import ModelSelection, valid_effort, validate_providers
from codex_buddy.runtime.errors import (
    CatalogPreconditionError,
    RuntimeProtocolError,
    RuntimeTransportError,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelEntry:
    """One visible native model, independent of its wire representation."""

    model: str
    label: str
    default: bool = False
    supported_efforts: tuple[str, ...] = ()
    default_effort: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class CatalogSnapshot:
    """Complete provider-scoped discovery, with its cache clock."""

    observed: float
    models: tuple[ModelEntry, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class ProviderCatalog:
    """Public catalog projection, distinct from the cache record."""

    provider: str | None
    models: tuple[ModelEntry, ...]


type ModelRequest = Callable[[str, dict[str, object]], Awaitable[object]]
type DiscoverModels = Callable[[str | None], Awaitable[tuple[ModelEntry, ...]]]


def model_efforts(item: dict[str, object]) -> tuple[tuple[str, ...], str | None]:
    """Decode advertised choices; older catalogs can omit effort metadata."""
    options = item.get("supportedReasoningEfforts", [])
    if not isinstance(options, list) or len(options) > 64:
        raise RuntimeProtocolError("Invalid reasoning effort catalog")
    efforts = []
    for option in options:
        if not isinstance(option, dict) or not valid_effort(option.get("reasoningEffort")):
            raise RuntimeProtocolError("Invalid reasoning effort option")
        effort = option["reasoningEffort"]
        if effort not in efforts:
            efforts.append(effort)
    default = item.get("defaultReasoningEffort")
    if default is not None and not valid_effort(default):
        raise RuntimeProtocolError("Invalid default reasoning effort")
    # Only an explicitly advertised option may be selected.
    return tuple(efforts), default if default in efforts else None


async def read_models(request: ModelRequest, provider: str | None) -> tuple[ModelEntry, ...]:
    """Read a complete, bounded catalog with opaque cursor handling."""
    result: dict[str, ModelEntry] = {}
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
            # Fail closed on visibility: a truthy non-boolean `hidden`
            # (1, "true") must never surface a model the server meant to hide.
            if item.get("hidden"):
                continue
            model = item.get("model")
            if not isinstance(model, str) or not 0 < len(model) <= 200:
                raise RuntimeProtocolError("Invalid model identity")
            efforts, default_effort = model_efforts(item)
            label = item.get("displayName")
            result[model] = ModelEntry(
                model=model,
                label=label[:200] if isinstance(label, str) and label else model,
                # Default stays strict by contrast: promoting a model to the
                # default is an affirmative choice, so only a real boolean
                # true may do it; a truthy encoding must not.
                default=item.get("isDefault") is True,
                supported_efforts=efforts,
                default_effort=default_effort,
            )
        cursor = page.get("nextCursor")
        if cursor is None:
            return tuple(result.values())
        if not isinstance(cursor, str) or not cursor or len(cursor) > 4096 or cursor in cursors:
            raise RuntimeProtocolError("Invalid model catalog cursor")
        cursors.add(cursor)
        params["cursor"] = cursor
    raise RuntimeProtocolError("Model catalog exceeds page budget")


class ModelCatalog:
    """Provider-scoped cache; discovery is not an inference entitlement check."""

    def __init__(
        self,
        providers: Collection[str],
        discover: DiscoverModels,
        *,
        ttl: float = 120,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        """Bind the deployment allowlist, discovery transport and cache clock."""
        self.providers = tuple(providers)
        validate_providers(self.providers)
        self.discover = discover
        self.ttl = ttl
        self.clock = clock
        self.cache: dict[str | None, CatalogSnapshot] = {}
        self.lock = asyncio.Lock()

    def _fresh(self, provider: str | None) -> tuple[ModelEntry, ...] | None:
        record = self.cache.get(provider)
        if record and self.clock() - record.observed < self.ttl:
            return record.models
        return None

    async def list(self, provider: str | None) -> ProviderCatalog:
        """Share discovery calls and never publish incomplete results."""
        if provider is not None and provider not in self.providers:
            raise PolicyAuthorityError("Provider is not authorized")
        # Double-checked freshness: a cache-fresh read must not queue behind
        # another provider's (up to 15s) discovery on the shared lock, while
        # concurrent misses for the same provider still share one discovery
        # via the re-check inside the lock.
        models = self._fresh(provider)
        if models is not None:
            return ProviderCatalog(provider=provider, models=models)
        async with self.lock:
            models = self._fresh(provider)
            if models is None:
                self.cache.pop(provider, None)
                try:
                    async with asyncio.timeout(15):
                        models = await self.discover(provider)
                except TimeoutError as exc:
                    raise RuntimeTransportError("Model discovery timed out") from exc
                self.cache[provider] = CatalogSnapshot(observed=self.clock(), models=models)
            return ProviderCatalog(provider=provider, models=models)

    def authorize(self, selection: ModelSelection | None) -> None:
        """Require an explicit choice to belong to its fresh provider catalog."""
        if selection is None:
            return
        selection.authorize(self.providers)
        models = self._fresh(selection.provider)
        entry = next((m for m in models or () if m.model == selection.model), None)
        if entry is None:
            raise CatalogPreconditionError("Discover the selected provider/model before submitting")
        if selection.effort is not None and selection.effort not in entry.supported_efforts:
            raise CatalogPreconditionError(
                "Reasoning effort is not advertised by the selected model"
            )

    async def ensure_authorized(self, selection: ModelSelection | None) -> None:
        """Authorize a creation-path selection, discovering once on a cold cache.

        Only session creation uses this: authorize stays synchronous and
        fail-closed on every other path, but a first submission must not
        fail solely because nobody has listed models yet in this process.
        A discovery failure propagates with its own semantics, and a model
        the discovery does not publish still fails the precondition.
        """
        if selection is None:
            return
        selection.authorize(self.providers)
        if self._fresh(selection.provider) is None:
            await self.list(selection.provider)
        self.authorize(selection)
