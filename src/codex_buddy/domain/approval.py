"""Native approval and audit contracts."""

from dataclasses import dataclass, field
from enum import StrEnum
from hashlib import sha256
from typing import Self

from codex_buddy.domain.errors import ApprovalError
from codex_buddy.wire import construct_record, encode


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
            elif not isinstance(available, list) or "accept" not in available:
                # Fail closed, like every other unsupported shape in this
                # decoder: a request that does not explicitly offer accept
                # (including one that omits availableDecisions entirely) is
                # decline-only, never accept-capable by default.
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
