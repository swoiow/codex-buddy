import asyncio

import pytest

from codex_buddy.approval import COMMAND_APPROVAL, PERMISSION_APPROVAL, ApprovalBroker
from codex_buddy.store import Store


def test_manual_approval_and_digest():
    async def scenario():
        store = Store(":memory:")
        broker = ApprovalBroker(store)
        try:
            item = broker.register(
                COMMAND_APPROVAL,
                {"threadId": "t", "turnId": "u", "command": "echo test"},
                "t",
            )
            sent = []

            async def send(result):
                sent.append(result)

            task = asyncio.create_task(broker.respond(item, send))
            await asyncio.sleep(0)
            assert not task.done()
            with pytest.raises(ValueError):
                broker.decide(item.id, "wrong", "accept")
            broker.decide(item.id, item.digest, "accept")
            assert broker.history()[0]["state"] == "decided"
            with pytest.raises(ValueError):
                broker.decide(item.id, item.digest, "accept")
            await task
            assert sent == [{"decision": "accept"}]
            assert broker.history()[0]["state"] == "responded"
            assert "command" not in broker.history()[0]
            assert not broker.pending
        finally:
            store.close()

    asyncio.run(scenario())


def test_permission_timeout_and_disconnect():
    async def scenario():
        store = Store(":memory:")
        broker = ApprovalBroker(store, timeout=0)
        try:
            item = broker.register(
                PERMISSION_APPROVAL,
                {"threadId": "t", "turnId": "u", "permissions": {"network": {}}},
                "t",
            )
            sent = []

            async def send(result):
                sent.append(result)

            await broker.respond(item, send)
            assert sent == [{"permissions": {}, "scope": "turn"}]
            assert broker.history()[0]["decision"] == "decline"
            broker.timeout = 60
            second = broker.register(COMMAND_APPROVAL, {"threadId": "t", "turnId": "u"}, "t")
            task = asyncio.create_task(broker.respond(second, send))
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not broker.pending
            assert {row["state"] for row in broker.history()} == {"responded", "disconnected"}
        finally:
            store.close()

    asyncio.run(scenario())
