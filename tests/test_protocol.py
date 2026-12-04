import asyncio

import pytest

from codex_buddy.protocol import require_request
from codex_buddy.rpc import Rpc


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
        assert rpc.next_id == 0

    asyncio.run(run())
