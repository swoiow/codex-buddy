"""Read managed conversation history from the existing ledger and turn evidence."""

from codex_buddy.domain.conversations import (
    ConversationCursor,
    ConversationEntry,
    ConversationHistoryPage,
    ConversationHistoryRequest,
)
from codex_buddy.domain.errors import InputError
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.storage.database import Database


class ConversationHistory:
    """Apply ownership and pagination within one read snapshot.

    Capture/redaction policy stays with TurnEvidence, the single owner of
    that rule; this service only reads evidence through it.
    """

    def __init__(self, store: Database, evidence: TurnEvidence) -> None:
        """Bind repositories to the transaction owner and evidence to its service."""
        self.transaction = store.transaction
        self.sessions = store.sessions
        self.jobs = store.jobs
        self.evidence = evidence

    def read(
        self,
        request: ConversationHistoryRequest,
        *,
        capture_text: bool,
    ) -> ConversationHistoryPage | None:
        """Return a managed session page, or None when that identity is unknown."""
        with self.transaction():
            session = self.sessions.get(str(request.session_id))
            if session is None:
                return None
            if request.cursor is not None and (
                request.cursor.session_id != request.session_id
                or request.cursor.thread_id != session.thread_id
            ):
                raise InputError("History cursor binding changed")
            records = (
                self.jobs.conversation(session.thread_id, request.limit + 1, request.cursor)
                if session.thread_id is not None
                else ()
            )
            selected = records[: request.limit]
            entries = []
            for job in reversed(selected):
                runtime = (
                    self.evidence.read(job.session, job.turn, capture_text=capture_text)
                    if job.turn is not None
                    else None
                )
                entries.append(ConversationEntry(job=job, runtime=runtime))
            oldest = selected[-1] if selected else None
            next_cursor = (
                ConversationCursor(
                    session_id=request.session_id,
                    thread_id=oldest.session,
                    created=oldest.created,
                    job_id=oldest.id,
                ).encode()
                if len(records) > request.limit and oldest is not None
                else None
            )
            return ConversationHistoryPage(
                session_id=request.session_id,
                thread_id=session.thread_id,
                capture_text=capture_text,
                entries=tuple(entries),
                next_cursor=next_cursor,
            )
