from __future__ import annotations

import asyncio
import sys
import uuid

import pytest
from sqlalchemy import select

from backend.models import MessageFeedback, Session, User, UsageLedger
from backend.core.errors import NotFoundError
from backend.reverie_runtime.events import (
    ASSISTANT_MESSAGE, CONTEXT_INJECTED, GOAL_COMPLETION, SUBAGENT_END, SUBAGENT_START,
    TOOL_CALL, TOOL_RESULT, TURN_END, TURN_ROLLED_BACK,
)
from backend.reverie_runtime.llm.types import LLMDelta, LLMResult, LLMUsage
from backend.reverie_runtime.loop.interrupt import InterruptController
from backend.reverie_runtime.loop.runner import run_turn
from backend.reverie_runtime.protocols import ToolContext
from backend.reverie_runtime.sandbox import LocalRestrictedSandbox
from backend.reverie_runtime.tools.builtin.subagent import SubagentBudget, tool_subagent
from backend.reverie_runtime.tools.builtin.workflow import tool_complete_goal
from backend.reverie_runtime.tools.registry import build_runtime_registry
from backend.schemas.feedback import FeedbackCreate
from backend.schemas.sessions import SessionUpdate
from backend.services.session_service import SessionService
from test_b41_autonomy import ScriptedModel, batch, call, runtime
from test_r2_backend_audit import finish_turn, gateway

pytestmark = pytest.mark.asyncio


async def test_goal_references_bind_to_successful_observations_in_current_visible_turn(tmp_path):
    ctx = runtime(tmp_path, ScriptedModel(), execution_mode="goal", metadata={"turn_id": "current"})
    tool_ctx = ToolContext(ctx.session_id, ctx.project_id, tmp_path, "complete", metadata={"runtime_context": ctx})
    entries = await ctx.store.append_many(ctx.session_id, [
        (TOOL_RESULT, {"turn_id": turn, "tool_call_id": ref, "name": name, "is_error": error})
        for turn, ref, name, error in [
            ("prior", "old", "read", False), ("current", "failed", "read", True),
            ("current", "mutated", "write", False), ("current", "reverted", "read", False),
        ]
    ])
    await ctx.store.append(ctx.session_id, TURN_ROLLED_BACK, {"target_user_seq": entries[-1].seq})
    _, valid = await ctx.store.append_many(ctx.session_id, [
        (TOOL_CALL, {"turn_id": "current", "tool_call_id": "checked", "name": "read", "arguments": "{}"}),
        (TOOL_RESULT, {"turn_id": "current", "tool_call_id": "checked", "name": "read",
                       "is_error": False, "content": "A concrete source observation"}),
    ])
    for ref in ["old", "failed", "mutated", "reverted", "invented"]:
        output = await tool_complete_goal({"summary": "done", "evidence": [
            {"tool_call_id": ref, "observation": "Observed evidence"},
        ]}, tool_ctx)
        assert output.is_error
    mismatched = await tool_complete_goal({"summary": "done", "evidence": [
        {"event_seq": valid.seq, "tool_call_id": "old", "observation": "Observed evidence"},
    ]}, tool_ctx)
    assert mismatched.is_error and "goal_completion" not in tool_ctx.metadata
    accepted = await tool_complete_goal({"summary": "done", "evidence": [
        {"event_seq": valid.seq, "observation": "Inspected the source"},
    ]}, tool_ctx)
    assert not accepted.is_error
    assert tool_ctx.metadata["goal_completion"]["evidence"] == [
        {"event_seq": valid.seq, "tool_call_id": "checked", "tool_name": "read", "observation": "Inspected the source"},
    ]


