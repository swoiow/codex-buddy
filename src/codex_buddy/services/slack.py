"""Slack decision channel: triggers, allowlist authority and decide routing.

Outbound triggers ride existing seams only: interaction windows arrive on
the committed event cursor (like Web Push), approval requests arrive via
the broker's register callback. Inbound button clicks are authorized here,
in the service layer, against the configured user allowlist before any
decide call; the decide itself is the existing interaction/approval
service call with the same digest binding and decide-once semantics as
the HTTP operator routes. Slack failures are isolated: they never block
dispatch, approvals or the Stop window itself.
"""

import asyncio
import logging
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from codex_buddy.domain.approval import ApprovalDecision
from codex_buddy.domain.errors import ApprovalError, BuddyError
from codex_buddy.domain.events import Event, EventSource
from codex_buddy.domain.interaction import (
    InteractionAction,
    InteractionDecision,
    InteractionEvent,
    InteractionStatus,
)
from codex_buddy.domain.slack import (
    CONTINUE_PROMPT,
    SlackCallback,
    SlackConfig,
    SlackDecisionKind,
    SlackError,
    SlackMessage,
    SlackMessageRef,
    approval_message,
    decode_callback,
    interaction_message,
    outcome_message,
)
from codex_buddy.services.approval import ApprovalBroker, PendingApproval
from codex_buddy.services.interaction import StopInteractions
from codex_buddy.storage.events import EventRepository


log = logging.getLogger(__name__)
MAX_UPDATE_ATTEMPTS = 5


class SlackChannel(Protocol):
    """Only the external Slack boundary is replaceable in tests."""

    async def post_message(self, message: SlackMessage) -> SlackMessageRef:
        """Post to the configured channel and return its identity."""

    async def update_message(self, ref: SlackMessageRef, message: SlackMessage) -> None:
        """Replace a posted message with its terminal outcome."""

    async def post_ephemeral(self, channel_id: str, user_id: str, text: str) -> None:
        """Answer one clicker privately."""


@dataclass(slots=True)
class _Posted:
    """One live decision message awaiting its terminal outcome update."""

    ref: SlackMessageRef
    attempts: int = 0


