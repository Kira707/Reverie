"""B2.2 regressions for request budgeting, recovery, snapshot replay, and billing."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from decimal import Decimal
from functools import partial

import pytest
from sqlalchemy import select

from backend.core.config import Settings
from backend.core.database import Base, DatabaseManager
from backend.models import Project, Session, UsageLedger, User, UserQuota
from backend.reverie_runtime.context import RuntimeContext
from backend.reverie_runtime.context_engine.injector import ContextInjectionEngine
from backend.reverie_runtime.context_engine.presets import LorebookEntry
from backend.reverie_runtime.events import (
    AGENT_ERROR, ASSISTANT_MESSAGE, COMPACTION_SUMMARY, CONFIG_SNAPSHOT, CONTEXT_INJECTED,
    LLM_USAGE, STEP_START, TOOL_RESULT, TURN_END, TURN_ROLLED_BACK, USER_MESSAGE,
    context_content_hash, make_llm_usage_data,
)
from backend.reverie_runtime.llm.profiles import match_model_profile
from backend.reverie_runtime.llm.types import LLMDelta, LLMError, LLMResult, LLMUsage
from backend.reverie_runtime.loop.hooks import HookBus
from backend.reverie_runtime.loop.runner import run_turn
from backend.reverie_runtime.session.compaction import HANDOFF_SECTIONS
from backend.reverie_runtime.session.compaction import (
    conservative_tokens, estimate_prompt_tokens, request_size,
)
from backend.reverie_runtime.session.memory_store import MemoryEventStore
from backend.reverie_runtime.session.projection import (
    ORPHAN_TOOL_RESULT_PLACEHOLDER, build_structured_prompt_view, build_turn_trace, derive_messages,
)
from backend.reverie_runtime.tools.registry import ToolRegistry
from backend.services.pg_event_store import PgEventStore
from backend.services.quota_service import QuotaService
from backend.services.session_service import SessionService


class Model:
    model_id = "fixture-model"
    context_window = 16_000

    def __init__(self, failures=0, semantic=False):
        self.failures = failures
        self.semantic = semantic
        self.requests = []
        self.summaries = []

    async def stream(self, messages, tools=None, overrides=None):
        self.requests.append((messages, tools or []))
        if len(self.requests) <= self.failures:
            if self.semantic:
                yield LLMDelta(tool_delta=True)
            raise LLMError("upstream context exceeded", kind="context_overflow")
        yield LLMDelta(result=LLMResult(content="Finished", usage=LLMUsage(prompt_tokens=200)))

    async def complete(self, messages, max_tokens=2048):
        self.summaries.append(messages)
        return LLMResult(
            content="\n\n".join(f"## {section}\nEarlier tools established the required facts." for section in HANDOFF_SECTIONS),
            usage=LLMUsage(prompt_tokens=200, completion_tokens=15, cost_usd=0.02),
        )


def context(tmp_path, model):
    return RuntimeContext(
        session_id="test", project_id="project", workspace_root=tmp_path,
        store=MemoryEventStore(), model=model, tools=ToolRegistry(), system_prompt="Frozen prefix",
    )


def batch(call_id, body, *, arguments="{}", open_call=None):
    calls = [{"id": call_id, "name": "probe", "arguments": arguments}]
    if open_call:
        calls.append({"id": open_call, "name": "probe"})
    return [
        (ASSISTANT_MESSAGE, {"tool_calls": calls}),
        (TOOL_RESULT, {"tool_call_id": call_id, "name": "probe", "content": body}),
    ]


async def test_estimator_uses_only_successful_main_usage_and_counts_new_unicode(tmp_path):
    ctx = context(tmp_path, Model())
    tools = [{"function": {"name": "test", "description": "x" * 300}}]
    request = await ctx.store.append_many(ctx.session_id, [
        (CONFIG_SNAPSHOT, {"system_prompt": "prefix", "effective_tools": tools}),
        (USER_MESSAGE, {"content": "Earlier request"}),
    ])
    request_seq = request[-1].seq
    await ctx.store.append_many(ctx.session_id, [
        (LLM_USAGE, {"prompt_tokens": 600, "purpose": "step", "request_seq": request_seq}),
        (LLM_USAGE, {"prompt_tokens": 8_000, "purpose": "step", "failed": True}),
        (LLM_USAGE, {"prompt_tokens": 9_000, "purpose": "compaction"}),
        (LLM_USAGE, {"prompt_tokens": 10_000, "purpose": "subagent"}),
        (ASSISTANT_MESSAGE, {"content": "reply"}),
        (USER_MESSAGE, {"content": "\u5b57" * 100, "attachments": [{"name": "evidence.pdf"}]}),
        (CONTEXT_INJECTED, {"source": "skill", "key": "s", "content": "New instructions"}),
    ])
    log = await ctx.store.read(ctx.session_id)
    messages = derive_messages(log)
    assert conservative_tokens("\u5b57" * 100) == 144
    assert estimate_prompt_tokens(log, messages, tools) == 600 + request_size(messages[2:], [])
    changed_tools = [*tools, {"function": {"name": "another"}}]
    assert estimate_prompt_tokens(log, messages, changed_tools) == 600 + request_size(messages[2:], changed_tools)
    await ctx.store.append(ctx.session_id, COMPACTION_SUMMARY, {
        "covers_to_seq": request_seq, "summary": "summary",
    })
    compacted = await ctx.store.read(ctx.session_id)
    projected = derive_messages(compacted)
    assert estimate_prompt_tokens(compacted, projected, tools) == request_size(projected, tools)


@pytest.mark.parametrize("semantic, failures, calls", [(False, 1, 2), (False, 2, 2), (True, 1, 1)])
async def test_overflow_retry_only_once_before_first_increment(tmp_path, semantic, failures, calls):
    model = Model(failures=failures, semantic=semantic)
    ctx = context(tmp_path, model)
    hooks = HookBus()

    async def seed(runtime, _text):
        await runtime.store.append_many(runtime.session_id, [
            *batch("older", "Older " * 900), *batch("latest", "Recent " * 900),
        ])
        return []

    hooks.on_pre_turn(seed)
    ctx.hooks = hooks
    events = [ev async for ev in run_turn(ctx, "Keep this task")]
    assert len(model.requests) == calls
    assert sum(ev.type == STEP_START for ev in events) == 1
    assert events[-1].type == TURN_END
    assert events[-1].data["stop_reason"] == ("stop" if failures == 1 and not semantic else "error")
    if calls == 2:
        assert request_size(*model.requests[1]) < request_size(*model.requests[0])
        assert model.requests[1][0][-1]["content"] == "Recent " * 900
        assert [ev.data["tier"] for ev in events if ev.type == COMPACTION_SUMMARY] == ["l1"]
    else:
        assert not any(ev.type == COMPACTION_SUMMARY for ev in events)


async def test_overflow_without_smaller_request_fails_without_replay(tmp_path):
    model = Model(failures=1)
    ctx = context(tmp_path, model)
    events = [ev async for ev in run_turn(ctx, "Task with no history")]
    assert len(model.requests) == 1
    error = next(ev for ev in events if ev.type == AGENT_ERROR)
    assert error.data["kind"] == "context_overflow"
    assert "No smaller request" in error.data["message"]


async def test_hard_limit_summarizes_inside_turn_and_keeps_pairs_and_user(tmp_path):
    model = Model()
    model.context_window = 5_000
    model.profile = replace(match_model_profile(model.model_id), default_request_output_tokens=512)
    ctx = context(tmp_path, model)
    hooks = HookBus()

    async def seed(runtime, _text):
        await runtime.store.append_many(runtime.session_id, [
            *batch("old", "Old " * 1600, arguments='{"payload":"' + "x" * 17000 + '"}'),
            *batch("kept", "Recent"),
            *batch("partial", "Paired result", open_call="pending"),
        ])
        return []

    hooks.on_pre_turn(seed)
    ctx.hooks = hooks
    events = [ev async for ev in run_turn(ctx, "Exact original user task")]
    assert events[-1].data["stop_reason"] == "stop"
    assert len(model.requests) == len(model.summaries) == 1
    assert [ev.data["tier"] for ev in events if ev.type == COMPACTION_SUMMARY] == ["l1", "l2"]
    messages = model.requests[0][0]
    assert messages[0] == {"role": "system", "content": "Frozen prefix"}
    assert sum(message["content"] == "Exact original user task" for message in messages) == 1
    assert "Exact original user task" not in model.summaries[0][-1]["content"]
    assert [
        (message["tool_call_id"], message["content"]) for message in messages if message["role"] == "tool"
    ] == [("kept", "Recent"), ("partial", "Paired result"), ("pending", ORPHAN_TOOL_RESULT_PLACEHOLDER)]
    assert [ev.data["purpose"] for ev in events if ev.type == LLM_USAGE] == ["compaction", "step"]


async def test_emergency_summary_restores_a_covered_injection_before_retry(tmp_path):
    model = Model(failures=1)
    ctx = context(tmp_path, model)
    hooks = HookBus()
    lore = LorebookEntry(key="reference", keywords=(), content="Always verify the source.", always_inject=True)

    async def seed(runtime, _text):
        await runtime.store.append_many(runtime.session_id, [
            (CONTEXT_INJECTED, {"source": "lorebook", "key": lore.key, "content": lore.content}),
            *batch("old", "Short result", arguments='{"argument":"' + "x" * 8000 + '"}'),
            *batch("recent", "Retained result"),
        ])
        return []

    hooks.on_pre_turn(seed)
    hooks.on_pre_turn(ContextInjectionEngine(skills_dir=None, lorebook_entries=[lore]))
    ctx.hooks = hooks
    events = [ev async for ev in run_turn(ctx, "Confirm the reference")]
    assert events[-1].data["stop_reason"] == "stop"
    assert [ev.data["tier"] for ev in events if ev.type == COMPACTION_SUMMARY] == ["l2"]
    assert [ev.data["content_hash"] for ev in events if ev.type == CONTEXT_INJECTED] == [
        context_content_hash(lore.content),
    ]
    assert len(model.requests) == 2
    for messages, _ in model.requests:
        assert sum(lore.content in (message["content"] or "") for message in messages) == 1
    assert request_size(*model.requests[1]) < request_size(*model.requests[0])


async def test_context_versions_revocation_rollback_and_compaction(tmp_path):
    ctx = context(tmp_path, Model())
    item = LorebookEntry(key="guide", content="v1", keywords=("trigger",))

    async def apply(entry, text="trigger"):
        engine = ContextInjectionEngine(skills_dir=None, lorebook_entries=[entry])
        data = await engine(ctx, text)
        await ctx.store.append_many(ctx.session_id, [(CONTEXT_INJECTED, payload) for payload in data])
        return data

    await ctx.store.append_many(ctx.session_id, [
        (CONFIG_SNAPSHOT, {"system_prompt": "Frozen prefix"}),
        (CONTEXT_INJECTED, {"source": "lorebook", "key": "guide", "content": "v1"}),
    ])
    assert await apply(item) == []
    updated = replace(item, content="v2")
    user = await ctx.store.append(ctx.session_id, USER_MESSAGE, {"content": "unrelated"})
    assert (await apply(updated, "unrelated"))[0]["content_hash"] == context_content_hash("v2")
    await ctx.store.append(ctx.session_id, TURN_ROLLED_BACK, {"target_user_seq": user.seq})
    assert (await apply(updated))[0]["content"] == "v2"
    disabled = replace(updated, enabled=False)
    assert (await apply(disabled))[0]["revoked"]
    assert await apply(disabled) == []
    messages = derive_messages(await ctx.store.read(ctx.session_id))
    assert messages[0]["content"] == "Frozen prefix"
    assert "revoked lorebook:guide" in messages[-1]["content"]
    log = await ctx.store.read(ctx.session_id)
    await ctx.store.append(ctx.session_id, COMPACTION_SUMMARY, {
        "covers_to_seq": log[-1].seq, "summary": "compressed",
    })
    assert (await apply(updated))[0]["content"] == "v2"


async def test_inspector_uses_ordered_request_snapshot_and_reports_legacy_unknown(tmp_path):
    ctx = context(tmp_path, Model())
    legacy = await ctx.store.append(ctx.session_id, CONFIG_SNAPSHOT, {"tools_hash": "old"})
    assert build_structured_prompt_view([legacy])["schema_status"] == "unavailable"
    assert build_structured_prompt_view([legacy])["effective_tools"] == []
    tools = [{"function": {"name": name}} for name in ["zeta", "alpha"]]
    req = await ctx.store.append_many(ctx.session_id, [
        (USER_MESSAGE, {"content": "first"}),
        (CONFIG_SNAPSHOT, {"effective_tools": tools, "model_id": "actual", "context_window": 16_000}),
    ])
    await ctx.store.append_many(ctx.session_id, [
        (ASSISTANT_MESSAGE, {"content": "first response"}),
        (LLM_USAGE, {"prompt_tokens": 50, "request_seq": req[-1].seq}),
        (CONFIG_SNAPSHOT, {"effective_tools": [], "model_id": "later", "context_window": 8000}),
        (USER_MESSAGE, {"content": "second"}),
    ])
    log = await ctx.store.read(ctx.session_id)
    trace = build_turn_trace(log, 0)
    assert trace["model_id"] == "actual"
    assert trace["schema_status"] == "available"
    assert trace["effective_tools"] == tools
    assert any(block["kind"] == "tools_schema" for block in trace["blocks"])
    view = build_structured_prompt_view(log)
    assert view["schema_status"] == "available" and view["effective_tools"] == []


async def test_usage_ledger_and_quota_commit_together_and_clones_deduplicate(tmp_path):
    manager = DatabaseManager.from_url(f"sqlite+aiosqlite:///{(tmp_path / 'usage.sqlite').as_posix()}")
    try:
        async with manager.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with manager.session_factory() as db:
            user = User(username="billing", email="billing@example.test", password_hash="fixture")
            db.add(user)
            await db.flush()
            project = Project(owner_id=user.id, name="Billing")
            db.add(project)
            await db.flush()
            root = Session(project_id=project.id, user_id=user.id)
            db.add(root)
            await db.flush()
            child = Session(project_id=project.id, user_id=user.id, parent_id=root.id)
            db.add(child)
            await db.commit()
            user_id, root_id, child_id = user.id, root.id, child.id

        quota = QuotaService(Settings(env="test", data_dir=tmp_path))
        record = partial(quota.record_usage, user_id=user_id, is_byok=False)
        result = LLMResult(content="x", usage=LLMUsage(prompt_tokens=100, completion_tokens=10, cost_usd=0.125))
        call = make_llm_usage_data(result, model_id="fixture-model", turn_id="t", purpose="subagent")

        async def insert():
            async with manager.session_factory() as db:
                inserted = await record(db, child_id, call)
                await db.commit()
                return inserted

        assert sorted(await asyncio.gather(insert(), insert())) == [False, True]
        store = PgEventStore(manager.session_factory, record_usage=record)
        await store.append(str(child_id), LLM_USAGE, call)
        fork_boundary = await store.append(str(child_id), ASSISTANT_MESSAGE, {"content": "x"})
        byok = PgEventStore(
            manager.session_factory, record_usage=partial(quota.record_usage, user_id=user_id, is_byok=True),
        )
        manual = make_llm_usage_data(result, model_id="fixture-model", turn_id="manual", purpose="compaction")
        await byok.append(str(root_id), LLM_USAGE, manual)
        service = SessionService(store)
        async with manager.session_factory() as db:
            await service.duplicate_session(db, user_id, child_id)
            await service.fork_session(db, user_id, child_id, at_seq=fork_boundary.seq)
            root = await db.get(Session, root_id)
            usage, _, own_tokens, _, _ = await service._collect_session_metrics(db, user_id, root)
            assert usage.total_tokens == 220 and own_tokens == 110
            assert usage.child_session_count == 3
            assert (await db.get(UserQuota, user_id)).quota_usd_used == Decimal("0.125000")
            ledger = {row.usage_id: row for row in (await db.scalars(select(UsageLedger))).all()}
            assert set(ledger) == {call["usage_id"], manual["usage_id"]}
            assert ledger[call["usage_id"]].root_session_id == root_id
            assert ledger[call["usage_id"]].session_id == child_id
            assert ledger[manual["usage_id"]].is_byok

        # A rolled-back caller transaction leaves neither a ledger row nor a quota change.
        rolled_back = make_llm_usage_data(result, model_id="fixture-model", turn_id="t2", purpose="step")
        async with manager.session_factory() as db:
            assert await record(db, root_id, rolled_back)
            await db.rollback()
        async with manager.session_factory() as db:
            assert await db.get(UsageLedger, rolled_back["usage_id"]) is None
            assert (await db.get(UserQuota, user_id)).quota_usd_used == Decimal("0.125000")
    finally:
        await manager.engine.dispose()
