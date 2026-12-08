import asyncio

import pytest

from codex_buddy.runtime.history import read_turn_evidence
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.storage.database import Database


def test_paginated_final_answer_and_capture_policy():
    class Connection:
        thread = "thread"

        async def request(self, method, params):
            assert method == "thread/items/list"
            assert params["turnId"] == "turn"
            if "cursor" not in params:
                return {
                    "data": [
                        {
                            "turnId": "turn",
                            "item": {"id": "one", "type": "agentMessage", "text": "draft"},
                        }
                    ],
                    "nextCursor": "next",
                }
            return {
                "data": [
                    {
                        "turnId": "turn",
                        "item": {
                            "id": "two",
                            "type": "agentMessage",
                            "text": "answer",
                            "phase": "final_answer",
                        },
                    },
                    {
                        "turnId": "turn",
                        "item": {"id": "three", "type": "agentMessage", "text": "later"},
                    },
                ],
                "nextCursor": None,
            }

    async def scenario():
        store = Database(":memory:")
        try:
            projection = TurnEvidence(store)
            assert projection.register("thread", "turn", "completed", True)
            assert not projection.register("thread", "turn", "completed", True)
            await projection.project(Connection(), "turn")
            result = projection.get("thread", "turn", capture_text=True)
            assert result["text"] == "answer"
            assert result["selection"] == "final_answer"
            assert result["state"] == "complete"
            assert projection.get("thread", "turn")["text"] is None
            assert not projection.register("thread", "disabled", "failed", False)
            assert projection.get("thread", "disabled")["state"] == "disabled"
        finally:
            store.close()

    asyncio.run(scenario())


def test_history_isolation_and_page_bound():
    class Connection:
        thread = "thread"

        async def request(self, method, params):
            return {
                "data": [{"turnId": "different", "item": {"id": "one"}}],
                "nextCursor": "next",
            }

    async def scenario():
        with pytest.raises(ValueError):
            await read_turn_evidence(Connection(), "turn")

    asyncio.run(scenario())


def test_history_page_larger_than_requested_limit_is_rejected():
    class Connection:
        thread = "thread"

        async def request(self, method, params):
            assert params["limit"] == 64
            return {
                "data": [
                    {"turnId": "turn", "item": {"id": f"item-{index}"}} for index in range(65)
                ],
                "nextCursor": None,
            }

    async def scenario():
        with pytest.raises(ValueError):
            await read_turn_evidence(Connection(), "turn")

    asyncio.run(scenario())
