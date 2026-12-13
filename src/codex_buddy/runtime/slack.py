"""Slack Socket Mode transport: outbound-only, no inbound HTTP surface.

Buddy dials Slack (apps.connections.open with the app-level token, then a
WSS envelope stream); button callbacks arrive on that connection and are
acked immediately, before any decide work, so a slow decision cannot miss
Slack's ack window. Outbound Web API calls use the bot token. Only
classified transport loss reconnects, with bounded backoff; an explicit
Slack rejection (bad token, missing scope) is terminal for the socket loop
instead of a retry storm. Notification failures never break Buddy core:
callers isolate them, and this adapter only raises classified errors.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import httpx2
from cells import json
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from codex_buddy.domain.errors import BuddyError, ErrorSemantics, FailureKind, RecoveryPolicy
from codex_buddy.domain.slack import SlackConfig, SlackMessage, SlackMessageRef


log = logging.getLogger(__name__)

API_BASE = "https://slack.com/api"
EnvelopeHandler = Callable[[object], Awaitable[None]]


class SlackTransportError(BuddyError, ConnectionError):
    """Slack transport disconnected or timed out; delivery may be uncertain."""

    semantics = ErrorSemantics(FailureKind.TRANSPORT, 502, False, RecoveryPolicy.RETRY)


class SlackProtocolError(BuddyError, ValueError):
    """Slack response violates the known Socket Mode / Web API shape."""

    semantics = ErrorSemantics(FailureKind.PROTOCOL, 502, False, RecoveryPolicy.TERMINAL)


class SlackRejectedError(BuddyError, RuntimeError):
    """Slack explicitly rejected the call (auth, scope, channel, rate limit)."""

    semantics = ErrorSemantics(FailureKind.REJECTED, 502, False, RecoveryPolicy.TERMINAL)

    def __init__(self, error: object) -> None:
        """Keep only the bounded machine-readable error code, never payloads."""
        self.code = error if isinstance(error, str) and len(error) <= 80 else "unknown"
        super().__init__(f"Slack rejected request: {self.code}")


class SlackClient:
    """Own one node's Slack transport: Web API out, Socket Mode callbacks in."""

    def __init__(
        self,
        config: SlackConfig,
        *,
        api_base: str = API_BASE,
        transport: httpx2.AsyncBaseTransport | None = None,
        connect_factory: Callable[[str], Any] | None = None,
        backoff_base: float = 0.5,
        backoff_cap: float = 30.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Bind deployment config; test seams replace only the wire edges."""
        self.config = config
        self.api_base = api_base.rstrip("/")
        self.transport = transport
        self.connect_factory = connect_factory
        self.backoff_base = backoff_base
        self.backoff_cap = backoff_cap
        self.sleep = sleep

    async def _api(self, method: str, token: str, payload: dict[str, object]) -> dict[str, object]:
        """Call one Web API method; retry only explicit 429 rejections.

        A transport failure after the request left is ambiguous delivery:
        retrying chat.postMessage could duplicate a decision message, so it
        surfaces instead. A 429 is an explicit non-delivery and may retry
        once after Slack's own Retry-After, bounded.
        """
        for attempt in range(2):
            try:
                async with httpx2.AsyncClient(
                    transport=self.transport,
                    timeout=httpx2.Timeout(5.0),
                    trust_env=False,
                ) as client:
                    response = await client.post(
                        f"{self.api_base}/{method}",
                        json=payload,
                        headers={"Authorization": f"Bearer {token}"},
                    )
            except (httpx2.HTTPError, TimeoutError, OSError) as exc:
                raise SlackTransportError("Slack API transport failed") from exc
            if response.status_code == 429 and attempt == 0:
                try:
                    delay = float(response.headers.get("retry-after", "1"))
                except ValueError:
                    delay = 1.0
                await self.sleep(min(max(delay, 0.0), 5.0))
                continue
            if response.status_code >= 500:
                raise SlackTransportError("Slack API unavailable")
            try:
                body = response.json()
            except ValueError as exc:
                raise SlackProtocolError("Slack API returned invalid JSON") from exc
            if not isinstance(body, dict) or type(body.get("ok")) is not bool:
                raise SlackProtocolError("Slack API returned an invalid envelope")
            if not body["ok"]:
                raise SlackRejectedError(body.get("error"))
            return body
        raise SlackRejectedError("ratelimited")

    async def post_message(self, message: SlackMessage) -> SlackMessageRef:
        """Post one decision/notice message to the configured channel."""
        body = await self._api(
            "chat.postMessage",
            self.config.bot_token,
            {
                "channel": self.config.channel_id,
                "text": message.text,
                "blocks": list(message.blocks),
            },
        )
        channel, ts = body.get("channel"), body.get("ts")
        if type(channel) is not str or type(ts) is not str or not channel or not ts:
            raise SlackProtocolError("Slack postMessage returned no message identity")
        return SlackMessageRef(channel_id=channel, ts=ts)

    async def update_message(self, ref: SlackMessageRef, message: SlackMessage) -> None:
        """Replace a decision message with its terminal outcome (no buttons)."""
        await self._api(
            "chat.update",
            self.config.bot_token,
            {
                "channel": ref.channel_id,
                "ts": ref.ts,
                "text": message.text,
                "blocks": list(message.blocks),
            },
        )

    async def post_ephemeral(self, channel_id: str, user_id: str, text: str) -> None:
        """Answer one clicker privately (rejection, expiry, already decided)."""
        await self._api(
            "chat.postEphemeral",
            self.config.bot_token,
            {"channel": channel_id, "user": user_id, "text": text},
        )

    async def _open_socket_url(self) -> str:
        body = await self._api("apps.connections.open", self.config.app_token, {})
        url = body.get("url")
        if type(url) is not str or not url.startswith("wss://"):
            # Test seams may hand back a local ws:// endpoint; production
            # Slack only ever returns wss://.
            if type(url) is not str or not url.startswith("ws://127.0.0.1"):
                raise SlackProtocolError("Slack returned no Socket Mode URL")
        return url

    def _connect(self, url: str) -> Any:
        if self.connect_factory is not None:
            return self.connect_factory(url)
        return connect(
            url,
            ping_interval=20,
            ping_timeout=20,
            close_timeout=5,
            max_size=1_000_000,
        )

    async def run(self, handler: EnvelopeHandler) -> None:
        """Consume envelopes until cancelled; reconnect only transport loss.

        Each envelope is acked before its payload is handled, and handling
        runs as its own task so one slow decision cannot stall later
        envelopes. A terminal rejection (bad app token) ends the loop:
        retrying cannot fix deployment configuration.
        """
        delay = self.backoff_base
        handlers: set[asyncio.Task[None]] = set()
        try:
            while True:
                try:
                    url = await self._open_socket_url()
                    async with self._connect(url) as socket:
                        log.info("slack.socket_connected node=%s", self.config.node_name)
                        async for frame in socket:
                            delay = self.backoff_base
                            if await self._consume(frame, socket, handler, handlers):
                                break  # Slack asked for a refresh reconnect.
                except asyncio.CancelledError:
                    raise
                except SlackRejectedError as exc:
                    log.error("slack.socket_rejected code=%s", exc.code)
                    return
                except (SlackTransportError, SlackProtocolError) as exc:
                    log.warning("slack.socket_lost error=%s", type(exc).__name__)
                except (WebSocketException, OSError, TimeoutError) as exc:
                    log.warning("slack.socket_lost error=%s", type(exc).__name__)
                await self.sleep(delay)
                delay = min(delay * 2, self.backoff_cap)
        finally:
            for task in handlers:
                task.cancel()
            if handlers:
                await asyncio.gather(*handlers, return_exceptions=True)

    async def _consume(
        self,
        frame: object,
        socket: Any,
        handler: EnvelopeHandler,
        handlers: set[asyncio.Task[None]],
    ) -> bool:
        """Ack and dispatch one frame; True means reconnect for refresh."""
        try:
            envelope = json.loads(frame)
        except (ValueError, TypeError, UnicodeError) as exc:
            raise SlackProtocolError("Invalid Socket Mode frame") from exc
        if not isinstance(envelope, dict):
            raise SlackProtocolError("Invalid Socket Mode envelope")
        kind = envelope.get("type")
        if kind == "hello":
            return False
        if kind == "disconnect":
            # warning / refresh_requested / link_disabled: reconnecting is
            # the documented response for the first two; a disabled link
            # will surface as a rejection on the next open.
            return True
        envelope_id = envelope.get("envelope_id")
        if type(envelope_id) is not str or not envelope_id:
            raise SlackProtocolError("Socket Mode envelope has no id")
        await socket.send(json.dumps({"envelope_id": envelope_id}))
        if kind == "interactive":
            task = asyncio.create_task(self._handle(handler, envelope.get("payload")))
            handlers.add(task)
            task.add_done_callback(handlers.discard)
        return False

    async def _handle(self, handler: EnvelopeHandler, payload: object) -> None:
        try:
            await handler(payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # One bad callback must not kill the socket loop; the service
            # layer already answers clickers for modeled failures.
            log.warning("slack.callback_failed error=%s", type(exc).__name__)
