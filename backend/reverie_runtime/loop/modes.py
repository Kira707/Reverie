"""Standard, Plan, and Goal execution mode policies and real-time goal progress tracking."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..events import (
    AGENT_ERROR,
    LLM_USAGE,
    STEP_START,
    TOOL_RESULT,
    SessionEvent,
)
from ..llm.types import LLMResult, LLMToolCall
from ..session.projection import _filter_rolled_back
from .hooks import ExecutionDecision, HookBus, StopDecision

if TYPE_CHECKING:
    from ..context import RuntimeContext

_PROMPTS_DIR = Path(__file__).resolve().parent.parent / "data" / "prompts"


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
    max_steps: int = 12
    max_cost_usd: float = 1.0
    max_consecutive_errors: int = 3

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> GoalContract:
        criteria_raw = raw.get("acceptance_criteria") or []
        criteria = tuple(str(c).strip() for c in criteria_raw if str(c).strip())
        return cls(
            objective=str(raw.get("objective") or "").strip(),
            acceptance_criteria=criteria,
            max_steps=max(1, min(100, int(raw.get("max_steps") or 12))),
            max_cost_usd=max(0.01, float(raw.get("max_cost_usd") or 1.0)),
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
    max_steps: int
    cost_usd: float
    max_cost_usd: float
    consecutive_errors: int
    max_consecutive_errors: int
    completed: bool = False
    tripped_breaker: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "steps_used": self.steps_used,
            "max_steps": self.max_steps,
            "cost_usd": round(self.cost_usd, 6),
            "max_cost_usd": round(self.max_cost_usd, 6),
            "consecutive_errors": self.consecutive_errors,
            "max_consecutive_errors": self.max_consecutive_errors,
            "completed": self.completed,
            "tripped_breaker": self.tripped_breaker,
        }


def is_plan_approved(log: Sequence[SessionEvent]) -> bool:
    """True once an active ``submit_plan`` tool/result succeeded without error."""
    active = _filter_rolled_back(log)
    return any(
        ev.type == TOOL_RESULT
        and ev.data.get("name") == "submit_plan"
        and not ev.data.get("is_error")
        for ev in active
    )


def compute_goal_progress(
    log: Sequence[SessionEvent], contract: GoalContract
) -> GoalProgress:
    """Pure deterministic computation of Goal Mode progress and circuit-breaker status."""
    active = _filter_rolled_back(log)
    steps_used = 0
    cost_usd = 0.0
    consecutive_errors = 0
    completed = False

    for ev in active:
        if ev.type == STEP_START:
            steps_used += 1
        elif ev.type == LLM_USAGE:
            cost_usd += float(ev.data.get("cost_usd") or 0.0)
        elif ev.type == TOOL_RESULT:
            if ev.data.get("name") == "complete_goal" and not ev.data.get("is_error"):
                completed = True
            if ev.data.get("is_error"):
                consecutive_errors += 1
            else:
                consecutive_errors = 0
        elif ev.type == AGENT_ERROR:
            consecutive_errors += 1

    tripped: str | None = None
    if not completed:
        if cost_usd >= contract.max_cost_usd:
            tripped = "max_cost_usd"
        elif consecutive_errors >= contract.max_consecutive_errors:
            tripped = "max_consecutive_errors"
        elif steps_used >= contract.max_steps:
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
        if ctx.metadata.get("plan_approved"):
            return ExecutionDecision(action="allow")

        log = await ctx.store.read(ctx.session_id)
        if is_plan_approved(log):
            ctx.metadata["plan_approved"] = True
            return ExecutionDecision(action="allow")

        if call.name == "submit_plan":
            return ExecutionDecision(
                action="ask",
                reason="Review and approve the proposed plan to unlock write/exec tools.",
            )

        if permission in ("write", "exec"):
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
        log = await ctx.store.read(ctx.session_id)
        progress = compute_goal_progress(log, self.contract)
        ctx.metadata["goal_progress"] = progress.to_dict()
        # Note: steps_used is incremented when step/start is written right before PRE_STEP,
        # so check cost and consecutive_errors before running LLM; max_steps is enforced by loop cap.
        if not progress.completed:
            if progress.cost_usd >= self.contract.max_cost_usd:
                raise GoalCircuitBreakerTripped(
                    "max_cost_usd",
                    f"Goal circuit breaker tripped: cost ${progress.cost_usd:.4f} >= limit ${self.contract.max_cost_usd:.4f}",
                    progress,
                )
            if progress.consecutive_errors >= self.contract.max_consecutive_errors:
                raise GoalCircuitBreakerTripped(
                    "max_consecutive_errors",
                    f"Goal circuit breaker tripped: {progress.consecutive_errors} consecutive errors >= limit {self.contract.max_consecutive_errors}",
                    progress,
                )

    async def evaluate_stop(
        self, ctx: RuntimeContext, _step: int, _result: LLMResult
    ) -> StopDecision:
        log = await ctx.store.read(ctx.session_id)
        progress = compute_goal_progress(log, self.contract)
        ctx.metadata["goal_progress"] = progress.to_dict()
        if progress.completed:
            return StopDecision(allow_stop=True)
        if progress.tripped_breaker is not None:
            return StopDecision(allow_stop=True)

        criteria_lines = (
            "\n".join(f"- {c}" for c in self.contract.acceptance_criteria)
            if self.contract.acceptance_criteria
            else "- Verify the stated objective thoroughly."
        )
        prompt = (
            "[系统续跑反馈 / Goal Stop Guard]\n"
            f"你尚未调用 `complete_goal` 工具，当前目标未正式验收。\n"
            f"目标：{self.contract.objective or '(见首条用户消息)'}\n"
            f"验收条件：\n{criteria_lines}\n"
            f"剩余预算：步数 {progress.steps_used}/{progress.max_steps}，"
            f"费用 ${progress.cost_usd:.4f}/${progress.max_cost_usd:.2f}。\n"
            "请核验所有未完成项；若已全部达成，请立即调用 `complete_goal(summary, evidence)` 提交证据并结束。"
        )
        return StopDecision(allow_stop=False, synthetic_user_prompt=prompt)


def render_mode_instructions(
    mode: str, *, goal_contract: GoalContract | None = None
) -> str:
    """Return mode-specific instruction block (used both for static prefix and tail injection)."""
    if mode == "plan":
        return _load_prompt_file("plan_mode.md")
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
                f"max_cost_usd=${goal_contract.max_cost_usd:.2f}, "
                f"max_consecutive_errors={goal_contract.max_consecutive_errors}"
            )
        return extra
    return ""


def compose_mode_system_prompt(
    base_prompt: str,
    mode: str,
    *,
    goal_contract: GoalContract | None = None,
) -> str:
    """Append mode-specific static instructions once into the frozen system prompt."""
    extra = render_mode_instructions(mode, goal_contract=goal_contract)
    if extra:
        return f"{base_prompt.rstrip()}\n\n{extra}"
    return base_prompt


def attach_mode_hooks(
    bus: HookBus,
    mode: str,
    *,
    goal_contract: GoalContract | None = None,
) -> GoalModePolicy | None:
    """Register Plan or Goal hooks onto a HookBus."""
    if mode == "plan":
        bus.on_pre_execute(PlanModePolicy())
        return None
    if mode == "goal":
        contract = goal_contract or GoalContract(objective="Complete the user's request")
        policy = GoalModePolicy(contract)
        bus.on_pre_step(policy.check_pre_step)
        bus.on_stop_guard(policy.evaluate_stop)
        return policy
    return None
