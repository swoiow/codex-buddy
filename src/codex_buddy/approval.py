"""Connection-bound manual approvals and metadata-only audit records."""

import asyncio
from dataclasses import dataclass, field
from enum import StrEnum
from hashlib import sha256
from typing import Self
from uuid import uuid7

from cells import json

from .jobs import utcnow
from .store import encode


class ApprovalMethod(StrEnum):
    """The implemented native server request variants."""

    COMMAND = "item/commandExecution/requestApproval"
    FILE = "item/fileChange/requestApproval"
    PERMISSION = "item/permissions/requestApproval"


class ApprovalDecision(StrEnum):
    """Only turn-scoped accept and decline are supported."""

    ACCEPT = "accept"
    DECLINE = "decline"


def _paths(value: object) -> tuple[str, ...] | None:
    """Decode an optional native read/write path list without rewriting paths."""
    if value is None:
        return None
    if not isinstance(value, list) or any(
        not isinstance(path, str) or not path or "\x00" in path for path in value
    ):
        raise ValueError("Unsupported filesystem permission paths")
    return tuple(value)


@dataclass(frozen=True, slots=True, kw_only=True)
class PermissionGrant:
    """Supported turn-scoped permission subset, detached from the wire payload."""

    network_enabled: bool | None = None
    read: tuple[str, ...] | None = None
    write: tuple[str, ...] | None = None

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode supported fields; never echo unknown permission structures."""
        if not isinstance(data, dict) or not data or data.keys() - {"network", "fileSystem"}:
            raise ValueError("Unsupported permission profile; decline instead")
        network = data.get("network")
        filesystem = data.get("fileSystem")
        enabled = None
        read = write = None
        if network is not None:
            if not isinstance(network, dict) or network.keys() - {"enabled"}:
                raise ValueError("Unsupported network permissions")
            enabled = network.get("enabled")
            if enabled is not None and type(enabled) is not bool:
                raise ValueError("Network permission requires a boolean")
        if filesystem is not None:
            if not isinstance(filesystem, dict) or filesystem.keys() - {"read", "write"}:
                raise ValueError("Unsupported filesystem permissions")
            read, write = _paths(filesystem.get("read")), _paths(filesystem.get("write"))
        if enabled is not True and not read and not write:
            raise ValueError("No supported permission grant; decline instead")
        return cls(network_enabled=enabled, read=read, write=write)

    def to_payload(self) -> dict[str, object]:
        """Serialize only the validated permission fields without adding privileges."""
        result = {}
        if self.network_enabled is not None:
            result["network"] = {"enabled": self.network_enabled}
        if self.read is not None or self.write is not None:
            filesystem = {}
            if self.read is not None:
                filesystem["read"] = list(self.read)
            if self.write is not None:
                filesystem["write"] = list(self.write)
            result["fileSystem"] = filesystem
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalReply:
    """An already authorized decision; the transport only serializes it."""

    method: ApprovalMethod
    decision: ApprovalDecision
    grant: PermissionGrant | None = None

    def to_payload(self) -> dict[str, object]:
        """Encode the native response without session-wide grants."""
        if self.method is ApprovalMethod.PERMISSION:
            return {
                "permissions": (
                    self.grant.to_payload()
                    if self.decision is ApprovalDecision.ACCEPT and self.grant is not None
                    else {}
                ),
                "scope": "turn",
            }
        return {"decision": self.decision.value}


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalRequest:
    """Validated connection-bound request and immutable review snapshot."""

    method: ApprovalMethod
    thread_id: str
    turn_id: str
    payload: str = field(repr=False)
    digest: str
    grant: PermissionGrant | None = field(default=None, repr=False)
    accept_error: str | None = None

    @classmethod
    def from_payload(cls, method: ApprovalMethod, data: object, thread_id: str | None) -> Self:
        """Decode once at ingress; unsupported grants remain decline-only."""
        match data:
            case {"threadId": str(owner), "turnId": str(turn)} if (
                owner and turn and owner == thread_id
            ):
                pass
            case _:
                raise ValueError("Invalid approval request identity")
        payload = encode(data)
        raw = payload.encode()
        if len(raw) > 32_000:
            raise ValueError("Approval request exceeds review budget")
        grant = None
        error = None
        if method is ApprovalMethod.PERMISSION:
            try:
                grant = PermissionGrant.from_payload(data.get("permissions"))
            except ValueError as exc:
                error = str(exc)
        else:
            available = data.get("availableDecisions")
            if method is ApprovalMethod.FILE and data.get("grantRoot") is not None:
                error = "Session-wide file grants are not supported"
            elif available is not None and (
                not isinstance(available, list) or "accept" not in available
            ):
                error = "Accept is not available for this request"
        return cls(
            method=method,
            thread_id=owner,
            turn_id=turn,
            payload=payload,
            digest=sha256(raw).hexdigest(),
            grant=grant,
            accept_error=error,
        )

    def reply(self, decision: ApprovalDecision) -> ApprovalReply:
        """Resolve the request using prevalidated facts, never raw JSON."""
        if decision is ApprovalDecision.ACCEPT:
            if self.accept_error is not None:
                raise ValueError(self.accept_error)
            if self.method is ApprovalMethod.PERMISSION and self.grant is None:
                raise ValueError("No validated permission grant")
            return ApprovalReply(method=self.method, decision=decision, grant=self.grant)
        if decision is ApprovalDecision.DECLINE:
            return ApprovalReply(method=self.method, decision=decision)
        raise ValueError("Unsupported approval decision")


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
    """Own manual decisions without blocking the transport reader."""

    def __init__(self, store, timeout=120):
        """Initialize the audit ledger and invalidate prior pending requests."""
        self.db = store.db
        self.timeout = timeout
        self.pending: dict[str, PendingApproval] = {}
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
        with self.db:
            self.db.execute(
                "INSERT INTO approval_requests VALUES(?,?,?,?,?,'pending',NULL,?,NULL)",
                (
                    item.id,
                    request.thread_id,
                    request.turn_id,
                    request.method.value,
                    request.digest,
                    utcnow(),
                ),
            )
        self.pending[item.id] = item
        return item

    def list_pending(self):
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
            raise ValueError("Approval expired, changed or already decided")
        reply = item.request.reply(decision)
        self._record(item, "decided", reply.decision.value)
        item.future.set_result(reply)

    def _record(self, item: PendingApproval, state: str, decision: str | None = None):
        with self.db:
            self.db.execute(
                "UPDATE approval_requests SET state=?,decision=COALESCE(?,decision),"
                "resolved=? WHERE id=?",
                (state, decision, utcnow(), item.id),
            )

    async def respond(self, item: PendingApproval, send):
        """Wait outside the reader; decline on timeout and never retry a send."""
        decision = None
        sending = False
        try:
            remaining = max(0, item.expires - asyncio.get_running_loop().time())
            try:
                reply = await asyncio.wait_for(item.future, remaining)
            except TimeoutError:
                reply = item.request.reply(ApprovalDecision.DECLINE)
                self._record(item, "expired", reply.decision.value)
            decision = reply.decision.value
            result = reply.to_payload()
            self._record(item, "sending", decision)
            sending = True
            await send(result)
            self._record(item, "responded", decision)
        except (asyncio.CancelledError, Exception):
            self._record(item, "uncertain" if sending else "disconnected", decision)
            raise
        finally:
            self.pending.pop(item.id, None)

    def abandon(self, item: PendingApproval) -> None:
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
