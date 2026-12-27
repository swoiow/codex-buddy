"""Manual rollout pruning orchestration for managed sessions.

Order is the safety property (ADR-0007): synthesize and validate in
memory, write the new rollout, prove the App Server resumes it, and
only then rebind the session and record the prune event in one ledger
transaction. Any failure before the transaction leaves the original
binding untouched and removes the synthesized file.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from uuid import uuid7

from codex_buddy.config import Config
from codex_buddy.domain.errors import PruningError
from codex_buddy.domain.pruning import KEEP_TURNS, PruneStats, prune_rollout
from codex_buddy.domain.turns import LiveThread
from codex_buddy.runtime.rollout import codex_home, find_rollout, read_rollout, write_rollout
from codex_buddy.runtime.rpc import verify_thread_resume
from codex_buddy.services.sessions import ManagedSessions
from codex_buddy.storage.database import Database
from codex_buddy.wire import project


log = logging.getLogger(__name__)


class RolloutPruning:
    """Preview and apply rule-based pruning for one managed session."""

    def __init__(
        self,
        cfg: Config,
        store: Database,
        sessions: ManagedSessions,
        *,
        verify_resume: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        """Bind deployment config, ledger and session authority."""
        self.cfg = cfg
        self.store = store
        self.sessions = sessions
        self._verify_resume = verify_resume or (
            lambda thread_id: verify_thread_resume(cfg, thread_id)
        )

    def _eligible_thread(self, session_id: str, live: LiveThread | None) -> str:
        view = self.sessions.view(session_id, live)
        if view is None:
            raise PruningError("Unknown managed session")
        if not view.can_prune or view.thread_id is None:
            raise PruningError("Pruning requires a ready, idle session with no open work")
        return view.thread_id

    def _plan(self, thread_id: str) -> tuple[str, PruneStats, tuple[dict[str, object], ...]]:
        home = codex_home(self.cfg.codex_home)
        records = read_rollout(find_rollout(home, thread_id))
        new_thread_id = str(uuid7())
        pruned = prune_rollout(records, source_thread_id=thread_id, new_thread_id=new_thread_id)
        return new_thread_id, pruned.stats, pruned.records

    async def preview(self, session_id: str, live: LiveThread | None = None) -> dict[str, object]:
        """Compute prune statistics without writing or rebinding anything."""
        thread_id = self._eligible_thread(session_id, live)
        _, stats, _ = await asyncio.to_thread(self._plan, thread_id)
        return {
            "session_id": session_id,
            "source_thread_id": thread_id,
            "keep_turns": KEEP_TURNS,
            "estimate_method": "response-item chars/4",
            **project(stats),
        }

    async def execute(
        self,
        session_id: str,
        source_thread_id: str,
        live: LiveThread | None = None,
    ) -> dict[str, object]:
        """Prune, verify resume, then rebind and record in one transaction.

        ``source_thread_id`` is the identity the operator previewed; if
        the binding moved since, execution refuses instead of pruning a
        conversation the operator did not review.
        """
        thread_id = self._eligible_thread(session_id, live)
        if thread_id != source_thread_id:
            raise PruningError("Conversation changed since preview; preview again")
        home = codex_home(self.cfg.codex_home)
        new_thread_id, stats, records = await asyncio.to_thread(self._plan, thread_id)
        path = await asyncio.to_thread(write_rollout, home, new_thread_id, records)
        try:
            await self._verify_resume(new_thread_id)
            with self.store.transaction():
                # Re-check eligibility inside the write scope: a job that
                # queued during synthesis must not lose its thread.
                if self._eligible_thread(session_id, live) != thread_id:
                    raise PruningError("Conversation changed during pruning")
                self.store.sessions.rebind(session_id, thread_id, new_thread_id)
                self.store.pruning.record(
                    session_id=session_id,
                    source_thread_id=thread_id,
                    new_thread_id=new_thread_id,
                    stats=stats,
                )
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        log.info(
            "pruning.applied session=%s turns_pruned=%s tool_pairs=%s",
            session_id,
            stats.turns_pruned,
            stats.tool_pairs_removed,
        )
        return {
            "session_id": session_id,
            "source_thread_id": thread_id,
            "new_thread_id": new_thread_id,
            "keep_turns": KEEP_TURNS,
            "estimate_method": "response-item chars/4",
            **project(stats),
        }
