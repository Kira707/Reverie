"""Cache-Aware 3-tier context compaction (L3 offload hook + L1 batch prune + L2 rolling summary).

Never deletes historical events and never mutates the frozen static system prefix.
Deterministic mode disables automatic mid-turn compaction to guarantee eval reproducibility.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from ..events import (
    ASSISTANT_MESSAGE,
    COMPACTION_SUMMARY,
    LLM_USAGE,
    TOOL_RESULT,
    USER_MESSAGE,
    SessionEvent,
)
from ..llm.profiles import DEFAULT_AUTO_COMPACT_THRESHOLD
from .projection import (
    _filter_rolled_back,
    derive_messages,
    estimate_tokens,
)

if TYPE_CHECKING:
    from ..context import RuntimeContext

_PROMPTS_DIR = Path(__file__).resolve().parent.parent / "data" / "prompts"
_L1_PRUNE_MIN_CHARS = 600


@lru_cache(maxsize=1)
def _load_compaction_prompt() -> str:
    return (_PROMPTS_DIR / "compaction.md").read_text(encoding="utf-8").strip()


@dataclass(frozen=True, slots=True)
class CompactionResult:
    compacted: bool
    tier: Literal["none", "l1", "l2"] = "none"
    covers_to_seq: int = -1
    pruned_calls: dict[str, str] = field(default_factory=dict)
    summary: str = ""
    estimated_saved_tokens: int = 0
    event: SessionEvent | None = None


def _latest_baseline(active: Sequence[SessionEvent]) -> tuple[int, dict[str, str], str]:
    covers_to_seq = -1
    pruned: dict[str, str] = {}
    summary = ""
    for ev in active:
        if ev.type == COMPACTION_SUMMARY:
            raw_cover = ev.data.get("covers_to_seq", ev.data.get("covered_to_seq", -1))
            if isinstance(raw_cover, int):
                covers_to_seq = raw_cover
            raw_pruned = ev.data.get("pruned_calls")
            if isinstance(raw_pruned, dict):
                pruned = {str(k): str(v) for k, v in raw_pruned.items()}
            elif isinstance(raw_pruned, list):
                pruned = {str(k): "[已折叠：早期工具输出已压缩]" for k in raw_pruned}
            summary = str(ev.data.get("summary") or "")
    return covers_to_seq, pruned, summary


def _safe_user_boundary(active: Sequence[SessionEvent], *, keep_recent_users: int = 2) -> int:
    """Return the last seq strictly before the N-th-from-last active user/message.

    Cutting immediately before a ``user/message`` guarantees we never split an
    ``assistant/message`` from its paired ``tool/result`` messages.
    """
    user_seqs = [ev.seq for ev in active if ev.type == USER_MESSAGE]
    if len(user_seqs) < keep_recent_users:
        return -1
    cutoff_user_seq = user_seqs[-keep_recent_users]
    earlier = [ev.seq for ev in active if ev.seq < cutoff_user_seq]
    return earlier[-1] if earlier else -1


def _latest_prompt_tokens(active: Sequence[SessionEvent]) -> int:
    for ev in reversed(active):
        if ev.type == LLM_USAGE:
            pt = int(ev.data.get("prompt_tokens") or 0)
            if pt > 0:
                return pt
    # Fallback estimate when no llm/usage has been recorded yet.
    msgs = derive_messages(active)
    return sum(estimate_tokens(str(m.get("content") or "")) for m in msgs)


def _collect_l1_candidates(
    active: Sequence[SessionEvent],
    *,
    covers_to_seq: int,
    existing_pruned: dict[str, str],
    boundary_seq: int,
) -> tuple[dict[str, str], int]:
    """Identify older verbose tool/result observations eligible for zero-LLM L1 folding."""
    new_pruned: dict[str, str] = {}
    saved_tokens = 0
    for ev in active:
        if ev.seq <= covers_to_seq or ev.seq > boundary_seq:
            continue
        if ev.type != TOOL_RESULT:
            continue
        call_id = str(ev.data.get("tool_call_id") or "")
        if not call_id or call_id in existing_pruned:
            continue
        content = str(ev.data.get("content") or "")
        if len(content) < _L1_PRUNE_MIN_CHARS:
            continue
        name = str(ev.data.get("name") or "tool")
        first_line = (content.splitlines()[0] if content.splitlines() else "")[:100]
        folded = f"[已折叠 {name} 输出 (原 {len(content)} 字符) | 预览: {first_line}]"
        gain = max(0, estimate_tokens(content) - estimate_tokens(folded))
        if gain > 0:
            new_pruned[call_id] = folded
            saved_tokens += gain
    return new_pruned, saved_tokens


def should_auto_compact(
    log: Sequence[SessionEvent],
    context_window: int,
    *,
    threshold: float = DEFAULT_AUTO_COMPACT_THRESHOLD,
    min_net_gain: int = 800,
    soft_tokens: int | None = None,
) -> bool:
    """Return True when real prompt_tokens crossed threshold AND meaningful savings exist."""
    if context_window <= 0:
        return False
    active = _filter_rolled_back(log)
    prompt_tokens = _latest_prompt_tokens(active)
    if prompt_tokens < (soft_tokens if soft_tokens is not None else int(context_window * threshold)):
        return False

    covers_to_seq, existing_pruned, _ = _latest_baseline(active)
    boundary_seq = _safe_user_boundary(active, keep_recent_users=2)
    if boundary_seq <= covers_to_seq:
        return False

    _, l1_gain = _collect_l1_candidates(
        active,
        covers_to_seq=covers_to_seq,
        existing_pruned=existing_pruned,
        boundary_seq=boundary_seq,
    )
    if l1_gain >= min_net_gain:
        return True

    # Estimate L2 compressible span tokens.
    span_tokens = 0
    for ev in active:
        if covers_to_seq < ev.seq <= boundary_seq and ev.type in (
            USER_MESSAGE,
            ASSISTANT_MESSAGE,
            TOOL_RESULT,
        ):
            span_tokens += estimate_tokens(str(ev.data.get("content") or ""))
    # Assume rolling summary consumes ~300 tokens.
    return (span_tokens - 300) >= min_net_gain


def _format_transcript_for_summary(
    active: Sequence[SessionEvent], *, after_seq: int, up_to_seq: int, prev_summary: str
) -> str:
    lines: list[str] = []
    if prev_summary:
        lines.append(f"[Previous Summary]\n{prev_summary}\n")
    for ev in active:
        if ev.seq <= after_seq or ev.seq > up_to_seq:
            continue
        if ev.type == USER_MESSAGE:
            lines.append(f"USER (seq={ev.seq}): {ev.data.get('content', '')}")
        elif ev.type == ASSISTANT_MESSAGE:
            content = str(ev.data.get("content") or "")
            calls = ev.data.get("tool_calls") or []
            call_names = [
                str((c.get("function") or {}).get("name") or c.get("name") or "")
                for c in calls
            ]
            suffix = f" [called tools: {', '.join(call_names)}]" if call_names else ""
            lines.append(f"ASSISTANT (seq={ev.seq}): {content}{suffix}")
        elif ev.type == TOOL_RESULT:
            name = str(ev.data.get("name") or "tool")
            body = str(ev.data.get("content") or "")
            if len(body) > 1200:
                body = body[:1200] + "... [truncated for summarization]"
            lines.append(f"TOOL[{name}] (seq={ev.seq}): {body}")
    return "\n\n".join(lines)


def _has_compressible_dialogue(
    active: Sequence[SessionEvent], *, after_seq: int, up_to_seq: int
) -> bool:
    return any(
        after_seq < ev.seq <= up_to_seq
        and ev.type in (USER_MESSAGE, ASSISTANT_MESSAGE, TOOL_RESULT)
        for ev in active
    )


async def compact_session(
    ctx: RuntimeContext,
    *,
    keep_hint: str = "",
    force: bool = False,
    threshold: float | None = None,
    min_net_gain: int = 800,
) -> CompactionResult:
    """Execute Cache-Aware compaction: L1 batch prune first, escalating to L2 rolling summary."""
    from ..context import RuntimeMode

    if ctx.runtime_mode == RuntimeMode.DETERMINISTIC and not force:
        return CompactionResult(compacted=False)

    log = await ctx.store.read(ctx.session_id)
    active = _filter_rolled_back(log)
    profile = getattr(ctx.model, "profile", None) if threshold is None else None
    threshold = threshold if threshold is not None else DEFAULT_AUTO_COMPACT_THRESHOLD
    soft_tokens = profile.auto_compact_soft_tokens if profile is not None else None
    if not force and not should_auto_compact(
        active,
        ctx.model.context_window,
        threshold=threshold,
        min_net_gain=min_net_gain,
        soft_tokens=soft_tokens,
    ):
        return CompactionResult(compacted=False)

    covers_to_seq, existing_pruned, prev_summary = _latest_baseline(active)
    boundary_seq = _safe_user_boundary(active, keep_recent_users=2)
    if force and (
        boundary_seq <= covers_to_seq
        or not _has_compressible_dialogue(active, after_seq=covers_to_seq, up_to_seq=boundary_seq)
    ):
        # Manual /compact on 2-turn sessions: keep the latest user turn intact and compact earlier turn(s).
        boundary_seq = _safe_user_boundary(active, keep_recent_users=1)
    if boundary_seq <= covers_to_seq or not _has_compressible_dialogue(
        active, after_seq=covers_to_seq, up_to_seq=boundary_seq
    ):
        return CompactionResult(compacted=False)

    # Tier L1: zero-LLM batch folding of verbose historical tool results.
    l1_new, l1_saved = _collect_l1_candidates(
        active,
        covers_to_seq=covers_to_seq,
        existing_pruned=existing_pruned,
        boundary_seq=boundary_seq,
    )
    merged_pruned = {**existing_pruned, **l1_new}
    prompt_tokens = _latest_prompt_tokens(active)
    target_tokens = profile.auto_compact_target_tokens if profile is not None else None
    if target_tokens is None:
        target_tokens = int(ctx.model.context_window * max(0.5, threshold - 0.10))

    use_l1_only = (
        bool(l1_new)
        and not keep_hint.strip()
        and (
            (not force and (prompt_tokens - l1_saved) <= target_tokens and l1_saved >= min_net_gain)
            or (force and (prompt_tokens - l1_saved) <= target_tokens and l1_saved >= min_net_gain)
        )
    )

    if use_l1_only:
        ev = await ctx.store.append(
            ctx.session_id,
            COMPACTION_SUMMARY,
            {
                "covers_to_seq": covers_to_seq,
                "pruned_calls": merged_pruned,
                "summary": prev_summary,
                "tier": "l1",
                "estimated_saved_tokens": l1_saved,
            },
        )
        return CompactionResult(
            compacted=True,
            tier="l1",
            covers_to_seq=covers_to_seq,
            pruned_calls=merged_pruned,
            summary=prev_summary,
            estimated_saved_tokens=l1_saved,
            event=ev,
        )

    # Tier L2: structured rolling summary up to safe user/message boundary.
    transcript = _format_transcript_for_summary(
        active,
        after_seq=covers_to_seq,
        up_to_seq=boundary_seq,
        prev_summary=prev_summary,
    )
    if not transcript.strip():
        return CompactionResult(compacted=False)

    user_prompt = f"Transcript to compact (through seq={boundary_seq}):\n\n{transcript}"
    if keep_hint.strip():
        user_prompt += f"\n\n[User Retention Instruction — MUST PRESERVE]\n{keep_hint.strip()}"

    summary_res = await ctx.model.complete(
        [
            {"role": "system", "content": _load_compaction_prompt()},
            {"role": "user", "content": user_prompt},
        ],
        max_tokens=1024,
    )
    summary_text = summary_res.content.strip()
    if not summary_text:
        return CompactionResult(compacted=False)

    before_tokens = estimate_tokens(transcript)
    after_tokens = estimate_tokens(summary_text)
    saved = max(0, before_tokens - after_tokens) + l1_saved

    ev = await ctx.store.append(
        ctx.session_id,
        COMPACTION_SUMMARY,
        {
            "covers_to_seq": boundary_seq,
            "pruned_calls": merged_pruned,
            "summary": summary_text,
            "tier": "l2",
            "keep_hint": keep_hint.strip() or None,
            "estimated_saved_tokens": saved,
        },
    )
    return CompactionResult(
        compacted=True,
        tier="l2",
        covers_to_seq=boundary_seq,
        pruned_calls=merged_pruned,
        summary=summary_text,
        estimated_saved_tokens=saved,
        event=ev,
    )
