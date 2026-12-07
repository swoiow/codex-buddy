"""Bounded history projection, separate from human job acceptance."""

import asyncio
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Protocol

from .errors import (
    EvidenceUnavailable,
    RuntimeProtocolError,
    RuntimeRejected,
    RuntimeTransportError,
)
from .jobs import utcnow
from .store import Store
from .wire import project


class HistoryClient(Protocol):
    """Read native history for one owned thread."""

    thread: str

    async def request(self, method: str, params: dict[str, object]) -> object:
        """Request one page from the native runtime."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class HistoryProjection:
    """Bounded verified native history projection."""

    state: str
    item_id: str | None
    selection: str | None
    text: str | None
    digest: str | None
    truncated: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class EvidenceRecord:
    """Restored terminal-turn evidence, not a business acceptance decision."""

    thread_id: str
    turn_id: str
    turn_status: str
    state: str
    item_id: str | None
    selection: str | None
    text: str | None
    digest: str | None
    truncated: int
    updated: str


async def read_history(
    rpc: HistoryClient, turn_id: str, *, max_pages: int = 8
) -> HistoryProjection:
    """Read persisted assistant output for one exact turn, with bounded pagination."""
    cursor = None
    cursors = set()
    seen = set()
    last = None
    final = None
    complete = False
    for _ in range(max_pages):
        params = {"threadId": rpc.thread, "turnId": turn_id, "limit": 64}
        if cursor:
            params["cursor"] = cursor
        page = await rpc.request("thread/items/list", params)
        if not isinstance(page, dict) or not isinstance(page.get("data"), list):
            raise EvidenceUnavailable("Invalid history page")
        for entry in page["data"]:
            if not isinstance(entry, dict):
                raise EvidenceUnavailable("Invalid history entry")
            if "item" in entry:
                if entry.get("turnId") != turn_id:
                    raise EvidenceUnavailable("History returned a different turn")
                item = entry["item"]
            else:
                # Legacy servers return bare items after the explicit turn filter.
                item = entry
            if not isinstance(item, dict):
                raise EvidenceUnavailable("Invalid history item")
            item_id = item.get("id")
            if not isinstance(item_id, str) or not item_id:
                raise EvidenceUnavailable("Invalid history item identifier")
            if item_id in seen:
                continue
            seen.add(item_id)
            if item.get("type") == "agentMessage" and isinstance(item.get("text"), str):
                if not item["text"].strip():
                    continue
                last = item
                if item.get("phase") in ("final_answer", "finalAnswer"):
                    final = item
        cursor = page.get("nextCursor")
        if cursor is None:
            complete = True
            break
        if not isinstance(cursor, str) or not cursor or cursor in cursors:
            raise EvidenceUnavailable("Invalid or repeated history cursor")
        cursors.add(cursor)
    selected = final or last
    text = selected["text"] if selected else None
    return HistoryProjection(
        state="complete" if complete else "partial",
        item_id=selected["id"] if selected else None,
        selection="final_answer" if final else "last_agent_message" if last else None,
        text=text[:16000] if text is not None else None,
        digest=sha256(text.encode()).hexdigest() if text is not None else None,
        truncated=text is not None and len(text) > 16000,
    )


async def read_turn_evidence(
    rpc: HistoryClient, turn_id: str, *, max_pages: int = 8
) -> dict[str, object]:
    """Expose a wire projection of the bounded history for external consumers."""
    return project(await read_history(rpc, turn_id, max_pages=max_pages))


class EvidenceRepository:
    """Own evidence SQL, row restoration and durable write operations."""

    def __init__(self, store: Store) -> None:
        """Initialize projection storage and invalidate unfinished reads."""
        self.db = store.db
        with self.db:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS turn_evidence (
                    thread_id TEXT NOT NULL, turn_id TEXT NOT NULL, turn_status TEXT NOT NULL,
                    state TEXT NOT NULL, item_id TEXT, selection TEXT, text TEXT, digest TEXT,
                    truncated INTEGER NOT NULL DEFAULT 0, updated TEXT NOT NULL,
                    PRIMARY KEY(thread_id,turn_id)
                )
            """)
            self.db.execute(
                "UPDATE turn_evidence SET state='unavailable',updated=? WHERE state='queued'",
                (utcnow(),),
            )

    def register(self, thread_id: str, turn_id: str, status: str, capture_text: bool) -> bool:
        """Register an observed terminal turn once; queue only with capture consent."""
        with self.db:
            result = self.db.execute(
                "INSERT OR IGNORE INTO turn_evidence("
                "thread_id,turn_id,turn_status,state,updated) VALUES(?,?,?,?,?)",
                (thread_id, turn_id, status, "queued" if capture_text else "disabled", utcnow()),
            )
        return capture_text and result.rowcount == 1

    def get(self, thread_id: str, turn_id: str) -> EvidenceRecord | None:
        """Restore one persisted projection without applying service capture policy."""
        row = self.db.execute(
            "SELECT * FROM turn_evidence WHERE thread_id=? AND turn_id=?",
            (thread_id, turn_id),
        ).fetchone()
        if row is None:
            return None
        return EvidenceRecord(**dict(row))

    def unavailable(self, thread_id: str, turn_id: str) -> None:
        """Mark a failed or abandoned read without inventing assistant output."""
        with self.db:
            self.db.execute(
                "UPDATE turn_evidence SET state='unavailable',updated=? "
                "WHERE thread_id=? AND turn_id=? AND state='queued'",
                (utcnow(), thread_id, turn_id),
            )

    def disconnect(self, thread_id: str) -> None:
        """Mark all unfinished projections on a disconnected thread unavailable."""
        with self.db:
            self.db.execute(
                "UPDATE turn_evidence SET state='unavailable',updated=? "
                "WHERE thread_id=? AND state='queued'",
                (utcnow(), thread_id),
            )

    def complete(self, thread_id: str, turn_id: str, result: HistoryProjection) -> None:
        """Persist the completed projection only while its read is still queued."""
        with self.db:
            self.db.execute(
                "UPDATE turn_evidence SET state=?,item_id=?,selection=?,text=?,digest=?,"
                "truncated=?,updated=? WHERE thread_id=? AND turn_id=? AND state='queued'",
                (
                    result.state,
                    result.item_id,
                    result.selection,
                    result.text,
                    result.digest,
                    int(result.truncated),
                    utcnow(),
                    thread_id,
                    turn_id,
                ),
            )


