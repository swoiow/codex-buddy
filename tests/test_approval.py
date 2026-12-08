import asyncio

import pytest

from codex_buddy.domain.approval import ApprovalDecision, ApprovalMethod, ApprovalRequest
from codex_buddy.services.approval import ApprovalBroker
from codex_buddy.storage.database import Database
from codex_buddy.wire import project


def test_manual_approval_and_digest():
    async def scenario():
        store = Database(":memory:")
        broker = ApprovalBroker(store)
        try:
            item = broker.register(
                ApprovalRequest.from_payload(
                    ApprovalMethod.COMMAND,
                    {
                        "threadId": "t",
                        "turnId": "u",
                        "command": "echo test",
                        # Accept requires an explicit native offer; a request
                        # without availableDecisions is decline-only.
                        "availableDecisions": ["accept", "decline"],
                    },
                    "t",
                ),
            )
            sent = []

            async def send(result):
                sent.append(result)

            task = asyncio.create_task(broker.respond(item, send))
            await asyncio.sleep(0)
            assert not task.done()
            with pytest.raises(ValueError):
                broker.decide(item.id, "wrong", ApprovalDecision.ACCEPT)
            broker.decide(item.id, item.request.digest, ApprovalDecision.ACCEPT)
            assert broker.history()[0].state == "decided"
            with pytest.raises(ValueError):
                broker.decide(item.id, item.request.digest, ApprovalDecision.ACCEPT)
            await task
            assert sent == [{"decision": "accept"}]
            assert broker.history()[0].state == "responded"
            assert "command" not in project(broker.history()[0])
            assert not broker.pending
        finally:
            store.close()

    asyncio.run(scenario())


def test_permission_timeout_and_disconnect():
    async def scenario():
        store = Database(":memory:")
        broker = ApprovalBroker(store, timeout=0)
        try:
            item = broker.register(
                ApprovalRequest.from_payload(
                    ApprovalMethod.PERMISSION,
                    {"threadId": "t", "turnId": "u", "permissions": {"network": {"enabled": True}}},
                    "t",
                ),
            )
            sent = []

            async def send(result):
                sent.append(result)

            await broker.respond(item, send)
            assert sent == [{"permissions": {}, "scope": "turn"}]
            assert broker.history()[0].decision == "decline"
            broker.timeout = 60
            second = broker.register(
                ApprovalRequest.from_payload(
                    ApprovalMethod.COMMAND, {"threadId": "t", "turnId": "u"}, "t"
                )
            )
            task = asyncio.create_task(broker.respond(second, send))
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not broker.pending
            # The timeout decline stays EXPIRED: it is a terminal audit state
            # and delivery bookkeeping must not overwrite it with RESPONDED.
            assert {row.state for row in broker.history()} == {"expired", "disconnected"}
        finally:
            store.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "permissions",
    [
        {"network": {"enabled": "true"}},
        {"network": {"enabled": 1}},
        {"network": {"enabled": True, "unknown": True}},
        {"fileSystem": {"write": "/tmp"}},
        {"fileSystem": {"write": [123]}},
        {"fileSystem": {"write": [""]}},
        {"fileSystem": {"read": ["/work\x00bad"]}},
        {"fileSystem": {"entries": []}},
        {"unknown": {}},
        {"network": {}},
    ],
)
def test_unknown_or_malformed_permission_is_decline_only(permissions):
    request = ApprovalRequest.from_payload(
        ApprovalMethod.PERMISSION,
        {"threadId": "t", "turnId": "u", "permissions": permissions},
        "t",
    )
    with pytest.raises(ValueError):
        request.reply(ApprovalDecision.ACCEPT)
    assert project(request.reply(ApprovalDecision.DECLINE)) == {
        "permissions": {},
        "scope": "turn",
    }


def test_permission_grant_is_detached_and_exactly_turn_scoped():
    permissions = {"network": {"enabled": True}, "fileSystem": {"write": ["/work"]}}
    request = ApprovalRequest.from_payload(
        ApprovalMethod.PERMISSION,
        {"threadId": "t", "turnId": "u", "permissions": permissions},
        "t",
    )
    permissions["fileSystem"]["write"].append("/other")
    reply = request.reply(ApprovalDecision.ACCEPT)
    assert project(reply) == {
        "permissions": {"network": {"enabled": True}, "fileSystem": {"write": ["/work"]}},
        "scope": "turn",
    }
    project(reply)["permissions"]["fileSystem"]["write"].append("/third")
    assert project(reply)["permissions"]["fileSystem"]["write"] == ["/work"]


@pytest.mark.parametrize(
    "method, fields",
    [
        (ApprovalMethod.FILE, {"grantRoot": "/work"}),
        (ApprovalMethod.COMMAND, {"availableDecisions": ["acceptForSession", "decline"]}),
        (ApprovalMethod.COMMAND, {"availableDecisions": "accept"}),
        # Missing availableDecisions is not an implicit accept offer.
        (ApprovalMethod.COMMAND, {}),
        (ApprovalMethod.FILE, {}),
    ],
)
def test_unsupported_approval_options_remain_decline_only(method, fields):
    request = ApprovalRequest.from_payload(method, {"threadId": "t", "turnId": "u", **fields}, "t")
    with pytest.raises(ValueError):
        request.reply(ApprovalDecision.ACCEPT)
    assert project(request.reply(ApprovalDecision.DECLINE)) == {"decision": "decline"}


@pytest.mark.parametrize(
    "params", [None, [], {"threadId": "other", "turnId": "u"}, {"threadId": "t", "turnId": 42}]
)
def test_invalid_request_identity_rejected_at_ingress(params):
    with pytest.raises(ValueError):
        ApprovalRequest.from_payload(ApprovalMethod.COMMAND, params, "t")


def test_unsupported_accept_never_resolves_the_pending_request():
    async def scenario():
        store = Database(":memory:")
        broker = ApprovalBroker(store)
        try:
            request = ApprovalRequest.from_payload(
                ApprovalMethod.PERMISSION,
                {"threadId": "t", "turnId": "u", "permissions": {"network": {"enabled": 1}}},
                "t",
            )
            item = broker.register(request)
            pending = broker.list_pending()[0]
            assert pending["allowed_decisions"] == ["decline"]
            assert pending["accept_error"] == request.accept_error
            with pytest.raises(ValueError):
                broker.decide(item.id, request.digest, ApprovalDecision.ACCEPT)
            assert not item.future.done()
            assert broker.history()[0].state == "pending"
            broker.decide(item.id, request.digest, ApprovalDecision.DECLINE)
            sent = []

            async def send(result):
                sent.append(result)

            await broker.respond(item, send)
            assert sent == [{"permissions": {}, "scope": "turn"}]
            assert broker.history()[0].decision == "decline"
        finally:
            store.close()

    asyncio.run(scenario())
