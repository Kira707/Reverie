"""Core ReAct async generator (run_turn / resume_turn) with Write-Ahead Yield invariant."""

from __future__ import annotations

import asyncio
import random
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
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
    make_context_injected_data,
    make_failed_llm_usage_data,
    make_llm_usage_data,
    make_tool_result_data,
    make_user_message_data,
)
from ..llm._streaming import RETRYABLE_STATUS_CODES, transport_error
from ..llm.types import LLMDelta, LLMError, LLMResult, LLMToolCall
from ..protocols import ToolContext, ToolOutput
from ..session.compaction import compact_session, context_budget, estimate_prompt_tokens, request_size
from ..session.projection import _filter_rolled_back, derive_messages, latest_snapshot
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


async def _append_injections(ctx: RuntimeContext, injections: list[dict[str, Any]]) -> list[SessionEvent]:
    entries = []
    for injection in injections:
        data = make_context_injected_data(
            str(injection.get("source") or "context"),
            str(injection.get("key") or ""),
            str(injection.get("content") or ""),
            revoked=bool(injection.get("revoked")),
        )
        entries.append((CONTEXT_INJECTED, data))
    return await ctx.store.append_many(ctx.session_id, entries) if entries else []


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
            return None
        return execution.result()
    finally:
        for task in (execution, stop):
            if not task.done():
                task.cancel()
        await asyncio.gather(execution, stop, return_exceptions=True)


async def _execute_tool_calls(
    ctx: RuntimeContext,
    hooks: HookBus,
    step: int,
    calls: list[LLMToolCall],
    *,
    skip_pre_execute_for: str | None = None,
) -> AsyncIterator[tuple[str, Any]]:
    """Execute a sequence of tool calls, yielding ('event', ev) or terminal ('status', state)."""
    from ..tools.approval import effective_tool_permission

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

            permission = effective_tool_permission(ctx, call, ctx.tools.get_permission(call.name))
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
            interrupt=ctx.interrupt,
            max_workspace_bytes=ctx.max_workspace_bytes,
        )
        raw_output = await _invoke_tool(ctx, call, tool_ctx)
        interrupted = raw_output is None or (ctx.interrupt is not None and ctx.interrupt.is_set())
        if interrupted:
            output = ToolOutput(content="Tool execution interrupted.", is_error=True)
        else:
            output = await hooks.emit_post_tool(ctx, call, raw_output)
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

        if interrupted:
            yield ("event", await _append_step_end(ctx, step, stopped=True))
            yield ("status", "interrupted")
            return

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
                        make_context_injected_data("mode", new_mode, instructions),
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
    def __init__(self, phase: str = "retry") -> None:
        self.phase = phase


