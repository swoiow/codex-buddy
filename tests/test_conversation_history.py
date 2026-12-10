"""Managed conversation reads preserve ledger identity and capture authority."""

import asyncio
from dataclasses import replace
from uuid import UUID, uuid4

import pytest

from codex_buddy.app import create_app
from codex_buddy.config import Config
from codex_buddy.domain.conversations import ConversationHistoryRequest
from codex_buddy.domain.errors import InputError
from codex_buddy.domain.evidence import HistoryProjection
from codex_buddy.domain.jobs import JobKind, JobRequest
from codex_buddy.domain.sessions import SessionCreateRequest
from codex_buddy.services.conversations import ConversationHistory
from codex_buddy.storage.database import Database
from codex_buddy.storage.evidence import EvidenceRepository
from codex_buddy.storage.jobs import JobRepository
from codex_buddy.storage.sessions import SessionRepository
from codex_buddy.wire import project


httpx = pytest.importorskip("httpx")


@pytest.fixture
def store():
    database = Database(":memory:")
    try:
        yield database
    finally:
        database.close()


def managed_session(store, thread=None):
    key = uuid4()
    repository = SessionRepository(store)
    with store.transaction():
        repository.insert(
            SessionCreateRequest(id=key, name="Conversation", workspace_id="test"),
            "workspace",
            "ws://runtime",
        )
        if thread is not None:
            repository.bind(str(key), thread)
    return key


def ledger_job(store, thread, index, *, created="2026-12-10T00:00:00+00:00", turn=None):
    with store.transaction():
        job = JobRepository(store).insert(
            JobRequest(id=UUID(int=index), session=thread, prompt=str(uuid4())), created
        )
        store.db.execute(
            "UPDATE jobs SET created=?,turn=? WHERE id=?", (created, turn, str(job.id))
        )
    return replace(job, created=created, turn=turn)


def test_pagination_is_stable_beyond_recent_queue_and_equal_timestamps(store):
    key = managed_session(store, "owned")
    expected = [ledger_job(store, "owned", index).id for index in range(1, 216)]
    excluded = ledger_job(store, "owned", 216)
    ledger_job(store, "other-thread", 217)
    with store.transaction():
        store.db.execute("UPDATE jobs SET kind='superseded' WHERE id=?", (str(excluded.id),))
        store.db.execute(
            "UPDATE jobs SET role='auditor',kind='summary' WHERE id=?", (str(expected[-1]),)
        )
    history = ConversationHistory(store)
    request = ConversationHistoryRequest.from_params(str(key), "17")
    observed = []
    while True:
        page = history.read(request, capture_text=True)
        ids = [entry.job.id for entry in page.entries]
        assert ids == sorted(ids)
        if not observed:
            assert page.entries[-1].job.role == "auditor"
            assert page.entries[-1].job.kind is JobKind.SUMMARY
        observed = ids + observed
        if page.next_cursor is None:
            break
        request = ConversationHistoryRequest.from_params(str(key), "17", page.next_cursor)
    assert observed == expected


def test_newer_insert_does_not_shift_older_page_boundary(store):
    key = managed_session(store, "owned")
    old = ledger_job(store, "owned", 1, created="2026-12-09T00:00:00+00:00")
    ledger_job(store, "owned", 2)
    history = ConversationHistory(store)
    page = history.read(ConversationHistoryRequest.from_params(str(key), "1"), capture_text=True)
    ledger_job(store, "owned", 3, created="2026-12-11T00:00:00+00:00")
    older = history.read(
        ConversationHistoryRequest.from_params(str(key), "1", page.next_cursor), capture_text=True
    )
    assert [entry.job.id for entry in older.entries] == [old.id]
    assert older.next_cursor is None


