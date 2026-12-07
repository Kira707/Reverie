from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from backend.reverie_runtime.context import RuntimeContext, RuntimeMode
from backend.reverie_runtime.events import (
    AGENT_ERROR, ASSISTANT_MESSAGE, CONTEXT_INJECTED, GOAL_COMPLETION, INTERACTION_CONSUMED, LLM_USAGE, MODE_CHANGED,
    PLAN_APPROVED, SESSION_FORKED, SUBAGENT_END, SUBAGENT_START, TOOL_APPROVAL, TOOL_CALL,
    TOOL_RESULT, TURN_START, USER_MESSAGE,
)
from backend.reverie_runtime.llm.types import LLMDelta, LLMError, LLMResult, LLMToolCall, LLMUsage
from backend.reverie_runtime.loop.hooks import HookBus
from backend.reverie_runtime.loop.modes import GoalContract, compute_goal_progress, is_plan_approved
from backend.reverie_runtime.loop.runner import resume_turn, run_turn
from backend.reverie_runtime.protocols import ToolContext, ToolOutput
from backend.reverie_runtime.session.compaction import latest_main_usage
from backend.reverie_runtime.session.memory_store import MemoryEventStore
from backend.reverie_runtime.tools.approval import ApprovalPolicy
from backend.reverie_runtime.tools.builtin.web import SSRFSafeAsyncHTTPTransport
from backend.reverie_runtime.tools.builtin.subagent import SubagentBudget, tool_subagent
from backend.reverie_runtime.tools.builtin.workflow import tool_complete_goal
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
    assert [result.get("error_kind") for result in results] == ["invalid_arguments", "invalid_arguments", "doom_loop", "doom_loop"]
    assert events[-1].data["outcome"] == "blocked"
    assert events[-1].data["stop_reason"] == "doom_loop"


async def test_failure_streak_counts_whole_batches_and_recovers(tmp_path):
    bad = [batch(call("absent", str(i), index=i)) for i in range(5)]
    mixed = batch(call("absent", "other"), call("glob", "ok", pattern="*"))
    model = ScriptedModel(*bad[:2], mixed, *bad[2:], LLMResult(content="The listing worked. Use a supported tool for the remaining checks."))
    ctx = runtime(tmp_path, model)
    events = [event async for event in run_turn(ctx, "work")]
    assert len(model.requests) == 7
    report_messages, report_tools = model.requests[-1]
    assert report_tools == []
    assert report_messages[0] == model.requests[0][0][0]
    assert "consecutive-error limit" in report_messages[-1]["content"]
    assert sum(event.type == TOOL_RESULT for event in events) == 7
    assert any(event.type == LLM_USAGE and event.data["purpose"] == "error_report" for event in events)
    assert next(event for event in reversed(events) if event.type == ASSISTANT_MESSAGE).data["content"].startswith(
        "The listing worked."
    )
    assert events[-1].data["outcome"] == "failed"
    assert events[-1].data["stop_reason"] == "consecutive_errors"


async def test_protocol_errors_before_output_share_the_failure_streak(tmp_path):
    ctx = runtime(tmp_path, ScriptedModel(
        batch(call("absent", "failure")),
        LLMError("bad frame", kind="incomplete_stream"),
        LLMError("bad frame", kind="incomplete_stream"),
        batch(call("write", "unexpected", path="never-created", content="x")),
    ))
    events = [event async for event in run_turn(ctx, "work")]
    assert events[-1].data["stop_reason"] == "consecutive_errors"
    assert len(ctx.model.requests) == 4 and ctx.model.requests[-1][1] == []
    assert not (tmp_path / "never-created").exists()
    assert next(event for event in reversed(events) if event.type == ASSISTANT_MESSAGE).data["tool_calls"] == []


async def test_three_distinct_missing_paths_trigger_one_error_report(tmp_path):
    model = ScriptedModel(*[
        batch(call("read", f"read-{i}", path=f"missing-{i}.md")) for i in range(3)
    ], LLMResult(content="The three requested files were missing. Confirm their paths."))
    events = [event async for event in run_turn(runtime(tmp_path, model), "Read the three files.")]
    assert [event.data["error_kind"] for event in events if event.type == TOOL_RESULT] == ["path_not_found"] * 3
    assert len(model.requests) == 4 and model.requests[-1][1] == []
    assert events[-1].data["stop_reason"] == "consecutive_errors"


