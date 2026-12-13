"""Slack channel: binding, allowlist authority, decide routing, transport."""

import asyncio
import json
from datetime import UTC, datetime
from uuid import uuid7

import httpx2
import pytest
from websockets.asyncio.server import serve

from codex_buddy.app import BuddyController
from codex_buddy.config import Config, ConfigurationError
from codex_buddy.domain.approval import ApprovalDecision, ApprovalMethod, ApprovalRequest
from codex_buddy.domain.events import Event, EventSource
from codex_buddy.domain.interaction import InteractionAction, InteractionDecision
from codex_buddy.domain.roles import DEFAULT_ROLE_PROMPTS
from codex_buddy.domain.slack import (
    CONTINUE_PROMPT,
    SlackConfig,
    SlackDecisionBinding,
    SlackDecisionKind,
    SlackError,
    SlackMessage,
    SlackMessageRef,
    approval_message,
    decode_callback,
    decode_slack_config,
    interaction_message,
)
from codex_buddy.domain.stop import StopDisposition, StopSignal
from codex_buddy.runtime.slack import SlackClient, SlackRejectedError
from codex_buddy.services.approval import ApprovalBroker
from codex_buddy.services.interaction import StopInteractions
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.slack import SlackNotifications
from codex_buddy.storage.database import Database


CHANNEL = "C0123456789"
USER = "U0123456789"
DIGEST = "a" * 64


def slack_config(**overrides) -> SlackConfig:
    values = {
        "enabled": True,
        "node_name": "windows-main",
        "channel_id": CHANNEL,
        "allowed_users": (USER,),
        "bot_token": "xoxb-test-token",
        "app_token": "xapp-test-token",
    }
    values.update(overrides)
    return SlackConfig(**values)


class FakeChannel:
    def __init__(self) -> None:
        self.posts: list[SlackMessage] = []
        self.updates: list[tuple[SlackMessageRef, SlackMessage]] = []
        self.ephemerals: list[tuple[str, str, str]] = []
        self.fail_posts = 0

    async def post_message(self, message: SlackMessage) -> SlackMessageRef:
        if self.fail_posts:
            self.fail_posts -= 1
            raise RuntimeError("slack down")
        self.posts.append(message)
        return SlackMessageRef(channel_id=CHANNEL, ts=f"1700000000.{len(self.posts):06d}")

    async def update_message(self, ref: SlackMessageRef, message: SlackMessage) -> None:
        self.updates.append((ref, message))

    async def post_ephemeral(self, channel_id: str, user_id: str, text: str) -> None:
        self.ephemerals.append((channel_id, user_id, text))


def buttons(message: SlackMessage) -> list[dict]:
    return [
        element
        for block in message.blocks
        if block["type"] == "actions"
        for element in block["elements"]
    ]


def callback_payload(action_id: str, *, user: str = USER, channel: str = CHANNEL) -> dict:
    return {
        "type": "block_actions",
        "user": {"id": user},
        "channel": {"id": channel},
        "message": {"ts": "1700000000.000001"},
        "actions": [{"action_id": action_id}],
    }


def test_binding_round_trip_and_message_buttons() -> None:
    identity = uuid7()
    message = interaction_message(
        "windows-main",
        identity,
        DIGEST,
        session_id="cli",
        expires_at="2026-12-12T00:00:00+00:00",
    )
    decoded = [SlackDecisionBinding.from_action_id(item["action_id"]) for item in buttons(message)]
    assert [(item.kind, item.action, item.id, item.digest) for item in decoded] == [
        (SlackDecisionKind.INTERACTION, "continue", identity, DIGEST),
        (SlackDecisionKind.INTERACTION, "stop", identity, DIGEST),
    ]
    assert CONTINUE_PROMPT in message.blocks[0]["text"]["text"]
    with pytest.raises(SlackError):
        SlackDecisionBinding.from_action_id("buddy:approval:maybe:x:y")
    with pytest.raises(SlackError):
        decode_callback(callback_payload("not-a-binding"))
    assert decode_callback({"type": "shortcut"}) is None


def test_approval_message_is_decline_only_when_accept_unavailable() -> None:
    request = ApprovalRequest.from_payload(
        ApprovalMethod.COMMAND,
        {"threadId": "t", "turnId": "u", "command": "echo <hi>"},
        "t",
    )
    message = approval_message("node", uuid7(), request, expires_in=90)
    assert [item["text"]["text"] for item in buttons(message)] == ["Decline"]
    assert "&lt;hi&gt;" in message.blocks[0]["text"]["text"]


