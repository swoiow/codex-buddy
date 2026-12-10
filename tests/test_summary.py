import asyncio
from dataclasses import replace
from uuid import UUID, uuid4

import pytest

from codex_buddy.config import Config
from codex_buddy.domain.composition import SuperTeam
from codex_buddy.domain.jobs import JobRequest, JobState
from codex_buddy.domain.sessions import SessionAction, SessionCreateRequest
from codex_buddy.domain.team import WorkflowManifest
from codex_buddy.domain.workspaces import WorkspaceSpec
from codex_buddy.services.evidence import TurnEvidence
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.provisioning import ThreadProvisioning
from codex_buddy.services.summary import WorkflowReports
from codex_buddy.services.team import submit_team
from codex_buddy.storage.database import Database


def config(database=":memory:"):
    return Config(
        database=database,
        hook_token="h" * 32,
        read_token="r" * 32,
        origins=(),
        enable_write=True,
        operator_token="o" * 32,
        app_server_url="ws://127.0.0.1:32008",
        thread_id="summary-thread",
        role_threads=(("analyst", "analysis"), ("auditor", "audit")),
    )


def context(cfg, catalog=None):
    store = Database(cfg.database)
    jobs = Jobs(store)
    evidence = TurnEvidence(store)
    provision = ThreadProvisioning(store, jobs, cfg.managed_threads, catalog, cfg.app_server_url)
    return (
        store,
        jobs,
        evidence,
        provision,
        WorkflowReports(jobs, evidence, provision, provision.sessions, cfg),
    )


def manifest():
    return {
        "id": str(uuid4()),
        "steps": [
            {"id": "analysis", "role": "analyst", "prompt": "Analyze"},
            {
                "id": "audit",
                "role": "auditor",
                "prompt": "Audit",
                "depends_on": ["analysis"],
            },
        ],
    }


def complete(jobs, job, turn):
    assert str(jobs.claim(job["session"], "app-server").id) == job["id"]
    jobs.bind(job["id"], turn)
    jobs.completed(job["session"], turn, "completed")


def test_summary_requires_all_reviews_and_uses_same_ledger(tmp_path):
    cfg = config(str(tmp_path / "reports.db"))
    data = manifest()
    store, jobs, evidence, _, reports = context(cfg)
    try:
        a, b = submit_team(jobs, cfg.role_threads, WorkflowManifest.from_payload(data))
        key = data["id"]
        complete(jobs, a, "analysis-turn")
        assert reports.read(UUID(key))["source_counts"] == {"verifying": 1, "queued": 1}
        assert reports.read(UUID(key))["sources"][1]["unaccepted_dependencies"] == [a["id"]]
        with pytest.raises(ValueError):
            reports.enqueue(UUID(key), cfg.thread_id)
        jobs.review(a["id"], "accepted", "Analysis artifact verified")
        complete(jobs, b, "audit-turn")
        with pytest.raises(ValueError):
            reports.enqueue(UUID(key), cfg.thread_id)
        jobs.review(b["id"], "accepted", "Audit finding independently checked")

        # A bounded recent-jobs snapshot cannot establish workflow completeness.
        for _ in range(201):
            jobs.enqueue(
                JobRequest.from_payload(
                    {"id": str(uuid4()), "session": "unrelated", "prompt": "Other"}
                )
            )
        assert not any(job["workflow"] == key for job in jobs.list())
        report = reports.read(UUID(key))
        assert report["source_total"] == 2
        assert report["source_counts"] == {"accepted": 2}
        assert [target["session"] for target in report["summary_targets"]] == [cfg.thread_id]
        for invalid in ("analysis", "audit", "unowned"):
            with pytest.raises(ValueError):
                reports.enqueue(UUID(key), invalid)
        summary = reports.enqueue(UUID(key), cfg.thread_id)
        assert reports.enqueue(UUID(key), cfg.thread_id)["id"] == summary["id"]
        assert len(submit_team(jobs, cfg.role_threads, WorkflowManifest.from_payload(data))) == 2
        assert len(jobs.workflow_jobs(key)) == 3
        records = jobs.workflow_records(UUID(key))
        by_id = {record.id: record for record in records}
        assert by_id[UUID(a["id"])].state is JobState.ACCEPTED
        assert by_id[UUID(b["id"])].dependencies == (UUID(a["id"]),)
        assert set(by_id[UUID(summary["id"])].dependencies) == {UUID(a["id"]), UUID(b["id"])}
        assert {
            str(item.job_id) for item in jobs.handoff(jobs.get_record(UUID(summary["id"])))
        } == {a["id"], b["id"]}
        assert {item.evidence for item in jobs.handoff(jobs.get_record(UUID(summary["id"])))} == {
            jobs.get(a["id"])["evidence"],
            jobs.get(b["id"])["evidence"],
        }
    finally:
        store.close()

    store, jobs, evidence, _, reports = context(cfg)
    try:
        report = reports.read(UUID(key))
        assert report["summary"]["job"]["id"] == summary["id"]
        assert not report["can_summarize"]
        complete(jobs, summary, "summary-turn")
        report = reports.read(UUID(key))
        assert report["source_state"] == "accepted"
        assert report["summary"]["job"]["state"] == "verifying"
        jobs.review(summary["id"], "failed", "Synthesis omitted an audit objection")
        report = reports.read(UUID(key))
        assert report["source_counts"] == {"accepted": 2}
        assert report["summary"]["job"]["state"] == "failed"
        assert not report["can_summarize"]
    finally:
        store.close()