@pytest.mark.parametrize("mode", ["standard", "plan"])
@pytest.mark.parametrize("changed", [False, True])
async def test_web_fetch_save_obeys_plan_lock_and_file_approval(tmp_path, mode, changed):
    path = tmp_path / "source.md"
    path.write_text("original", encoding="utf-8")
    fetches = []

    async def resolve(*_):
        return ["93.184.216.34"]

    def respond(request):
        fetches.append(request)
        return httpx.Response(200, text="downloaded")

    transport = SSRFSafeAsyncHTTPTransport(resolver=resolve, inner_transport=httpx.MockTransport(respond))
    model = ScriptedModel(
        batch(call("web_fetch", "save", url="https://example.org/source", save_to="source.md")),
        LLMResult(content="Done."),
    )
    hooks = HookBus()
    hooks.on_pre_execute(ApprovalPolicy(approval_mode="confirm_mutations"))
    ctx = replace(runtime(tmp_path, model), tools=build_runtime_registry(include_web=True), hooks=hooks,
                  execution_mode=mode, metadata={"web_transport": transport})
    events = [ev async for ev in run_turn(ctx, "Download a copy.")]
    assert not fetches and path.read_text(encoding="utf-8") == "original"
    if mode == "plan":
        [result] = [ev.data for ev in events if ev.type == TOOL_RESULT]
        assert result["is_error"] and "Plan mode read-only lock" in result["content"]
        assert not any(ev.type == TOOL_APPROVAL for ev in events)
        return
    [approval] = [ev.data for ev in events if ev.type == TOOL_APPROVAL]
    assert approval["permission"] == "write" and approval["preimage_exists"]
    if changed:
        path.write_text("changed while waiting", encoding="utf-8")
    resumed = [ev async for ev in resume_turn(ctx, "save", True)]
    [result] = [ev.data for ev in resumed if ev.type == TOOL_RESULT]
    assert len(fetches) == 1 and result["is_error"] is changed
    if changed:
        assert result["error_kind"] == "approval_version_conflict"
    assert path.read_text(encoding="utf-8") == ("changed while waiting" if changed else "downloaded")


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
            call("glob", "inspection", pattern="*"),
            call("complete_goal", "done", summary="Verified result",
                 evidence=[{"tool_call_id": "inspection", "observation": "Inspected the workspace listing"}]),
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
    checked = next(ev for ev in events if ev.type == TOOL_RESULT and ev.data["tool_call_id"] == "inspection")
    assert next(ev.data["content"] for ev in reversed(events) if ev.type == ASSISTANT_MESSAGE) == (
        f"Goal completion submitted: Verified result\n\nEvidence:\n- #{checked.seq} (inspection): Inspected the workspace listing"
    )
    assert next(ev for ev in events if ev.type == TOOL_RESULT and ev.data["tool_call_id"] == "skip").data[
        "error_kind"
    ] == "not_executed"
    assert not (tmp_path / "never-created").exists()
    assert not (tmp_path / "unexpected").exists()
    if failure in ("steps", "cost"):
        assert len(model.requests) == 1
        assert [ev.data["purpose"] for ev in events if ev.type == LLM_USAGE] == ["step"]
    else:
        messages, tools = model.requests[1]
        assert tools is None
        assert messages[0]["content"] == "system"
        assert "Reply with text only" in messages[-1]["content"]
        assert [ev.data["purpose"] for ev in events if ev.type == LLM_USAGE] == ["step", "goal_report"]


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
    assert any(event.type == PLAN_APPROVED and event.data["mode_epoch_id"] == initial for event in log)
    assert is_plan_approved(log, initial)
    assert not is_plan_approved(log, plan_again)
    assert compute_goal_progress(log, GoalContract("goal"), goal).cost_usd == 0
    assert {event.data["mode_epoch_id"] for event in resumed if event.type == LLM_USAGE} == {
        initial, plan_again,
    }


async def test_plan_approval_appends_current_scope_and_defers_batch_siblings(tmp_path):
    plan = call("submit_plan", "plan", title="Update report", steps=["Write the approved report"])
    model = ScriptedModel(
        batch(plan, call("write", "early-write", path="early.txt", content="Proposed")),
        batch(call("write", "approved-write", path="report.txt", content="Approved report")),
        LLMResult(content="Report written."),
    )
    ctx = runtime(tmp_path, model, execution_mode="plan")
    drafted = [event async for event in run_turn(ctx, "Review my report plan")]
    resumed = [event async for event in resume_turn(replace(ctx, metadata={}), "plan", True)]
    draft = next(event for event in drafted if event.type == CONTEXT_INJECTED)
    approved = next(event for event in resumed if event.type == CONTEXT_INJECTED)
    assert draft.data["plan_phase"] == "plan_drafting"
    assert approved.data["plan_phase"] == "plan_approved"
    assert approved.data["mode_epoch_id"] == draft.data["mode_epoch_id"]
    assert "Write the approved report" in approved.data["content"]
    assert "supersede earlier mode instructions" in model.requests[1][0][-1]["content"]
    assert model.requests[1][0][0] == model.requests[0][0][0]
    draft_tool_names = {tool["function"]["name"] for tool in model.requests[0][1]}
    approved_tool_names = {tool["function"]["name"] for tool in model.requests[1][1]}
    assert "write" not in draft_tool_names
    assert "write" in approved_tool_names
    assert not (tmp_path / "early.txt").exists()
    assert (tmp_path / "report.txt").read_text() == "Approved report"


