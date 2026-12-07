"""Shared persisted turn evidence contract, independent of the ledger and runtime adapter."""

from dataclasses import dataclass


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
