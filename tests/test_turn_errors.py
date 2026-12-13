"""Native turn errors survive RPC routing, persistence and API projection."""

import asyncio
from uuid import uuid4

from cells import json

from codex_buddy.domain.jobs import JobRequest
from codex_buddy.runtime.rpc import Rpc
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.supervision import ThreadNotificationSink
from codex_buddy.storage.database import Database
from codex_buddy.wire import encode


class Socket:
    def __init__(self):
        self.incoming = asyncio.Queue()

    def __aiter__(self):
        return self

    async def __anext__(self):
        frame = await self.incoming.get()
        if frame is None:
            raise StopAsyncIteration
        return encode(frame)

    async def send(self, frame):
        json.loads(frame)


def running_job(store, *, bind=True):
    jobs = Jobs(store)
    job = jobs.enqueue(
        JobRequest.from_payload({"id": str(uuid4()), "session": "thread", "prompt": "do work"})
    )
    assert jobs.claim("thread", "app-server") is not None
    if bind:
        jobs.bind(job["id"], "turn")
    return jobs, job


async def drive(store, jobs, frames):
    socket = Socket()
    rpc = Rpc(socket, ThreadNotificationSink(store.events, jobs), False)
    rpc.thread = "thread"
    reader = asyncio.create_task(rpc.read())
    try:
        for frame in frames:
            await socket.incoming.put(frame)
        await socket.incoming.put(None)
        await asyncio.wait_for(reader, 5)
    finally:
        if not reader.done():
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)


def test_quota_error_is_persisted_redacted_and_projected():
    async def scenario():
        store = Database(":memory:")
        try:
            jobs, job = running_job(store)
            await drive(
                store,
                jobs,
                [
                    {
                        "method": "turn/completed",
                        "params": {
                            "threadId": "thread",
                            "turn": {
                                "id": "turn",
                                "status": "failed",
                                "error": {
                                    "message": (
                                        "Usage limit exceeded; api_key=sk-secret-value "
                                        "at https://user:pass@example.test/v1?token=hidden"
                                    ),
                                    "additionalDetails": "Quota resets tomorrow.",
                                    "codexErrorInfo": "usageLimitExceeded",
                                },
                            },
                        },
                    }
                ],
            )
            projected = jobs.get(job["id"])
            assert projected["state"] == "failed"
            assert projected["error_info"] == "usageLimitExceeded"
            assert "Usage limit exceeded" in projected["error_message"]
            assert "Quota resets tomorrow." in projected["error_message"]
            assert "sk-secret-value" not in projected["error_message"]
            assert "user:pass" not in projected["error_message"]
            assert "token=hidden" not in projected["error_message"]
            (event,) = store.events.read_records()
            assert event.event.error_message == projected["error_message"]
            assert event.event.error_info == "usageLimitExceeded"
        finally:
            store.close()

    asyncio.run(scenario())


def test_standalone_retry_error_merges_into_terminal_failure():
    async def scenario():
        store = Database(":memory:")
        try:
            jobs, job = running_job(store)
            await drive(
                store,
                jobs,
                [
                    {
                        "method": "error",
                        "params": {
                            "threadId": "thread",
                            "turnId": "turn",
                            "willRetry": True,
                            "error": {
                                "message": "Connection failed",
                                "codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 429}},
                            },
                        },
                    },
                    {
                        "method": "turn/completed",
                        "params": {
                            "threadId": "thread",
                            "turn": {"id": "turn", "status": "failed", "error": None},
                        },
                    },
                ],
            )
            projected = jobs.get(job["id"])
            assert projected["error_message"] == "Connection failed"
            assert projected["error_info"] == "httpConnectionFailed (HTTP 429)"
            records = store.events.read_records()
            assert [record.event.kind for record in records] == ["error", "turn/completed"]
            assert records[0].event.error_will_retry is True
            assert records[1].event.error_message == "Connection failed"
        finally:
            store.close()

    asyncio.run(scenario())


def test_malformed_error_shapes_degrade_to_status_only():
    async def scenario():
        store = Database(":memory:")
        try:
            jobs, job = running_job(store)
            await drive(
                store,
                jobs,
                [
                    {
                        "method": "error",
                        "params": {
                            "threadId": "thread",
                            "turnId": "turn",
                            "willRetry": "yes",
                            "error": {"message": ["not", "text"], "codexErrorInfo": [1]},
                        },
                    },
                    {
                        "method": "turn/completed",
                        "params": {
                            "threadId": "thread",
                            "turn": {"id": "turn", "status": "failed", "error": "boom"},
                        },
                    },
                ],
            )
            projected = jobs.get(job["id"])
            assert projected["state"] == "failed"
            assert projected["error_message"] is None
            assert projected["error_info"] is None
        finally:
            store.close()

    asyncio.run(scenario())


def test_early_terminal_error_applies_when_job_binds():
    store = Database(":memory:")
    try:
        jobs, job = running_job(store, bind=False)
        jobs.completed("thread", "turn", "failed", "Quota exhausted", "usageLimitExceeded")
        jobs.bind(job["id"], "turn")
        projected = jobs.get(job["id"])
        assert projected["state"] == "failed"
        assert projected["error_message"] == "Quota exhausted"
        assert projected["error_info"] == "usageLimitExceeded"
    finally:
        store.close()
