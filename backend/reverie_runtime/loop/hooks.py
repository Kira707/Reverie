"""Five-point HookBus for modes, approvals, dynamic injections, and L3 output offloading."""

from __future__ import annotations

import hashlib
import json
from uuid import uuid4
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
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
    dedupe_key: str | None = None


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
    """Archive oversized observations and keep a useful inline continuation point."""

    async def _offload(ctx: RuntimeContext, call: LLMToolCall, output: ToolOutput) -> ToolOutput:
        from ..tools.builtin.fs import format_read_page

        if call.name == "load_skill":
            return output
        encoded = output.content.encode("utf-8")
        if len(encoded) <= max_bytes:
            return output

        identity = [ctx.session_id, ctx.metadata.get("turn_id"), output.archive_slot, call.id]
        if output.archive_slot is None:
            identity.append(uuid4().hex)
        digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()
        rel_path = f".artifacts/tool_{digest}.txt"
        source = dict(output.source)
        archive_line = 1
        if call.name == "read" and output.read_total_lines is not None:
            rows = output.content.split("\n")[1:1 + source["end_line"] - source["start_line"] + 1]
            selected = []
            remaining = preview_bytes
            for row in rows:
                size = len(row.encode("utf-8")) + 1
                if size > remaining:
                    if not selected:
                        selected.append(row.encode("utf-8")[:remaining].decode("utf-8", "ignore")
                                        + " ... [line preview clipped]")
                    break
                selected.append(row)
                remaining -= size
            start = source["start_line"]
            end = start + len(selected) - 1
            first_row_clipped = bool(selected and selected[0] != rows[0])
            archive_line = 2 if first_row_clipped else min(len(rows) + 1, len(selected) + 2)
            unit = "entries" if source.get("directory") else "lines"
            preview = format_read_page(source["path"], unit, start, end, output.read_total_lines, selected)
            source["archive_end_line"] = source["end_line"]
            source["end_line"] = end
            if end < output.source["end_line"]:
                source.pop("end_page", None)
            if end < output.read_total_lines:
                source["next_start_line"] = end + 1
        else:
            preview = output.inline_preview
            if preview is None:
                preview = encoded[:preview_bytes].decode("utf-8", errors="ignore")
        quota = WorkspaceQuotaManager(ctx.workspace_root, ctx.max_workspace_bytes)
        try:
            async with quota.async_transaction():
                await run_workspace_operation(quota.write_bytes, rel_path, encoded)
        except WorkspaceQuotaError:
            return replace(output, source=source, content=(
                f"{preview}\n\n[Output truncated: project disk quota prevented archiving "
                f"{len(encoded)} bytes; no archive was saved.]"
            ))
        scope = "Full output" if not output.output_omitted_bytes else (
            f"Captured output (the worker omitted {output.output_omitted_bytes} bytes)"
        )
        return replace(
            output, source=source,
            content=f"{preview}\n\n[{scope} saved to '{rel_path}'. "
                    f"Read the archive from start_line={archive_line} to continue.]",
            artifacts=[*output.artifacts, {
                "kind": "tool_output", "path": rel_path, "size_bytes": len(encoded),
            }],
        )

    return _offload


def make_default_hook_bus() -> HookBus:
    bus = HookBus()
    bus.on_post_tool(make_l3_artifact_offload_hook())
    return bus
