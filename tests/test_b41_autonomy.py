from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.reverie_runtime.context import RuntimeContext, RuntimeMode
from backend.reverie_runtime.events import (
    ASSISTANT_MESSAGE, GOAL_COMPLETION, LLM_USAGE, MODE_CHANGED, SESSION_FORKED,
    SUBAGENT_END, SUBAGENT_START, TOOL_APPROVAL, TOOL_RESULT, TURN_START, USER_MESSAGE,
)
from backend.reverie_runtime.llm.types import LLMDelta, LLMError, LLMResult, LLMToolCall, LLMUsage
from backend.reverie_runtime.loop.modes import GoalContract, compute_goal_progress, is_plan_approved
from backend.reverie_runtime.loop.runner import resume_turn, run_turn
from backend.reverie_runtime.protocols import ToolContext
from backend.reverie_runtime.session.memory_store import MemoryEventStore
from backend.reverie_runtime.tools.builtin.subagent import SubagentBudget, tool_subagent
from backend.reverie_runtime.tools.registry import build_runtime_registry
from backend.schemas.auth import UserPreferencesOut, UserSettingsUpdate
from backend.schemas.sessions import GoalContractPayload, GoalProgressOut

pytestmark = pytest.mark.asyncio


class ScriptedModel:
    model_id = "test-b41"
    context_window = 100_000

    def __init__(self, *results):
        self.results = iter(results)
        self.requests = []

    async def stream(self, messages, tools=None, **_kwargs):
        self.requests.append((messages, tools))
        result = next(self.results)
        if isinstance(result, Exception):
            raise result
        if result is None:
            await asyncio.sleep(10)
        else:
            yield LLMDelta(result=result)


def runtime(path: Path, model: ScriptedModel, **kwargs) -> RuntimeContext:
    return RuntimeContext(
        "b41", "project", path, MemoryEventStore(), model,
        build_runtime_registry(include_sandbox=False, include_workflow=True),
        "system", runtime_mode=RuntimeMode.DETERMINISTIC, **kwargs,
    )


def call(name: str, call_id: str, **args) -> LLMToolCall:
    return LLMToolCall(call_id, name, json.dumps(args))


def batch(*calls: LLMToolCall, content: str = "", cost: float = 0) -> LLMResult:
    return LLMResult(
        content=content, tool_calls=list(calls), finish_reason="tool_calls",
        usage=LLMUsage(cost_usd=cost),
    )


async def test_nullable_and_positive_limits(tmp_path):
    assert runtime(tmp_path, ScriptedModel()).max_steps is None
    for schema in (GoalContractPayload, UserPreferencesOut, UserSettingsUpdate):
        assert schema().max_steps is None
        assert schema(max_steps=180).max_steps == 180
        for invalid in (0, -1, 1.5, True):
            with pytest.raises(ValidationError):
                schema(max_steps=invalid)
    assert GoalProgressOut().max_cost_usd is None
    assert GoalContract.from_dict({"max_steps": 180, "max_cost_usd": 0.001}).max_steps == 180
    with pytest.raises(ValueError):
        GoalContract("test", max_cost_usd=0)


async def test_default_loop_runs_past_previous_ceiling(tmp_path):
    steps = [batch(call("glob", f"g{i}", pattern=f"name-{i}")) for i in range(101)]
    model = ScriptedModel(*steps, LLMResult(content="finished"))
    ctx = runtime(tmp_path, model)
    events = [event async for event in run_turn(ctx, "scan")]
    assert len(model.requests) == 102
    assert events[-1].data["outcome"] == "completed"


async def test_doom_loop_canonicalizes_arguments_and_warns_before_stopping(tmp_path):
    args = [
        '{"path":"missing","offset":1}', '{"offset":1, "path": "missing"}',
        '{ "path":"missing","offset":1 }', '{"offset":1,"path":"missing"}',
    ]
    ctx = runtime(tmp_path, ScriptedModel(*(
        batch(LLMToolCall(str(i), "read", raw)) for i, raw in enumerate(args)
    )))
    events = [event async for event in run_turn(ctx, "read")]
    results = [event.data for event in events if event.type == TOOL_RESULT]
    assert [result.get("error_kind") for result in results] == [None, None, "doom_loop", "doom_loop"]
    assert events[-1].data["outcome"] == "blocked"
    assert events[-1].data["stop_reason"] == "doom_loop"