async def _stream_with_retry(
    ctx: RuntimeContext, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
    *, turn_id: str, request_seq: int,
) -> AsyncIterator[LLMDelta | SessionEvent]:
    async def record_failure(error: LLMError) -> SessionEvent:
        return await _append_yield(ctx, LLM_USAGE, make_failed_llm_usage_data(
            error, model_id=ctx.model.model_id, turn_id=turn_id, purpose=ctx.usage_purpose,
            mode_epoch_id=ctx.metadata.get("mode_epoch_id"), request_seq=request_seq,
        ))

    for attempt in range(_MAX_LLM_RETRIES + 1):
        semantic_started = False
        finished = False
        try:
            stream = ctx.model.stream(
                messages, tools=tools or None, overrides=ctx.model_overrides or None
            )
            try:
                async for delta in stream:
                    semantic_started |= bool(
                        delta.content_delta or delta.reasoning_delta or delta.tool_delta
                    )
                    finished = delta.result is not None
                    if not finished and await _is_interrupted(ctx):
                        finished = True
                        yield await record_failure(LLMError("Model request interrupted", kind="interrupted"))
                        raise _LLMRetryInterrupted("stream")
                    yield delta
                    if finished:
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
        except (GeneratorExit, asyncio.CancelledError):
            if not finished:
                await record_failure(LLMError("Model request interrupted", kind="interrupted"))
            raise
        except (LLMError, httpx.TransportError, ConnectionError) as exc:
            error = (
                exc if isinstance(exc, LLMError) else transport_error(exc, started=semantic_started)
            )
            error.semantic_output_started |= semantic_started
            yield await record_failure(error)
            retryable = error.kind != "context_overflow" and (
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
        profile = getattr(ctx.model, "profile", None)
        tools_schema = ctx.tools.schemas() if getattr(profile, "supports_tools", True) else []
        snapshot_data = {
            "system_prompt": ctx.effective_system_prompt(),
            "tools_hash": ctx.tools.tools_hash(),
            "effective_tools": tools_schema,
            "mode": ctx.execution_mode,
            "model_id": ctx.model.model_id,
            "context_window": ctx.model.context_window,
        }
        if replay_source:
            snapshot_data["reasoning_replay_source"] = replay_source
        if "skills_catalogue" in ctx.metadata:
            snapshot_data["skills_catalogue"] = ctx.metadata["skills_catalogue"]
        log = await ctx.store.read(ctx.session_id)
        snapshot = latest_snapshot(_filter_rolled_back(log))
        if snapshot is None or snapshot.data != snapshot_data:
            log.append(await _append_yield(ctx, CONFIG_SNAPSHOT, snapshot_data))
            yield log[-1]

        budget = context_budget(ctx)

        async def refresh_injections() -> list[SessionEvent]:
            user = next((
                ev for ev in reversed(_filter_rolled_back(log))
                if ev.type == USER_MESSAGE and not ev.data.get("is_synthetic")
            ), None)
            if user is None:
                return []
            injections = await hooks.emit_context_refresh(ctx, str(user.data.get("content") or ""))
            return await _append_injections(ctx, injections)

        def estimate(messages: list[dict[str, Any]]) -> int:
            return estimate_prompt_tokens(
                log, messages, tools_schema, model_id=ctx.model.model_id, replay_source=replay_source
            )

        async def requests() -> AsyncIterator[LLMDelta | SessionEvent]:
            nonlocal log, request_seq
            if step == start_step and start_step > 0:
                for event in await refresh_injections():
                    log.append(event)
                    yield event
            messages = derive_messages(log, reasoning_replay_source=replay_source)
            prompt_tokens = estimate(messages)
            if ctx.runtime_mode == RuntimeMode.LIVE and (
                prompt_tokens > budget.hard
                or (ctx.metadata.get("auto_compact", True) and prompt_tokens >= budget.soft)
            ):
                comp = await compact_session(ctx, turn_id=turn_id, tools_schema=tools_schema)
                for event in comp.events:
                    log.append(event)
                    yield event
                if comp.tier == "l2":
                    for event in await refresh_injections():
                        log.append(event)
                        yield event
                messages = derive_messages(log, reasoning_replay_source=replay_source)
                prompt_tokens = estimate(messages)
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
                            yield item
                    return
                except LLMError as exc:
                    if (
                        exc.kind != "context_overflow" or exc.semantic_output_started or attempt
                        or ctx.runtime_mode != RuntimeMode.LIVE
                    ):
                        raise
                    original_size = request_size(messages, tools_schema)
                    log = await ctx.store.read(ctx.session_id)
                    comp = await compact_session(
                        ctx, emergency=True, turn_id=turn_id, tools_schema=tools_schema
                    )
                    for event in comp.events:
                        log.append(event)
                        yield event
                    if comp.tier == "l2":
                        for event in await refresh_injections():
                            log.append(event)
                            yield event
                    messages = derive_messages(log, reasoning_replay_source=replay_source)
                    prompt_tokens = estimate(messages)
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
            async with aclosing(requests()) as stream:
                async for delta in stream:
                    if isinstance(delta, SessionEvent):
                        yield delta
                        continue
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

            if final_result is None:
                raise LLMError(
                    "Model stream ended without final LLMResult", kind="incomplete_stream"
                )
        except _LLMRetryInterrupted as exc:
            for ev_chunk in await _flush_chunks():
                yield ev_chunk
            yield await _append_step_end(ctx, step, stopped=True)
            async for ev in _emit_interrupted(ctx, turn_id, f"step_{step}_{exc.phase}"):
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

        message_data = {
            "content": final_result.content,
            "reasoning": final_result.reasoning,
            "tool_calls": [tc.to_openai_dict() for tc in final_result.tool_calls],
            "finish_reason": final_result.finish_reason,
        }
        if replay_source and final_result.reasoning:
            message_data["reasoning_content"] = final_result.reasoning
            message_data["reasoning_replay_source"] = replay_source
        usage_data = make_llm_usage_data(
            final_result, model_id=ctx.model.model_id, turn_id=turn_id,
            mode_epoch_id=ctx.metadata.get("mode_epoch_id"), request_seq=request_seq,
            purpose=ctx.usage_purpose,
        )
        entries = []
        if pending_c or pending_r:
            entries.append((ASSISTANT_CHUNK, {
                "delta": "".join(pending_c), "reasoning_delta": "".join(pending_r),
            }))
        entries.extend([(ASSISTANT_MESSAGE, message_data), (LLM_USAGE, usage_data)])
        for event in await ctx.store.append_many(ctx.session_id, entries):
            yield event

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
            yield event
            if event.type == TURN_END:
                return

    _, timeout_kind = state.deadline()
    yield await _append_yield(
        ctx, AGENT_ERROR,
        {"stage": "loop", "kind": timeout_kind, "message": f"{timeout_kind.replace('_', ' ')} exceeded"},
    )
    if state.step is not None:
        yield await _append_step_end(ctx, state.step, stopped=True)
    yield await _append_turn_end(ctx, state.turn_id, stop_reason=timeout_kind)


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
) -> AsyncIterator[SessionEvent]:
    """Run a complete ReAct turn, persisting every event before yielding it."""
    state = _turn_deadlines(ctx)
    source = _run_turn(ctx, state.turn_id, user_text, attachments=attachments, is_synthetic=is_synthetic)
    async with aclosing(_with_deadlines(ctx, state, source)) as events:
        async for event in events:
            yield event