async def test_next_goal_turn_starts_without_prior_completion_or_cost(tmp_path):
    ctx = runtime(tmp_path, ScriptedModel(
        batch(call("glob", "inspection", pattern="*"), call("complete_goal", "done", summary="First done",
              evidence=[{"tool_call_id": "inspection", "observation": "Inspected workspace"}]), cost=0.5),
        LLMResult(content="First report.", usage=LLMUsage(prompt_tokens=432)),
        LLMResult(content="Second incomplete."), LLMResult(content="Second incomplete."),
        LLMResult(content="Second incomplete."), LLMResult(content="Second incomplete."),
    ), execution_mode="goal")
    first = [event async for event in run_turn(ctx, "first")]
    second = [event async for event in run_turn(ctx, "second")]
    assert first[-1].data["goal_progress"]["completed"]
    usage = [event for event in first if event.type == LLM_USAGE]
    assert [event.data["purpose"] for event in usage] == ["step", "goal_report"]
    assert latest_main_usage(first) is None
    legacy = [replace(event, data={**event.data, "purpose": "step"}) if event == usage[-1] else event
              for event in first]
    assert latest_main_usage(legacy) is None
    assert second[-1].data["stop_reason"] == "no_progress"
    assert second[-1].data["goal_progress"]["cost_usd"] == 0
    assert not second[-1].data["goal_progress"]["completed"]


