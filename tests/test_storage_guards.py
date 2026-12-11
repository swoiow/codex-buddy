"""Guards added by the Storage+Services review fixes (S-M2, L-1/L-2/L-3/L-5)."""

import sqlite3
from uuid import uuid4

import pytest

from codex_buddy.domain.approval import (
    ApprovalAuditState,
    ApprovalMethod,
    ApprovalRequest,
)
from codex_buddy.domain.errors import JobConflict, ProvisioningConflict, SessionConflict
from codex_buddy.domain.jobs import JobRequest, JobState
from codex_buddy.services.conversations import ConversationHistory
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.services.sessions import ManagedSessions
from codex_buddy.storage.approval import ApprovalAuditRepository
from codex_buddy.storage.database import Database
from codex_buddy.storage.jobs import JobRepository
from codex_buddy.storage.sessions import SessionRepository
from codex_buddy.storage.workflows import WorkflowRepository


def test_initialize_is_idempotent_and_owns_the_session_index():
    store = Database(":memory:")
    try:
        store.initialize()
        store.initialize()
        indexes = {row["name"] for row in store.db.execute("PRAGMA index_list(jobs)")}
        assert "jobs_session_state_idx" in indexes
        columns = [
            row["name"] for row in store.db.execute("PRAGMA index_info(jobs_session_state_idx)")
        ]
        assert columns == ["session", "state", "due", "created"]
    finally:
        store.close()


def test_repository_constructors_do_not_commit_a_caller_transaction():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        with pytest.raises(RuntimeError, match="boom"):
            with store.transaction():
                jobs.enqueue(
                    JobRequest.from_payload(
                        {"id": str(uuid4()), "session": "s", "prompt": "do work"}
                    )
                )
                # Constructing every repository mid-transaction must neither
                # commit the caller's writes nor run recovery writes.
                JobRepository(store.db)
                SessionRepository(store.db)
                WorkflowRepository(store.db)
                ApprovalAuditRepository(store.db, store.transaction)
                raise RuntimeError("boom")
        assert jobs.list() == []
    finally:
        store.close()


def test_repository_constructors_do_not_run_recovery():
    store = Database(":memory:")
    try:
        store.db.execute(
            "INSERT INTO managed_sessions VALUES(?,?,?,?,?,NULL,'creating',?,?,'{}',NULL)",
            ("id-1", "n", "ws", "/root", "http://x", "2026-01-01", "2026-01-01"),
        )
        store.db.commit()
        SessionRepository(store.db)
        row = store.db.execute("SELECT state FROM managed_sessions WHERE id='id-1'").fetchone()
        assert row["state"] == "creating"
    finally:
        store.close()


def test_job_review_update_is_state_guarded():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        record = jobs.enqueue(
            JobRequest.from_payload({"id": str(uuid4()), "session": "s", "prompt": "do work"})
        )
        # A queued job cannot be review-accepted directly at the repository
        # boundary; the guarded UPDATE refuses and the state is untouched.
        with pytest.raises(JobConflict):
            jobs.job_repository.review(record["id"], JobState.ACCEPTED, "evidence")
        assert jobs.get(record["id"])["state"] == "queued"
    finally:
        store.close()


def test_session_transition_requires_expected_state():
    store = Database(":memory:")
    try:
        repository = store.sessions
        store.db.execute(
            "INSERT INTO managed_sessions VALUES(?,?,?,?,?,NULL,'queued',?,?,'{}',NULL)",
            ("id-1", "n", "ws", "/root", "http://x", "2026-01-01", "2026-01-01"),
        )
        store.db.commit()
        with pytest.raises(SessionConflict):
            repository.transition("id-1", "creating", expected="ready")
        repository.transition("id-1", "creating", expected="queued")
        row = store.db.execute("SELECT state FROM managed_sessions WHERE id='id-1'").fetchone()
        assert row["state"] == "creating"
    finally:
        store.close()