@pytest.mark.parametrize("kind", ["source", "documentation", "checked", "no_sandbox", "read_only", "late_write"])
async def test_standard_write_reminder_once_with_exemptions(tmp_path, kind):
    filename = "notes.md" if kind == "documentation" else "module.py"
    steps = [batch(call("write", "wrote", path=filename, content="value = 1\n"))]
    if kind == "read_only":
        steps = [batch(call("glob", "look", pattern="*"))]
    if kind in {"checked", "late_write"}:
        steps.append(batch(call("run_command", "verify", argv=[sys.executable, "-m", "py_compile", filename])))
    if kind == "late_write":
        steps.append(batch(call("edit", "changed", path=filename, old_text="value = 1", new_text="value = 2")))
    steps.extend([LLMResult("Work done"), LLMResult("Final reply")])
    model = ScriptedModel(*steps)
    ctx = runtime(tmp_path, model, sandbox=None if kind == "no_sandbox" else LocalRestrictedSandbox(tmp_path))
    ctx.tools = build_runtime_registry()
    events = [event async for event in run_turn(ctx, "Complete the task")]
    reminders = [event for event in events if event.type == CONTEXT_INJECTED and event.data.get("dedupe_key")]
    assert len(reminders) == (1 if kind in {"source", "late_write"} else 0)
    if kind in {"checked", "late_write"}:
        assert any(event.type == TOOL_RESULT and event.data.get("tool_call_id") == "verify"
                   and not event.data["is_error"] for event in events)
    assert events[-1].data["stop_reason"] == "stop"
    assert all(messages[0] == model.requests[0][0][0] for messages, _ in model.requests)


class PairedModel:
    model_id = "synthetic-model"
    context_window = 100_000

    def __init__(self, both_block=False):
        self.tasks = set()
        self.overlapped = asyncio.Event()
        self.closed = set()
        self.both_block = both_block

    async def stream(self, messages, tools=None, **kwargs):
        task = next(message["content"] for message in messages if message["role"] == "user")
        if task == "Delegate":
            if any(message["role"] == "tool" for message in messages):
                yield LLMDelta(result=LLMResult("Parent used the available evidence."))
            else:
                yield LLMDelta(result=batch(
                    call("subagent", "explore", agent_role="explore", task="Inspect sources"),
                    call("subagent", "review", agent_role="review", task="Review boundaries"),
                    call("subagent", "third", agent_role="review", task="Do a third task"),
                ))
            return
        names = {entry["function"]["name"] for entry in tools or ()}
        assert names == {"glob", "grep", "read"}
        self.tasks.add(task)
        if len(self.tasks) == 2:
            self.overlapped.set()
        try:
            await self.overlapped.wait()
            if task == "Review boundaries" or self.both_block:
                await asyncio.Future()
            yield LLMDelta(result=LLMResult("Inspected independent sources.", usage=LLMUsage(total_tokens=120)))
        finally:
            self.closed.add(task)


@pytest.mark.parametrize("cancel", [False, True])
async def test_subagents_run_in_parallel_preserve_success_and_cascade_stop(tmp_path, cancel):
    model = PairedModel(both_block=cancel)
    ctx = runtime(tmp_path, model, interrupt=InterruptController(), metadata={
        "subagent_budget": SubagentBudget(timeout_s=1.0),
    })
    ctx.tools = build_runtime_registry(include_subagent=True)

    async def collect():
        return [event async for event in run_turn(ctx, "Delegate")]

    job = asyncio.create_task(collect())
    try:
        await asyncio.wait_for(model.overlapped.wait(), 2)
        if cancel:
            ctx.interrupt.request("parent_stop")
        await asyncio.wait_for(job, 2)
    finally:
        if not job.done():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
    log = await ctx.store.read(ctx.session_id)
    assert model.tasks == model.closed == {"Inspect sources", "Review boundaries"}
    starts = {event.data["call_id"]: event.data for event in log if event.type == SUBAGENT_START}
    ends = {event.data["call_id"]: event.data for event in log if event.type == SUBAGENT_END}
    assert set(starts) == set(ends) == {"explore", "review"}
    assert len({start["batch_seq"] for start in starts.values()}) == 1
    if cancel:
        assert log[-1].data["outcome"] == "interrupted"
        assert all(end["status"] == "interrupted" for end in ends.values())
    else:
        assert ends["explore"]["summary"]["complete"] and ends["explore"]["usage"]["total_tokens"] == 120
        assert ends["review"]["status"] == "timed_out"
        assert any(event.type == TOOL_RESULT and event.data["tool_call_id"] == "third"
                   and event.data["error_kind"] == "not_executed" for event in log)
    for start in starts.values():
        assert any(event.type == TURN_END for event in await ctx.store.read(start["child_session_id"]))