def test_failed_source_and_capture_policy():
    store, jobs, evidence, provision, reports = context(config())
    try:
        data = manifest()
        a, b = submit_team(jobs, reports.cfg.role_threads, WorkflowManifest.from_payload(data))
        complete(jobs, a, "analysis-turn")
        assert evidence.register(a["session"], "analysis-turn", "completed", True)

        class Runtime:
            thread = a["session"]

            async def request(self, method, params):
                return {
                    "data": [
                        {
                            "id": "answer",
                            "type": "agentMessage",
                            "text": "Captured analysis",
                            "phase": "final_answer",
                        }
                    ],
                    "nextCursor": None,
                }

        asyncio.run(evidence.project(Runtime(), "analysis-turn"))
        jobs.review(a["id"], "failed", "Artifact invalid")
        report = reports.read(UUID(data["id"]))
        assert report["source_state"] == "blocked"
        assert report["sources"][1]["unaccepted_dependencies"] == [a["id"]]
        assert report["sources"][0]["runtime"]["text"] is None
        enabled = WorkflowReports(
            jobs, evidence, provision, provision.sessions, replace(reports.cfg, capture_text=True)
        )
        assert (
            enabled.read(UUID(data["id"]))["sources"][0]["runtime"]["text"] == "Captured analysis"
        )
        assert jobs.claim(b["session"], "app-server") is None
        with pytest.raises(ValueError):
            reports.enqueue(UUID(data["id"]), reports.cfg.thread_id)
    finally:
        store.close()


def test_dynamic_summary_workspace_and_session_lifecycle(tmp_path):
    async def scenario():
        one, two = tmp_path / "one", tmp_path / "two"
        one.mkdir()
        two.mkdir()
        root = str(one.resolve())
        catalog = {
            "one": WorkspaceSpec(id="one", path=root, label="One"),
            "two": WorkspaceSpec(id="two", path=str(two.resolve()), label="Two"),
        }
        cfg = config()
        store, jobs, _, provision, reports = context(cfg, catalog)
        try:
            data = manifest()
            provision.enqueue(WorkflowManifest.from_payload(data), root)
            assert not reports.read(UUID(data["id"]))["can_summarize"]
            calls = []

            async def create(path, selection):
                calls.append(path)
                return f"thread-{len(calls)}"

            for _ in range(3):
                await provision.advance({root}, create, create_native=create)
            a, b = jobs.workflow_jobs(data["id"])
            complete(jobs, a, "turn-a")
            jobs.review(a["id"], "accepted", "Analysis checked")
            complete(jobs, b, "turn-b")
            jobs.review(b["id"], "accepted", "Audit checked")
            assert not reports.read(UUID(data["id"]))["can_summarize"]
            for workspace in ("one", "two"):
                provision.enqueue_session(
                    SessionCreateRequest.from_payload(
                        {"id": str(uuid4()), "name": workspace, "workspace_id": workspace}
                    )
                )
                await provision.advance({root, str(two.resolve())}, create)
            targets = reports.read(UUID(data["id"]))["summary_targets"]
            assert len(targets) == 1
            selected = targets[0]["session"]
            records = provision.sessions.list()
            same = next(item for item in records if item["workspace_id"] == "one")
            other = next(item for item in records if item["workspace_id"] == "two")
            assert selected == same["thread_id"]
            with pytest.raises(ValueError):
                reports.enqueue(UUID(data["id"]), other["thread_id"])
            provision.sessions.transition(UUID(same["id"]), SessionAction.PAUSE)
            with pytest.raises(ValueError):
                reports.enqueue(UUID(data["id"]), selected)
            provision.sessions.transition(UUID(same["id"]), SessionAction.RESUME)
            summary = reports.enqueue(UUID(data["id"]), selected)
            with pytest.raises(ValueError):
                provision.sessions.transition(UUID(same["id"]), SessionAction.RETIRE)
            assert str(jobs.claim(selected, "app-server").id) == summary["id"]
        finally:
            store.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("policy", ["continue_independent", "stop_pending"])
