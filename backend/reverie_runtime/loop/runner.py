"""Core ReAct async generator (run_turn / resume_turn) with Write-Ahead Yield invariant."""

from __future__ import annotations

import asyncio
import random
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import aclosing
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx

from ..context import RuntimeContext, RuntimeMode
from ..events import (
    AGENT_ERROR,
    AGENT_INTERRUPT,
    ASSISTANT_CHUNK,
    ASSISTANT_MESSAGE,
    CONFIG_SNAPSHOT,
    CONTEXT_INJECTED,
    LLM_USAGE,
    MODE_CHANGED,
    STEP_END,
    STEP_START,
    TOOL_APPROVAL,
    TOOL_CALL,
    TOOL_RESULT,
    TURN_END,
    TURN_START,
    USER_MESSAGE,
    SessionEvent,
    make_tool_result_data,
    make_user_message_data,
)
from ..llm._streaming import RETRYABLE_STATUS_CODES, transport_error
from ..llm.types import LLMDelta, LLMError, LLMResult, LLMToolCall
from ..protocols import ToolContext, ToolOutput
from ..session.compaction import compact_session
from ..session.projection import _filter_rolled_back, derive_messages
from .hooks import HookBus, make_default_hook_bus
from .modes import (
    GoalCircuitBreakerTripped,
    GoalContract,
    attach_mode_hooks,
    compute_goal_progress,
    render_mode_instructions,
)

_CHUNK_CHAR_THRESHOLD = 32
_CHUNK_TIME_THRESHOLD_S = 0.15
_MAX_LLM_RETRIES = 3
_PROMPTS_DIR = Path(__file__).resolve().parent.parent / "data" / "prompts"


@lru_cache(maxsize=1)
def load_default_system_prompt() -> str:
    return (_PROMPTS_DIR / "system.md").read_text(encoding="utf-8").strip()


async def _append_yield(
    ctx: RuntimeContext, ev_type: str, data: dict[str, Any]
) -> SessionEvent:
    """Write-Ahead Yield: persist to EventStore BEFORE handing event to caller."""
    return await ctx.store.append(ctx.session_id, ev_type, data)


def _needs_config_snapshot(log: list[SessionEvent], ctx: RuntimeContext) -> bool:
    active = _filter_rolled_back(log)
    latest: SessionEvent | None = None
    for ev in active:
        if ev.type == CONFIG_SNAPSHOT:
            latest = ev
    current_prompt = ctx.effective_system_prompt()
    current_hash = ctx.tools.tools_hash()
    if latest is None:
        return True
    return (
        latest.data.get("system_prompt") != current_prompt
        or latest.data.get("tools_hash") != current_hash
        or latest.data.get("mode") != ctx.execution_mode
    )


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
    ev_end = await _append_yield(
        ctx, TURN_END, {"turn_id": turn_id, "stop_reason": "interrupted"}
    )
    yield ev_end


