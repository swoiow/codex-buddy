import asyncio
from uuid import uuid4

import pytest

from codex_buddy.domain.errors import EvidenceUnavailable
from codex_buddy.domain.jobs import JobRequest
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.jobs import Jobs
from codex_buddy.storage.database import Database


def job(**kw):
    return {"id": str(uuid4()), "session": "s", "prompt": "do work", **kw}


def test_gate_and_early_completion():
    store = Database(":memory:")
    j = Jobs(store)
    a = j.enqueue(JobRequest.from_payload(job(role="backend")))
    b = j.enqueue(JobRequest.from_payload(job(role="auditor", depends_on=[a["id"]])))
    assert str(j.claim("s", "app-server").id) == a["id"]
    assert j.claim("s", "app-server") is None
    j.completed("s", "turn", "completed")
    j.bind(a["id"], "turn")
    assert j.get(a["id"])["state"] == "verifying"
    assert j.claim("s", "app-server") is None
    j.review(a["id"], "accepted", "pytest report")
    assert str(j.claim("s", "app-server").id) == b["id"]
    store.close()


def test_uncertain_restart_blocks():
    s = Database(":memory:")
    j = Jobs(s)
    a = j.enqueue(JobRequest.from_payload(job()))
    j.claim("s", "app-server")
    j = Jobs(s)
    assert j.get(a["id"])["state"] == "uncertain"
    j.enqueue(JobRequest.from_payload(job()))
    assert j.claim("s", "app-server") is None
    s.close()


def test_hook_single_predecessor():
    s = Database(":memory:")
    j = Jobs(s)
    a = j.enqueue(JobRequest.from_payload(job(transport="hook", after_turn="t")))
    j.enqueue(JobRequest.from_payload(job(transport="hook", after_turn="t")))
    assert j.claim("s", "hook", "wrong") is None
    assert str(j.claim("s", "hook", "t").id) == a["id"]
    assert j.get(a["id"])["state"] == "uncertain"
    j.review(a["id"], "accepted", "verified manually")
    assert j.claim("s", "hook", "t") is None
    s.close()


def test_idempotency_and_role():
    s = Database(":memory:")
    j = Jobs(s)
    data = job()
    first = j.enqueue(JobRequest.from_payload(data))
    assert j.enqueue(JobRequest.from_payload(data))["id"] == first["id"]
    assert len(j.list()) == 1
    with pytest.raises(ValueError):
        j.enqueue(JobRequest.from_payload({**data, "prompt": "changed"}))
    with pytest.raises(ValueError):
        j.enqueue(JobRequest.from_payload(job(role="unknown")))
    s.close()


@pytest.mark.parametrize("available", [True, False])
def test_handoff_waits_for_pending_projection_and_obeys_capture(available):
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        evidence = TurnEvidence(store)
        workflow = str(uuid4())
        source = jobs.enqueue(JobRequest.from_payload(job(session="a", workflow=workflow)))
        target = jobs.enqueue(
            JobRequest.from_payload(job(session="b", workflow=workflow, depends_on=[source["id"]]))
        )
        assert str(jobs.claim("a", "app-server").id) == source["id"]
        jobs.bind(source["id"], "turn")
        jobs.completed("a", "turn", "completed")
        evidence.register("a", "turn", "completed", True)
        jobs.review(source["id"], "accepted", "Reviewed.")
        assert jobs.claim("b", "app-server", evidence=evidence) is None

        marker = str(uuid4())

        class Runtime:
            thread = "a"

            async def request(self, method, params):
                if not available:
                    raise EvidenceUnavailable("History unavailable")
                return {
                    "data": [
                        {
                            "id": "answer",
                            "type": "agentMessage",
                            "phase": "final_answer",
                            "text": marker,
                        }
                    ],
                    "nextCursor": None,
                }

        asyncio.run(evidence.project(Runtime(), "turn"))
        claimed = jobs.claim("b", "app-server", evidence=evidence)
        assert str(claimed.id) == target["id"]
        handoff = jobs.handoff(claimed, evidence, capture_text=True)[0]
        assert handoff.thread_id == source["session"]
        assert handoff.turn_id == "turn"
        assert handoff.result.text == (marker if available else None)
        assert handoff.result.state == ("complete" if available else "unavailable")
        assert jobs.handoff(claimed, evidence, capture_text=False)[0].result.text is None
    finally:
        store.close()
