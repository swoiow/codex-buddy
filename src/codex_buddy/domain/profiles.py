"""Reusable profile identities and content contracts."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Self
from uuid import UUID

from codex_buddy.domain.composition import ModelChoice, RoleContent, TeamComposition
from codex_buddy.domain.errors import ErrorSemantics, FailureKind, ProfileError, RecoveryPolicy
from codex_buddy.domain.validation import bounded_text
from codex_buddy.wire import construct_record, encode


MAX_PROFILES = 128
MAX_REVISIONS = 64
MAX_CONTENT_BYTES = 96000


class ProfileConflict(ProfileError):
    """A stale or conflicting asset update must not overwrite a revision."""

    semantics = ErrorSemantics(FailureKind.CONFLICT, 409, False, RecoveryPolicy.OPERATOR_ACTION)


class ProfileKind(StrEnum):
    """The supported reusable asset variants."""

    ROLE = "role"
    TEAM = "team"


type ProfileContent = RoleContent | TeamComposition


def decode_profile_content(kind: ProfileKind, data: object) -> ProfileContent:
    """Restore only the declared asset variant, never an executable team."""
    if kind is ProfileKind.ROLE:
        return construct_record(RoleContent, data)
    return TeamComposition.from_payload(data, allow_selection=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class ProfileReference:
    """An exact immutable profile revision selected by the operator."""

    id: UUID
    revision: int

    def __post_init__(self) -> None:
        """Check the revision bound."""
        if type(self.id) is not UUID:
            raise ProfileError("Profile identity must be a UUID object")
        if type(self.revision) is not int or not 1 <= self.revision <= MAX_REVISIONS:
            raise ProfileError("Invalid profile revision")

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode a profile reference at the request boundary."""
        match data:
            case {"id": str(key), "revision": revision, **unexpected} if not unexpected:
                try:
                    profile_id = UUID(key)
                except ValueError as exc:
                    raise ProfileError("Invalid profile identity") from exc
                return cls(id=profile_id, revision=revision)
            case _:
                raise ProfileError("Invalid profile reference")


@dataclass(frozen=True, slots=True, kw_only=True)
class ProfileSaveRequest:
    """A complete immutable asset CAS command, not raw HTTP data."""

    id: UUID
    kind: ProfileKind
    name: str
    content: ProfileContent
    expected_revision: int

    def __post_init__(self) -> None:
        """Enforce the asset discriminant, name, context and revision budget."""
        if type(self.id) is not UUID:
            raise ProfileError("Profile identity must be a UUID object")
        if not isinstance(self.kind, ProfileKind):
            raise ProfileError("Invalid profile kind")
        object.__setattr__(self, "name", bounded_text(self.name, 100, ProfileError))
        if (
            type(self.expected_revision) is not int
            or not 0 <= self.expected_revision <= MAX_REVISIONS
        ):
            raise ProfileError("Invalid expected revision")
        match self.kind, self.content:
            case ProfileKind.ROLE, RoleContent():
                pass
            case ProfileKind.TEAM, TeamComposition() as team:
                if any(agent.selection is not ModelChoice.INHERIT for agent in team.agents):
                    raise ProfileError("Profile cannot bind execution settings")
                team.validate_context_budget("")
            case _:
                raise ProfileError("Profile kind and content disagree")
        if len(encode(self.content).encode("utf-8")) > MAX_CONTENT_BYTES:
            raise ProfileError("Profile exceeds byte budget")

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode exact external fields before invoking the service."""
        match data:
            case {
                "id": str(key),
                "kind": str(kind),
                "name": str(name),
                "content": content,
                "expected_revision": expected,
                **unexpected,
            } if not unexpected:
                try:
                    variant = ProfileKind(kind)
                    profile_id = UUID(key)
                except ValueError as exc:
                    raise ProfileError("Invalid profile kind or identity") from exc
                return cls(
                    id=profile_id,
                    kind=variant,
                    name=name,
                    content=decode_profile_content(variant, content),
                    expected_revision=expected,
                )
            case _:
                raise ProfileError("Invalid profile request")


def _validate_profile_identity(
    id: object,
    revision: object,
    kind: object,
    name: object,
    updated: object,
) -> None:
    """Reject restored profile metadata whose identity fields have wrong types."""
    if (
        type(id) is not UUID
        or type(revision) is not int
        or not 1 <= revision <= MAX_REVISIONS
        or not isinstance(kind, ProfileKind)
        or not isinstance(name, str)
        or not name
        or not isinstance(updated, str)
    ):
        raise ProfileError("Invalid restored profile metadata")


@dataclass(frozen=True, slots=True, kw_only=True)
class ProfileRevision:
    """A saved immutable asset revision with typed content."""

    id: UUID
    revision: int
    kind: ProfileKind
    name: str
    content: ProfileContent
    updated: str

    def __post_init__(self) -> None:
        """Reject restored revisions whose content disagrees with their kind."""
        _validate_profile_identity(self.id, self.revision, self.kind, self.name, self.updated)
        match self.kind, self.content:
            case ProfileKind.ROLE, RoleContent():
                pass
            case ProfileKind.TEAM, TeamComposition():
                pass
            case _:
                raise ProfileError("Restored profile kind and content disagree")


@dataclass(frozen=True, slots=True, kw_only=True)
class ProfileHeader:
    """Public asset metadata without the saved prompt content."""

    id: UUID
    revision: int
    kind: ProfileKind
    name: str
    updated: str

    def __post_init__(self) -> None:
        """Reject restored headers whose identity fields have wrong types."""
        _validate_profile_identity(self.id, self.revision, self.kind, self.name, self.updated)