async def _execute_tool_calls(
    ctx: RuntimeContext,
    hooks: HookBus,
    step: int,
    calls: list[LLMToolCall],
    *,
    skip_pre_execute_for: str | None = None,
) -> AsyncIterator[tuple[str, Any]]:
    """Execute a sequence of tool calls, yielding ('event', ev) or terminal ('status', state)."""
    for call in calls:
        if await _is_interrupted(ctx):
            yield ("status", "interrupted")
            return

        if call.id != skip_pre_execute_for:
            ev_call = await _append_yield(
                ctx,
                TOOL_CALL,
                {
                    "tool_call_id": call.id,
                    "name": call.name,
                    "arguments": call.arguments,
                },
            )
            yield ("event", ev_call)

            permission = ctx.tools.get_permission(call.name)
            decision = await hooks.emit_pre_execute(ctx, call, permission)
            if decision.action == "deny":
                ev_res = await _append_yield(
                    ctx,
                    TOOL_RESULT,
                    make_tool_result_data(
                        tool_call_id=call.id,
                        name=call.name,
                        content=f"Denied: {decision.reason or 'policy denied execution'}",
                        is_error=True,
                    ),
                )
                yield ("event", ev_res)
                continue

            if decision.action == "ask":
                ev_ask = await _append_yield(
                    ctx,
                    TOOL_APPROVAL,
                    {
                        "tool_call_id": call.id,
                        "name": call.name,
                        "arguments": call.arguments,
                        "reason": decision.reason,
                        "permission": permission,
                    },
                )
                yield ("event", ev_ask)
                ev_step_end = await _append_yield(
                    ctx, STEP_END, {"step": step, "stopped": True}
                )
                yield ("event", ev_step_end)
                yield ("status", "awaiting_approval")
                return

        tool_ctx = ToolContext(
            session_id=ctx.session_id,
            project_id=ctx.project_id,
            workspace_root=ctx.workspace_root,
            call_id=call.id,
            sandbox=ctx.sandbox,
            retriever=ctx.retriever,
            metadata={**ctx.metadata, "runtime_context": ctx},
        )
        raw_output = await ctx.tools.execute(call.name, call.arguments, tool_ctx)
        output: ToolOutput = await hooks.emit_post_tool(ctx, call, raw_output)
        ev_res = await _append_yield(
            ctx,
            TOOL_RESULT,
            make_tool_result_data(
                tool_call_id=call.id,
                name=call.name,
                content=output.content,
                is_error=output.is_error,
                artifacts=output.artifacts,
                stops_turn=output.stops_turn,
                ui_diff=output.ui_diff,
                citations=output.citations or None,
            ),
        )
        yield ("event", ev_res)

        pending_switch = ctx.metadata.pop("pending_mode_switch", None)
        if isinstance(pending_switch, dict):
            new_mode = str(pending_switch.get("to_mode") or "")
            if new_mode in ("plan", "goal") and new_mode != ctx.execution_mode:
                ctx.execution_mode = new_mode
                contract: GoalContract | None = None
                if new_mode == "goal":
                    raw_gc = pending_switch.get("goal_contract")
                    contract = (
                        GoalContract.from_dict(raw_gc)
                        if isinstance(raw_gc, dict)
                        else GoalContract(objective=str(pending_switch.get("reason") or ""))
                    )
                    ctx.metadata["goal_contract"] = contract
                attach_mode_hooks(hooks, new_mode, goal_contract=contract)
                ev_mode = await _append_yield(ctx, MODE_CHANGED, dict(pending_switch))
                yield ("event", ev_mode)
                # Append mode instructions at tail so the static system prefix remains cache-stable.
                instructions = render_mode_instructions(new_mode, goal_contract=contract)
                if instructions:
                    ev_inj = await _append_yield(
                        ctx,
                        CONTEXT_INJECTED,
                        {"source": "mode", "key": new_mode, "content": instructions},
                    )
                    yield ("event", ev_inj)

        if output.stops_turn:
            ev_step_end = await _append_step_end(ctx, step, stopped=True)
            yield ("event", ev_step_end)
            yield ("status", "stops_turn")
            return

    yield ("status", "completed")


async def _goal_progress_payload(ctx: RuntimeContext) -> dict[str, Any] | None:
    if ctx.execution_mode != "goal":
        return None
    raw_contract = ctx.metadata.get("goal_contract")
    if isinstance(raw_contract, GoalContract):
        contract = raw_contract
    elif isinstance(raw_contract, dict):
        contract = GoalContract.from_dict(raw_contract)
    else:
        contract = GoalContract(objective="", max_steps=ctx.max_steps)
    log = await ctx.store.read(ctx.session_id)
    progress = compute_goal_progress(log, contract)
    payload = progress.to_dict()
    ctx.metadata["goal_progress"] = payload
    return payload


async def _append_step_end(ctx: RuntimeContext, step: int, *, stopped: bool) -> SessionEvent:
    data: dict[str, Any] = {"step": step, "stopped": stopped}
    gp = await _goal_progress_payload(ctx)
    if gp is not None:
        data["goal_progress"] = gp
    return await _append_yield(ctx, STEP_END, data)


async def _append_turn_end(
    ctx: RuntimeContext, turn_id: str, *, stop_reason: str
) -> SessionEvent:
    data: dict[str, Any] = {"turn_id": turn_id, "stop_reason": stop_reason}
    gp = await _goal_progress_payload(ctx)
    if gp is not None:
        data["goal_progress"] = gp
    return await _append_yield(ctx, TURN_END, data)


class _LLMRetryInterrupted(Exception):
    pass


