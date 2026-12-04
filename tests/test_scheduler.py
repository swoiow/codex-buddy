from datetime import UTC, datetime

from codex_buddy.config import Config
from codex_buddy.jobs import Jobs
from codex_buddy.scheduler import prepare, tick
from codex_buddy.store import Store


def test_same_minute_is_idempotent():
    cfg = Config(
        ":memory:",
        "a" * 32,
        "b" * 32,
        (),
        enable_write=True,
        operator_token="c" * 32,
        app_server_url="ws://127.0.0.1:32008",
        thread_id="t",
        schedules=(
            {
                "id": "review",
                "cron": "0 2 * * *",
                "timezone": "UTC",
                "prompt": "review",
                "role": "auditor",
            },
        ),
    )
    s = Store(":memory:")
    jobs = Jobs(s)
    schedules = prepare(cfg)
    now = datetime(2026, 1, 1, 2, 0, tzinfo=UTC)
    tick(cfg, jobs, schedules, now)
    tick(cfg, jobs, schedules, now)
    assert len(jobs.list()) == 1
    s.close()
