"""M2 Step 5 full-stack gateway E2E verification across Sandbox HITL, Plan/Goal, RAG, Skills, Lorebook, and Subagent."""

from __future__ import annotations

import asyncio
import json
import uuid
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from backend.core.config import Settings
from backend.core.database import DatabaseManager
from backend.core.errors import ConflictError
from backend.core.redis import InMemoryCoordinator
from backend.core.security import hash_invite_code
from backend.main import create_app
from backend.models import Base, InviteCode, UsageLedger
from backend.reverie_runtime.context_engine import DEFAULT_SKILLS_DIR
from backend.reverie_runtime.llm.types import LLMDelta, LLMResult, LLMToolCall, LLMUsage
from backend.services.pg_event_store import PgEventStore


class _GatewayScriptedModel:
    def __init__(self, steps: list[LLMResult]) -> None:
        self.model_id = "deepseek-chat"
        self.context_window = 128000
        self._steps = list(steps)

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> AsyncIterator[LLMDelta]:
        res = self._steps.pop(0)
        if res.content:
            yield LLMDelta(content_delta=res.content)
        yield LLMDelta(finish_reason=res.finish_reason, result=res)

    async def complete(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int = 2048,
        overrides: dict[str, Any] | None = None,
    ) -> LLMResult:
        return LLMResult(content="Summary")


