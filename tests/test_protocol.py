import asyncio

import pytest
from cells import json

from codex_buddy.runtime.errors import RuntimeProtocolError
from codex_buddy.runtime.protocol import ThreadSnapshot, require_request, verify_readonly_thread
from codex_buddy.runtime.rpc import Rpc
from codex_buddy.wire import encode


def test_request_policy():
    require_request("initialize", write_enabled=False)
    require_request("thread/resume", write_enabled=False)
    require_request("turn/start", write_enabled=True)
    require_request("turn/steer", write_enabled=True)
    require_request("turn/interrupt", write_enabled=True)
    # Read-only orphan reconciliation probe; never a write capability.
    require_request("thread/read", write_enabled=False)
    with pytest.raises(ValueError):
        require_request("turn/start", write_enabled=False)
    for method in (
        "process/spawn",
        "command/exec",
        "fs/writeFile",
        "account/logout",
        "thread/queue/add",
        "mcpServer/tool/call",
    ):
        with pytest.raises(ValueError):
            require_request(method, write_enabled=True)


def test_rejected_request_never_sends():
    class Socket:
        async def send(self, _):
            pytest.fail("unauthorized RPC reached socket")

    async def run():
        rpc = Rpc(Socket(), None, False)
        with pytest.raises(ValueError):
            await rpc.request("turn/start", {})
        assert not rpc.pending

    asyncio.run(run())


def test_thread_response_never_treats_unknown_status_as_idle():
    for status in (None, "idle", {}, {"type": "future-status"}):
        response = {"thread": {"id": "owned", "status": status}}
        assert ThreadSnapshot.from_response(response).busy
    response = {
        "thread": {"id": "owned", "status": {"type": "idle"}},
        "approvalPolicy": "never",
        "sandbox": {"type": "readOnly", "networkAccess": False},
    }
    assert not verify_readonly_thread(response).busy
    with pytest.raises(ValueError):
        verify_readonly_thread({**response, "approvalPolicy": "on-request"})
    for key in ("", None, 123):
        with pytest.raises(ValueError):
            ThreadSnapshot.from_response({"thread": {"id": key}})


@pytest.mark.parametrize(
    "invalid",
    [
        {},
        {"method": ""},
        {"method": "test", "result": {}},
        {"result": {}, "error": {"code": -1, "message": "fault"}},
        {"error": None},
        {"error": {"code": True, "message": "fault"}},
    ],
)
def test_malformed_correlated_reply_never_satisfies_request(invalid):
    class Socket:
        def __init__(self):
            self.incoming = asyncio.Queue()
            self.outgoing = asyncio.Queue()

        def __aiter__(self):
            return self

        async def __anext__(self):
            return encode(await self.incoming.get())

        async def send(self, frame):
            await self.outgoing.put(json.loads(frame))

    async def scenario():
        ws = Socket()
        rpc = Rpc(ws, None, False)
        reader = asyncio.create_task(rpc.read())
        request = asyncio.create_task(rpc.request("initialize", {}))
        try:
            outgoing = await asyncio.wait_for(ws.outgoing.get(), 1)
            await ws.incoming.put({"id": outgoing["id"], **invalid})
            with pytest.raises(RuntimeProtocolError):
                await asyncio.wait_for(request, 1)
            with pytest.raises(RuntimeProtocolError):
                await reader
            assert not rpc.pending
        finally:
            reader.cancel()
            request.cancel()
            await asyncio.gather(reader, request, return_exceptions=True)

    asyncio.run(scenario())
