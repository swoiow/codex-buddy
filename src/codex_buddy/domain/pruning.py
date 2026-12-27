"""Rule-based rollout pruning: pure record transformation, no I/O.

Pruning synthesizes a new rollout from an existing one. The rules are
fixed and deterministic (ADR-0007): the most recent ``KEEP_TURNS`` turns
are untouched; in older turns reasoning items, whole tool call/output
pairs and non-final assistant commentary are removed, while user and
developer messages, assistant final replies and turn boundaries stay.
Anything the rules do not understand is kept, and any structural
violation fails closed instead of producing a questionable rollout.
"""

import copy
import json
from dataclasses import dataclass

from codex_buddy.domain.errors import PruningError


KEEP_TURNS = 10

# Response item types that carry tool traffic. Call and output sides are
# removed together so a pair is never split; output-only or call-only
# remnants in the source are an invariant violation, not a prune target.
TOOL_CALL_TYPES = frozenset(
    {"function_call", "custom_tool_call", "local_shell_call", "web_search_call"}
)
TOOL_OUTPUT_TYPES = frozenset({"function_call_output", "custom_tool_call_output"})


@dataclass(frozen=True, slots=True, kw_only=True)
class PruneStats:
    """Counts and token estimates describing one prune, preview or applied."""

    turns_total: int
    turns_pruned: int
    tool_pairs_removed: int
    reasoning_removed: int
    commentary_removed: int
    records_before: int
    records_after: int
    estimated_tokens_before: int
    estimated_tokens_after: int


@dataclass(frozen=True, slots=True, kw_only=True)
class PrunedRollout:
    """Synthesized records plus the statistics that describe the change."""

    records: tuple[dict[str, object], ...]
    stats: PruneStats


def estimate_tokens(records: list[dict[str, object]]) -> int:
    """Estimate context tokens as serialized response-item chars / 4.

    This is a deliberately rough, stated estimate for preview purposes;
    it is not a tokenizer and must be labelled as an estimate wherever
    it is shown. Only response items enter model context, so event and
    bookkeeping records do not count.
    """
    chars = 0
    for record in records:
        if record.get("type") == "response_item":
            chars += len(json.dumps(record.get("payload"), ensure_ascii=False))
    return chars // 4


def _payload(record: dict[str, object]) -> dict[str, object]:
    payload = record.get("payload")
    if not isinstance(payload, dict):
        raise PruningError("Rollout record without object payload")
    return payload


def _turn_id(record: dict[str, object]) -> str | None:
    payload = _payload(record)
    turn_id = payload.get("turn_id")
    if isinstance(turn_id, str) and turn_id:
        return turn_id
    passthrough = payload.get("internal_chat_message_metadata_passthrough")
    if isinstance(passthrough, dict):
        turn_id = passthrough.get("turn_id")
        if isinstance(turn_id, str) and turn_id:
            return turn_id
    return None


def _segment_turns(records: list[dict[str, object]]) -> list[str]:
    """Return turn IDs in first-appearance order, validating boundaries.

    A turn opens at its task_started event (or, for rollouts without
    one, its first turn-scoped record) and closes at task_complete.
    Records before the first turn are preamble. A turn that reopens
    after closing, or a second turn starting before the first closes,
    is a structural violation: pruning refuses rather than guessing.
    """
    order: list[str] = []
    open_turn: str | None = None
    closed: set[str] = set()
    for record in records:
        payload = _payload(record)
        kind = payload.get("type")
        turn_id = _turn_id(record)
        if record.get("type") == "event_msg" and kind == "task_started":
            if turn_id is None or turn_id in closed or turn_id in order:
                raise PruningError("Rollout turn boundary is inconsistent")
            if open_turn is not None:
                raise PruningError("Rollout turns overlap")
            open_turn = turn_id
            order.append(turn_id)
        elif record.get("type") == "event_msg" and kind == "task_complete":
            if turn_id is None or turn_id != open_turn:
                raise PruningError("Rollout turn boundary is inconsistent")
            closed.add(turn_id)
            open_turn = None
        elif turn_id is not None and turn_id not in order:
            if open_turn is not None:
                raise PruningError("Rollout turns overlap")
            open_turn = turn_id
            order.append(turn_id)
    return order


def _validate_pairs(records: list[dict[str, object]]) -> None:
    """Require every tool call to have exactly one matching output."""
    calls: dict[str, int] = {}
    outputs: dict[str, int] = {}
    for record in records:
        if record.get("type") != "response_item":
            continue
        payload = _payload(record)
        kind = payload.get("type")
        if kind in TOOL_CALL_TYPES or kind in TOOL_OUTPUT_TYPES:
            call_id = payload.get("call_id")
            if not isinstance(call_id, str) or not call_id:
                # Some tool items (web search) carry no call_id and have
                # no paired output record; they stand alone.
                if kind in TOOL_OUTPUT_TYPES:
                    raise PruningError("Tool output without call identity")
                continue
            target = calls if kind in TOOL_CALL_TYPES else outputs
            target[call_id] = target.get(call_id, 0) + 1
    if calls != outputs:
        raise PruningError("Tool call/output pairs are incomplete")


