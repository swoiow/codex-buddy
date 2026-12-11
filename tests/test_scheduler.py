from dataclasses import replace
from datetime import UTC, datetime
from zoneinfo import ZoneInfoNotFoundError

import pytest

from codex_buddy.config import Config
from codex_buddy.services import scheduler
from codex_buddy.services.jobs import Jobs
from codex_buddy.services.scheduler import prepare, tick
from codex_buddy.storage.database import Database


def test_same_minute_is_idempotent(monkeypatch):
    monkeypatch.setattr(scheduler, "ZoneInfo", missing_zone)
    cfg = Config(
        database=":memory:",
        hook_token="a" * 32,
        read_token="b" * 32,
        origins=(),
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
    s = Database(":memory:")
    jobs = Jobs(s)
    schedules = prepare(cfg)
    now = datetime(2026, 1, 1, 2, 0, tzinfo=UTC)
    tick(jobs, schedules, now.replace(hour=1))
    assert not jobs.list()
    tick(jobs, schedules, now)
    tick(jobs, schedules, now.replace(second=59))
    assert len(jobs.list()) == 1
    tick(jobs, schedules, now.replace(day=2))
    assert len(jobs.list()) == 2
    s.close()


def missing_zone(key):
    raise ZoneInfoNotFoundError(key)


def test_named_zone_requires_available_iana_data(monkeypatch):
    monkeypatch.setattr(scheduler, "ZoneInfo", missing_zone)
    cfg = Config(
        database=":memory:",
        hook_token="a" * 32,
        read_token="b" * 32,
        origins=(),
        enable_write=True,
        operator_token="c" * 32,
        app_server_url="ws://127.0.0.1:32008",
        thread_id="t",
        schedules=({"id": "local", "cron": "0 2 * * *", "prompt": "review"},),
    )
    assert prepare(cfg)
    named = replace(cfg, schedules=({**cfg.schedules[0], "timezone": "Asia/Shanghai"},))
    with pytest.raises(ValueError):
        prepare(named)
