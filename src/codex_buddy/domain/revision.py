"""Immutable revision commands and records, independent of persistence and execution."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Self
from uuid import UUID

from codex_buddy.domain.composition import MAX_ASSIGNMENTS, Assignment, SuperTeam
from codex_buddy.domain.errors import RevisionConflict
from codex_buddy.domain.validation import bounded_text


MAX_REVISIONS = 16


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
            case {"action": str(action), "expected_revision": expected, **unexpected} if (
                not unexpected
            ):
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
        if type(self.id) is not UUID:
            raise RevisionConflict("Revision identity must be a UUID object")
        if (
            type(self.expected_revision) is not int
            or not 1 <= self.expected_revision <= MAX_REVISIONS
        ):
            raise RevisionConflict("Invalid expected revision")
        if not isinstance(self.boundary, str) or not 0 < len(self.boundary) <= 64:
            raise RevisionConflict("Invalid dispatch boundary")
        if (
            not isinstance(self.assignments, tuple)
            or not 1 <= len(self.assignments) <= MAX_ASSIGNMENTS
            or any(not isinstance(item, Assignment) for item in self.assignments)
        ):
            raise RevisionConflict("Invalid assignment count or element type")
        object.__setattr__(self, "reason", bounded_text(self.reason, 2000, RevisionConflict))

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
                **unexpected,
            } if not unexpected and 1 <= len(items) <= MAX_ASSIGNMENTS:
                try:
                    request_id = UUID(key)
                except ValueError as exc:
                    raise RevisionConflict("Invalid revision identity") from exc
                return cls(
                    id=request_id,
                    expected_revision=expected,
                    boundary=boundary,
                    reason=reason,
                    assignments=tuple(Assignment.from_payload(item) for item in items),
                )
            case _:
                raise RevisionConflict("Invalid revision request")


@dataclass(frozen=True, slots=True, kw_only=True)
class RevisionEvidence:
    """Independently reviewed accepted stage evidence at the revision boundary."""

    assignment_id: str
    job_id: UUID
    turn: str
    evidence: str

    def __post_init__(self) -> None:
        """Reject restored evidence whose identity fields have the wrong type."""
        if (
            not isinstance(self.assignment_id, str)
            or not self.assignment_id
            or type(self.job_id) is not UUID
            or not isinstance(self.turn, str)
            or not isinstance(self.evidence, str)
        ):
            raise RevisionConflict("Invalid restored revision evidence")


@dataclass(frozen=True, slots=True, kw_only=True)
class RevisionRecord:
    """Restored immutable revision and authorization metadata."""

    workflow: UUID
    revision: int
    request: RevisionRequest
    plan: SuperTeam
    evidence: tuple[RevisionEvidence, ...]
    created: str

    def __post_init__(self) -> None:
        """Reject restored records that cannot be an immutable revision."""
        if (
            type(self.workflow) is not UUID
            or type(self.revision) is not int
            or not 1 <= self.revision <= MAX_REVISIONS
            or not isinstance(self.request, RevisionRequest)
            or not isinstance(self.plan, SuperTeam)
            or not isinstance(self.evidence, tuple)
            or any(not isinstance(item, RevisionEvidence) for item in self.evidence)
            or not isinstance(self.created, str)
        ):
            raise RevisionConflict("Invalid restored revision record")