def validate_rollout(records: list[dict[str, object]], thread_id: str) -> None:
    """Validate the invariants a synthesized rollout must satisfy.

    session_meta first with matching identity, complete turn boundaries,
    and whole tool pairs. Raises PruningError on any violation.
    """
    if not records:
        raise PruningError("Rollout is empty")
    first = records[0]
    if first.get("type") != "session_meta":
        raise PruningError("Rollout does not start with session_meta")
    meta = _payload(first)
    if meta.get("id") != thread_id or meta.get("session_id") != thread_id:
        raise PruningError("Rollout session identity does not match")
    if sum(1 for record in records if record.get("type") == "session_meta") != 1:
        raise PruningError("Rollout carries multiple session_meta records")
    _segment_turns(records)
    _validate_pairs(records)


def _replace_thread_id(value: object, old: str, new: str) -> object:
    if isinstance(value, str):
        return new if value == old else value
    if isinstance(value, list):
        return [_replace_thread_id(item, old, new) for item in value]
    if isinstance(value, dict):
        return {key: _replace_thread_id(item, old, new) for key, item in value.items()}
    return value


def prune_rollout(
    records: list[dict[str, object]],
    *,
    source_thread_id: str,
    new_thread_id: str,
    keep_turns: int = KEEP_TURNS,
) -> PrunedRollout:
    """Synthesize a pruned rollout under a new thread identity.

    The source records are never mutated. Raises PruningError when the
    source violates an invariant or there is nothing to prune.
    """
    if keep_turns < 1:
        raise PruningError("Keep at least one turn")
    validate_rollout(records, source_thread_id)
    order = _segment_turns(records)
    if len(order) <= keep_turns:
        raise PruningError("Conversation has no turns beyond the kept window")
    pruned_turns = set(order[:-keep_turns])

    # Final assistant reply per pruned turn: an explicit final_answer
    # phase wins; without phases the last assistant message is final
    # and earlier ones are commentary.
    final_index: dict[str, int] = {}
    for index, record in enumerate(records):
        if record.get("type") != "response_item":
            continue
        payload = _payload(record)
        turn_id = _turn_id(record)
        if (
            turn_id in pruned_turns
            and payload.get("type") == "message"
            and payload.get("role") == "assistant"
        ):
            if payload.get("phase") in ("final_answer", "finalAnswer"):
                final_index[turn_id] = index
            elif turn_id not in final_index:
                final_index[turn_id] = index
            elif _payload(records[final_index[turn_id]]).get("phase") not in (
                "final_answer",
                "finalAnswer",
            ):
                final_index[turn_id] = index

    kept: list[dict[str, object]] = []
    removed_item_ids: set[str] = set()
    tool_pairs = reasoning = commentary = 0
    current_turn: str | None = None
    for index, record in enumerate(records):
        payload = _payload(record)
        kind = payload.get("type")
        turn_id = _turn_id(record)
        if record.get("type") == "event_msg" and kind == "task_started":
            current_turn = turn_id
        scope = turn_id if turn_id is not None else current_turn
        if record.get("type") == "event_msg" and kind == "task_complete":
            current_turn = None
        if scope in pruned_turns and record.get("type") == "response_item":
            if kind == "reasoning":
                reasoning += 1
                continue
            if kind in TOOL_CALL_TYPES:
                tool_pairs += 1
                if isinstance(payload.get("id"), str):
                    removed_item_ids.add(payload["id"])
                continue
            if kind in TOOL_OUTPUT_TYPES:
                if isinstance(payload.get("id"), str):
                    removed_item_ids.add(payload["id"])
                continue
            if (
                kind == "message"
                and payload.get("role") == "assistant"
                and final_index.get(scope) != index
            ):
                commentary += 1
                if isinstance(payload.get("id"), str):
                    removed_item_ids.add(payload["id"])
                continue
        kept.append(copy.deepcopy(record))

    # item_completed events mirror removed items; dropping the mirror
    # keeps thread/read reconstruction consistent with the kept history.
    synthesized: list[dict[str, object]] = []
    for record in kept:
        payload = _payload(record)
        if record.get("type") == "event_msg" and payload.get("type") == "item_completed":
            item = payload.get("item")
            if isinstance(item, dict) and item.get("id") in removed_item_ids:
                continue
        synthesized.append(record)

    synthesized = [
        _replace_thread_id(record, source_thread_id, new_thread_id)  # type: ignore[arg-type]
        for record in synthesized
    ]
    for index, record in enumerate(synthesized):
        record["ordinal"] = index
    validate_rollout(synthesized, new_thread_id)
    stats = PruneStats(
        turns_total=len(order),
        turns_pruned=len(pruned_turns),
        tool_pairs_removed=tool_pairs,
        reasoning_removed=reasoning,
        commentary_removed=commentary,
        records_before=len(records),
        records_after=len(synthesized),
        estimated_tokens_before=estimate_tokens(records),
        estimated_tokens_after=estimate_tokens(synthesized),
    )
    return PrunedRollout(records=tuple(synthesized), stats=stats)
