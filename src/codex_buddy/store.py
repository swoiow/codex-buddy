"""Single-process durable event log. A cursor is a committed sequence."""
import sqlite3
from pathlib import Path
from cells import json

def encode(value):
    result = json.dumps(value)
    return result.decode() if isinstance(result, bytes) else result

class Store:
    def __init__(self, path):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=1000")
        self.db.execute("""CREATE TABLE IF NOT EXISTS events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
            session TEXT NOT NULL, body TEXT NOT NULL)""")
        self.db.commit()

    def close(self):
        self.db.close()

    def append(self, event):
        body = encode(event)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO events(id,session,body) VALUES(?,?,?)",
                            (event["id"], event["session_id"], body))
            row = self.db.execute("SELECT seq,body FROM events WHERE id=?", (event["id"],)).fetchone()
        return {"seq": row["seq"], **json.loads(row["body"])}

    def read(self, after=0, limit=200):
        rows = self.db.execute("SELECT seq,body FROM events WHERE seq>? ORDER BY seq LIMIT ?",
                               (after, min(max(limit, 1), 500)))
        return [{"seq": r["seq"], **json.loads(r["body"])} for r in rows]
