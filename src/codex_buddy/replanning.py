"""Versioned evidence-based revisions at an explicit durable dispatch boundary."""

from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from typing import Self
from uuid import UUID

from cells import json

from .composition import MAX_ASSIGNMENTS, Assignment, SuperTeam, bounded_text
from .jobs import JobRequest, utcnow
from .models import ModelSelection
from .provisioning import MAX_PENDING_THREADS
from .store import encode, project
from .team import compile_team, workflow_job_id
from .workspaces import canonical_root


MAX_REVISIONS = 16
MAX_STAGE_IDENTITIES = 128


class RevisionAction(StrEnum):
    """Explicit dispatch boundary control."""

    HOLD = "hold"
    RESUME = "resume"


@dataclass(frozen=True, slots=True, kw_only=True)
class RevisionControl:
    """A revision-bound dispatch control command."""

    action: RevisionAction
    expected_revision: int

    def __post_init__(self) -> None:
        """Reject invalid revision numbers before the transaction."""
        if (
            type(self.expected_revision) is not int
            or not 1 <= self.expected_revision <= MAX_REVISIONS
        ):
            raise ValueError("Invalid expected revision")

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode the exact control command."""
        match data:
            case {"action": str(action), "expected_revision": expected} if len(data) == 2:
                return cls(action=RevisionAction(action), expected_revision=expected)
            case _:
                raise ValueError("Invalid revision control")


@dataclass(frozen=True, slots=True, kw_only=True)
class RevisionRequest:
    """An immutable revision command containing replacement assignments."""

    id: UUID
    expected_revision: int
    boundary: str
    reason: str
    assignments: tuple[Assignment, ...]

    def __post_init__(self) -> None:
        """Validate local revision intent without accessing execution state."""
        if (
            type(self.expected_revision) is not int
            or not 1 <= self.expected_revision <= MAX_REVISIONS
        ):
            raise ValueError("Invalid expected revision")
        if not 0 < len(self.boundary) <= 64:
            raise ValueError("Invalid dispatch boundary")
        if not 1 <= len(self.assignments) <= MAX_ASSIGNMENTS:
            raise ValueError("Invalid assignment count")
        object.__setattr__(self, "reason", bounded_text(self.reason, 2000))

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode the immutable replacement graph before acquiring the write lock."""
        match data:
            case {
                "id": str(key),
                "expected_revision": expected,
                "boundary": str(boundary),
                "reason": str(reason),
                "assignments": list(items),
            } if len(data) == 5 and 1 <= len(items) <= MAX_ASSIGNMENTS:
                return cls(
                    id=UUID(key),
                    expected_revision=expected,
                    boundary=boundary,
                    reason=reason,
                    assignments=tuple(Assignment.from_payload(item) for item in items),
                )
            case _:
                raise ValueError("Invalid revision request")

    def to_dict(self) -> dict[str, object]:
        """Retain the authored assignment wire representation at persistence."""
        return {
            "id": self.id,
            "expected_revision": self.expected_revision,
            "boundary": self.boundary,
            "reason": self.reason,
            "assignments": [assignment.to_payload() for assignment in self.assignments],
        }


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
        original = SuperTeam.from_payload(json.loads(row["plan"]))
        team, revision = self.provisioning.load_effective_team(key, original)
        rows = self.jobs.workflow_jobs(key)
        if any(item["kind"] == "summary" for item in rows):
            raise ValueError("A workflow with a summary cannot be revised")
        stages = {
            json.loads(item["assignment"])["assignment_id"]: item
            for item in rows
            if item["kind"] == "task" and item["assignment"]
        }
        if set(stages) != {item.id for item in team.composition.assignments}:
            raise ValueError("Plan ledger mismatch")
        return row, team, revision, stages

    def _authority(self, row, team: SuperTeam):
        root = row["workspace"]
        if (
            row["runtime_url"] != self.provisioning.runtime_url
            or self.provisioning.workspace_ids.get(root) != team.workspace_id
            or canonical_root(root) != root
        ):
            raise ValueError("Workspace authority changed")
        team.composition.allocation_selections(
            ModelSelection.from_payload(json.loads(row["selection"])),
            providers=self.provisioning.providers,
        )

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
            "plan": plan.to_payload(),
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
        if original is None:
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

    def control(self, workflow: UUID, command: RevisionControl):
        """Hold future claims or explicitly resume the current authorized graph."""
        key = str(workflow)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row, plan, revision, _ = self._context(key)
            if revision != command.expected_revision:
                raise ValueError("Revision changed")
            if command.action is RevisionAction.HOLD:
                self.jobs.set_workflow_hold(row["id"], True)
            else:
                self._authority(row, plan)
                self.jobs.set_workflow_hold(row["id"], False)
        return self.read(key)

    def apply(self, workflow: UUID, command: RevisionRequest):
        """Append a revision and atomically change only the queued assignment graph."""
        request_id = str(command.id)
        key = str(workflow)
        request = project(command)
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
                revision != command.expected_revision
                or revision >= MAX_REVISIONS
                or not self.provisioning.held(key)
                or not self._safe(stages)
                or command.boundary != self._boundary(stages)
            ):
                raise ValueError("Revision requires current held, accepted boundary")
            self._authority(row, plan)
            accepted = {k: item for k, item in stages.items() if item["state"] == "accepted"}
            revised = plan.revise_assignments(command.assignments, immutable_ids=accepted)
            manifest = compile_team(revised)
            old = {item.id: item for item in plan.composition.assignments}
            new = {item.id: item for item in revised.composition.assignments}
            allocated = {
                item["step"]: item["thread_id"]
                for item in self.db.execute(
                    "SELECT step,thread_id FROM thread_provisions "
                    "WHERE workflow=? AND state='ready'",
                    (key,),
                )
            }
            if set(allocated) != {item.id for item in plan.composition.agents}:
                raise ValueError("Agent allocation mismatch")
            added = set(new) - set(old)
            count = self.db.execute(
                "SELECT COUNT(*) FROM jobs WHERE workflow=?", (key,)
            ).fetchone()[0]
            if count + len(added) > MAX_STAGE_IDENTITIES:
                raise ValueError("Historical stage budget exceeded")
            ids = {name: workflow_job_id(plan.id, name) for name in new}
            if any(self.jobs.get(ids[name]) for name in added):
                raise ValueError("A removed stage identity cannot be reused")
            metadata = revised.composition.assignment_metadata()
            for name in set(old) - set(new):
                self.jobs.supersede_queued(stages[name]["id"], revision=revision + 1)
            for step in manifest.steps:
                name = step.id
                if name in accepted:
                    continue
                session = allocated[new[name].agent_id]
                deps = [ids[dep] for dep in step.depends_on]
                if name in stages:
                    self.jobs.revise_queued(
                        ids[name],
                        session=session,
                        prompt=step.prompt,
                        dependencies=deps,
                        assignment=metadata[name],
                    )
                else:
                    self.jobs.enqueue(
                        JobRequest(
                            id=UUID(ids[name]),
                            session=session,
                            workflow=plan.id,
                            prompt=step.prompt,
                            depends_on=tuple(UUID(dep) for dep in deps),
                            assignment=metadata[name],
                        ),
                        commit=False,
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
                    encode(revised.to_payload()),
                    encode(evidence),
                    utcnow(),
                ),
            )
        return self.read(key)