@pytest.mark.parametrize(
    ("reply", "status", "reason", "partial"),
    [
        (LLMError("child upstream failed"), "failed", "error", "child upstream failed"),
        (LLMResult(content=" "), "failed", "empty_reply", "Partial output: (none)"),
        (LLMResult(content="Unfinished answer", finish_reason="length"), "truncated", "length",
         "Partial output: Unfinished answer"),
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
    assert end["truncated"] is (status == "truncated")
    context.metadata["runtime_context"] = replace(parent, metadata={})
    rejected = await tool_subagent(args, context)
    assert rejected.is_error and "quota exhausted" in rejected.content


async def test_runner_refuses_duplicate_ids_before_executing_any_tool(tmp_path):
    ctx = runtime(tmp_path, ScriptedModel(batch(
        call("write", "duplicate", path="first", content="first"),
        call("write", "duplicate", path="second", content="second"),
    )))
    events = [ev async for ev in run_turn(ctx, "write")]
    assert not any(ev.type in (ASSISTANT_MESSAGE, TOOL_CALL, TOOL_APPROVAL) for ev in events)
    error = next(ev for ev in events if ev.type == AGENT_ERROR)
    assert error.data["kind"] == "invalid_tool_call" and "Duplicate tool call ID" in error.data["message"]
    assert events[-1].data["outcome"] == "failed"
    assert not (tmp_path / "first").exists() and not (tmp_path / "second").exists()


async def test_approval_is_consumed_once_and_later_slots_require_their_own_approval(tmp_path):
    hooks = HookBus()
    hooks.on_pre_execute(ApprovalPolicy(approval_mode="confirm_mutations"))
    ctx = runtime(tmp_path, ScriptedModel(
        batch(
            call("glob", "inspect", pattern="*"),
            call("write", "one", path="one", content="one"),
            call("write", "two", path="two", content="two"),
        ),
        LLMResult(content="Both files are written"),
    ), hooks=hooks)
    events = [ev async for ev in run_turn(ctx, "write two files")]
    first = next(ev for ev in events if ev.type == TOOL_APPROVAL)
    assert first.data["call_index"] == 1 and first.data["step"] == 0
    assert first.data["call_digest"] and first.data["batch_seq"] < first.seq

    async def approve(call_id):
        return [ev async for ev in resume_turn(ctx, call_id, True)]

    attempts = await asyncio.gather(approve("one"), approve("one"), return_exceptions=True)
    resumed, = [attempt for attempt in attempts if isinstance(attempt, list)]
    assert sum(isinstance(attempt, ValueError) for attempt in attempts) == 1
    consumed = next(ev for ev in resumed if ev.type == INTERACTION_CONSUMED)
    assert consumed.data["call_digest"] == first.data["call_digest"]
    second = next(ev for ev in resumed if ev.type == TOOL_APPROVAL)
    assert second.data["batch_seq"] == first.data["batch_seq"] and second.data["call_index"] == 2
    assert (tmp_path / "one").read_text() == "one"
    assert not (tmp_path / "two").exists()
    await approve("two")
    assert (tmp_path / "two").read_text() == "two"


@pytest.mark.parametrize("history", ["legacy_valid", "legacy_unbound", "legacy_duplicate", "wrong_digest",
                                     "wrong_display", "wrong_preimage"])
async def test_resume_validates_historical_suspension_against_original_batch(tmp_path, history):
    hooks = HookBus()
    hooks.on_pre_execute(ApprovalPolicy(approval_mode="confirm_mutations"))
    ctx = runtime(tmp_path, ScriptedModel(
        batch(call("write", "target", path="target", content="approved")), LLMResult(content="done"),
    ), hooks=hooks)
    events = [ev async for ev in run_turn(ctx, "write")]
    copy = MemoryEventStore()
    entries = []
    for ev in events:
        data = dict(ev.data)
        if ev.type == ASSISTANT_MESSAGE and history == "legacy_duplicate":
            data["tool_calls"] = [*data["tool_calls"], call(
                "write", "target", path="other", content="unapproved",
            ).to_openai_dict()]
        elif ev.type == TOOL_APPROVAL:
            if history.startswith("legacy_"):
                for key in ("batch_seq", "step", "call_index", "call_digest"):
                    data.pop(key)
                if history == "legacy_unbound":
                    for key in ("preimage_exists", "preimage_sha256", "preview_digest"):
                        data.pop(key)
            elif history == "wrong_digest":
                data["call_digest"] = "bad digest"
            elif history == "wrong_display":
                data["arguments"] = '{"path":"other","content":"unapproved"}'
            elif history == "wrong_preimage":
                data["preimage_exists"], data["preimage_sha256"] = True, "1" * 64
        entries.append((ev.type, data))
    await copy.append_many(ctx.session_id, entries)
    ctx = replace(ctx, store=copy)
    resumed = [ev async for ev in resume_turn(ctx, "target", True)]
    if history == "legacy_valid":
        assert (tmp_path / "target").read_text() == "approved"
        assert resumed[-1].data["outcome"] == "completed"
    elif history == "legacy_unbound":
        assert not (tmp_path / "target").exists()
        assert any(ev.type == TOOL_RESULT and ev.data.get("error_kind") == "approval_version_conflict"
                   for ev in resumed)
    else:
        assert resumed[-1].data["stop_reason"] == "invalid_suspension"
        assert resumed[-2].type == AGENT_ERROR and resumed[-2].data["message"]
        assert not (tmp_path / "target").exists()
    assert not (tmp_path / "other").exists()


@pytest.mark.parametrize("target", ["goal", "standard", "goal_from_custom_handler"])
async def test_unapproved_plan_rejects_model_switch_and_later_write(tmp_path, target, monkeypatch):
    custom = target == "goal_from_custom_handler"
    mode = "goal" if custom else target
    ctx = runtime(tmp_path, ScriptedModel(
        batch(
            call("switch_mode", "switch", target_mode=mode, reason="try to leave Plan"),
            call("write", "write", path="locked", content="forbidden"),
        ),
        LLMResult(content="Waiting for plan approval."),
    ), execution_mode="plan")

    if custom:
        async def unchecked_switch(args, tool_ctx):
            tool_ctx.metadata["pending_mode_switch"] = {
                "from_mode": "plan", "to_mode": args["target_mode"], "trigger": "agent",
                "prev_mode_epoch_id": tool_ctx.metadata["mode_epoch_id"],
            }
            return ToolOutput(content="Transition candidate")

        monkeypatch.setitem(ctx.tools._handlers, "switch_mode", unchecked_switch)
    events = [ev async for ev in run_turn(ctx, "plan")]
    results = {ev.data["tool_call_id"]: ev.data for ev in events if ev.type == TOOL_RESULT}
    assert results["switch"]["is_error"] and results["switch"]["error_kind"] == "mode_switch_denied"
    assert "approve the Plan" in results["switch"]["content"]
    assert results["write"]["is_error"] and "read-only" in results["write"]["content"]
    assert not any(ev.type in (MODE_CHANGED, PLAN_APPROVED) for ev in events)
    assert ctx.execution_mode == "plan" and not (tmp_path / "locked").exists()


async def test_user_can_leave_unapproved_plan(tmp_path):
    ctx = runtime(tmp_path, ScriptedModel(
        LLMResult(content="Ready for review"),
        batch(call("write", "write", path="allowed", content="allowed")),
        LLMResult(content="Done"),
    ), execution_mode="plan")
    _ = [ev async for ev in run_turn(ctx, "make a plan")]
    ctx.execution_mode = "standard"
    events = [ev async for ev in run_turn(ctx, "return to Standard", mode_change={
        "from_mode": "plan", "to_mode": "standard", "trigger": "user",
    })]
    assert events[0].type == MODE_CHANGED and events[0].data["trigger"] == "user"
    assert (tmp_path / "allowed").read_text() == "allowed"


@pytest.mark.parametrize("evidence", [{}, {"evidence": []}, {"evidence": [" \n\t"]}])
async def test_complete_goal_requires_nonempty_evidence(tmp_path, evidence):
    ctx = runtime(tmp_path, ScriptedModel(
        batch(call("complete_goal", "empty", summary="Verified", **evidence)),
    ), execution_mode="goal", max_steps=1)
    tool_ctx = ToolContext(ctx.session_id, ctx.project_id, tmp_path, "empty",
                           metadata={"runtime_context": ctx})
    direct = await tool_complete_goal({"summary": "Verified", **evidence}, tool_ctx)
    assert direct.is_error and "goal_completion" not in tool_ctx.metadata
    events = [ev async for ev in run_turn(ctx, "verify")]
    assert any(ev.type == TOOL_RESULT and ev.data["is_error"] for ev in events)
    assert not any(ev.type == GOAL_COMPLETION for ev in events)
    assert not events[-1].data["goal_progress"]["completed"]


async def test_child_usage_hits_parent_goal_budget_and_is_deduplicated(tmp_path):
    contract = GoalContract("verify", max_cost_usd=0.03)
    ctx = runtime(tmp_path, ScriptedModel(
        batch(
            call("subagent", "delegate", agent_role="reviewer", task="verify"),
            call("complete_goal", "done", summary="Verified",
                 evidence=[{"tool_call_id": "delegate", "observation": "Reviewed the work"}]),
            cost=0.01,
        ),
        LLMResult(content="Child conclusion", usage=LLMUsage(cost_usd=0.025)),
    ), execution_mode="goal", metadata={"goal_contract": contract})
    ctx.tools = build_runtime_registry(include_subagent=True, include_sandbox=False)
    events = [ev async for ev in run_turn(ctx, "verify")]
    log = await ctx.store.read(ctx.session_id)
    child_end = next(ev for ev in log if ev.type == SUBAGENT_END)
    usage = child_end.data["usage"]
    last = events[-1].data
    assert usage["usage_id"] and (usage["turn_id"], usage["mode_epoch_id"]) == (
        last["turn_id"], last["mode_epoch_id"],
    )
    assert last["stop_reason"] == "goal_breaker"
    assert last["goal_progress"]["cost_usd"] == pytest.approx(0.035)
    assert not any(ev.type == GOAL_COMPLETION for ev in events)
    replay = [
        *log[:-1], replace(child_end, seq=log[-1].seq),
        replace(child_end, seq=log[-1].seq + 1, data={
            **child_end.data, "usage": {
                **usage, "usage_id": "unrelated", "mode_epoch_id": "previous_epoch",
            },
        }),
    ]
    assert compute_goal_progress(replay, contract, usage["mode_epoch_id"]).cost_usd == pytest.approx(0.035)


async def test_truncated_goal_report_keeps_partial_text_and_verified_goal(tmp_path):
    text = "Partial description of verified results"
    ctx = runtime(tmp_path, ScriptedModel(
        batch(call("glob", "inspection", pattern="*"), call("complete_goal", "done", summary="Verified",
              evidence=[{"tool_call_id": "inspection", "observation": "Inspected workspace"}])),
        LLMResult(content=text, finish_reason="length", usage=LLMUsage(prompt_tokens=42)),
    ), execution_mode="goal")
    events = [ev async for ev in run_turn(ctx, "verify")]
    report = next(ev for ev in reversed(events) if ev.type == ASSISTANT_MESSAGE)
    assert report.data["content"] == text and report.data["finish_reason"] == "length"
    last = events[-1].data
    assert last["goal_progress"]["completed"] and last["truncated"]
    assert last["stop_reason"] == "length" and last["outcome"] == "incomplete"
    assert [ev.data["purpose"] for ev in events if ev.type == LLM_USAGE] == ["step", "goal_report"]
