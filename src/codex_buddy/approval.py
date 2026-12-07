"""Connection-bound manual approvals and metadata-only audit records."""

import asyncio
from dataclasses import dataclass, field
from enum import StrEnum
from hashlib import sha256
from typing import Self
from uuid import uuid7

from cells import json

from .errors import ApprovalError
from .jobs import utcnow
from .store import Store
from .wire import construct_record, encode, project


class ApprovalMethod(StrEnum):
    """The implemented native server request variants."""

    COMMAND = "item/commandExecution/requestApproval"
    FILE = "item/fileChange/requestApproval"
    PERMISSION = "item/permissions/requestApproval"


class ApprovalDecision(StrEnum):
    """Only turn-scoped accept and decline are supported."""

    ACCEPT = "accept"
    DECLINE = "decline"


def decode_path_list(value: object) -> tuple[str, ...] | None:
    """Decode a native JSON path array at ingress without coercing scalar values."""
    match value:
        case None:
            return None
        case list() as values:
            result: list[str] = []
            for path in values:
                match path:
                    case str(text) if text and "\x00" not in text:
                        result.append(text)
                    case _:
                        raise ApprovalError("Unsupported filesystem permission path")
            return tuple(result)
        case _:
            raise ApprovalError("Filesystem permission paths must be an array")


@dataclass(frozen=True, slots=True, kw_only=True)
class NetworkGrant:
    """The supported native network grant."""

    enabled: bool

    @classmethod
    def decode(cls, *, enabled: object = None) -> Self | None:
        """Decode the one supported network field, without truthiness coercion."""
        match enabled:
            case None:
                return None
            case True | False:
                return cls(enabled=enabled)
            case _:
                raise ApprovalError("Network permission requires a boolean")


