"""Read managed conversation history from the existing ledger and turn evidence."""

from dataclasses import replace

from codex_buddy.domain.conversations import (
    ConversationCursor,
    ConversationEntry,
    ConversationHistoryPage,
    ConversationHistoryRequest,
)
from codex_buddy.domain.errors import InputError
from codex_buddy.storage.database import Database
from codex_buddy.storage.evidence import EvidenceRepository
from codex_buddy.storage.jobs import JobRepository
from codex_buddy.storage.sessions import SessionRepository


class ConversationHistory:
    """Apply ownership, pagination and capture policy within one read snapshot."""

    def __init__(self, store: Database) -> None:
        """Bind repositories to the existing application's transaction owner."""
        self.transaction = store.transaction
        self.sessions = SessionRepository(store)
        self.jobs = JobRepository(store)
        self.evidence = EvidenceRepository(store)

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
                runtime = self.evidence.get(job.session, job.turn) if job.turn is not None else None
                if runtime is not None and not capture_text:
                    runtime = replace(runtime, text=None)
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