def test_config_decode_env_override_and_validation(tmp_path, monkeypatch) -> None:
    path = tmp_path / "buddy.toml"
    path.write_text(
        """
[server]
enable_write = true
[slack]
enabled = true
node_name = "windows-main"
channel_id = "C0123456789"
allowed_users = ["U0123456789"]
bot_token = "xoxb-from-toml"
app_token = "xapp-from-toml"
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("BUDDY_CONFIG", str(path))
    monkeypatch.setenv("BUDDY_HOOK_TOKEN", "h" * 32)
    monkeypatch.setenv("BUDDY_READ_TOKEN", "r" * 32)
    monkeypatch.setenv("BUDDY_OPERATOR_TOKEN", "o" * 32)
    monkeypatch.delenv("BUDDY_SLACK_BOT_TOKEN", raising=False)
    monkeypatch.delenv("BUDDY_SLACK_APP_TOKEN", raising=False)
    cfg = Config.load()
    assert cfg.slack.bot_token == "xoxb-from-toml"
    monkeypatch.setenv("BUDDY_SLACK_BOT_TOKEN", "xoxb-from-env")
    assert Config.load().slack.bot_token == "xoxb-from-env"

    with pytest.raises(SlackError):
        decode_slack_config({"enabled": True, "surprise": 1})
    with pytest.raises(SlackError):
        decode_slack_config({"allowed_users": ["not-a-user"]})
    base = {
        "database": ":memory:",
        "hook_token": "h" * 32,
        "read_token": "r" * 32,
        "origins": (),
        "enable_write": True,
        "operator_token": "o" * 32,
    }
    with pytest.raises(ConfigurationError):
        Config(**base, slack=SlackConfig(enabled=True)).validated()
    with pytest.raises(ConfigurationError):
        Config(**{**base, "enable_write": False}, slack=slack_config()).validated()
    with pytest.raises(ConfigurationError):
        Config(**base, slack=slack_config(bot_token="wrong-prefix")).validated()


def test_disabled_by_default_is_noop() -> None:
    cfg = Config(database=":memory:", hook_token="h" * 32, read_token="r" * 32, origins=())
    assert cfg.slack.enabled is False
    controller = BuddyController(cfg)
    assert controller.slack is None


def seed_window(store: Database, interactions: StopInteractions):
    store.events.append(
        Event(
            id=uuid7(),
            source=EventSource.HOOK,
            kind="SessionStart",
            session_id="cli",
            at=datetime.now(UTC).isoformat(),
        )
    )
    signal = StopSignal(session_id="cli", turn_id="turn", already_continued=False)
    observation = Event(
        id=uuid7(),
        source=EventSource.HOOK,
        kind="Stop",
        session_id="cli",
        turn_id="turn",
        at=datetime.now(UTC).isoformat(),
        stop_hook_active=False,
    )
    waiting = asyncio.create_task(interactions.wait(signal, 5, observation=observation))
    return waiting


def test_interaction_tick_and_allowlisted_continue_decision() -> None:
    asyncio.run(run_interaction_decision())


async def run_interaction_decision() -> None:
    store = Database(":memory:")
    try:
        interactions = StopInteractions(Jobs(store), store.events, DEFAULT_ROLE_PROMPTS)
        approvals = ApprovalBroker(store)
        channel = FakeChannel()
        slack = SlackNotifications(slack_config(), store.events, interactions, approvals, channel)
        waiting = seed_window(store, interactions)
        await asyncio.sleep(0)
        await slack.tick()
        assert len(channel.posts) == 1
        action_id = buttons(channel.posts[0])[0]["action_id"]

        # Non-allowlisted click: ephemeral rejection, window untouched.
        await slack.handle_payload(callback_payload(action_id, user="U9999999999"))
        assert channel.ephemerals and "not authorized" in channel.ephemerals[-1][2]
        assert interactions.pending()

        await slack.handle_payload(callback_payload(action_id))
        reply = await waiting
        assert reply.disposition is StopDisposition.CONTINUE
        assert CONTINUE_PROMPT in reply.reason
        assert channel.updates and "continuing" in channel.updates[-1][1].text

        # Second click: clear ephemeral, no silent drop, no state change.
        await slack.handle_payload(callback_payload(action_id))
        assert "already decided" in channel.ephemerals[-1][2]
    finally:
        store.close()


def test_interaction_closed_elsewhere_updates_post() -> None:
    asyncio.run(run_interaction_closed())


async def run_interaction_closed() -> None:
    store = Database(":memory:")
    try:
        interactions = StopInteractions(Jobs(store), store.events, DEFAULT_ROLE_PROMPTS)
        channel = FakeChannel()
        slack = SlackNotifications(
            slack_config(), store.events, interactions, ApprovalBroker(store), channel
        )
        waiting = seed_window(store, interactions)
        await asyncio.sleep(0)
        await slack.tick()
        (window,) = interactions.pending()
        interactions.decide(InteractionDecision(id=window.id, action=InteractionAction.STOP))
        await waiting
        await slack.tick()
        assert channel.updates and "Stop was allowed" in str(channel.updates[-1][1].blocks)
    finally:
        store.close()


def test_approval_trigger_decision_and_retirement() -> None:
    asyncio.run(run_approval_decision())


async def run_approval_decision() -> None:
    store = Database(":memory:")
    try:
        interactions = StopInteractions(Jobs(store), store.events, DEFAULT_ROLE_PROMPTS)
        approvals = ApprovalBroker(store)
        channel = FakeChannel()
        slack = SlackNotifications(slack_config(), store.events, interactions, approvals, channel)
        approvals.on_register = slack.approval_requested
        request = ApprovalRequest.from_payload(
            ApprovalMethod.COMMAND,
            {
                "threadId": "t",
                "turnId": "u",
                "command": "echo test",
                "availableDecisions": ["accept", "decline"],
            },
            "t",
        )
        item = approvals.register(request)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert len(channel.posts) == 1
        action_id = buttons(channel.posts[0])[0]["action_id"]

        await slack.handle_payload(callback_payload(action_id, channel="C9999999999"))
        assert approvals.list_pending()
        await slack.handle_payload(callback_payload(action_id))
        assert item.future.done()
        assert item.future.result().decision is ApprovalDecision.ACCEPT
        assert channel.updates and "approved" in channel.updates[-1][1].text

        # Decided elsewhere: tick retires the stale buttons.
        second = approvals.register(request)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        approvals.decide(second.id, request.digest, ApprovalDecision.DECLINE)
        await slack.tick()
        assert "approval closed" in channel.updates[-1][1].text
        await slack.close()
    finally:
        store.close()


def test_runtime_api_calls_and_rejection() -> None:
    asyncio.run(run_runtime_api())


async def run_runtime_api() -> None:
    requests: list[httpx2.Request] = []
    attempts = {"chat.postMessage": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "chat.postMessage":
            attempts[method] += 1
            if attempts[method] == 1:
                return httpx2.Response(429, headers={"retry-after": "0"}, json={"ok": False})
            return httpx2.Response(200, json={"ok": True, "channel": CHANNEL, "ts": "1.2"})
        if method == "chat.postEphemeral":
            return httpx2.Response(200, json={"ok": False, "error": "user_not_found"})
        return httpx2.Response(200, json={"ok": True})

    client = SlackClient(
        slack_config(),
        transport=httpx2.MockTransport(handler),
        sleep=lambda delay: asyncio.sleep(0),
    )
    ref = await client.post_message(SlackMessage(text="hi", blocks=()))
    assert ref == SlackMessageRef(channel_id=CHANNEL, ts="1.2")
    await client.update_message(ref, SlackMessage(text="done", blocks=()))
    with pytest.raises(SlackRejectedError):
        await client.post_ephemeral(CHANNEL, USER, "no")
    assert all(request.headers["authorization"] == "Bearer xoxb-test-token" for request in requests)
    assert json.loads(requests[0].content)["channel"] == CHANNEL


def test_socket_mode_ack_and_reconnect() -> None:
    asyncio.run(run_socket_mode())


async def run_socket_mode() -> None:
    connections = 0
    acks: list[dict] = []
    handled: list[object] = []
    second_connected = asyncio.Event()

    async def server_handler(socket) -> None:
        nonlocal connections
        connections += 1
        await socket.send(json.dumps({"type": "hello"}))
        if connections == 1:
            await socket.send(
                json.dumps(
                    {
                        "envelope_id": "env-1",
                        "type": "interactive",
                        "payload": {"type": "block_actions"},
                    }
                )
            )
            acks.append(json.loads(await socket.recv()))
            await socket.close()
        else:
            second_connected.set()
            await socket.wait_closed()

    async with serve(server_handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]

        def api_handler(request: httpx2.Request) -> httpx2.Response:
            assert request.headers["authorization"] == "Bearer xapp-test-token"
            return httpx2.Response(200, json={"ok": True, "url": f"ws://127.0.0.1:{port}"})

        client = SlackClient(
            slack_config(),
            transport=httpx2.MockTransport(api_handler),
            backoff_base=0.01,
            backoff_cap=0.02,
        )

        async def handler(payload: object) -> None:
            handled.append(payload)

        task = asyncio.create_task(client.run(handler))
        try:
            await asyncio.wait_for(second_connected.wait(), 5)
            assert acks == [{"envelope_id": "env-1"}]
            assert handled == [{"type": "block_actions"}]
            assert connections == 2
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def test_terminal_turn_failure_posts_once() -> None:
    asyncio.run(run_turn_failure_notice())


async def run_turn_failure_notice() -> None:
    store = Database(":memory:")
    try:
        channel = FakeChannel()
        slack = SlackNotifications(
            slack_config(),
            store.events,
            StopInteractions(Jobs(store), store.events, DEFAULT_ROLE_PROMPTS),
            ApprovalBroker(store),
            channel,
        )
        event = Event(
            id=uuid7(),
            source=EventSource.APP_SERVER,
            kind="turn/completed",
            session_id="thread",
            turn_id="turn",
            status="failed",
            error_message="Usage limit exceeded",
            error_info="usageLimitExceeded",
            at=datetime.now(UTC).isoformat(),
        )
        store.events.append(event)
        store.events.append(event)
        await slack.tick()
        await slack.tick()
        assert len(channel.posts) == 1
        assert "Codex turn failed" in channel.posts[0].text
        assert "usageLimitExceeded: Usage limit exceeded" in str(channel.posts[0].blocks)
    finally:
        store.close()
