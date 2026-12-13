"""Connection-bound manual approval lifecycle."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid7

from cells import json

from codex_buddy.domain.approval import (
    ApprovalAuditRecord,
    ApprovalAuditState,
    ApprovalDecision,
    ApprovalReply,
    ApprovalRequest,
)
from codex_buddy.domain.errors import ApprovalError
from codex_buddy.storage.database import Database
from codex_buddy.wire import project


log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class PendingApproval:
    """One live request; never recover or replay after disconnect."""

    id: str
    request: ApprovalRequest
    expires: float
    future: asyncio.Future[ApprovalReply]

    @property
    def turn_id(self) -> str:
        """Expose the turn binding used for cancellation."""
        return self.request.turn_id


class ApprovalBroker:
    """Own live manual decisions and delivery semantics; no database statements.

    Thread contract: every method runs on the owning event-loop thread.
    The synchronous methods are not thread-safe by design -- register,
    list_pending and decide read the running loop's clock, decide and
    abandon resolve/cancel loop futures, and all of them touch the shared
    pending map and the loop-affine audit connection. Callers on other
    threads must hand work to the loop instead of calling in directly.
    """

    def __init__(self, store: Database, timeout: int = 120):
        """Bind the audit boundary and initialize connection-local pending requests."""
        self.audit = store.approvals
        self.timeout = timeout
        self.pending: dict[str, PendingApproval] = {}
        # Optional notification seam (Slack): set by the composition root.
        # Invoked after the request is pending; failures are isolated so a
        # notification channel can never break approval registration.
        self.on_register: Callable[[PendingApproval], None] | None = None

    def register(self, request: ApprovalRequest) -> PendingApproval | None:
        """Retain one validated request subject to the pending budget."""
        if len(self.pending) >= 64:
            return None
        loop = asyncio.get_running_loop()
        item = PendingApproval(
            id=str(uuid7()),
            request=request,
            expires=loop.time() + self.timeout,
            future=loop.create_future(),
        )
        self.audit.append(item.id, request)
        self.pending[item.id] = item
        if self.on_register is not None:
            try:
                self.on_register(item)
            except Exception as exc:
                log.warning("approval.notify_failed error=%s", type(exc).__name__)
        return item

    def list_pending(self) -> list[dict[str, object]]:
        """Project exact pending payloads for authenticated operator review."""
        now = asyncio.get_running_loop().time()
        return [
            {
                "id": item.id,
                "thread_id": item.request.thread_id,
                "turn_id": item.turn_id,
                "method": item.request.method.value,
                "digest": item.request.digest,
                "params": json.loads(item.request.payload),
                "expires_in": max(0, int(item.expires - now)),
                "allowed_decisions": (
                    [ApprovalDecision.DECLINE.value]
                    if item.request.accept_error is not None
                    else [ApprovalDecision.ACCEPT.value, ApprovalDecision.DECLINE.value]
                ),
                "accept_error": item.request.accept_error,
            }
            for item in self.pending.values()
            if not item.future.done() and item.expires > now
        ]

    def decide(self, approval_id: str, digest: str, decision: ApprovalDecision) -> None:
        """Resolve exactly one matching, unexpired request."""
        item = self.pending.get(approval_id)
        if (
            not item
            or item.future.done()
            or item.expires <= asyncio.get_running_loop().time()
            or digest != item.request.digest
        ):
            raise ApprovalError("Approval expired, changed or already decided")
        reply = item.request.reply(decision)
        self.audit.record(item.id, ApprovalAuditState.DECIDED, reply.decision)
        item.future.set_result(reply)

    async def respond(self, item: PendingApproval, send):
        """Wait outside the reader; decline on timeout and never retry a send."""
        decision = None
        sending = False
        expired = False
        try:
            remaining = max(0, item.expires - asyncio.get_running_loop().time())
            try:
                reply = await asyncio.wait_for(item.future, remaining)
            except TimeoutError:
                reply = item.request.reply(ApprovalDecision.DECLINE)
                expired = True
                self.audit.record(item.id, ApprovalAuditState.EXPIRED, reply.decision)
            decision = reply.decision
            result = project(reply)
            # EXPIRED is a terminal audit state: it records why this decline
            # happened, so delivery bookkeeping must not overwrite it.
            if not expired:
                self.audit.record(item.id, ApprovalAuditState.SENDING, decision)
            sending = True
            await send(result)
            if not expired:
                self.audit.record(item.id, ApprovalAuditState.RESPONDED, decision)
        except (asyncio.CancelledError, Exception):
            self.audit.record(
                item.id,
                ApprovalAuditState.UNCERTAIN if sending else ApprovalAuditState.DISCONNECTED,
                decision,
            )
            raise
        finally:
            self.pending.pop(item.id, None)

    def abandon(self, item: PendingApproval) -> None:
        """Invalidate a request whose task was cancelled before it could start."""
        if self.pending.pop(item.id, None) is not None:
            if not item.future.done():
                item.future.cancel()
            self.audit.record(item.id, ApprovalAuditState.DISCONNECTED)

    def history(self) -> tuple[ApprovalAuditRecord, ...]:
        """Read metadata-only audit history."""
        return self.audit.history()
