"""Explicit TOML cron schedules, minute resolution, no missed-run catch-up."""

from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter

from codex_buddy.config import Config
from codex_buddy.domain.jobs import JobRequest
from codex_buddy.services.jobs import Jobs


@dataclass(frozen=True, slots=True, kw_only=True)
class Schedule:
    """Validated recurring job with one resolved target and timezone."""

    id: str
    cron: str
    zone: tzinfo
    role: str
    prompt: str
    session: str

    def occurrence(self, minute: datetime) -> JobRequest | None:
        """Produce a deterministic command only for a matching UTC minute."""
        if not croniter.match(self.cron, minute.astimezone(self.zone)):
            return None
        key = uuid5(NAMESPACE_URL, f"codex-buddy:{self.session}:{self.id}:{minute.isoformat()}")
        return JobRequest(
            id=key, session=self.session, role=self.role, prompt=self.prompt, due=minute
        )


def prepare(cfg: Config) -> tuple[Schedule, ...]:
    """Decode recurring schedules at deployment ingress, not at each tick."""
    if not cfg.enable_write:
        return ()
    result = []
    seen = set()
    roles = dict(cfg.role_threads)
    for raw in cfg.schedules:
        if not isinstance(raw, dict):
            raise ValueError("Invalid schedule declaration")
        match raw:
            case {"id": str(key), "cron": str(cron), "prompt": str(prompt)}:
                pass
            case _:
                raise ValueError("Invalid schedule fields")
        if not key or key in seen or not cfg.thread_id:
            raise ValueError("Invalid schedule identity or missing managed thread")
        seen.add(key)
        if len(cron.split()) != 5 or not croniter.is_valid(cron):
            raise ValueError("Invalid five-field cron expression")
        timezone = raw.get("timezone", "UTC")
        if not isinstance(timezone, str):
            raise ValueError("Invalid schedule timezone")
        try:
            zone = UTC if timezone == "UTC" else ZoneInfo(timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(
                f"Schedule {key!r}: unavailable IANA timezone {timezone!r}; "
                "provide system time zone data or configure PYTHONTZPATH"
            ) from exc
        role = raw.get("role", "operator")
        if (
            not isinstance(role, str)
            or role not in cfg.role_prompts
            or not 0 < len(prompt.strip()) <= 16000
        ):
            raise ValueError("Invalid schedule prompt or role")
        result.append(
            Schedule(
                id=key,
                cron=cron,
                zone=zone,
                role=role,
                prompt=prompt,
                session=roles.get(role, cfg.thread_id),
            )
        )
    return tuple(result)


def tick(jobs: Jobs, schedules: tuple[Schedule, ...], now: datetime) -> None:
    """Enqueue each matching UTC-minute occurrence once."""
    minute = now.astimezone(UTC).replace(second=0, microsecond=0)
    for schedule in schedules:
        request = schedule.occurrence(minute)
        if request is not None and jobs.get_record(request.id) is None:
            jobs.enqueue(request)


async def schedule_service(ctx, status, jobs: Jobs, schedules: tuple[Schedule, ...]) -> None:
    """Run the scheduling loop under Bee-ASGI lifecycle supervision."""
    status.started(None)
    while not ctx.stopping:
        tick(jobs, schedules, datetime.now(UTC))
        await ctx.wait_or_stop(1)
