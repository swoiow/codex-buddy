"""Explicit, non-executable role and team assets with immutable revisions."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import Self
from uuid import UUID

from cells import json

from .errors import ProfileError
from .composition import ModelChoice, RoleContent, TeamComposition, bounded_text
from .jobs import utcnow
from .store import Store
from .wire import construct_record, encode


MAX_PROFILES = 128
MAX_REVISIONS = 64
MAX_CONTENT_BYTES = 96000


class ProfileConflict(ProfileError):
    """A stale or conflicting asset update must not overwrite a revision."""


class ProfileKind(StrEnum):
    """The supported reusable asset variants."""

    ROLE = "role"
    TEAM = "team"


type ProfileContent = RoleContent | TeamComposition


def _decode_content(kind: ProfileKind, data: object) -> ProfileContent:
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
                return cls(id=UUID(key), revision=revision)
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
        object.__setattr__(self, "name", bounded_text(self.name, 100))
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
                variant = ProfileKind(kind)
                return cls(
                    id=UUID(key),
                    kind=variant,
                    name=name,
                    content=_decode_content(variant, content),
                    expected_revision=expected,
                )
            case _:
                raise ProfileError("Invalid profile request")


@dataclass(frozen=True, slots=True, kw_only=True)
class ProfileRevision:
    """A saved immutable asset revision with typed content."""

    id: UUID
    revision: int
    kind: ProfileKind
    name: str
    content: ProfileContent
    updated: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ProfileHeader:
    """Public asset metadata without the saved prompt content."""

    id: UUID
    revision: int
    kind: ProfileKind
    name: str
    updated: str


class ProfileRepository:
    """Own SQL, row restoration and the profile write transaction."""

    def __init__(self, store: Store):
        """Create the profile persistence schema."""
        self.db = store.db
        with self.db:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS profile_revisions (
                    id TEXT NOT NULL, revision INTEGER NOT NULL, kind TEXT NOT NULL,
                    name TEXT NOT NULL, content TEXT NOT NULL, updated TEXT NOT NULL,
                    PRIMARY KEY(id,revision)
                )
            """)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Acquire the write lock before reading the revision head."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield

    def list(self) -> tuple[ProfileHeader, ...]:
        """Read current headers without loading prompt bodies."""
        return tuple(
            ProfileHeader(
                id=UUID(row["id"]),
                revision=row["revision"],
                kind=ProfileKind(row["kind"]),
                name=row["name"],
                updated=row["updated"],
            )
            for row in self.db.execute("""
                SELECT p.id,p.revision,p.kind,p.name,p.updated
                FROM profile_revisions p
                WHERE p.revision=(
                    SELECT MAX(r.revision) FROM profile_revisions r WHERE r.id=p.id
                )
                ORDER BY p.updated DESC,p.id
            """)
        )

    def get(self, profile_id: UUID, revision: int | None = None) -> ProfileRevision | None:
        """Restore exactly one revision from the persistence boundary."""
        key = str(profile_id)
        if revision is None:
            row = self.db.execute(
                "SELECT * FROM profile_revisions WHERE id=? ORDER BY revision DESC LIMIT 1",
                (key,),
            ).fetchone()
        else:
            row = self.db.execute(
                "SELECT * FROM profile_revisions WHERE id=? AND revision=?",
                (key, revision),
            ).fetchone()
        if row is None:
            return None
        kind = ProfileKind(row["kind"])
        return ProfileRevision(
            id=UUID(row["id"]),
            revision=row["revision"],
            kind=kind,
            name=row["name"],
            content=_decode_content(kind, json.loads(row["content"])),
            updated=row["updated"],
        )

    def count(self) -> int:
        """Count distinct assets rather than revisions."""
        return self.db.execute("SELECT COUNT(DISTINCT id) FROM profile_revisions").fetchone()[0]

    def append(self, revision: ProfileRevision) -> None:
        """Write an authorized revision within the caller's transaction."""
        self.db.execute(
            "INSERT INTO profile_revisions VALUES(?,?,?,?,?,?)",
            (
                str(revision.id),
                revision.revision,
                revision.kind.value,
                revision.name,
                encode(revision.content),
                revision.updated,
            ),
        )


class Profiles:
    """Own reusable asset policy and CAS, without issuing SQL."""

    def __init__(self, store: Store):
        """Bind the profile persistence boundary."""
        self.repository = ProfileRepository(store)

    def list(self) -> tuple[ProfileHeader, ...]:
        """Read current public asset metadata."""
        return self.repository.list()

    def get(self, profile_id: UUID, revision: int | None = None) -> ProfileRevision | None:
        """Read the latest or an immutable revision."""
        return self.repository.get(profile_id, revision)

    def save(self, request: ProfileSaveRequest) -> ProfileRevision:
        """Append one compare-and-swap revision; exact retry has no side effect."""
        expected = request.expected_revision
        with self.repository.transaction():
            current = self.repository.get(request.id)
            if current is not None:
                if current.kind is not request.kind:
                    raise ProfileConflict("Profile kind is immutable")
                same = current.name == request.name and current.content == request.content
                if same and current.revision in (expected, expected + 1):
                    return current
                if expected != current.revision:
                    raise ProfileConflict("Profile revision changed")
            elif expected:
                raise ProfileConflict("Profile does not exist")
            elif self.repository.count() >= MAX_PROFILES:
                raise ProfileError("Profile capacity exceeded")
            if expected >= MAX_REVISIONS:
                raise ProfileError("Profile revision capacity exceeded")
            revision = ProfileRevision(
                id=request.id,
                revision=expected + 1,
                kind=request.kind,
                name=request.name,
                content=request.content,
                updated=utcnow(),
            )
            self.repository.append(revision)
            return revision