def _parse_sse(body: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for line in body.splitlines():
        if line.startswith("data: "):
            raw = line[6:].strip()
            if raw != "[DONE]":
                out.append(json.loads(raw))
    return out


async def test_interaction_arbitration_and_approval_mode(tmp_path: Path) -> None:
    db = DatabaseManager.from_url(f"sqlite+aiosqlite:///{tmp_path / 'interactions.db'}")
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with db.session_factory() as tx:
        tx.add(InviteCode(code_hash=hash_invite_code("B42-TEST"), initial_quota_usd=10, max_uses=5))
        await tx.commit()

    def ask_question() -> LLMResult:
        return LLMResult(content="", tool_calls=[
            LLMToolCall(id="question", name="ask_user", arguments=json.dumps({"questions": [
                {"id": "a", "question": "Choose one", "options": ["A", "B"]},
                {"id": "b", "question": "Choose more", "options": ["X", "Y"], "multi_select": True},
                {"id": "c", "question": "Add a note"},
            ]})),
            LLMToolCall(id="next", name="glob", arguments='{"pattern":"*.txt"}'),
        ], finish_reason="tool_calls")

    model = _GatewayScriptedModel([
        ask_question(), LLMResult(content="Answered"),
        ask_question(),
        ask_question(), LLMResult(content="Superseding turn"),
        LLMResult(content="", tool_calls=[
            LLMToolCall(id="approval", name="write", arguments='{"path":"test.txt","content":"data"}'),
        ], finish_reason="tool_calls"),
        LLMResult(content="Denied"),
        ask_question(), LLMResult(content="Skipped"),
    ])
    cfg = Settings(
        env="test", data_dir=tmp_path / "ws",
        default_llm_base_url="https://mock.local/v1", default_llm_api_key="sk-test",
    )
    app = create_app(
        settings=cfg, db=db, coordinator=InMemoryCoordinator(),
        model_factory=lambda _c, _h: model, enable_process_pool=False,
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            reg = await client.post("/api/auth/register", json={
                "username": "b42user", "email": "b42@reverie.dev",
                "password": "StrongPassword123!", "invite_code": "B42-TEST",
            })
            assert reg.status_code == 201, reg.text
            headers = {"X-CSRF-Token": reg.json()["csrf_token"]}
            created = await client.post("/api/sessions", headers=headers, json={
                "mode": "plan", "approval_mode": "confirm_mutations",
            })
            assert created.status_code == 201, created.text
            sid = created.json()["id"]
            base = f"/api/sessions/{sid}"

            async def post(path, payload=None):
                return await client.post(base + path, headers=headers, json=payload)

            async def send(**overrides):
                response = await post("/messages", {"content": "Start", **overrides})
                assert response.status_code == 200, response.text
                assert response.text.endswith("data: [DONE]\n\n")
                return _parse_sse(response.text)

            async def status():
                response = await client.get(base + "/status")
                assert response.status_code == 200, response.text
                return response.json()

            events = await send(approval_mode="auto_all")
            started = next(e["data"] for e in events if e["type"] == "turn/start")
            assert started["approval_mode"] == "auto_all"
            parked = await status()
            pending = parked["pending_interaction"]
            assert parked["status"] == "awaiting_input" and pending["kind"] == "question"
            assert (pending["turn_id"], pending["mode_epoch_id"]) == (
                started["turn_id"], started["mode_epoch_id"],
            )
            path = f'/interactions/{pending["suspension_id"]}/resolve'
            invalid = await post(path, {"kind": "question", "resolution": "answered"})
            assert invalid.status_code == 400
            assert (await status())["pending_interaction"] == pending
            answer = {
                "kind": "question", "resolution": "answered",
                "payload": {"answers": {"a": "A", "b": ["X", "Y"], "c": "A note"}},
            }
            responses = await asyncio.gather(post(path, answer), post(path, answer))
            assert sorted(r.status_code for r in responses) == [200, 409]
            winner = next(r for r in responses if r.status_code == 200)
            loser = next(r for r in responses if r.status_code == 409)
            assert loser.json()["error"]["code"] == "stale_interaction"
            resumed = _parse_sse(winner.text)
            assert resumed[0]["type"] == "interaction/resolved"
            assert resumed[0]["data"]["resolution"] == "answered"
            results = [e["data"] for e in resumed if e["type"] == "tool/result"]
            assert [r["tool_call_id"] for r in results] == ["question", "next"]
            assert json.loads(results[0]["content"]) == answer["payload"]["answers"]
            assert (await status())["approval_mode"] == "confirm_mutations"

            await send()
            old = (await status())["pending_interaction"]
            assert old["suspension_id"] != pending["suspension_id"]
            stopped = await post("/interrupt")
            assert stopped.status_code == 200 and stopped.json()["was_active"]
            assert (await status())["status"] == "idle"
            assert (await post(f'/interactions/{old["suspension_id"]}/resolve', answer)).status_code == 409

            await send()
            old = (await status())["pending_interaction"]
            replaced = await send()
            assert [e["type"] for e in replaced[:6]] == [
                "interaction/resolved", "tool/result", "tool/result", "turn/end", "user/message", "turn/start",
            ]
            assert replaced[0]["data"]["resolution"] == "superseded"
            assert replaced[3]["data"]["stop_reason"] == "superseded"
            assert replaced[5]["data"]["turn_id"] != old["turn_id"]

            await send(mode="standard")
            approval = (await status())["pending_interaction"]
            assert approval["kind"] == "approval"
            denied = await post("/approvals/approval", {"approved": False})
            assert denied.status_code == 200 and '"resolution": "denied"' in denied.text
            stale = await post("/approvals/approval", {"approved": True})
            assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_interaction"

            await send()
            pending = (await status())["pending_interaction"]
            skipped = await post(f'/interactions/{pending["suspension_id"]}/resolve', {
                "kind": "question", "resolution": "skipped",
            })
            assert skipped.status_code == 200
            skipped_events = _parse_sse(skipped.text)
            assert skipped_events[0]["data"]["resolution"] == "skipped"
            skipped_result = next(e["data"] for e in skipped_events if e["type"] == "tool/result")
            assert skipped_result["name"] == "ask_user" and skipped_result["is_error"]

            store = PgEventStore(db.session_factory)
            history = await store.read(sid)
            cancelled_at = next(i for i, event in enumerate(history) if event.data.get("resolution") == "cancelled")
            cancelled = history[cancelled_at:cancelled_at + 4]
            assert [e.type for e in cancelled] == [
                "interaction/resolved", "tool/result", "tool/result", "turn/end",
            ]
            assert all(e.data["is_error"] and "cancelled" in e.data["content"] for e in cancelled[1:3])
            assert cancelled[-1].data["outcome"] == cancelled[-1].data["stop_reason"] == "interrupted"
            async with db.session_factory() as tx:
                session = await store.lock_session(tx, sid)
                with pytest.raises(ConflictError, match="Turn lease changed"):
                    await store.append_many_in_tx(tx, sid, [("test", {})], expected_lease_epoch=session.lease_epoch - 1)
                [first] = await store.append_many_in_tx(tx, sid, [("test", {})], expected_lease_epoch=session.lease_epoch)
                [second] = await store.append_many_in_tx(tx, sid, [("test", {})])
                assert second.seq == first.seq + 1 == history[-1].seq + 2
                await tx.rollback()
            assert await store.read(sid) == history


async def test_m2_full_gateway_integration(tmp_path: Path) -> None:
    # Copy builtin skills + add one broken skill file to verify /api/runtime/skills diagnostics.
    skills_dir = tmp_path / "skills"
    shutil.copytree(DEFAULT_SKILLS_DIR, skills_dir)
    (skills_dir / "malformed.md").write_text("---\nname: broken\ndesc: [bad\n---\nBody", encoding="utf-8")

    # SSE readers and the detached runner need separate database connections.
    db = DatabaseManager.from_url(f"sqlite+aiosqlite:///{(tmp_path / 'gateway.db').as_posix()}")
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with db.session_factory() as s:
        s.add(InviteCode(code_hash=hash_invite_code("INV-M2-E2E"), initial_quota_usd=10, max_uses=5))
        await s.commit()

    script = [
        # --- Scenario A: Plan mode + Lorebook tail injection + submit_plan HITL + run_python HITL chart artifact ---
        LLMResult(
            content="Trying write before plan, then submitting plan.",
            tool_calls=[
                LLMToolCall("p_bad_w", "write", json.dumps({"path": "early.txt", "content": "x"})),
                LLMToolCall(
                    "p_submit",
                    "submit_plan",
                    json.dumps({"title": "Generate Metrics Chart", "steps": ["Run python chart script"]}),
                ),
            ],
            finish_reason="tool_calls",
        ),
        # After plan approved -> calls run_python -> hits ApprovalPolicy ASK!
        LLMResult(
            content="Plan approved. Generating SVG chart in .artifacts/.",
            tool_calls=[
                LLMToolCall(
                    "p_py",
                    "run_python",
                    json.dumps(
                        {
                            "code": "import pathlib; pathlib.Path('.artifacts/m2_plot.svg').write_text('<svg/>', encoding='utf-8'); print('chart-ok')"
                        }
                    ),
                )
            ],
            finish_reason="tool_calls",
        ),
        # After run_python approved -> finishes Plan session!
        LLMResult(content="Chart generated at .artifacts/m2_plot.svg.", finish_reason="stop"),
        # --- Scenario B: Goal mode + Hybrid RAG kb_search + Subagent DB lineage + STOP_GUARD + complete_goal ---
        LLMResult(
            content="Querying KB and delegating verification to subagent.",
            tool_calls=[
                LLMToolCall("g_kb", "kb_search", json.dumps({"query": "prefix cache 94.2%", "top_k": 2})),
                LLMToolCall(
                    "g_sub",
                    "subagent",
                    json.dumps({"agent_role": "verifier", "task": "Confirm 94.2% metric"}),
                ),
            ],
            finish_reason="tool_calls",
            usage=LLMUsage(prompt_tokens=200, completion_tokens=40, total_tokens=240, cost_usd=0.01),
        ),
        # Child subagent step 0
        LLMResult(
            content="Confirmed 94.2% prefix cache hit rate.",
            finish_reason="stop",
            usage=LLMUsage(prompt_tokens=100, completion_tokens=20, total_tokens=120, cost_usd=0.005),
        ),
        # Goal parent tries to stop without complete_goal -> STOP_GUARD injects synthetic continuation!
        LLMResult(
            content="Everything looks verified.",
            finish_reason="stop",
            usage=LLMUsage(prompt_tokens=300, completion_tokens=20, total_tokens=320, cost_usd=0.01),
        ),
        # Goal parent responds to synthetic continuation and calls complete_goal!
        LLMResult(
            content="Submitting goal completion.",
            tool_calls=[
                LLMToolCall(
                    "g_done",
                    "complete_goal",
                    json.dumps({"summary": "Verified 94.2% via RAG + subagent", "evidence": [
                        {"tool_call_id": "g_kb", "observation": "The knowledge base reports the measured hit rate"},
                    ]}),
                )
            ],
            finish_reason="tool_calls",
            usage=LLMUsage(prompt_tokens=350, completion_tokens=25, total_tokens=375, cost_usd=0.01),
        ),
        LLMResult(
            content="Verified the 94.2% metric against the knowledge base and the subagent report.",
            finish_reason="stop",
        ),
    ]
    model = _GatewayScriptedModel(script)

    cfg = Settings(
        env="test",
        data_dir=tmp_path / "ws_m2",
        skills_dir=skills_dir,
        default_llm_base_url="https://mock.local/v1",
        default_llm_api_key="sk-m2",
        default_llm_model="deepseek-chat",
    )
    app = create_app(
        settings=cfg,
        db=db,
        coordinator=InMemoryCoordinator(),
        model_factory=lambda _c, _h: model,
        enable_process_pool=False,
    )

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            r_reg = await client.post(
                "/api/auth/register",
                json={
                    "username": "m2user",
                    "email": "m2@reverie.dev",
                    "password": "StrongPassword123!",
                    "invite_code": "INV-M2-E2E",
                },
            )
            assert r_reg.status_code == 201
            headers = {"X-CSRF-Token": r_reg.json()["csrf_token"]}
            project_id = (await client.get("/api/projects")).json()[0]["id"]

            # 1. /api/runtime/skills hot-scan returns >=2 builtin skills AND malformed.md diagnostic with line_no.
            r_skills = await client.get("/api/runtime/skills")
            assert r_skills.status_code == 200
            sk_body = r_skills.json()
            assert {s["name"] for s in sk_body["skills"]} >= {
                "codebase-architecture-audit",
                "structured-research-synthesis",
                "data-analysis-report",
            }
            assert any(d["path"] == "malformed.md" and d["line_no"] >= 2 for d in sk_body["diagnostics"])

            # 2. /api/runtime/configs CRUD: create an enabled Lorebook triggered by "chart".
            r_cfg = await client.post(
                "/api/runtime/configs",
                headers=headers,
                json={
                    "kind": "lorebook",
                    "name": "Chart Lore",
                    "enabled": True,
                    "payload": {
                        "entries": [
                            {
                                "name": "Color Palette",
                                "keys": ["chart"],
                                "content": "Use optical cobalt palette for Reverie plots.",
                            }
                        ]
                    },
                },
            )
            assert r_cfg.status_code == 201, r_cfg.text
            cfg_id = r_cfg.json()["id"]
            assert len((await client.get("/api/runtime/configs", params={"kind": "lorebook"})).json()) == 1

            # 3. Scenario A: Plan session -> read-only lock -> submit_plan approval -> run_python approval -> SVG artifact.
            plan_sid = (
                await client.post(
                    "/api/sessions",
                    headers=headers,
                    json={"project_id": project_id, "title": "Plan Chart", "mode": "plan"},
                )
            ).json()["id"]

            r_p1 = await client.post(
                f"/api/sessions/{plan_sid}/messages",
                headers=headers,
                json={"content": "Plan data analysis to build a chart"},
            )
            evs_p1 = _parse_sse(r_p1.text)
            assert any(e["type"] == "context/injected" and e["data"]["key"] == "Color Palette" for e in evs_p1), r_p1.text
            assert not any(e["type"] == "context/injected" and e["data"]["source"] == "skill" for e in evs_p1)
            assert any(e["type"] == "tool/result" and e["data"]["tool_call_id"] == "p_bad_w" and e["data"]["is_error"] for e in evs_p1)
            assert any(e["type"] == "tool/approval" and e["data"]["tool_call_id"] == "p_submit" for e in evs_p1)
            assert (await client.get(f"/api/sessions/{plan_sid}")).json()["status"] == "awaiting_approval"

            # Approve submit_plan -> unlocks execution -> hits run_python HITL approval!
            r_p2 = await client.post(
                f"/api/sessions/{plan_sid}/approvals/p_submit",
                headers=headers,
                json={"approved": True},
            )
            evs_p2 = _parse_sse(r_p2.text)
            assert any(e["type"] == "tool/approval" and e["data"]["tool_call_id"] == "p_py" for e in evs_p2)

            # Approve run_python -> executes in LocalRestrictedSandbox & attaches .artifacts/m2_plot.svg!
            r_p3 = await client.post(
                f"/api/sessions/{plan_sid}/approvals/p_py",
                headers=headers,
                json={"approved": True},
            )
            evs_p3 = _parse_sse(r_p3.text)
            py_res = next(e for e in evs_p3 if e["type"] == "tool/result" and e["data"]["tool_call_id"] == "p_py")
            assert py_res["data"]["is_error"] is False
            assert [a["path"] for a in py_res["data"]["artifacts"]] == [".artifacts/m2_plot.svg"]
            assert (await client.get(f"/api/sessions/{plan_sid}")).json()["status"] == "idle"

            # 4. Silently index Hybrid RAG infrastructure via RAGService, then run Scenario B (Goal + kb_search + subagent).
            import uuid

            async with db.session_factory() as db_sess:
                await app.state.rag_service.index_project(
                    db_sess, uuid.UUID(r_reg.json()["user"]["id"]), uuid.UUID(project_id)
                )

            goal_sid = (
                await client.post(
                    "/api/sessions",
                    headers=headers,
                    json={"project_id": project_id, "title": "Goal Verify", "mode": "goal"},
                )
            ).json()["id"]

            r_g = await client.post(
                f"/api/sessions/{goal_sid}/messages",
                headers=headers,
                json={
                    "content": "Verify the 94.2% metric",
                    "goal_contract": {
                        "objective": "Verify 94.2% via RAG and subagent",
                        "acceptance_criteria": ["Cite KB chunk", "Confirm via subagent"],
                        "max_steps": 6,
                        "max_cost_usd": 1.0,
                        "max_consecutive_errors": 3,
                    },
                },
            )
            evs_g = _parse_sse(r_g.text)
            kb_res = next(e for e in evs_g if e["type"] == "tool/result" and e["data"]["name"] == "kb_search")
            assert kb_res["data"]["is_error"] is False
            assert len(kb_res["data"]["citations"]) >= 1
            assert any(e["type"] == "user/message" and e["data"].get("is_synthetic") is True for e in evs_g)

            assert evs_g[-1]["data"]["stop_reason"] == "goal_completed"
            assert [e["data"]["report_status"] for e in evs_g if e["type"] == "goal/completion"] == [
                "pending", "reported",
            ]

            # Verify Goal progress in SessionDetailOut & persisted subagent child session in lineage list!
            detail_g = (await client.get(f"/api/sessions/{goal_sid}")).json()
            assert detail_g["goal_progress"]["completed"] is True
            assert detail_g["goal_progress"]["cost_usd"] == pytest.approx(0.035)
            assert detail_g["usage"]["child_session_count"] == 1

            all_sessions = (await client.get("/api/sessions", params={"project_id": project_id})).json()
            child_sessions = [s for s in all_sessions if s["parent_id"] == goal_sid]
            assert len(child_sessions) == 1
            assert child_sessions[0]["agent_role"] == "verifier"
            async with db.session_factory() as session:
                entries = (await session.scalars(
                    select(UsageLedger).where(UsageLedger.root_session_id == uuid.UUID(goal_sid))
                )).all()
                assert sorted(entry.purpose for entry in entries) == [
                    "goal_report", "step", "step", "step", "subagent",
                ]
                child_usage = next(entry for entry in entries if entry.purpose == "subagent")
                assert child_usage.session_id == uuid.UUID(child_sessions[0]["id"])
                assert float(child_usage.cost_usd) == 0.005 and not child_usage.is_byok

            # Clean up runtime config via DELETE.
            assert (await client.delete(f"/api/runtime/configs/{cfg_id}", headers=headers)).status_code == 204

    await db.dispose()
