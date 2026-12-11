"""Turn evidence capture and projection policy."""

import asyncio
from dataclasses import replace

from codex_buddy.domain.evidence import EvidenceRecord, HistoryClient
from codex_buddy.runtime.errors import (
    EvidenceUnavailable,
    RuntimeProtocolError,
    RuntimeRejected,
    RuntimeTransportError,
)
from codex_buddy.runtime.history import read_history
from codex_buddy.storage.database import Database
from codex_buddy.wire import project


class TurnEvidence:
    """Apply runtime evidence and capture policy without owning SQL."""

    def __init__(self, store: Database) -> None:
        """Bind the persistence adapter."""
        self.repository = store.evidence

    def register(self, thread_id: str, turn_id: str, status: str, capture_text: bool) -> bool:
        """Register the observed terminal turn and its capture consent."""
        return self.repository.register(thread_id, turn_id, status, capture_text)

    def read(
        self,
        thread_id: str,
        turn_id: str,
        *,
        capture_text: bool = False,
    ) -> EvidenceRecord | None:
        """Read typed evidence with text redacted when capture is disabled."""
        try:
            record = self.repository.get(thread_id, turn_id)
        except ValueError as exc:
            # Domain record validation speaks plain ValueError; restoration
            # failure is classified here, at the evidence boundary, with the
            # same message and semantics it always carried.
            raise EvidenceUnavailable(str(exc)) from exc
        if record is not None and not capture_text:
            return replace(record, text=None)
        return record

    def get(
        self,
        thread_id: str,
        turn_id: str,
        *,
        capture_text: bool = False,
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
    rpc: HistoryClient,
    evidence: TurnEvidence,
    queue: asyncio.Queue[str],
) -> None:
    """Process bounded history reads with one worker per connection."""
    while True:
        turn_id = await queue.get()
        try:
            await evidence.project(rpc, turn_id)
        finally:
            queue.task_done()
