"""Planning job orchestration."""

from uuid import UUID

from codex_buddy.domain.composition import CompletionPolicy
from codex_buddy.domain.errors import PlanningConflict
from codex_buddy.domain.jobs import JobKind, JobRequest
from codex_buddy.domain.planning import INSTRUCTIONS, PlanningRequest, parse_proposal
from codex_buddy.domain.turns import LiveThread
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.profiles import Profiles
from codex_buddy.services.sessions import ManagedSessions
from codex_buddy.storage.planning import PlanningRepository
from codex_buddy.wire import encode, project


class Planning:
    """Authorize a planner job and derive proposals independently of SQL."""

    def __init__(
        self,
        jobs: Jobs,
        evidence: TurnEvidence,
        sessions: ManagedSessions,
        profiles: Profiles,
        repository: PlanningRepository,
    ) -> None:
        """Bind the existing ledger, repository and business authorities."""
        self.jobs = jobs
        self.evidence = evidence
        self.sessions = sessions
        self.profiles = profiles
        self.repository = repository

    def enqueue(
        self,
        request: PlanningRequest,
        connections: tuple[LiveThread, ...] = (),
    ) -> dict[str, object]:
        """Authorize one bounded planner turn without allocating an execution plan."""
        old = self.repository.get(request.id)
        if old is not None:
            if old != request:
                raise PlanningConflict("Planner request identity conflict")
            return self.read(request.id)
        target = next(
            (
                item
                for item in self.sessions.views(connections)
                if item.thread_id == request.session
            ),
            None,
        )
        if (
            not target
            or not target.available
            or not target.can_pause
            or target.workspace_id != request.workspace_id
        ):
            raise PlanningConflict("Select an idle ready session in the current workspace")
        assets = []
        for ref in request.profiles:
            asset = self.profiles.get(ref.id, ref.revision)
            if asset is None:
                raise PlanningConflict("Unknown profile revision")
            assets.append(asset)
        prompt = (
            INSTRUCTIONS
            + "\n\nPlanning input (JSON): "
            + encode(
                {
                    "objective": request.objective,
                    "max_agents": request.max_agents,
                    "max_stages": request.max_stages,
                    "profiles": project(assets),
                }
            )
        )
        if len(prompt) > 16000:
            raise PlanningConflict("Planning context exceeds prompt budget")
        with self.jobs.transaction():
            self.jobs.enqueue(
                JobRequest(
                    id=request.id,
                    session=request.session,
                    prompt=prompt,
                    completion_policy=CompletionPolicy.RUNTIME_COMPLETED,
                    kind=JobKind.PLANNER,
                ),
                commit=False,
            )
            self.repository.insert(request)
        return self.read(request.id)

    def read(self, request_id: UUID) -> dict[str, object] | None:
        """Read the exact planner result; invalid or missing evidence fails closed."""
        request = self.repository.get(request_id)
        if request is None:
            return None
        job = self.jobs.get_record(request_id)
        if job is None:
            raise RuntimeError("Persisted planning request has no ledger job")
        state = job.state.value
        proposal = None
        digest = None
        if state == "accepted":
            runtime = (
                self.evidence.read(job.session, job.turn, capture_text=True) if job.turn else None
            )
            if runtime and runtime.state == "queued":
                state = "projecting"
            elif (
                runtime
                and runtime.state == "complete"
                and runtime.turn_status == "completed"
                # Some provider chains never mark phase=final_answer, so the
                # last agent message of a completed turn is the proposal
                # source there; parse_proposal stays the strict shape gate.
                and runtime.selection in ("final_answer", "last_agent_message")
                and not runtime.truncated
                and runtime.digest
            ):
                try:
                    proposal = project(parse_proposal(runtime.text, request))
                    digest = runtime.digest
                    state = "proposed"
                except (ValueError, RecursionError):
                    state = "invalid"
            else:
                state = "unavailable"
        return {"request": project(request), "state": state, "proposal": proposal, "digest": digest}

    def list(self) -> list[dict[str, object]]:
        """Return recent authorized requests without raw model output."""
        return self.repository.list()
