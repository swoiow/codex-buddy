"""Durable dispatch ledger. All writes are single-owner SQLite transactions."""
from datetime import UTC, datetime
from uuid import UUID
from .store import encode
from cells import json

ROLES = {
    "architect": "Define contracts, boundaries, dependencies and acceptance criteria; do not implement.",
    "analyst": "Evaluate evidence, alternatives, information value and uncertainty; distinguish facts from inference.",
    "backend": "Implement the accepted backend contract; report reproducible tests and limitations.",
    "frontend": "Implement the accepted interaction and API contract; verify responsive behavior and accessibility.",
    "auditor": "Independently review against the accepted contract; do not modify implementation; report evidence and P0/P1 findings.",
    "operator": "Execute the explicitly authorized task and report evidence.",
}
ACTIVE = ("dispatching", "running", "verifying", "uncertain")
def utcnow():
    return datetime.now(UTC).isoformat()

class Jobs:
    def __init__(self, store):
        self.db = store.db
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs(
          id TEXT PRIMARY KEY, session TEXT NOT NULL, transport TEXT NOT NULL,
          role TEXT NOT NULL, prompt TEXT NOT NULL, due TEXT NOT NULL,
          dependencies TEXT NOT NULL, after_turn TEXT, state TEXT NOT NULL,
          turn TEXT, evidence TEXT, created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS turn_results(
          session TEXT NOT NULL, turn TEXT NOT NULL, status TEXT NOT NULL,
          PRIMARY KEY(session,turn));
        """)
        self.recover()

    def recover(self, transport=None):
        with self.db:
            self.db.execute("UPDATE jobs SET state='uncertain' WHERE state IN ('dispatching','running') AND (? IS NULL OR transport=?)", (transport,transport))

    def get(self, key):
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
        return dict(row) if row else None

    def list(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM jobs ORDER BY created DESC LIMIT 200")]

    def enqueue(self, data):
        key = str(UUID(data["id"]))
        session, transport = data["session"], data.get("transport", "app-server")
        role, prompt = data.get("role", "operator"), data["prompt"]
        deps = data.get("depends_on", [])
        after_turn = data.get("after_turn")
        if not isinstance(session,str) or not 0 < len(session) <= 256 or transport not in ("hook", "app-server"):
            raise ValueError("invalid target")
        if role not in ROLES or not isinstance(prompt,str) or not 0 < len(prompt.strip()) <= 16000:
            raise ValueError("invalid role or prompt")
        if not isinstance(deps,list) or len(deps)>32 or len(set(deps))!=len(deps):
            raise ValueError("invalid dependencies")
        deps = [str(UUID(x)) for x in deps]
        if transport=="hook" and (not isinstance(after_turn,str) or not after_turn or len(after_turn)>256):
            raise ValueError("Hook job needs exact predecessor turn")
        if transport=="app-server" and after_turn is not None:
            raise ValueError("Use depends_on for App Server")
        due = data.get("due")
        if due is None:
            due = utcnow()
        else:
            dt = datetime.fromisoformat(due)
            if dt.tzinfo is None:
                raise ValueError("timezone required")
            due = dt.astimezone(UTC).isoformat()
        old = self.get(key)
        if old:
            if (old["session"],old["transport"],old["role"],old["prompt"],old["dependencies"],old["after_turn"]) != (session,transport,role,prompt,encode(deps),after_turn) or ("due" in data and old["due"]!=due):
                raise ValueError("idempotency conflict")
            return old
        for d in deps:
            previous = self.get(d)
            if not previous or previous["session"]!=session:
                raise ValueError("dependency must already exist in same session")
        with self.db:
            self.db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (key,session,transport,role,prompt,due,encode(deps),after_turn,"queued",None,None,utcnow()))
        return self.get(key)

    def claim(self, session, transport, after_turn=None):
        # @AI: No await inside this transaction. A claim precedes any external side effect.
        with self.db:
            if self.db.execute("SELECT 1 FROM jobs WHERE session=? AND state IN ('dispatching','running','verifying','uncertain')", (session,)).fetchone():
                return None
            # Never run the same stop predecessor twice, even after an operator resolves it.
            if transport=="hook" and self.db.execute("SELECT 1 FROM jobs WHERE session=? AND transport='hook' AND after_turn=? AND state NOT IN ('queued','cancelled')", (session,after_turn)).fetchone():
                return None
            rows = self.db.execute("SELECT * FROM jobs WHERE session=? AND transport=? AND state='queued' AND due<=? AND after_turn IS ? ORDER BY due,created",
                                   (session,transport,utcnow(),after_turn)).fetchall()
            for row in rows:
                if all(self.get(d)["state"]=="accepted" for d in json.loads(row["dependencies"])):
                    self.db.execute("UPDATE jobs SET state='dispatching' WHERE id=?", (row["id"],))
                    return self.get(row["id"])
        return None

    def uncertain(self, key):
        with self.db:
            self.db.execute("UPDATE jobs SET state='uncertain' WHERE id=? AND state IN ('dispatching','running')", (key,))

    def bind(self, key, turn):
        if not isinstance(turn,str) or not turn:
            raise ValueError("missing turn id")
        with self.db:
            self.db.execute("UPDATE jobs SET state='running',turn=? WHERE id=? AND state='dispatching'", (turn,key))
            row = self.get(key)
            result = self.db.execute("SELECT status FROM turn_results WHERE session=? AND turn=?", (row["session"],turn)).fetchone()
            if result:
                self._finish(row["session"],turn,result["status"])

    def _finish(self, session, turn, status):
        state = {"completed":"verifying","failed":"failed","interrupted":"failed"}.get(status,"uncertain")
        self.db.execute("UPDATE jobs SET state=? WHERE session=? AND turn=? AND state='running'", (state,session,turn))

    def completed(self, session, turn, status):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO turn_results VALUES(?,?,?)", (session,turn,status))
            result = self.db.execute("SELECT status FROM turn_results WHERE session=? AND turn=?", (session,turn)).fetchone()
            self._finish(session,turn,result["status"])

    def review(self, key, decision, evidence):
        row = self.get(key)
        if not row or decision not in ("accepted","failed","cancelled"):
            raise ValueError("invalid decision")
        permitted = (row["state"]=="verifying" and decision in ("accepted","failed")) or (row["state"]=="uncertain" and decision in ("accepted","failed")) or (row["state"]=="queued" and decision=="cancelled")
        if not permitted or not isinstance(evidence,str) or not 0<len(evidence.strip())<=4000:
            raise ValueError("review requires valid state and evidence")
        with self.db:
            self.db.execute("UPDATE jobs SET state=?,evidence=? WHERE id=?", (decision,evidence,key))
        return self.get(key)

def render_prompt(job):
    return f"Codex Buddy step {job['id']} | role: {job['role']}\n{ROLES[job['role']]}\n\n{job['prompt']}\n\nReport artifacts, verification evidence, failures and unresolved limitations. Do not claim acceptance on your own."
