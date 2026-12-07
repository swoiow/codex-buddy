"""Bounded turn evidence contracts."""

from dataclasses import dataclass
from typing import Protocol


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
