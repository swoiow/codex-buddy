"""Bounded reads of the Buddy ledger for one managed conversation."""

import base64
import binascii
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from cells import json

from codex_buddy.domain.errors import InputError
from codex_buddy.domain.evidence import EvidenceRecord
from codex_buddy.domain.jobs import JobRecord
from codex_buddy.wire import encode


@dataclass(frozen=True, slots=True, kw_only=True)
class ConversationCursor:
    """An exclusive ledger boundary bound to its managed session and thread."""

    session_id: UUID
    thread_id: str
    created: str
    job_id: UUID

    def encode(self) -> str:
        """Return an opaque URL-safe token for the next older page."""
        payload = encode([1, self.session_id, self.thread_id, self.created, self.job_id])
        return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")

    @classmethod
    def decode(cls, token: str) -> "ConversationCursor":
        """Reject malformed or unsupported external cursor payloads."""
        if not token or len(token) > 2048:
            raise InputError("Invalid history cursor")
        try:
            raw = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
            data = json.loads(raw.decode())
            if (
                not isinstance(data, list)
                or len(data) != 5
                or type(data[0]) is not int
                or data[0] != 1
                or any(not isinstance(value, str) or not value for value in data[1:])
            ):
                raise ValueError("Invalid cursor fields")
            datetime.fromisoformat(data[3])
            return cls(
                session_id=UUID(data[1]), thread_id=data[2], created=data[3], job_id=UUID(data[4])
            )
        except (ValueError, TypeError, binascii.Error) as exc:
            raise InputError("Invalid history cursor") from exc


@dataclass(frozen=True, slots=True, kw_only=True)
class ConversationHistoryRequest:
    """Validated bounded history query; no native discovery authority is implied."""

    session_id: UUID
    limit: int
    cursor: ConversationCursor | None

    @classmethod
    def from_params(
        cls,
        session_id: str,
        limit: str = "30",
        cursor: str | None = None,
    ) -> "ConversationHistoryRequest":
        """Decode the HTTP path and singleton query values without silent coercion."""
        try:
            key = UUID(session_id)
            if not limit.isascii() or not limit.isdecimal() or not 1 <= int(limit) <= 50:
                raise ValueError("Invalid page size")
            boundary = ConversationCursor.decode(cursor) if cursor is not None else None
            if boundary is not None and boundary.session_id != key:
                raise ValueError("Cursor belongs to another session")
            return cls(session_id=key, limit=int(limit), cursor=boundary)
        except (ValueError, TypeError) as exc:
            raise InputError("Invalid history query") from exc


@dataclass(frozen=True, slots=True, kw_only=True)
class ConversationEntry:
    """A ledger job paired only with evidence for its exact native turn."""

    job: JobRecord
    runtime: EvidenceRecord | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ConversationHistoryPage:
    """One chronological display page and an optional older-page boundary."""

    session_id: UUID
    thread_id: str | None
    capture_text: bool
    entries: tuple[ConversationEntry, ...]
    next_cursor: str | None
