"""M2 Step 2 verification: Plan/Goal execution modes, workflow tools, and 3-tier compaction."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from backend.core.config import Settings
from backend.core.database import DatabaseManager
from backend.core.redis import InMemoryCoordinator
from backend.core.security import hash_invite_code
from backend.main import create_app
from backend.models import Base, InviteCode
from backend.reverie_runtime.context import RuntimeContext, RuntimeMode
from backend.reverie_runtime.events import (
    AGENT_ERROR,
    ASSISTANT_MESSAGE,
    COMPACTION_SUMMARY,
    CONFIG_SNAPSHOT,
    LLM_USAGE,
    STEP_END,
    TOOL_APPROVAL,
    TOOL_RESULT,
    TURN_END,
    GOAL_COMPLETION,
    USER_MESSAGE,
    make_tool_result_data,
    make_user_message_data,
)
from backend.reverie_runtime.llm.types import LLMDelta, LLMResult, LLMToolCall, LLMUsage
from backend.reverie_runtime.loop import (
    GoalContract,
    HookBus,
    attach_mode_hooks,
    resume_turn,
    run_turn,
)
from backend.reverie_runtime.session.compaction import HANDOFF_SECTIONS
from backend.reverie_runtime.session import (
    MemoryEventStore,
    compact_session,
    derive_messages,
)
from backend.reverie_runtime.tools import build_runtime_registry


def _handoff(text: str) -> str:
    return "\n\n".join(f"## {section}\n{text}" for section in HANDOFF_SECTIONS)


class _ScriptedModel:
    def __init__(
        self,
        stream_steps: list[LLMResult],
        *,
        complete_steps: list[LLMResult] | None = None,
        context_window: int = 4000,
    ) -> None:
        self.model_id = "mock-m2-step2"
        self.context_window = context_window
        self._stream = list(stream_steps)
        self._complete = list(complete_steps or [])
        self.complete_calls: list[list[dict[str, Any]]] = []
        self.stream_tools: list[set[str]] = []

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> AsyncIterator[LLMDelta]:
        self.stream_tools.append({schema["function"]["name"] for schema in tools or []})
        res = self._stream.pop(0)
        if res.content:
            yield LLMDelta(content_delta=res.content)
        yield LLMDelta(finish_reason=res.finish_reason, result=res)

    async def complete(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int = 2048,
        overrides: dict[str, Any] | None = None,
    ) -> LLMResult:
        self.complete_calls.append(messages)
        if self._complete:
            return self._complete.pop(0)
        return LLMResult(content=_handoff("Rolling summary preserves key findings and keep_hint."))


async def test_plan_mode_readonly_lock_and_approval_unlock(tmp_path: Path) -> None:
    store = MemoryEventStore()
    reg = build_runtime_registry(include_sandbox=True, include_workflow=True)
    bus = HookBus()
    attach_mode_hooks(bus, "plan")

    model = _ScriptedModel(
        [
            # Step 0: tries write (blocked by Plan lock), updates todo, submits plan -> suspends!
            LLMResult(
                content="Exploring and submitting plan.",
                tool_calls=[
                    LLMToolCall(
                        id="c_write_blocked",
                        name="write",
                        arguments=json.dumps({"path": "early.txt", "content": "nope"}),
                    ),
                    LLMToolCall(
                        id="c_todo",
                        name="todo_write",
                        arguments=json.dumps(
                            {"items": [{"id": "1", "content": "Inspect workspace", "status": "completed"}]}
                        ),
                    ),
                    LLMToolCall(
                        id="c_plan",
                        name="submit_plan",
                        arguments=json.dumps(
                            {
                                "title": "Write Result Note",
                                "steps": ["Create note.md with summary"],
                                "risks": ["Low risk"],
                            }
                        ),
                    ),
                ],
                finish_reason="tool_calls",
            ),
            # Step 1 (after approval): write is now unlocked!
            LLMResult(
                content="Executing approved plan.",
                tool_calls=[
                    LLMToolCall(
                        id="c_write_ok",
                        name="write",
                        arguments=json.dumps({"path": "note.md", "content": "Approved output\n"}),
                    )
                ],
                finish_reason="tool_calls",
            ),
            LLMResult(content="Plan executed cleanly.", finish_reason="stop"),
        ],
        context_window=16000,
    )

    ctx = RuntimeContext(
        session_id="sess-plan",
        project_id="p1",
        workspace_root=tmp_path,
        store=store,
        model=model,
        tools=reg,
        system_prompt="BASE",
        execution_mode="plan",
        hooks=bus,
    )

    evs1 = [e async for e in run_turn(ctx, "Prepare a plan to write note.md")]
    execution_tools = {"run_command", "run_python", "write", "edit"}
    assert not execution_tools.intersection(model.stream_tools[0])
    assert {"read", "glob", "todo_write", "ask_user", "submit_plan"} <= model.stream_tools[0]
    blocked = next(e for e in evs1 if e.type == TOOL_RESULT and e.data["tool_call_id"] == "c_write_blocked")
    assert blocked.data["is_error"] is True and "Plan mode read-only lock" in blocked.data["content"]
    assert not (tmp_path / "early.txt").exists()

    ask_plan = next(e for e in evs1 if e.type == TOOL_APPROVAL and e.data["tool_call_id"] == "c_plan")
    assert ask_plan.data["name"] == "submit_plan"
    assert not any(e.type == TURN_END for e in evs1)

    evs2 = [e async for e in resume_turn(ctx, "c_plan", approved=True)]
    assert len(model.stream_tools) > 1, [e.to_dict() for e in evs2]
    assert execution_tools <= model.stream_tools[1]
    assert (tmp_path / "note.md").read_text(encoding="utf-8") == "Approved output\n"
    assert evs2[-1].type == TURN_END and evs2[-1].data["stop_reason"] == "stop"


async def test_goal_mode_stop_guard_continuation_complete_goal_and_breakers(tmp_path: Path) -> None:
    (tmp_path / "report.md").write_text("Verified findings", encoding="utf-8")
    store = MemoryEventStore()
    reg = build_runtime_registry(include_sandbox=False, include_workflow=True)
    contract = GoalContract(
        objective="Produce verified report.md",
        acceptance_criteria=("Create report.md", "Cite findings"),
        max_steps=6,
        max_cost_usd=0.50,
        max_consecutive_errors=2,
    )
    bus = HookBus()
    attach_mode_hooks(bus, "goal", goal_contract=contract)

    model = _ScriptedModel(
        [
            # Step 0: model tries to stop prematurely -> STOP_GUARD injects synthetic user message!
            LLMResult(
                content="I think I am done.",
                finish_reason="stop",
                usage=LLMUsage(prompt_tokens=100, completion_tokens=20, total_tokens=120, cost_usd=0.05),
            ),
            # Step 1 submits verification, then step 2 writes the final report.
            LLMResult(
                content="Verified all criteria.",
                tool_calls=[
                    LLMToolCall("report", "read", '{"path":"report.md"}'),
                    LLMToolCall(
                        id="c_done",
                        name="complete_goal",
                        arguments=json.dumps(
                            {"summary": "Report verified", "evidence": [
                                {"tool_call_id": "report", "observation": "Inspected the report"},
                            ]}
                        ),
                    )
                ],
                finish_reason="tool_calls",
                usage=LLMUsage(prompt_tokens=200, completion_tokens=30, total_tokens=230, cost_usd=0.05),
            ),
            LLMResult(content="The report is complete and verified at report.md:1-10.", finish_reason="stop"),
        ]
    )

    ctx = RuntimeContext(
        session_id="sess-goal-ok",
        project_id="p1",
        workspace_root=tmp_path,
        store=store,
        model=model,
        tools=reg,
        system_prompt="BASE",
        execution_mode="goal",
        max_steps=contract.max_steps,
        hooks=bus,
        metadata={"goal_contract": contract},
    )

    evs = [e async for e in run_turn(ctx, "Produce verified report.md")]
    syn_msgs = [e for e in evs if e.type == USER_MESSAGE and e.data.get("is_synthetic") is True]
    assert len(syn_msgs) == 1
    step_ends = [e for e in evs if e.type == STEP_END]
    assert all("goal_progress" in e.data for e in step_ends)
    assert evs[-1].type == TURN_END and evs[-1].data["stop_reason"] == "goal_completed"
    assert evs[-1].data["outcome"] == "completed"
    assert [e.data["report_status"] for e in evs if e.type == GOAL_COMPLETION] == ["pending", "reported"]
    assert next(e for e in reversed(evs) if e.type == ASSISTANT_MESSAGE).data["content"] == (
        "The report is complete and verified at report.md:1-10."
    )
    assert evs[-1].data["goal_progress"]["completed"] is True

    # Cost circuit breaker test.
    cheap_contract = GoalContract(
        objective="Expensive loop",
        max_steps=10,
        max_cost_usd=0.10,
        max_consecutive_errors=3,
    )
    bus_cost = HookBus()
    attach_mode_hooks(bus_cost, "goal", goal_contract=cheap_contract)
    cost_model = _ScriptedModel(
        [
            LLMResult(
                content="Step 0 tool",
                tool_calls=[LLMToolCall(id="g1", name="glob", arguments='{"pattern":"*"}')],
                finish_reason="tool_calls",
                usage=LLMUsage(prompt_tokens=500, completion_tokens=50, total_tokens=550, cost_usd=0.12),
            ),
            LLMResult(content="Should never execute"),
        ]
    )
    ctx_cost = RuntimeContext(
        session_id="sess-goal-cost",
        project_id="p1",
        workspace_root=tmp_path,
        store=store,
        model=cost_model,
        tools=reg,
        system_prompt="BASE",
        execution_mode="goal",
        hooks=bus_cost,
        metadata={"goal_contract": cheap_contract},
    )
    evs_cost = [e async for e in run_turn(ctx_cost, "Loop")]
    err_ev = next(e for e in evs_cost if e.type == AGENT_ERROR)
    assert err_ev.data["stage"] == "goal_breaker"
    assert err_ev.data["breaker"] == "max_cost_usd"
    assert evs_cost[-1].type == TURN_END and evs_cost[-1].data["stop_reason"] == "goal_breaker"
    assert evs_cost[-1].data["goal_progress"]["tripped_breaker"] == "max_cost_usd"


async def test_three_tier_compaction_l1_l2_deterministic_and_api_route(tmp_path: Path) -> None:
    store = MemoryEventStore()
    sid = "sess-comp"
    await store.append(sid, CONFIG_SNAPSHOT, {"system_prompt": "FROZEN_SYSTEM_PREFIX", "tools_hash": "h1"})
    # Seed 3 turns with verbose tool outputs in turn 1.
    await store.append(sid, USER_MESSAGE, make_user_message_data("Turn 1 question"))
    await store.append(
        sid,
        ASSISTANT_MESSAGE,
        {
            "content": "Checking large file.",
            "tool_calls": [{"id": "c_verbose", "name": "read", "arguments": '{"path":"a.md"}'}],
        },
    )
    await store.append(
        sid,
        TOOL_RESULT,
        make_tool_result_data(
            tool_call_id="c_verbose",
            name="read",
            content=("Detailed benchmark measurement line for Reverie compaction test.\n" * 120),
        ),
    )
    await store.append(sid, ASSISTANT_MESSAGE, {"content": "Turn 1 answer.", "tool_calls": []})
    await store.append(sid, USER_MESSAGE, make_user_message_data("Turn 2 question"))
    await store.append(sid, ASSISTANT_MESSAGE, {"content": "Turn 2 answer.", "tool_calls": []})
    await store.append(sid, USER_MESSAGE, make_user_message_data("Turn 3 question"))
    await store.append(
        sid,
        LLM_USAGE,
        {"model": "mock", "prompt_tokens": 3500, "completion_tokens": 100, "cached_tokens": 0, "cost_usd": 0.01},
    )

    model = _ScriptedModel([], context_window=4000)

    # DETERMINISTIC mode must disable automatic compaction.
    det_ctx = RuntimeContext(
        session_id=sid,
        project_id="p1",
        workspace_root=tmp_path,
        store=store,
        model=model,
        tools=build_runtime_registry(include_sandbox=False, include_workflow=False),
        system_prompt="FROZEN_SYSTEM_PREFIX",
        runtime_mode=RuntimeMode.DETERMINISTIC,
    )
    det_res = await compact_session(det_ctx, force=False)
    assert det_res.compacted is False

    # LIVE mode auto-compaction hits L1 zero-LLM prune first!
    live_ctx = RuntimeContext(
        session_id=sid,
        project_id="p1",
        workspace_root=tmp_path,
        store=store,
        model=model,
        tools=build_runtime_registry(include_sandbox=False, include_workflow=False),
        system_prompt="FROZEN_SYSTEM_PREFIX",
        runtime_mode=RuntimeMode.LIVE,
    )
    l1_res = await compact_session(live_ctx, force=False)
    assert l1_res.compacted is True
    assert l1_res.tier == "l1"
    assert "c_verbose" in l1_res.pruned_calls
    assert len(model.complete_calls) == 0  # Zero LLM cost!

    # Manual /compact with keep_hint escalates to L2 rolling summary without mutating static prefix!
    l2_res = await compact_session(live_ctx, keep_hint="Keep exact metric 94.2%", force=True)
    assert l2_res.compacted is True
    assert l2_res.tier == "l2"
    assert len(model.complete_calls) == 1
    assert "Keep exact metric 94.2%" in model.complete_calls[0][1]["content"]

    projected = derive_messages(await store.read(sid))
    assert projected[0] == {"role": "system", "content": "FROZEN_SYSTEM_PREFIX"}
    assert "Rolling summary" in projected[1]["content"]

    # Verify POST /api/sessions/{sid}/compact HTTP route end-to-end.
    db = DatabaseManager.from_url("sqlite+aiosqlite:///:memory:")
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with db.session_factory() as s:
        s.add(InviteCode(code_hash=hash_invite_code("INV-COMP"), initial_quota_usd=5, max_uses=2))
        await s.commit()

    api_model = _ScriptedModel(
        [
            LLMResult(content="A1", finish_reason="stop"),
            LLMResult(content="A2", finish_reason="stop"),
        ],
        complete_steps=[LLMResult(
            content=_handoff("API compacted summary preserving keep_hint."),
            usage=LLMUsage(prompt_tokens=150, completion_tokens=20, cost_usd=0.04),
        )],
    )
    app = create_app(
        settings=Settings(
            env="test",
            data_dir=tmp_path / "ws_api",
            default_llm_base_url="https://mock.local/v1",
            default_llm_api_key="sk-test",
        ),
        db=db,
        coordinator=InMemoryCoordinator(),
        model_factory=lambda _c, _h: api_model,
        enable_process_pool=False,
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            r_reg = await client.post(
                "/api/auth/register",
                json={
                    "username": "compuser",
                    "email": "comp@reverie.dev",
                    "password": "StrongPassword123!",
                    "invite_code": "INV-COMP",
                },
            )
            headers = {"X-CSRF-Token": r_reg.json()["csrf_token"]}
            pid = (await client.get("/api/projects")).json()[0]["id"]
            sid_api = (
                await client.post(
                    "/api/sessions",
                    headers=headers,
                    json={"project_id": pid, "title": "Standard Compact", "mode": "standard"},
                )
            ).json()["id"]

            await client.post(f"/api/sessions/{sid_api}/messages", headers=headers, json={"content": "First Q"})
            await client.post(f"/api/sessions/{sid_api}/messages", headers=headers, json={"content": "Second Q"})

            r_comp = await client.post(
                f"/api/sessions/{sid_api}/compact",
                headers=headers,
                json={"keep_hint": "Remember First Q"},
            )
            assert r_comp.status_code == 200, r_comp.text
            body = r_comp.json()
            assert body["compacted"] is True
            assert body["tier"] == "l2"
            assert "API compacted summary" in body["summary"]
            quota = (await client.get("/api/account/quota")).json()
            assert quota["quota_usd_used"] == pytest.approx(0.04)
            usage = (await client.get(f"/api/sessions/{sid_api}")).json()["usage"]
            assert usage["total_tokens"] == 170

            sid_goal = (
                await client.post(
                    "/api/sessions",
                    headers=headers,
                    json={"project_id": pid, "title": "Goal Progress View", "mode": "goal"},
                )
            ).json()["id"]
            r_det = await client.get(f"/api/sessions/{sid_goal}")
            assert r_det.status_code == 200
            assert r_det.json()["goal_progress"] is not None
    await db.dispose()
