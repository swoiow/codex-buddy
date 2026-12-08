from uuid import uuid4

import pytest

from codex_buddy.domain.jobs import JobRequest
from codex_buddy.services.jobs import Jobs
from codex_buddy.storage.database import Database


def test_explicit_runtime_policy_advances_only_matching_success():
    store = Database(":memory:")
    jobs = Jobs(store)
    a = jobs.enqueue(
        JobRequest.from_payload(
            {
                "id": str(uuid4()),
                "session": "s",
                "prompt": "read summary",
                "completion_policy": "runtime_completed",
            }
        )
    )
    b = jobs.enqueue(
        JobRequest.from_payload(
            {"id": str(uuid4()), "session": "s", "prompt": "next", "depends_on": [a["id"]]}
        )
    )
    assert str(jobs.claim("s", "app-server").id) == a["id"]
    jobs.bind(a["id"], "t")
    jobs.completed("s", "other", "completed")
    assert jobs.claim("s", "app-server") is None
    jobs.completed("s", "t", "completed")
    assert jobs.get(a["id"])["state"] == "accepted"
    assert str(jobs.claim("s", "app-server").id) == b["id"]
    store.close()


def test_audit_cannot_use_runtime_only():
    store = Database(":memory:")
    jobs = Jobs(store)
    with pytest.raises(ValueError):
        jobs.enqueue(
            JobRequest.from_payload(
                {
                    "id": str(uuid4()),
                    "session": "s",
                    "prompt": "audit",
                    "role": "auditor",
                    "completion_policy": "runtime_completed",
                }
            )
        )
    store.close()
