"""Core ReAct async generator (run_turn / resume_turn) with Write-Ahead Yield invariant."""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
from functools import lru_cache
from itertools import count
from pathlib import Path
from typing import Any
from weakref import WeakValueDictionary

import httpx

from ..context import OperationInterrupted, RuntimeContext, RuntimeMode
from ..context_engine.managed import ManagedContext, hydrate, reconcile
from ..events import (
    AGENT_ERROR,
    AGENT_INTERRUPT,
    ASSISTANT_CHUNK,
    ASSISTANT_MESSAGE,
    CONFIG_SNAPSHOT,
    CONTEXT_INJECTED,
    GOAL_COMPLETION,
    INTERACTION_CONSUMED,
    INTERACTION_QUESTION,
    INTERACTION_RESOLVED,
    LLM_USAGE,
    MODE_CHANGED,
    PLAN_APPROVED,
    SESSION_FORKED,
    STEP_END,
    STEP_START,
    TOOL_APPROVAL,
    TOOL_CALL,
    TOOL_RESULT,
    TURN_END,
    TURN_ROLLED_BACK,
    TURN_START,
    USER_MESSAGE,
    SessionEvent,
    make_context_injected_data,
    make_failed_llm_usage_data,
    make_llm_usage_data,
    make_tool_result_data,
    make_user_message_data,
)
from ..llm._streaming import RETRYABLE_STATUS_CODES, transport_error
from ..llm.types import LLMDelta, LLMError, LLMQuotaExceeded, LLMResult, LLMToolCall, validate_tool_call_ids
from ..protocols import ToolContext, ToolOutput
from ..session.compaction import (
    BUDGET_EVENT_TYPES, compact_session, context_budget, estimate_context_prompt_tokens, request_size,
)
from ..session.projection import (
    _filter_rolled_back, covered_sequence, derive_messages, latest_compaction, latest_snapshot,
    mode_injection_identity, read_context,
)
from ..session.provenance import tool_source
from ..tools.registry import ToolArgumentError, parse_arguments
from .hooks import ExecutionDecision, HookBus, make_default_hook_bus
from .modes import (
    GoalCircuitBreakerTripped,
    GoalContract,
    GoalModePolicy,
    PLAN_DRAFTING,
    PLAN_EXECUTING,
    active_plan_approval,
    attach_mode_hooks,
    compute_goal_progress,
    mode_epoch_events,
    model_mode_switch_denial,
    render_mode_instructions,
)

_CHUNK_CHAR_THRESHOLD = 32
_CHUNK_TIME_THRESHOLD_S = 0.15
_MAX_LLM_RETRIES = 3
_PROMPTS_DIR = Path(__file__).resolve().parent.parent / "data" / "prompts"
_SUSPENSIONS = {"awaiting_approval", "awaiting_input"}
_NETWORK_FAILURE = re.compile(
    r"\btimed[ _-]?out\b(?![ \t]*=[ \t]*false)|\b(?:timeout|network_error)\b|"
    r"connection (?:refused|reset|failed|aborted)|web_fetch transport error|"
    r"(?:failed|could not|unable) to (?:connect|resolve (?:host|or connect))|"
    r"(?:network|host) (?:is )?unreachable|no route to host|port 443\b[^\r\n]*(?:unreachable|failed)|"
    r"(?:连接|请求)超时|连接(?:不上|失败|被拒绝)|网络不可达|443[^\r\n]*不可达",
    re.I,
)
_NETWORK_STOP_GUIDANCE = (
    "[Runtime] Two consecutive network or timeout failures. Stop repeating the same fetch or retry. "
    "Tell the user about the network or timeout limit and suggest a lower-cost alternative, "
    "such as checking metadata, fetching only the target file, or asking for a local path."
)
_resolution_locks: WeakValueDictionary[tuple[int, str], asyncio.Lock] = WeakValueDictionary()


@lru_cache(maxsize=1)
def load_default_system_prompt() -> str:
    return (_PROMPTS_DIR / "system.md").read_text(encoding="utf-8").strip()


async def _append_yield(
    ctx: RuntimeContext, ev_type: str, data: dict[str, Any]
) -> SessionEvent:
    """Write-Ahead Yield: persist to EventStore BEFORE handing event to caller."""
    return await ctx.store.append(ctx.session_id, ev_type, data)


async def _append_injections(ctx: RuntimeContext, injections: list[dict[str, Any]]) -> list[SessionEvent]:
    entries = []
    for injection in injections:
        data = make_context_injected_data(
            str(injection.get("source") or "context"),
            str(injection.get("key") or ""),
            str(injection.get("content") or ""),
            revoked=bool(injection.get("revoked")),
        )
        if data["source"] == "skill" and injection.get("project_skill_revision"):
            data["project_skill_revision"] = injection["project_skill_revision"]
        entries.append((CONTEXT_INJECTED, data))
    return await ctx.store.append_many(ctx.session_id, entries) if entries else []


async def _reconcile_managed(
    ctx: RuntimeContext, log: list[SessionEvent],
) -> tuple[list[ManagedContext], list[SessionEvent]]:
    if ctx.managed_context is None:
        return [], []
    desired = await ctx.managed_context()
    ctx.metadata["workspace_instructions_active"] = any(
        item.source == "workspace_instruction" for item in desired
    )
    entries = reconcile(log, desired)
    return desired, await ctx.store.append_many(ctx.session_id, entries) if entries else []


async def _is_interrupted(ctx: RuntimeContext) -> bool:
    if ctx.interrupt is None:
        return False
    return await ctx.interrupt.is_interrupted()


async def _emit_interrupted(
    ctx: RuntimeContext, turn_id: str, where: str
) -> AsyncIterator[SessionEvent]:
    ev_int = await _append_yield(
        ctx,
        AGENT_INTERRUPT,
        {"where": where, "message": ctx.interrupt.reason if ctx.interrupt else "interrupted"},
    )
    yield ev_int
    ev_end = await _append_turn_end(ctx, turn_id, stop_reason="interrupted", outcome="interrupted")
    yield ev_end


async def _invoke_tool(ctx: RuntimeContext, call: LLMToolCall, tool_ctx: ToolContext) -> ToolOutput | None:
    interrupt = ctx.interrupt
    if interrupt is None:
        return await ctx.tools.execute(call.name, call.arguments, tool_ctx)
    if interrupt.is_set():
        return None
    execution = asyncio.create_task(ctx.tools.execute(call.name, call.arguments, tool_ctx))
    stop = asyncio.create_task(interrupt.wait())
    try:
        done, _ = await asyncio.wait((execution, stop), return_when=asyncio.FIRST_COMPLETED)
        if stop in done:
            stop.result()
            execution.cancel()
            (result,) = await asyncio.shield(asyncio.gather(execution, return_exceptions=True))
            return result if isinstance(result, ToolOutput) else None
        return execution.result()
    finally:
        for task in (execution, stop):
            if not task.done() and not task.cancelling():
                task.cancel()
        await asyncio.gather(execution, stop, return_exceptions=True)


def _turn_events(log: list[SessionEvent], turn_id: str) -> list[SessionEvent]:
    active = _filter_rolled_back(log)
    for index in range(len(active) - 1, -1, -1):
        event = active[index]
        if event.type == TURN_START and event.data.get("turn_id") == turn_id:
            return active[index:]
    return []


def _epoch_fields(ctx: RuntimeContext) -> dict[str, Any]:
    return {key: ctx.metadata.get(key) for key in ("turn_id", "mode_epoch_id")}


def _mode_injection(
    ctx: RuntimeContext, plan_approval: dict[str, Any] | None = None,
) -> dict[str, Any]:
    phase = ctx.execution_mode
    if phase == "plan":
        phase = PLAN_EXECUTING if plan_approval is not None else PLAN_DRAFTING
    instructions = render_mode_instructions(
        ctx.execution_mode, goal_contract=ctx.metadata.get("goal_contract"), plan_approval=plan_approval,
    )
    data = {**make_context_injected_data("mode", phase, instructions), **_epoch_fields(ctx)}
    if ctx.execution_mode == "plan":
        data["plan_phase"] = phase
    return data


async def _ensure_mode_injection(ctx: RuntimeContext, log: list[SessionEvent]) -> SessionEvent | None:
    if ctx.execution_mode == "standard" and not ctx.metadata.get("entered_standard_mode"):
        return None
    approval = await active_plan_approval(ctx)
    data = _mode_injection(ctx, approval.data if approval else None)
    identity = mode_injection_identity(data)
    active = _filter_rolled_back(log)
    cutoff = covered_sequence(latest_compaction(active))
    if identity is not None and any(
        event.type == CONTEXT_INJECTED and mode_injection_identity(event.data) == identity
        for event in reversed(active) if event.seq > cutoff
    ):
        return None
    return await _append_yield(ctx, CONTEXT_INJECTED, data)


