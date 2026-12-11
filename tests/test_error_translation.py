"""Handler error surfaces come from the error model, not per-handler maps."""

import asyncio
from uuid import uuid4

import pytest
from beeapi import HTTPError

import codex_buddy.app as app_module
from codex_buddy.app import BuddyController, decode_input
from codex_buddy.config import Config
from codex_buddy.domain.errors import (
    InputError,
    JobConflict,
    PolicyAuthorityError,
    SessionConflict,
)
from codex_buddy.domain.workspaces import WorkspaceSpec
from codex_buddy.runtime.errors import (
    CatalogPreconditionError,
    FactRejected,
    RuntimeTransportError,
)


OPERATOR = "o" * 32


class StubRequest:
    """The header/JSON/params surface the handlers actually read."""

    def __init__(self, payload, params=None):
        self.headers = {"authorization": "Bearer " + OPERATOR}
        self._payload = payload
        self.params = params or {}

    async def json(self):
        return self._payload


def controller(tmp_path) -> BuddyController:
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
    return BuddyController(cfg)


def raising(error):
    def _raise(*args, **kwargs):
        raise error

    return _raise


SESSION_PAYLOAD = {
    "id": str(uuid4()),
    "name": "Synthesis",
    "workspace_id": "project",
    "selection": {"model": "m1", "provider": "provider-a"},
}


@pytest.mark.parametrize(
    "error, status, detail",
    [
        # The catalog precondition is exposable: the operator sees the exact
        # next action instead of a generic 400 swallowing it (acceptance ①).
        (
            CatalogPreconditionError("Discover the selected provider/model before submitting"),
            409,
            "Discover the selected provider/model before submitting",
        ),
        # Non-exposable failures keep the handler's generic text and take
        # their status from the model, not from a per-handler table.
        (SessionConflict("Session identity or capacity conflict"), 409, "Invalid session"),
        (InputError("Malformed command"), 400, "Invalid session"),
    ],
)
def test_create_session_surface_comes_from_the_model(tmp_path, monkeypatch, error, status, detail):
    async def scenario():
        buddy = controller(tmp_path)
        monkeypatch.setattr(buddy.model_catalog, "ensure_authorized", raising(error))
        with pytest.raises(HTTPError) as caught:
            await buddy.create_session(StubRequest(SESSION_PAYLOAD))
        assert caught.value.status_code == status
        assert caught.value.detail == detail

    asyncio.run(scenario())


def test_enqueue_distinguishes_malformed_from_conflict(tmp_path, monkeypatch):
    async def scenario():
        buddy = controller(tmp_path)
        with pytest.raises(HTTPError) as caught:
            await buddy.enqueue(StubRequest([]))
        assert caught.value.status_code == 400
        assert caught.value.detail == "Invalid job or target"

        class ProvisioningStub:
            # The standalone route decision lives in provisioning now; the
            # stub stands in for it raising the modeled conflict.
            def enqueue_standalone(self, command, **kwargs):
                raise JobConflict("Job identity conflict")

        buddy.provisioning = ProvisioningStub()
        payload = {
            "id": str(uuid4()),
            "session": "unmanaged",
            "prompt": "Task",
            "transport": "hook",
            "after_turn": "predecessor",
        }
        with pytest.raises(HTTPError) as caught:
            await buddy.enqueue(StubRequest(payload))
        assert caught.value.status_code == 409
        assert caught.value.detail == "Job identity, dependency or state conflict"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "error, status, detail",
    [
        (RuntimeTransportError("Native connection failed"), 502, "Model discovery failed"),
        (
            PolicyAuthorityError("Provider is not authorized"),
            409,
            "Provider is not authorized",
        ),
    ],
)
def test_model_discovery_surface_comes_from_the_model(tmp_path, monkeypatch, error, status, detail):
    async def scenario():
        buddy = controller(tmp_path)

        async def fail(provider):
            raise error

        monkeypatch.setattr(buddy.model_catalog, "list", fail)
        with pytest.raises(HTTPError) as caught:
            await buddy.models(StubRequest({"provider": "provider-a"}))
        assert caught.value.status_code == status
        assert caught.value.detail == detail

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "error, status, detail",
    [
        (
            FactRejected("Fact provider returned an error"),
            502,
            "Fact retrieval failed; check local configuration and provider",
        ),
        (InputError("Invalid fact arguments"), 400, "Invalid fact arguments"),
    ],
)
def test_fact_surface_comes_from_the_model(tmp_path, monkeypatch, error, status, detail):
    async def scenario():
        buddy = controller(tmp_path)
        buddy.providers = {"facts-a": object()}

        async def fail(name, spec, arguments):
            raise error

        monkeypatch.setattr(app_module, "retrieve", fail)
        with pytest.raises(HTTPError) as caught:
            await buddy.fact(StubRequest({}, params={"provider": "facts-a"}))
        assert caught.value.status_code == status
        assert caught.value.detail == detail

    asyncio.run(scenario())


def test_decode_input_preserves_modeled_error_identity():
    # DomainError subclasses ValueError; a decoder raising a modeled
    # conflict must surface as that conflict (409), not malformed (400).
    error = JobConflict("Job identity conflict")
    with pytest.raises(JobConflict) as caught:
        decode_input(raising(error), {})
    assert caught.value is error
    assert caught.value.semantics.status == 409


@pytest.mark.parametrize("error", [ValueError("bad"), TypeError("bad"), KeyError("bad")])
def test_decode_input_normalizes_unmodeled_decoder_failures(error):
    with pytest.raises(InputError) as caught:
        decode_input(raising(error), {})
    assert caught.value.semantics.status == 400
    assert caught.value.__cause__ is error