@pytest.mark.parametrize("budget", [SubagentBudget(max_spawns_per_session=1), SubagentBudget(max_session_steps=7)])
async def test_two_branch_reservation_is_all_or_nothing(tmp_path, budget):
    ctx = runtime(tmp_path, PairedModel(), metadata={"subagent_budget": budget})
    ctx.tools = build_runtime_registry(include_subagent=True)
    events = [event async for event in run_turn(ctx, "Delegate")]
    assert not any(event.type == SUBAGENT_START for event in await ctx.store.read(ctx.session_id))
    assert sum(event.type == TOOL_RESULT and event.data.get("error_kind") == "subagent_budget"
               for event in events) == 2


async def test_overlapping_direct_spawns_share_parent_reservations(tmp_path):
    configured = SubagentBudget(max_spawns_per_session=1)
    ctx = runtime(tmp_path, ScriptedModel(LLMResult("Inspected.")), metadata={"subagent_budget": configured})
    gate = asyncio.Event()
    called = asyncio.Event()

    async def create_child(_role, _title):
        called.set()
        await gate.wait()
        return "child"

    ctx.metadata["child_session_creator"] = create_child
    args = {"agent_role": "explore", "task": "Inspect"}
    first = asyncio.create_task(tool_subagent(args, ToolContext(
        ctx.session_id, ctx.project_id, tmp_path, "first", metadata={"runtime_context": ctx},
    )))
    try:
        await asyncio.wait_for(called.wait(), 1)
        second = await asyncio.wait_for(tool_subagent(args, ToolContext(
            ctx.session_id, ctx.project_id, tmp_path, "second", metadata={"runtime_context": ctx},
        )), 1)
        assert second.error_kind == "subagent_budget"
    finally:
        gate.set()
        assert not (await first).is_error


async def test_gateway_followup_to_child_cannot_restore_mutating_tools(tmp_path):
    model = ScriptedModel(
        batch(call("subagent", "delegate", agent_role="review", task="Inspect")),
        LLMResult("Inspected."),
        LLMResult("Received child report."),
        batch(call("write", "write-attempt", path="restricted.txt", content="must not be written")),
        LLMResult("Reported read-only limitation."),
    )
    async with gateway(tmp_path, model) as (db, manager, store, owner, [parent]):
        await finish_turn(manager, parent, await manager.start_turn(user_id=owner, session_id=parent, content="Delegate"))
        async with db.session_factory() as tx:
            child = await tx.scalar(select(Session).where(Session.parent_id == parent))
        cursor = await manager.start_turn(user_id=owner, session_id=child.id, content="Continue", mode="goal")
        await finish_turn(manager, child.id, cursor)
        outcome = await store.read(str(child.id), after_seq=cursor)
        rejected = next(event for event in outcome if event.type == TOOL_RESULT and event.data.get("tool_call_id") == "write-attempt")
        assert rejected.data["is_error"] and "Subagent policy denied" in rejected.data["content"]
        assert {schema["function"]["name"] for schema in model.requests[-1][1]} == {"glob", "grep", "read"}
        assert not (manager.workspace_dir(child.project_id) / "restricted.txt").exists()
        async with db.session_factory() as tx:
            persisted = await tx.get(Session, child.id)
            assert persisted.mode == "standard"


class TitleModel(ScriptedModel):
    def __init__(self):
        super().__init__(LLMResult("Concluding reply."), LLMResult("Another final reply."))
        self.calls = asyncio.Queue()
        self.release = asyncio.Event()

    async def complete(self, messages, max_tokens=2048, overrides=None):
        await self.calls.put(messages)
        await self.release.wait()
        return LLMResult('“Polished workspace title!”', usage=LLMUsage(total_tokens=12))


