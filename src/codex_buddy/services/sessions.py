"""Reusable session lifecycle and ownership."""

from collections.abc import Awaitable, Callable, Collection, Sequence
from uuid import UUID

from codex_buddy.domain.binding import BindingOwner, ExecutionMode, OwnerKind, RuntimeBinding
from codex_buddy.domain.errors import PolicyAuthorityError, SessionConflict, WorkspaceError
from codex_buddy.domain.models import ModelSelection
from codex_buddy.domain.sessions import (
    SessionAction,
    SessionCreateRequest,
    SessionRecord,
    SessionView,
)
from codex_buddy.domain.turns import LiveThread
from codex_buddy.domain.workspaces import WorkspaceCatalog, canonical_root, resolve_workspace
from codex_buddy.runtime.errors import (
    RuntimeProtocolError,
    RuntimeRejected,
    RuntimeTransportError,
)
from codex_buddy.storage.database import Database
from codex_buddy.wire import project


class ManagedSessions:
    """Authorize reusable thread ownership and lifecycle independently of SQL."""

    def __init__(
        self,
        store: Database,
        catalog: WorkspaceCatalog,
        runtime_url: str,
        providers: Collection[str] = (),
    ) -> None:
        """Bind the deployment authority, persistence and transaction scope."""
        self.repository = store.sessions
        self.transaction = store.transaction
        self.catalog = catalog
        self.runtime_url = runtime_url
        self.providers = providers

    def _resolve_selection(
        self,
        row: SessionRecord,
        allowed_roots: Collection[str] | None = None,
    ) -> ModelSelection | None:
        item = self.catalog.get(row.workspace_id)
        if (
            not item
            or item.path != row.root
            or not self.runtime_url
            or self.runtime_url != row.runtime_url
            or (allowed_roots is not None and row.root not in allowed_roots)
        ):
            raise SessionConflict("Session workspace or runtime binding unavailable")
        if canonical_root(row.root) != row.root:
            raise SessionConflict("Session workspace binding changed")
        selection = row.selection
        if selection is not None:
            selection.authorize(self.providers)
        return selection

    def _allowed(self, row: SessionRecord, allowed_roots: Collection[str] | None = None) -> bool:
        try:
            self._resolve_selection(row, allowed_roots)
        except (SessionConflict, PolicyAuthorityError, WorkspaceError):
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
            can_prune=state == "ready" and idle and recoverable and thread is not None,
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

    def selection_for_thread(self, thread: str) -> ModelSelection | None:
        """Read one eligible session's default selection for job inheritance."""
        row = self.repository.by_thread(thread)
        if row is None or row.state != "ready" or row.recovery_error:
            raise SessionConflict("Session binding unavailable")
        return self._resolve_selection(row)

    def binding_for_thread(self, thread: str) -> RuntimeBinding | None:
        """Read a reusable session binding without exposing credentials or paths to clients."""
        row = self.repository.by_thread(thread)
        if row is None:
            return None
        if row.recovery_error:
            raise SessionConflict("Session binding unavailable")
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
        self,
        request: SessionCreateRequest,
        *,
        capacity_available: bool,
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
            except (SessionConflict, PolicyAuthorityError, WorkspaceError):
                continue
            break
        else:
            return False
        key = row.id
        with self.transaction():
            self.repository.transition(key, "creating", expected="queued")
        try:
            thread = await allocate(row.root, selection)
            with self.transaction():
                self.repository.bind(key, thread)
        except (RuntimeTransportError, RuntimeRejected, RuntimeProtocolError, SessionConflict):
            with self.transaction():
                self.repository.transition(key, "uncertain", expected="creating")
        except BaseException:
            # Preserve uncertainty on unexpected faults and cancellation, then propagate.
            with self.transaction():
                self.repository.transition(key, "uncertain", expected="creating")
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
        self,
        session_id: UUID,
        action: SessionAction,
        live: LiveThread | None = None,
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
            self.repository.transition(key, target, expected=record.state)
        return self.get(key, live)
