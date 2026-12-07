"""Durable reusable thread ownership, separate from jobs and transport."""

from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Self
from uuid import UUID

from cells import json

from .binding import BindingOwner, ExecutionMode, OwnerKind, RuntimeBinding
from .composition import bounded_text, identity
from .errors import RuntimeProtocolError, RuntimeRejected, RuntimeTransportError, SessionConflict
from .jobs import utcnow
from .models import ModelSelection
from .store import Store, encode
from .turns import LiveThread
from .wire import project
from .workspaces import WorkspaceCatalog, canonical_root, resolve_workspace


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


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionRecord:
    """Restored session identity and deployment binding."""

    id: str
    name: str
    workspace_id: str
    root: str
    runtime_url: str
    thread_id: str | None
    state: str
    created: str
    updated: str
    selection: ModelSelection | None
    recovery_error: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionView:
    """Public session metadata and authorized lifecycle capabilities."""

    id: str
    name: str
    workspace_id: str
    thread_id: str | None
    selection: dict[str, object]
    state: str
    created: str
    updated: str
    available: bool
    configuration_available: bool
    recovery_error: str | None
    connected: bool
    busy: bool
    can_pause: bool
    can_resume: bool
    can_retire: bool

    def permits(self, action: SessionAction) -> bool:
        """Resolve lifecycle authority without deriving dynamic field names."""
        return {
            SessionAction.PAUSE: self.can_pause,
            SessionAction.RESUME: self.can_resume,
            SessionAction.RETIRE: self.can_retire,
        }[action]


class SessionRepository:
    """Own session persistence and its activity read model."""

    def __init__(self, store: Store) -> None:
        """Initialize session storage without executing native RPC."""
        self.db = store.db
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

    @staticmethod
    def restore(row) -> SessionRecord:
        """Decode the persisted binding at the repository boundary."""
        data = dict(row)
        data["selection"] = ModelSelection.from_payload(json.loads(data["selection"]))
        return SessionRecord(**data)

    def get(self, key: str) -> SessionRecord | None:
        """Read one durable session identity."""
        row = self.db.execute("SELECT * FROM managed_sessions WHERE id=?", (key,)).fetchone()
        return self.restore(row) if row else None

    def by_thread(self, thread: str) -> SessionRecord | None:
        """Read durable ownership including retired sessions."""
        row = self.db.execute(
            "SELECT * FROM managed_sessions WHERE thread_id=?", (thread,)
        ).fetchone()
        return self.restore(row) if row else None

    def list(self) -> tuple[SessionRecord, ...]:
        """Read nonretired records and the bounded retired history."""
        rows = self.db.execute(
            "SELECT * FROM managed_sessions WHERE state!='retired' ORDER BY created DESC"
        ).fetchall()
        rows.extend(
            self.db.execute(
                "SELECT * FROM managed_sessions WHERE state='retired' "
                "ORDER BY updated DESC LIMIT 50"
            ).fetchall()
        )
        return tuple(self.restore(row) for row in rows)

    def by_state(self, state: str) -> tuple[SessionRecord, ...]:
        """Read the selected lifecycle queue in creation order."""
        return tuple(
            self.restore(row)
            for row in self.db.execute(
                "SELECT * FROM managed_sessions WHERE state=? ORDER BY created", (state,)
            )
        )

    def quiescent(self, thread: str | None) -> bool:
        """Read the cross-domain activity projection; do not mutate job or evidence state."""
        if not thread:
            return True
        if self.db.execute(
            "SELECT 1 FROM jobs WHERE session=? AND state NOT IN "
            "('accepted','failed','cancelled') LIMIT 1",
            (thread,),
        ).fetchone():
            return False
        return not self.db.execute(
            "SELECT 1 FROM turn_evidence WHERE thread_id=? AND state='queued' LIMIT 1", (thread,)
        ).fetchone()

    def capacity(self) -> int:
        """Count all reserved sessions excluding retired tombstones."""
        return self.db.execute(
            "SELECT COUNT(*) FROM managed_sessions WHERE state!='retired'"
        ).fetchone()[0]

    def insert(self, request: SessionCreateRequest, root: str, runtime_url: str) -> None:
        """Persist one authorized session reservation."""
        now = utcnow()
        self.db.execute(
            "INSERT INTO managed_sessions "
            "(id,name,workspace_id,root,runtime_url,thread_id,state,created,updated,selection) "
            "VALUES(?,?,?,?,?,NULL,'queued',?,?,?)",
            (
                str(request.id),
                request.name,
                request.workspace_id,
                root,
                runtime_url,
                now,
                now,
                encode(request.selection if request.selection is not None else {}),
            ),
        )

    def transition(self, key: str, state: str) -> None:
        """Apply the service-selected durable state."""
        self.db.execute(
            "UPDATE managed_sessions SET state=?,updated=? WHERE id=?", (state, utcnow(), key)
        )

    def bind(self, key: str, thread: str) -> None:
        """Persist the successful external allocation exactly once."""
        self.db.execute(
            "UPDATE managed_sessions SET state='ready',thread_id=?,updated=? WHERE id=?",
            (thread, utcnow(), key),
        )

    def block(self, thread: str, reason: str) -> None:
        """Persist recovery unavailability without changing thread identity."""
        self.db.execute(
            "UPDATE managed_sessions SET recovery_error=?,updated=? WHERE thread_id=?",
            (reason, utcnow(), thread),
        )