async def test_failure_streak_counts_whole_batches_and_recovers(tmp_path):
    bad = [batch(call("absent", str(i), index=i)) for i in range(5)]
    mixed = batch(call("absent", "other"), call("glob", "ok", pattern="*"))
    ctx = runtime(tmp_path, ScriptedModel(*bad[:2], mixed, *bad[2:]))
    events = [event async for event in run_turn(ctx, "work")]
    assert len(ctx.model.requests) == 6
    assert events[-1].data["outcome"] == "failed"
    assert events[-1].data["stop_reason"] == "consecutive_errors"


async def test_protocol_errors_before_output_share_the_failure_streak(tmp_path):
    ctx = runtime(tmp_path, ScriptedModel(
        batch(call("absent", "failure")),
        LLMError("bad frame", kind="incomplete_stream"),
        LLMError("bad frame", kind="incomplete_stream"),
    ))
    events = [event async for event in run_turn(ctx, "work")]
    assert events[-1].data["stop_reason"] == "consecutive_errors"


async def test_goal_tries_three_continuations_after_last_progress(tmp_path):
    reply = LLMResult(content="I think this is complete.")
    ctx = runtime(tmp_path, ScriptedModel(
        reply, reply, batch(call("glob", "progress", pattern="*")), reply, reply, reply, reply,
    ), execution_mode="goal")
    events = [event async for event in run_turn(ctx, "verify")]
    assert sum(ev.type == USER_MESSAGE and ev.data.get("source") == "goal_stop_guard" for ev in events) == 5
    assert events[-1].data["stop_reason"] == "no_progress"
    assert events[-1].data["outcome"] == "blocked"


@pytest.mark.parametrize("failure", ["llm", "empty", "tool", "steps", "cost", "report_cost", "timeout"])
async def test_goal_report_fallback_and_closure(tmp_path, failure):
    report = {
        "llm": LLMError("upstream error"),
        "empty": LLMResult(content=" "),
        "tool": batch(call("write", "unexpected", path="unexpected", content="x"), content="ignored"),
        "report_cost": LLMResult(content="above budget", usage=LLMUsage(cost_usd=0.002)),
        "timeout": None,
    }.get(failure, LLMResult(content="must not be requested"))
    model = ScriptedModel(
        batch(
            call("complete_goal", "done", summary="Verified result", evidence=["test passed"]),
            call("write", "skip", path="never-created", content="x"),
            cost=0.002 if failure == "cost" else 0,
        ),
        report,
    )
    ctx = runtime(
        tmp_path, model, execution_mode="goal", step_timeout_s=0.25 if failure == "timeout" else None,
        metadata={"goal_contract": GoalContract(
            "verify", max_steps=1 if failure == "steps" else None,
            max_cost_usd=0.001 if failure in ("cost", "report_cost") else None,
        )},
    )
    events = [event async for event in run_turn(ctx, "verify")]
    assert events == await ctx.store.read(ctx.session_id)
    assert [ev.data["report_status"] for ev in events if ev.type == GOAL_COMPLETION] == [
        "pending", "fallback",
    ]
    assert events[-1].data["stop_reason"] == "goal_completed"
    assert events[-1].data["outcome"] == "completed"
    assert next(ev.data["content"] for ev in reversed(events) if ev.type == ASSISTANT_MESSAGE) == (
        "Goal completed: Verified result\n\nEvidence:\n- test passed"
    )
    assert next(ev for ev in events if ev.type == TOOL_RESULT and ev.data["tool_call_id"] == "skip").data[
        "error_kind"
    ] == "not_executed"
    assert not (tmp_path / "never-created").exists()
    assert not (tmp_path / "unexpected").exists()
    if failure in ("steps", "cost"):
        assert len(model.requests) == 1
    else:
        messages, tools = model.requests[1]
        assert tools is None
        assert messages[0]["content"] == "system"
        assert "Reply with text only" in messages[-1]["content"]


