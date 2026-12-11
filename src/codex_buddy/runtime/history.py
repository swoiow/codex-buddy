"""Native history pagination and evidence projection."""

from hashlib import sha256

from codex_buddy.domain.evidence import HistoryClient, HistoryProjection
from codex_buddy.runtime.errors import EvidenceUnavailable
from codex_buddy.wire import project


async def read_history(
    rpc: HistoryClient,
    turn_id: str,
    *,
    max_pages: int = 8,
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
        if len(page["data"]) > 64:
            # Same per-page bound the model catalog enforces: the requested
            # limit is a contract, not a hint a misbehaving server may exceed.
            raise EvidenceUnavailable("History page exceeds limit")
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
    rpc: HistoryClient,
    turn_id: str,
    *,
    max_pages: int = 8,
) -> dict[str, object]:
    """Expose a wire projection of the bounded history for external consumers."""
    return project(await read_history(rpc, turn_id, max_pages=max_pages))
