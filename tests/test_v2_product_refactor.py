"""End-to-end verification of the v2 product-oriented backend refactor (7 requirement groups)."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from backend.core.config import Settings
from backend.core.database import Base, DatabaseManager
from backend.core.redis import InMemoryCoordinator
from backend.core.security import hash_invite_code
from backend.main import create_app
from backend.models import InviteCode
from backend.reverie_runtime.llm import (
    AnthropicCompatibleAdapter,
    LLMDelta,
    LLMResult,
    LLMToolCall,
    LLMUsage,
    ParameterResolver,
)
from backend.routers import configs as account_routes
from backend.services.quota_service import PLATFORM_PROVIDER_ID, ResolvedLLMCredentials


def _parse_sse(raw: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if line.startswith("data: "):
            body = line[6:].strip()
            if body and body != "[DONE]":
                out.append(json.loads(body))
    return out


class _RecordingModel:
    def __init__(self, steps: list[LLMResult], creds: ResolvedLLMCredentials, log_sink: list[dict[str, Any]]) -> None:
        self.model_id = creds.model_id
        self.context_window = creds.context_window
        self._steps = steps
        self._creds = creds
        self._sink = log_sink

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> AsyncIterator[LLMDelta]:
        self._sink.append(
            {
                "provider_id": self._creds.provider_id,
                "protocol": self._creds.protocol,
                "model_id": self._creds.model_id,
                "context_window": self.context_window,
                "max_output_tokens": self._creds.profile.max_output_tokens,
                "overrides": dict(overrides or {}),
                "system": messages[0]["content"] if messages and messages[0]["role"] == "system" else "",
            }
        )
        res = self._steps.pop(0) if self._steps else LLMResult(content="done", finish_reason="stop")
        if res.content:
            yield LLMDelta(content_delta=res.content)
        yield LLMDelta(finish_reason=res.finish_reason, result=res)

    async def complete(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int = 2048,
        overrides: dict[str, Any] | None = None,
    ) -> LLMResult:
        return LLMResult(content="summary", finish_reason="stop")


async def test_anthropic_adapter_streaming_thinking_and_cache() -> None:
    captured: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["url"] = str(req.url)
        captured["headers"] = dict(req.headers)
        captured["body"] = json.loads(req.content.decode("utf-8"))
        sse = "\n".join(
            [
                'data: {"type":"message_start","message":{"model":"claude-3-7-sonnet","usage":{"input_tokens":100,"cache_read_input_tokens":400,"output_tokens":0}}}',
                'data: {"type":"content_block_start","index":0,"content_block":{"type":"thinking","thinking":""}}',
                'data: {"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"Step-by-step"}}',
                'data: {"type":"content_block_stop","index":0}',
                'data: {"type":"content_block_start","index":1,"content_block":{"type":"text","text":""}}',
                'data: {"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"Hello Anthropic!"}}',
                'data: {"type":"content_block_stop","index":1}',
                'data: {"type":"content_block_start","index":2,"content_block":{"type":"tool_use","id":"tu_1","name":"read","input":{}}}',
                'data: {"type":"content_block_delta","index":2,"delta":{"type":"input_json_delta","partial_json":"{\\"path\\":\\"a.md\\"}"}}',
                'data: {"type":"content_block_stop","index":2}',
                'data: {"type":"message_delta","delta":{"stop_reason":"tool_use"},"usage":{"output_tokens":35}}',
                'data: {"type":"message_stop"}',
            ]
        )
        return httpx.Response(200, text=sse, headers={"Content-Type": "text/event-stream"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = AnthropicCompatibleAdapter(
            base_url="https://api.anthropic.test",
            api_key="sk-ant-test",
            model_id="claude-3-7-sonnet",
            client=client,
        )
        deltas = [
            d
            async for d in adapter.stream(
                [{"role": "system", "content": "SYS"}, {"role": "user", "content": "Hi"}],
                tools=[{"type": "function", "function": {"name": "read", "description": "Read", "parameters": {"type": "object"}}}],
                overrides={"thinking_effort": "high"},
            )
        ]

    assert captured["url"] == "https://api.anthropic.test/v1/messages"
    assert captured["headers"]["x-api-key"] == "sk-ant-test"
    assert captured["body"]["thinking"] == {"type": "enabled", "budget_tokens": 16384}
    assert captured["body"]["max_tokens"] > 16384
    final = deltas[-1].result
    assert final is not None
    assert final.content == "Hello Anthropic!"
    assert final.reasoning == "Step-by-step"
    assert final.finish_reason == "tool_calls"
    assert len(final.tool_calls) == 1 and final.tool_calls[0].name == "read"
    assert final.usage.cached_tokens == 400
    assert final.usage.prompt_tokens == 500
    assert final.usage.completion_tokens == 35

    # OpenAI thinking_effort mapping check
    resolved, _w, _p = ParameterResolver.resolve("o3-mini", {"thinking_effort": "medium"})
    assert resolved == {"reasoning_effort": "medium"}
    resolved_off, _w2, _p2 = ParameterResolver.resolve("o3-mini", {"thinking_effort": "off"})
    assert resolved_off == {}


async def test_v2_product_refactor_full_gateway_flow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = DatabaseManager.from_url(f"sqlite+aiosqlite:///{(tmp_path / 'gateway.db').as_posix()}")
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with db.session_factory() as s:
        s.add(InviteCode(code_hash=hash_invite_code("INV-V2"), initial_quota_usd=10, max_uses=5))
        await s.commit()

    recorded_calls: list[dict[str, Any]] = []
    script = [
        # Turn 1 (quick-start): standard answer on explicit platform model
        LLMResult(
            content="Welcome! Task started in default folder.",
            finish_reason="stop",
            usage=LLMUsage(prompt_tokens=1000, completion_tokens=50, cached_tokens=750, total_tokens=1050, cost_usd=0.01),
        ),
        # Turn 2: explicit custom Anthropic provider + thinking_effort=high; temp/max_tokens stripped
        LLMResult(
            content="Answered via custom Anthropic provider.",
            finish_reason="stop",
            usage=LLMUsage(prompt_tokens=1200, completion_tokens=60, cached_tokens=900, total_tokens=1260, cost_usd=0.02),
        ),
        # Turn 3: agent autonomously calls switch_mode(goal) -> completes goal
        LLMResult(
            content="This requires structured verification, switching to goal mode.",
            tool_calls=[
                LLMToolCall(
                    "tc_sw",
                    "switch_mode",
                    json.dumps(
                        {
                            "target_mode": "goal",
                            "reason": "Multi-step verification required",
                            "objective": "Verify workspace status",
                            "acceptance_criteria": ["Check files"],
                        }
                    ),
                )
            ],
            finish_reason="tool_calls",
            usage=LLMUsage(prompt_tokens=1400, completion_tokens=40, cached_tokens=1100, total_tokens=1440, cost_usd=0.01),
        ),
        LLMResult(
            content="All verified.",
            tool_calls=[
                LLMToolCall("tc_inspect", "glob", '{"pattern":"*"}'),
                LLMToolCall(
                    "tc_cg",
                    "complete_goal",
                    json.dumps({"summary": "Done", "evidence": [
                        {"tool_call_id": "tc_inspect", "observation": "Inspected the workspace"},
                    ]}),
                )
            ],
            finish_reason="tool_calls",
            usage=LLMUsage(prompt_tokens=1600, completion_tokens=30, cached_tokens=1300, total_tokens=1630, cost_usd=0.01),
        ),
        # Turn 4: /plan slash command active trigger
        LLMResult(
            content="Planning carefully in read-only mode.",
            finish_reason="stop",
            usage=LLMUsage(prompt_tokens=800, completion_tokens=20, cached_tokens=600, total_tokens=820, cost_usd=0.005),
        ),
    ]

    def _model_factory(creds: ResolvedLLMCredentials, _client: httpx.AsyncClient | None) -> _RecordingModel:
        return _RecordingModel(script, creds, recorded_calls)

    cfg = Settings(
        env="test",
        data_dir=tmp_path / "ws_v2",
        default_llm_base_url="https://platform.mock/v1",
        default_llm_api_key="sk-platform",
        default_llm_model="deepseek-v4.1-flash",
        default_llm_models=["deepseek-v4.1-flash", "ark-code-latest"],
    )
    app = create_app(
        settings=cfg,
        db=db,
        coordinator=InMemoryCoordinator(),
        model_factory=_model_factory,
        enable_process_pool=False,
    )

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            # --- 1. Profile & General Settings ---
            r_reg = await client.post(
                "/api/auth/register",
                json={
                    "username": "alice_dev",
                    "display_name": "Alice Lin",
                    "email": "alice@reverie.dev",
                    "password": "StrongPassword123!",
                    "invite_code": "INV-V2",
                },
            )
            assert r_reg.status_code == 201
            headers = {"X-CSRF-Token": r_reg.json()["csrf_token"]}
            assert r_reg.json()["user"]["display_name"] == "Alice Lin"

            r_prof = await client.patch(
                "/api/account/profile",
                headers=headers,
                json={"display_name": "Alice (Lead)", "avatar_url": "https://cdn.example/alice.png"},
            )
            assert r_prof.status_code == 200
            assert r_prof.json()["display_name"] == "Alice (Lead)"
            assert r_prof.json()["avatar_url"] == "https://cdn.example/alice.png"

            r_set = await client.patch(
                "/api/account/settings",
                headers=headers,
                json={
                    "theme": "dark", "language": "zh-CN", "default_thinking_effort": "low",
                    "bocha_api_key": "bocha-test-only",
                },
            )
            assert r_set.status_code == 200
            assert r_set.json()["theme"] == "dark"
            assert "bocha_api_key" not in r_set.json()
            assert (await client.get("/api/account/settings")).json()["default_thinking_effort"] == "low"

            async def _probe(provider: str, metadata: dict[str, Any]) -> str:
                assert provider == "bocha" and metadata["bocha_api_key"] == "bocha-test-only"
                return "no_results"

            monkeypatch.setattr(account_routes, "probe_web_search_provider", _probe)
            r_probe = await client.post(
                "/api/account/settings/web-search/test", headers=headers, json={"provider": "bocha"}
            )
            assert r_probe.status_code == 200
            assert r_probe.json() == {"provider": "bocha", "reachable": True, "status": "no_results"}

            # --- 2. Two-Level Providers & Proxy Model Discovery ---
            r_provs = await client.get("/api/providers")
            assert r_provs.status_code == 200
            provs = r_provs.json()["providers"]
            assert provs[0]["id"] == PLATFORM_PROVIDER_ID
            assert provs[0]["is_builtin"] is True
            assert "ark-code-latest" in provs[0]["enabled_models"]

            r_add_p = await client.post(
                "/api/providers",
                headers=headers,
                json={
                    "name": "My Claude Relay",
                    "protocol": "anthropic",
                    "base_url": "https://relay.example.com",
                    "api_key": "sk-ant-secret-9988",
                    "enabled_models": ["claude-3-7-sonnet", "claude-3-5-haiku"],
                    "model_capabilities": {
                        "claude-3-7-sonnet": {
                            "context_window": 700000,
                            "max_output_tokens": 12000,
                            "auto_compact_soft_tokens": 400000,
                        },
                    },
                },
            )
            assert r_add_p.status_code == 201
            custom_pid = r_add_p.json()["id"]
            assert r_add_p.json()["protocol"] == "anthropic"
            assert r_add_p.json()["masked_key"] == "sk-...9988"
            assert "secret" not in r_add_p.text
            assert r_add_p.json()["model_capabilities"]["claude-3-7-sonnet"]["context_window"] == 700000
            custom_capabilities = {
                "claude-3-7-sonnet": {
                    "context_window": 800000,
                    "max_output_tokens": 14000,
                    "auto_compact_soft_tokens": 420000,
                },
            }
            r_update = await client.patch(
                f"/api/providers/{custom_pid}",
                headers=headers,
                json={"model_capabilities_json": custom_capabilities},
            )
            assert r_update.status_code == 200
            assert r_update.json()["model_capabilities"] == custom_capabilities
            providers = (await client.get("/api/providers")).json()["providers"]
            assert next(p for p in providers if p["id"] == custom_pid)["model_capabilities"] == custom_capabilities
            invalid = await client.patch(
                f"/api/providers/{custom_pid}", headers=headers,
                json={"model_capabilities": {"claude-3-7-sonnet": {"context_window": -1}}},
            )
            assert invalid.status_code == 422

            # Proxy model discovery using the user-provider client dependency.
            orig_client = app.state.user_provider_client
            app.state.user_provider_client = httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(
                        200,
                        json={"data": [{"id": "claude-3-7-sonnet"}, {"id": "claude-3-5-haiku"}]},
                    )
                )
            )
            try:
                r_disc = await client.post(
                    "/api/providers/discover-models",
                    headers=headers,
                    json={"provider_id": custom_pid},
                )
                assert r_disc.status_code == 200
                assert r_disc.json()["reachable"] is True
                assert [m["id"] for m in r_disc.json()["models"]] == [
                    "claude-3-5-haiku",
                    "claude-3-7-sonnet",
                ]
            finally:
                await app.state.user_provider_client.aclose()
                app.state.user_provider_client = orig_client

            # --- 3. Quick-Start in Default Folder, Explicit Platform Model, Tri-State & Pin/Duplicate ---
            r_qs = await client.post(
                "/api/sessions/quick-start",
                headers=headers,
                json={
                    "content": "Analyze our workspace structure",
                    "provider_id": PLATFORM_PROVIDER_ID,
                    "model_id": "ark-code-latest",
                    "thinking_effort": "medium",
                    "model_overrides": {"temperature": 0.9, "max_tokens": 9999},
                },
            )
            assert r_qs.status_code == 200
            qs_sid = r_qs.headers["x-session-id"]
            qs_evs = _parse_sse(r_qs.text)
            assert qs_evs[0]["type"] == "session/start"
            assert qs_evs[0]["data"]["session"]["id"] == qs_sid

            # Platform choice must NOT be hijacked by custom provider, and temp/max_tokens stripped!
            assert recorded_calls[0]["provider_id"] == PLATFORM_PROVIDER_ID
            assert recorded_calls[0]["model_id"] == "ark-code-latest"
            assert recorded_calls[0]["overrides"] == {"thinking_effort": "medium"}

            # Completed turn transitions to unread; marking read returns idle.
            det1 = (await client.get(f"/api/sessions/{qs_sid}")).json()
            assert det1["task_state"] == "unread"
            assert det1["has_unread"] is True
            r_read = await client.post(f"/api/sessions/{qs_sid}/read", headers=headers)
            assert r_read.json()["task_state"] == "idle"

            # Explicit custom Anthropic provider on turn 2.
            r_t2 = await client.post(
                f"/api/sessions/{qs_sid}/messages",
                headers=headers,
                json={
                    "content": "Follow up with Claude",
                    "provider_id": custom_pid,
                    "model_id": "claude-3-7-sonnet",
                    "thinking_effort": "high",
                },
            )
            assert r_t2.status_code == 200
            assert recorded_calls[1]["provider_id"] == custom_pid
            assert recorded_calls[1]["protocol"] == "anthropic"
            assert recorded_calls[1]["model_id"] == "claude-3-7-sonnet"
            assert recorded_calls[1]["context_window"] == 800000
            assert recorded_calls[1]["max_output_tokens"] == 14000
            assert recorded_calls[1]["overrides"] == {"thinking_effort": "high"}

            # --- 4. Passive & Active Mode Collaboration ---
            r_t3 = await client.post(
                f"/api/sessions/{qs_sid}/messages",
                headers=headers,
                json={"content": "Verify everything thoroughly"},
            )
            evs_t3 = _parse_sse(r_t3.text)
            mode_ev = next(e for e in evs_t3 if e["type"] == "mode/changed")
            assert mode_ev["data"]["to_mode"] == "goal"
            assert mode_ev["data"]["trigger"] == "agent"
            assert (await client.get(f"/api/sessions/{qs_sid}")).json()["mode"] == "goal"

            # Active /plan slash command on a fresh session
            s2_id = (
                await client.post("/api/sessions", headers=headers, json={"title": "Slash Test"})
            ).json()["id"]
            r_t4 = await client.post(
                f"/api/sessions/{s2_id}/messages",
                headers=headers,
                json={"content": "/plan Refactor auth middleware"},
            )
            evs_t4 = _parse_sse(r_t4.text)
            assert any(
                e["type"] == "mode/changed" and e["data"]["to_mode"] == "plan" and e["data"]["trigger"] == "user"
                for e in evs_t4
            )
            assert (await client.get(f"/api/sessions/{s2_id}")).json()["mode"] == "plan"

            # Pin, rename, duplicate, and project tree ordering
            await client.patch(
                f"/api/sessions/{qs_sid}",
                headers=headers,
                json={"title": "Pinned Flagship", "is_pinned": True},
            )
            r_dup = await client.post(
                f"/api/sessions/{qs_sid}/duplicate",
                headers=headers,
                json={"title": "Flagship Clone"},
            )
            assert r_dup.status_code == 201
            dup_id = r_dup.json()["id"]
            assert r_dup.json()["mode"] == "goal"

            r_tree = await client.get("/api/projects/tree")
            assert r_tree.status_code == 200
            tree_projs = r_tree.json()["projects"]
            assert tree_projs[0]["is_default"] is True
            # Pinned session must come first in its project!
            assert tree_projs[0]["sessions"][0]["id"] == qs_sid
            assert tree_projs[0]["sessions"][0]["title"] == "Pinned Flagship"
            assert any(s["id"] == dup_id for s in tree_projs[0]["sessions"])

            # --- 5. Unified Extensions Fine-Grained Control & Token Estimate ---
            r_ext = await client.get("/api/extensions")
            assert r_ext.status_code == 200
            ext_body = r_ext.json()
            skill_names = {s["name"] for s in ext_body["skills"]}
            assert {"codebase-architecture-audit", "structured-research-synthesis", "data-analysis-report"} <= skill_names
            assert "academic-literature-review" not in skill_names
            initial_auto_tokens = ext_body["token_estimate"]["total_auto_injected_tokens"]
            assert initial_auto_tokens == 0

            r_auto = await client.patch(
                "/api/extensions/skills/builtin:data-analysis-report",
                headers=headers,
                json={"injection_mode": "auto", "triggers": ["data analysis"]},
            )
            assert r_auto.status_code == 200
            assert (await client.get("/api/extensions/token-estimate")).json()["skill_auto_tokens"] > 0

            # Disable the auto builtin skill -> auto token estimate drops to 0!
            r_dis = await client.patch(
                "/api/extensions/skills/builtin:data-analysis-report",
                headers=headers,
                json={"enabled": False},
            )
            assert r_dis.status_code == 200
            assert r_dis.json()["enabled"] is False
            est_after_disable = (await client.get("/api/extensions/token-estimate")).json()
            assert est_after_disable["skill_auto_tokens"] == 0

            # Create custom auto lorebook + MCP + preset
            r_lb = await client.post(
                "/api/extensions/lorebooks",
                headers=headers,
                json={
                    "name": "World Rules",
                    "content": "Reverie City is powered by optical crystals.",
                    "enabled": True,
                    "injection_mode": "auto",
                    "always_inject": True,
                },
            )
            assert r_lb.status_code == 201
            est_with_lb = (await client.get("/api/extensions/token-estimate")).json()
            assert est_with_lb["lorebook_auto_tokens"] > 0

            # --- 6. Workspace File Tree, Create/Rename & Removed Debug Routes ---
            proj_id = tree_projs[0]["id"]
            r_mk_dir = await client.post(
                f"/api/projects/{proj_id}/files/create",
                headers=headers,
                json={"path": "notes", "is_dir": True},
            )
            assert r_mk_dir.status_code == 201
            r_mk_file = await client.post(
                f"/api/projects/{proj_id}/files/create",
                headers=headers,
                json={"path": "notes/todo.md", "is_dir": False, "content": "# Todo\n- ship v2"},
            )
            assert r_mk_file.status_code == 201
            r_ren = await client.patch(
                f"/api/projects/{proj_id}/files/rename",
                headers=headers,
                json={"old_path": "notes/todo.md", "new_path": "notes/done.md"},
            )
            assert r_ren.status_code == 200
            assert r_ren.json()["path"] == "notes/done.md"

            r_files = await client.get(f"/api/projects/{proj_id}/files")
            assert r_files.status_code == 200
            root_names = {n["name"] for n in r_files.json()["tree"]}
            assert ".parsed" in root_names  # No hidden directory filtering
            assert "notes" in root_names

            # Removed endpoints return 404
            assert (await client.get(f"/api/projects/{proj_id}/files/archive")).status_code == 404
            search = await client.post(f"/api/projects/{proj_id}/kb/search", headers=headers, json={"query": "x"})
            assert search.status_code == 200
            assert search.json()["citations"] == []
            assert (
                await client.post(f"/api/projects/{uuid.uuid4()}/kb/search", headers=headers, json={"query": "x"})
            ).status_code == 404
            assert (await client.get("/api/eval/runs")).status_code == 404

            # --- 7. Status Popover Telemetry & On-Demand Per-Turn Flat Trace ---
            r_status = await client.get(f"/api/sessions/{qs_sid}/status")
            assert r_status.status_code == 200
            st = r_status.json()
            assert st["context"]["used_tokens"] > 0
            assert st["context"]["limit_tokens"] == st["context_window"] == 800000
            assert st["auto_compact_soft_tokens"] == 420000
            assert 0.0 <= st["context"]["cache_hit_rate"] <= 1.0
            assert st["quota"]["quota_usd_limit"] == pytest.approx(10.0)
            assert (await client.get(f"/api/sessions/{qs_sid}/prompt-view")).json()["context_window"] == 800000
            platform_status = (await client.get(f"/api/sessions/{s2_id}/status")).json()
            assert platform_status["context"]["limit_tokens"] == platform_status["context_window"] == 1000000
            assert platform_status["auto_compact_soft_tokens"] == 256000

            r_turns = await client.get(f"/api/sessions/{qs_sid}/turns")
            assert r_turns.status_code == 200
            assert len(r_turns.json()) == 3

            r_trace = await client.get(f"/api/sessions/{qs_sid}/turns/0/trace")
            assert r_trace.status_code == 200
            tr = r_trace.json()
            assert tr["prompt_tokens"] == 1000
            assert tr["cached_tokens"] == 750
            assert tr["cache_hit_rate"] == pytest.approx(0.75)
            assert len(tr["blocks"]) >= 2
            assert isinstance(tr["blocks"][0]["cache_hit"], bool)

            rollback = await client.post(f"/api/sessions/{qs_sid}/rollback", headers=headers)
            assert rollback.status_code == 200
            assert len((await client.get(f"/api/sessions/{qs_sid}/turns")).json()) == 2

    await db.dispose()
