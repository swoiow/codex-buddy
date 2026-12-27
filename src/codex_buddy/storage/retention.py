"""Bounded ledger retention SQL; policy lives in services/retention.py.

Retention is housekeeping, not audit revision: only rows that are both
terminal and older than the cutoff are eligible, and anything a human may
still need to reconcile (queued, running, verifying, uncertain) is never
deleted here. See ADR-0006 for the boundary this module enforces.
"""

import json
from collections.abc import Callable
from contextlib import AbstractContextManager
from sqlite3 import Connection


# Job states whose record is finished business. Verifying is deliberately
# absent: an unreviewed completion is still owed an operator decision, and
# uncertain work is owed human reconciliation (ADR-0003).
TERMINAL_JOB_STATES = ("accepted", "failed", "cancelled")
OPEN_JOB_STATES = ("queued", "dispatching", "running", "verifying", "uncertain")
# Approval audit states with a recorded resolution. Uncertain deliveries
# stay: they are exactly the rows an operator may need to reconcile.
TERMINAL_APPROVAL_STATES = ("expired", "responded", "disconnected")


def _placeholders(values: tuple[str, ...]) -> str:
    return ",".join("?" for _ in values)


class RetentionRepository:
    """Delete terminal ledger rows older than a cutoff, nothing else."""

    def __init__(
        self,
        db: Connection,
        transaction: Callable[[], AbstractContextManager[None]],
    ) -> None:
        """Bind the shared connection; schema is owned by Database.initialize()."""
        self.db = db
        self.transaction = transaction

    def _deletable_jobs(self, cutoff: str) -> list[str]:
        """Return terminal old jobs no retained job still depends on.

        A predecessor is audit-relevant while any dependent survives, so
        eligibility is resolved leaf-first: a candidate stays while a
        dependent outside the deletable set references it. A whole old
        chain therefore prunes together, but one live dependent pins its
        entire ancestry.
        """
        candidates = {
            row["id"]
            for row in self.db.execute(
                f"SELECT id FROM jobs WHERE state IN ({_placeholders(TERMINAL_JOB_STATES)}) "
                "AND created<?",
                (*TERMINAL_JOB_STATES, cutoff),
            )
        }
        if not candidates:
            return []
        dependents: dict[str, set[str]] = {}
        for row in self.db.execute("SELECT id,dependencies,continuation_of FROM jobs"):
            try:
                dependencies = json.loads(row["dependencies"])
            except (TypeError, ValueError):
                continue
            if not isinstance(dependencies, list):
                continue
            for dependency in dependencies:
                if isinstance(dependency, str):
                    dependents.setdefault(dependency, set()).add(row["id"])
            # Continuation lineage pins its parent the same way: the
            # chain is audit history while any link survives.
            if isinstance(row["continuation_of"], str):
                dependents.setdefault(row["continuation_of"], set()).add(row["id"])
        deletable = set(candidates)
        changed = True
        while changed:
            changed = False
            for job_id in tuple(deletable):
                if dependents.get(job_id, set()) - deletable:
                    deletable.discard(job_id)
                    changed = True
        return sorted(deletable)

    def count_prunable(self, cutoff: str) -> dict[str, int]:
        """Count rows a prune at this cutoff would delete (dry run)."""
        events = self.db.execute(
            "SELECT COUNT(*) FROM events WHERE json_extract(body,'$.at')<? "
            "AND NOT EXISTS (SELECT 1 FROM jobs WHERE jobs.session=events.session "
            f"AND jobs.state IN ({_placeholders(OPEN_JOB_STATES)}))",
            (cutoff, *OPEN_JOB_STATES),
        ).fetchone()[0]
        turn_results = self.db.execute(
            "SELECT COUNT(*) FROM turn_results WHERE recorded_at IS NOT NULL AND recorded_at<?",
            (cutoff,),
        ).fetchone()[0]
        evidence = self.db.execute(
            "SELECT COUNT(*) FROM turn_evidence WHERE state!='queued' AND updated<?",
            (cutoff,),
        ).fetchone()[0]
        approvals = self.db.execute(
            f"SELECT COUNT(*) FROM approval_requests WHERE state IN "
            f"({_placeholders(TERMINAL_APPROVAL_STATES)}) "
            "AND resolved IS NOT NULL AND resolved<?",
            (*TERMINAL_APPROVAL_STATES, cutoff),
        ).fetchone()[0]
        return {
            "events": events,
            "jobs": len(self._deletable_jobs(cutoff)),
            "turn_results": turn_results,
            "turn_evidence": evidence,
            "approval_requests": approvals,
        }

    def prune(self, cutoff: str) -> dict[str, int]:
        """Delete eligible rows in one transaction; return per-table counts.

        Idempotent: a second prune at the same cutoff deletes nothing.
        Events of a session with any open job are kept regardless of age,
        so interaction-window and prior-evidence checks for live work
        never lose their durable basis to housekeeping.
        """
        with self.transaction():
            counts = {}
            cursor = self.db.execute(
                "DELETE FROM events WHERE json_extract(body,'$.at')<? "
                "AND NOT EXISTS (SELECT 1 FROM jobs WHERE jobs.session=events.session "
                f"AND jobs.state IN ({_placeholders(OPEN_JOB_STATES)}))",
                (cutoff, *OPEN_JOB_STATES),
            )
            counts["events"] = cursor.rowcount
            deletable = self._deletable_jobs(cutoff)
            if deletable:
                self.db.executemany(
                    "DELETE FROM jobs WHERE id=?", [(job_id,) for job_id in deletable]
                )
            counts["jobs"] = len(deletable)
            cursor = self.db.execute(
                "DELETE FROM turn_results WHERE recorded_at IS NOT NULL AND recorded_at<?",
                (cutoff,),
            )
            counts["turn_results"] = cursor.rowcount
            cursor = self.db.execute(
                "DELETE FROM turn_evidence WHERE state!='queued' AND updated<?",
                (cutoff,),
            )
            counts["turn_evidence"] = cursor.rowcount
            cursor = self.db.execute(
                f"DELETE FROM approval_requests WHERE state IN "
                f"({_placeholders(TERMINAL_APPROVAL_STATES)}) "
                "AND resolved IS NOT NULL AND resolved<?",
                (*TERMINAL_APPROVAL_STATES, cutoff),
            )
            counts["approval_requests"] = cursor.rowcount
        return counts