class SlackNotifications:
    """Project live decision windows into Slack and route button decisions."""

    def __init__(
        self,
        config: SlackConfig,
        events: EventRepository,
        interactions: StopInteractions,
        approvals: ApprovalBroker,
        channel: SlackChannel,
    ) -> None:
        """Do not replay historical windows after a process restart."""
        self.config = config
        self.events = events
        self.interactions = interactions
        self.approvals = approvals
        self.channel = channel
        self.cursor = events.latest_sequence()
        self.interaction_posts: dict[UUID, _Posted] = {}
        self.approval_posts: dict[UUID, _Posted] = {}
        self.interaction_retries: dict[UUID, Event] = {}
        self.failure_retries: dict[tuple[str, str], Event] = {}
        self.failure_posts: dict[tuple[str, str], None] = {}
        self.tasks: set[asyncio.Task[None]] = set()

    async def close(self) -> None:
        """Cancel in-flight approval sends at lifespan shutdown."""
        for task in self.tasks:
            task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)

    # -- outbound triggers -------------------------------------------------

    async def tick(self) -> None:
        """Deliver fresh interaction windows and retire stale decision posts."""
        for interaction_id, event in list(self.interaction_retries.items()):
            if await self._post_interaction(event):
                self.interaction_retries.pop(interaction_id, None)
        for key, event in list(self.failure_retries.items()):
            if await self._post_failure(event):
                self.failure_retries.pop(key, None)
        for record in self.events.read_records(self.cursor, limit=32):
            event = record.event
            if (
                event.source is EventSource.APP_SERVER
                and event.kind == "turn/completed"
                and event.status in ("failed", "interrupted")
                and event.error_message
                and event.turn_id
            ):
                key = (event.session_id, event.turn_id)
                if key not in self.failure_posts and not await self._post_failure(event):
                    self.failure_retries[key] = event
            elif event.source is EventSource.BUDDY and event.kind == InteractionEvent.OPENED:
                if not await self._post_interaction(event):
                    try:
                        self.interaction_retries[UUID(event.item_id or "")] = event
                    except ValueError:
                        pass
            elif event.source is EventSource.BUDDY and event.kind == InteractionEvent.CLOSED:
                await self._close_interaction(event)
            self.cursor = record.seq
        await self._retire_approvals()

    async def _post_failure(self, event: Event) -> bool:
        """Post one terminal native failure once; False asks tick to retry."""
        key = (event.session_id, event.turn_id or "")
        if key in self.failure_posts:
            return True
        detail = event.error_message or "Codex turn failed without a reported reason."
        if event.error_info:
            detail = f"{event.error_info}: {detail}"
        try:
            await self.channel.post_message(
                outcome_message(self.config.node_name, "Codex turn failed", detail[:2800])
            )
        except Exception as exc:
            log.warning("slack.failure_post_failed error=%s", type(exc).__name__)
            return False
        self.failure_posts[key] = None
        if len(self.failure_posts) > 512:
            self.failure_posts.pop(next(iter(self.failure_posts)))
        return True

    async def _post_interaction(self, event: Event) -> bool:
        """Post one still-live window; False asks the tick to retry later."""
        try:
            interaction_id = UUID(event.item_id or "")
        except ValueError:
            return True
        if interaction_id in self.interaction_posts:
            return True
        view = next(
            (item for item in self.interactions.pending() if item.id == interaction_id), None
        )
        if view is None or view.context_digest != event.context_digest:
            return True  # Already decided/expired, or not the bound context.
        try:
            ref = await self.channel.post_message(
                interaction_message(
                    self.config.node_name,
                    view.id,
                    view.context_digest,
                    session_id=view.session_id,
                    expires_at=view.expires_at,
                )
            )
        except Exception as exc:
            log.warning("slack.interaction_post_failed error=%s", type(exc).__name__)
            return False
        self.interaction_posts[interaction_id] = _Posted(ref=ref)
        return True

    async def _close_interaction(self, event: Event) -> None:
        try:
            interaction_id = UUID(event.item_id or "")
        except ValueError:
            return
        self.interaction_retries.pop(interaction_id, None)
        posted = self.interaction_posts.get(interaction_id)
        if posted is None:
            return
        status = event.status or InteractionStatus.EXPIRED
        detail = {
            InteractionStatus.CLAIMED: "A continuation was claimed.",
            InteractionStatus.STOPPED: "Stop was allowed.",
            InteractionStatus.EXPIRED: "The window expired without a decision.",
            InteractionStatus.DISCONNECTED: "The native session disconnected.",
            InteractionStatus.FAILED: "The interaction window failed.",
            InteractionStatus.CAPPED: "The continuation chain cap was reached.",
        }.get(status, "The interaction window closed.")
        if await self._update(posted, "Codex continuation window closed", detail):
            self.interaction_posts.pop(interaction_id, None)

    def approval_requested(self, item: PendingApproval) -> None:
        """Broker register callback: schedule delivery, never block approval.

        Runs on the event-loop thread (the broker's contract); a scheduling
        failure is logged and the approval itself proceeds unaffected.
        """
        try:
            task = asyncio.create_task(self._send_approval(item))
        except RuntimeError:
            log.warning("slack.approval_schedule_failed")
            return
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _send_approval(self, item: PendingApproval) -> None:
        approval_id = UUID(item.id)
        for attempt in range(3):
            pending = self._pending_approval(approval_id)
            if pending is None:
                return  # Decided/expired before the message could post.
            try:
                ref = await self.channel.post_message(
                    approval_message(
                        self.config.node_name,
                        approval_id,
                        item.request,
                        expires_in=int(pending["expires_in"]),
                    )
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("slack.approval_post_failed error=%s", type(exc).__name__)
                if attempt < 2:
                    await asyncio.sleep(0.5 * (attempt + 1))
                continue
            self.approval_posts[approval_id] = _Posted(ref=ref)
            if self._pending_approval(approval_id) is None:
                await self._retire_approvals()
            return

    def _pending_approval(self, approval_id: UUID) -> dict[str, object] | None:
        return next(
            (item for item in self.approvals.list_pending() if item["id"] == str(approval_id)),
            None,
        )

    async def _retire_approvals(self) -> None:
        """Update posts whose approval left the pending set without a click."""
        pending = {item["id"] for item in self.approvals.list_pending()}
        for approval_id, posted in list(self.approval_posts.items()):
            if str(approval_id) in pending:
                continue
            if await self._update(
                posted,
                "Codex approval closed",
                "Decided elsewhere, expired, or disconnected.",
            ):
                self.approval_posts.pop(approval_id, None)

    async def _update(self, posted: _Posted, title: str, detail: str) -> bool:
        """Best-effort terminal update with bounded retries across ticks."""
        try:
            await self.channel.update_message(
                posted.ref, outcome_message(self.config.node_name, title, detail)
            )
            return True
        except Exception as exc:
            posted.attempts += 1
            log.warning("slack.update_failed error=%s", type(exc).__name__)
            return posted.attempts >= MAX_UPDATE_ATTEMPTS

    # -- inbound decisions ---------------------------------------------------

    async def handle_payload(self, payload: object) -> None:
        """Authorize and route one Socket Mode interactive payload."""
        try:
            callback = decode_callback(payload)
        except SlackError:
            log.warning("slack.callback_malformed")
            return
        if callback is None:
            return
        if callback.channel_id != self.config.channel_id:
            await self._ephemeral(callback, "This decision belongs to another channel.")
            return
        # @AI/HUMAN: the allowlist is operator-grade authority. It is checked
        # before any decide call, and a rejected click changes no state.
        if callback.user_id not in self.config.allowed_users:
            log.warning("slack.callback_rejected user=%s", callback.user_id)
            await self._ephemeral(callback, "You are not authorized to decide for Buddy.")
            return
        try:
            title, detail = self._decide(callback)
        except BuddyError:
            await self._ephemeral(callback, "Not recorded: already decided, expired, or changed.")
            await self._close_posted(callback)
            return
        await self._finish(callback, title, detail)

    def _decide(self, callback: SlackCallback) -> tuple[str, str]:
        """Run the existing decide service for the bound live object."""
        binding = callback.binding
        actor = f"<@{callback.user_id}>"
        if binding.kind is SlackDecisionKind.INTERACTION:
            view = next(
                (item for item in self.interactions.pending() if item.id == binding.id), None
            )
            if view is None or view.context_digest != binding.digest:
                raise SlackError("Interaction is no longer active")
            action = InteractionAction(binding.action)
            self.interactions.decide(
                InteractionDecision(
                    id=binding.id,
                    action=action,
                    prompt=CONTINUE_PROMPT if action is InteractionAction.CONTINUE else "",
                )
            )
            if action is InteractionAction.CONTINUE:
                return "Codex continuing", f"{actor} chose Continue: “{CONTINUE_PROMPT}”"
            return "Codex stop allowed", f"{actor} chose Allow stop."
        pending = self._pending_approval(binding.id)
        if (
            pending is None
            or pending["digest"] != binding.digest
            or binding.action not in pending["allowed_decisions"]
        ):
            raise ApprovalError("Approval expired, changed or already decided")
        decision = ApprovalDecision(binding.action)
        self.approvals.decide(str(binding.id), binding.digest, decision)
        verb = "approved" if decision is ApprovalDecision.ACCEPT else "declined"
        return f"Codex approval {verb}", f"{actor} {verb} the request."

    async def _finish(self, callback: SlackCallback, title: str, detail: str) -> None:
        posts = (
            self.interaction_posts
            if callback.binding.kind is SlackDecisionKind.INTERACTION
            else self.approval_posts
        )
        posted = posts.pop(callback.binding.id, None)
        ref = (
            posted.ref
            if posted is not None
            else SlackMessageRef(channel_id=callback.channel_id, ts=callback.message_ts)
        )
        try:
            await self.channel.update_message(
                ref, outcome_message(self.config.node_name, title, detail)
            )
        except Exception as exc:
            # The decision is recorded; only the message refresh failed.
            log.warning("slack.outcome_update_failed error=%s", type(exc).__name__)

    async def _close_posted(self, callback: SlackCallback) -> None:
        """Retire buttons on a message whose object is no longer decidable."""
        posts = (
            self.interaction_posts
            if callback.binding.kind is SlackDecisionKind.INTERACTION
            else self.approval_posts
        )
        posted = posts.pop(callback.binding.id, None)
        ref = (
            posted.ref
            if posted is not None
            else SlackMessageRef(channel_id=callback.channel_id, ts=callback.message_ts)
        )
        try:
            await self.channel.update_message(
                ref,
                outcome_message(
                    self.config.node_name,
                    "Decision closed",
                    "Already decided, expired, or changed.",
                ),
            )
        except Exception as exc:
            log.warning("slack.close_update_failed error=%s", type(exc).__name__)

    async def _ephemeral(self, callback: SlackCallback, text: str) -> None:
        try:
            await self.channel.post_ephemeral(callback.channel_id, callback.user_id, text)
        except Exception as exc:
            log.warning("slack.ephemeral_failed error=%s", type(exc).__name__)
