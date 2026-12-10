"""Session creation auto-discovers once on a cold catalog, then fails closed."""

import asyncio
from uuid import uuid4

import pytest
from beeapi import HTTPError

from codex_buddy.app import BuddyController
from codex_buddy.config import Config
from codex_buddy.domain.models import ModelSelection
from codex_buddy.domain.workspaces import WorkspaceSpec
from codex_buddy.runtime.errors import CatalogPreconditionError, RuntimeTransportError
from codex_buddy.runtime.model_catalog import ModelCatalog, ModelEntry


OPERATOR = "o" * 32
SELECTION = ModelSelection(model="m1", provider="provider-a")


class StubRequest:
    """The header/JSON surface the handlers actually read."""

    def __init__(self, payload):
        self.headers = {"authorization": "Bearer " + OPERATOR}
        self._payload = payload

    async def json(self):
        return self._payload


def catalog(discover) -> ModelCatalog:
    return ModelCatalog(("provider-a",), discover)


def test_ensure_discovers_once_on_a_cold_cache():
    async def scenario():
        calls = []

        async def discover(provider):
            calls.append(provider)
            return (ModelEntry(model="m1", label="M1"),)

        models = catalog(discover)
        # The synchronous path is still fail-closed before any discovery.
        with pytest.raises(CatalogPreconditionError):
            models.authorize(SELECTION)
        await models.ensure_authorized(SELECTION)
        assert calls == ["provider-a"]
        # A warm cache does not discover again.
        await models.ensure_authorized(SELECTION)
        assert calls == ["provider-a"]

    asyncio.run(scenario())


def test_ensure_still_fails_closed_when_the_model_is_not_published():
    async def scenario():
        async def discover(provider):
            return (ModelEntry(model="other", label="Other"),)

        models = catalog(discover)
        with pytest.raises(CatalogPreconditionError) as caught:
            await models.ensure_authorized(SELECTION)
        assert str(caught.value) == "Discover the selected provider/model before submitting"

    asyncio.run(scenario())


def test_ensure_propagates_discovery_failure():
    async def scenario():
        async def discover(provider):
            raise RuntimeTransportError("Native connection failed")

        models = catalog(discover)
        with pytest.raises(RuntimeTransportError):
            await models.ensure_authorized(SELECTION)

    asyncio.run(scenario())


def controller(tmp_path, discover) -> BuddyController:
    cfg = Config(
        database=":memory:",
        hook_token="h" * 32,
        read_token="r" * 32,
        origins=(),
        enable_write=True,
        operator_token=OPERATOR,
        workspaces=(WorkspaceSpec(id="project", path=str(tmp_path.resolve()), label="Project"),),
        model_providers=("provider-a",),
    )
    buddy = BuddyController(cfg)
    buddy.model_catalog = catalog(discover)

    class ProvisioningStub:
        def enqueue_session(self, command):
            return {"session_id": str(command.id)}

    buddy.provisioning = ProvisioningStub()
    return buddy


PAYLOAD = {
    "id": str(uuid4()),
    "name": "Synthesis",
    "workspace_id": "project",
    "selection": {"model": "m1", "provider": "provider-a"},
}


def test_create_session_before_any_discover_succeeds(tmp_path):
    async def scenario():
        async def discover(provider):
            return (ModelEntry(model="m1", label="M1"),)

        buddy = controller(tmp_path, discover)
        result = await buddy.create_session(StubRequest(PAYLOAD))
        assert result == {"session_id": PAYLOAD["id"]}

    asyncio.run(scenario())


def test_create_session_discovery_failure_keeps_the_precondition_surface(tmp_path):
    async def scenario():
        async def discover(provider):
            return (ModelEntry(model="other", label="Other"),)

        buddy = controller(tmp_path, discover)
        with pytest.raises(HTTPError) as caught:
            await buddy.create_session(StubRequest(PAYLOAD))
        assert caught.value.status_code == 409
        assert caught.value.detail == "Discover the selected provider/model before submitting"

    asyncio.run(scenario())


def test_create_session_discovery_transport_failure_is_a_gateway_error(tmp_path):
    async def scenario():
        async def discover(provider):
            raise RuntimeTransportError("Native connection failed")

        buddy = controller(tmp_path, discover)
        with pytest.raises(HTTPError) as caught:
            await buddy.create_session(StubRequest(PAYLOAD))
        assert caught.value.status_code == 502
        assert caught.value.detail == "Invalid session"

    asyncio.run(scenario())
