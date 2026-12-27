"""Rollout pruning invariants, service flow and token-usage recording."""

import asyncio
import json
from uuid import uuid4

import pytest

from codex_buddy.config import Config
from codex_buddy.domain.errors import PruningError
from codex_buddy.domain.events import Event, EventSource, TurnUsage
from codex_buddy.domain.pruning import prune_rollout, validate_rollout
from codex_buddy.domain.sessions import SessionCreateRequest
from codex_buddy.domain.workspaces import WorkspaceSpec
from codex_buddy.runtime.rpc import ThreadNotification
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.pruning import RolloutPruning
from codex_buddy.services.sessions import ManagedSessions
from codex_buddy.services.supervision import ThreadNotificationSink
from codex_buddy.storage.database import Database


THREAD = "01a20000-0000-7000-8000-000000000001"


def record(kind, payload):
    return {"timestamp": "2026-12-27T00:00:00Z", "ordinal": 0, "type": kind, "payload": payload}


def message(turn, role, text, phase=None):
    payload = {
        "type": "message",
        "id": f"msg-{turn}-{role}-{text[:8]}",
        "role": role,
        "content": [{"type": "input_text", "text": text}],
        "internal_chat_message_metadata_passthrough": {"turn_id": turn},
    }
    if phase:
        payload["phase"] = phase
    return record("response_item", payload)


def turn_records(index, *, tools=1, commentary=True):
    turn = f"turn-{index}"
    records = [
        record("event_msg", {"type": "task_started", "turn_id": turn}),
        record("turn_context", {"turn_id": turn, "cwd": "/ws", "model": "m"}),
        message(turn, "user", f"question {index}"),
    ]
    if commentary:
        records.append(message(turn, "assistant", f"working {index}", phase="commentary"))
    records.append(
        record(
            "response_item",
            {
                "type": "reasoning",
                "id": f"rs-{index}",
                "summary": [],
                "internal_chat_message_metadata_passthrough": {"turn_id": turn},
            },
        )
    )
    for tool in range(tools):
        call_id = f"call-{index}-{tool}"
        records.append(
            record(
                "response_item",
                {
                    "type": "function_call",
                    "id": f"fc-{index}-{tool}",
                    "name": "exec",
                    "arguments": "{}",
                    "call_id": call_id,
                    "internal_chat_message_metadata_passthrough": {"turn_id": turn},
                },
            )
        )
        records.append(
            record(
                "response_item",
                {
                    "type": "function_call_output",
                    "id": f"fo-{index}-{tool}",
                    "call_id": call_id,
                    "output": "x" * 400,
                    "internal_chat_message_metadata_passthrough": {"turn_id": turn},
                },
            )
        )
        records.append(
            record(
                "event_msg",
                {
                    "type": "item_completed",
                    "thread_id": THREAD,
                    "turn_id": turn,
                    "item": {"id": f"fc-{index}-{tool}", "type": "function_call"},
                },
            )
        )
    records.append(message(turn, "assistant", f"answer {index}", phase="final_answer"))
    records.append(
        record(
            "event_msg",
            {"type": "task_complete", "turn_id": turn, "last_agent_message": f"answer {index}"},
        )
    )
    return records


def rollout(turns=13):
    records = [
        record(
            "session_meta",
            {
                "id": THREAD,
                "session_id": THREAD,
                "cwd": "/ws",
                "model_provider": "p",
                "base_instructions": {"text": "be helpful"},
            },
        )
    ]
    for index in range(turns):
        records.extend(turn_records(index))
    return records


