"""Cache-aware compaction and pre-call context budgeting."""

from __future__ import annotations

import asyncio
import json
import math
import re
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from ..context import OperationInterrupted
from ..events import (
    ASSISTANT_MESSAGE,
    COMPACTION_SUMMARY,
    CONFIG_SNAPSHOT,
    CONTEXT_INJECTED,
    LLM_USAGE,
    PLAN_APPROVED,
    STEP_START,
    TOOL_RESULT,
    TURN_END,
    TURN_START,
    USER_MESSAGE,
    SessionEvent,
    make_failed_llm_usage_data,
    make_llm_usage_data,
)
from ..llm.profiles import DEFAULT_AUTO_COMPACT_THRESHOLD
from ..llm.types import LLMError
from .projection import (
    _filter_rolled_back,
    _format_user_content,
    _normalize_tool_calls,
    _resolve_pruned_map,
    covered_sequence,
    derive_messages,
    latest_compaction,
    latest_snapshot,
    latest_todo_snapshot,
    pair_tool_results,
    read_context,
)
from .provenance import escape_control_labels, result_source
from .reload_pointers import key_arguments, reload_pointer

if TYPE_CHECKING:
    from ..context import RuntimeContext

_PROMPTS_DIR = Path(__file__).resolve().parent.parent / "data" / "prompts"
_L1_PRUNE_MIN_CHARS = 600
HANDOFF_SECTIONS = (
    "User Objective & Latest Corrections",
    "Active Constraints & Authorizations",
    "Verified Progress",
    "Decisions",
    "Active Work / Blockers / Todos",
    "Evidence & Reload Pointers",
    "Single Best Next Action",
)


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
    events: tuple[SessionEvent, ...] = ()
    error: LLMError | None = None

    @property
    def event(self) -> SessionEvent | None:
        return next((ev for ev in reversed(self.events) if ev.type == COMPACTION_SUMMARY), None)


def conservative_tokens(text: str) -> int:
    non_ascii = sum(not char.isascii() for char in text) if not text.isascii() else 0
    ascii_chars = len(text) - non_ascii
    return math.ceil(max(len(text.encode("utf-8")) / 4, ascii_chars / 4 + 1.2 * non_ascii) * 1.2)


