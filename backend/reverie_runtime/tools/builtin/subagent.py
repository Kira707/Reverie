"""Nested subagent delegation with quadruple budget gates, StrictApprovalPolicy, and cascade interrupt."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import aclosing
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from math import fsum
from typing import Any

from ...context import RuntimeContext
from ...events import (
    AGENT_ERROR,
    AGENT_INTERRUPT,
    ASSISTANT_CHUNK,
    ASSISTANT_MESSAGE,
    LLM_USAGE,
    SESSION_FORKED,
    SESSION_START,
    STEP_START,
    SUBAGENT_END,
    SUBAGENT_START,
    TURN_END,
    TURN_ROLLED_BACK,
    TURN_START,
)
from ...loop.hooks import HookBus, make_l3_artifact_offload_hook
from ...loop.interrupt import InterruptController
from ...loop.runner import run_turn
from ...protocols import ToolContext, ToolOutput
from ...session.projection import _filter_rolled_back
from ..approval import StrictApprovalPolicy
from ..registry import ToolRegistry

ChildSessionCreator = Callable[[str, str], Awaitable[str]]


@dataclass(frozen=True, slots=True)
class SubagentBudget:
    """Quadruple hard gates preventing recursive explosions or runaway child agents."""

    max_depth: int = 1
    max_spawns_per_session: int = 4
    max_steps: int = 8
    timeout_s: float = 90.0


def _build_child_tools(parent_tools: Any) -> ToolRegistry:
    """Clone parent ToolRegistry excluding ``subagent`` so depth=1 children cannot recurse."""
    child_reg = ToolRegistry()
    if isinstance(parent_tools, ToolRegistry):
        for name in list(parent_tools._order):
            if name in ("subagent", "submit_plan", "complete_goal", "ask_user", "memory_propose", "memory_search"):
                continue
            child_reg.register(parent_tools._specs[name], parent_tools._handlers[name])
    return child_reg


async def tool_subagent(args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
    parent_rt: RuntimeContext | None = ctx.metadata.get("runtime_context")
    if parent_rt is None:
        return ToolOutput(
            content="Subagent delegation is unavailable: missing parent RuntimeContext.",
            is_error=True,
        )

    budget: SubagentBudget = ctx.metadata.get("subagent_budget") or SubagentBudget()
    current_depth = int(parent_rt.metadata.get("subagent_depth") or 0)
    if current_depth >= budget.max_depth:
        return ToolOutput(
            content=(
                f"Subagent depth gate exceeded: current_depth={current_depth} >= "
                f"max_depth={budget.max_depth}. Complete the task directly."
            ),
            is_error=True,
        )

    history = await parent_rt.store.read(
        parent_rt.session_id, include_types=(SESSION_FORKED, SUBAGENT_START, TURN_ROLLED_BACK),
    )
    inherited_until = max((ev.seq for ev in history if ev.type == SESSION_FORKED), default=-1)
    spawns_used = sum(
        ev.type == SUBAGENT_START
        and ev.seq > inherited_until
        and ev.data.get("parent_session_id") in (None, parent_rt.session_id)
        for ev in _filter_rolled_back(history)
    )
    if spawns_used >= budget.max_spawns_per_session:
        return ToolOutput(
            content=(
                f"Subagent spawn quota exhausted ({spawns_used}/{budget.max_spawns_per_session} "
                "spawns used in this session)."
            ),
            is_error=True,
        )

    agent_role = str(args["agent_role"]).strip()[:64] or "assistant"
    task_text = str(args["task"]).strip()
    if not task_text:
        raise ValueError("task must not be empty")
    req_steps = int(args.get("max_steps") or budget.max_steps)
    child_max_steps = max(1, min(budget.max_steps, req_steps))
    parent_scope = {key: parent_rt.metadata.get(key) for key in ("turn_id", "mode_epoch_id")}

    # Allow Web gateway to persist a real child Session row (parent_id + agent_role) in PostgreSQL.
    child_creator: ChildSessionCreator | None = parent_rt.metadata.get("child_session_creator")
    if child_creator is not None:
        child_session_id = await child_creator(agent_role, task_text[:120])
    else:
        child_session_id = str(uuid.uuid4())
        await parent_rt.store.append(
            child_session_id,
            SESSION_START,
            {
                "mode": "standard",
                "project_id": parent_rt.project_id,
                "parent_id": parent_rt.session_id,
                "agent_role": agent_role,
            },
        )

    await parent_rt.store.append(
        parent_rt.session_id,
        SUBAGENT_START,
        {
            "child_session_id": child_session_id,
            "agent": agent_role,
            "task": task_text[:500],
            "parent_session_id": parent_rt.session_id,
            **parent_scope,
            "call_id": ctx.call_id,
        },
    )

    child_interrupt = (
        parent_rt.interrupt.create_child()
        if parent_rt.interrupt is not None
        else InterruptController()
    )
    child_hooks = HookBus()
    child_hooks.on_pre_execute(StrictApprovalPolicy())
    child_hooks.on_post_tool(make_l3_artifact_offload_hook())

    child_system = (
        f"{parent_rt.system_prompt}\n\n"
        f"## Subagent Role: {agent_role}\n"
        "You are an isolated child agent delegated by a parent agent. "
        "Return a concise, evidence-grounded conclusion. Interactive human approvals are disabled."
    )
    child_ctx = RuntimeContext(
        session_id=child_session_id,
        project_id=parent_rt.project_id,
        workspace_root=parent_rt.workspace_root,
        store=parent_rt.metadata.get("child_event_store", parent_rt.store),
        model=parent_rt.model,
        tools=_build_child_tools(parent_rt.tools),
        system_prompt=child_system,
        execution_mode="standard",
        runtime_mode=parent_rt.runtime_mode,
        max_steps=child_max_steps,
        usage_purpose="subagent",
        model_overrides=dict(parent_rt.model_overrides),
        sandbox=parent_rt.sandbox,
        retriever=parent_rt.retriever,
        interrupt=child_interrupt,
        max_workspace_bytes=parent_rt.max_workspace_bytes,
        step_timeout_s=parent_rt.step_timeout_s,
        turn_timeout_s=parent_rt.turn_timeout_s,
        max_retry_after_s=parent_rt.max_retry_after_s,
        llm_call_admission=parent_rt.llm_call_admission,
        managed_context=parent_rt.managed_context,
        hooks=child_hooks,
        metadata={
            **{
                key: parent_rt.metadata[key]
                for key in (
                    "bocha_api_key", "tavily_api_key", "searxng_url",
                    "searxng_admin_url", "exa_api_key", "resolved_skills", "skills_dir", "project_skill_allowed",
                    "allowed_project_skills",
                )
                if key in parent_rt.metadata
            },
            "subagent_depth": current_depth + 1,
            "subagent_budget": budget,
            "auto_compact": False,
            "approval_mode": "confirm_mutations",
        },
    )

    final_answer = ""
    partial_answer = ""
    chunks: list[str] = []
    terminal = None
    errors: list[str] = []
    steps = 0
    cancelled = False

    async def _consume_child() -> None:
        nonlocal final_answer, partial_answer, terminal, steps
        async with aclosing(run_turn(child_ctx, task_text)) as events:
            async for ev in events:
                if ev.type == STEP_START:
                    steps += 1
                    chunks.clear()
                elif ev.type == ASSISTANT_CHUNK:
                    chunks.append(str(ev.data.get("delta") or ""))
                elif ev.type == ASSISTANT_MESSAGE:
                    content = str(ev.data.get("content") or "")
                    if content.strip():
                        partial_answer = content
                    final_answer = content.strip() if not ev.data.get("tool_calls") else ""
                    chunks.clear()
                elif ev.type == AGENT_ERROR:
                    errors.append(str(ev.data.get("message") or ev.data.get("kind") or "Child error"))
                elif ev.type == TURN_END:
                    terminal = ev.data

    status = "incomplete"
    stop_reason = "missing_terminal"
    truncated = False
    try:
        async with asyncio.timeout(budget.timeout_s):
            await _consume_child()
        if terminal is not None:
            stop_reason = str(terminal.get("stop_reason") or "missing_stop_reason")
            status = str(terminal.get("outcome") or "incomplete")
            finish_reason = terminal.get("finish_reason")
            truncated = bool(terminal.get("truncated")) or (
                finish_reason in ("length", "max_tokens") or stop_reason in ("length", "max_tokens")
            )
            if truncated:
                status = "truncated"
                if finish_reason in ("length", "max_tokens"):
                    stop_reason = finish_reason
            elif stop_reason in ("step_timeout", "turn_timeout"):
                status = "timed_out"
            elif stop_reason in ("max_steps", "goal_breaker", "max_cost_usd", "quota_exceeded"):
                status = "budget_exhausted"
            elif status == "completed":
                if stop_reason not in ("stop", "goal_completed", "tool_stop"):
                    status = "failed"
                elif not final_answer:
                    status, stop_reason = "failed", "empty_reply"
    except TimeoutError:
        status, stop_reason = "timed_out", "subagent_timeout"
        child_interrupt.trigger(stop_reason)
    except asyncio.CancelledError:
        status, stop_reason = "interrupted", "interrupted"
        child_interrupt.trigger(stop_reason)
        cancelled = parent_rt.interrupt is None or not parent_rt.interrupt.is_set()
    except Exception as exc:
        status, stop_reason = "failed", "error"
        errors.append(str(exc))

    # A deadline can stop the iterator before it yields a committed boundary.
    child_log = await child_ctx.store.read(child_session_id, include_types=(TURN_START, TURN_END, LLM_USAGE))
    child_turn_id = child_ctx.metadata.get("turn_id")
    if (
        terminal is None and child_turn_id
        and any(ev.type == TURN_START and ev.data.get("turn_id") == child_turn_id for ev in child_log)
        and not any(ev.type == TURN_END and ev.data.get("turn_id") == child_turn_id for ev in child_log)
    ):
        interrupted = status == "interrupted"
        scope = {"turn_id": child_turn_id, "mode_epoch_id": child_ctx.metadata.get("mode_epoch_id")}
        await child_ctx.store.append_many(child_session_id, [
            (AGENT_INTERRUPT if interrupted else AGENT_ERROR, {
                **scope, "stage": "subagent", "kind": stop_reason, "reason": stop_reason,
                "message": errors[-1] if errors else "Subagent stopped before completing its turn",
            }),
            (TURN_END, {
                **scope, "outcome": "interrupted" if interrupted else "failed", "stop_reason": stop_reason,
            }),
        ])

    # The persisted ledger includes billed requests whose usage events were never yielded.
    child_usage = {
        ev.data.get("usage_id") or ev.seq: ev.data
        for ev in child_log
        if ev.type == LLM_USAGE
    }
    usage_summary = {
        field: sum(data.get(field) or 0 for data in child_usage.values())
        for field in ("prompt_tokens", "completion_tokens", "cached_tokens", "total_tokens")
    }
    usage_summary.update(
        parent_scope, usage_id=f"subagent:{child_session_id}",
        cost_usd=fsum(data.get("cost_usd") or 0 for data in child_usage.values()),
    )
    await parent_rt.store.append(
        parent_rt.session_id,
        SUBAGENT_END,
        {
            "child_session_id": child_session_id,
            "agent": agent_role,
            "steps": steps,
            "timed_out": status == "timed_out",
            "truncated": truncated,
            "status": status,
            "stop_reason": stop_reason,
            "usage": usage_summary,
            **parent_scope,
        },
    )

    if cancelled:
        raise asyncio.CancelledError
    if stop_reason == "quota_exceeded":
        ctx.metadata["llm_quota_error"] = errors[-1]
    if status != "completed":
        detail = f"\nChild error: {errors[-1]}" if errors else ""
        partial = "".join(chunks).strip() or partial_answer or "(none)"
        return ToolOutput(
            content=(
                f"[Subagent '{agent_role}' {status} ({stop_reason}) | "
                f"child_session_id={child_session_id} | steps={steps}]{detail}\n"
                f"Partial output: {partial}"
            ),
            is_error=True,
        )

    summary_text = (
        f"[Subagent '{agent_role}' completed | child_session_id={child_session_id} | "
        f"steps={steps} | tokens={usage_summary['total_tokens']} | "
        f"cost=${usage_summary['cost_usd']:.4f}]\n\n"
        f"{final_answer}"
    )
    return ToolOutput(content=summary_text)


HANDLERS = {
    "subagent": tool_subagent,
}