@dataclass(frozen=True, slots=True, kw_only=True)
class FilesystemGrant:
    """Exact requested paths; never widen or rewrite an authorization."""

    read: tuple[str, ...] | None = None
    write: tuple[str, ...] | None = None

    @classmethod
    def decode(cls, *, read: object = None, write: object = None) -> Self:
        """Decode the supported filesystem fields at the native boundary."""
        return cls(read=decode_path_list(read), write=decode_path_list(write))

    def to_dict(self) -> dict[str, object]:
        """Omit absent native fields; Cells serializes the path tuples."""
        result = {}
        if self.read is not None:
            result["read"] = self.read
        if self.write is not None:
            result["write"] = self.write
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class PermissionGrant:
    """An explicit turn-scoped permission grant, independent of raw parameters."""

    network: NetworkGrant | None = None
    filesystem: FilesystemGrant | None = None

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Bind native permission fields by name; unknown fields are rejected."""
        return construct_record(cls.decode, data)

    @classmethod
    def decode(cls, *, network: object = None, fileSystem: object = None) -> Self:
        """Decode the supported native permission variants exactly once."""
        net = construct_record(NetworkGrant.decode, network) if network is not None else None
        fs = (
            construct_record(FilesystemGrant.decode, fileSystem) if fileSystem is not None else None
        )
        if not (net and net.enabled) and not (fs and (fs.read or fs.write)):
            raise ApprovalError("No supported permission grant; decline instead")
        return cls(network=net, filesystem=fs)

    def to_dict(self) -> dict[str, object]:
        """Map native field names and omit absent grants; Cells encodes the values."""
        result = {}
        if self.network is not None:
            result["network"] = self.network
        if self.filesystem is not None and (
            self.filesystem.read is not None or self.filesystem.write is not None
        ):
            result["fileSystem"] = self.filesystem
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalReply:
    """An already authorized decision; the transport only serializes it."""

    method: ApprovalMethod
    decision: ApprovalDecision
    grant: PermissionGrant | None = None

    def to_dict(self) -> dict[str, object]:
        """Encode the native response without session-wide grants."""
        if self.method is ApprovalMethod.PERMISSION:
            return {
                "permissions": (
                    self.grant
                    if self.decision is ApprovalDecision.ACCEPT and self.grant is not None
                    else {}
                ),
                "scope": "turn",
            }
        return {"decision": self.decision}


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
                raise ApprovalError("Invalid approval request identity")
        payload = encode(data)
        raw = payload.encode()
        if len(raw) > 32_000:
            raise ApprovalError("Approval request exceeds review budget")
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
                raise ApprovalError(self.accept_error)
            if self.method is ApprovalMethod.PERMISSION and self.grant is None:
                raise ApprovalError("No validated permission grant")
            return ApprovalReply(method=self.method, decision=decision, grant=self.grant)
        if decision is ApprovalDecision.DECLINE:
            return ApprovalReply(method=self.method, decision=decision)
        raise ApprovalError("Unsupported approval decision")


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


class ApprovalAuditState(StrEnum):
    """Durable delivery states, distinct from the native permission decision."""

    PENDING = "pending"
    DECIDED = "decided"
    EXPIRED = "expired"
    SENDING = "sending"
    RESPONDED = "responded"
    UNCERTAIN = "uncertain"
    DISCONNECTED = "disconnected"


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalAuditRecord:
    """Metadata-only persisted audit record; no raw request or live future."""

    id: str
    thread_id: str
    turn_id: str
    method: ApprovalMethod
    digest: str
    state: ApprovalAuditState
    decision: ApprovalDecision | None
    created: str
    resolved: str | None


class ApprovalAuditRepository:
    """Own metadata storage, SQL transitions and restart recovery."""

    def __init__(self, store: Store):
        """Initialize audit persistence and invalidate non-replayable requests."""
        self.db = store.db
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

    def append(self, approval_id: str, request: ApprovalRequest) -> None:
        """Persist only metadata, never raw permission parameters."""
        with self.db:
            self.db.execute(
                "INSERT INTO approval_requests VALUES(?,?,?,?,?,'pending',NULL,?,NULL)",
                (
                    approval_id,
                    request.thread_id,
                    request.turn_id,
                    request.method.value,
                    request.digest,
                    utcnow(),
                ),
            )

    def record(
        self, approval_id: str, state: ApprovalAuditState, decision: ApprovalDecision | None = None
    ) -> None:
        """Persist the transition requested by the broker."""
        with self.db:
            self.db.execute(
                "UPDATE approval_requests SET state=?,decision=COALESCE(?,decision),"
                "resolved=? WHERE id=?",
                (
                    state.value,
                    decision.value if decision is not None else None,
                    utcnow(),
                    approval_id,
                ),
            )

    def history(self) -> tuple[ApprovalAuditRecord, ...]:
        """Read bounded audit metadata with explicit state and decision types."""
        return tuple(
            ApprovalAuditRecord(
                id=row["id"],
                thread_id=row["thread_id"],
                turn_id=row["turn_id"],
                method=ApprovalMethod(row["method"]),
                digest=row["digest"],
                state=ApprovalAuditState(row["state"]),
                decision=ApprovalDecision(row["decision"]) if row["decision"] is not None else None,
                created=row["created"],
                resolved=row["resolved"],
            )
            for row in self.db.execute(
                "SELECT * FROM approval_requests ORDER BY created DESC LIMIT 200"
            )
        )


class ApprovalBroker:
    """Own live manual decisions and delivery semantics; no database statements."""

    def __init__(self, store: Store, timeout: int = 120):
        """Bind the audit boundary and initialize connection-local pending requests."""
        self.audit = ApprovalAuditRepository(store)
        self.timeout = timeout
        self.pending: dict[str, PendingApproval] = {}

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
            raise ApprovalError("Approval expired, changed or already decided")
        reply = item.request.reply(decision)
        self.audit.record(item.id, ApprovalAuditState.DECIDED, reply.decision)
        item.future.set_result(reply)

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
                self.audit.record(item.id, ApprovalAuditState.EXPIRED, reply.decision)
            decision = reply.decision
            result = project(reply)
            self.audit.record(item.id, ApprovalAuditState.SENDING, decision)
            sending = True
            await send(result)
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
