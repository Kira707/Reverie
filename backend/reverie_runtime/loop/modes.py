"""Standard, Plan, and Goal execution mode policies and real-time goal progress tracking."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from math import fsum, isfinite
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..events import (
    AGENT_ERROR,
    GOAL_COMPLETION,
    LLM_USAGE,
    MODE_CHANGED,
    PLAN_APPROVED,
    STEP_END,
    STEP_START,
    SUBAGENT_END,
    SUBAGENT_START,
    TOOL_RESULT,
    TURN_END,
    TURN_ROLLED_BACK,
    TURN_START,
    USER_MESSAGE,
    SessionEvent,
)
from ..llm.types import LLMResult, LLMToolCall
from ..session.projection import _filter_rolled_back
from ..session.provenance import escape_control_labels
from .hooks import ExecutionDecision, HookBus, StopDecision

if TYPE_CHECKING:
    from ..context import RuntimeContext

_PROMPTS_DIR = Path(__file__).resolve().parent.parent / "data" / "prompts"

_MODE_BOUNDARY_TYPES = (TURN_START, MODE_CHANGED, TURN_END, TURN_ROLLED_BACK)
_PLAN_EVENT_TYPES = (*_MODE_BOUNDARY_TYPES, PLAN_APPROVED)
PLAN_DRAFTING = "plan_drafting"
PLAN_EXECUTING = "plan_approved"
_GOAL_EVENT_TYPES = (
    *_MODE_BOUNDARY_TYPES, STEP_START, STEP_END, LLM_USAGE, SUBAGENT_START, SUBAGENT_END,
    GOAL_COMPLETION, TOOL_RESULT, AGENT_ERROR, USER_MESSAGE,
)


@lru_cache(maxsize=4)
def _load_prompt_file(filename: str) -> str:
    return (_PROMPTS_DIR / filename).read_text(encoding="utf-8").strip()


class GoalCircuitBreakerTripped(RuntimeError):
    """Raised inside PRE_STEP when a Goal Mode hard circuit breaker trips."""

    def __init__(self, breaker: str, message: str, progress: GoalProgress) -> None:
        super().__init__(message)
        self.breaker = breaker
        self.progress = progress


@dataclass(frozen=True, slots=True)
class GoalContract:
    """Explicit objective, acceptance criteria, and triple hard circuit breakers for Goal Mode."""

    objective: str
    acceptance_criteria: tuple[str, ...] = ()
    max_steps: int | None = None
    max_cost_usd: float | None = None
    max_consecutive_errors: int = 3

    def __post_init__(self) -> None:
        if self.max_steps is not None and (type(self.max_steps) is not int or self.max_steps < 1):
            raise ValueError("max_steps must be a positive integer")
        cost = self.max_cost_usd
        if cost is not None and (
            type(cost) not in (int, float) or not isfinite(cost) or cost <= 0
        ):
            raise ValueError("max_cost_usd must be a positive finite amount")
        if not 1 <= self.max_consecutive_errors <= 20:
            raise ValueError("max_consecutive_errors must be between 1 and 20")

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> GoalContract:
        criteria_raw = raw.get("acceptance_criteria") or []
        criteria = tuple(str(c).strip() for c in criteria_raw if str(c).strip())
        return cls(
            objective=str(raw.get("objective") or "").strip(),
            acceptance_criteria=criteria,
            max_steps=raw.get("max_steps"),
            max_cost_usd=raw.get("max_cost_usd"),
            max_consecutive_errors=max(1, min(20, int(raw.get("max_consecutive_errors") or 3))),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "objective": self.objective,
            "acceptance_criteria": list(self.acceptance_criteria),
            "max_steps": self.max_steps,
            "max_cost_usd": self.max_cost_usd,
            "max_consecutive_errors": self.max_consecutive_errors,
        }


@dataclass(frozen=True, slots=True)
class GoalProgress:
    """Deterministic progress snapshot exposed on step/end, turn/end, and SessionDetailOut."""

    steps_used: int
    max_steps: int | None
    cost_usd: float
    max_cost_usd: float | None
    consecutive_errors: int
    max_consecutive_errors: int
    completed: bool = False
    tripped_breaker: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "steps_used": self.steps_used,
            "max_steps": self.max_steps,
            "cost_usd": round(self.cost_usd, 6),
            "max_cost_usd": self.max_cost_usd,
            "consecutive_errors": self.consecutive_errors,
            "max_consecutive_errors": self.max_consecutive_errors,
            "completed": self.completed,
            "tripped_breaker": self.tripped_breaker,
        }


def mode_epoch_events(
    log: Sequence[SessionEvent], mode_epoch_id: str | None = None,
) -> list[SessionEvent]:
    """Scope untagged legacy events by the surrounding turn/mode boundaries."""
    active = _filter_rolled_back(log)
    boundaries = [i for i, ev in enumerate(active) if ev.type in (TURN_START, MODE_CHANGED)]
    if mode_epoch_id is None and boundaries:
        mode_epoch_id = active[boundaries[-1]].data.get("mode_epoch_id")
    start = next((
        i for i in reversed(boundaries) if active[i].data.get("mode_epoch_id") == mode_epoch_id
    ), None)
    if start is not None:
        end = next((i for i in boundaries if i > start), len(active))
        turn_id = active[start].data.get("turn_id")
        active = active[start:end]
        end = next((i + 1 for i, ev in enumerate(active) if ev.type == TURN_END), len(active))
        if turn_id is not None:
            active = [ev for ev in active[:end] if ev.data.get("turn_id") in (None, turn_id)]
        else:
            active = active[:end]
    elif boundaries and mode_epoch_id is not None:
        return [ev for ev in active if ev.data.get("mode_epoch_id") == mode_epoch_id]
    return [ev for ev in active if ev.data.get("mode_epoch_id") in (None, mode_epoch_id)]


def is_plan_approved(log: Sequence[SessionEvent], mode_epoch_id: str | None = None) -> bool:
    """Check the active Plan epoch for an explicit approval event."""
    return latest_plan_approval(log, mode_epoch_id) is not None


def latest_plan_approval(
    log: Sequence[SessionEvent], mode_epoch_id: str | None = None,
) -> SessionEvent | None:
    return next((
        ev for ev in reversed(mode_epoch_events(log, mode_epoch_id)) if ev.type == PLAN_APPROVED
        and (mode_epoch_id is None or ev.data.get("mode_epoch_id") == mode_epoch_id)
    ), None)


async def active_plan_approval(ctx: RuntimeContext) -> SessionEvent | None:
    epoch_id = ctx.metadata.get("mode_epoch_id")
    if ctx.execution_mode != "plan" or not epoch_id:
        return None
    log = await ctx.store.read(ctx.session_id, include_types=_PLAN_EVENT_TYPES)
    return latest_plan_approval(log, epoch_id)


async def model_mode_switch_denial(
    ctx: RuntimeContext, source: str | None, target: str | None, epoch_id: str | None,
) -> str | None:
    if not epoch_id or source != ctx.execution_mode or epoch_id != ctx.metadata.get("mode_epoch_id"):
        return "The requested mode transition belongs to a stale mode epoch."
    if source == "plan" and target in ("standard", "goal"):
        log = await ctx.store.read(ctx.session_id, include_types=_PLAN_EVENT_TYPES)
        if not is_plan_approved(log, epoch_id):
            return "Plan mode is read-only. Ask the user to approve the Plan before switching modes."
    if target not in ("plan", "goal"):
        return "The requested target mode is unavailable to switch_mode."
    return None


def compute_goal_progress(
    log: Sequence[SessionEvent], contract: GoalContract, mode_epoch_id: str | None = None,
) -> GoalProgress:
    """Pure deterministic computation of Goal Mode progress and circuit-breaker status."""
    active = mode_epoch_events(log, mode_epoch_id)
    steps_used = 0
    costs = []
    seen_usage = set()
    consecutive_errors = 0
    completed = False

    epoch_is_tagged = any(
        ev.type in (TURN_START, MODE_CHANGED) and ev.data.get("mode_epoch_id") for ev in active
    ) or mode_epoch_id is not None
    boundary = next((ev.data for ev in active if ev.type in (TURN_START, MODE_CHANGED)), {})
    scope = (boundary.get("turn_id"), boundary.get("mode_epoch_id", mode_epoch_id))
    children = {ev.data.get("child_session_id") for ev in active if ev.type == SUBAGENT_START}
    for ev in active:
        usage = None
        if ev.type == STEP_START:
            steps_used += 1
        elif ev.type == LLM_USAGE:
            usage = ev.data
        elif ev.type == SUBAGENT_END:
            child_id = ev.data.get("child_session_id")
            summary = ev.data.get("usage")
            if isinstance(summary, dict) and summary.get("usage_id"):
                if (summary.get("turn_id"), summary.get("mode_epoch_id")) == scope:
                    usage = summary
            elif child_id and child_id in children and isinstance(summary, dict):
                # Older summaries inherit attribution from their matching spawn event.
                usage = {**summary, "usage_id": f"subagent:{child_id}"}
        elif ev.type == GOAL_COMPLETION:
            completed = True
        elif ev.type == STEP_END and "failed_batch" in ev.data:
            consecutive_errors = consecutive_errors + 1 if ev.data["failed_batch"] else 0
        elif not epoch_is_tagged:
            if ev.type == TOOL_RESULT:
                if ev.data.get("name") == "complete_goal" and not ev.data.get("is_error"):
                    completed = True
                consecutive_errors = consecutive_errors + 1 if ev.data.get("is_error") else 0
            elif ev.type == AGENT_ERROR:
                consecutive_errors += 1

        if usage is not None:
            usage_id = usage.get("usage_id")
            if usage_id and usage_id in seen_usage:
                continue
            if usage_id:
                seen_usage.add(usage_id)
            costs.append(float(usage.get("cost_usd") or 0.0))

    cost_usd = fsum(costs)
    tripped: str | None = None
    if not completed:
        if contract.max_cost_usd is not None and cost_usd >= contract.max_cost_usd:
            tripped = "max_cost_usd"
        elif consecutive_errors >= contract.max_consecutive_errors:
            tripped = "consecutive_errors"
        elif contract.max_steps is not None and steps_used >= contract.max_steps:
            tripped = "max_steps"

    return GoalProgress(
        steps_used=steps_used,
        max_steps=contract.max_steps,
        cost_usd=cost_usd,
        max_cost_usd=contract.max_cost_usd,
        consecutive_errors=consecutive_errors,
        max_consecutive_errors=contract.max_consecutive_errors,
        completed=completed,
        tripped_breaker=tripped,
    )


class PlanModePolicy:
    """PRE_EXECUTE policy enforcing read-only exploration until ``submit_plan`` is approved."""

    async def __call__(
        self, ctx: RuntimeContext, call: LLMToolCall, permission: str
    ) -> ExecutionDecision:
        if call.name == "submit_plan":
            return ExecutionDecision(
                action="ask",
                reason="Review and approve the proposed plan to unlock write/exec tools.",
            )

        if permission in ("write", "exec"):
            if await active_plan_approval(ctx):
                return ExecutionDecision(action="allow")
            return ExecutionDecision(
                action="deny",
                reason=(
                    f"Plan mode read-only lock blocked '{call.name}' (permission={permission}). "
                    "Explore with read-only tools and call submit_plan(title, steps, risks) first."
                ),
            )
        return ExecutionDecision(action="allow")


class GoalModePolicy:
    """PRE_STEP circuit-breaker guard + STOP_GUARD synthetic continuation driver."""

    def __init__(self, contract: GoalContract) -> None:
        self.contract = contract

    async def check_pre_step(self, ctx: RuntimeContext, _step: int) -> None:
        log = await ctx.store.read(ctx.session_id, include_types=_GOAL_EVENT_TYPES)
        progress = compute_goal_progress(log, self.contract, ctx.metadata.get("mode_epoch_id"))
        ctx.metadata["goal_progress"] = progress.to_dict()
        # Note: steps_used is incremented when step/start is written right before PRE_STEP,
        # so check cost and consecutive_errors before running LLM; max_steps is enforced by loop cap.
        if not progress.completed:
            if progress.tripped_breaker == "max_cost_usd":
                raise GoalCircuitBreakerTripped(
                    "max_cost_usd",
                    f"Goal circuit breaker tripped: cost ${progress.cost_usd:.4f} >= limit ${self.contract.max_cost_usd:.4f}",
                    progress,
                )
            if progress.consecutive_errors >= self.contract.max_consecutive_errors:
                raise GoalCircuitBreakerTripped(
                    "consecutive_errors",
                    f"Goal circuit breaker tripped: {progress.consecutive_errors} consecutive errors >= limit {self.contract.max_consecutive_errors}",
                    progress,
                )

    async def evaluate_stop(
        self, ctx: RuntimeContext, _step: int, _result: LLMResult
    ) -> StopDecision:
        log = await ctx.store.read(ctx.session_id, include_types=_GOAL_EVENT_TYPES)
        epoch_id = ctx.metadata.get("mode_epoch_id")
        progress = compute_goal_progress(log, self.contract, epoch_id)
        ctx.metadata["goal_progress"] = progress.to_dict()
        if progress.completed:
            return StopDecision()
        if progress.tripped_breaker is not None:
            return StopDecision(stop_reason=progress.tripped_breaker)

        seen = set()
        nudges = 0
        for event in mode_epoch_events(log, epoch_id):
            if event.type == TOOL_RESULT and not event.data.get("is_error"):
                fingerprint = event.data.get("fingerprint")
                if fingerprint and fingerprint not in seen:
                    seen.add(fingerprint)
                    nudges = 0
            elif event.type == USER_MESSAGE and event.data.get("source") == "goal_stop_guard":
                nudges += 1
        if nudges >= 3:
            return StopDecision(stop_reason="no_progress")

        criteria_lines = (
            "\n".join(f"- {c}" for c in self.contract.acceptance_criteria)
            if self.contract.acceptance_criteria
            else "- Verify the stated objective thoroughly."
        )
        cost_limit = "无限制" if progress.max_cost_usd is None else f"${progress.max_cost_usd:g}"
        step_limit = "无限制" if progress.max_steps is None else str(progress.max_steps)
        prompt = (
            "[系统续跑反馈 / Goal Stop Guard]\n"
            "当前目标还没有结案提交。\n"
            f"目标：{self.contract.objective or '(见首条用户消息)'}\n"
            f"验收条件：\n{criteria_lines}\n"
            f"剩余预算：步数 {progress.steps_used}/{step_limit}，"
            f"费用 ${progress.cost_usd:.4f}/{cost_limit}。\n"
            "请核验所有未完成项；若已全部达成，请立即调用 `complete_goal(summary, evidence)` 提交证据并结束。"
        )
        return StopDecision(allow_stop=False, synthetic_user_prompt=prompt)


def render_mode_instructions(
    mode: str, *, goal_contract: GoalContract | None = None,
    plan_approval: dict[str, Any] | None = None,
) -> str:
    """Render the active mode and its contract for a tail injection."""
    if mode == "plan":
        if plan_approval is None:
            return _load_prompt_file("plan_mode.md")
        scope = json.dumps(plan_approval.get("plan"), ensure_ascii=False)
        return (
            f"{_load_prompt_file('plan_approved.md')}\n\n"
            f"Approval epoch: {plan_approval['mode_epoch_id']}\n"
            f"Approved plan: {escape_control_labels(scope)}"
        )
    if mode == "goal":
        extra = _load_prompt_file("goal_mode.md")
        if goal_contract is not None:
            criteria = (
                "\n".join(f"- {c}" for c in goal_contract.acceptance_criteria)
                if goal_contract.acceptance_criteria
                else "- Deliver verified results addressing the objective."
            )
            extra += (
                f"\n\n### Active Goal Contract\n"
                f"- **Objective**: {goal_contract.objective}\n"
                f"- **Acceptance Criteria**:\n{criteria}\n"
                f"- **Budgets**: max_steps={goal_contract.max_steps}, "
                f"max_cost_usd={goal_contract.max_cost_usd}, "
                f"max_consecutive_errors={goal_contract.max_consecutive_errors}"
            )
        return extra
    return "Standard mode is active. Follow the user's current request under the standard execution policy."


def attach_mode_hooks(
    bus: HookBus,
    mode: str,
    *,
    goal_contract: GoalContract | None = None,
) -> GoalModePolicy | None:
    """Replace the active mode policy while preserving independent hooks."""
    if mode == "goal":
        policy = GoalModePolicy(goal_contract or GoalContract(objective="Complete the user's request"))
        bus.set_mode_policy(policy)
        return policy
    bus.set_mode_policy(PlanModePolicy() if mode == "plan" else None)
    return None
