import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest

from codex_buddy.config import Config, ConfigurationError
from codex_buddy.domain.team import WorkflowManifest
from codex_buddy.domain.workspaces import WorkspaceSpec, select_workspace
from codex_buddy.services.capabilities import capabilities
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.storage.database import Database


def config(tmp_path):
    a = tmp_path / "alpha"
    b = tmp_path / "beta"
    a.mkdir()
    b.mkdir()
    return Config(
        database=":memory:",
        hook_token="h" * 32,
        read_token="r" * 32,
        origins=(),
        enable_write=True,
        operator_token="o" * 32,
        app_server_url="ws://127.0.0.1:32008",
        workspaces=(
            WorkspaceSpec(id="alpha", path=str(a), label="Alpha"),
            WorkspaceSpec(id="beta", path=str(b), label="Beta"),
        ),
    )


def test_catalog_authority_and_projection(tmp_path):
    cfg = config(tmp_path).validated()
    assert not cfg.managed_threads
    catalog = cfg.workspace_catalog
    assert select_workspace(catalog, {"workspace_id": "alpha"}) == str(
        (tmp_path / "alpha").resolve()
    )
    for data in ({}, {"workspace_id": "unknown"}, {"workspace_id": "alpha", "cwd": "/etc"}):
        with pytest.raises(ValueError):
            select_workspace(catalog, data)
    result = capabilities(cfg, catalog, {})
    assert result["features"]["dynamic_teams"]
    assert not result["features"]["static_jobs"]
    assert {item["id"] for item in result["workspaces"]} == set(catalog)
    assert all(item["policy"] == "read-only" for item in result["workspaces"])
    assert all("path" not in item for item in result["workspaces"])
    unavailable = capabilities(cfg, {}, {})
    assert not unavailable["features"]["dynamic_teams"]
    assert not unavailable["features"]["reusable_threads"]
    with pytest.raises(ConfigurationError):
        replace(cfg, enable_write=False).validated()
    with pytest.raises(ValueError):
        replace(
            cfg, workspaces=(WorkspaceSpec(id="bad", path="relative", label="Bad"),)
        ).validated()
    with pytest.raises(ValueError):
        replace(cfg, dynamic_workspace=str(tmp_path / "alpha")).validated()


def test_two_workspaces_share_one_provisioning_ledger(tmp_path):
    async def run():
        cfg = config(tmp_path).validated()
        catalog = cfg.workspace_catalog
        store = Database(":memory:")
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provision = ThreadProvisioning(store, jobs, catalog=catalog)
            roots = {item.path for item in catalog.values()}
            manifests = [
                {
                    "id": str(uuid4()),
                    "workspace_id": key,
                    "steps": [{"id": "one", "role": "analyst", "prompt": key}],
                }
                for key in ("alpha", "beta")
            ]
            for manifest in manifests:
                path = select_workspace(catalog, manifest)
                provision.enqueue(WorkflowManifest.from_payload(manifest), path)
            calls = []

            async def create(path, selection):
                calls.append(path)
                return f"thread-{len(calls)}"

            for _ in range(4):
                await provision.advance(roots, create)
            assert set(calls) == roots
            assert len(jobs.list()) == 2
            for manifest in manifests:
                workflow = provision.get(manifest["id"])
                assert workflow["workspace_id"] == manifest["workspace_id"]
                assert workflow["state"] == "submitted"
                assert "workspace" not in workflow
                thread = workflow["threads"][0]["thread_id"]
                assert provision.active_threads(select_workspace(catalog, manifest)) == [thread]
            with pytest.raises(ValueError):
                provision.enqueue(
                    WorkflowManifest.from_payload(manifests[0]),
                    select_workspace(catalog, manifests[1]),
                )
            removed = {"id": str(uuid4()), "steps": manifests[0]["steps"]}
            provision.enqueue(WorkflowManifest.from_payload(removed), catalog["alpha"].path)
            await provision.advance({catalog["beta"].path}, create)
            assert provision.get(removed["id"])["state"] == "uncertain"
            assert len(calls) == 2
        finally:
            store.close()

    asyncio.run(run())


def test_execution_binding_does_not_create_a_second_catalog_entry(tmp_path):
    cfg = config(tmp_path)
    bound = replace(cfg, execution_root=cfg.workspace_catalog["alpha"].path)
    assert bound.runtime_root == cfg.workspace_catalog["alpha"].path
    assert bound.workspace_catalog == cfg.workspace_catalog
