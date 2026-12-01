"""Nested subagent delegation with quadruple budget gates, StrictApprovalPolicy, and cascade interrupt."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from ...context import RuntimeContext
from ...events import (
    ASSISTANT_MESSAGE,
    LLM_USAGE,
    SESSION_START,
    STEP_START,
    SUBAGENT_END,
    SUBAGENT_START,
)
from ...loop.hooks import HookBus, make_l3_artifact_offload_hook
from ...loop.interrupt import InterruptController
from ...loop.runner import run_turn
from ...protocols import ToolContext, ToolOutput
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
            if name in ("subagent", "submit_plan", "complete_goal"):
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

    spawns_used = int(parent_rt.metadata.get("subagent_spawns_used") or 0)
    if spawns_used >= budget.max_spawns_per_session:
        return ToolOutput(
            content=(
                f"Subagent spawn quota exhausted ({spawns_used}/{budget.max_spawns_per_session} "
                "spawns used in this session)."
            ),
            is_error=True,
        )
    parent_rt.metadata["subagent_spawns_used"] = spawns_used + 1

    agent_role = str(args["agent_role"]).strip()[:64] or "assistant"
    task_text = str(args["task"]).strip()
    if not task_text:
        raise ValueError("task must not be empty")
    req_steps = int(args.get("max_steps") or budget.max_steps)
    child_max_steps = max(1, min(budget.max_steps, req_steps))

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
        store=parent_rt.store,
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
        hooks=child_hooks,
        metadata={
            "subagent_depth": current_depth + 1,
            "subagent_budget": budget,
            "auto_compact": False,
        },
    )

    final_answer = ""
    steps = 0
    prompt_t = completion_t = cached_t = total_t = 0
    cost_usd = 0.0
    timed_out = False

    async def _consume_child() -> None:
        nonlocal final_answer, steps, prompt_t, completion_t, cached_t, total_t, cost_usd
        async for ev in run_turn(child_ctx, task_text):
            if ev.type == STEP_START:
                steps += 1
            elif ev.type == ASSISTANT_MESSAGE:
                content = str(ev.data.get("content") or "").strip()
                if content:
                    final_answer = content
            elif ev.type == LLM_USAGE:
                pt = int(ev.data.get("prompt_tokens") or 0)
                ct = int(ev.data.get("completion_tokens") or 0)
                prompt_t += pt
                completion_t += ct
                cached_t += int(ev.data.get("cached_tokens") or 0)
                total_t += int(ev.data.get("total_tokens") or (pt + ct))
                cost_usd += float(ev.data.get("cost_usd") or 0.0)

    try:
        await asyncio.wait_for(_consume_child(), timeout=budget.timeout_s)
    except asyncio.TimeoutError:
        timed_out = True
        child_interrupt.trigger("subagent_timeout")

    usage_summary = {
        "prompt_tokens": prompt_t,
        "completion_tokens": completion_t,
        "cached_tokens": cached_t,
        "total_tokens": total_t,
        "cost_usd": round(cost_usd, 6),
    }
    await parent_rt.store.append(
        parent_rt.session_id,
        SUBAGENT_END,
        {
            "child_session_id": child_session_id,
            "agent": agent_role,
            "steps": steps,
            "timed_out": timed_out,
            "usage": usage_summary,
        },
    )

    if timed_out:
        return ToolOutput(
            content=(
                f"[Subagent '{agent_role}' timed out after {budget.timeout_s}s "
                f"(child_session_id={child_session_id}, steps={steps})]\n"
                f"Partial output: {final_answer or '(none)'}"
            ),
            is_error=True,
        )

    summary_text = (
        f"[Subagent '{agent_role}' completed | child_session_id={child_session_id} | "
        f"steps={steps} | tokens={total_t} | cost=${cost_usd:.4f}]\n\n"
        f"{final_answer or '(no text response produced)'}"
    )
    return ToolOutput(content=summary_text)


HANDLERS = {
    "subagent": tool_subagent,
}
