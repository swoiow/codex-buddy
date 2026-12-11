import asyncio
from uuid import uuid4

import pytest

from codex_buddy.domain.team import WorkflowManifest
from codex_buddy.runtime.errors import RuntimeTransportError
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.storage.database import Database


def test_dynamic_parallel_steps_share_job_ledger(tmp_path):
    root = str(tmp_path.resolve())

    async def scenario():
        store = Database(":memory:")
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provisioning = ThreadProvisioning(store, jobs)
            workflow = {
                "id": str(uuid4()),
                "steps": [
                    {"id": "left", "role": "analyst", "prompt": "left"},
                    {"id": "right", "role": "analyst", "prompt": "right"},
                    {
                        "id": "join",
                        "role": "auditor",
                        "prompt": "join",
                        "depends_on": ["left", "right"],
                    },
                ],
            }
            initial = provisioning.enqueue(WorkflowManifest.from_payload(workflow), root)
            assert (
                provisioning.enqueue(WorkflowManifest.from_payload(workflow), root)["id"]
                == initial["id"]
            )
            assert len(provisioning.list()) == 1
            ids = iter(["thread-a", "thread-b", "thread-c"])

            async def create(workspace, selection):
                assert workspace == root
                return next(ids)

            for _ in range(3):
                await provisioning.advance({root}, create)
                assert not jobs.list()
            await provisioning.advance({root}, create)
            assert provisioning.get(workflow["id"])["state"] == "submitted"
            assert len(provisioning.active_threads()) == 3
            allocated = {
                item["step"]: item["thread_id"]
                for item in provisioning.get(workflow["id"])["threads"]
            }
            assert jobs.claim(allocated["join"], "app-server") is None
            for thread in (allocated["left"], allocated["right"]):
                item = jobs.claim(thread, "app-server")
                jobs.bind(str(item.id), "turn-" + thread)
                jobs.completed(thread, "turn-" + thread, "completed")
                jobs.review(str(item.id), "accepted", "verified")
            assert jobs.claim(allocated["join"], "app-server") is not None
        finally:
            store.close()

    asyncio.run(scenario())


def test_ambiguous_creation_is_not_replayed(tmp_path):
    root = str(tmp_path.resolve())

    async def scenario():
        store = Database(":memory:")
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provisioning = ThreadProvisioning(store, jobs)
            workflow = {
                "id": str(uuid4()),
                "steps": [{"id": "one", "role": "analyst", "prompt": "work"}],
            }
            provisioning.enqueue(WorkflowManifest.from_payload(workflow), root)
            calls = 0

            async def create(workspace, selection):
                assert workspace == root
                nonlocal calls
                calls += 1
                raise RuntimeTransportError("Allocation timed out")

            await provisioning.advance({root}, create)
            await provisioning.advance({root}, create)
            assert calls == 1
            assert provisioning.get(workflow["id"])["state"] == "uncertain"
            assert not jobs.list()
            workflow["steps"][0]["prompt"] = "different"
            with pytest.raises(ValueError):
                provisioning.enqueue(WorkflowManifest.from_payload(workflow), root)
        finally:
            store.close()

    asyncio.run(scenario())


def test_unexpected_submission_fault_is_not_a_business_failure(tmp_path, monkeypatch):
    async def scenario():
        root = str(tmp_path.resolve())
        store = Database(":memory:")
        try:
            jobs = Jobs(store)
            TurnEvidence(store)
            provisioning = ThreadProvisioning(store, jobs)
            workflow = WorkflowManifest.from_payload(
                {
                    "id": str(uuid4()),
                    "steps": [{"id": "one", "role": "analyst", "prompt": "work"}],
                }
            )
            provisioning.enqueue(workflow, root)

            async def allocate(workspace, selection):
                return "owned"

            await provisioning.advance({root}, allocate)

            def broken(*args, **kwargs):
                raise ValueError("unexpected internal fault")

            monkeypatch.setattr(jobs, "enqueue_workflow", broken)
            with pytest.raises(ValueError):
                await provisioning.advance({root}, allocate)
            assert provisioning.get(str(workflow.id))["state"] == "queued"
            assert not jobs.list()
        finally:
            store.close()

    asyncio.run(scenario())
