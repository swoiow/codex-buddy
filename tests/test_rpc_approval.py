import asyncio

import pytest
from cells import json

from codex_buddy.domain.approval import ApprovalDecision, ApprovalMethod
from codex_buddy.domain.errors import RuntimeTransportError
from codex_buddy.runtime.protocol import RpcServerRequest
from codex_buddy.runtime.rpc import Rpc
from codex_buddy.services.approval import ApprovalBroker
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
        rpc = Rpc(socket, store, None, False, write_enabled=True, approval_broker=broker)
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
        rpc = Rpc(socket, store, None, False, write_enabled=False)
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
        rpc = Rpc(socket, store, None, False, write_enabled=True, approval_broker=broker)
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