@pytest.mark.parametrize("state", ["ready", "paused", "retired"])
def test_exact_turn_evidence_and_capture_redaction_preserve_ledger_state(store, state):
    key = managed_session(store, "owned")
    job = ledger_job(store, "owned", 1, turn="turn")
    ledger_job(store, "owned", 2, turn="missing")
    ledger_job(store, "owned", 3)
    evidence = EvidenceRepository(store)
    for thread, text in (("owned", str(uuid4())), ("other", str(uuid4()))):
        evidence.register(thread, "turn", "completed", True)
        evidence.complete(
            thread,
            "turn",
            HistoryProjection(
                state="complete",
                item_id="item",
                selection="final",
                text=text,
                digest=text,
                truncated=False,
            ),
        )
    with store.transaction():
        store.db.execute("UPDATE managed_sessions SET state=? WHERE id=?", (state, str(key)))
    history = ConversationHistory(store)
    request = ConversationHistoryRequest.from_params(str(key))
    captured = history.read(request, capture_text=True)
    redacted = history.read(request, capture_text=False)
    assert captured.entries[0].runtime == evidence.get("owned", "turn")
    assert redacted.entries[0].runtime.text is None
    assert redacted.entries[0].runtime.digest == captured.entries[0].runtime.digest
    assert [entry.runtime for entry in captured.entries[1:]] == [None, None]
    assert redacted.entries[0].job.state == job.state
    assert project(captured)["entries"][0]["job"] == project(job)
    assert evidence.get("owned", "turn").text == captured.entries[0].runtime.text


def test_unallocated_unknown_and_cross_binding_cursors(store):
    key = managed_session(store)
    history = ConversationHistory(store)
    empty = history.read(ConversationHistoryRequest.from_params(str(key)), capture_text=False)
    assert empty.thread_id is None and not empty.entries and empty.next_cursor is None
    assert (
        history.read(ConversationHistoryRequest.from_params(str(uuid4())), capture_text=True)
        is None
    )
    bound = managed_session(store, "owned")
    ledger_job(store, "owned", 1)
    ledger_job(store, "owned", 2)
    page = history.read(ConversationHistoryRequest.from_params(str(bound), "1"), capture_text=True)
    with pytest.raises(InputError):
        ConversationHistoryRequest.from_params(str(key), "1", page.next_cursor)
    request = ConversationHistoryRequest.from_params(str(bound), "1", page.next_cursor)
    with store.transaction():
        store.db.execute(
            "UPDATE managed_sessions SET thread_id='changed' WHERE id=?", (str(bound),)
        )
    with pytest.raises(InputError):
        history.read(request, capture_text=True)


@pytest.mark.parametrize("limit", ["0", "51", "-1", "1.5", "", " 2", "２"])
def test_invalid_page_sizes_are_rejected(limit):
    with pytest.raises(InputError):
        ConversationHistoryRequest.from_params(str(uuid4()), limit)


@pytest.mark.parametrize("cursor", ["", "!invalid", "W10", "e30", "a" * 2049])
def test_invalid_cursors_are_rejected(cursor):
    with pytest.raises(InputError):
        ConversationHistoryRequest.from_params(str(uuid4()), cursor=cursor)


def test_history_http_authority_queries_and_projection(tmp_path):
    database = str(tmp_path / "history.db")
    store = Database(database)
    key = managed_session(store, "owned")
    job = ledger_job(store, "owned", 1)
    store.close()

    async def scenario(enable_write):
        app = create_app(
            Config(
                database,
                "a" * 32,
                "b" * 32,
                (),
                enable_write=enable_write,
                operator_token="c" * 32,
            )
        )
        await app.start()
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                path = f"/api/v1/sessions/{key}/history"
                headers = {"Authorization": "Bearer " + "c" * 32}
                response = await client.get(path, headers=headers)
                if not enable_write:
                    assert response.status_code == 403
                    return
                assert response.status_code == 200
                assert response.json()["entries"][0]["job"]["id"] == str(job.id)
                assert response.json()["capture_text"] is False
                assert (await client.get(path)).status_code == 401
                for query in ("?limit=0", "?limit=51", "?cursor=bad", "?limit=1&limit=2", "?x=1"):
                    assert (await client.get(path + query, headers=headers)).status_code == 400
                assert (
                    await client.get(f"/api/v1/sessions/{uuid4()}/history", headers=headers)
                ).status_code == 404
                assert (
                    await client.get("/api/v1/sessions/owned/history", headers=headers)
                ).status_code == 400
        finally:
            await app.stop()

    asyncio.run(scenario(False))
    asyncio.run(scenario(True))
