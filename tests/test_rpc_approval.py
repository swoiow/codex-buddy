import asyncio

import pytest
from cells import json

from codex_buddy.domain.approval import ApprovalDecision, ApprovalMethod
from codex_buddy.runtime.errors import RuntimeTransportError
from codex_buddy.runtime.protocol import RpcServerRequest
from codex_buddy.runtime.rpc import Rpc
from codex_buddy.services import supervision as supervision_module
from codex_buddy.services.approval import ApprovalBroker
from codex_buddy.services.supervision import ThreadNotificationSink
from codex_buddy.storage.database import Database
from codex_buddy.wire import encode


class Socket:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()

    def __aiter__(self):
        return self

    async def __anext__(self):
        frame = await self.incoming.get()
        if frame is None:
            raise StopAsyncIteration
        return encode(frame)

    async def send(self, frame):
        await self.outgoing.put(json.loads(frame))


def test_reader_continues_while_human_decides():
    async def scenario():
        store = Database(":memory:")
        broker = ApprovalBroker(store)
        socket = Socket()
        rpc = Rpc(
            socket,
            ThreadNotificationSink(store.events, None),
            False,
            write_enabled=True,
            approval_broker=broker,
        )
        rpc.thread = "thread"
        reader = asyncio.create_task(rpc.read())
        try:
            await socket.incoming.put(
                {
                    "id": "approval-wire-id",
                    "method": ApprovalMethod.COMMAND.value,
                    "params": {"threadId": "thread", "turnId": "turn", "command": "echo hi"},
                }
            )
            request = asyncio.create_task(rpc.request("initialize", {}))
            sent = await asyncio.wait_for(socket.outgoing.get(), 1)
            await socket.incoming.put({"id": sent["id"], "result": {"ok": True}})
            assert await asyncio.wait_for(request, 1) == {"ok": True}
            pending = broker.list_pending()
            assert len(pending) == 1
            broker.decide(pending[0]["id"], pending[0]["digest"], ApprovalDecision.DECLINE)
            response = await asyncio.wait_for(socket.outgoing.get(), 1)
            assert response == {"id": "approval-wire-id", "result": {"decision": "decline"}}
            await socket.incoming.put(None)
            await reader
            assert broker.history()[0].state == "responded"
        finally:
            if not reader.done():
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            store.close()

    asyncio.run(scenario())


def test_server_request_replies_are_bounded_when_peer_stops_reading():
    async def scenario():
        store = Database(":memory:")
        socket = Socket()
        rpc = Rpc(socket, ThreadNotificationSink(store.events, None), False, write_enabled=False)
        rpc.thread = "owned"

        async def hang(_frame):
            await asyncio.sleep(60)

        rpc.send_frame = hang
        try:
            # Unsupported-method (-32601) and auto-decline replies run inline
            # in the reader; both must fail as transport loss, not stall it.
            with pytest.raises(RuntimeTransportError):
                await asyncio.wait_for(
                    rpc._server_request(
                        RpcServerRequest(id="a", method="unknown/method", params={})
                    ),
                    10,
                )
            with pytest.raises(RuntimeTransportError):
                await asyncio.wait_for(
                    rpc._server_request(
                        RpcServerRequest(
                            id="b",
                            method=ApprovalMethod.COMMAND.value,
                            params={"threadId": "owned", "turnId": "turn"},
                        )
                    ),
                    10,
                )
        finally:
            store.close()

    asyncio.run(scenario())


def test_malformed_or_foreign_approval_never_enters_broker():
    async def scenario():
        store = Database(":memory:")
        broker = ApprovalBroker(store)
        socket = Socket()
        rpc = Rpc(
            socket,
            ThreadNotificationSink(store.events, None),
            False,
            write_enabled=True,
            approval_broker=broker,
        )
        rpc.thread = "owned"
        reader = asyncio.create_task(rpc.read())
        try:
            for params in (
                {"threadId": "other", "turnId": "turn"},
                {"threadId": "owned", "turnId": []},
            ):
                await socket.incoming.put(
                    {"id": "invalid", "method": ApprovalMethod.COMMAND.value, "params": params}
                )
                response = await asyncio.wait_for(socket.outgoing.get(), 1)
                assert response["error"]["code"] == -32602
                assert not broker.pending
                assert not reader.done()
            assert not broker.history()
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            store.close()

    asyncio.run(scenario())