class ManagedSessions:
    """Authorize reusable thread ownership and lifecycle independently of SQL."""

    def __init__(
        self,
        store: Store,
        catalog: WorkspaceCatalog,
        runtime_url: str,
        providers: Collection[str] = (),
    ) -> None:
        """Bind the deployment authority, persistence and transaction scope."""
        self.repository = SessionRepository(store)
        self.transaction = store.transaction
        self.catalog = catalog
        self.runtime_url = runtime_url
        self.providers = providers

    def _resolve_selection(
        self, row: SessionRecord, allowed_roots: Collection[str] | None = None
    ) -> ModelSelection | None:
        item = self.catalog.get(row.workspace_id)
        if (
            not item
            or item.path != row.root
            or not self.runtime_url
            or self.runtime_url != row.runtime_url
            or (allowed_roots is not None and row.root not in allowed_roots)
        ):
            raise ValueError("Session workspace or runtime binding unavailable")
        if canonical_root(row.root) != row.root:
            raise ValueError("Session workspace binding changed")
        selection = row.selection
        if selection is not None:
            selection.authorize(self.providers)
        return selection

    def _allowed(self, row: SessionRecord, allowed_roots: Collection[str] | None = None) -> bool:
        try:
            self._resolve_selection(row, allowed_roots)
        except ValueError:
            return False
        return True

    def _view(self, row: SessionRecord, live: LiveThread | None = None) -> SessionView:
        state, thread = row.state, row.thread_id
        allowed = self._allowed(row)
        recoverable = allowed and not row.recovery_error
        busy = bool(live and (live.busy or live.active_turn))
        idle = not busy and self.repository.quiescent(thread)
        return SessionView(
            id=row.id,
            name=row.name,
            workspace_id=row.workspace_id,
            thread_id=thread,
            selection=project(row.selection) if row.selection is not None else {},
            state=state,
            created=row.created,
            updated=row.updated,
            available=state == "ready" and recoverable,
            configuration_available=allowed,
            recovery_error=row.recovery_error,
            connected=live is not None,
            busy=busy,
            can_pause=state == "ready" and idle,
            can_resume=state == "paused" and recoverable and idle,
            can_retire=state in ("queued", "ready", "paused") and idle,
        )

    def view(self, key: str, live: LiveThread | None = None) -> SessionView | None:
        """Read typed session capabilities without projecting a wire dictionary."""
        row = self.repository.get(key)
        return self._view(row, live) if row else None

    def views(self, connections: Sequence[LiveThread] = ()) -> tuple[SessionView, ...]:
        """Combine durable sessions with current owned runtime observations."""
        live = {item.thread_id: item for item in connections}
        return tuple(self._view(row, live.get(row.thread_id)) for row in self.repository.list())

    def get(self, key: str, live: LiveThread | None = None) -> dict[str, object] | None:
        """Project one session at the legacy public boundary."""
        record = self.view(key, live)
        return project(record) if record is not None else None

    def list(self, connections: Sequence[LiveThread] = ()) -> list[dict[str, object]]:
        """Project current sessions for the public API."""
        return project(self.views(connections))

    def owns(self, thread: str) -> bool:
        """Retired threads remain owned and cannot become hook targets."""
        return isinstance(thread, str) and self.repository.by_thread(thread) is not None

    def eligible(self, thread: str) -> bool:
        """Authorize only ready threads bound to the unchanged deployment."""
        if not isinstance(thread, str):
            return False
        row = self.repository.by_thread(thread)
        return (
            row is not None
            and row.state == "ready"
            and not row.recovery_error
            and self._allowed(row)
        )

    def binding_for_thread(self, thread: str) -> RuntimeBinding | None:
        """Read a reusable session binding without exposing credentials or paths to clients."""
        row = self.repository.by_thread(thread)
        if row is None:
            return None
        if row.recovery_error:
            raise ValueError("Session binding unavailable")
        selection = self._resolve_selection(row)
        return RuntimeBinding(
            BindingOwner(OwnerKind.SESSION, row.id),
            thread,
            row.runtime_url,
            row.workspace_id,
            row.root,
            ExecutionMode.READ_ONLY,
            selection,
        )

    def mark_recovery_blocked(self, thread: str, reason: str) -> None:
        """Keep native identity while preventing dispatch into unrecoverable history."""
        with self.transaction():
            self.repository.block(thread, reason)

    def capacity(self) -> int:
        """Count reusable allocations against the shared capacity."""
        return self.repository.capacity()

    def enqueue(
        self, request: SessionCreateRequest, *, capacity_available: bool
    ) -> dict[str, object]:
        """Persist one authorized reservation, independently of the external allocator."""
        if request.selection is not None:
            request.selection.authorize(self.providers)
        key, workspace = str(request.id), request.workspace_id
        if workspace not in self.catalog:
            raise SessionConflict("Select an explicit workspace_id")
        root = resolve_workspace(self.catalog, workspace)
        if not self.runtime_url:
            raise SessionConflict("App Server is not configured")
        with self.transaction():
            old = self.repository.get(key)
            if old is not None:
                if (old.name, old.workspace_id, old.root, old.runtime_url, old.selection) != (
                    request.name,
                    workspace,
                    root,
                    self.runtime_url,
                    request.selection,
                ):
                    raise SessionConflict("Session identity conflict")
                return project(self._view(old))
            if not capacity_available:
                raise SessionConflict("Thread capacity exceeded")
            self.repository.insert(request, root, self.runtime_url)
        return self.get(key)

    async def advance(
        self,
        allowed_roots: Collection[str],
        allocate: Callable[[str, ModelSelection | None], Awaitable[str]],
    ) -> bool:
        """Allocate at most one eligible queued request using the shared allocator."""
        for row in self.repository.by_state("queued"):
            try:
                selection = self._resolve_selection(row, allowed_roots)
            except ValueError:
                continue
            break
        else:
            return False
        key = row.id
        with self.transaction():
            self.repository.transition(key, "creating")
        try:
            thread = await allocate(row.root, selection)
            with self.transaction():
                self.repository.bind(key, thread)
        except (RuntimeTransportError, RuntimeRejected, RuntimeProtocolError, SessionConflict):
            with self.transaction():
                self.repository.transition(key, "uncertain")
        except BaseException:
            # Preserve uncertainty on unexpected faults and cancellation, then propagate.
            with self.transaction():
                self.repository.transition(key, "uncertain")
            raise
        return True

    def active(self, allowed_roots: Collection[str]) -> dict[str, str]:
        """Read persistent ready sessions for the existing supervisor."""
        return {
            row.thread_id: row.root
            for row in self.repository.by_state("ready")
            if row.thread_id is not None
            and not row.recovery_error
            and self._allowed(row, allowed_roots)
        }

    def transition(
        self, session_id: UUID, action: SessionAction, live: LiveThread | None = None
    ) -> dict[str, object]:
        """Pause, resume or retire local management; never delete runtime history."""
        key = str(session_id)
        with self.transaction():
            record = self.view(key, live)
            if record is None:
                raise SessionConflict("Unknown session")
            target = action.target_state
            if record.state == target:
                return project(record)
            if not record.permits(action):
                raise SessionConflict(
                    "Lifecycle action blocked by state, configuration or active work"
                )
            self.repository.transition(key, target)
        return self.get(key, live)