async def test_title_polish_is_stateless_and_manual_rename_wins(tmp_path):
    model = TitleModel()
    async with gateway(tmp_path, model, sessions=2) as (db, manager, store, owner, [first, second]):
        manager._settings.session_title_polish = True
        for sid, manual in [(first, True), (second, False)]:
            model.release.clear()
            request = "Identify the workspace boundaries"
            cursor = await manager.start_turn(user_id=owner, session_id=sid, content=request)
            await finish_turn(manager, sid, cursor)
            messages = await asyncio.wait_for(model.calls.get(), 2)
            assert [message["role"] for message in messages] == ["system", "user"]
            assert messages[-1]["content"] == request
            if manual:
                async with db.session_factory() as tx:
                    row = await tx.get(Session, sid)
                    assert row.title == request
                    await SessionService(store).update_session(tx, owner, sid, SessionUpdate(title="Manually chosen"))
            model.release.set()
            await asyncio.gather(*tuple(manager._memory_tasks))
            async with db.session_factory() as tx:
                row = await tx.get(Session, sid)
                assert row.title == ("Manually chosen" if manual else "Polished workspace title")
                ledger = await tx.scalar(select(UsageLedger).where(UsageLedger.session_id == sid, UsageLedger.purpose == "title"))
                assert ledger is not None
            assert all(event.data.get("purpose") != "title" for event in await store.read(str(sid)))


async def test_feedback_binds_reply_is_idempotent_and_export_redacts(tmp_path):
    from backend.routers.sessions import record_feedback

    model = ScriptedModel(LLMResult("First reply"), LLMResult("Second reply"))
    async with gateway(tmp_path, model) as (db, manager, store, owner, [sid]):
        for request in ("First question", "Second question"):
            await finish_turn(manager, sid, await manager.start_turn(user_id=owner, session_id=sid, content=request))
        first, second = [event for event in await store.read(str(sid)) if event.type == ASSISTANT_MESSAGE]
        service = SessionService(store)
        payload = FeedbackCreate(turn_id=first.data["turn_id"], head_seq=first.seq,
                                 category="fact_or_citation", expectation="Private expectation text")
        async with db.session_factory() as tx:
            user = await tx.get(User, owner)
            assert (await record_feedback(sid, payload, user, tx, service)).recorded
            assert (await record_feedback(sid, payload, user, tx, service)).recorded
            report = (await tx.scalars(select(MessageFeedback))).one()
            assert (report.owner_id, report.session_id, report.turn_id, report.head_seq) == (owner, sid, payload.turn_id, first.seq)
            assert report.expectation == payload.expectation
            redacted = await service.export_redacted_feedback(tx, 0, 50)
            assert redacted.items[0].category == payload.category
            exported = redacted.model_dump_json()
            assert all(value not in exported for value in (str(owner), str(sid), payload.turn_id, payload.expectation, "First reply"))
            with pytest.raises(NotFoundError):
                await service.record_feedback(tx, owner, sid, payload.model_copy(update={"head_seq": second.seq}))
            with pytest.raises(NotFoundError):
                await service.record_feedback(tx, uuid.uuid4(), sid, payload)


async def test_feedback_updates_same_reply_and_restores_current_receipt_in_session_detail(tmp_path):
    model = ScriptedModel(LLMResult("Completed report."))
    async with gateway(tmp_path, model) as (db, manager, store, owner, [sid]):
        await finish_turn(manager, sid, await manager.start_turn(user_id=owner, session_id=sid, content="Report"))
        reply = next(event for event in await store.read(str(sid)) if event.type == ASSISTANT_MESSAGE)
        service = SessionService(store)
        payload = FeedbackCreate(turn_id=reply.data["turn_id"], head_seq=reply.seq,
                                 category="delivery_quality", expectation="Include a table.")
        async with db.session_factory() as tx:
            original = await service.record_feedback(tx, owner, sid, payload)
        async with db.session_factory() as tx:
            assert await service.record_feedback(tx, owner, sid, payload) == original
            updated = await service.record_feedback(tx, owner, sid, payload.model_copy(update={
                "category": "fact_or_citation", "expectation": "Include a source for each value.",
            }))
            assert updated.feedback_id == original.feedback_id and updated.expectation != original.expectation
        async with db.session_factory() as tx:
            detail = await service.get_session_detail(tx, owner, sid, turn_manager=manager, coordinator=manager._coordinator)
            assert detail.feedback == [updated]
            assert len((await tx.scalars(select(MessageFeedback))).all()) == 1
