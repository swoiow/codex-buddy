"""Versioned evidence-based revisions at an explicit durable dispatch boundary."""

from hashlib import sha256
from uuid import UUID, uuid5

from cells import json

from .composition import allocation_selections, assignment_metadata, bounded_text, compile_plan
from .jobs import utcnow
from .provisioning import MAX_PENDING_THREADS
from .store import encode
from .workspaces import canonical_root


MAX_REVISIONS = 16
MAX_STAGE_IDENTITIES = 128


class Replanning:
    """Revise only never-dispatched stages on already allocated agent threads."""

    def __init__(self, provisioning):
        """Use the existing provisioning and job ledger transaction."""
        self.provisioning = provisioning
        self.jobs = provisioning.jobs
        self.db = self.jobs.db

    def _context(self, workflow):
        key = str(UUID(workflow))
        row = self.db.execute("SELECT * FROM dynamic_workflows WHERE id=?", (key,)).fetchone()
        if row is None or row["state"] != "submitted" or not row["plan"]:
            raise ValueError("A submitted execution plan is required")
        original = json.loads(row["plan"])
        if original["version"] != 2:
            raise ValueError("Version-two plan required")
        plan, revision = self.provisioning.effective_plan(key, original)
        rows = self.jobs.workflow_jobs(key)
        if any(item["kind"] == "summary" for item in rows):
            raise ValueError("A workflow with a summary cannot be revised")
        stages = {
            json.loads(item["assignment"])["assignment_id"]: item
            for item in rows
            if item["kind"] == "task" and item["assignment"]
        }
        if set(stages) != {item["id"] for item in plan["assignments"]}:
            raise ValueError("Plan ledger mismatch")
        return row, plan, revision, stages

    def _authority(self, row, plan):
        root = row["workspace"]
        if (
            row["runtime_url"] != self.provisioning.runtime_url
            or self.provisioning.workspace_ids.get(root) != plan["workspace_id"]
            or canonical_root(root) != root
        ):
            raise ValueError("Workspace authority changed")
        allocation_selections(plan, json.loads(row["selection"]), self.provisioning.providers)

    def _boundary(self, stages):
        return sha256(encode(list(stages.values())).encode()).hexdigest()

    def _safe(self, stages):
        return any(
            item["state"] == "accepted" and item["completion_policy"] == "manual"
            for item in stages.values()
        ) and all(
            (item["state"] == "queued" and not item["turn"] and not item["evidence"])
            or (item["state"] == "accepted" and item["turn"] and item["evidence"])
            for item in stages.values()
        )

    def read(self, workflow):
        """Project current plan, independent review evidence and revision metadata."""
        row, plan, revision, stages = self._context(workflow)
        held = self.provisioning.held(row["id"])
        authorized = True
        try:
            self._authority(row, plan)
        except ValueError:
            authorized = False
        return {
            "plan": plan,
            "revision": revision,
            "held": held,
            "boundary": self._boundary(stages),
            "can_revise": held and authorized and self._safe(stages) and revision < MAX_REVISIONS,
            "can_resume": held and authorized,
            "stages": [
                {
                    "id": key,
                    "job_id": item["id"],
                    "state": item["state"],
                    "turn": item["turn"],
                    "evidence": item["evidence"] if item["state"] == "accepted" else None,
                }
                for key, item in stages.items()
            ],
            "history": [
                {"revision": 1, "created": row["created"], "reason": "Original authorization"},
                *[
                    {
                        "revision": item["revision"],
                        "created": item["created"],
                        "reason": json.loads(item["request"])["reason"],
                    }
                    for item in self.db.execute(
                        "SELECT revision,created,request FROM plan_revisions WHERE workflow=? "
                        "ORDER BY revision",
                        (row["id"],),
                    )
                ],
            ],
        }

    def history(self, workflow, revision):
        """Read an exact immutable authorization snapshot, even after summary."""
        key = str(UUID(workflow))
        original = self.provisioning.read_plan(key)
        if original is None or original["plan"]["version"] != 2:
            return None
        if revision == 1:
            return {"revision": 1, "plan": original["plan"], "evidence": [], "request": None}
        row = self.db.execute(
            "SELECT * FROM plan_revisions WHERE workflow=? AND revision=?",
            (key, revision),
        ).fetchone()
        if row is None:
            return None
        return {
            "revision": revision,
            "plan": json.loads(row["plan"]),
            "evidence": json.loads(row["evidence"]),
            "request": json.loads(row["request"]),
        }

    def control(self, workflow, data):
        """Hold future claims or explicitly resume the current authorized graph."""
        if (
            not isinstance(data, dict)
            or set(data) != {"action", "expected_revision"}
            or data["action"] not in ("hold", "resume")
            or type(data["expected_revision"]) is not int
        ):
            raise ValueError("Invalid revision control")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row, plan, revision, _ = self._context(workflow)
            if revision != data["expected_revision"]:
                raise ValueError("Revision changed")
            if data["action"] == "hold":
                self.db.execute("INSERT OR IGNORE INTO workflow_holds VALUES(?)", (row["id"],))
            else:
                self._authority(row, plan)
                self.db.execute("DELETE FROM workflow_holds WHERE workflow=?", (row["id"],))
        return self.read(workflow)

    def apply(self, workflow, data):
        """Append a revision and atomically change only the queued assignment graph."""
        if not isinstance(data, dict) or set(data) != {
            "id",
            "expected_revision",
            "boundary",
            "reason",
            "assignments",
        }:
            raise ValueError("Invalid revision request")
        request_id = str(UUID(data["id"]))
        if type(data["expected_revision"]) is not int:
            raise ValueError("Invalid expected revision")
        reason = bounded_text(data["reason"], 2000)
        key = str(UUID(workflow))
        request = {**data, "id": request_id, "reason": reason}
        with self.db:
            # @AI: Claim and revision share one SQLite write boundary. Never await here.
            self.db.execute("BEGIN IMMEDIATE")
            replay = self.db.execute(
                "SELECT workflow,request FROM plan_revisions WHERE request_id=?", (request_id,)
            ).fetchone()
            if replay:
                if replay["workflow"] != key or json.loads(replay["request"]) != request:
                    raise ValueError("Revision identity conflict")
                return self.read(key)
            row, plan, revision, stages = self._context(key)
            if (
                revision != data["expected_revision"]
                or revision >= MAX_REVISIONS
                or not self.provisioning.held(key)
                or not self._safe(stages)
                or data["boundary"] != self._boundary(stages)
            ):
                raise ValueError("Revision requires current held, accepted boundary")
            self._authority(row, plan)
            revised, manifest = compile_plan(
                {**plan, "assignments": data["assignments"]},
                providers=self.provisioning.providers,
            )
            old = {item["id"]: item for item in plan["assignments"]}
            new = {item["id"]: item for item in revised["assignments"]}
            if old == new:
                raise ValueError("No assignment change")
            accepted = {k: item for k, item in stages.items() if item["state"] == "accepted"}
            if any(new.get(k) != old[k] for k in accepted):
                raise ValueError("Accepted assignment is immutable")
            allocated = {
                item["step"]: item["thread_id"]
                for item in self.db.execute(
                    "SELECT step,thread_id FROM thread_provisions "
                    "WHERE workflow=? AND state='ready'",
                    (key,),
                )
            }
            if set(allocated) != {item["id"] for item in plan["agents"]}:
                raise ValueError("Agent allocation mismatch")
            added = set(new) - set(old)
            count = self.db.execute(
                "SELECT COUNT(*) FROM jobs WHERE workflow=?", (key,)
            ).fetchone()[0]
            if count + len(added) > MAX_STAGE_IDENTITIES:
                raise ValueError("Historical stage budget exceeded")
            ids = {name: str(uuid5(UUID(key), name)) for name in new}
            if any(self.jobs.get(ids[name]) for name in added):
                raise ValueError("A removed stage identity cannot be reused")
            metadata = assignment_metadata(revised)
            for name in set(old) - set(new):
                self.db.execute(
                    "UPDATE jobs SET kind='superseded',state='cancelled',evidence=? "
                    "WHERE id=? AND state='queued' AND turn IS NULL",
                    ("Superseded by plan revision " + str(revision + 1), stages[name]["id"]),
                )
            for step in manifest["steps"]:
                name = step["id"]
                if name in accepted:
                    continue
                session = allocated[new[name]["agent_id"]]
                deps = [ids[dep] for dep in step["depends_on"]]
                policy = new[name].get("completion_policy", "manual")
                if name in stages:
                    self.db.execute(
                        "UPDATE jobs SET session=?,prompt=?,dependencies=?,assignment=?,"
                        "completion_policy=? WHERE id=? AND state='queued' AND turn IS NULL",
                        (
                            session,
                            step["prompt"],
                            encode(deps),
                            encode(metadata[name]),
                            policy,
                            ids[name],
                        ),
                    )
                else:
                    self.jobs.enqueue(
                        {
                            "id": ids[name],
                            "session": session,
                            "workflow": key,
                            "prompt": step["prompt"],
                            "depends_on": deps,
                            "completion_policy": policy,
                        },
                        commit=False,
                        assignment=metadata[name],
                    )
            if self.provisioning.capacity_used() > MAX_PENDING_THREADS:
                raise ValueError("Reactivated agent capacity exceeded")
            evidence = [
                {
                    "assignment_id": name,
                    "job_id": item["id"],
                    "turn": item["turn"],
                    "evidence": item["evidence"],
                }
                for name, item in accepted.items()
            ]
            self.db.execute(
                "INSERT INTO plan_revisions VALUES(?,?,?,?,?,?,?)",
                (
                    key,
                    revision + 1,
                    request_id,
                    encode(request),
                    encode(revised),
                    encode(evidence),
                    utcnow(),
                ),
            )
        return self.read(key)
