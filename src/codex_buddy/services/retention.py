"""Ledger retention policy: bounded growth without revising the audit.

The ledger is the audit record (ADR-0003), so retention deletes only
terminal rows older than the configured window and never touches open,
verifying or uncertain work. This module owns the policy (window,
cutoff, logging); storage/retention.py owns the SQL. See ADR-0006.
"""

import logging
from datetime import UTC, datetime, timedelta

from codex_buddy.storage.database import Database


log = logging.getLogger(__name__)


def retention_cutoff(days: int, now: datetime | None = None) -> str:
    """Return the ISO cutoff before which terminal rows are prunable."""
    moment = now if now is not None else datetime.now(UTC)
    return (moment - timedelta(days=days)).isoformat()


def prune_ledger(
    store: Database, retention_days: int, *, now: datetime | None = None
) -> dict[str, int]:
    """Prune once and log counts; a zero window keeps everything.

    Counts are logged even when nothing was deleted, so an operator can
    distinguish "retention ran and found nothing" from "retention never
    ran" in the startup log.
    """
    if retention_days == 0:
        log.info("retention.disabled detail=retention_days=0 keeps all ledger rows")
        return {}
    cutoff = retention_cutoff(retention_days, now)
    counts = store.retention.prune(cutoff)
    log.info(
        "retention.pruned days=%s cutoff=%s %s",
        retention_days,
        cutoff,
        " ".join(f"{table}={count}" for table, count in counts.items()),
    )
    return counts
