"""A direct Python command must not defer identity parsing until persistence."""

from dataclasses import replace
from uuid import uuid4

import pytest

from codex_buddy.domain.composition import Assignment, RoleContent
from codex_buddy.domain.jobs import JobRequest
from codex_buddy.services.jobs import Jobs
from codex_buddy.domain.planning import PlanningRequest
from codex_buddy.domain.profiles import ProfileKind, ProfileReference, ProfileSaveRequest
from codex_buddy.domain.revision import RevisionRequest
from codex_buddy.domain.sessions import SessionCreateRequest
from codex_buddy.storage.database import Database


def test_job_identity_is_established_before_ledger_write():
    key, workflow = uuid4(), uuid4()
    store = Database(":memory:")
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
    key = uuid4()
    assignment = Assignment(
        id="stage",
        agent_id="agent",
        stage="Review",
        task="Check the result",
        acceptance=("Result independently verified",),
        depends_on=(),
    )
    commands = (
        PlanningRequest(
            id=key,
            session="s",
            workspace_id="w",
            objective="Plan",
            max_agents=1,
            max_stages=1,
            profiles=(),
        ),
        ProfileReference(id=key, revision=1),
        ProfileSaveRequest(
            id=key,
            kind=ProfileKind.ROLE,
            name="Role",
            content=RoleContent(name="Role", base_prompt="Review"),
            expected_revision=0,
        ),
        RevisionRequest(
            id=key,
            expected_revision=1,
            boundary="b",
            reason="Revise",
            assignments=(assignment,),
        ),
        SessionCreateRequest(id=key, name="Session", workspace_id="w"),
    )
    for command in commands:
        with pytest.raises(ValueError):
            replace(command, id=str(key))