def test_prune_keeps_recent_turns_and_strips_old_tool_traffic():
    source = rollout(13)
    pruned = prune_rollout(source, source_thread_id=THREAD, new_thread_id="new-thread")
    stats = pruned.stats
    assert (stats.turns_total, stats.turns_pruned) == (13, 3)
    assert stats.tool_pairs_removed == 3
    assert stats.reasoning_removed == 3
    assert stats.commentary_removed == 3
    assert stats.estimated_tokens_after < stats.estimated_tokens_before
    validate_rollout(list(pruned.records), "new-thread")
    payloads = [r["payload"] for r in pruned.records]
    texts = [item["content"][0]["text"] for item in payloads if item.get("type") == "message"]
    # Old turns keep user + final only; recent turns keep everything.
    assert "question 0" in texts and "answer 0" in texts
    assert "working 0" not in texts and "working 12" in texts
    tool_turns = {
        item["internal_chat_message_metadata_passthrough"]["turn_id"]
        for item in payloads
        if item.get("type") == "function_call"
    }
    assert tool_turns == {f"turn-{index}" for index in range(3, 13)}
    # item_completed mirrors of removed calls are gone, kept ones remain.
    mirrors = [item["item"]["id"] for item in payloads if item.get("type") == "item_completed"]
    assert "fc-0-0" not in mirrors and "fc-12-0" in mirrors
    # Source records are not mutated.
    assert source[0]["payload"]["id"] == THREAD


def test_prune_refuses_when_nothing_beyond_kept_window():
    with pytest.raises(PruningError):
        prune_rollout(rollout(10), source_thread_id=THREAD, new_thread_id="n")


def test_prune_fails_closed_on_broken_invariants():
    broken = rollout(13)
    broken = [
        r
        for r in broken
        if not (
            r["payload"].get("type") == "function_call_output"
            and r["payload"].get("call_id") == "call-0-0"
        )
    ]
    with pytest.raises(PruningError):
        prune_rollout(broken, source_thread_id=THREAD, new_thread_id="n")
    wrong_identity = rollout(13)
    with pytest.raises(PruningError):
        prune_rollout(wrong_identity, source_thread_id="other", new_thread_id="n")
    no_meta = rollout(13)[1:]
    with pytest.raises(PruningError):
        prune_rollout(no_meta, source_thread_id=THREAD, new_thread_id="n")


def test_prune_keeps_last_assistant_message_without_phase():
    records = [record("session_meta", {"id": THREAD, "session_id": THREAD, "cwd": "/ws"})]
    for index in range(12):
        turn = f"t-{index}"
        records.append(record("event_msg", {"type": "task_started", "turn_id": turn}))
        records.append(message(turn, "user", f"q{index}"))
        records.append(message(turn, "assistant", f"draft {index}"))
        records.append(message(turn, "assistant", f"final {index}"))
        records.append(record("event_msg", {"type": "task_complete", "turn_id": turn}))
    pruned = prune_rollout(records, source_thread_id=THREAD, new_thread_id="n")
    texts = [
        r["payload"]["content"][0]["text"]
        for r in pruned.records
        if r["payload"].get("type") == "message"
    ]
    assert "final 0" in texts and "draft 0" not in texts
    assert "draft 11" in texts


def write_rollout_file(home, thread_id=THREAD, turns=13):
    directory = home / "sessions" / "2026" / "12" / "01"
    directory.mkdir(parents=True)
    path = directory / f"rollout-2026-12-01T00-00-00-{thread_id}.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rollout(turns)) + "\n", encoding="utf-8")
    return path


def service_setup(tmp_path, *, verify=None):
    home = tmp_path / "codex-home"
    home.mkdir()
    source_path = write_rollout_file(home)
    store = Database(str(tmp_path / "buddy.db"))
    root = str(tmp_path.resolve())
    catalog = {"project": WorkspaceSpec(id="project", path=root, label="Project")}
    sessions = ManagedSessions(store, catalog, "ws://127.0.0.1:32101")
    session_id = str(uuid4())
    sessions.enqueue(
        SessionCreateRequest.from_payload(
            {"id": session_id, "name": "Long", "workspace_id": "project"}
        ),
        capacity_available=True,
    )
    with store.transaction():
        store.sessions.bind(session_id, THREAD)
    cfg = Config(
        database=str(tmp_path / "buddy.db"),
        hook_token="h" * 32,
        read_token="r" * 32,
        origins=("http://127.0.0.1:32103",),
        enable_write=True,
        operator_token="o" * 32,
        app_server_url="ws://127.0.0.1:32101",
        workspaces=tuple(catalog.values()),
        codex_home=str(home),
    )
    verified = []

    async def default_verify(thread_id):
        verified.append(thread_id)

    pruning = RolloutPruning(cfg, store, sessions, verify_resume=verify or default_verify)
    return store, sessions, pruning, session_id, source_path, verified


