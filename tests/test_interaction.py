"""Exercise real ledger claims and bounded process-local Stop authority."""

import asyncio

import pytest

from codex_buddy.domain.errors import JobConflict
from codex_buddy.domain.interaction import InteractionAction, InteractionDecision
from codex_buddy.domain.roles import DEFAULT_ROLE_PROMPTS
from codex_buddy.domain.stop import StopDisposition, StopSignal
from codex_buddy.services.interaction import StopInteractions
from codex_buddy.services.jobs import Jobs
from codex_buddy.storage.database import Database


def test_remote_decision_claims_once_and_closes():
    asyncio.run(run_remote_decision())


async def run_remote_decision():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        signal = StopSignal(session_id="cli", turn_id="turn", already_continued=False)
        waiting = asyncio.create_task(service.wait(signal, 2))
        await asyncio.sleep(0)
        (window,) = service.pending()
        assert (await service.wait(signal, 2)).disposition is StopDisposition.ALLOW
        command = InteractionDecision(
            id=window.id, action=InteractionAction.CONTINUE, prompt="Run the tests"
        )
        service.decide(command)
        with pytest.raises(JobConflict):
            service.decide(command)
        reply = await waiting
        assert reply.disposition is StopDisposition.CONTINUE
        assert "Run the tests" in reply.reason
        (row,) = jobs.list()
        assert row["state"] == "uncertain"
        assert row["after_turn"] == signal.turn_id
        assert not service.pending()
        assert (await service.wait(signal, 2)).disposition is StopDisposition.ALLOW
    finally:
        store.close()


def test_allow_stop_never_creates_job():
    asyncio.run(run_allow_stop())


async def run_allow_stop():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        signal = StopSignal(session_id="cli", turn_id="turn", already_continued=False)
        waiting = asyncio.create_task(service.wait(signal, 2))
        await asyncio.sleep(0)
        (window,) = service.pending()
        service.decide(InteractionDecision(id=window.id, action=InteractionAction.STOP))
        assert (await waiting).disposition is StopDisposition.ALLOW
        assert not jobs.list()
        assert not service.pending()
    finally:
        store.close()


def test_expired_window_cannot_dispatch():
    asyncio.run(run_expired())


async def run_expired():
    store = Database(":memory:")
    try:
        jobs = Jobs(store)
        service = StopInteractions(jobs, store.events, DEFAULT_ROLE_PROMPTS)
        signal = StopSignal(session_id="cli", turn_id="turn", already_continued=False)
        waiting = asyncio.create_task(service.wait(signal, 0.05))
        await asyncio.sleep(0)
        (window,) = service.pending()
        assert (await waiting).disposition is StopDisposition.ALLOW
        with pytest.raises(JobConflict):
            service.decide(
                InteractionDecision(
                    id=window.id, action=InteractionAction.CONTINUE, prompt="Late instruction"
                )
            )
        assert not jobs.list()
    finally:
        store.close()
