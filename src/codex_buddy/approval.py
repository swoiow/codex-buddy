"""Connection-bound manual approvals and metadata-only audit records."""

import asyncio
from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid7

from cells import json

from .jobs import utcnow
from .store import encode


COMMAND_APPROVAL = "item/commandExecution/requestApproval"
FILE_APPROVAL = "item/fileChange/requestApproval"
PERMISSION_APPROVAL = "item/permissions/requestApproval"
APPROVAL_METHODS = frozenset({COMMAND_APPROVAL, FILE_APPROVAL, PERMISSION_APPROVAL})


def approval_response(method, params, decision):
    """Encode single-turn approval; never grant session-wide permissions."""
    if method not in APPROVAL_METHODS or decision not in ("accept", "decline"):
        raise ValueError("Unsupported approval")
    if method != PERMISSION_APPROVAL:
        if decision == "accept":
            if method == FILE_APPROVAL and params.get("grantRoot") is not None:
                raise ValueError("Session-wide file grants are not supported")
            available = params.get("availableDecisions")
            if available is not None and (
                not isinstance(available, list) or "accept" not in available
            ):
                raise ValueError("Accept is not available for this request")
        return {"decision": decision}
    if decision == "decline":
        return {"permissions": {}, "scope": "turn"}
    permissions = params.get("permissions")
    if (
        not isinstance(permissions, dict)
        or not permissions
        or set(permissions) - {"network", "fileSystem"}
        or any(not isinstance(value, dict) for value in permissions.values())
    ):
        raise ValueError("Unsupported permission profile; decline instead")
    return {"permissions": permissions, "scope": "turn"}


@dataclass
class PendingApproval:
    """One live request; never recover or replay after disconnect."""

    id: str
    method: str
    thread_id: str
    turn_id: str
    payload: str
    digest: str
    expires: float
    future: asyncio.Future


class ApprovalBroker:
    """Own manual decisions without blocking the transport reader."""

    def __init__(self, store, timeout=120):
        """Initialize the audit ledger and invalidate prior pending requests."""
        self.db = store.db
        self.timeout = timeout
        self.pending = {}
        with self.db:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS approval_requests (
                    id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, turn_id TEXT NOT NULL,
                    method TEXT NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL,
                    decision TEXT, created TEXT NOT NULL, resolved TEXT
                )
            """)
            self.db.execute(
                "UPDATE approval_requests SET state='disconnected', resolved=? "
                "WHERE state IN ('pending','decided')",
                (utcnow(),),
            )
            self.db.execute(
                "UPDATE approval_requests SET state='uncertain', resolved=? WHERE state='sending'",
                (utcnow(),),
            )

    def register(self, method, params, thread_id):
        """Capture bounded exact parameters for review, or refuse the request."""
        if (
            not isinstance(thread_id, str)
            or not thread_id
            or method not in APPROVAL_METHODS
            or not isinstance(params, dict)
            or params.get("threadId") != thread_id
            or not isinstance(params.get("turnId"), str)
            or not params["turnId"]
            or len(self.pending) >= 64
        ):
            return None
        payload = encode(params)
        if len(payload.encode()) > 32_000:
            return None
        loop = asyncio.get_running_loop()
        item = PendingApproval(
            str(uuid7()),
            method,
            thread_id,
            params["turnId"],
            payload,
            sha256(payload.encode()).hexdigest(),
            loop.time() + self.timeout,
            loop.create_future(),
        )
        with self.db:
            self.db.execute(
                "INSERT INTO approval_requests VALUES(?,?,?,?,?,'pending',NULL,?,NULL)",
                (item.id, thread_id, item.turn_id, method, item.digest, utcnow()),
            )
        self.pending[item.id] = item
        return item

    def list_pending(self):
        """Project exact pending payloads for authenticated operator review."""
        now = asyncio.get_running_loop().time()
        return [
            {
                "id": item.id,
                "thread_id": item.thread_id,
                "turn_id": item.turn_id,
                "method": item.method,
                "digest": item.digest,
                "params": json.loads(item.payload),
                "expires_in": max(0, int(item.expires - now)),
            }
            for item in self.pending.values()
            if not item.future.done() and item.expires > now
        ]

    def decide(self, approval_id, digest, decision):
        """Resolve exactly one matching, unexpired request."""
        item = self.pending.get(approval_id)
        if (
            not item
            or item.future.done()
            or item.expires <= asyncio.get_running_loop().time()
            or digest != item.digest
        ):
            raise ValueError("Approval expired, changed or already decided")
        approval_response(item.method, json.loads(item.payload), decision)
        self._record(item, "decided", decision)
        item.future.set_result(decision)

    def _record(self, item, state, decision=None):
        with self.db:
            self.db.execute(
                "UPDATE approval_requests SET state=?,decision=COALESCE(?,decision),"
                "resolved=? WHERE id=?",
                (state, decision, utcnow(), item.id),
            )

    async def respond(self, item, send):
        """Wait outside the reader; decline on timeout and never retry a send."""
        decision = None
        sending = False
        try:
            remaining = max(0, item.expires - asyncio.get_running_loop().time())
            try:
                decision = await asyncio.wait_for(item.future, remaining)
            except TimeoutError:
                decision = "decline"
                self._record(item, "expired", decision)
            result = approval_response(item.method, json.loads(item.payload), decision)
            self._record(item, "sending", decision)
            sending = True
            await send(result)
            self._record(item, "responded", decision)
        except (asyncio.CancelledError, Exception):
            self._record(item, "uncertain" if sending else "disconnected", decision)
            raise
        finally:
            self.pending.pop(item.id, None)

    def abandon(self, item):
        """Invalidate a request whose task was cancelled before it could start."""
        if self.pending.pop(item.id, None) is not None:
            if not item.future.done():
                item.future.cancel()
            self._record(item, "disconnected")

    def history(self):
        """Return recent decision metadata without raw approval parameters."""
        return [
            dict(row)
            for row in self.db.execute(
                "SELECT * FROM approval_requests ORDER BY created DESC LIMIT 200"
            )
        ]
