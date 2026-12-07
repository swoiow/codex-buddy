"""SQLite profile revision persistence."""

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from cells import json

from codex_buddy.domain.profiles import (
    ProfileHeader,
    ProfileKind,
    ProfileRevision,
    decode_profile_content,
)
from codex_buddy.storage.database import Database
from codex_buddy.wire import encode


class ProfileRepository:
    """Own SQL, row restoration and the profile write transaction."""

    def __init__(self, store: Database):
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
            content=decode_profile_content(kind, json.loads(row["content"])),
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
