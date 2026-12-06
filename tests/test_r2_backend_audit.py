"""Gateway regressions for platform-call admission, mode projection and cooperative stops."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import anyio
import mcp
import pytest
from mcp.client import sse
from sqlalchemy import select

from backend.core.config import Settings
from backend.core.database import DatabaseManager
from backend.core.redis import InMemoryCoordinator
from backend.main import create_app
from backend.models import Project, Session, UsageLedger, User, UserQuota
from backend.reverie_runtime.events import AGENT_ERROR, AGENT_INTERRUPT, CONTEXT_INJECTED, TURN_END
from backend.reverie_runtime.llm.profiles import match_model_profile
from backend.reverie_runtime.llm.types import LLMDelta, LLMError, LLMResult, LLMToolCall, LLMUsage
from backend.reverie_runtime.session.compaction import HANDOFF_SECTIONS
from backend.reverie_runtime.session.projection import derive_messages
from backend.reverie_runtime.tools import MCPServerConfig


class ScriptedModel:
    model_id = "deepseek-chat"
    context_window = 128_000

    def __init__(self, steps, *, block_call=None):
        self.steps = iter(steps)
        self.requests = []
        self.summaries = []
        self.block_call = block_call
        self.blocked = asyncio.Event()
        self.release = asyncio.Event()
        self.closed = asyncio.Event()

    async def stream(self, messages, tools=None, overrides=None):
        self.requests.append(messages)
        if len(self.requests) == self.block_call:
            self.blocked.set()
            try:
                await self.release.wait()
            finally:
                self.closed.set()
        result = next(self.steps)
        if isinstance(result, LLMError):
            raise result
        yield LLMDelta(result=result)

    async def complete(self, messages, max_tokens=2048):
        self.summaries.append(messages)
        return LLMResult(
            content="\n\n".join(f"## {section}\nEarlier verified findings." for section in HANDOFF_SECTIONS),
            usage=LLMUsage(cost_usd=0.01),
        )


def tool_step(name, cost, **arguments):
    return LLMResult(
        content="", finish_reason="tool_calls", usage=LLMUsage(cost_usd=cost),
        tool_calls=[LLMToolCall(f"call-{name}", name, json.dumps(arguments))],
    )


def verified_goal_step(cost):
    completion = tool_step("complete_goal", cost, summary="Verified", evidence=[
        {"tool_call_id": "call-glob", "observation": "Inspected the workspace"},
    ])
    return replace(completion, tool_calls=[*tool_step("glob", 0, pattern="*").tool_calls, *completion.tool_calls])


@asynccontextmanager
async def gateway(tmp_path, model, *, balance="0.010000", sessions=1):
    db = DatabaseManager.from_url(f"sqlite+aiosqlite:///{(tmp_path / 'r2.sqlite').as_posix()}")
    app = create_app(
        settings=Settings(
            _env_file=None, env="test", data_dir=tmp_path / "workspaces",
            default_llm_base_url="https://mock.invalid/v1", default_llm_api_key="fixture",
        ),
        db=db, coordinator=InMemoryCoordinator(), model_factory=lambda _credentials, _client: model,
        enable_process_pool=False,
    )
    try:
        async with app.router.lifespan_context(app):
            async with db.session_factory() as tx:
                user = User(username="r2", email="r2@example.test", password_hash="fixture")
                tx.add(user)
                await tx.flush()
                project = Project(owner_id=user.id, name="R2")
                tx.add(project)
                await tx.flush()
                rows = [Session(user_id=user.id, project_id=project.id) for _ in range(sessions)]
                tx.add_all(rows)
                tx.add(UserQuota(user_id=user.id, quota_usd_limit=Decimal(balance)))
                await tx.commit()
            manager = app.state.turn_manager
            manager.workspace_dir(project.id).mkdir(parents=True, exist_ok=True)
            yield db, manager, app.state.event_store, user.id, [row.id for row in rows]
    finally:
        await db.dispose()


async def finish_turn(manager, sid, cursor):
    async with asyncio.timeout(5):
        async for _ in manager.stream_sse(sid, after_seq=cursor):
            pass


@pytest.mark.parametrize(("case", "expected_purposes"), [
    ("step", ["step"]),
    ("retry", ["step"]),
    ("subagent", ["step", "subagent"]),
    ("l2_admitted", ["compaction"]),
    ("l2_denied", ["step"]),
    ("goal_report", ["step"]),
])
async def test_platform_quota_blocks_next_physical_call(tmp_path, case, expected_purposes):
    steps = [tool_step("glob", 0.01, pattern="*.txt")]
    mode = "standard"
    if case == "subagent":
        steps = [
            tool_step("subagent", 0.003, agent_role="verifier", task="Review the fixture"),
            tool_step("glob", 0.007, pattern="*.txt"),
        ]
    elif case == "goal_report":
        mode = "goal"
        steps = [verified_goal_step(0.01)]
    elif case == "l2_denied":
        steps = [LLMError("Upstream context overflow", kind="context_overflow", usage=LLMUsage(cost_usd=0.01))]
    elif case == "retry":
        steps = [LLMError("Upstream unavailable", kind="transient", usage=LLMUsage(cost_usd=0.01))]
    elif case == "l2_admitted":
        steps = []
    model = ScriptedModel(steps)
    if case == "l2_admitted":
        model.context_window = 8_000
        model.profile = replace(match_model_profile(model.model_id), default_request_output_tokens=512)

    async with gateway(tmp_path, model) as (db, manager, store, user_id, [sid]):
        if case.startswith("l2"):
            await store.append_many(str(sid), [
                ("user/message", {"content": "Earlier objective"}),
                ("assistant/message", {"content": "Historical observation. " * 3_000}),
                ("user/message", {"content": "Recent question"}),
                ("assistant/message", {"content": "Recent answer"}),
            ])
        cursor = await manager.start_turn(user_id=user_id, session_id=sid, content="Continue", mode=mode)
        await finish_turn(manager, sid, cursor)
        log = await store.read(str(sid), after_seq=cursor)
        assert [event.data["stop_reason"] for event in log if event.type == TURN_END] == ["quota_exceeded"]
        assert any(
            event.data.get("kind") == "quota_exceeded" and event.data["status_code"] == 402
            for event in log if event.type == AGENT_ERROR
        )
        assert len(model.requests) == expected_purposes.count("step") + expected_purposes.count("subagent")
        assert len(model.summaries) == expected_purposes.count("compaction")
        async with db.session_factory() as tx:
            rows = list(await tx.scalars(select(UsageLedger).where(UsageLedger.root_session_id == sid)))
            assert sorted(row.purpose for row in rows) == expected_purposes
            assert sum(row.cost_usd for row in rows) == Decimal("0.010000")
            assert (await tx.get(UserQuota, user_id)).quota_usd_used == Decimal("0.010000")


async def test_platform_admission_serializes_two_sessions_until_usage_commits(tmp_path, monkeypatch):
    model = ScriptedModel([LLMResult(content="First", usage=LLMUsage(cost_usd=0.01))], block_call=1)
    async with gateway(tmp_path, model, sessions=2) as (db, manager, store, user_id, [first, second]):
        admit = manager.admit_platform_call
        second_attempted = asyncio.Event()
        admissions = 0

        @asynccontextmanager
        async def observed(owner):
            nonlocal admissions
            admissions += 1
            if admissions == 2:
                second_attempted.set()
            async with admit(owner):
                yield

        monkeypatch.setattr(manager, "admit_platform_call", observed)
        first_cursor = await manager.start_turn(user_id=user_id, session_id=first, content="First")
        try:
            await asyncio.wait_for(model.blocked.wait(), 2)
            second_cursor = await manager.start_turn(user_id=user_id, session_id=second, content="Second")
            await asyncio.wait_for(second_attempted.wait(), 2)
            assert len(model.requests) == 1
        finally:
            model.release.set()
        await asyncio.gather(finish_turn(manager, first, first_cursor), finish_turn(manager, second, second_cursor))
        log = await store.read(str(second), after_seq=second_cursor)
        assert log[-1].data["stop_reason"] == "quota_exceeded"
        assert len(model.requests) == 1
        async with db.session_factory() as tx:
            rows = list(await tx.scalars(select(UsageLedger)))
            assert [(row.session_id, row.cost_usd) for row in rows] == [(first, Decimal("0.010000"))]
            assert (await tx.get(UserQuota, user_id)).quota_usd_used == Decimal("0.010000")


async def test_cross_turn_goal_contract_and_mode_are_tail_injected(tmp_path):
    goal = verified_goal_step(0)
    model = ScriptedModel([goal, LLMResult(content="Report 1"), goal, LLMResult(content="Report 2"),
                           LLMResult(content="Standard reply")])
    turns = [
        ("goal", {"objective": "First objective", "acceptance_criteria": ["Check A"], "max_steps": 3}),
        ("goal", {"objective": "Second objective", "acceptance_criteria": ["Check B"], "max_steps": 4,
                  "max_cost_usd": 0.025, "max_consecutive_errors": 2}),
        ("standard", None),
    ]
    async with gateway(tmp_path, model) as (_db, manager, store, user_id, [sid]):
        heads = []
        for mode, contract in turns:
            cursor = await manager.start_turn(
                user_id=user_id, session_id=sid, content="Please proceed", mode=mode, goal_contract=contract,
            )
            await finish_turn(manager, sid, cursor)
            log = await store.read(str(sid))
            messages = derive_messages(log)
            heads.append(messages[0]["content"].encode("utf-8"))
        assert heads[0] == heads[1] == heads[2]
        assert all(request[0]["content"].encode("utf-8") == heads[0] for request in model.requests)
        new_contract = model.requests[2][-1]["content"]
        assert all(item in new_contract for item in (
            "Second objective", "Check B", "max_steps=4", "max_cost_usd=0.025", "max_consecutive_errors=2",
        ))
        assert "First objective" not in new_contract
        assert b"First objective" not in heads[0] and b"Second objective" not in heads[0]
        assert "Standard mode is active" in model.requests[4][-1]["content"]
        injections = [event for event in log if event.type == CONTEXT_INJECTED and event.data["source"] == "mode"]
        assert len({(event.data["turn_id"], event.data["mode_epoch_id"], event.data["content_hash"])
                    for event in injections}) == len(injections) == 3
        duplicate = replace(injections[-1], seq=log[-1].seq + 1)
        assert derive_messages([*log, duplicate]) == messages


@pytest.mark.parametrize("stage", ["model", "goal_report", "transport", "initialize"])
async def test_interrupt_unblocks_silent_model_or_mcp_and_persists_once(tmp_path, monkeypatch, stage):
    steps = [verified_goal_step(0)] if stage == "goal_report" else []
    model = ScriptedModel(steps, block_call=2 if stage == "goal_report" else 1)
    async with gateway(tmp_path, model) as (_db, manager, store, user_id, [sid]):
        closed = []
        if stage in ("transport", "initialize"):
            async def configs(*_args):
                return [
                    MCPServerConfig(name=name, transport="sse", url=f"https://mock.invalid/{name}")
                    for name in ("ready", "blocked")
                ]

            @asynccontextmanager
            async def sdk_context(label):
                owner = asyncio.current_task()
                try:
                    async with anyio.create_task_group():
                        yield
                finally:
                    assert asyncio.current_task() is owner
                    closed.append(label)

            async def block_if_requested(name, phase):
                if name == "blocked" and stage == phase:
                    model.blocked.set()
                    await asyncio.Event().wait()

            @asynccontextmanager
            async def transport(url, **_kwargs):
                name = url.rsplit("/", 1)[-1]
                async with sdk_context(f"{name}:transport"):
                    await block_if_requested(name, "transport")
                    yield name, None

            @asynccontextmanager
            async def client_session(name, _writer):
                async def initialize():
                    await block_if_requested(name, "initialize")

                async def list_tools():
                    return []

                async with sdk_context(f"{name}:session"):
                    yield SimpleNamespace(initialize=initialize, list_tools=list_tools)

            monkeypatch.setattr(manager._extensions, "resolve_enabled_mcp_configs", configs)
            monkeypatch.setattr(sse, "sse_client", transport)
            monkeypatch.setattr(mcp, "ClientSession", client_session)

        cursor = await manager.start_turn(
            user_id=user_id, session_id=sid, content="Run", mode="goal" if stage == "goal_report" else "standard",
        )
        await asyncio.wait_for(model.blocked.wait(), 2)
        async with asyncio.timeout(1):
            assert await manager.request_interrupt(str(sid), user_id=user_id)
            await finish_turn(manager, sid, cursor)
        log = await store.read(str(sid), after_seq=cursor)
        assert [event.data["stop_reason"] for event in log if event.type == TURN_END] == ["interrupted"]
        assert sum(event.type == AGENT_INTERRUPT for event in log) == 1
        if stage in ("transport", "initialize"):
            expected = ["blocked:transport", "ready:session", "ready:transport"]
            if stage == "initialize":
                expected.insert(0, "blocked:session")
            assert closed == expected and not model.requests
        else:
            assert model.closed.is_set()
