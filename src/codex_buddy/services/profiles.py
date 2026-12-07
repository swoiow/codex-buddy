"""Reusable profile versioning policy."""

from uuid import UUID

from codex_buddy.clock import utcnow
from codex_buddy.domain.errors import ProfileError
from codex_buddy.domain.profiles import (
    MAX_PROFILES,
    MAX_REVISIONS,
    ProfileConflict,
    ProfileHeader,
    ProfileRevision,
    ProfileSaveRequest,
)
from codex_buddy.storage.database import Database
from codex_buddy.storage.profiles import ProfileRepository


class Profiles:
    """Own reusable asset policy and CAS, without issuing SQL."""

    def __init__(self, store: Database) -> None:
        """Bind the profile persistence boundary."""
        self.repository = ProfileRepository(store)
        self.transaction = store.transaction

    def list(self) -> tuple[ProfileHeader, ...]:
        """Read current public asset metadata."""
        return self.repository.list()

    def get(self, profile_id: UUID, revision: int | None = None) -> ProfileRevision | None:
        """Read the latest or an immutable revision."""
        return self.repository.get(profile_id, revision)

    def save(self, request: ProfileSaveRequest) -> ProfileRevision:
        """Append one compare-and-swap revision; exact retry has no side effect."""
        expected = request.expected_revision
        with self.transaction(immediate=True):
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
