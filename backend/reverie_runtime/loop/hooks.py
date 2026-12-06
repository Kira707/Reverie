"""Five-point HookBus for modes, approvals, dynamic injections, and L3 output offloading."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal

from ..context_engine.injector import ContextInjectionEngine
from ..llm.types import LLMResult, LLMToolCall
from ..protocols import ToolOutput
from ..sandbox.workspace import WorkspaceQuotaError, WorkspaceQuotaManager, run_workspace_operation

if TYPE_CHECKING:
    from ..context import RuntimeContext
    from .modes import GoalModePolicy, PlanModePolicy


class HookPoint(str, Enum):
    PRE_TURN = "pre_turn"
    PRE_STEP = "pre_step"
    PRE_EXECUTE = "pre_execute"
    POST_TOOL = "post_tool"
    STOP_GUARD = "stop_guard"


@dataclass(frozen=True, slots=True)
class ExecutionDecision:
    action: Literal["allow", "ask", "deny"] = "allow"
    reason: str = ""


@dataclass(frozen=True, slots=True)
class StopDecision:
    allow_stop: bool = True
    synthetic_user_prompt: str | None = None
    stop_reason: str | None = None


PreTurnHook = Callable[["RuntimeContext", str], Awaitable[list[dict[str, Any]]]]
PreStepHook = Callable[["RuntimeContext", int], Awaitable[None]]
PreExecuteHook = Callable[["RuntimeContext", LLMToolCall, str], Awaitable[ExecutionDecision]]
PostToolHook = Callable[["RuntimeContext", LLMToolCall, ToolOutput], Awaitable[ToolOutput]]
StopGuardHook = Callable[["RuntimeContext", int, LLMResult], Awaitable[StopDecision]]


class HookBus:
    """Minimal ordered async hook dispatcher with zero unnecessary abstraction."""

    def __init__(self) -> None:
        self._pre_turn: list[PreTurnHook] = []
        self._pre_step: list[PreStepHook] = []
        self._pre_execute: list[PreExecuteHook] = []
        self._post_tool: list[PostToolHook] = []
        self._stop_guard: list[StopGuardHook] = []
        self.mode_policy: PlanModePolicy | GoalModePolicy | None = None

    def set_mode_policy(self, policy: PlanModePolicy | GoalModePolicy | None) -> None:
        self.mode_policy = policy

    def on_pre_turn(self, fn: PreTurnHook) -> None:
        self._pre_turn.append(fn)

    def on_pre_step(self, fn: PreStepHook) -> None:
        self._pre_step.append(fn)

    def on_pre_execute(self, fn: PreExecuteHook) -> None:
        self._pre_execute.append(fn)

    def on_post_tool(self, fn: PostToolHook) -> None:
        self._post_tool.append(fn)

    def on_stop_guard(self, fn: StopGuardHook) -> None:
        self._stop_guard.append(fn)

    async def emit_pre_turn(self, ctx: RuntimeContext, user_text: str) -> list[dict[str, Any]]:
        injections: list[dict[str, Any]] = []
        for fn in self._pre_turn:
            items = await fn(ctx, user_text)
            if items:
                injections.extend(items)
        return injections

    async def emit_context_refresh(self, ctx: RuntimeContext, user_text: str) -> list[dict[str, Any]]:
        injections = []
        for fn in self._pre_turn:
            if isinstance(fn, ContextInjectionEngine):
                injections.extend(await fn(ctx, user_text))
        return injections

    async def emit_pre_step(self, ctx: RuntimeContext, step: int) -> None:
        mode_hook = getattr(self.mode_policy, "check_pre_step", None)
        if mode_hook is not None:
            await mode_hook(ctx, step)
        for fn in self._pre_step:
            await fn(ctx, step)

    async def emit_pre_execute(
        self, ctx: RuntimeContext, call: LLMToolCall, permission: str
    ) -> ExecutionDecision:
        decision = ExecutionDecision(action="allow")
        mode_hook = self.mode_policy if callable(self.mode_policy) else None
        if mode_hook is not None:
            decision = await mode_hook(ctx, call, permission)
            if decision.action == "deny":
                return decision
        for fn in self._pre_execute:
            res = await fn(ctx, call, permission)
            if res.action == "deny":
                return res
            if res.action == "ask" and decision.action != "ask":
                decision = res
        return decision

    async def emit_post_tool(
        self, ctx: RuntimeContext, call: LLMToolCall, output: ToolOutput
    ) -> ToolOutput:
        current = output
        for fn in self._post_tool:
            current = await fn(ctx, call, current)
        return current

    async def emit_stop_guard(
        self, ctx: RuntimeContext, step: int, result: LLMResult
    ) -> StopDecision:
        for fn in self._stop_guard:
            decision = await fn(ctx, step, result)
            if not decision.allow_stop:
                return decision
        mode_hook = getattr(self.mode_policy, "evaluate_stop", None)
        if mode_hook is not None:
            return await mode_hook(ctx, step, result)
        return StopDecision(allow_stop=True)


def make_l3_artifact_offload_hook(
    *, max_bytes: int = 8192, preview_bytes: int = 1024
) -> PostToolHook:
    """L3 compaction hook: spill single tool outputs >8KB into ``.artifacts/tool_{call_id}.txt``."""

    async def _offload(ctx: RuntimeContext, call: LLMToolCall, output: ToolOutput) -> ToolOutput:
        if call.name == "load_skill":
            return output
        encoded = output.content.encode("utf-8")
        if len(encoded) <= max_bytes:
            return output

        safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", call.id)[:64] or "call"
        rel_path = f".artifacts/tool_{safe_id}.txt"
        quota = WorkspaceQuotaManager(ctx.workspace_root, ctx.max_workspace_bytes)
        try:
            async with quota.async_transaction():
                await run_workspace_operation(quota.write_bytes, rel_path, encoded)
        except WorkspaceQuotaError:
            return ToolOutput(
                content=(
                    f"{encoded[:preview_bytes].decode('utf-8', errors='ignore')}\n\n"
                    f"[Output truncated: project disk quota prevented saving {len(encoded)} bytes.]"
                ),
                is_error=output.is_error,
                artifacts=output.artifacts,
                stops_turn=output.stops_turn,
                ui_diff=output.ui_diff,
                citations=output.citations,
                source=output.source,
            )
        preview = encoded[:preview_bytes].decode("utf-8", errors="ignore")
        new_content = (
            f"{preview}\n\n"
            f"[Output truncated: {len(encoded)} bytes exceeded {max_bytes}B inline limit. "
            f"Full output saved to '{rel_path}'; use `read` or `grep` on that file if needed.]"
        )
        artifacts = list(output.artifacts)
        artifacts.append(
            {
                "kind": "tool_output",
                "path": rel_path,
                "size_bytes": len(encoded),
            }
        )
        return ToolOutput(
            content=new_content,
            is_error=output.is_error,
            artifacts=artifacts,
            stops_turn=output.stops_turn,
            ui_diff=output.ui_diff,
            citations=list(output.citations),
            source=output.source,
        )

    return _offload


def make_default_hook_bus() -> HookBus:
    bus = HookBus()
    bus.on_post_tool(make_l3_artifact_offload_hook())
    return bus
