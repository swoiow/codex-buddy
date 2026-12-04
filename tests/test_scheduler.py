from dataclasses import replace
from datetime import UTC, datetime
from zoneinfo import ZoneInfoNotFoundError

import pytest

from codex_buddy import scheduler
from codex_buddy.config import Config
from codex_buddy.jobs import Jobs
from codex_buddy.scheduler import prepare, tick
from codex_buddy.store import Store


def test_same_minute_is_idempotent(monkeypatch):
    monkeypatch.setattr(scheduler, "ZoneInfo", missing_zone)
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
    assert schedules[0][2] is UTC
    now = datetime(2026, 1, 1, 2, 0, tzinfo=UTC)
    tick(cfg, jobs, schedules, now)
    tick(cfg, jobs, schedules, now)
    assert len(jobs.list()) == 1
    s.close()


def missing_zone(key):
    raise ZoneInfoNotFoundError(key)


def test_named_zone_requires_available_iana_data(monkeypatch):
    monkeypatch.setattr(scheduler, "ZoneInfo", missing_zone)
    cfg = Config(
        ":memory:",
        "a" * 32,
        "b" * 32,
        (),
        enable_write=True,
        operator_token="c" * 32,
        app_server_url="ws://127.0.0.1:32008",
        thread_id="t",
        schedules=({"id": "local", "cron": "0 2 * * *", "prompt": "review"},),
    )
    assert prepare(cfg)[0][2] is UTC
    named = replace(cfg, schedules=({**cfg.schedules[0], "timezone": "Asia/Shanghai"},))
    with pytest.raises(ValueError, match="unavailable IANA timezone 'Asia/Shanghai'"):
        prepare(named)