async def test_dynamic_mode_replaces_plan_hooks_and_plan_approval_is_epoch_local(tmp_path):
    plan = call("submit_plan", "plan", title="plan", steps=["write"])
    ctx = runtime(tmp_path, ScriptedModel(
        batch(plan),
        batch(
            call("switch_mode", "goal", target_mode="goal", reason="verify another approach"),
            call("write", "goal-write", path="during-goal", content="written"),
            call("switch_mode", "plan-again", target_mode="plan", reason="collect approval"),
            call("write", "plan-write", path="during-plan", content="blocked"),
            cost=0.5,
        ),
        LLMResult(content="Plan drafted.", usage=LLMUsage(cost_usd=0.02)),
    ), execution_mode="plan")
    first = [event async for event in run_turn(ctx, "make a plan")]
    assert first[-2].type == TOOL_APPROVAL
    resumed_ctx = replace(ctx, metadata={})
    resumed = [event async for event in resume_turn(resumed_ctx, "plan", True)]
    starts_and_changes = [event for event in first + resumed if event.type in (TURN_START, MODE_CHANGED)]
    initial, goal, plan_again = [event.data["mode_epoch_id"] for event in starts_and_changes]
    assert len({initial, goal, plan_again}) == 3
    assert starts_and_changes[-1].data["prev_mode_epoch_id"] == goal
    results = {event.data["tool_call_id"]: event.data for event in resumed if event.type == TOOL_RESULT}
    assert not results["goal-write"]["is_error"]
    assert results["plan-write"]["is_error"]
    log = await ctx.store.read(ctx.session_id)
    assert is_plan_approved(log, initial)
    assert not is_plan_approved(log, plan_again)
    assert compute_goal_progress(log, GoalContract("goal"), goal).cost_usd == 0
    assert {event.data["mode_epoch_id"] for event in resumed if event.type == LLM_USAGE} == {
        initial, plan_again,
    }


async def test_next_goal_turn_starts_without_prior_completion_or_cost(tmp_path):
    ctx = runtime(tmp_path, ScriptedModel(
        batch(call("complete_goal", "done", summary="First done"), cost=0.5),
        LLMResult(content="First report."),
        LLMResult(content="Second incomplete."), LLMResult(content="Second incomplete."),
        LLMResult(content="Second incomplete."), LLMResult(content="Second incomplete."),
    ), execution_mode="goal")
    first = [event async for event in run_turn(ctx, "first")]
    second = [event async for event in run_turn(ctx, "second")]
    assert first[-1].data["goal_progress"]["completed"]
    assert second[-1].data["stop_reason"] == "no_progress"
    assert second[-1].data["goal_progress"]["cost_usd"] == 0
    assert not second[-1].data["goal_progress"]["completed"]


@pytest.mark.parametrize(
    ("reply", "status", "reason", "partial"),
    [
        (LLMError("child upstream failed"), "failed", "error", "child upstream failed"),
        (LLMResult(content=" "), "failed", "empty_reply", "Partial output: (none)"),
        (batch(call("glob", "scan", pattern="*"), content="Preliminary"), "budget_exhausted",
         "max_steps", "Partial output: Preliminary"),
        (None, "timed_out", "subagent_timeout", "Partial output: (none)"),
    ],
)
async def test_child_terminal_and_quota_survive_context_rebuild(tmp_path, reply, status, reason, partial):
    parent = runtime(tmp_path, ScriptedModel(reply))
    budget = SubagentBudget(max_spawns_per_session=1, max_steps=1, timeout_s=0.25)
    # A historical delegation before the fork boundary belongs to the source session.
    await parent.store.append(parent.session_id, SUBAGENT_START, {"child_session_id": "inherited"})
    await parent.store.append(parent.session_id, SESSION_FORKED, {"at_seq": 0})
    args = {"agent_role": "reviewer", "task": "inspect"}
    context = ToolContext(
        parent.session_id, parent.project_id, tmp_path, "call",
        metadata={"runtime_context": parent, "subagent_budget": budget},
    )
    result = await tool_subagent(args, context)
    assert result.is_error
    assert partial in result.content
    log = await parent.store.read(parent.session_id)
    end = next(event.data for event in log if event.type == SUBAGENT_END)
    assert (end["status"], end["stop_reason"]) == (status, reason)
    context.metadata["runtime_context"] = replace(parent, metadata={})
    rejected = await tool_subagent(args, context)
    assert rejected.is_error and "quota exhausted" in rejected.content
