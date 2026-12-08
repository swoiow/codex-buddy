import asyncio

import pytest

from codex_buddy.domain.turns import TurnAction, TurnCommand
from codex_buddy.runtime.turns import ThreadConnections, control_turn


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
            await control_turn(
                registry,
                TurnCommand(thread_id="thread", turn_id="stale", action=TurnAction.INTERRUPT),
            )
        assert not rpc.calls
        await control_turn(
            registry,
            TurnCommand(
                thread_id="thread", turn_id="turn", action=TurnAction.STEER, text="continue"
            ),
        )
        await control_turn(
            registry, TurnCommand(thread_id="thread", turn_id="turn", action=TurnAction.INTERRUPT)
        )
        assert rpc.calls[0][1]["expectedTurnId"] == "turn"
        assert rpc.calls[1][1] == {"threadId": "thread", "turnId": "turn"}
        assert len(rpc.calls) == 2
        registry.detach("thread", rpc)
        with pytest.raises(ValueError):
            await control_turn(
                registry,
                TurnCommand(thread_id="thread", turn_id="turn", action=TurnAction.INTERRUPT),
            )
        assert len(rpc.calls) == 2

    asyncio.run(scenario())


def test_invalid_turn_action_cannot_become_interrupt():
    with pytest.raises(ValueError):
        TurnCommand(thread_id="thread", turn_id="turn", action="unsupported")
    with pytest.raises(ValueError):
        TurnCommand.from_payload(
            {"thread_id": "thread", "turn_id": "turn", "action": "unsupported"}
        )


from codex_buddy.domain.errors import TurnConflict


def test_interrupt_rejects_text_and_ids_are_bounded():
    with pytest.raises(TurnConflict):
        TurnCommand(
            thread_id="thread",
            turn_id="turn",
            action=TurnAction.INTERRUPT,
            text="hello",
        )
    with pytest.raises(TurnConflict):
        TurnCommand.from_payload(
            {
                "thread_id": "thread",
                "turn_id": "turn",
                "action": "interrupt",
                "text": "hello",
            }
        )
    with pytest.raises(TurnConflict):
        TurnCommand(thread_id="x" * 257, turn_id="turn", action=TurnAction.INTERRUPT)
    with pytest.raises(TurnConflict):
        TurnCommand(thread_id="thread", turn_id="x" * 257, action=TurnAction.INTERRUPT)