async def _stream_with_retry(
    ctx: RuntimeContext, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
) -> AsyncIterator[LLMDelta]:
    for attempt in range(_MAX_LLM_RETRIES + 1):
        semantic_started = False
        try:
            stream = ctx.model.stream(
                messages, tools=tools or None, overrides=ctx.model_overrides or None
            )
            try:
                async for delta in stream:
                    semantic_started |= bool(
                        delta.content_delta or delta.reasoning_delta or delta.tool_delta
                    )
                    yield delta
                    if delta.result is not None:
                        return
                raise LLMError(
                    "Model stream ended without final LLMResult",
                    kind="incomplete_stream",
                    semantic_output_started=semantic_started,
                )
            finally:
                close = getattr(stream, "aclose", None)
                if close is not None:
                    await close()
        except (LLMError, httpx.TransportError, ConnectionError) as exc:
            error = (
                exc if isinstance(exc, LLMError) else transport_error(exc, started=semantic_started)
            )
            error.semantic_output_started |= semantic_started
            retryable = (
                error.status_code in RETRYABLE_STATUS_CODES
                or error.kind in ("rate_limit", "transient")
            )
            if error.semantic_output_started or not retryable or attempt == _MAX_LLM_RETRIES:
                if error is exc:
                    raise
                raise error from exc

            jitter = random.uniform(0, min(4.0, 0.5 * 2**attempt))
            retry_after = min(15000, max(0, error.retry_after_ms or 0)) / 1000
            delay = max(jitter, retry_after)
            if ctx.interrupt is None:
                await asyncio.sleep(delay)
                continue
            try:
                await asyncio.wait_for(ctx.interrupt.wait(), timeout=delay)
            except TimeoutError:
                if not await _is_interrupted(ctx):
                    continue
            raise _LLMRetryInterrupted from None


