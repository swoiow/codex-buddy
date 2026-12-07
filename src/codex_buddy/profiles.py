"""Explicit, non-executable role and team assets with immutable revisions."""

from uuid import UUID

from cells import json

from .composition import bounded_text, compile_plan, indexed
from .jobs import utcnow
from .store import encode


MAX_PROFILES = 128
MAX_REVISIONS = 64
MAX_CONTENT_BYTES = 96000


class ProfileConflict(ValueError):
    """A stale or conflicting asset update must not overwrite a revision."""


def normalize_content(kind, content):
    """Validate reusable instructions without execution authority or task identity."""
    if not isinstance(content, dict):
        raise ValueError("Invalid profile content")
    if kind == "role":
        if set(content) != {"name", "base_prompt"}:
            raise ValueError("Invalid role profile")
        result = {
            "name": bounded_text(content["name"], 100),
            "base_prompt": bounded_text(content["base_prompt"], 8000),
        }
    elif kind == "team":
        if set(content) != {"roles", "agents", "assignments"}:
            raise ValueError("Invalid team profile")
        # @AI: Assets cannot bind a workspace, runtime, credentials or an execution ID.
        indexed(content["agents"], {"id", "role_id"}, 8)
        plan, _ = compile_plan(
            {
                "id": str(UUID(int=0)),
                "version": 2,
                "workspace_id": "template",
                "objective": "Validate reusable team structure",
                **content,
            }
        )
        result = {key: plan[key] for key in ("roles", "agents", "assignments")}
    else:
        raise ValueError("Invalid profile kind")
    if len(encode(result).encode("utf-8")) > MAX_CONTENT_BYTES:
        raise ValueError("Profile exceeds byte budget")
    return result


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

    def get(self, key, revision=None):
        """Read the latest or an exact immutable revision."""
        key = str(UUID(key))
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
        return {**dict(row), "content": json.loads(row["content"])} if row else None

    def save(self, data):
        """Append one compare-and-swap revision; exact retry has no side effect."""
        if not isinstance(data, dict) or set(data) != {
            "id",
            "kind",
            "name",
            "content",
            "expected_revision",
        }:
            raise ValueError("Invalid profile request")
        key = str(UUID(data["id"]))
        kind = data["kind"]
        name = bounded_text(data["name"], 100)
        expected = data["expected_revision"]
        if type(expected) is not int or not 0 <= expected <= MAX_REVISIONS:
            raise ValueError("Invalid expected revision")
        content = normalize_content(kind, data["content"])
        with self.db:
            # @AI: Acquire the write lock before reading the CAS head.
            self.db.execute("BEGIN IMMEDIATE")
            current = self.get(key)
            if current:
                if current["kind"] != kind:
                    raise ProfileConflict("Profile kind is immutable")
                same = current["name"] == name and current["content"] == content
                if same and current["revision"] in (expected, expected + 1):
                    return current
                if expected != current["revision"]:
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
            self.db.execute(
                "INSERT INTO profile_revisions VALUES(?,?,?,?,?,?)",
                (key, expected + 1, kind, name, encode(content), utcnow()),
            )
            return self.get(key, expected + 1)
