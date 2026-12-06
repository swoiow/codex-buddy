from uuid import uuid4

import pytest

from codex_buddy.jobs import Jobs
from codex_buddy.store import Store


def job(**kw):
    return {"id": str(uuid4()), "session": "s", "prompt": "do work", **kw}


def test_gate_and_early_completion():
    store = Store(":memory:")
    j = Jobs(store)
    a = j.enqueue(job(role="backend"))
    b = j.enqueue(job(role="auditor", depends_on=[a["id"]]))
    assert j.claim("s", "app-server")["id"] == a["id"]
    assert j.claim("s", "app-server") is None
    j.completed("s", "turn", "completed")
    j.bind(a["id"], "turn")
    assert j.get(a["id"])["state"] == "verifying"
    assert j.claim("s", "app-server") is None
    j.review(a["id"], "accepted", "pytest report")
    assert j.claim("s", "app-server")["id"] == b["id"]
    store.close()


def test_uncertain_restart_blocks():
    s = Store(":memory:")
    j = Jobs(s)
    a = j.enqueue(job())
    j.claim("s", "app-server")
    j = Jobs(s)
    assert j.get(a["id"])["state"] == "uncertain"
    j.enqueue(job())
    assert j.claim("s", "app-server") is None
    s.close()


def test_hook_single_predecessor():
    s = Store(":memory:")
    j = Jobs(s)
    a = j.enqueue(job(transport="hook", after_turn="t"))
    j.enqueue(job(transport="hook", after_turn="t"))
    assert j.claim("s", "hook", "wrong") is None
    assert j.claim("s", "hook", "t")["id"] == a["id"]
    j.uncertain(a["id"])
    j.review(a["id"], "accepted", "verified manually")
    assert j.claim("s", "hook", "t") is None
    s.close()


def test_idempotency_and_role():
    s = Store(":memory:")
    j = Jobs(s)
    data = job()
    first = j.enqueue(data)
    assert j.enqueue(data)["id"] == first["id"]
    assert len(j.list()) == 1
    with pytest.raises(ValueError):
        j.enqueue({**data, "prompt": "changed"})
    with pytest.raises(ValueError):
        j.enqueue(job(role="unknown"))
    s.close()
