"""Explicit, non-executable role and team assets with immutable revisions."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Self
from uuid import UUID

from cells import json

from .composition import ModelChoice, RoleContent, TeamComposition, bounded_text
from .jobs import utcnow
from .store import encode


MAX_PROFILES = 128
MAX_REVISIONS = 64
MAX_CONTENT_BYTES = 96000


class ProfileConflict(ValueError):
    """A stale or conflicting asset update must not overwrite a revision."""


class ProfileKind(StrEnum):
    """The supported reusable asset variants."""

    ROLE = "role"
    TEAM = "team"


type ProfileContent = RoleContent | TeamComposition


def _decode_content(kind: ProfileKind, data: object) -> ProfileContent:
    """Restore only the declared asset variant, never an executable team."""
    if kind is ProfileKind.ROLE:
        return RoleContent.from_payload(data)
    return TeamComposition.from_payload(data, allow_selection=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class ProfileReference:
    """An exact immutable profile revision selected by the operator."""

    id: UUID
    revision: int

    def __post_init__(self) -> None:
        """Check the revision bound."""
        if type(self.revision) is not int or not 1 <= self.revision <= MAX_REVISIONS:
            raise ValueError("Invalid profile revision")

    @classmethod
    def from_payload(cls, data: object) -> Self:
        """Decode a profile reference at the request boundary."""
        match data:
            case {"id": str(key), "revision": revision} if len(data) == 2:
                return cls(id=UUID(key), revision=revision)
            case _:
                raise ValueError("Invalid profile reference")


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
        object.__setattr__(self, "name", bounded_text(self.name, 100))
        if (
            type(self.expected_revision) is not int
            or not 0 <= self.expected_revision <= MAX_REVISIONS
        ):
            raise ValueError("Invalid expected revision")
        match self.kind, self.content:
            case ProfileKind.ROLE, RoleContent():
                pass
            case ProfileKind.TEAM, TeamComposition() as team:
                if any(agent.selection is not ModelChoice.INHERIT for agent in team.agents):
                    raise ValueError("Profile cannot bind execution settings")
                team.validate_context_budget("")
            case _:
                raise ValueError("Profile kind and content disagree")
        if len(encode(self.content.to_payload()).encode("utf-8")) > MAX_CONTENT_BYTES:
            raise ValueError("Profile exceeds byte budget")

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
            } if len(data) == 5:
                variant = ProfileKind(kind)
                return cls(
                    id=UUID(key),
                    kind=variant,
                    name=name,
                    content=_decode_content(variant, content),
                    expected_revision=expected,
                )
            case _:
                raise ValueError("Invalid profile request")


@dataclass(frozen=True, slots=True, kw_only=True)
class ProfileRevision:
    """A saved immutable asset revision with typed content."""

    id: UUID
    revision: int
    kind: ProfileKind
    name: str
    content: ProfileContent
    updated: str

    def to_dict(self) -> dict[str, object]:
        """Declare the public projection for Cells UniversalSerializer."""
        return {
            "id": self.id,
            "revision": self.revision,
            "kind": self.kind,
            "name": self.name,
            "content": self.content.to_payload(),
            "updated": self.updated,
        }


class Profiles:
    """Store explicitly saved assets; never enqueue or allocate runtime work."""

    def __init__(self, store):
        """Create an independent, additive revision table."""
        self.db = store.db
        with self.db:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS profile_revisions (
                    id TEXT NOT NULL, revision INTEGER NOT NULL, kind TEXT NOT NULL,
                    name TEXT NOT NULL, content TEXT NOT NULL, updated TEXT NOT NULL,
                    PRIMARY KEY(id,revision)
                )
            """)

    def list(self):
        """Return bounded current metadata without all prompt bodies."""
        return [
            dict(row)
            for row in self.db.execute("""
                SELECT p.id,p.revision,p.kind,p.name,p.updated
                FROM profile_revisions p
                WHERE p.revision=(
                    SELECT MAX(r.revision) FROM profile_revisions r WHERE r.id=p.id
                )
                ORDER BY p.updated DESC,p.id
            """)
        ]

    def get(self, profile_id: UUID, revision: int | None = None) -> ProfileRevision | None:
        """Restore the latest or an exact immutable revision at the SQL boundary."""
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

    def save(self, request: ProfileSaveRequest) -> ProfileRevision:
        """Append one compare-and-swap revision; exact retry has no side effect."""
        key = str(request.id)
        expected = request.expected_revision
        with self.db:
            # @AI: Acquire the write lock before reading the CAS head.
            self.db.execute("BEGIN IMMEDIATE")
            current = self.get(request.id)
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
            else:
                count = self.db.execute(
                    "SELECT COUNT(DISTINCT id) FROM profile_revisions"
                ).fetchone()[0]
                if count >= MAX_PROFILES:
                    raise ValueError("Profile capacity exceeded")
            if expected >= MAX_REVISIONS:
                raise ValueError("Profile revision capacity exceeded")
            revision = ProfileRevision(
                id=request.id,
                revision=expected + 1,
                kind=request.kind,
                name=request.name,
                content=request.content,
                updated=utcnow(),
            )
            self.db.execute(
                "INSERT INTO profile_revisions VALUES(?,?,?,?,?,?)",
                (
                    key,
                    revision.revision,
                    revision.kind.value,
                    revision.name,
                    encode(revision.content.to_payload()),
                    revision.updated,
                ),
            )
            return revision
