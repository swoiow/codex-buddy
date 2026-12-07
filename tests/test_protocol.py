import asyncio

import pytest

from codex_buddy.runtime.protocol import ThreadSnapshot, require_request, verify_readonly_thread
from codex_buddy.runtime.rpc import Rpc


def test_request_policy():
    require_request("initialize", write_enabled=False)
    require_request("thread/resume", write_enabled=False)
    require_request("turn/start", write_enabled=True)
    require_request("turn/steer", write_enabled=True)
    require_request("turn/interrupt", write_enabled=True)
    with pytest.raises(ValueError):
        require_request("turn/start", write_enabled=False)
    for method in (
        "process/spawn",
        "command/exec",
        "fs/writeFile",
        "account/logout",
        "thread/queue/add",
        "mcpServer/tool/call",
        "thread/read",
    ):
        with pytest.raises(ValueError):
            require_request(method, write_enabled=True)


def test_rejected_request_never_sends():
    class Socket:
        async def send(self, _):
            pytest.fail("unauthorized RPC reached socket")

    async def run():
        rpc = Rpc(Socket(), None, None, False)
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
