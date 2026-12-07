"""A direct Python command must not defer identity parsing until persistence."""

from uuid import uuid4

import pytest

from codex_buddy.composition import RoleContent
from codex_buddy.jobs import JobRequest, Jobs
from codex_buddy.planning import PlanningRequest
from codex_buddy.profiles import ProfileKind, ProfileReference, ProfileSaveRequest
from codex_buddy.replanning import RevisionRequest
from codex_buddy.sessions import SessionCreateRequest
from codex_buddy.store import Store


def test_job_identity_is_established_before_ledger_write():
    key, workflow = uuid4(), uuid4()
    store = Store(":memory:")
    try:
        jobs = Jobs(store)
        for fields in (
            {"id": str(key)},
            {"workflow": str(workflow)},
            {"depends_on": (str(key),)},
            {"depends_on": [key]},
        ):
            with pytest.raises(ValueError):
                jobs.enqueue(JobRequest(**({"id": key, "session": "s", "prompt": "Work"} | fields)))
        assert not jobs.list()
        job = JobRequest.from_payload(
            {"id": str(key), "workflow": str(workflow), "session": "s", "prompt": "Work"}
        )
        assert job.id == key
        assert job.workflow == workflow
        assert jobs.enqueue(job)["id"] == str(key)
    finally:
        store.close()


def test_direct_command_construction_rejects_text_identity():
    key = str(uuid4())
    commands = (
        lambda: PlanningRequest(
            id=key, session="s", workspace_id="w", objective="Plan",
            max_agents=1, max_stages=1, profiles=(),
        ),
        lambda: ProfileReference(id=key, revision=1),
        lambda: ProfileSaveRequest(
            id=key, kind=ProfileKind.ROLE, name="Role",
            content=RoleContent(name="Role", base_prompt="Review"),
            expected_revision=0,
        ),
        lambda: RevisionRequest(
            id=key, expected_revision=1, boundary="b", reason="Revise", assignments=(),
        ),
        lambda: SessionCreateRequest(id=key, name="Session", workspace_id="w"),
    )
    for create in commands:
        with pytest.raises(ValueError):
            create()
