"""M2 Step 5 full-stack gateway E2E verification across Sandbox HITL, Plan/Goal, RAG, Skills, Lorebook, and Subagent."""

from __future__ import annotations

import json
import uuid
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from backend.core.config import Settings
from backend.core.database import DatabaseManager
from backend.core.redis import InMemoryCoordinator
from backend.core.security import hash_invite_code
from backend.main import create_app
from backend.models import Base, InviteCode, UsageLedger
from backend.reverie_runtime.context_engine import DEFAULT_SKILLS_DIR
from backend.reverie_runtime.llm.types import LLMDelta, LLMResult, LLMToolCall, LLMUsage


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


async def test_m2_full_gateway_integration(tmp_path: Path) -> None:
    # Copy builtin skills + add one broken skill file to verify /api/runtime/skills diagnostics.
    skills_dir = tmp_path / "skills"
    shutil.copytree(DEFAULT_SKILLS_DIR, skills_dir)
    (skills_dir / "malformed.md").write_text("---\nname: broken\ndesc: [bad\n---\nBody", encoding="utf-8")

    db = DatabaseManager.from_url("sqlite+aiosqlite:///:memory:")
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
                    json.dumps({"summary": "Verified 94.2% via RAG + subagent", "evidence": ["kb_search"]}),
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
            assert any(e["type"] == "context/injected" and e["data"]["key"] == "Color Palette" for e in evs_p1)
            assert any(e["type"] == "context/injected" and e["data"]["key"] == "data-analysis-report" for e in evs_p1)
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
            assert detail_g["usage"]["child_session_count"] == 1

            all_sessions = (await client.get("/api/sessions", params={"project_id": project_id})).json()
            child_sessions = [s for s in all_sessions if s["parent_id"] == goal_sid]
            assert len(child_sessions) == 1
            assert child_sessions[0]["agent_role"] == "verifier"
            async with db.session_factory() as session:
                entries = (await session.scalars(
                    select(UsageLedger).where(UsageLedger.root_session_id == uuid.UUID(goal_sid))
                )).all()
                assert sorted(entry.purpose for entry in entries) == ["step", "step", "step", "step", "subagent"]
                child_usage = next(entry for entry in entries if entry.purpose == "subagent")
                assert child_usage.session_id == uuid.UUID(child_sessions[0]["id"])
                assert float(child_usage.cost_usd) == 0.005 and not child_usage.is_byok

            # Clean up runtime config via DELETE.
            assert (await client.delete(f"/api/runtime/configs/{cfg_id}", headers=headers)).status_code == 204

    await db.dispose()
