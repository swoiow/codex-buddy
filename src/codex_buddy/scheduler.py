"""Explicit TOML cron schedules, minute resolution, no missed-run catch-up."""

from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter

from .jobs import ROLES


def prepare(cfg):
    """Validate recurring schedules against role and thread configuration."""
    if not cfg.enable_write:
        return ()
    result = []
    seen = set()
    for s in cfg.schedules:
        key = s["id"]
        if not isinstance(key, str) or not key or key in seen or not cfg.thread_id:
            raise ValueError("Invalid schedule identity or missing managed thread")
        seen.add(key)
        cron = s["cron"]
        if len(cron.split()) != 5 or not croniter.is_valid(cron):
            raise ValueError("Invalid five-field cron expression")
        timezone = s.get("timezone", "UTC")
        try:
            zone = UTC if timezone == "UTC" else ZoneInfo(timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(
                f"Schedule {key!r}: unavailable IANA timezone {timezone!r}; "
                "provide system time zone data or configure PYTHONTZPATH"
            ) from exc
        role = s.get("role", "operator")
        prompt = s["prompt"]
        if role not in ROLES or not isinstance(prompt, str) or not 0 < len(prompt.strip()) <= 16000:
            raise ValueError("Invalid schedule prompt or role")
        result.append((key, cron, zone, role, prompt))
    return tuple(result)


def tick(cfg, jobs, schedules, now):
    """Enqueue each matching UTC-minute occurrence once."""
    minute = now.astimezone(UTC).replace(second=0, microsecond=0)
    for key, cron, zone, role, prompt in schedules:
        if croniter.match(cron, minute.astimezone(zone)):
            session = dict(cfg.role_threads).get(role, cfg.thread_id)
            occurrence = str(
                uuid5(NAMESPACE_URL, f"codex-buddy:{session}:{key}:{minute.isoformat()}")
            )
            if not jobs.get(occurrence):
                jobs.enqueue(
                    {
                        "id": occurrence,
                        "session": session,
                        "role": role,
                        "prompt": prompt,
                        "due": minute.isoformat(),
                    }
                )


async def schedule_service(ctx, status, cfg, jobs, schedules):
    """Run the scheduling loop under Bee-ASGI lifecycle supervision."""
    status.started(None)
    while not ctx.stopping:
        tick(cfg, jobs, schedules, datetime.now(UTC))
        await ctx.wait_or_stop(1)
