from uuid import uuid4

import pytest

from codex_buddy.jobs import JobRequest, Jobs
from codex_buddy.store import Store


def test_explicit_runtime_policy_advances_only_matching_success():
    store = Store(":memory:")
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
    store = Store(":memory:")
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