def test_workflow_state_requires_expected_state():
    store = Database(":memory:")
    try:
        repository = store.workflows
        store.db.execute(
            "INSERT INTO dynamic_workflows(id,manifest,workspace,state,created,updated,"
            "selection,plan,execution_mode,runtime_url) "
            "VALUES('w-1','{}','/root','queued','2026-01-01','2026-01-01','{}',NULL,"
            "'read-only',NULL)"
        )
        store.db.commit()
        with pytest.raises(ProvisioningConflict):
            repository.state("w-1", "submitted", expected="submitted")
        repository.state("w-1", "submitted", expected="queued")
        row = store.db.execute("SELECT state FROM dynamic_workflows WHERE id='w-1'").fetchone()
        assert row["state"] == "submitted"
    finally:
        store.close()


def test_approval_audit_terminal_states_cannot_be_overwritten():
    store = Database(":memory:")
    try:
        audit = store.approvals
        request = ApprovalRequest.from_payload(
            ApprovalMethod.COMMAND, {"threadId": "t", "turnId": "u"}, "t"
        )
        audit.append("a-1", request)
        # RESPONDED is unreachable from PENDING.
        assert audit.record("a-1", ApprovalAuditState.RESPONDED) is False
        assert audit.record("a-1", ApprovalAuditState.DECIDED) is True
        # A later disconnect must not regress a recorded decision.
        assert audit.record("a-1", ApprovalAuditState.DISCONNECTED) is False
        assert audit.history()[0].state == "decided"
        # EXPIRED is terminal: delivery bookkeeping cannot overwrite it.
        audit.append("a-2", request)
        assert audit.record("a-2", ApprovalAuditState.EXPIRED) is True
        assert audit.record("a-2", ApprovalAuditState.SENDING) is False
        assert audit.record("a-2", ApprovalAuditState.RESPONDED) is False
        states = {row.id: row.state for row in audit.history()}
        assert states["a-2"] == "expired"
    finally:
        store.close()


def test_nested_savepoint_cleanup_never_masks_the_original_error():
    store = Database(":memory:")
    try:
        with pytest.raises(ValueError, match="original failure"):
            with store.transaction():
                with store.transaction():
                    # Simulate an inner failure that already destroyed the
                    # savepoint (e.g. a whole-transaction rollback).
                    store.db.execute("RELEASE SAVEPOINT buddy_nested")
                    raise ValueError("original failure")
    finally:
        store.close()


def test_events_session_index_migrates_onto_existing_database(tmp_path):
    path = str(tmp_path / "legacy.db")
    legacy = sqlite3.connect(path)
    try:
        # Pre-index schema with a committed row, as an existing deployment has.
        legacy.execute("""CREATE TABLE events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
            session TEXT NOT NULL, body TEXT NOT NULL)""")
        legacy.execute("INSERT INTO events(id,session,body) VALUES('legacy-id','cli','{}')")
        legacy.commit()
        # Only the UNIQUE autoindex exists; no session index yet.
        names = {row[1] for row in legacy.execute("PRAGMA index_list(events)")}
        assert "events_session_seq_idx" not in names
    finally:
        legacy.close()
    store = Database(path)
    try:
        indexes = {row["name"] for row in store.db.execute("PRAGMA index_list(events)")}
        assert "events_session_seq_idx" in indexes
        columns = [
            row["name"] for row in store.db.execute("PRAGMA index_info(events_session_seq_idx)")
        ]
        assert columns == ["session", "seq"]
        # The pre-existing row survives the additive migration untouched.
        rows = store.db.execute("SELECT id,session FROM events").fetchall()
        assert [(row["id"], row["session"]) for row in rows] == [("legacy-id", "cli")]
    finally:
        store.close()


def test_database_constructs_each_repository_once_and_services_bind_them():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        evidence = TurnEvidence(store)
        conversations = ConversationHistory(store, evidence)
        sessions = ManagedSessions(store, {}, "")
        provisioning = ThreadProvisioning(store, jobs, sessions=sessions)
        # One construction site per repository: every service binds the
        # Database instance instead of building a second equivalent one.
        assert jobs.job_repository is store.jobs
        assert evidence.repository is store.evidence
        assert conversations.jobs is store.jobs
        assert conversations.sessions is store.sessions
        assert sessions.repository is store.sessions
        assert provisioning.repository is store.workflows
        assert provisioning.revisions is store.revisions
        assert provisioning.sessions is sessions
    finally:
        store.close()