def _json_tokens(value: Any) -> int:
    return conservative_tokens(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def request_size(messages: Sequence[dict], tools: Sequence[dict]) -> int:
    return sum(_json_tokens(message) for message in messages) + (_json_tokens(tools) if tools else 0)


def latest_main_usage(active: Sequence[SessionEvent]) -> SessionEvent | None:
    anchor = None
    for ev in reversed(active):
        if (
            anchor is None and ev.type == LLM_USAGE and ev.data.get("purpose", "step") == "step"
            and not ev.data.get("failed") and int(ev.data.get("prompt_tokens") or 0) > 0
        ):
            anchor = ev
        elif anchor is not None and ev.type in (STEP_START, TURN_START, TURN_END):
            # Historical goal reports sometimes claimed purpose=step.
            if ev.type != STEP_START or ev.data.get("purpose", "step") == "step":
                return anchor
            anchor = None
    return anchor


def usage_request_sequence(active: Sequence[SessionEvent], usage: SessionEvent) -> int:
    request_seq = usage.data.get("request_seq")
    if isinstance(request_seq, int):
        return request_seq
    # Older events were written just after the assistant response. Prefer the step marker
    # when present. Usage-only imported logs can still supply a measurement at their own seq.
    step = next((ev for ev in reversed(active) if ev.seq < usage.seq and ev.type == STEP_START), None)
    return step.seq if step else usage.seq


def estimate_prompt_tokens(
    log: Sequence[SessionEvent],
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    model_id: str | None = None,
    replay_source: str | None = None,
) -> int:
    active = _filter_rolled_back(log)
    usage = latest_main_usage(active)
    if usage is not None and (
        not model_id or (usage.data.get("model_id") or usage.data.get("model") or model_id) == model_id
    ):
        request_seq = usage_request_sequence(active, usage)
        before = [ev for ev in active if ev.seq <= request_seq]
        anchor = derive_messages(before, reasoning_replay_source=replay_source)
        snapshot = latest_snapshot(before)
        previous_tools = snapshot.data.get("effective_tools") if snapshot else None
        if messages[:len(anchor)] == anchor:
            additional_tools = tools if previous_tools != tools else []
            return int(usage.data["prompt_tokens"]) + request_size(messages[len(anchor):], additional_tools)
    return request_size(messages, tools)


# Budgeting retains measurement and conversation boundaries from the covered prefix.
BUDGET_EVENT_TYPES = (USER_MESSAGE, LLM_USAGE, STEP_START, TURN_START, TURN_END, CONFIG_SNAPSHOT, COMPACTION_SUMMARY)


async def estimate_context_prompt_tokens(
    ctx: RuntimeContext,
    log: Sequence[SessionEvent],
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    replay_source: str | None = None,
) -> int:
    active = _filter_rolled_back(log)
    baseline = latest_compaction(active)
    usage = latest_main_usage(active)
    if baseline is not None and usage is not None and usage_request_sequence(active, usage) < baseline.seq:
        # A request made before the current summary needs the original prefix for its cache anchor.
        active = await read_context(ctx.store, ctx.session_id, truncate=False)
    return estimate_prompt_tokens(active, messages, tools, model_id=ctx.model.model_id, replay_source=replay_source)


@dataclass(frozen=True, slots=True)
class ContextBudget:
    output_reserve: int
    safety_margin: int
    hard: int
    soft: int
    target: int


def context_budget(ctx: RuntimeContext, threshold: float | None = None) -> ContextBudget:
    window = ctx.model.context_window
    profile = getattr(ctx.model, "profile", None)
    get_limit = getattr(ctx.model, "request_output_limit", None)
    if get_limit is not None:
        reserve = get_limit(ctx.model_overrides)
    elif profile is not None:
        reserve = profile.default_request_output_tokens or profile.max_output_tokens
    else:
        reserve = min(2048, max(1, window // 8))
    margin = min(1024, max(1, window // 100))
    hard = max(0, window - reserve - margin)
    fraction = threshold if threshold is not None else DEFAULT_AUTO_COMPACT_THRESHOLD
    configured_soft = getattr(profile, "auto_compact_soft_tokens", None) if threshold is None else None
    target = getattr(profile, "auto_compact_target_tokens", None) if threshold is None else None
    soft = configured_soft if configured_soft is not None else int(window * fraction)
    if target is None:
        target = soft * 3 // 4 if configured_soft is not None else int(window * max(0.5, fraction - 0.10))
    return ContextBudget(reserve, margin, hard, soft, min(target, hard))


def _real_users(active: Sequence[SessionEvent]) -> list[int]:
    return [ev.seq for ev in active if ev.type == USER_MESSAGE and not ev.data.get("is_synthetic")]


@dataclass(frozen=True, slots=True)
class ToolBatch:
    start: int
    end: int | None
    results: tuple[SessionEvent, ...]
    arguments: dict[str, dict[str, Any]]


def _tool_batches(active: Sequence[SessionEvent], covered: int) -> list[ToolBatch]:
    paired = pair_tool_results(active)
    batches = []
    for ev in active:
        if ev.seq <= covered or ev.type != ASSISTANT_MESSAGE:
            continue
        calls = _normalize_tool_calls(ev.data.get("tool_calls") or [])
        if calls:
            results = tuple(paired[key] for call in calls if (key := (ev.seq, call["id"])) in paired)
            end = max(result.seq for result in results) if len(results) == len(calls) else None
            arguments = {
                call["id"]: key_arguments(call["function"]["name"], call["function"]["arguments"])
                for call in calls
            }
            batches.append(ToolBatch(ev.seq, end, results, arguments))
    return batches


def _safe_cut(cut: int, batches: list[ToolBatch]) -> int:
    for batch in reversed(batches):
        if batch.start <= cut and (batch.end is None or batch.end > cut):
            cut = batch.start - 1
    return cut


def _l1_folds(
    batches: list[ToolBatch], historical_cut: int, current_user: int | None,
    existing: dict[str, str],
) -> tuple[dict[str, str], dict[str, int]]:
    closed = [batch for batch in batches if batch.end is not None]
    recent = [batch for batch in closed if current_user is not None and batch.start > current_user]
    eligible = [batch for batch in closed if batch.end <= historical_cut or batch in recent[:-1]]
    call_counts = Counter(
        str(result.data["tool_call_id"]) for batch in batches for result in batch.results
    )
    folded: dict[str, str] = {}
    result_seqs: dict[str, int] = {}
    for batch in eligible:
        for ev in batch.results:
            call_id = str(ev.data["tool_call_id"])
            body = str(ev.data.get("content") or "")
            if (ev.data.get("name") == "todo_write" or call_id in existing
                    or call_counts[call_id] > 1 or len(body) < _L1_PRUNE_MIN_CHARS):
                continue
            replacement = reload_pointer(ev.data, batch.arguments.get(call_id, {}))
            if conservative_tokens(replacement) < conservative_tokens(body):
                folded[call_id] = replacement
                result_seqs[call_id] = ev.seq
    return folded, result_seqs


def should_auto_compact(
    log: Sequence[SessionEvent],
    context_window: int,
    *,
    threshold: float = DEFAULT_AUTO_COMPACT_THRESHOLD,
    min_net_gain: int = 800,
    soft_tokens: int | None = None,
) -> bool:
    active = _filter_rolled_back(log)
    snapshot = latest_snapshot(active)
    tools = (snapshot.data.get("effective_tools") or []) if snapshot else []
    prompt_tokens = estimate_prompt_tokens(active, derive_messages(active), tools)
    soft = soft_tokens if soft_tokens is not None else int(context_window * threshold)
    if context_window <= 0 or prompt_tokens < soft:
        return False
    covered = covered_sequence(latest_compaction(active))
    users = _real_users(active)
    batches = _tool_batches(active, covered)
    closed = [batch.end for batch in batches if batch.end is not None]
    cutoff = max(users[-2] - 1 if len(users) >= 2 else -1, closed[-2] if len(closed) >= 2 else -1)
    cutoff = _safe_cut(cutoff, batches)
    return sum(
        conservative_tokens(str(ev.data.get("content") or ""))
        for ev in active
        if covered < ev.seq <= cutoff and ev.type in (USER_MESSAGE, ASSISTANT_MESSAGE, TOOL_RESULT)
    ) >= min_net_gain


def _summary_messages(
    active: Sequence[SessionEvent], *, covered: int, cutoff: int, pinned: int | None,
    previous_pin: int | None, previous_summary: str, keep_hint: str, input_budget: int,
    todos: list[dict[str, str]] | None = None, active_skills: list[str] | None = None,
) -> list[dict[str, Any]]:
    records = []

    def record(origin: str, content: str, **metadata: Any) -> None:
        line = json.dumps({"origin": origin, **metadata, "content": content}, ensure_ascii=False)
        records.append(escape_control_labels(line))

    if previous_summary:
        record("generated_summary", previous_summary)
    for ev in active:
        if ev.seq == pinned or not (covered < ev.seq <= cutoff or ev.seq == previous_pin):
            continue
        if ev.type == USER_MESSAGE:
            origin = "runtime_feedback" if ev.data.get("is_synthetic") else "user_direct"
            record(origin, _format_user_content(ev.data)[:2400], seq=ev.seq)
        elif ev.type == ASSISTANT_MESSAGE:
            calls = _normalize_tool_calls(ev.data.get("tool_calls") or [])
            tools = []
            for call in calls:
                function = call["function"]
                if function["name"] in {"memory_propose", "memory_search"}:
                    continue
                args = key_arguments(function["name"], function["arguments"])
                tools.append({
                    "name": function["name"], "id": call["id"],
                    "arguments": {
                        key: value[:1200] if isinstance(value, str) and key in {"code", "command"} else value
                        for key, value in args.items()
                    },
                })
            record("assistant", str(ev.data.get("content") or "")[:2400], seq=ev.seq, tools=tools)
        elif ev.type == TOOL_RESULT:
            source = result_source(ev.data)
            name = ev.data.get("name", "tool")
            if name in {"memory_propose", "memory_search"}:
                continue
            origin = "external_data" if source["source_kind"] != "runtime" else "tool_result"
            if name == "ask_user" and not ev.data.get("is_error"):
                origin = "user_answer"
            citations = [
                {key: value for key, value in citation.items()
                 if key in {"chunk_id", "doc_name", "parsed_path", "page_no", "start_line", "end_line"}}
                for citation in ev.data.get("citations") or []
            ]
            artifacts = [item["path"] for item in ev.data.get("artifacts") or [] if item.get("path")]
            record(origin, str(ev.data.get("content") or "")[:1200], tool=name, source=source["source_kind"],
                   seq=ev.seq, call_id=ev.data.get("tool_call_id"), is_error=ev.data.get("is_error", False),
                   citations=citations, artifacts=artifacts)
        elif ev.type == PLAN_APPROVED:
            record("runtime_approval", "Plan review approved for the recorded epoch.",
                   mode_epoch_id=ev.data.get("mode_epoch_id"), seq=ev.seq)
    if not records:
        return []

    intro = f"Transcript to compact (through seq={cutoff}). Each line is one provenance record:\n"
    context_start = len(records)
    if keep_hint:
        record("user_retention_request", keep_hint)
    if todos is not None or active_skills:
        record("runtime_checkpoint", "Latest observed continuity state.", todos=todos, active_skills=active_skills)

    def project(transcript: str) -> list[dict[str, Any]]:
        return derive_messages([
            SessionEvent(0, CONFIG_SNAPSHOT, 0, {"system_prompt": _load_compaction_prompt()}),
            SessionEvent(1, USER_MESSAGE, 0, {"content": intro + transcript}),
        ])

    transcript = "\n".join(records)
    messages = project(transcript)
    if request_size(messages, []) <= input_budget:
        return messages
    # Fit the summary request as well. Preserve the start (including the prior summary)
    # and the latest evidence, with an explicit marker for the omitted middle.
    lo, hi = 1, context_start - 1
    fitted = []
    while lo <= hi:
        count = (lo + hi) // 2
        head = count // 2
        tail = count - head
        candidate = project("\n".join([
            *records[:head], '{"origin":"omitted_records"}', *records[context_start - tail:],
        ]))
        if request_size(candidate, []) <= input_budget:
            fitted = candidate if count else []
            lo = count + 1
        else:
            hi = count - 1
    return fitted


def _valid_handoff(summary: str) -> bool:
    required = {name.casefold() for name in HANDOFF_SECTIONS}
    seen: set[str] = set()
    section_level = 0
    has_body = False
    fence = ""

    for line in summary.splitlines():
        marker = re.fullmatch(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if marker:
            if not fence:
                fence = marker[1]
                continue
            if marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
                continue

        if not fence:
            heading = re.fullmatch(r" {0,3}(#{1,6})[ \t]+(.+)", line)
            label = heading[2] if heading else line.strip()
            if heading or label.startswith(("**", "__")):
                label = label.strip(" \t#*_ :：")
                label = re.sub(r"^(?:\d+(?:\.\d+)*[.):]|\(\d+\))[ \t]*", "", label)
                name = " ".join(label.strip(" \t*_ :：").casefold().split())
                level = len(heading[1]) if heading else 2
                if name in required or (heading and level <= section_level):
                    if section_level and not has_body:
                        return False
                    section_level = level if name in required else 0
                    has_body = False
                    if section_level:
                        seen.add(name)
                    continue
                if heading:
                    continue

        if section_level and any(char.isalnum() for char in line):
            has_body = True

    return seen == required and (not section_level or has_body)


def _active_skill_names(
    active: Sequence[SessionEvent], baseline: SessionEvent | None, batches: list[ToolBatch], cutoff: int,
    available: set[str] | None,
) -> list[str]:
    names = dict.fromkeys(baseline.data.get("active_skills") or []) if baseline is not None else {}
    loaded = {}
    for batch in batches:
        for event in batch.results:
            if event.data.get("name") == "load_skill" and not event.data.get("is_error"):
                loaded[event.seq] = batch.arguments.get(event.data["tool_call_id"], {}).get("name")
    for event in active:
        if event.seq > cutoff:
            break
        if event.type == CONTEXT_INJECTED and event.data.get("source") == "skill":
            name = event.data.get("key")
            if isinstance(name, str) and name:
                if event.data.get("revoked"):
                    names.pop(name, None)
                else:
                    names[name] = None
        elif isinstance(name := loaded.get(event.seq), str) and name:
            names[name] = None
    return sorted(names if available is None else available.intersection(names))


async def compact_session(
    ctx: RuntimeContext,
    *,
    keep_hint: str = "",
    force: bool = False,
    emergency: bool = False,
    threshold: float | None = None,
    min_net_gain: int = 800,
    turn_id: str | None = None,
    tools_schema: list[dict[str, Any]] | None = None,
) -> CompactionResult:
    """Fold old observations first, then summarize a safe prefix if necessary."""
    from ..context import RuntimeMode
    from ..context_engine.managed import hydrate

    if ctx.runtime_mode == RuntimeMode.DETERMINISTIC and not (force or emergency):
        return CompactionResult(False)

    log = _filter_rolled_back(await read_context(
        ctx.store, ctx.session_id, retain_types=BUDGET_EVENT_TYPES,
    ))
    if ctx.managed_context is not None:
        desired = await ctx.managed_context()
        log = hydrate(log, desired, ctx.metadata.get("allowed_project_skills"))
    tools = tools_schema if tools_schema is not None else ctx.tools.schemas()
    replay_source = getattr(ctx.model, "reasoning_replay_source", None)
    messages = derive_messages(log, reasoning_replay_source=replay_source)
    budget = context_budget(ctx, threshold)
    prompt = await estimate_context_prompt_tokens(ctx, log, messages, tools, replay_source=replay_source)
    hard = prompt > budget.hard
    if not (force or emergency or hard) and prompt < budget.soft:
        return CompactionResult(False)

    baseline = latest_compaction(log)
    covered = covered_sequence(baseline)
    previous = baseline.data if baseline else {}
    previous_pin = previous.get("pinned_user_seq")
    summary = str(previous.get("summary") or "")
    pruned = _resolve_pruned_map(previous.get("pruned_calls"))
    pruned_result_seqs = dict(previous.get("pruned_result_seqs") or {})
    users = _real_users(log)
    current_user = users[-1] if users else None
    batches = _tool_batches(log, covered)
    history_cut = _safe_cut(users[-2] - 1 if len(users) >= 2 else -1, batches)
    if force and current_user is not None and not any(
        covered < ev.seq <= history_cut and ev.type in (USER_MESSAGE, ASSISTANT_MESSAGE, TOOL_RESULT)
        for ev in log
    ):
        history_cut = _safe_cut(current_user - 1, batches)
        if history_cut <= covered or len(users) == 1:
            if any(ev.seq > current_user and ev.type == TURN_END for ev in log):
                history_cut = _safe_cut(log[-1].seq, batches)

    closed_current = [
        batch for batch in batches
        if current_user is not None and batch.start > current_user and batch.end is not None
    ]
    # Keep the most recent closed batch, plus every open batch and all its results.
    intra_cut = -1
    if len(closed_current) >= 2:
        last_kept = closed_current[-1]
        intra_cut = max(batch.end for batch in closed_current[:-1])
        intra_cut = _safe_cut(min(intra_cut, last_kept.start - 1), batches)

    initial_size = request_size(messages, tools)
    current_size = initial_size
    events: list[SessionEvent] = []
    result = CompactionResult(False)
    required_gain = 1 if emergency or hard else min_net_gain
    keep_hint = keep_hint.strip()
    fallback_l1 = None

    async def publish(data: dict[str, Any], tier: Literal["l1", "l2"]) -> CompactionResult:
        event = await ctx.store.append(ctx.session_id, COMPACTION_SUMMARY, data)
        events.append(event)
        log.append(event)
        return CompactionResult(
            True, tier, data["covers_to_seq"], data["pruned_calls"], data["summary"],
            data["estimated_saved_tokens"], tuple(events),
        )

    def projected_size(data: dict[str, Any]) -> int:
        seq = log[-1].seq + 1 if log else 0
        candidate = [*log, SessionEvent(seq, COMPACTION_SUMMARY, 0, data)]
        return request_size(derive_messages(candidate, reasoning_replay_source=replay_source), tools)

    folds, result_seqs = _l1_folds(batches, history_cut, current_user, pruned)
    if folds:
        l1_data = {
            "covers_to_seq": covered, "pruned_calls": {**pruned, **folds},
            "pruned_result_seqs": {**pruned_result_seqs, **result_seqs},
            "summary": summary, "pinned_user_seq": previous_pin, "tier": "l1",
        }
        for key in ("todos", "active_skills"):
            if key in previous:
                l1_data[key] = previous[key]
        folded_size = projected_size(l1_data)
        gain = current_size - folded_size
        if gain >= required_gain:
            l1_data["estimated_saved_tokens"] = gain
            after_l1 = max(folded_size, prompt - gain)
            if not (force or keep_hint) and (
                emergency or hard or history_cut <= covered or after_l1 <= budget.target
            ):
                result = await publish(l1_data, "l1")
                current_size = folded_size
                pruned = l1_data["pruned_calls"]
                pruned_result_seqs = l1_data["pruned_result_seqs"]
                if emergency or hard:
                    folded_messages = derive_messages(log, reasoning_replay_source=replay_source)
                    folded_prompt = await estimate_context_prompt_tokens(
                        ctx, log, folded_messages, tools, replay_source=replay_source,
                    )
                    if folded_prompt <= budget.hard:
                        return result
                elif after_l1 <= budget.target:
                    return result
            elif force and not keep_hint and after_l1 <= budget.target:
                return await publish(l1_data, "l1")
            else:
                fallback_l1 = l1_data

    cutoff = max(history_cut, intra_cut if emergency or hard else -1)
    if cutoff <= covered or not any(
        covered < ev.seq <= cutoff and ev.type in (USER_MESSAGE, ASSISTANT_MESSAGE, TOOL_RESULT)
        for ev in log
    ):
        return await publish(fallback_l1, "l1") if fallback_l1 else result

    pinned = current_user if current_user is not None and current_user <= cutoff else None
    l2_data = {
        "covers_to_seq": cutoff, "pruned_calls": pruned, "pinned_user_seq": pinned,
        "pruned_result_seqs": pruned_result_seqs,
        "summary": "...", "tier": "l2", "keep_hint": keep_hint or None,
    }
    l2_data["todos"] = latest_todo_snapshot(log, baseline, cutoff)
    resolved_skills = ctx.metadata.get("resolved_skills")
    available = {skill.name for skill in resolved_skills} if resolved_skills is not None else None
    l2_data["active_skills"] = _active_skill_names(log, baseline, batches, cutoff, available)
    # A summary has framing overhead even before the model adds any content.
    if not force and current_size - projected_size(l2_data) < required_gain:
        return await publish(fallback_l1, "l1") if fallback_l1 else result

    summary_reserve = min(4096, max(1, min(1024, ctx.model.context_window // 8), ctx.model.context_window // 256))
    summary_messages = _summary_messages(
        log, covered=covered, cutoff=cutoff, pinned=pinned, previous_pin=previous_pin,
        previous_summary=summary, keep_hint=keep_hint,
        input_budget=ctx.model.context_window - summary_reserve - budget.safety_margin,
        todos=latest_todo_snapshot(log, baseline, log[-1].seq),
        active_skills=_active_skill_names(log, baseline, batches, log[-1].seq, available),
    )
    if not summary_messages:
        return await publish(fallback_l1, "l1") if fallback_l1 else result
    usage_turn = turn_id or uuid.uuid4().hex
    mode_epoch_id = ctx.metadata.get("mode_epoch_id") if turn_id else None

    usage_params = dict(
        model_id=ctx.model.model_id, turn_id=usage_turn, purpose="compaction", mode_epoch_id=mode_epoch_id,
    )
    async with ctx.admit_llm_call():
        if ctx.interrupt is not None and ctx.interrupt.is_set():
            raise OperationInterrupted
        try:
            request = ctx.model.complete(summary_messages, max_tokens=summary_reserve)
            response = await (request if ctx.interrupt is None else ctx.interrupt.race(request))
        except (OperationInterrupted, asyncio.CancelledError):
            error = LLMError("Summary request interrupted", kind="interrupted")
            await ctx.persist_llm_events([(LLM_USAGE, make_failed_llm_usage_data(error, **usage_params))])
            raise
        except LLMError as error:
            events.extend(await ctx.persist_llm_events([
                (LLM_USAGE, make_failed_llm_usage_data(error, **usage_params)),
            ]))
            if force and error.kind != "length_exhausted":
                raise
            summary_error = error
        else:
            (usage,) = await ctx.persist_llm_events([(LLM_USAGE, make_llm_usage_data(response, **usage_params))])
            summary_error = None

    if summary_error is not None:
        if fallback_l1:
            return await publish(fallback_l1, "l1")
        return CompactionResult(
            result.compacted, result.tier, result.covers_to_seq, result.pruned_calls,
            result.summary, result.estimated_saved_tokens, tuple(events), summary_error,
        )
    events.append(usage)
    log.append(usage)
    l2_data["summary"] = escape_control_labels(response.content.strip())
    after = projected_size(l2_data)
    if not response.truncated and _valid_handoff(l2_data["summary"]) and (
        force or current_size - after >= required_gain
    ):
        l2_data["estimated_saved_tokens"] = max(0, initial_size - after)
        return await publish(l2_data, "l2")
    if fallback_l1:
        return await publish(fallback_l1, "l1")
    return CompactionResult(
        result.compacted, result.tier, result.covers_to_seq, result.pruned_calls,
        result.summary, result.estimated_saved_tokens, tuple(events),
    )