class TurnEvidence:
    """Apply runtime evidence and capture policy without owning SQL."""

    def __init__(self, store: Store) -> None:
        """Bind the persistence adapter."""
        self.repository = EvidenceRepository(store)

    def register(self, thread_id: str, turn_id: str, status: str, capture_text: bool) -> bool:
        """Register the observed terminal turn and its capture consent."""
        return self.repository.register(thread_id, turn_id, status, capture_text)

    def read(
        self, thread_id: str, turn_id: str, *, capture_text: bool = False
    ) -> EvidenceRecord | None:
        """Read typed evidence with text redacted when capture is disabled."""
        record = self.repository.get(thread_id, turn_id)
        if record is not None and not capture_text:
            return replace(record, text=None)
        return record

    def get(
        self, thread_id: str, turn_id: str, *, capture_text: bool = False
    ) -> dict[str, object] | None:
        """Project the existing HTTP/legacy consumer shape."""
        record = self.read(thread_id, turn_id, capture_text=capture_text)
        return project(record) if record is not None else None

    def unavailable(self, thread_id: str, turn_id: str) -> None:
        """Mark an unprovable projection unavailable."""
        self.repository.unavailable(thread_id, turn_id)

    def disconnect(self, thread_id: str) -> None:
        """Invalidate the unfinished evidence reads on this connection."""
        self.repository.disconnect(thread_id)

    async def project(self, rpc: HistoryClient, turn_id: str) -> None:
        """Read native evidence and propagate unexpected faults."""
        try:
            result = await read_history(rpc, turn_id)
        except asyncio.CancelledError:
            self.unavailable(rpc.thread, turn_id)
            raise
        except (EvidenceUnavailable, RuntimeProtocolError, RuntimeRejected, RuntimeTransportError):
            self.unavailable(rpc.thread, turn_id)
            return
        self.repository.complete(rpc.thread, turn_id, result)


async def project_completed_turns(
    rpc: HistoryClient, evidence: TurnEvidence, queue: asyncio.Queue[str]
) -> None:
    """Process bounded history reads with one worker per connection."""
    while True:
        turn_id = await queue.get()
        try:
            await evidence.project(rpc, turn_id)
        finally:
            queue.task_done()