async def _run_steps(
    ctx: RuntimeContext,
    hooks: HookBus,
    turn_id: str,
    *,
    start_step: int = 0,
) -> AsyncIterator[SessionEvent]:
    for step in range(start_step, ctx.max_steps):
        if await _is_interrupted(ctx):
            async for ev in _emit_interrupted(ctx, turn_id, f"step_{step}_start"):
                yield ev
            return

        # Passive cache-aware compaction when live prompt_tokens exceed threshold (disabled in DETERMINISTIC).
        if ctx.runtime_mode == RuntimeMode.LIVE and ctx.metadata.get("auto_compact", True):
            comp = await compact_session(ctx)
            if comp.compacted and comp.event is not None:
                yield comp.event

        log = await ctx.store.read(ctx.session_id)

        if _needs_config_snapshot(log, ctx):
            snap = await _append_yield(
                ctx,
                CONFIG_SNAPSHOT,
                {
                    "system_prompt": ctx.effective_system_prompt(),
                    "tools_hash": ctx.tools.tools_hash(),
                    "mode": ctx.execution_mode,
                },
            )
            yield snap
            log.append(snap)

        ev_step_start = await _append_yield(ctx, STEP_START, {"step": step})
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
            ev_end = await _append_turn_end(ctx, turn_id, stop_reason="goal_breaker")
            yield ev_end
            return

        replay_source = getattr(ctx.model, "reasoning_replay_source", None)
        messages = derive_messages(log, reasoning_replay_source=replay_source)
        tools_schema = ctx.tools.schemas()

        pending_c: list[str] = []
        pending_r: list[str] = []
        last_flush = time.monotonic()
        final_result: LLMResult | None = None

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

        try:
            async with aclosing(_stream_with_retry(ctx, messages, tools_schema)) as stream:
                async for delta in stream:
                    if await _is_interrupted(ctx):
                        for ev_chunk in await _flush_chunks():
                            yield ev_chunk
                        async for ev in _emit_interrupted(ctx, turn_id, f"step_{step}_stream"):
                            yield ev
                        return

                    if delta.result is not None:
                        final_result = delta.result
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

            for ev_chunk in await _flush_chunks():
                yield ev_chunk
            if final_result is None:
                raise LLMError(
                    "Model stream ended without final LLMResult", kind="incomplete_stream"
                )
        except _LLMRetryInterrupted:
            yield await _append_step_end(ctx, step, stopped=True)
            async for ev in _emit_interrupted(ctx, turn_id, f"step_{step}_retry"):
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
                    "semantic_output_started": exc.semantic_output_started,
                },
            )
            yield ev_err
            ev_step_end = await _append_yield(ctx, STEP_END, {"step": step, "stopped": True})
            yield ev_step_end
            ev_end = await _append_yield(
                ctx, TURN_END, {"turn_id": turn_id, "stop_reason": "error"}
            )
            yield ev_end
            return

        ev_msg = await _append_yield(
            ctx,
            ASSISTANT_MESSAGE,
            {
                "content": final_result.content,
                "reasoning": final_result.reasoning,
                **(
                    {
                        "reasoning_content": final_result.reasoning,
                        "reasoning_replay_source": replay_source,
                    }
                    if replay_source and final_result.reasoning
                    else {}
                ),
                "tool_calls": [tc.to_openai_dict() for tc in final_result.tool_calls],
                "finish_reason": final_result.finish_reason,
            },
        )
        yield ev_msg

        usage = final_result.usage
        ev_usage = await _append_yield(
            ctx,
            LLM_USAGE,
            {
                "model": final_result.model or ctx.model.model_id,
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "cached_tokens": usage.cached_tokens,
                "total_tokens": usage.total_tokens,
                "cost_usd": usage.cost_usd,
            },
        )
        yield ev_usage

        if final_result.tool_calls:
            batch_status = "completed"
            async for kind, payload in _execute_tool_calls(
                ctx, hooks, step, final_result.tool_calls
            ):
                if kind == "event":
                    yield payload
                else:
                    batch_status = payload

            if batch_status == "interrupted":
                async for ev in _emit_interrupted(ctx, turn_id, f"step_{step}_tools"):
                    yield ev
                return
            if batch_status == "awaiting_approval":
                # Suspend coroutine without emitting turn/end; resume_turn() will continue.
                return
            if batch_status == "stops_turn":
                ev_end = await _append_turn_end(ctx, turn_id, stop_reason="tool_stop")
                yield ev_end
                return

            ev_step_end = await _append_step_end(ctx, step, stopped=False)
            yield ev_step_end
            continue

        # Model emitted no tool calls -> evaluate STOP_GUARD.
        stop_decision = await hooks.emit_stop_guard(ctx, step, final_result)
        if not stop_decision.allow_stop and stop_decision.synthetic_user_prompt:
            ev_step_end = await _append_step_end(ctx, step, stopped=False)
            yield ev_step_end
            ev_syn = await _append_yield(
                ctx,
                USER_MESSAGE,
                make_user_message_data(stop_decision.synthetic_user_prompt, is_synthetic=True),
            )
            yield ev_syn
            continue

        ev_step_end = await _append_step_end(ctx, step, stopped=True)
        yield ev_step_end
        ev_end = await _append_turn_end(ctx, turn_id, stop_reason="stop")
        yield ev_end
        return

    # Exhausted max_steps budget.
    ev_err = await _append_yield(
        ctx,
        AGENT_ERROR,
        {"stage": "loop", "message": f"Reached maximum step budget ({ctx.max_steps})"},
    )
    yield ev_err
    ev_end = await _append_turn_end(ctx, turn_id, stop_reason="max_steps")
    yield ev_end


async def run_turn(
    ctx: RuntimeContext,
    user_text: str,
    *,
    attachments: list[dict[str, Any]] | None = None,
    is_synthetic: bool = False,
) -> AsyncIterator[SessionEvent]:
    """Run a complete ReAct turn, persisting every event before yielding it."""
    hooks = ctx.hooks or make_default_hook_bus()
    turn_id = uuid.uuid4().hex[:12]

    ev_user = await _append_yield(
        ctx,
        USER_MESSAGE,
        make_user_message_data(user_text, attachments=attachments, is_synthetic=is_synthetic),
    )
    yield ev_user

    ev_turn_start = await _append_yield(
        ctx, TURN_START, {"turn_id": turn_id, "mode": ctx.execution_mode}
    )
    yield ev_turn_start

    injections = await hooks.emit_pre_turn(ctx, user_text)
    for inj in injections:
        ev_inj = await _append_yield(
            ctx,
            CONTEXT_INJECTED,
            {
                "source": str(inj.get("source") or "context"),
                "key": str(inj.get("key") or ""),
                "content": str(inj.get("content") or ""),
            },
        )
        yield ev_inj

    async for ev in _run_steps(ctx, hooks, turn_id, start_step=0):
        yield ev