def delta_frame(text):
    return {
        "method": "item/agentMessage/delta",
        "params": {
            "threadId": "thread",
            "turnId": "turn",
            "item": {"id": "item-1", "type": "agentMessage"},
            "delta": text,
        },
    }


class CompletionProbe:
    """Record how many delta rows were committed when completion ran."""

    def __init__(self, store):
        self.store = store
        self.at_completed = None
        self.at_register = None

    def delta_count(self):
        return sum(
            record.event.kind == "item/agentMessage/delta"
            for record in self.store.events.read_records(limit=500)
        )

    def completed(
        self, thread_id, turn_id, status, error_message=None, error_info=None, usage=None
    ):
        self.at_completed = self.delta_count()

    def register(self, thread_id, turn_id, status, capture_text):
        self.at_register = self.delta_count()
        return False


def test_many_deltas_flush_in_order_before_turn_completed():
    async def scenario():
        store = Database(":memory:")
        probe = CompletionProbe(store)
        socket = Socket()
        rpc = Rpc(socket, ThreadNotificationSink(store.events, probe, probe), True)
        rpc.thread = "thread"
        reader = asyncio.create_task(rpc.read())
        try:
            pieces = [f"d{index};" for index in range(200)]
            for piece in pieces:
                await socket.incoming.put(delta_frame(piece))
            await socket.incoming.put(
                {
                    "method": "turn/completed",
                    "params": {
                        "threadId": "thread",
                        "turn": {"id": "turn", "status": "completed"},
                    },
                }
            )
            await socket.incoming.put(None)
            await asyncio.wait_for(reader, 5)
            # No delta was still buffered when completion side effects ran.
            assert probe.at_completed == 200
            assert probe.at_register == 200
            records = store.events.read_records(limit=500)
            assert [record.seq for record in records] == sorted(record.seq for record in records)
            assert [record.event.kind for record in records] == [
                *["item/agentMessage/delta"] * 200,
                "turn/completed",
            ]
            assert "".join(record.event.delta for record in records[:-1]) == "".join(pieces)
        finally:
            if not reader.done():
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            store.close()

    asyncio.run(scenario())


def test_approval_not_delayed_behind_buffered_deltas_and_disconnect_flushes(monkeypatch):
    # A long flush age proves the approval reply and the final rows come
    # from reader routing / disconnect flushing, not from the timer.
    monkeypatch.setattr(supervision_module, "DELTA_FLUSH_SECONDS", 60)

    async def scenario():
        store = Database(":memory:")
        socket = Socket()
        rpc = Rpc(socket, ThreadNotificationSink(store.events, None), True, write_enabled=False)
        rpc.thread = "thread"
        reader = asyncio.create_task(rpc.read())
        try:
            for index in range(10):
                await socket.incoming.put(delta_frame(f"d{index};"))
            await socket.incoming.put(
                {
                    "id": "approval-wire-id",
                    "method": ApprovalMethod.COMMAND.value,
                    "params": {"threadId": "thread", "turnId": "turn", "command": "echo hi"},
                }
            )
            response = await asyncio.wait_for(socket.outgoing.get(), 1)
            assert response == {
                "id": "approval-wire-id",
                "result": {"decision": "decline"},
            }
            # The reply was sent while every delta was still only buffered.
            assert store.events.read_records() == ()
            await socket.incoming.put(None)
            await asyncio.wait_for(reader, 5)
            records = store.events.read_records()
            assert "".join(record.event.delta for record in records) == "".join(
                f"d{index};" for index in range(10)
            )
        finally:
            if not reader.done():
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            store.close()

    asyncio.run(scenario())


def test_partial_delta_batch_flushes_on_age_timer(monkeypatch):
    monkeypatch.setattr(supervision_module, "DELTA_FLUSH_SECONDS", 0.05)

    async def scenario():
        store = Database(":memory:")
        socket = Socket()
        rpc = Rpc(socket, ThreadNotificationSink(store.events, None), True)
        rpc.thread = "thread"
        reader = asyncio.create_task(rpc.read())
        try:
            for index in range(3):
                await socket.incoming.put(delta_frame(f"d{index};"))
            # No further frame arrives; the age timer alone must commit.
            for _ in range(200):
                if len(store.events.read_records()) == 3:
                    break
                await asyncio.sleep(0.01)
            assert len(store.events.read_records()) == 3
            await socket.incoming.put(None)
            await asyncio.wait_for(reader, 5)
        finally:
            if not reader.done():
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            store.close()

    asyncio.run(scenario())
