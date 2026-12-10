"""Durable one-shot continuation authorization."""

from collections.abc import Mapping

from codex_buddy.domain.jobs import JobTransport, render_prompt
from codex_buddy.domain.stop import StopDisposition, StopReply, StopSignal
from codex_buddy.services.jobs import Jobs


def decide_continuation(
    signal: StopSignal,
    jobs: Jobs,
    *,
    role_prompts: Mapping[str, str],
) -> StopReply:
    """Use the durable ledger to authorize at most one continuation for this turn.

    Managed/provisioned sessions never reach here: resolve_stop splits
    observe-only sessions off before any claim is attempted.
    """
    if signal.already_continued:
        return StopReply()
    job = jobs.claim(signal.session_id, JobTransport.HOOK, signal.turn_id)
    if job is None:
        return StopReply()
    # The claim has already durably recorded uncertainty; never retry delivery.
    return StopReply(
        disposition=StopDisposition.CONTINUE,
        reason=render_prompt(job, jobs.handoff(job), role_prompts=role_prompts),
    )