def _tool_fingerprint(call: LLMToolCall) -> str | None:
    try:
        args = parse_arguments(call.arguments)
    except ToolArgumentError:
        return None
    canonical = json.dumps([call.name, args], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


_MUTATION_PREVIEW_FIELDS = (
    "preimage_exists", "preimage_sha256", "previous_content", "previous_truncated", "preview_diff",
)


def _mutation_preview_digest(call_digest: str | None, data: dict[str, Any]) -> str:
    preview = {key: data[key] for key in _MUTATION_PREVIEW_FIELDS if key in data}
    canonical = json.dumps([call_digest, preview], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class _CallBinding:
    batch_seq: int
    step: int
    call_index: int
    call_id: str
    call_digest: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_seq": self.batch_seq, "step": self.step, "call_index": self.call_index,
            "call_id": self.call_id, "call_digest": self.call_digest,
        }


def _not_executed(call: LLMToolCall, ctx: RuntimeContext, reason: str) -> tuple[str, dict[str, Any]]:
    data = make_tool_result_data(
        tool_call_id=call.id, name=call.name, content=reason, is_error=True,
    )
    return TOOL_RESULT, {**data, **_epoch_fields(ctx), "error_kind": "not_executed"}


async def _suspend(
    ctx: RuntimeContext, binding: _CallBinding, kind: str, data: dict[str, Any],
) -> list[SessionEvent]:
    epoch = _epoch_fields(ctx)
    return await ctx.store.append_many(ctx.session_id, [
        (kind, {**epoch, **data, **binding.to_dict(), "suspension_id": uuid.uuid4().hex}),
        (STEP_END, {**epoch, "step": binding.step, "stopped": True, "suspended": True}),
    ])


_READ_WAVE_LIMIT = 3


def _make_tool_context(ctx: RuntimeContext, call: LLMToolCall) -> ToolContext:
    return ToolContext(
        session_id=ctx.session_id, project_id=ctx.project_id, workspace_root=ctx.workspace_root,
        call_id=call.id, sandbox=ctx.sandbox, retriever=ctx.retriever,
        metadata={**ctx.metadata, "runtime_context": ctx}, interrupt=ctx.interrupt,
        max_workspace_bytes=ctx.max_workspace_bytes,
    )


@dataclass(slots=True)
class _Admission:
    context: ToolContext
    permission: str
    decision: ExecutionDecision
    error: ToolOutput | None


async def _admit_tool(ctx: RuntimeContext, hooks: HookBus, call: LLMToolCall) -> _Admission:
    from ..tools.approval import absolute_command_denial, effective_tool_permission

    tool_ctx = _make_tool_context(ctx, call)
    permission = ctx.tools.get_permission(call.name)
    if ctx.metadata.get("subagent_depth") and getattr(ctx.tools, "get_spec", lambda _: None)(call.name) is None:
        return _Admission(tool_ctx, permission, ExecutionDecision(
            action="deny", reason=f"Subagent policy denied '{call.name}'. Use the available read-only tools.",
        ), None)
    preflight = getattr(ctx.tools, "preflight", None)
    error = preflight(call.name, call.arguments, tool_ctx) if preflight else None
    if call.name == "switch_mode":
        try:
            target = parse_arguments(call.arguments).get("target_mode")
        except ToolArgumentError:
            target = None
        if isinstance(target, str) and (error is None or target == "standard"):
            denial = await model_mode_switch_denial(
                ctx, ctx.execution_mode, target, ctx.metadata.get("mode_epoch_id"),
            )
            if denial:
                error = ToolOutput(
                    content=f"[MODE_SWITCH_DENIED] switch_mode.target_mode: {denial}",
                    is_error=True, error_kind="mode_switch_denied",
                )
    decision = ExecutionDecision()
    if error is None:
        denial = absolute_command_denial(ctx, call)
        if call.name == "submit_plan" and ctx.execution_mode != "plan":
            denial = ExecutionDecision(action="deny", reason="submit_plan requires Plan mode.")
        permission = effective_tool_permission(ctx, call, permission)
        decision = denial or await hooks.emit_pre_execute(ctx, call, permission)
    return _Admission(tool_ctx, permission, decision, error)


async def _timed_tool(
    ctx: RuntimeContext, call: LLMToolCall, tool_ctx: ToolContext,
) -> tuple[ToolOutput | None, int]:
    start = time.monotonic()
    output = await _invoke_tool(ctx, call, tool_ctx)
    return output, round((time.monotonic() - start) * 1000)


async def _read_wave(
    ctx: RuntimeContext, calls: list[LLMToolCall], contexts: dict[int, ToolContext], batch_seq: int,
) -> AsyncIterator[SessionEvent | tuple[int, ToolOutput | None, int, ToolContext]]:
    wave = list(contexts)
    delegated = calls[wave[0]].name == "subagent"

    async def record_calls(*, parallel: bool) -> list[SessionEvent]:
        size_field = "subagent_wave_size" if delegated else "read_wave_size"
        wave_fields = {size_field: len(wave), "read_wave_start": wave[0]} if parallel else {}
        return await ctx.store.append_many(ctx.session_id, [
            (TOOL_CALL, {
                **_epoch_fields(ctx), "tool_call_id": calls[slot].id, "name": calls[slot].name,
                "arguments": calls[slot].arguments, "batch_seq": batch_seq, **wave_fields,
            })
            for slot in wave
        ])

    if delegated:
        from ..tools.builtin.subagent import (
            SubagentBudget, admit_subagent_costs, requested_steps, reserve_subagents, subagent_admission_failure,
        )
        from ..tools.builtin.subagent_spend import SubagentGoalBudgetExceeded

        budget = ctx.metadata.get("subagent_budget") or SubagentBudget()
        children = [(contexts[slot], parse_arguments(calls[slot].arguments)) for slot in wave]
        steps = [requested_steps(args, budget) for _, args in children]
        async with reserve_subagents(ctx, steps, budget) as (ids, error):
            if error:
                for event in await record_calls(parallel=False):
                    yield event
                for index in wave:
                    yield index, ToolOutput(content=error, is_error=True, error_kind="subagent_budget"), 0, contexts[index]
                return
            for index, reservation in zip(wave, ids, strict=True):
                contexts[index].metadata["subagent_reservation"] = reservation
            recorded = False
            try:
                async with admit_subagent_costs(ctx, children) as sequential:
                    events = await record_calls(parallel=sequential is None)
                    recorded = True
                    for event in events:
                        yield event
                    if sequential is None:
                        async with aclosing(_run_wave_tasks(ctx, calls, contexts, completion_order=True)) as results:
                            async for result in results:
                                yield result
                    else:
                        first = next(slot for slot in wave if calls[slot].id == sequential.first_call_id)
                        for index in [first, *(slot for slot in wave if slot != first)]:
                            context = contexts[index]
                            if index != first:
                                try:
                                    sequential.reserve_next(calls[index].id)
                                except (LLMQuotaExceeded, SubagentGoalBudgetExceeded) as exc:
                                    yield index, ToolOutput(
                                        content=f"Subagent was not started after sequential delegation. {exc}",
                                        is_error=True, error_kind="subagent_budget_deferred",
                                    ), 0, context
                                    continue
                            output, duration = await _timed_tool(ctx, calls[index], context)
                            yield index, output, duration, context
            except (LLMQuotaExceeded, SubagentGoalBudgetExceeded) as exc:
                if not recorded:
                    for event in await record_calls(parallel=False):
                        yield event
                index = wave[0]
                yield index, subagent_admission_failure(exc), 0, contexts[index]
        return
    for event in await record_calls(parallel=True):
        yield event
    async with aclosing(_run_wave_tasks(ctx, calls, contexts)) as results:
        async for result in results:
            yield result


async def _run_wave_tasks(
    ctx: RuntimeContext, calls: list[LLMToolCall], contexts: dict[int, ToolContext],
    *, completion_order: bool = False,
) -> AsyncIterator[tuple[int, ToolOutput | None, int, ToolContext]]:
    tasks = {index: asyncio.create_task(_timed_tool(ctx, calls[index], context))
             for index, context in contexts.items()}
    try:
        pending = dict(tasks)
        while pending:
            if completion_order:
                done, _ = await asyncio.wait(pending.values(), return_when=asyncio.FIRST_COMPLETED)
                ready = [index for index, task in pending.items() if task in done]
            else:
                ready = [next(iter(pending))]
            for index in ready:
                try:
                    output, duration_ms = await pending.pop(index)
                except Exception:
                    if not completion_order:
                        raise
                    output, duration_ms = ToolOutput(content="This subagent could not finish its task.",
                                                     is_error=True, error_kind="subagent_failed"), 0
                yield index, output, duration_ms, contexts[index]
    finally:
        # Deadlines, interruption, and discarded streams all wait for read cleanup.
        for task in tasks.values():
            if not task.done():
                task.cancel()
        outcomes = await asyncio.gather(*tasks.values(), return_exceptions=True)
        for index, outcome in zip(tasks, outcomes, strict=True):
            if isinstance(outcome, tuple) and outcome[0] is not None:
                contexts[index].metadata["wave_result"] = outcome


async def _post_tool(
    ctx: RuntimeContext, hooks: HookBus, call: LLMToolCall, output: ToolOutput, binding: _CallBinding,
) -> ToolOutput:
    output.archive_slot = (binding.batch_seq, binding.call_index)
    return await hooks.emit_post_tool(ctx, call, output)


def _tool_result(
    ctx: RuntimeContext, call: LLMToolCall, output: ToolOutput,
    fingerprint: str | None, execution_ms: int | None,
) -> dict[str, Any]:
    result = make_tool_result_data(
        tool_call_id=call.id, name=call.name, content=output.content, is_error=output.is_error,
        artifacts=output.artifacts, stops_turn=output.stops_turn, ui_diff=output.ui_diff,
        citations=output.citations or None, source=tool_source(call.name, output.source),
    )
    result.update(_epoch_fields(ctx), fingerprint=fingerprint, execution_ms=execution_ms)
    if output.error_kind:
        result["error_kind"] = output.error_kind
    if output.todos is not None:
        result["todos"] = output.todos
    if ctx.execution_mode == "goal":
        from .verification import is_verification_result

        if is_verification_result(result):
            result["goal_evidence_reference"] = True
    return result


def _is_network_failure(result: dict[str, Any]) -> bool:
    if not result.get("is_error"):
        return False
    if result.get("timed_out") is True or result.get("error_kind") in {"timed_out", "network_error"}:
        return True
    return _NETWORK_FAILURE.search(str(result.get("content") or "")) is not None


async def _tool_budget_stop(
    ctx: RuntimeContext, call: LLMToolCall, tool_ctx: ToolContext, output: ToolOutput,
) -> tuple[str, str, list[tuple[str, dict]]] | None:
    quota_error = tool_ctx.metadata.get("llm_quota_error")
    if quota_error or (call.name == "subagent" and output.error_kind == "quota_exceeded"):
        event = (AGENT_ERROR, {
            **_epoch_fields(ctx), "stage": "subagent", "kind": "quota_exceeded",
            "status_code": 402, "message": quota_error or output.content,
        })
        return "quota_exceeded", "Platform quota was exhausted.", [event]
    contract = ctx.metadata.get("goal_contract")
    if call.name == "subagent" and isinstance(contract, GoalContract) and contract.max_cost_usd is not None:
        progress = await _goal_progress_payload(ctx)
        if (output.error_kind == "subagent_goal_budget"
            or (progress is not None and progress["tripped_breaker"] == "max_cost_usd")):
            return "goal_breaker", "The remaining Goal cost budget is insufficient.", []
    return None


async def _execute_tool_calls(
    ctx: RuntimeContext,
    hooks: HookBus,
    step: int,
    calls: list[LLMToolCall],
    *,
    batch_seq: int,
    start_index: int = 0,
    approval: _CallBinding | None = None,
    approved_preimage: tuple[bool, str | None] | None = None,
) -> AsyncIterator[tuple[str, Any]]:
    """Execute a sequence of tool calls, yielding ('event', ev) or terminal ('status', state)."""
    validate_tool_call_ids(call.id for call in calls)
    log = _turn_events(await read_context(ctx.store, ctx.session_id, truncate=False), ctx.metadata["turn_id"])
    previous = None
    repeats = 0
    for event in log:
        if event.type == TOOL_RESULT and (fingerprint := event.data.get("fingerprint")):
            repeats = repeats + 1 if previous == fingerprint else 1
            previous = fingerprint

    network_streak = 0
    for event in reversed(log):
        if event.type != TOOL_RESULT:
            continue
        if not _is_network_failure(event.data):
            break
        network_streak += 1
        if network_streak == 2:
            break

    async def append_results(entries: list[tuple[str, dict[str, Any]]]) -> list[SessionEvent]:
        nonlocal network_streak
        for event_type, data in entries:
            if event_type == TOOL_RESULT:
                network_streak = network_streak + 1 if _is_network_failure(data) else 0
                if network_streak == 2:
                    data["content"] += "\n\n" + _NETWORK_STOP_GUIDANCE
                    data["runtime_feedback"] = _NETWORK_STOP_GUIDANCE
        return await ctx.store.append_many(ctx.session_id, entries)

    admitted: dict[int, _Admission] = {}
    settled_through = start_index - 1
    parallel_read = getattr(ctx.tools, "is_parallel_read", lambda _: False)
    delegation_slots = [slot for slot, call in enumerate(calls) if call.name == "subagent"][:2]
    for index in range(start_index, len(calls)):
        if index <= settled_through:
            continue
        call = calls[index]
        if await _is_interrupted(ctx):
            yield ("status", "interrupted")
            return
        delegation = call.name == "subagent"
        if delegation and index not in delegation_slots:
            [event] = await append_results([_not_executed(
                call, ctx, "Delegate at most two independent read-only tasks per step.",
            )])
            yield ("event", event)
            continue

        fingerprint = _tool_fingerprint(call)
        binding = _CallBinding(batch_seq, step, index, call.id, fingerprint)
        authorized = approval is not None and approval == binding
        if approval is not None:
            if not authorized:
                raise ValueError("Approval no longer matches the suspended tool call")
            approval = None

        if not authorized and (parallel_read(call.name) or delegation):
            wave: list[int] = []
            digests: dict[int, str] = {}
            last, streak = previous, repeats
            wave_limit = 2 if delegation else _READ_WAVE_LIMIT
            for slot in range(index, min(index + wave_limit, len(calls))):
                candidate = calls[slot]
                compatible = candidate.name == "subagent" and slot in delegation_slots if delegation else parallel_read(candidate.name)
                if not compatible or await _is_interrupted(ctx):
                    break
                digest = _tool_fingerprint(candidate)
                streak = streak + 1 if digest == last else 1
                if digest is None or streak >= 3:
                    break
                admission = admitted.get(slot)
                if admission is None:
                    admission = admitted[slot] = await _admit_tool(ctx, hooks, candidate)
                if admission.error is not None or admission.decision.action != "allow":
                    break
                if delegation:
                    admission.context.metadata["subagent_batch_seq"] = batch_seq
                wave.append(slot)
                digests[slot] = digest
                last = digest
            if len(wave) > 1:
                status = None
                budget_stop = None
                settled = set()
                contexts = {slot: admitted.pop(slot).context for slot in wave}
                async with aclosing(_read_wave(ctx, calls, contexts, batch_seq)) as readings:
                    async for reading in readings:
                        if isinstance(reading, SessionEvent):
                            yield ("event", reading)
                            if await _is_interrupted(ctx):
                                status = "interrupted"
                                break
                            continue
                        slot, raw_output, execution_ms, tool_ctx = reading
                        if raw_output is None or await _is_interrupted(ctx):
                            status = "interrupted"
                            break
                        readonly = calls[slot]
                        digest = digests[slot]
                        slot_binding = _CallBinding(batch_seq, step, slot, readonly.id, digest)
                        output = await _post_tool(ctx, hooks, readonly, raw_output, slot_binding)
                        if await _is_interrupted(ctx):
                            status = "interrupted"
                            break
                        repeats = repeats + 1 if digest == previous else 1
                        previous = digest
                        result = _tool_result(ctx, readonly, output, digest, execution_ms)
                        [event] = await append_results([(TOOL_RESULT, result)])
                        yield ("event", event)
                        settled.add(slot)
                        budget_stop = await _tool_budget_stop(ctx, readonly, tool_ctx, output)
                        if budget_stop:
                            break
                        if output.stops_turn:
                            status = "stops_turn"
                            break
                if budget_stop:
                    status, reason, entries = budget_stop
                    for slot in range(index, len(calls)):
                        if slot in settled:
                            continue
                        sibling = calls[slot]
                        sibling_ctx = contexts.get(slot)
                        metadata = sibling_ctx.metadata if sibling_ctx is not None else {}
                        if finished := metadata.get("wave_result"):
                            output, elapsed = finished
                            binding = _CallBinding(batch_seq, step, slot, sibling.id, digests[slot])
                            output = await _post_tool(ctx, hooks, sibling, output, binding)
                            entries.append((TOOL_RESULT, _tool_result(ctx, sibling, output, digests[slot], elapsed)))
                        elif metadata.get("subagent_started"):
                            output = ToolOutput(content=f"Subagent interrupted. {reason}",
                                                is_error=True, error_kind="cancelled")
                            entries.append((TOOL_RESULT, _tool_result(ctx, sibling, output, digests[slot], None)))
                        else:
                            entries.append(_not_executed(sibling, ctx, f"Tool stopped. {reason}"))
                    for event in await append_results(entries):
                        yield ("event", event)
                    yield ("status", status)
                    return
                if status:
                    yield ("event", await _append_step_end(ctx, step, stopped=True))
                    yield ("status", status)
                    return
                settled_through = wave[-1]
                continue

        if not authorized:
            yield ("event", await _append_yield(ctx, TOOL_CALL, {
                "tool_call_id": call.id, "name": call.name, "arguments": call.arguments, **_epoch_fields(ctx),
            }))

        admission = admitted.pop(index, None) or await _admit_tool(ctx, hooks, call)
        tool_ctx, permission, decision = admission.context, admission.permission, admission.decision
        if authorized and (call.name in {"edit", "write"} or (call.name == "web_fetch" and permission == "write")):
            tool_ctx.metadata["approved_preimage"] = approved_preimage
        if delegation:
            tool_ctx.metadata["subagent_batch_seq"] = batch_seq
        if await _is_interrupted(ctx):
            yield ("status", "interrupted")
            return
        if decision.action == "deny":
            result = make_tool_result_data(
                tool_call_id=call.id, name=call.name,
                content=f"Denied: {decision.reason or 'policy denied execution'}",
                is_error=True,
            )
            [ev_res] = await append_results([(TOOL_RESULT, {**result, **_epoch_fields(ctx)})])
            yield ("event", ev_res)
            continue

        if fingerprint is not None:
            repeats = repeats + 1 if fingerprint == previous else 1
            previous = fingerprint
        if fingerprint is not None and repeats >= 3:
            result = make_tool_result_data(
                tool_call_id=call.id, name=call.name, is_error=True,
                content="Repeated identical tool call. Change the tool, arguments, or approach.",
            )
            entries = [(TOOL_RESULT, {
                **result, **_epoch_fields(ctx), "fingerprint": fingerprint, "error_kind": "doom_loop",
            })]
            if repeats > 3:
                entries.extend(
                    _not_executed(rest, ctx, "Not executed because the turn hit the doom-loop guard.")
                    for rest in calls[index + 1:]
                )
            for event in await append_results(entries):
                yield ("event", event)
            if repeats > 3:
                yield ("status", "doom_loop")
                return
            continue

        preview_error = None
        if admission.error is None and not authorized and call.name != "ask_user" and (
            decision.action == "ask" or call.name == "submit_plan"
        ):
            if fingerprint is None:
                [event] = await append_results([_not_executed(
                    call, ctx, "Invalid JSON arguments cannot be approved. Correct the arguments and retry.",
                )])
                yield ("event", event)
                continue
            get_preview = getattr(ctx.tools, "approval_preview", None)
            preview_error, preview = (
                await get_preview(call.name, call.arguments, tool_ctx) if get_preview else (None, {})
            )
            if await _is_interrupted(ctx):
                yield ("status", "interrupted")
                return
            if preview_error is None:
                if "preimage_exists" in preview:
                    preview["preview_digest"] = _mutation_preview_digest(fingerprint, preview)
                for event in await _suspend(ctx, binding, TOOL_APPROVAL, {
                    "tool_call_id": call.id,
                    "name": call.name,
                    "arguments": call.arguments,
                    "reason": decision.reason or "The submitted plan requires approval",
                    "permission": permission,
                    "effective_permission": permission,
                    **preview,
                }):
                    yield ("event", event)
                yield ("status", "awaiting_approval")
                return

        execution_ms = None
        if preview_error is not None or admission.error is not None:
            raw_output = preview_error or admission.error
        else:
            raw_output, execution_ms = await _timed_tool(ctx, call, tool_ctx)
        interrupted = raw_output is None or (ctx.interrupt is not None and ctx.interrupt.is_set())
        questions = tool_ctx.metadata.get("interaction_questions") if call.name == "ask_user" else None
        if questions and not interrupted and raw_output is not None and not raw_output.is_error:
            for event in await _suspend(ctx, binding, INTERACTION_QUESTION, {"questions": questions}):
                yield ("event", event)
            yield ("status", "awaiting_input")
            return
        if raw_output is None or (interrupted and not raw_output.is_error):
            output = ToolOutput(content="Tool execution interrupted.", is_error=True)
        else:
            output = await _post_tool(ctx, hooks, call, raw_output, binding)
        if parallel_read(call.name) and await _is_interrupted(ctx):
            yield ("status", "interrupted")
            return
        pending_switch = tool_ctx.metadata.get("pending_mode_switch") if call.name == "switch_mode" else None
        if output.is_error or interrupted:
            pending_switch = None
        switch_denied = tool_ctx.metadata.get("mode_switch_denied", False)
        if isinstance(pending_switch, dict):
            denial = await model_mode_switch_denial(
                ctx, pending_switch.get("from_mode"), pending_switch.get("to_mode"),
                pending_switch.get("prev_mode_epoch_id"),
            )
            if denial:
                output = ToolOutput(content=denial, is_error=True)
                pending_switch = None
                switch_denied = True
        result = _tool_result(ctx, call, output, fingerprint, execution_ms)
        author_rule = ctx.metadata.get("record_authored_rule")
        written_rule = tool_ctx.metadata.get("written_workspace_rule")
        if (authorized and approved_preimage is not None and not interrupted
            and not output.is_error and written_rule is not None and author_rule is not None):
            await author_rule(*written_rule)
        if switch_denied:
            result["error_kind"] = "mode_switch_denied"
        entries = [(TOOL_RESULT, result)]
        plan_submission = authorized and call.name == "submit_plan" and ctx.execution_mode == "plan"
        if plan_submission and not output.is_error:
            approval_data = {
                **_epoch_fields(ctx), **binding.to_dict(), "plan_phase": PLAN_EXECUTING,
                "plan": parse_arguments(call.arguments),
            }
            entries.extend([
                (PLAN_APPROVED, approval_data),
                (CONTEXT_INJECTED, _mode_injection(ctx, approval_data)),
            ])
        if plan_submission:
            entries.extend(
                _not_executed(rest, ctx, "Submit the plan separately. Start execution in a fresh step after review.")
                for rest in calls[index + 1:]
            )
        completion = tool_ctx.metadata.get("goal_completion") if call.name == "complete_goal" else None
        if completion is not None and not output.is_error:
            epoch = _epoch_fields(ctx)
            entries.append((GOAL_COMPLETION, {
                **epoch, **completion, "call_id": call.id, "report_status": "pending",
            }))
            entries.extend(
                _not_executed(rest, ctx, "Not executed because the goal has been completed.")
                for rest in calls[index + 1:]
            )
            entries.append((CONTEXT_INJECTED, {
                **epoch,
                **make_context_injected_data(
                    "goal", "completion_report",
                    "The runtime recorded the agent's completion submission. Write the final reply "
                    "in the user's language. Report checks and results supported by actual tool observations "
                    "and disclose any unchecked criteria. Reply with text only.",
                ),
            }))
        for event in await append_results(entries):
            yield ("event", event)

        if completion is not None and not output.is_error:
            yield ("status", "goal_completed")
            return

        if interrupted:
            yield ("event", await _append_step_end(ctx, step, stopped=True))
            yield ("status", "interrupted")
            return
        if plan_submission:
            yield ("status", "completed")
            return

        if budget_stop := await _tool_budget_stop(ctx, call, tool_ctx, output):
            status, reason, entries = budget_stop
            entries.extend(
                _not_executed(rest, ctx, f"Tool stopped. {reason}")
                for rest in calls[index + 1:]
            )
            for event in await append_results(entries):
                yield ("event", event)
            yield ("status", status)
            return

        if isinstance(pending_switch, dict):
            new_mode = str(pending_switch.get("to_mode") or "")
            if new_mode != ctx.execution_mode:
                previous_epoch = ctx.metadata["mode_epoch_id"]
                ctx.execution_mode = new_mode
                ctx.metadata["mode_epoch_id"] = uuid.uuid4().hex
                contract: GoalContract | None = None
                ctx.metadata.pop("goal_contract", None)
                if new_mode == "goal":
                    raw_gc = pending_switch.get("goal_contract")
                    contract = (
                        GoalContract.from_dict(raw_gc)
                        if isinstance(raw_gc, dict)
                        else GoalContract(objective=str(pending_switch.get("reason") or ""))
                    )
                    ctx.metadata["goal_contract"] = contract
                attach_mode_hooks(hooks, new_mode, goal_contract=contract)
                ctx.metadata["entered_standard_mode"] = new_mode == "standard"
                for event in await ctx.store.append_many(ctx.session_id, [
                    (MODE_CHANGED, {
                        **pending_switch, **_epoch_fields(ctx), "prev_mode_epoch_id": previous_epoch, "trigger": "agent",
                    }),
                    (CONTEXT_INJECTED, _mode_injection(ctx)),
                ]):
                    yield ("event", event)

        if output.stops_turn:
            ev_step_end = await _append_step_end(ctx, step, stopped=True)
            yield ("event", ev_step_end)
            yield ("status", "stops_turn")
            return

    yield ("status", "completed")


async def _goal_progress_payload(
    ctx: RuntimeContext, *, pending_step_end: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if ctx.execution_mode != "goal":
        return None
    raw_contract = ctx.metadata.get("goal_contract")
    if isinstance(raw_contract, GoalContract):
        contract = raw_contract
    elif isinstance(raw_contract, dict):
        contract = GoalContract.from_dict(raw_contract)
    else:
        contract = GoalContract(objective="", max_steps=ctx.max_steps)
    log = await read_context(ctx.store, ctx.session_id, truncate=False)
    if pending_step_end is not None:
        last = log[-1]
        log.append(SessionEvent(seq=last.seq + 1, type=STEP_END, time_ms=last.time_ms, data=pending_step_end))
    progress = compute_goal_progress(log, contract, ctx.metadata.get("mode_epoch_id"))
    payload = progress.to_dict()
    ctx.metadata["goal_progress"] = payload
    return payload


async def _append_step_end(
    ctx: RuntimeContext, step: int, *, stopped: bool, failed_batch: bool | None = False,
) -> SessionEvent:
    data: dict[str, Any] = {
        "step": step, "stopped": stopped, **_epoch_fields(ctx),
    }
    if failed_batch is not None:
        data["failed_batch"] = failed_batch
    gp = await _goal_progress_payload(ctx, pending_step_end=dict(data))
    if gp is not None:
        data["goal_progress"] = gp
    return await _append_yield(ctx, STEP_END, data)


async def _append_turn_end(
    ctx: RuntimeContext, turn_id: str, *, stop_reason: str, outcome: str = "completed",
    result: LLMResult | None = None,
) -> SessionEvent:
    data: dict[str, Any] = {
        **_epoch_fields(ctx), "turn_id": turn_id, "stop_reason": stop_reason, "outcome": outcome,
    }
    if result is not None:
        data.update(finish_reason=result.finish_reason, truncated=result.truncated)
    gp = await _goal_progress_payload(ctx)
    if gp is not None:
        data["goal_progress"] = gp
    return await _append_yield(ctx, TURN_END, data)


class _LLMRetryInterrupted(Exception):
    def __init__(self, phase: str = "retry") -> None:
        self.phase = phase


async def _read_model_stream(
    ctx: RuntimeContext, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
) -> AsyncIterator[LLMDelta]:
    stream = aiter(ctx.model.stream(messages, tools=tools, overrides=ctx.model_overrides or None))
    try:
        while True:
            if ctx.interrupt is not None and ctx.interrupt.is_set():
                raise OperationInterrupted
            try:
                delta = await (anext(stream) if ctx.interrupt is None else ctx.interrupt.race(anext(stream)))
            except StopAsyncIteration:
                return
            yield delta
    finally:
        close = getattr(stream, "aclose", None)
        if close is not None:
            await close()


async def _stream_with_retry(
    ctx: RuntimeContext, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
    *, turn_id: str, request_seq: int,
) -> AsyncIterator[LLMDelta | SessionEvent]:
    async def record_failure(error: LLMError) -> SessionEvent:
        events = await ctx.persist_llm_events([(LLM_USAGE, make_failed_llm_usage_data(
            error, model_id=ctx.model.model_id, turn_id=turn_id, purpose=ctx.usage_purpose,
            mode_epoch_id=ctx.metadata.get("mode_epoch_id"), request_seq=request_seq,
        ))])
        return events[0]

    for attempt in range(_MAX_LLM_RETRIES + 1):
        semantic_started = False
        finished = False
        interrupted = False
        async with ctx.admit_llm_call(messages, tools):
            if ctx.interrupt is not None and ctx.interrupt.is_set():
                raise _LLMRetryInterrupted("stream")
            try:
                async with aclosing(_read_model_stream(ctx, messages, tools or None)) as stream:
                    async for delta in stream:
                        semantic_started |= bool(
                            delta.content_delta or delta.reasoning_delta or delta.tool_delta
                        )
                        if delta.result is not None:
                            result = delta.result
                            if result.truncated and not result.content.strip() and not result.tool_calls:
                                raise LLMError(
                                    "Model exhausted the output budget without content or tool calls.",
                                    kind="length_exhausted", usage=result.usage,
                                )
                            validate_tool_call_ids(
                                (call.id for call in result.tool_calls), usage=result.usage,
                            )
                            finished = True
                        yield delta
                        if finished:
                            return
                raise LLMError(
                    "Model stream ended without final LLMResult",
                    kind="incomplete_stream",
                    semantic_output_started=semantic_started,
                )
            except OperationInterrupted:
                interrupted = True
                error = LLMError("Model request interrupted", kind="interrupted")
            except (GeneratorExit, asyncio.CancelledError):
                if not finished:
                    await record_failure(LLMError("Model request interrupted", kind="interrupted"))
                raise
            except (LLMError, httpx.TransportError, ConnectionError) as exc:
                error = exc if isinstance(exc, LLMError) else transport_error(exc, started=semantic_started)
            error.semantic_output_started |= semantic_started
            failure = await record_failure(error)

        yield failure
        if interrupted or (ctx.interrupt is not None and ctx.interrupt.is_set()):
            raise _LLMRetryInterrupted("stream")
        retryable = error.kind != "context_overflow" and (
            error.status_code in RETRYABLE_STATUS_CODES or error.kind in ("rate_limit", "transient")
        )
        if error.semantic_output_started or not retryable or attempt == _MAX_LLM_RETRIES:
            raise error

        retry_after_ms = error.retry_after_ms or 0
        if retry_after_ms > ctx.max_retry_after_s * 1000:
            raise LLMError(
                f"Upstream Retry-After of {retry_after_ms} ms exceeds the local "
                f"{ctx.max_retry_after_s:g}s retry wait limit",
                status_code=error.status_code, kind=error.kind, retry_after_ms=retry_after_ms,
            ) from error
        jitter = random.uniform(0, min(4.0, 0.5 * 2**attempt))
        delay = max(jitter, retry_after_ms / 1000)
        if ctx.interrupt is None:
            await asyncio.sleep(delay)
            continue
        try:
            await asyncio.wait_for(ctx.interrupt.wait(), timeout=delay)
        except TimeoutError:
            if not await _is_interrupted(ctx):
                continue
        raise _LLMRetryInterrupted from None


def _configure_mode(ctx: RuntimeContext, hooks: HookBus) -> GoalContract | None:
    contract = None
    if ctx.execution_mode == "goal":
        raw = ctx.metadata.get("goal_contract")
        if isinstance(raw, dict):
            contract = GoalContract.from_dict(raw)
        elif isinstance(raw, GoalContract):
            contract = raw
        elif isinstance(hooks.mode_policy, GoalModePolicy):
            contract = hooks.mode_policy.contract
        else:
            contract = GoalContract(objective="")
        ctx.metadata["goal_contract"] = contract
    else:
        ctx.metadata.pop("goal_contract", None)
    attach_mode_hooks(hooks, ctx.execution_mode, goal_contract=contract)
    return contract


async def _finish_goal_report(
    ctx: RuntimeContext, completion: dict[str, Any], *, step: int | None,
    report: LLMResult | None = None,
    stop_reason: str | None = None,
) -> list[SessionEvent]:
    text = report.content if report is not None else ""
    if report is not None and not report.truncated:
        text = text.strip()
    finish_reason = report.finish_reason if report is not None else "stop"
    if not text:
        text = f"Goal completion submitted: {completion['summary']}"
        from .verification import format_goal_evidence

        text += format_goal_evidence(completion["evidence"])
        status = "fallback"
        finish_reason = "stop"
    elif finish_reason == "stop":
        status = "reported"
    else:
        status = "truncated" if report.truncated else "incomplete"
    entries = [
        (ASSISTANT_MESSAGE, {
            "content": text, "tool_calls": [], "reasoning": "", "finish_reason": finish_reason,
            **_epoch_fields(ctx),
        }),
        (GOAL_COMPLETION, {**completion, "report_status": status}),
    ]
    progress = await _goal_progress_payload(ctx)
    if step is not None:
        entries.append((STEP_END, {
            "step": step, "stopped": True, "failed_batch": False,
            "goal_progress": progress, **_epoch_fields(ctx),
        }))
    end_data = {
        **_epoch_fields(ctx), "outcome": "completed", "stop_reason": "goal_completed",
        "goal_progress": progress,
    }
    if stop_reason is not None:
        end_data.update(
            stop_reason=stop_reason, outcome="interrupted" if stop_reason == "interrupted" else "blocked",
        )
    elif finish_reason != "stop":
        end_data.update(
            outcome="incomplete", stop_reason=finish_reason, finish_reason=finish_reason,
            truncated=report.truncated,
        )
    entries.append((TURN_END, end_data))
    return await ctx.store.append_many(ctx.session_id, entries)


async def _report_goal(
    ctx: RuntimeContext, turn_id: str, step: int,
) -> AsyncIterator[SessionEvent]:
    log = await read_context(ctx.store, ctx.session_id, truncate=False)
    completion = next(
        event.data for event in reversed(log)
        if event.type == GOAL_COMPLETION and event.data.get("turn_id") == turn_id
    )
    contract = ctx.metadata["goal_contract"]
    progress = compute_goal_progress(log, contract, completion["mode_epoch_id"])
    within_budget = (
        (ctx.max_steps is None or step < ctx.max_steps)
        and (contract.max_steps is None or progress.steps_used < contract.max_steps)
        and (contract.max_cost_usd is None or progress.cost_usd < contract.max_cost_usd)
    )
    report = None
    report_step = None
    stop_reason = None
    if within_budget and not await _is_interrupted(ctx):
        start = await _append_yield(ctx, STEP_START, {
            "step": step, "purpose": "goal_report", **_epoch_fields(ctx),
        })
        report_step = step
        yield start
        desired, injected = await _reconcile_managed(ctx, log)
        log.extend(injected)
        for event in injected:
            yield event
        messages = derive_messages(
            hydrate(log, desired, ctx.metadata.get("allowed_project_skills")),
            reasoning_replay_source=getattr(ctx.model, "reasoning_replay_source", None),
        )
        usage_params = dict(
            model_id=ctx.model.model_id, turn_id=turn_id, request_seq=start.seq,
            mode_epoch_id=ctx.metadata.get("mode_epoch_id"), purpose="goal_report",
        )

        async def request_report() -> tuple[LLMResult, bool]:
            attempted_tools = False
            async with aclosing(_read_model_stream(ctx, messages, None)) as stream:
                async for delta in stream:
                    attempted_tools |= bool(delta.tool_delta)
                    if delta.result is not None:
                        return delta.result, attempted_tools
            raise LLMError("Goal report ended without a final result", kind="incomplete_stream")

        try:
            async with ctx.admit_llm_call():
                if ctx.interrupt is not None and ctx.interrupt.is_set():
                    raise OperationInterrupted
                try:
                    result, attempted_tools = await request_report()
                except (OperationInterrupted, asyncio.CancelledError) as exc:
                    error = LLMError("Goal report interrupted", kind="interrupted")
                    events = await ctx.persist_llm_events([(LLM_USAGE, make_failed_llm_usage_data(
                        error, **usage_params,
                    ))])
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                    stop_reason = "interrupted"
                except Exception as exc:
                    error = exc if isinstance(exc, LLMError) else LLMError(str(exc))
                    events = await ctx.persist_llm_events([(LLM_USAGE, make_failed_llm_usage_data(
                        error, **usage_params,
                    ))])
                else:
                    events = await ctx.persist_llm_events([(LLM_USAGE, make_llm_usage_data(
                        result, **usage_params,
                    ))])
                    cost_limit = contract.max_cost_usd
                    within_cost = cost_limit is None or progress.cost_usd + result.usage.cost_usd < cost_limit
                    report_allowed = within_cost and not (
                        attempted_tools or result.tool_calls or result.finish_reason in ("tool_calls", "tool_use")
                    )
                    if report_allowed or result.truncated:
                        report = result
            for event in events:
                yield event
        except OperationInterrupted:
            stop_reason = "interrupted"
        except LLMQuotaExceeded as exc:
            stop_reason = exc.kind
            yield await _append_yield(ctx, AGENT_ERROR, {
                **_epoch_fields(ctx), "stage": "goal_report", "message": str(exc),
                "kind": exc.kind, "status_code": exc.status_code,
            })

    if stop_reason == "interrupted" or await _is_interrupted(ctx):
        stop_reason = "interrupted"
        report = None
        yield await _append_yield(ctx, AGENT_INTERRUPT, {
            **_epoch_fields(ctx), "where": "goal_report",
            "message": ctx.interrupt.reason if ctx.interrupt is not None else "interrupted",
        })
    for event in await _finish_goal_report(
        ctx, completion, step=report_step, report=report, stop_reason=stop_reason,
    ):
        yield event


async def _finish_batch(
    ctx: RuntimeContext, turn_id: str, step: int, status: str,
) -> AsyncIterator[SessionEvent]:
    if status == "interrupted":
        async for event in _emit_interrupted(ctx, turn_id, f"step_{step}_tools"):
            yield event
        return
    if status in _SUSPENSIONS:
        return
    if status == "stops_turn":
        yield await _append_turn_end(ctx, turn_id, stop_reason="tool_stop")
        return
    if status in ("doom_loop", "goal_completed", "goal_breaker", "quota_exceeded"):
        if status == "goal_breaker":
            yield await _append_yield(ctx, AGENT_ERROR, {
                "stage": "goal_breaker", "breaker": "max_cost_usd", "message": "Goal cost limit reached",
            })
        yield await _append_step_end(ctx, step, stopped=True)
        if status == "goal_completed":
            async for event in _report_goal(ctx, turn_id, step + 1):
                yield event
        else:
            yield await _append_turn_end(ctx, turn_id, stop_reason=status, outcome="blocked")
        return

    log = _turn_events(await read_context(ctx.store, ctx.session_id, truncate=False), turn_id)
    steps = [ev for ev in log if ev.type == STEP_START]
    results = [ev for ev in log if ev.type == TOOL_RESULT and ev.seq > steps[-1].seq]
    failed = bool(results) and all(ev.data.get("is_error") for ev in results)
    if failed and any(ev.data.get("error_kind") == "doom_loop" for ev in results):
        # Give the model a chance to act on the doom-loop warning.
        yield await _append_step_end(ctx, step, stopped=False, failed_batch=None)
        return
    async for event in _record_step_outcome(ctx, turn_id, step, log, failed=failed):
        yield event


async def _record_step_outcome(
    ctx: RuntimeContext, turn_id: str, step: int, log: list[SessionEvent], *, failed: bool,
) -> AsyncIterator[SessionEvent]:
    contract = ctx.metadata.get("goal_contract")
    limit = contract.max_consecutive_errors if isinstance(contract, GoalContract) else 3
    streak = 1 if failed else 0
    if failed:
        for ev in reversed(log):
            if ev.type == STEP_END and "failed_batch" in ev.data:
                if not ev.data["failed_batch"]:
                    break
                streak += 1
    tripped = streak >= limit
    yield await _append_step_end(ctx, step, stopped=tripped, failed_batch=failed)
    if tripped:
        if isinstance(contract, GoalContract):
            yield await _append_turn_end(ctx, turn_id, stop_reason="consecutive_errors", outcome="failed")
        else:
            async for event in _report_consecutive_errors(ctx, turn_id, step + 1):
                yield event


async def _report_consecutive_errors(
    ctx: RuntimeContext, turn_id: str, step: int,
) -> AsyncIterator[SessionEvent]:
    start = await _append_yield(ctx, STEP_START, {
        "step": step, "purpose": "error_report", **_epoch_fields(ctx),
    })
    yield start
    log = await read_context(ctx.store, ctx.session_id, retain_types=BUDGET_EVENT_TYPES)
    desired, injected = await _reconcile_managed(ctx, log)
    log.extend(injected)
    for event in injected:
        yield event
    log.append(SessionEvent(
        seq=log[-1].seq + 1, type=CONTEXT_INJECTED, time_ms=0,
        data=make_context_injected_data(
            "runtime", "consecutive_errors",
            "The turn reached its consecutive-error limit. Tools are unavailable for the rest of this turn. "
            "Reply in plain text in the user's language. Describe what was completed, the specific blockers, "
            "and practical alternatives. Base the report on observed results.",
        ),
    ))
    messages = derive_messages(
        hydrate(log, desired, ctx.metadata.get("allowed_project_skills")),
        reasoning_replay_source=getattr(ctx.model, "reasoning_replay_source", None),
    )
    usage_params = dict(
        model_id=ctx.model.model_id, turn_id=turn_id, request_seq=start.seq,
        mode_epoch_id=ctx.metadata.get("mode_epoch_id"), purpose="error_report",
    )
    fallback = "I stopped after repeated errors and could not produce a final report. Review the errors above before retrying."
    result = None
    try:
        if await _is_interrupted(ctx):
            raise OperationInterrupted
        async with ctx.admit_llm_call(messages, []):
            attempted_tools = False
            try:
                async with aclosing(_read_model_stream(ctx, messages, [])) as stream:
                    async for delta in stream:
                        attempted_tools |= bool(delta.tool_delta)
                        if delta.result is not None:
                            result = delta.result
                            break
                if result is None:
                    raise LLMError("Error report ended without a final result", kind="incomplete_stream")
            except (asyncio.CancelledError, OperationInterrupted):
                await ctx.persist_llm_events([(LLM_USAGE, make_failed_llm_usage_data(
                    LLMError("Error report interrupted", kind="interrupted"), **usage_params,
                ))])
                raise
            except (LLMError, httpx.TransportError, ConnectionError) as exc:
                error = exc if isinstance(exc, LLMError) else transport_error(exc, started=False)
                entries = [(LLM_USAGE, make_failed_llm_usage_data(error, **usage_params))]
            else:
                entries = [(LLM_USAGE, make_llm_usage_data(result, **usage_params))]
            text = fallback
            if result is not None and not (
                attempted_tools or result.tool_calls or result.finish_reason in ("tool_calls", "tool_use")
            ):
                text = result.content.strip() or fallback
            entries.append((ASSISTANT_MESSAGE, {
                "content": text, "tool_calls": [], "finish_reason": "stop", **_epoch_fields(ctx),
            }))
            events = await ctx.persist_llm_events(entries)
        for event in events:
            yield event
    except OperationInterrupted:
        yield await _append_step_end(ctx, step, stopped=True)
        async for event in _emit_interrupted(ctx, turn_id, "error_report"):
            yield event
        return
    except LLMQuotaExceeded as exc:
        yield await _append_yield(ctx, AGENT_ERROR, {
            "stage": "error_report", "message": str(exc), "kind": exc.kind, **_epoch_fields(ctx),
        })
        yield await _append_yield(ctx, ASSISTANT_MESSAGE, {
            "content": fallback, "tool_calls": [], "finish_reason": "stop", **_epoch_fields(ctx),
        })
    yield await _append_step_end(ctx, step, stopped=True)
    yield await _append_turn_end(ctx, turn_id, stop_reason="consecutive_errors", outcome="failed")


async def _run_steps(
    ctx: RuntimeContext,
    hooks: HookBus,
    turn_id: str,
    *,
    start_step: int = 0,
) -> AsyncIterator[SessionEvent]:
    for step in count(start_step):
        exhausted = ctx.max_steps is not None and step >= ctx.max_steps
        contract = ctx.metadata.get("goal_contract")
        if not exhausted and isinstance(contract, GoalContract) and contract.max_steps is not None:
            progress = await _goal_progress_payload(ctx)
            exhausted = progress is not None and progress["steps_used"] >= contract.max_steps
        if exhausted:
            yield await _append_yield(
                ctx, AGENT_ERROR, {"stage": "loop", "message": "Reached maximum step budget"},
            )
            yield await _append_turn_end(ctx, turn_id, stop_reason="max_steps", outcome="blocked")
            return
        if await _is_interrupted(ctx):
            async for ev in _emit_interrupted(ctx, turn_id, f"step_{step}_start"):
                yield ev
            return

        ev_step_start = await _append_yield(ctx, STEP_START, {"step": step, **_epoch_fields(ctx)})
        yield ev_step_start
        try:
            await hooks.emit_pre_step(ctx, step)
        except GoalCircuitBreakerTripped as exc:
            ev_err = await _append_yield(
                ctx,
                AGENT_ERROR,
                {
                    "stage": "goal_breaker",
                    "breaker": exc.breaker,
                    "message": str(exc),
                    "goal_progress": exc.progress.to_dict(),
                },
            )
            yield ev_err
            ev_step_end = await _append_step_end(ctx, step, stopped=True)
            yield ev_step_end
            ev_end = await _append_turn_end(
                ctx, turn_id,
                stop_reason="goal_breaker" if exc.breaker == "max_cost_usd" else exc.breaker,
                outcome="blocked" if exc.breaker == "max_cost_usd" else "failed",
            )
            yield ev_end
            return

        replay_source = getattr(ctx.model, "reasoning_replay_source", None)
        profile = getattr(ctx.model, "profile", None)
        tools_schema = ctx.tools.schemas() if getattr(profile, "supports_tools", True) else []
        if ctx.execution_mode == "plan" and not await active_plan_approval(ctx):
            tools_schema = [
                schema for schema in tools_schema
                if ctx.tools.get_permission(schema["function"]["name"]) not in ("write", "exec")
            ]
        log = await read_context(ctx.store, ctx.session_id, retain_types=BUDGET_EVENT_TYPES)
        snapshot = latest_snapshot(_filter_rolled_back(log))
        snapshot_data = {
            "system_prompt": (
                snapshot.data["system_prompt"] if snapshot is not None and snapshot.data.get("system_prompt_frozen")
                else ctx.effective_system_prompt()
            ),
            "system_prompt_frozen": True,
            "tools_hash": ctx.tools.tools_hash(),
            "effective_tools": tools_schema,
            "mode": ctx.execution_mode,
            "model_id": ctx.model.model_id,
            "context_window": ctx.model.context_window,
            "spotlight_version": 1,
        }
        if replay_source:
            snapshot_data["reasoning_replay_source"] = replay_source
        if "skills_catalogue" in ctx.metadata:
            snapshot_data["skills_catalogue"] = ctx.metadata["skills_catalogue"]
        if snapshot is None or snapshot.data != snapshot_data:
            log.append(await _append_yield(ctx, CONFIG_SNAPSHOT, snapshot_data))
            yield log[-1]

        budget = context_budget(ctx)
        managed: list[ManagedContext] = []

        async def refresh_injections(*, refresh_context: bool) -> list[SessionEvent]:
            nonlocal managed
            mode = await _ensure_mode_injection(ctx, log)
            events = [mode] if mode is not None else []
            if refresh_context:
                user = next((
                    ev for ev in reversed(_filter_rolled_back(log))
                    if ev.type == USER_MESSAGE and not ev.data.get("is_synthetic")
                ), None)
                if user is not None:
                    injections = await hooks.emit_context_refresh(ctx, str(user.data.get("content") or ""))
                    events.extend(await _append_injections(ctx, injections))
            log.extend(events)
            managed, injected = await _reconcile_managed(ctx, log)
            log.extend(injected)
            events.extend(injected)
            return events

        async def estimate(messages: list[dict[str, Any]]) -> int:
            return await estimate_context_prompt_tokens(
                ctx, projection_log(), messages, tools_schema, replay_source=replay_source,
            )

        def projection_log() -> list[SessionEvent]:
            return hydrate(log, managed, ctx.metadata.get("allowed_project_skills"))

        async def requests() -> AsyncIterator[LLMDelta | SessionEvent]:
            nonlocal log, request_seq
            for event in await refresh_injections(refresh_context=step == start_step and start_step > 0):
                yield event
            messages = derive_messages(projection_log(), reasoning_replay_source=replay_source)
            prompt_tokens = await estimate(messages)
            if ctx.llm_request_budget is None and ctx.runtime_mode == RuntimeMode.LIVE and (
                prompt_tokens > budget.hard
                or (ctx.metadata.get("auto_compact", True) and prompt_tokens >= budget.soft)
            ):
                comp = await compact_session(ctx, turn_id=turn_id, tools_schema=tools_schema)
                for event in comp.events:
                    log.append(event)
                    yield event
                if comp.compacted:
                    for event in await refresh_injections(refresh_context=comp.tier == "l2"):
                        yield event
                messages = derive_messages(projection_log(), reasoning_replay_source=replay_source)
                prompt_tokens = await estimate(messages)
                if comp.error is not None and prompt_tokens > budget.hard:
                    raise LLMError(
                        f"Context compaction failed: {comp.error}", kind="context_overflow"
                    ) from comp.error

            for attempt in range(2):
                if prompt_tokens > budget.hard and ctx.runtime_mode == RuntimeMode.LIVE:
                    raise LLMError(
                        f"Estimated prompt exceeds the hard input budget ({budget.hard} tokens)",
                        kind="context_overflow",
                    )
                if await _is_interrupted(ctx):
                    raise _LLMRetryInterrupted
                request_seq = log[-1].seq
                try:
                    async with aclosing(_stream_with_retry(
                        ctx, messages, tools_schema, turn_id=turn_id, request_seq=request_seq
                    )) as stream:
                        async for item in stream:
                            if isinstance(item, SessionEvent) and item.type == LLM_USAGE:
                                log.append(item)
                            yield item
                    return
                except LLMError as exc:
                    if exc.kind == "length_exhausted" and not attempt:
                        pending_c.clear()
                        pending_r.clear()
                        hint = SessionEvent(
                            seq=log[-1].seq + 1, type=CONTEXT_INJECTED, time_ms=0,
                            data=make_context_injected_data(
                                "runtime", "length_recovery",
                                "The previous attempt exhausted its output budget during reasoning. "
                                "Keep reasoning brief and immediately produce an actionable answer "
                                "or the next necessary tool call.",
                            ),
                        )
                        messages = derive_messages(
                            [*projection_log(), hint], reasoning_replay_source=replay_source,
                        )
                        prompt_tokens = await estimate(messages)
                        continue
                    if (
                        exc.kind != "context_overflow" or exc.semantic_output_started or attempt
                        or ctx.runtime_mode != RuntimeMode.LIVE or ctx.llm_request_budget is not None
                    ):
                        raise
                    original_size = request_size(messages, tools_schema)
                    log = await read_context(ctx.store, ctx.session_id, retain_types=BUDGET_EVENT_TYPES)
                    comp = await compact_session(
                        ctx, emergency=True, turn_id=turn_id, tools_schema=tools_schema
                    )
                    for event in comp.events:
                        log.append(event)
                        yield event
                    if comp.compacted:
                        for event in await refresh_injections(refresh_context=comp.tier == "l2"):
                            yield event
                    messages = derive_messages(projection_log(), reasoning_replay_source=replay_source)
                    prompt_tokens = await estimate(messages)
                    if request_size(messages, tools_schema) >= original_size:
                        detail = f": {comp.error}" if comp.error else ""
                        raise LLMError(
                            f"No smaller request available after context overflow{detail}",
                            kind="context_overflow", status_code=exc.status_code,
                        ) from exc

        request_seq = log[-1].seq
        pending_c: list[str] = []
        pending_r: list[str] = []
        last_flush = time.monotonic()
        committed: list[SessionEvent] = []

        async def _flush_chunks() -> list[SessionEvent]:
            nonlocal last_flush
            if not pending_c and not pending_r:
                return []
            c_str = "".join(pending_c)
            r_str = "".join(pending_r)
            pending_c.clear()
            pending_r.clear()
            last_flush = time.monotonic()
            return await ctx.store.append_many(
                ctx.session_id,
                [(ASSISTANT_CHUNK, {"delta": c_str, "reasoning_delta": r_str})],
            )

        async def persist_result(result: LLMResult) -> list[SessionEvent]:
            message_data = {
                **_epoch_fields(ctx),
                "content": result.content,
                "reasoning": result.reasoning,
                "tool_calls": [tc.to_openai_dict() for tc in result.tool_calls]
                if result.finish_reason in ("stop", "tool_calls", "tool_use") else [],
                "finish_reason": result.finish_reason,
            }
            if replay_source and result.reasoning:
                message_data["reasoning_content"] = result.reasoning
                message_data["reasoning_replay_source"] = replay_source
            usage_data = make_llm_usage_data(
                result, model_id=ctx.model.model_id, turn_id=turn_id,
                mode_epoch_id=ctx.metadata.get("mode_epoch_id"), request_seq=request_seq,
                purpose=ctx.usage_purpose,
            )
            entries = []
            if pending_c or pending_r:
                entries.append((ASSISTANT_CHUNK, {
                    "delta": "".join(pending_c), "reasoning_delta": "".join(pending_r),
                }))
            entries.extend([(ASSISTANT_MESSAGE, message_data), (LLM_USAGE, usage_data)])
            return await ctx.persist_llm_events(entries)

        try:
            async with aclosing(requests()) as stream:
                async for delta in stream:
                    if isinstance(delta, SessionEvent):
                        yield delta
                        continue
                    if delta.result is not None:
                        final_result = delta.result
                        # The stream still owns admission while the assistant/usage batch commits.
                        committed = await persist_result(final_result)
                        break

                    if delta.content_delta:
                        pending_c.append(delta.content_delta)
                    if delta.reasoning_delta:
                        pending_r.append(delta.reasoning_delta)

                    buffered_chars = sum(len(s) for s in pending_c) + sum(len(s) for s in pending_r)
                    if buffered_chars >= _CHUNK_CHAR_THRESHOLD or (
                        buffered_chars > 0 and (time.monotonic() - last_flush) >= _CHUNK_TIME_THRESHOLD_S
                    ):
                        for ev_chunk in await _flush_chunks():
                            yield ev_chunk

            if not committed:
                raise LLMError(
                    "Model stream ended without final LLMResult", kind="incomplete_stream"
                )
        except (_LLMRetryInterrupted, OperationInterrupted) as exc:
            for ev_chunk in await _flush_chunks():
                yield ev_chunk
            yield await _append_step_end(ctx, step, stopped=True)
            phase = exc.phase if isinstance(exc, _LLMRetryInterrupted) else "admission_or_compaction"
            async for ev in _emit_interrupted(ctx, turn_id, f"step_{step}_{phase}"):
                yield ev
            return
        except LLMError as exc:
            for ev_chunk in await _flush_chunks():
                yield ev_chunk
            ev_err = await _append_yield(
                ctx,
                AGENT_ERROR,
                {
                    "stage": "llm",
                    "message": str(exc),
                    "status_code": exc.status_code,
                    "kind": exc.kind,
                    "retry_after_ms": exc.retry_after_ms,
                    "semantic_output_started": exc.semantic_output_started,
                },
            )
            yield ev_err
            if not exc.semantic_output_started and exc.kind in (
                "incomplete_stream", "invalid_tool_call", "protocol_error",
            ):
                log = _turn_events(await read_context(ctx.store, ctx.session_id, truncate=False), turn_id)
                terminal = False
                async for event in _record_step_outcome(ctx, turn_id, step, log, failed=True):
                    terminal |= event.type == TURN_END
                    yield event
                if terminal:
                    return
                continue
            yield await _append_step_end(ctx, step, stopped=True)
            if isinstance(exc, LLMQuotaExceeded):
                yield await _append_turn_end(ctx, turn_id, stop_reason="quota_exceeded", outcome="blocked")
            elif exc.kind == "subagent_goal_budget":
                yield await _append_turn_end(ctx, turn_id, stop_reason="goal_breaker", outcome="blocked")
            else:
                yield await _append_turn_end(ctx, turn_id, stop_reason="error", outcome="failed")
            return

        for event in committed:
            yield event

        if await _is_interrupted(ctx):
            yield await _append_step_end(ctx, step, stopped=True)
            async for event in _emit_interrupted(ctx, turn_id, f"step_{step}_stream"):
                yield event
            return

        if final_result.finish_reason not in ("stop", "tool_calls", "tool_use"):
            yield await _append_step_end(ctx, step, stopped=True)
            yield await _append_turn_end(
                ctx, turn_id, stop_reason=final_result.finish_reason, result=final_result,
                outcome="incomplete" if final_result.truncated else "failed",
            )
            return

        if final_result.tool_calls:
            batch_status = "completed"
            async with aclosing(_execute_tool_calls(
                ctx, hooks, step, final_result.tool_calls, batch_seq=committed[-2].seq,
            )) as batch:
                async for kind, payload in batch:
                    if kind == "event":
                        yield payload
                    else:
                        batch_status = payload

            terminal = batch_status != "completed"
            async for event in _finish_batch(ctx, turn_id, step, batch_status):
                terminal |= event.type == TURN_END
                yield event
            if terminal:
                return
            continue

        # Model emitted no tool calls -> evaluate STOP_GUARD.
        stop_decision = await hooks.emit_stop_guard(ctx, step, final_result)
        if stop_decision.allow_stop and not stop_decision.stop_reason:
            from .verification import standard_verification_guard

            stop_decision = await standard_verification_guard(ctx, step)
        if stop_decision.stop_reason:
            reason = stop_decision.stop_reason
            if reason == "max_cost_usd":
                yield await _append_yield(ctx, AGENT_ERROR, {
                    "stage": "goal_breaker", "breaker": reason, "message": "Goal cost limit reached",
                })
                reason = "goal_breaker"
            yield await _append_step_end(ctx, step, stopped=True)
            yield await _append_turn_end(ctx, turn_id, stop_reason=reason, outcome="blocked")
            return
        if not stop_decision.allow_stop and stop_decision.synthetic_user_prompt:
            ev_step_end = await _append_step_end(ctx, step, stopped=False)
            yield ev_step_end
            if stop_decision.dedupe_key:
                yield await _append_yield(ctx, CONTEXT_INJECTED, {
                    **_epoch_fields(ctx),
                    **make_context_injected_data("runtime", stop_decision.dedupe_key, stop_decision.synthetic_user_prompt),
                    "dedupe_key": stop_decision.dedupe_key,
                })
                continue
            ev_syn = await _append_yield(
                ctx,
                USER_MESSAGE,
                {
                    **make_user_message_data(stop_decision.synthetic_user_prompt, is_synthetic=True),
                    **_epoch_fields(ctx),
                    "source": "goal_stop_guard" if ctx.execution_mode == "goal" else "stop_guard",
                },
            )
            yield ev_syn
            continue

        ev_step_end = await _append_step_end(ctx, step, stopped=True)
        yield ev_step_end
        ev_end = await _append_turn_end(ctx, turn_id, stop_reason="stop")
        yield ev_end
        return

@dataclass(slots=True)
class _TurnDeadlines:
    turn_id: str
    turn: float | None
    step: int | None = None
    step_deadline: float | None = None
    active_timer: asyncio.Timeout | None = None

    def deadline(self) -> tuple[float | None, str]:
        if self.step_deadline is not None and (self.turn is None or self.step_deadline < self.turn):
            return self.step_deadline, "step_timeout"
        return self.turn, "turn_timeout"

    def begin_step(self, step: int, timeout: float | None) -> None:
        self.step = step
        if timeout is not None:
            self.step_deadline = asyncio.get_running_loop().time() + timeout
            self.reschedule()

    def reschedule(self) -> None:
        if self.active_timer is not None:
            self.active_timer.reschedule(self.deadline()[0])


async def _with_deadlines(
    ctx: RuntimeContext, state: _TurnDeadlines, source: AsyncIterator[SessionEvent],
) -> AsyncIterator[SessionEvent]:
    loop = asyncio.get_running_loop()
    last_seq = -1
    async with aclosing(source):
        while True:
            deadline, _ = state.deadline()
            timer = asyncio.timeout_at(deadline)
            try:
                if deadline is not None and deadline <= loop.time():
                    break
                async with timer:
                    state.active_timer = timer
                    event = await anext(source)
            except StopAsyncIteration:
                return
            except TimeoutError:
                if not timer.expired():
                    raise
                break
            finally:
                state.active_timer = None
            if event.type == STEP_START:
                state.begin_step(int(event.data["step"]), ctx.step_timeout_s)
            elif event.type == STEP_END:
                state.step = state.step_deadline = None
            last_seq = event.seq
            yield event
            if event.type in (TOOL_APPROVAL, INTERACTION_QUESTION):
                # Drain the rest of the persisted suspension batch without a running deadline.
                async for committed in source:
                    yield committed
                return
            if event.type == TURN_END:
                return

    log = _turn_events(await read_context(ctx.store, ctx.session_id, truncate=False), state.turn_id)
    completion = next((event.data for event in reversed(log) if event.type == GOAL_COMPLETION), None)
    if completion is not None:
        for event in log:
            if event.seq > last_seq:
                yield event
        if completion["report_status"] == "pending":
            boundary = next((ev for ev in reversed(log) if ev.type in (STEP_START, STEP_END)), None)
            open_step = boundary.data["step"] if boundary and boundary.type == STEP_START else None
            for event in await _finish_goal_report(ctx, completion, step=open_step):
                yield event
        return

    _, timeout_kind = state.deadline()
    yield await _append_yield(
        ctx, AGENT_ERROR,
        {"stage": "loop", "kind": timeout_kind, "message": f"{timeout_kind.replace('_', ' ')} exceeded"},
    )
    if state.step is not None:
        yield await _append_step_end(ctx, state.step, stopped=True)
    yield await _append_turn_end(ctx, state.turn_id, stop_reason=timeout_kind, outcome="failed")


def _turn_deadlines(ctx: RuntimeContext) -> _TurnDeadlines:
    timeout = ctx.turn_timeout_s
    return _TurnDeadlines(
        uuid.uuid4().hex[:12], asyncio.get_running_loop().time() + timeout if timeout is not None else None,
    )


async def run_turn(
    ctx: RuntimeContext,
    user_text: str,
    *,
    attachments: list[dict[str, Any]] | None = None,
    is_synthetic: bool = False,
    mode_change: dict[str, Any] | None = None,
    started: list[SessionEvent] | None = None,
) -> AsyncIterator[SessionEvent]:
    """Run a complete ReAct turn, persisting every event before yielding it."""
    state = _turn_deadlines(ctx)
    if started is not None:
        state.turn_id = started[-1].data["turn_id"]
    source = _run_turn(
        ctx, state.turn_id, user_text, attachments=attachments,
        is_synthetic=is_synthetic, mode_change=mode_change, started=started,
    )
    async with aclosing(_with_deadlines(ctx, state, source)) as events:
        async for event in events:
            yield event


async def _run_turn(
    ctx: RuntimeContext, turn_id: str, user_text: str, *,
    attachments: list[dict[str, Any]] | None, is_synthetic: bool,
    mode_change: dict[str, Any] | None,
    started: list[SessionEvent] | None,
) -> AsyncIterator[SessionEvent]:
    hooks = ctx.hooks or make_default_hook_bus()
    if started is None:
        previous = mode_epoch_events(await read_context(ctx.store, ctx.session_id, truncate=False)) if mode_change else []
        started = await ctx.store.append_many(
            ctx.session_id,
            turn_start_entries(
                ctx, hooks, turn_id, user_text, attachments=attachments, is_synthetic=is_synthetic,
                mode_change=mode_change,
                previous_epoch_id=previous[0].data.get("mode_epoch_id") if previous else None,
            ),
        )
    else:
        start = started[-1].data
        ctx.metadata.update(turn_id=turn_id, mode_epoch_id=start["mode_epoch_id"])
        _configure_mode(ctx, hooks)
    ctx.metadata["entered_standard_mode"] = ctx.execution_mode == "standard" and any(
        event.type == MODE_CHANGED for event in started
    )
    for event in started:
        yield event

    for event in await _append_injections(ctx, await hooks.emit_pre_turn(ctx, user_text)):
        yield event

    async with aclosing(_run_steps(ctx, hooks, turn_id, start_step=0)) as events:
        async for ev in events:
            yield ev


def turn_start_entries(
    ctx: RuntimeContext, hooks: HookBus, turn_id: str, user_text: str, *,
    attachments: list[dict[str, Any]] | None,
    is_synthetic: bool = False,
    mode_change: dict[str, Any] | None = None,
    previous_epoch_id: str | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    contract = _configure_mode(ctx, hooks)
    ctx.metadata.update(turn_id=turn_id, mode_epoch_id=uuid.uuid4().hex)
    entries = []
    if mode_change is not None:
        entries.append((MODE_CHANGED, {
            **mode_change, **_epoch_fields(ctx), "prev_mode_epoch_id": previous_epoch_id,
        }))
    entries.append((
        USER_MESSAGE,
        {**make_user_message_data(user_text, attachments=attachments, is_synthetic=is_synthetic), **_epoch_fields(ctx)},
    ))

    limits = {
        "max_steps": min(
            (limit for limit in (ctx.max_steps, contract.max_steps if contract else None)
             if limit is not None),
            default=None,
        ),
        "max_cost_usd": contract.max_cost_usd if contract else None,
    }
    if limits["max_steps"] != ctx.max_steps:
        limits["turn_max_steps"] = ctx.max_steps
    from ..tools.approval import DEFAULT_APPROVAL_MODE

    turn_data = {
        **_epoch_fields(ctx), "mode": ctx.execution_mode, "limits": limits,
        "approval_mode": ctx.metadata.get("approval_mode", DEFAULT_APPROVAL_MODE),
    }
    if ctx.execution_mode == "plan":
        turn_data["plan_phase"] = PLAN_DRAFTING
    if contract is not None:
        turn_data["goal_contract"] = contract.to_dict()
    entries.append((TURN_START, turn_data))
    return entries


async def resume_turn(
    ctx: RuntimeContext,
    call_id: str,
    approved: bool,
    *,
    reason: str = "",
    interaction_seq: int | None = None,
    resolution: str | None = None,
    payload: dict[str, Any] | None = None,
) -> AsyncIterator[SessionEvent]:
    """Resume a turn suspended on ``tool/approval`` and seamlessly continue the step loop."""
    state = _turn_deadlines(ctx)
    source = _resume_turn(
        ctx, state, call_id, approved, reason=reason, interaction_seq=interaction_seq,
        resolution=resolution, payload=payload,
    )
    async with aclosing(_with_deadlines(ctx, state, source)) as events:
        async for event in events:
            yield event


def _restore_suspended_batch(
    log: list[SessionEvent], request: SessionEvent, batch: SessionEvent | None,
    step_start: SessionEvent | None, call_id: str, epoch: dict[str, Any],
) -> tuple[list[LLMToolCall], _CallBinding]:
    if batch is None or step_start is None or batch.seq <= step_start.seq:
        raise ValueError("The suspension has no enclosing assistant tool batch and step")
    if request.type == TOOL_APPROVAL and request.data.get("tool_call_id") != call_id:
        raise ValueError("The approval contains conflicting call IDs")
    for field, value in epoch.items():
        if field in request.data and request.data[field] != value:
            raise ValueError("The suspension belongs to a different turn or mode epoch")
    calls = []
    for index, raw in enumerate(batch.data.get("tool_calls") or []):
        if not isinstance(raw, dict):
            raise ValueError("The suspended batch contains an invalid tool call")
        fn = raw.get("function") if isinstance(raw.get("function"), dict) else raw
        calls.append(LLMToolCall(
            id=str(raw.get("id") or f"call_{index}"),
            name=str(fn.get("name") or ""),
            arguments=str(fn.get("arguments") or "{}"),
        ))
    validate_tool_call_ids(call.id for call in calls)
    index = next((i for i, call in enumerate(calls) if call.id == call_id), None)
    if index is None:
        raise ValueError("The suspended call ID is missing from its assistant batch")
    target = calls[index]
    digest = _tool_fingerprint(target)
    binding = _CallBinding(batch.seq, int(step_start.data["step"]), index, target.id, digest)
    if digest is None:
        raise ValueError("The suspended call has invalid JSON arguments")
    if any(field in request.data for field in ("batch_seq", "call_index", "call_digest")):
        if any(
            type(request.data.get(field)) is not type(value) or request.data.get(field) != value
            for field, value in binding.to_dict().items()
        ):
            raise ValueError("The suspension binding does not match its batch, slot or call digest")
    observed = [
        event for event in log if batch.seq < event.seq < request.seq
        and event.type == TOOL_CALL and event.data.get("tool_call_id") == call_id
    ]
    if len(observed) != 1:
        raise ValueError("The suspension needs exactly one recorded tool call in its assistant batch")
    records = [observed[0].data]
    if request.type == TOOL_APPROVAL:
        records.append(request.data)
    if any(
        not isinstance(data.get("name"), str) or not isinstance(data.get("arguments"), str)
        or _tool_fingerprint(LLMToolCall(call_id, data["name"], data["arguments"])) != digest
        for data in records
    ):
        raise ValueError("The suspended call name or arguments do not match its call digest")
    done = {
        event.data.get("tool_call_id") for event in log
        if batch.seq < event.seq < request.seq and event.type == TOOL_RESULT
    }
    if done != {call.id for call in calls[:index]}:
        raise ValueError("The suspended slot does not match the tool results already recorded for the batch")
    return calls, binding


def _ensure_pending(
    log: list[SessionEvent], request: SessionEvent, call_id: str, *,
    session_id: str, interaction_seq: int | None, resolution: str,
) -> None:
    suspension_id = request.data.get("suspension_id") or uuid.uuid5(
        uuid.NAMESPACE_URL, f"reverie:{session_id}:{request.seq}",
    ).hex
    if not any(event.seq == request.seq for event in log):
        raise ValueError(f"Suspension for tool call {call_id!r} is no longer active")
    for event in log:
        if event.seq <= request.seq:
            continue
        if event.type in (TURN_START, TURN_END, SESSION_FORKED, ASSISTANT_MESSAGE, MODE_CHANGED,
                          TOOL_APPROVAL, INTERACTION_QUESTION):
            raise ValueError(f"Suspension for tool call {call_id!r} is no longer active")
        if (
            (event.type == INTERACTION_CONSUMED and event.data.get("request_seq") == request.seq)
            or event.type == TOOL_RESULT
        ):
            raise ValueError(f"Tool call {call_id!r} has already been resolved")
        if event.type == INTERACTION_RESOLVED and (
            event.data.get("request_seq") == request.seq
            or event.data.get("suspension_id") == suspension_id
        ):
            if interaction_seq != request.seq or event.data.get("resolution") != resolution:
                raise ValueError(f"Suspension for tool call {call_id!r} has a different resolution")


async def _resume_turn(
    ctx: RuntimeContext, state: _TurnDeadlines, call_id: str, approved: bool, *, reason: str,
    interaction_seq: int | None, resolution: str | None, payload: dict[str, Any] | None,
) -> AsyncIterator[SessionEvent]:
    hooks = ctx.hooks or make_default_hook_bus()
    log = await read_context(ctx.store, ctx.session_id, truncate=False)
    active = _filter_rolled_back(log)

    approval_ev: SessionEvent | None = None
    for ev in reversed(active):
        if ev.type == SESSION_FORKED:
            break
        if interaction_seq is not None:
            matches = ev.seq == interaction_seq and ev.type in (TOOL_APPROVAL, INTERACTION_QUESTION)
        else:
            matches = ev.type == TOOL_APPROVAL and ev.data.get("tool_call_id") == call_id
        if matches and (ev.data.get("call_id") or ev.data.get("tool_call_id")) == call_id:
            if approval_ev is not None:
                raise ValueError(f"Tool call ID {call_id!r} was reused. Specify the suspension event sequence.")
            approval_ev = ev
            if interaction_seq is not None:
                break
    if approval_ev is None:
        raise ValueError(f"No pending tool/approval found for call_id={call_id!r}")

    expected_resolution = ("approved" if approved else "denied")
    if approval_ev.type == INTERACTION_QUESTION:
        expected_resolution = resolution or "skipped"
    _ensure_pending(
        active, approval_ev, call_id, session_id=ctx.session_id,
        interaction_seq=interaction_seq, resolution=expected_resolution,
    )

    # Locate enclosing turn_id, step index, and assistant/message batch.
    turn_id = state.turn_id
    step_start = batch = None
    mode_boundary = None
    for ev in reversed(active):
        if ev.seq > approval_ev.seq:
            continue
        if ev.type in (TURN_END, SESSION_FORKED):
            break
        if batch is None and ev.type == ASSISTANT_MESSAGE:
            batch = ev
        if step_start is None and ev.type == STEP_START:
            step_start = ev
        if mode_boundary is None and ev.type in (MODE_CHANGED, TURN_START):
            mode_boundary = ev
        if ev.type == TURN_START:
            turn_id = str(ev.data.get("turn_id") or turn_id)
            ctx.metadata.update(turn_id=turn_id, mode_epoch_id=mode_boundary.data.get("mode_epoch_id"))
            mode = mode_boundary.data.get("to_mode") or mode_boundary.data.get("mode")
            if mode:
                ctx.execution_mode = mode
            limits = ev.data.get("limits")
            if isinstance(limits, dict) and "max_steps" in limits:
                ctx.max_steps = limits.get("turn_max_steps", limits["max_steps"])
            raw_contract = mode_boundary.data.get("goal_contract")
            if isinstance(raw_contract, dict):
                ctx.metadata["goal_contract"] = raw_contract
            if ctx.turn_timeout_s is not None:
                requested_at = {
                    e.data.get("suspension_id"): e.time_ms
                    for e in active if ev.seq < e.seq <= approval_ev.seq
                    and e.type in (TOOL_APPROVAL, INTERACTION_QUESTION)
                    and e.data.get("suspension_id")
                }
                prior_wait_ms = sum(
                    max(0, e.time_ms - requested_at[e.data["suspension_id"]])
                    for e in active if ev.seq < e.seq < approval_ev.seq and e.type == INTERACTION_RESOLVED
                    and e.data.get("suspension_id") in requested_at
                )
                resumed_at = approval_ev.time_ms / 1000 if interaction_seq is not None else time.time()
                elapsed = max(0.0, resumed_at - (ev.time_ms + prior_wait_ms) / 1000)
                remaining = ctx.turn_timeout_s - elapsed
                state.turn = asyncio.get_running_loop().time() + remaining
                state.reschedule()
                if remaining <= 0:
                    state.turn_id = turn_id
                    await asyncio.sleep(0)  # Let the expired timer fire before running an approved tool.
            break
    state.turn_id = turn_id
    if mode_boundary is None or ctx.metadata.get("turn_id") != turn_id:
        raise ValueError(f"Suspension for tool call {call_id!r} has no enclosing turn")
    _configure_mode(ctx, hooks)
    ctx.metadata["entered_standard_mode"] = ctx.execution_mode == "standard" and any(
        event.type == MODE_CHANGED and event.data.get("mode_epoch_id") == ctx.metadata["mode_epoch_id"]
        for event in active
    )

    try:
        calls, binding = _restore_suspended_batch(
            active, approval_ev, batch, step_start, call_id, _epoch_fields(ctx),
        )
        approved_preimage = None
        preview = approval_ev.data
        if approved and approval_ev.type == TOOL_APPROVAL and "preview_digest" in preview:
            exists, digest = preview.get("preimage_exists"), preview.get("preimage_sha256")
            if (type(exists) is not bool
                or (exists and (not isinstance(digest, str) or len(digest) != 64
                                or any(ch not in "0123456789abcdef" for ch in digest)))
                or (not exists and digest is not None)
                or "preimage_sha256" not in preview
                or preview["preview_digest"] != _mutation_preview_digest(binding.call_digest, preview)):
                raise ValueError("The approved file preview does not match its recorded digest")
            approved_preimage = (exists, digest)
    except (LLMError, KeyError, TypeError, ValueError) as exc:
        yield await _append_yield(ctx, AGENT_ERROR, {
            **_epoch_fields(ctx), "stage": "resume", "kind": "invalid_suspension", "message": str(exc),
        })
        yield await _append_turn_end(ctx, turn_id, stop_reason="invalid_suspension", outcome="failed")
        return

    step = binding.step
    state.begin_step(step, ctx.step_timeout_s)
    lock = _resolution_locks.setdefault((id(ctx.store), ctx.session_id), asyncio.Lock())
    async with lock:
        latest = _filter_rolled_back(await read_context(ctx.store, ctx.session_id, truncate=False))
        _ensure_pending(
            latest, approval_ev, call_id, session_id=ctx.session_id,
            interaction_seq=interaction_seq, resolution=expected_resolution,
        )
        claimed = await _append_yield(ctx, INTERACTION_CONSUMED, {
            **_epoch_fields(ctx), **binding.to_dict(), "request_seq": approval_ev.seq,
            "resolution": expected_resolution,
        })
    yield claimed

    approval = binding if approved and approval_ev.type == TOOL_APPROVAL else None
    start_index = binding.call_index if approval is not None else binding.call_index + 1
    if approval_ev.type == INTERACTION_QUESTION:
        answered = resolution == "answered"
        result = make_tool_result_data(
            tool_call_id=call_id, name="ask_user",
            content=json.dumps(payload["answers"], ensure_ascii=False) if answered and payload else
            "The user skipped these questions.", is_error=not answered,
        )
        yield await _append_yield(ctx, TOOL_RESULT, {**result, **_epoch_fields(ctx)})
    elif not approved:
        target_call = calls[binding.call_index]
        result = make_tool_result_data(
            tool_call_id=call_id, name=target_call.name,
            content=f"User denied execution of '{target_call.name}': {reason or 'rejected'}",
            is_error=True,
        )
        yield await _append_yield(ctx, TOOL_RESULT, {**result, **_epoch_fields(ctx)})
        if target_call.name == "submit_plan":
            for event in await ctx.store.append_many(ctx.session_id, [
                _not_executed(rest, ctx, "The plan was declined. Revisit the scope before executing.")
                for rest in calls[start_index:]
            ]):
                yield event
            start_index = len(calls)

    batch_status = "completed"
    async with aclosing(_execute_tool_calls(
        ctx, hooks, step, calls, batch_seq=binding.batch_seq, start_index=start_index, approval=approval,
        approved_preimage=approved_preimage,
    )) as batch:
        async for kind, payload in batch:
            if kind == "event":
                yield payload
            else:
                batch_status = payload

    terminal = batch_status != "completed"
    async for event in _finish_batch(ctx, turn_id, step, batch_status):
        terminal |= event.type == TURN_END
        yield event
    if terminal:
        return

    async with aclosing(_run_steps(ctx, hooks, turn_id, start_step=step + 1)) as events:
        async for ev in events:
            yield ev
