"""Durable reusable thread ownership, separate from jobs and transport."""

import asyncio
from dataclasses import dataclass
from enum import StrEnum
from typing import Self
from uuid import UUID

from cells import json

from .binding import BindingOwner, ExecutionMode, OwnerKind, RuntimeBinding
from .composition import bounded_text, identity
from .jobs import utcnow
from .models import ModelSelection
from .store import encode
from .workspaces import canonical_root, resolve_workspace


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionCreateRequest:
    """Create an explicitly selected reusable thread; never supply a raw path."""

    id: UUID
    name: str
    workspace_id: str
    selection: ModelSelection | None = None

    def __post_init__(self) -> None:
        """Normalize the name and validate the configured identity syntax."""
        if type(self.id) is not UUID:
            raise ValueError("Session identity must be a UUID object")
        object.__setattr__(self, "name", bounded_text(self.name, 100))
        identity(self.workspace_id)

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode the session request and its optional model choice once."""
        match data:
            case {"id": str(key), "name": str(name), "workspace_id": str(workspace), **extra} if (
                not extra.keys() - {"selection"}
            ):
                return cls(
                    id=UUID(key),
                    name=name,
                    workspace_id=workspace,
                    selection=ModelSelection.from_payload(extra.get("selection", {})),
                )
            case _:
                raise ValueError("Invalid session creation request")


class SessionAction(StrEnum):
    """Local lifecycle actions, independent of the Codex history."""

    PAUSE = "pause"
    RESUME = "resume"
    RETIRE = "retire"

    @property
    def target_state(self) -> str:
        """Return the durable state corresponding to this action."""
        return {self.PAUSE: "paused", self.RESUME: "ready", self.RETIRE: "retired"}[self]


class ManagedSessions:
    """Persist creation intent, workspace identity and local lifecycle state."""

    def __init__(self, db, catalog, runtime_url, providers=()):
        """Restore ownership; an interrupted external allocation is never replayed."""
        self.db = db
        self.catalog = catalog
        self.runtime_url = runtime_url
        self.providers = providers
        with self.db:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS managed_sessions (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL,
                    workspace_id TEXT NOT NULL, root TEXT NOT NULL,
                    runtime_url TEXT NOT NULL, thread_id TEXT UNIQUE,
                    state TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL
                )
            """)
            if not any(
                row[1] == "selection"
                for row in self.db.execute("PRAGMA table_info(managed_sessions)")
            ):
                self.db.execute(
                    "ALTER TABLE managed_sessions ADD COLUMN selection TEXT NOT NULL DEFAULT '{}'"
                )
            if not any(
                row[1] == "recovery_error"
                for row in self.db.execute("PRAGMA table_info(managed_sessions)")
            ):
                self.db.execute("ALTER TABLE managed_sessions ADD COLUMN recovery_error TEXT")
            self.db.execute(
                "UPDATE managed_sessions SET state='uncertain',updated=? WHERE state='creating'",
                (utcnow(),),
            )

    def _row(self, key):
        return self.db.execute("SELECT * FROM managed_sessions WHERE id=?", (key,)).fetchone()

    def _resolve_selection(self, row, allowed_roots=None) -> ModelSelection | None:
        item = self.catalog.get(row["workspace_id"])
        if (
            not item
            or item.path != row["root"]
            or not self.runtime_url
            or self.runtime_url != row["runtime_url"]
            or (allowed_roots is not None and row["root"] not in allowed_roots)
        ):
            raise ValueError("Session workspace or runtime binding unavailable")
        if canonical_root(row["root"]) != row["root"]:
            raise ValueError("Session workspace binding changed")
        selection = ModelSelection.from_payload(json.loads(row["selection"]))
        if selection is not None:
            selection.authorize(self.providers)
        return selection

    def _allowed(self, row, allowed_roots=None):
        try:
            self._resolve_selection(row, allowed_roots)
        except ValueError:
            return False
        return True

    def _quiescent(self, thread):
        if not thread:
            return True
        if self.db.execute(
            "SELECT 1 FROM jobs WHERE session=? AND state NOT IN "
            "('accepted','failed','cancelled') LIMIT 1",
            (thread,),
        ).fetchone():
            return False
        return not self.db.execute(
            "SELECT 1 FROM turn_evidence WHERE thread_id=? AND state='queued' LIMIT 1",
            (thread,),
        ).fetchone()

    def _project(self, row, live=None):
        state, thread = row["state"], row["thread_id"]
        allowed = self._allowed(row)
        recoverable = allowed and not row["recovery_error"]
        busy = bool(live and (live["busy"] or live["active_turn"]))
        idle = not busy and self._quiescent(thread)
        return {
            "id": row["id"],
            "name": row["name"],
            "workspace_id": row["workspace_id"],
            "thread_id": thread,
            "selection": json.loads(row["selection"]),
            "state": state,
            "created": row["created"],
            "updated": row["updated"],
            "available": state == "ready" and recoverable,
            "configuration_available": allowed,
            "recovery_error": row["recovery_error"],
            "connected": live is not None,
            "busy": busy,
            "can_pause": state == "ready" and idle,
            "can_resume": state == "paused" and recoverable and idle,
            "can_retire": state in ("queued", "ready", "paused") and idle,
        }

    def get(self, key, live=None):
        """Read metadata without filesystem roots or runtime URLs."""
        row = self._row(key)
        return self._project(row, live) if row else None

    def list(self, connections=()):
        """Return all non-retired records plus the latest 50 retired tombstones."""
        live = {item["thread_id"]: item for item in connections}
        rows = self.db.execute("""
            SELECT * FROM managed_sessions WHERE state!='retired' ORDER BY created DESC
        """).fetchall()
        rows.extend(
            self.db.execute(
                "SELECT * FROM managed_sessions WHERE state='retired' "
                "ORDER BY updated DESC LIMIT 50"
            ).fetchall()
        )
        return [self._project(row, live.get(row["thread_id"])) for row in rows]

    def owns(self, thread):
        """Retired threads remain owned; they cannot be converted into hook targets."""
        return (
            isinstance(thread, str)
            and self.db.execute(
                "SELECT 1 FROM managed_sessions WHERE thread_id=?", (thread,)
            ).fetchone()
            is not None
        )

    def eligible(self, thread):
        """Authorize only ready threads bound to the unchanged deployment."""
        if not isinstance(thread, str):
            return False
        row = self.db.execute(
            "SELECT * FROM managed_sessions WHERE thread_id=? AND state='ready'", (thread,)
        ).fetchone()
        return row is not None and not row["recovery_error"] and self._allowed(row)

    def binding_for_thread(self, thread):
        """Read a reusable session binding without exposing credentials or paths to clients."""
        row = self.db.execute(
            "SELECT * FROM managed_sessions WHERE thread_id=?", (thread,)
        ).fetchone()
        if row is None:
            return None
        if row["recovery_error"]:
            raise ValueError("Session binding unavailable")
        selection = self._resolve_selection(row)
        return RuntimeBinding(
            BindingOwner(OwnerKind.SESSION, row["id"]),
            thread,
            row["runtime_url"],
            row["workspace_id"],
            row["root"],
            ExecutionMode.READ_ONLY,
            selection,
        )

    def mark_recovery_blocked(self, thread, reason):
        """Keep the native identity while disabling new dispatch on this session."""
        with self.db:
            self.db.execute(
                "UPDATE managed_sessions SET recovery_error=?,updated=? WHERE thread_id=?",
                (reason, utcnow(), thread),
            )

    def capacity(self):
        """Reserve capacity even for paused or uncertain allocations."""
        return self.db.execute(
            "SELECT COUNT(*) FROM managed_sessions WHERE state!='retired'"
        ).fetchone()[0]

    def enqueue(self, request: SessionCreateRequest, *, capacity_available: bool):
        """Persist an idempotent creation request before any RPC side effect."""
        if request.selection is not None:
            request.selection.authorize(self.providers)
        selected = encode(request.selection if request.selection is not None else {})
        key, name, workspace = str(request.id), request.name, request.workspace_id
        if workspace not in self.catalog:
            raise ValueError("Select an explicit workspace_id")
        root = resolve_workspace(self.catalog, workspace)
        if not self.runtime_url:
            raise ValueError("App Server is not configured")
        with self.db:
            old = self._row(key)
            if old:
                if (
                    old["name"],
                    old["workspace_id"],
                    old["root"],
                    old["runtime_url"],
                    old["selection"],
                ) != (
                    name,
                    workspace,
                    root,
                    self.runtime_url,
                    selected,
                ):
                    raise ValueError("Session identity conflict")
                return self.get(key)
            if not capacity_available:
                raise ValueError("Thread capacity exceeded")
            now = utcnow()
            self.db.execute(
                "INSERT INTO managed_sessions "
                "(id,name,workspace_id,root,runtime_url,thread_id,state,created,updated,selection) "
                "VALUES(?,?,?,?,?,NULL,'queued',?,?,?)",
                (key, name, workspace, root, self.runtime_url, now, now, selected),
            )
        return self.get(key)

    async def advance(self, allowed_roots, allocate):
        """Allocate at most one eligible queued request using shared provisioning."""
        rows = self.db.execute(
            "SELECT * FROM managed_sessions WHERE state='queued' ORDER BY created"
        ).fetchall()
        for row in rows:
            try:
                selection = self._resolve_selection(row, allowed_roots)
            except ValueError:
                continue
            break
        else:
            return False
        key = row["id"]
        with self.db:
            self.db.execute(
                "UPDATE managed_sessions SET state='creating',updated=? WHERE id=?",
                (utcnow(), key),
            )
        try:
            thread = await allocate(row["root"], selection)
            with self.db:
                self.db.execute(
                    "UPDATE managed_sessions SET state='ready',thread_id=?,updated=? WHERE id=?",
                    (thread, utcnow(), key),
                )
        except (asyncio.CancelledError, Exception) as exc:
            with self.db:
                self.db.execute(
                    "UPDATE managed_sessions SET state='uncertain',updated=? WHERE id=?",
                    (utcnow(), key),
                )
            if isinstance(exc, asyncio.CancelledError):
                raise
        return True

    def active(self, allowed_roots):
        """Return persistent ready sessions for the existing connection supervisor."""
        return {
            row["thread_id"]: row["root"]
            for row in self.db.execute("SELECT * FROM managed_sessions WHERE state='ready'")
            if not row["recovery_error"] and self._allowed(row, allowed_roots)
        }

    def transition(self, session_id: UUID, action: SessionAction, live=None):
        """Pause/resume/retire local management; never archive or delete runtime data."""
        key = str(session_id)
        with self.db:
            record = self.get(key, live)
            if not record:
                raise ValueError("Unknown session")
            target = action.target_state
            if record["state"] == target:
                return record
            if not record["can_" + action.value]:
                raise ValueError("Lifecycle action blocked by state, configuration or active work")
            self.db.execute(
                "UPDATE managed_sessions SET state=?,updated=? WHERE id=?",
                (target, utcnow(), key),
            )
        return self.get(key, live)