def test_pruning_service_preview_execute_and_ledger(tmp_path):
    async def scenario():
        store, sessions, pruning, session_id, source_path, verified = service_setup(tmp_path)
        try:
            preview = await pruning.preview(session_id)
            assert preview["source_thread_id"] == THREAD
            assert preview["turns_pruned"] == 3
            assert sessions.view(session_id).thread_id == THREAD

            with pytest.raises(PruningError):
                await pruning.execute(session_id, "stale-thread")

            result = await pruning.execute(session_id, THREAD)
            new_thread = result["new_thread_id"]
            assert new_thread != THREAD
            assert verified == [new_thread]
            assert sessions.view(session_id).thread_id == new_thread
            # Original rollout preserved; synthesized file exists.
            assert source_path.exists()
            synthesized = list(
                (tmp_path / "codex-home" / "sessions").glob(f"*/*/*/rollout-*-{new_thread}.jsonl")
            )
            assert len(synthesized) == 1
            history = store.pruning.history(session_id)
            assert len(history) == 1
            assert history[0]["source_thread_id"] == THREAD
            assert history[0]["new_thread_id"] == new_thread
            assert history[0]["tool_pairs_removed"] == 3
        finally:
            store.close()

    asyncio.run(scenario())


def test_pruning_resume_failure_leaves_binding_untouched(tmp_path):
    async def scenario():
        async def failing_verify(thread_id):
            raise RuntimeError("resume refused")

        store, sessions, pruning, session_id, _, _ = service_setup(tmp_path, verify=failing_verify)
        try:
            with pytest.raises(RuntimeError):
                await pruning.execute(session_id, THREAD)
            assert sessions.view(session_id).thread_id == THREAD
            assert store.pruning.history(session_id) == ()
            leftovers = [
                p
                for p in (tmp_path / "codex-home" / "sessions").glob("*/*/*/rollout-*.jsonl")
                if THREAD not in p.name
            ]
            assert leftovers == []
        finally:
            store.close()

    asyncio.run(scenario())


def test_token_usage_recorded_on_turn_result(tmp_path):
    store = Database(str(tmp_path / "buddy.db"))
    jobs = Jobs(store)
    sink = ThreadNotificationSink(store.events, jobs)
    usage = TurnUsage.from_payload(
        {
            "total": {"inputTokens": 9000, "outputTokens": 500, "totalTokens": 9500},
            "last": {"inputTokens": 8000, "outputTokens": 200, "totalTokens": 8200},
            "modelContextWindow": 10000,
        }
    )
    assert usage is not None and usage.input_tokens == 8000

    def notification(method, turn_id, **extra):
        return ThreadNotification(
            method=method,
            event=Event(
                id=uuid4(),
                source=EventSource.APP_SERVER,
                kind=method,
                session_id="thread-1",
                at="2026-12-27T00:00:00Z",
                turn_id=turn_id,
            ),
            turn_id=turn_id,
            status=extra.get("status"),
            capture_text=False,
            usage=extra.get("usage"),
        )

    try:
        sink(notification("thread/tokenUsage/updated", "turn-1", usage=usage))
        sink(notification("turn/completed", "turn-1", status="completed"))
        row = store.db.execute(
            "SELECT usage_input_tokens,usage_output_tokens,usage_total_tokens,"
            "context_window FROM turn_results WHERE session='thread-1' AND turn='turn-1'"
        ).fetchone()
        assert tuple(row) == (8000, 200, 9500, 10000)
        # Late usage updates the existing row.
        sink(notification("turn/completed", "turn-2", status="completed"))
        sink(notification("thread/tokenUsage/updated", "turn-2", usage=usage))
        row = store.db.execute(
            "SELECT usage_input_tokens FROM turn_results WHERE turn='turn-2'"
        ).fetchone()
        assert row[0] == 8000
        assert TurnUsage.from_payload({"last": {}, "total": {}}) is None
        assert TurnUsage.from_payload("nope") is None
    finally:
        store.close()