async def _run_turn(
    ctx: RuntimeContext, turn_id: str, user_text: str, *,
    attachments: list[dict[str, Any]] | None, is_synthetic: bool,
) -> AsyncIterator[SessionEvent]:
    hooks = ctx.hooks or make_default_hook_bus()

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

    for event in await _append_injections(ctx, await hooks.emit_pre_turn(ctx, user_text)):
        yield event

    async with aclosing(_run_steps(ctx, hooks, turn_id, start_step=0)) as events:
        async for ev in events:
            yield ev


async def resume_turn(
    ctx: RuntimeContext,
    call_id: str,
    approved: bool,
    *,
    reason: str = "",
) -> AsyncIterator[SessionEvent]:
    """Resume a turn suspended on ``tool/approval`` and seamlessly continue the step loop."""
    state = _turn_deadlines(ctx)
    source = _resume_turn(ctx, state, call_id, approved, reason=reason)
    async with aclosing(_with_deadlines(ctx, state, source)) as events:
        async for event in events:
            yield event


async def _resume_turn(
    ctx: RuntimeContext, state: _TurnDeadlines, call_id: str, approved: bool, *, reason: str,
) -> AsyncIterator[SessionEvent]:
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
    turn_id = state.turn_id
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
            if ctx.turn_timeout_s is not None:
                elapsed = max(0.0, time.time() - ev.time_ms / 1000)
                remaining = ctx.turn_timeout_s - elapsed
                state.turn = asyncio.get_running_loop().time() + remaining
                state.reschedule()
                if remaining <= 0:
                    state.turn_id = turn_id
                    await asyncio.sleep(0)  # Let the expired timer fire before running an approved tool.
            break
    state.turn_id = turn_id
    state.begin_step(step, ctx.step_timeout_s)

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

    async with aclosing(_run_steps(ctx, hooks, turn_id, start_step=step + 1)) as events:
        async for ev in events:
            yield ev