def test_failure_policy_preserves_results_and_releases_allocations(tmp_path, policy):
    async def scenario():
        root = str(tmp_path.resolve())
        catalog = {"one": WorkspaceSpec(id="one", path=root, label="One")}
        store, jobs, _, provision, reports = context(config(), catalog)
        try:
            data = {
                "id": str(uuid4()),
                "version": 2,
                "workspace_id": "one",
                "objective": "Review independent project areas",
                "failure_policy": policy,
                "roles": [{"id": "reviewer", "name": "Reviewer", "base_prompt": "Review"}],
                "agents": [{"id": key, "role_id": "reviewer"} for key in ("a", "b", "c", "d")],
                "assignments": [
                    {
                        "id": key,
                        "agent_id": key,
                        "stage": key,
                        "task": "Review area",
                        "acceptance": ["Provide evidence"],
                        "depends_on": deps,
                    }
                    for key, deps in (("a", []), ("b", []), ("c", ["a"]), ("d", []))
                ],
            }
            provision.enqueue_plan(SuperTeam.from_payload(data), root)
            created = []

            async def create(path, selection):
                thread = f"thread-{len(created)}"
                created.append(thread)
                return thread

            for _ in range(5):
                await provision.advance({root}, create, create_native=create)
            rows = {job["session"]: job for job in jobs.workflow_jobs(data["id"])}
            a, b, c, d = [rows[thread] for thread in created]
            assert str(jobs.claim(a["session"], "app-server").id) == a["id"]
            jobs.bind(a["id"], "failed-turn")
            assert str(jobs.claim(b["session"], "app-server").id) == b["id"]
            jobs.bind(b["id"], "successful-turn")
            jobs.completed(a["session"], "failed-turn", "failed")
            assert jobs.get(c["id"])["state"] == "cancelled"
            assert jobs.claim(c["session"], "app-server") is None
            assert jobs.get(b["id"])["state"] == "running"
            if policy == "continue_independent":
                complete(jobs, d, "independent-turn")
                jobs.review(d["id"], "accepted", "Independent evidence")
            else:
                assert jobs.get(d["id"])["state"] == "cancelled"
                assert jobs.claim(d["session"], "app-server") is None
            jobs.completed(b["session"], "successful-turn", "completed")
            jobs.review(b["id"], "accepted", "Successful evidence")
            assert provision.capacity_used() == 0
            provision.enqueue_session(
                SessionCreateRequest.from_payload(
                    {"id": str(uuid4()), "name": "Summary", "workspace_id": "one"}
                )
            )
            await provision.advance({root}, create, create_native=create)
            report = reports.read(UUID(data["id"]))
            assert report["source_state"] == "partial"
            summary = reports.enqueue(UUID(data["id"]), created[-1])
            expected = {b["id"]} | ({d["id"]} if policy == "continue_independent" else set())
            assert {
                str(item.job_id) for item in jobs.handoff(jobs.get_record(UUID(summary["id"])))
            } == expected
            assert a["id"] in summary["prompt"] and c["id"] in summary["prompt"]
            assert str(jobs.claim(created[-1], "app-server").id) == summary["id"]
            assert jobs.get(a["id"])["turn"] == "failed-turn"
        finally:
            store.close()

    asyncio.run(scenario())
