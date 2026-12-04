"""Bounded history projection, separate from human job acceptance."""

import asyncio
from hashlib import sha256

from .jobs import utcnow


async def read_turn_evidence(rpc, turn_id, *, max_pages=8):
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
            raise ValueError("Invalid history page")
        for entry in page["data"]:
            if not isinstance(entry, dict):
                raise ValueError("Invalid history entry")
            if "item" in entry:
                if entry.get("turnId") != turn_id:
                    raise ValueError("History returned a different turn")
                item = entry["item"]
            else:
                # Legacy servers return bare items after the explicit turn filter.
                item = entry
            if not isinstance(item, dict):
                raise ValueError("Invalid history item")
            item_id = item.get("id")
            if not isinstance(item_id, str) or not item_id:
                raise ValueError("Invalid history item identifier")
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
            raise ValueError("Invalid or repeated history cursor")
        cursors.add(cursor)
    selected = final or last
    text = selected["text"] if selected else None
    return {
        "state": "complete" if complete else "partial",
        "item_id": selected["id"] if selected else None,
        "selection": "final_answer" if final else "last_agent_message" if last else None,
        "text": text[:16000] if text is not None else None,
        "digest": sha256(text.encode()).hexdigest() if text is not None else None,
        "truncated": text is not None and len(text) > 16000,
    }


class TurnEvidence:
    """Persist runtime evidence without changing the Jobs acceptance state."""

    def __init__(self, store):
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

    def register(self, thread_id, turn_id, status, capture_text):
        """Register an observed terminal turn once; queue only with capture consent."""
        with self.db:
            result = self.db.execute(
                "INSERT OR IGNORE INTO turn_evidence("
                "thread_id,turn_id,turn_status,state,updated) VALUES(?,?,?,?,?)",
                (thread_id, turn_id, status, "queued" if capture_text else "disabled", utcnow()),
            )
        return capture_text and result.rowcount == 1

    def get(self, thread_id, turn_id, *, capture_text=False):
        """Read one projection, suppressing retained text when capture is disabled."""
        row = self.db.execute(
            "SELECT * FROM turn_evidence WHERE thread_id=? AND turn_id=?",
            (thread_id, turn_id),
        ).fetchone()
        if row is None:
            return None
        result = dict(row)
        if not capture_text:
            result["text"] = None
        return result

    def unavailable(self, thread_id, turn_id):
        """Mark a failed or abandoned read without inventing assistant output."""
        with self.db:
            self.db.execute(
                "UPDATE turn_evidence SET state='unavailable',updated=? "
                "WHERE thread_id=? AND turn_id=? AND state='queued'",
                (utcnow(), thread_id, turn_id),
            )

    def disconnect(self, thread_id):
        """Mark all unfinished projections on a disconnected thread unavailable."""
        with self.db:
            self.db.execute(
                "UPDATE turn_evidence SET state='unavailable',updated=? "
                "WHERE thread_id=? AND state='queued'",
                (utcnow(), thread_id),
            )

    async def project(self, rpc, turn_id):
        """Hydrate one queued turn outside the transport receive loop."""
        try:
            result = await read_turn_evidence(rpc, turn_id)
        except asyncio.CancelledError:
            self.unavailable(rpc.thread, turn_id)
            raise
        except Exception:
            self.unavailable(rpc.thread, turn_id)
            return
        with self.db:
            self.db.execute(
                "UPDATE turn_evidence SET state=?,item_id=?,selection=?,text=?,digest=?,"
                "truncated=?,updated=? WHERE thread_id=? AND turn_id=? AND state='queued'",
                (
                    result["state"],
                    result["item_id"],
                    result["selection"],
                    result["text"],
                    result["digest"],
                    int(result["truncated"]),
                    utcnow(),
                    rpc.thread,
                    turn_id,
                ),
            )


async def project_completed_turns(rpc, evidence, queue):
    """Process bounded history reads with one worker per connection."""
    while True:
        turn_id = await queue.get()
        try:
            await evidence.project(rpc, turn_id)
        finally:
            queue.task_done()
