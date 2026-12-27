"""Retention deletes terminal old rows only; open work is untouchable."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from codex_buddy.config import Config
from codex_buddy.runtime.errors import RpcError
from codex_buddy.services import supervision
from codex_buddy.services.retention import prune_ledger, retention_cutoff
from codex_buddy.storage.database import Database


NOW = datetime(2026, 12, 27, tzinfo=UTC)
OLD = (NOW - timedelta(days=120)).isoformat()
RECENT = (NOW - timedelta(days=1)).isoformat()


def insert_job(store, state, created, dependencies="[]", session="s1"):
    job_id = str(uuid4())
    store.db.execute(
        "INSERT INTO jobs(id,session,transport,role,prompt,due,dependencies,state,created) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (job_id, session, "app-server", "r", "p", created, dependencies, state, created),
    )
    store.db.commit()
    return job_id


def insert_event(store, at, session="s1"):
    store.db.execute(
        "INSERT INTO events(id,session,body) VALUES(?,?,?)",
        (str(uuid4()), session, f'{{"at":"{at}","session_id":"{session}"}}'),
    )
    store.db.commit()


def job_ids(store):
    return {row[0] for row in store.db.execute("SELECT id FROM jobs")}


def test_prune_deletes_terminal_old_and_preserves_open_recent_uncertain():
    store = Database(":memory:")
    old_accepted = insert_job(store, "accepted", OLD)
    old_failed = insert_job(store, "failed", OLD, session="s2")
    recent_accepted = insert_job(store, "accepted", RECENT)
    old_verifying = insert_job(store, "verifying", OLD)
    old_uncertain = insert_job(store, "uncertain", OLD)
    old_queued = insert_job(store, "queued", OLD)
    old_running = insert_job(store, "running", OLD, session="s3")

    counts = prune_ledger(store, 90, now=NOW)

    assert counts["jobs"] == 2
    assert job_ids(store) == {
        recent_accepted,
        old_verifying,
        old_uncertain,
        old_queued,
        old_running,
    }
    assert old_accepted not in job_ids(store)
    assert old_failed not in job_ids(store)
    # Idempotent: a second prune at the same window deletes nothing.
    assert prune_ledger(store, 90, now=NOW)["jobs"] == 0


def test_live_dependent_pins_terminal_ancestry_but_old_chain_prunes_together():
    store = Database(":memory:")
    ancestor = insert_job(store, "accepted", OLD)
    middle = insert_job(store, "accepted", OLD, dependencies=f'["{ancestor}"]')
    live = insert_job(store, "queued", RECENT, dependencies=f'["{middle}"]')
    chain_root = insert_job(store, "accepted", OLD, session="s2")
    chain_leaf = insert_job(store, "failed", OLD, dependencies=f'["{chain_root}"]', session="s2")

    prune_ledger(store, 90, now=NOW)

    # The queued dependent keeps its whole ancestry auditable; the fully
    # terminal old chain prunes as one.
    assert job_ids(store) == {ancestor, middle, live}
    assert chain_root not in job_ids(store)
    assert chain_leaf not in job_ids(store)


def test_events_prune_by_age_but_open_session_events_survive():
    store = Database(":memory:")
    insert_event(store, OLD, session="done")
    insert_event(store, RECENT, session="done")
    insert_event(store, OLD, session="live")
    insert_job(store, "verifying", OLD, session="live")

    counts = prune_ledger(store, 90, now=NOW)

    assert counts["events"] == 1
    remaining = {row[0] for row in store.db.execute("SELECT session FROM events")}
    assert remaining == {"done", "live"}


def test_turn_results_evidence_and_approvals_follow_terminal_boundary():
    store = Database(":memory:")
    store.db.executemany(
        "INSERT INTO turn_results(session,turn,status,recorded_at) VALUES(?,?,?,?)",
        [("s", "old", "completed", OLD), ("s", "new", "completed", RECENT)],
    )
    store.db.executemany(
        "INSERT INTO turn_evidence(thread_id,turn_id,turn_status,state,updated) VALUES(?,?,?,?,?)",
        [
            ("s", "old", "completed", "unavailable", OLD),
            ("s", "queued", "completed", "queued", OLD),
            ("s", "new", "completed", "unavailable", RECENT),
        ],
    )
    store.db.executemany(
        "INSERT INTO approval_requests(id,thread_id,turn_id,method,digest,state,created,"
        "resolved) VALUES(?,?,?,?,?,?,?,?)",
        [
            ("a-old", "s", "t", "m", "d", "responded", OLD, OLD),
            ("a-uncertain", "s", "t", "m", "d", "uncertain", OLD, OLD),
            ("a-new", "s", "t", "m", "d", "expired", RECENT, RECENT),
        ],
    )
    store.db.commit()

    counts = prune_ledger(store, 90, now=NOW)

    assert counts["turn_results"] == 1
    assert counts["turn_evidence"] == 1
    assert counts["approval_requests"] == 1
    assert {r[0] for r in store.db.execute("SELECT turn FROM turn_results")} == {"new"}
    assert {r[0] for r in store.db.execute("SELECT turn_id FROM turn_evidence")} == {
        "queued",
        "new",
    }
    assert {r[0] for r in store.db.execute("SELECT id FROM approval_requests")} == {
        "a-uncertain",
        "a-new",
    }


def test_zero_retention_keeps_everything_and_dry_run_counts_match():
    store = Database(":memory:")
    insert_job(store, "accepted", OLD)
    insert_event(store, OLD)

    assert prune_ledger(store, 0, now=NOW) == {}
    assert len(job_ids(store)) == 1
    dry = store.retention.count_prunable(retention_cutoff(90, NOW))
    assert dry["jobs"] == 1
    assert dry["events"] == 1
    # Dry run deleted nothing.
    assert len(job_ids(store)) == 1


def test_orphan_record_survives_restart(tmp_path):
    path = str(tmp_path / "buddy.sqlite3")
    store = Database(path)
    store.orphans.record("thread-orphan", "/workspace", "ws://127.0.0.1:32101")
    store.close()

    reopened = Database(path)
    (record,) = reopened.orphans.pending()
    assert record.thread_id == "thread-orphan"
    assert record.state == "orphaned"
    reopened.close()


def test_reconcile_orphans_reattached_closed_and_still_unowned(monkeypatch):
    async def scenario():
        store = Database(":memory:")
        url = "ws://127.0.0.1:32101"
        for thread_id in ("t-owned", "t-gone", "t-alive", "t-foreign"):
            store.orphans.record(
                thread_id, "/workspace", url if thread_id != "t-foreign" else "ws://127.0.0.1:9999"
            )

        class Provisioning:
            def is_reserved(self, _thread_id):
                return False

            def owns(self, thread_id):
                return thread_id == "t-owned"

        class Probe:
            rpc = None

            def __init__(self, *args, **kwargs):
                self.rpc = self

            async def open(self):
                pass

            async def close(self):
                pass

            async def request(self, method, params):
                assert method == "thread/read"
                if params["threadId"] == "t-gone":
                    raise RpcError({"code": -32600, "message": "thread not found"})
                return {"thread": {"id": params["threadId"]}}

        monkeypatch.setattr(supervision, "RpcConnection", Probe)
        cfg = Config(
            database=":memory:",
            hook_token="h" * 32,
            read_token="r" * 32,
            origins=(),
            app_server_url=url,
            thread_id="dedicated",
        )
        await supervision.reconcile_orphans(cfg, Provisioning(), store.orphans, {})

        states = {r.thread_id: r.state for r in store.orphans.all()}
        assert states == {
            "t-owned": "reattached",
            "t-gone": "closed",
            "t-alive": "orphaned",
            # A different runtime cannot prove the thread gone.
            "t-foreign": "orphaned",
        }

    asyncio.run(scenario())
