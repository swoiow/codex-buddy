import asyncio

import pytest

from codex_buddy.turns import ThreadConnections, control_turn


def test_control_requires_current_turn():
    class Connection:
        busy = True
        active_turn = "turn"
        calls = []

        async def request(self, method, params):
            self.calls.append((method, params))

    async def scenario():
        registry = ThreadConnections()
        rpc = Connection()
        registry.attach("thread", rpc)
        with pytest.raises(ValueError):
            await control_turn(registry, "thread", "stale", "interrupt")
        assert not rpc.calls
        await control_turn(registry, "thread", "turn", "steer", "continue")
        await control_turn(registry, "thread", "turn", "interrupt")
        assert rpc.calls[0][1]["expectedTurnId"] == "turn"
        assert rpc.calls[1][1] == {"threadId": "thread", "turnId": "turn"}
        assert len(rpc.calls) == 2
        registry.detach("thread", rpc)
        with pytest.raises(ValueError):
            await control_turn(registry, "thread", "turn", "interrupt")
        assert len(rpc.calls) == 2

    asyncio.run(scenario())