async def resume_turn(
    ctx: RuntimeContext,
    call_id: str,
    approved: bool,
    *,
    reason: str = "",
) -> AsyncIterator[SessionEvent]:
    """Resume a turn suspended on ``tool/approval`` and seamlessly continue the step loop."""
    hooks = ctx.hooks or make_default_hook_bus()
    log = await ctx.store.read(ctx.session_id)
    active = _filter_rolled_back(log)

    approval_ev: SessionEvent | None = None
    for ev in reversed(active):
        if ev.type == TOOL_APPROVAL and ev.data.get("tool_call_id") == call_id:
            approval_ev = ev
            break
    if approval_ev is None:
        raise ValueError(f"No pending tool/approval found for call_id={call_id!r}")

    # Verify call_id has not already been resolved.
    resolved_ids = {
        str(ev.data.get("tool_call_id"))
        for ev in active
        if ev.type == TOOL_RESULT and ev.seq > approval_ev.seq
    }
    if call_id in resolved_ids:
        raise ValueError(f"Tool call {call_id!r} has already been resolved")

    # Locate enclosing turn_id, step index, and assistant/message batch.
    turn_id = uuid.uuid4().hex[:12]
    step = 0
    batch_calls: list[LLMToolCall] = []
    for ev in reversed(active):
        if ev.seq > approval_ev.seq:
            continue
        if not batch_calls and ev.type == ASSISTANT_MESSAGE:
            for idx, raw in enumerate(ev.data.get("tool_calls") or []):
                fn = raw.get("function") if isinstance(raw.get("function"), dict) else raw
                batch_calls.append(
                    LLMToolCall(
                        id=str(raw.get("id") or f"call_{idx}"),
                        name=str(fn.get("name") or ""),
                        arguments=str(fn.get("arguments") or "{}"),
                    )
                )
        if ev.type == STEP_START and step == 0:
            step = int(ev.data.get("step") or 0)
        if ev.type == TURN_START:
            turn_id = str(ev.data.get("turn_id") or turn_id)
            break

    already_done = {
        str(ev.data.get("tool_call_id"))
        for ev in active
        if ev.type == TOOL_RESULT
    }
    pending_calls = [c for c in batch_calls if c.id not in already_done]
    target_call = next((c for c in pending_calls if c.id == call_id), None)
    if target_call is None:
        target_call = LLMToolCall(
            id=call_id,
            name=str(approval_ev.data.get("name") or ""),
            arguments=str(approval_ev.data.get("arguments") or "{}"),
        )
        remaining_calls: list[LLMToolCall] = []
    else:
        idx = pending_calls.index(target_call)
        remaining_calls = pending_calls[idx + 1 :]

    if approved:
        batch_status = "completed"
        async for kind, payload in _execute_tool_calls(
            ctx,
            hooks,
            step,
            [target_call, *remaining_calls],
            skip_pre_execute_for=call_id,
        ):
            if kind == "event":
                yield payload
            else:
                batch_status = payload
        if batch_status == "interrupted":
            async for ev in _emit_interrupted(ctx, turn_id, f"resume_step_{step}"):
                yield ev
            return
        if batch_status == "awaiting_approval":
            return
        if batch_status == "stops_turn":
            ev_end = await _append_yield(
                ctx, TURN_END, {"turn_id": turn_id, "stop_reason": "tool_stop"}
            )
            yield ev_end
            return
    else:
        ev_denied = await _append_yield(
            ctx,
            TOOL_RESULT,
            make_tool_result_data(
                tool_call_id=call_id,
                name=target_call.name,
                content=f"User denied execution of '{target_call.name}': {reason or 'rejected'}",
                is_error=True,
            ),
        )
        yield ev_denied
        if remaining_calls:
            batch_status = "completed"
            async for kind, payload in _execute_tool_calls(ctx, hooks, step, remaining_calls):
                if kind == "event":
                    yield payload
                else:
                    batch_status = payload
            if batch_status in ("awaiting_approval", "interrupted", "stops_turn"):
                if batch_status == "interrupted":
                    async for ev in _emit_interrupted(ctx, turn_id, f"resume_step_{step}"):
                        yield ev
                elif batch_status == "stops_turn":
                    ev_end = await _append_yield(
                        ctx, TURN_END, {"turn_id": turn_id, "stop_reason": "tool_stop"}
                    )
                    yield ev_end
                return

    ev_step_end = await _append_yield(ctx, STEP_END, {"step": step, "stopped": False})
    yield ev_step_end

    async for ev in _run_steps(ctx, hooks, turn_id, start_step=step + 1):
        yield ev
