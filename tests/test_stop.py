"""Native Stop decisions must never replay a continuation or mistake it for an ACK."""

from uuid import uuid4

import pytest

from codex_buddy.jobs import JobRequest, Jobs
from codex_buddy.roles import DEFAULT_ROLE_PROMPTS
from codex_buddy.stop import continue_once
from codex_buddy.stop_control import StopSignal, decide_continuation
from codex_buddy.store import Store
from codex_buddy.wire import project


def native_stop(active=False):
    return {
        "hook_event_name": "Stop",
        "session_id": "s",
        "turn_id": "t",
        "stop_hook_active": active,
    }


def test_opt_in_and_native_recursion_guard():
    calls = []

    def send(event, endpoint):
        calls.append((event, endpoint))
        return {"decision": "block", "reason": "Continue the authorized task"}

    assert project(continue_once(native_stop(), enabled=False, send=send)) == {}
    assert project(continue_once(native_stop(True), enabled=True, send=send)) == {}
    assert not calls
    reply = continue_once(native_stop(), enabled=True, send=send)
    assert project(reply)["decision"] == "block"
    assert calls[0][0]["stop_hook_active"] is False
    assert calls[0][1] == "/api/v1/stop"
    with pytest.raises(ValueError):
        continue_once(native_stop(0), enabled=True, send=send)
    assert len(calls) == 1


def test_stop_claim_is_durable_and_never_replayed():
    store = Store(":memory:")
    try:
        jobs = Jobs(store)
        job = jobs.enqueue(
            JobRequest.from_payload(
                {
                    "id": str(uuid4()),
                    "session": "s",
                    "transport": "hook",
                    "after_turn": "t",
                    "prompt": "Run one authorized step",
                }
            )
        )
        signal = StopSignal.from_native(native_stop())
        assert (
            project(
                decide_continuation(signal, jobs, managed=True, role_prompts=DEFAULT_ROLE_PROMPTS)
            )
            == {}
        )
        reply = decide_continuation(signal, jobs, managed=False, role_prompts=DEFAULT_ROLE_PROMPTS)
        assert project(reply)["decision"] == "block"
        assert jobs.get(job["id"])["state"] == "uncertain"
        assert (
            project(
                decide_continuation(signal, jobs, managed=False, role_prompts=DEFAULT_ROLE_PROMPTS)
            )
            == {}
        )
    finally:
        store.close()
