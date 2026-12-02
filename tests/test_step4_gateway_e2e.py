"""Step 4 & 5 end-to-end async FastAPI gateway verification."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import uuid
import zipfile
from collections.abc import AsyncIterator
from contextlib import aclosing
from pathlib import Path
from typing import Any

import httpx
import pymupdf
import pytest
from asyncpg import InvalidPasswordError
from sqlalchemy import select

from backend.core.config import Settings
from backend.core.database import DatabaseManager
from backend.core.redis import InMemoryCoordinator
from backend.core.security import hash_invite_code, hash_password
from backend.main import create_app
from backend.models import Base, InviteCode, Session, SessionEventRecord, User
from backend.reverie_runtime.events import LLM_USAGE, STEP_START, now_ms
from backend.reverie_runtime.llm.types import LLMDelta, LLMResult, LLMToolCall, LLMUsage
from backend.services.project_service import ProjectService
from backend.services.quota_service import ResolvedLLMCredentials


class QueuedModelAdapter:
    """Replays pre-queued LLMResult turns across multiple HTTP SSE requests."""

    def __init__(self, script: list[LLMResult]) -> None:
        self.model_id = "deepseek-chat"
        self.context_window = 128000
        self._script = script

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> AsyncIterator[LLMDelta]:
        result = self._script.pop(0)
        for idx in range(0, max(1, len(result.content)), 16):
            chunk = result.content[idx : idx + 16]
            if chunk:
                yield LLMDelta(content_delta=chunk)
        yield LLMDelta(finish_reason=result.finish_reason, result=result)

    async def complete(
        self,
        messages: list[dict[str, Any]],
        max_tokens: int = 2048,
        overrides: dict[str, Any] | None = None,
    ) -> LLMResult:
        return self._script.pop(0)


def _parse_sse_events(body: str) -> tuple[list[dict[str, Any]], bool]:
    events: list[dict[str, Any]] = []
    saw_done = False
    for line in body.splitlines():
        if not line.startswith("data: "):
            continue
        payload = line[6:].strip()
        if payload == "[DONE]":
            saw_done = True
            continue
        events.append(json.loads(payload))
    return events, saw_done


def _make_sample_pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    pdf_bytes = doc.tobytes()
    doc.close()
    return pdf_bytes


@pytest.mark.parametrize("production", [False, True])
async def test_cold_start_first_admin_turn_and_download(tmp_path: Path, production: bool) -> None:
    invite = "test-bootstrap-admin"
    production_settings = {
        "jwt_secret": "test-production-secret-across-workers",
        "byok_master_key": "f" * 64,
        "cookie_secure": True,
        "admin_bootstrap_invite": invite,
    } if production else {"admin_bootstrap_invite": ""}
    cfg = Settings(
        _env_file=None,
        env="prod" if production else "dev",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'cold.db').as_posix()}",
        data_dir=tmp_path / "workspaces",
        default_llm_base_url="https://mock.llm.local/v1",
        default_llm_api_key="test-platform-key",
        **production_settings,
    )
    adapter = QueuedModelAdapter([
        LLMResult(
            content="Saving the first result.",
            tool_calls=[
                LLMToolCall("write-1", "write", json.dumps({"path": "first.md", "content": "Ready"})),
            ],
            finish_reason="tool_calls",
        ),
        LLMResult(content="Saved the first result."),
    ])
    app = create_app(
        settings=cfg, coordinator=InMemoryCoordinator(), model_factory=lambda *_: adapter,
        enable_process_pool=False,
    )
    assert not (tmp_path / "cold.db").exists()
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=transport, base_url="https://testserver",
    ) as client:
        assert (await client.get("/api/health/live")).status_code == 200
        assert (await client.get("/api/health/ready")).status_code == 200
        assert (await client.get("/api/health")).json()["ready"] is True
        credentials = {"password": "FirstAdminPass123!"}
        if production:
            response = await client.post(
                "/api/auth/register",
                json={**credentials, "username": "uninvited", "email": "uninvited@example.com"},
            )
            assert response.status_code == 401
            credentials["invite_code"] = invite

        registrations = await asyncio.gather(*(
            client.post("/api/auth/register", json={
                **credentials, "username": name, "email": f"{name}@example.com",
            })
            for name in ("first", "second")
        ))
        assert sorted(response.status_code for response in registrations) == [201, 401]
        winner = next(response.json()["user"] for response in registrations if response.status_code == 201)
        assert winner["role"] == "admin"

        client.cookies.clear()
        login = await client.post("/api/auth/login", json={
            "username_or_email": winner["username"], "password": credentials["password"],
        })
        assert login.status_code == 200
        assert login.json()["user"]["role"] == "admin"
        headers = {"X-CSRF-Token": login.json()["csrf_token"]}
        projects = await client.get("/api/projects")
        assert projects.status_code == 200
        default_project, = projects.json()
        assert default_project["is_default"] is True
        created = await client.post("/api/projects", headers=headers, json={"name": "First task"})
        assert created.status_code == 201
        project_id = created.json()["id"]
        assert (await client.get(f"/api/projects/{project_id}")).status_code == 200
        session = await client.post("/api/sessions", headers=headers, json={"project_id": project_id})
        assert session.status_code == 201
        turn = await client.post(
            f"/api/sessions/{session.json()['id']}/messages", headers=headers,
            json={"content": "Save the first result as a file."},
        )
        assert turn.status_code == 200
        events, done = _parse_sse_events(turn.text)
        assert done
        assert any(event["type"] == "turn/end" for event in events)
        download = await client.get(
            f"/api/projects/{project_id}/files/download", params={"path": "first.md"},
        )
        assert download.status_code == 200
        assert download.content == b"Ready"

    if production:
        async with app.router.lifespan_context(app):
            async with app.state.db.session_factory() as db:
                record = (await db.scalars(select(InviteCode))).one()
                assert record.code_hash == hash_invite_code(invite)
                assert (record.grant_role, record.max_uses, record.used_count) == ("admin", 1, 1)


async def test_bootstrap_rolls_back_if_workspace_seed_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    invite = "test-bootstrap-admin"
    cfg = Settings(
        _env_file=None, env="test", bootstrap_open_first_admin=False, admin_bootstrap_invite=invite,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'rollback.db').as_posix()}",
        data_dir=tmp_path / "workspaces",
    )
    app = create_app(settings=cfg, coordinator=InMemoryCoordinator(), enable_process_pool=False)

    def fail_seed(*_args: object) -> None:
        raise OSError("simulated workspace failure")

    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
    ) as client:
        payload = {"username": "first", "email": "first@example.com", "password": "TestPassword1!"}
        assert (await client.post("/api/auth/register", json=payload)).status_code == 401
        payload["invite_code"] = invite
        with monkeypatch.context() as patch:
            patch.setattr(ProjectService, "_seed_demo_paper", fail_seed)
            assert (await client.post("/api/auth/register", json=payload)).status_code == 500
        assert list(cfg.data_dir.iterdir()) == []
        retry = await client.post("/api/auth/register", json=payload)
        assert retry.status_code == 201
        assert retry.json()["user"]["role"] == "admin"


async def test_live_and_ready_distinguish_missing_schema_and_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = Settings(
        _env_file=None, env="test", auto_init_schema=False, admin_bootstrap_invite="",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'uninitialized.db').as_posix()}",
    )
    app = create_app(settings=cfg, coordinator=InMemoryCoordinator(), enable_process_pool=False)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver",
    ) as client:
        ready = await client.get("/api/health/ready")
        assert ready.status_code == 503
        assert ready.json()["reason"] == "schema_incomplete"
        assert (await client.get("/api/health/live")).status_code == 200
        assert (await client.get("/api/health")).json()["ready"] is False

        async def unavailable(_db: DatabaseManager) -> bool:
            raise InvalidPasswordError("private connection details")

        monkeypatch.setattr(DatabaseManager, "schema_is_ready", unavailable)
        ready = await client.get("/api/health/ready")
        assert ready.status_code == 503
        assert ready.json() == {"status": "unavailable", "reason": "database_unavailable"}
        assert (await client.get("/api/health/live")).status_code == 200


async def test_production_startup_requires_bootstrap_invite() -> None:
    cfg = Settings(
        _env_file=None, env="prod", jwt_secret="a" * 40, byok_master_key="f" * 64,
        cookie_secure=True, admin_bootstrap_invite="",
    )
    app = create_app(settings=cfg, enable_process_pool=False)
    with pytest.raises(RuntimeError, match="REVERIE_ADMIN_BOOTSTRAP_INVITE"):
        async with app.router.lifespan_context(app):
            pytest.fail("Production startup accepted an empty bootstrap invite")


async def test_full_m1_backend_gateway_flow(tmp_path: Path) -> None:
    # SSE readers and the detached runner need separate database connections.
    db = DatabaseManager.from_url(f"sqlite+aiosqlite:///{(tmp_path / 'gateway.db').as_posix()}")
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Seed an admin user and initial invite code.
    async with db.session_factory() as s:
        admin = User(
            username="rootadmin",
            email="admin@reverie.dev",
            password_hash=hash_password("AdminPass123!"),
            role="admin",
            status="active",
        )
        s.add(admin)
        await s.flush()
        s.add(
            InviteCode(
                code_hash=hash_invite_code("INVITE-M1-DEMO"),
                created_by=admin.id,
                initial_quota_usd=5,
                max_uses=5,
                used_count=0,
            )
        )
        await s.commit()

    scripted_turns = [
        # Turn 1, Step 0: glob workspace
        LLMResult(
            content="Let me locate the parsed paper first.",
            tool_calls=[LLMToolCall(id="tc_glob", name="glob", arguments='{"pattern":".parsed/*.md"}')],
            finish_reason="tool_calls",
            usage=LLMUsage(prompt_tokens=300, completion_tokens=40, cached_tokens=0, total_tokens=340, cost_usd=0.05),
        ),
        # Turn 1, Step 1: read paper & write notes (produces ui_diff)
        LLMResult(
            content="Found it. Reading and saving extracted findings.",
            tool_calls=[
                LLMToolCall(id="tc_read", name="read", arguments='{"path":".parsed/reverie_architecture_paper.md","start_line":1,"end_line":30}'),
                LLMToolCall(id="tc_write", name="write", arguments='{"path":"findings.md","content":"# Findings\\nPrefix cache hit rate: 94.2%\\n"}'),
            ],
            finish_reason="tool_calls",
            usage=LLMUsage(prompt_tokens=600, completion_tokens=60, cached_tokens=300, total_tokens=660, cost_usd=0.08),
        ),
        # Turn 1, Step 2: final answer
        LLMResult(
            content="The paper reports a 94.2% prefix cache hit rate and 88.5% Gold Document Recall.",
            finish_reason="stop",
            usage=LLMUsage(prompt_tokens=800, completion_tokens=30, cached_tokens=600, total_tokens=830, cost_usd=0.07),
        ),
        # Turn 2 (will be rolled back)
        LLMResult(
            content="Temporary answer that will be rolled back.",
            finish_reason="stop",
            usage=LLMUsage(prompt_tokens=900, completion_tokens=20, cached_tokens=700, total_tokens=920, cost_usd=0.02),
        ),
    ]

    model_adapter = QueuedModelAdapter(scripted_turns)

    def model_factory(_creds: ResolvedLLMCredentials, _client: httpx.AsyncClient | None) -> QueuedModelAdapter:
        return model_adapter

    cfg = Settings(
        env="test",
        data_dir=tmp_path / "workspaces",
        default_llm_base_url="https://mock.llm.local/v1",
        default_llm_api_key="sk-platform-trial",
        default_llm_model="deepseek-chat",
    )
    coord = InMemoryCoordinator()
    app = create_app(
        settings=cfg,
        db=db,
        coordinator=coord,
        model_factory=model_factory,
        enable_process_pool=False,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Register with invite code -> sets HttpOnly JWT & CSRF cookies + seeds demo paper project.
            r_reg = await client.post(
                "/api/auth/register",
                json={
                    "username": "researcher",
                    "email": "res@reverie.dev",
                    "password": "StrongPassword123!",
                    "invite_code": "INVITE-M1-DEMO",
                },
            )
            assert r_reg.status_code == 201, r_reg.text
            csrf_token = r_reg.json()["csrf_token"]
            user_id = uuid.UUID(r_reg.json()["user"]["id"])

            # Mutating request without CSRF header must be rejected with 403.
            r_no_csrf = await client.post("/api/projects", json={"name": "Blocked"})
            assert r_no_csrf.status_code == 403

            headers = {"X-CSRF-Token": csrf_token}

            # 2. Verify pre-seeded default project exists out of the box.
            r_projs = await client.get("/api/projects")
            assert r_projs.status_code == 200
            projects = r_projs.json()
            assert len(projects) == 1
            project_id = projects[0]["id"]
            assert projects[0]["is_default"] is True

            # 3. Upload a real PDF and verify companion Markdown + catalog.json generation.
            pdf_bytes = _make_sample_pdf_bytes("Reverie Companion PDF Test Content 2026")
            r_up = await client.post(
                f"/api/projects/{project_id}/files?await_parse=true",
                headers=headers,
                files={"file": ("sample_study.pdf", pdf_bytes, "application/pdf")},
            )
            assert r_up.status_code == 201, r_up.text
            up_body = r_up.json()
            assert up_body["parse_status"] == "completed"
            path_hash = hashlib.sha256(b"sample_study.pdf").hexdigest()[:32]
            assert up_body["parsed_path"] == f".parsed/v2/{path_hash}.md"

            r_prev = await client.get(
                f"/api/projects/{project_id}/files/preview",
                params={"path": up_body["parsed_path"]},
            )
            assert r_prev.status_code == 200
            assert "Reverie Companion PDF Test Content 2026" in r_prev.json()["content"]

            # Path traversal attempt via preview API must return 400.
            r_bad_path = await client.get(
                f"/api/projects/{project_id}/files/preview",
                params={"path": "../../etc/passwd"},
            )
            assert r_bad_path.status_code == 400

            # One-click ZIP archive endpoint has been intentionally removed (404).
            r_zip = await client.get(f"/api/projects/{project_id}/files/archive")
            assert r_zip.status_code == 404

            # 4. Create session and run multi-step autonomous retrieval over SSE.
            r_sess = await client.post(
                "/api/sessions",
                headers=headers,
                json={"project_id": project_id, "title": "Paper Analysis"},
            )
            assert r_sess.status_code == 201
            session_id = r_sess.json()["id"]

            r_sse = await client.post(
                f"/api/sessions/{session_id}/messages",
                headers=headers,
                json={"content": "Find the prefix cache hit rate in the demo paper and save findings.md"},
            )
            assert r_sse.status_code == 200
            events, saw_done = _parse_sse_events(r_sse.text)
            assert saw_done is True
            assert any(e["type"] == "tool/result" and e["data"]["name"] == "write" and "+# Findings" in e["data"].get("ui_diff", "") for e in events)
            final_assistant = [e for e in events if e["type"] == "assistant/message"][-1]
            assert "94.2%" in final_assistant["data"]["content"]

            # Verify trial quota was atomically charged (0.05 + 0.08 + 0.07 = 0.20 USD).
            r_quota = await client.get("/api/account/quota")
            assert r_quota.status_code == 200
            assert r_quota.json()["quota_usd_used"] == pytest.approx(0.20, rel=1e-4)

            # 5. Create a BYOK key and ensure only masked tail is echoed.
            r_key = await client.post(
                "/api/account/api-keys",
                headers=headers,
                json={
                    "provider": "volcengine",
                    "label": "Ark Coding",
                    "base_url": "https://ark.cn-beijing.volces.com/api/coding/v3",
                    "api_key": "sk-secret-key-9876543210",
                    "default_model": "ark-code-latest",
                },
            )
            assert r_key.status_code == 201
            assert r_key.json()["masked_key"] == "sk-...3210"
            assert "987654" not in r_key.text

            # 6. Insert a child subagent session directly to verify full lineage retention & usage aggregation.
            async with db.session_factory() as s:
                child = Session(
                    project_id=uuid.UUID(project_id),
                    user_id=user_id,
                    parent_id=uuid.UUID(session_id),
                    title="Child Researcher",
                    mode="standard",
                    status="idle",
                    agent_role="researcher",
                )
                s.add(child)
                await s.flush()
                s.add_all(
                    [
                        SessionEventRecord(session_id=child.id, seq=0, type=STEP_START, time_ms=now_ms(), data={"step": 0}),
                        SessionEventRecord(
                            session_id=child.id,
                            seq=1,
                            type=LLM_USAGE,
                            time_ms=now_ms(),
                            data={"prompt_tokens": 100, "completion_tokens": 50, "cached_tokens": 20, "total_tokens": 150, "cost_usd": 0.01},
                        ),
                    ]
                )
                await s.commit()
                child_id = str(child.id)

            # 7. Fork from stable assistant/message seq.
            fork_seq = final_assistant["seq"]
            r_fork = await client.post(
                f"/api/sessions/{session_id}/fork",
                headers=headers,
                params={"seq": fork_seq},
            )
            assert r_fork.status_code == 201, r_fork.text
            fork_body = r_fork.json()
            assert fork_body["forked_from_id"] == session_id
            assert fork_body["forked_at_seq"] == fork_seq

            # Fork from non-assistant seq must fail cleanly with 400.
            r_bad_fork = await client.post(
                f"/api/sessions/{session_id}/fork",
                headers=headers,
                params={"seq": 0},
            )
            assert r_bad_fork.status_code == 400

            # GET /api/sessions must return full lineage (parent + child + fork) with metrics!
            r_list = await client.get("/api/sessions", params={"project_id": project_id})
            assert r_list.status_code == 200
            sess_map = {item["id"]: item for item in r_list.json()}
            assert {session_id, child_id, fork_body["id"]} <= set(sess_map.keys())
            assert sess_map[child_id]["parent_id"] == session_id
            assert sess_map[child_id]["agent_role"] == "researcher"
            assert sess_map[child_id]["step_count"] == 1
            assert sess_map[child_id]["total_tokens"] == 150
            assert sess_map[session_id]["step_count"] == 3
            assert sess_map[session_id]["total_tokens"] == 340 + 660 + 830

            # Parent detail must aggregate parent + child usage.
            r_detail = await client.get(f"/api/sessions/{session_id}")
            assert r_detail.status_code == 200
            usage = r_detail.json()["usage"]
            assert usage["child_session_count"] == 1
            assert usage["total_tokens"] == (340 + 660 + 830) + 150

            # 8. Roll back the second turn and verify its immutable tombstone and projected context.
            r_sse2 = await client.post(
                f"/api/sessions/{session_id}/messages",
                headers=headers,
                json={"content": "Follow-up question"},
            )
            assert r_sse2.status_code == 200
            r_rb = await client.post(f"/api/sessions/{session_id}/rollback", headers=headers)
            assert r_rb.status_code == 200, r_rb.text
            rollback = r_rb.json()
            assert rollback["session_id"] == session_id
            assert rollback["restored_user_text"] == "Follow-up question"
            assert rollback["reverted_to_seq"] == rollback["rolled_back_user_seq"] - 1
            page = await client.get(f"/api/sessions/{session_id}/events/page", params={"conversation_only": False})
            assert page.json()["events"][-1]["type"] == "turn/rolled_back"
            assert page.json()["events"][-1]["data"]["target_user_seq"] == rollback["rolled_back_user_seq"]

            r_dup = await client.post(f"/api/sessions/{session_id}/duplicate", headers=headers)
            assert r_dup.status_code == 201
            dup_id = r_dup.json()["id"]
            assert r_dup.json()["project_id"] == project_id

            # Prompt view preserves static system block.
            r_pv = await client.get(f"/api/sessions/{session_id}/prompt-view")
            assert r_pv.status_code == 200
            pv = r_pv.json()
            assert pv["blocks"][0]["category"] == "system_core"
            assert all("Follow-up question" not in str(m.get("content") or "") for m in pv["messages"])

            # Duplication preserves the rollback projection.
            r_dup_pv = await client.get(f"/api/sessions/{dup_id}/prompt-view")
            assert r_dup_pv.status_code == 200
            assert r_dup_pv.json()["messages"] == pv["messages"]

            # 9. Reconnect replay via after_seq and status reconciliation after simulated crash.
            r_replay = await client.get(f"/api/sessions/{session_id}/stream", params={"after_seq": fork_seq})
            assert r_replay.status_code == 200
            replayed, replay_done = _parse_sse_events(r_replay.text)
            assert replay_done is True
            assert all(e["seq"] > fork_seq for e in replayed)

            # Simulate stale running status left behind by a crashed worker.
            async with db.session_factory() as s:
                stale = await s.get(Session, uuid.UUID(session_id))
                assert stale is not None
                stale.status = "running"
                await s.commit()

            r_healed = await client.get(f"/api/sessions/{session_id}")
            assert r_healed.status_code == 200
            assert r_healed.json()["status"] == "idle"

    await db.dispose()


async def test_live_interrupt_and_process_pool_pdf_parsing(tmp_path: Path) -> None:
    """Verify real ProcessPoolExecutor(max_workers=1) PDF parsing and mid-stream cooperative interrupt."""
    # SSE readers and the detached runner need separate database connections.
    db = DatabaseManager.from_url(f"sqlite+aiosqlite:///{(tmp_path / 'gateway.db').as_posix()}")
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with db.session_factory() as s:
        s.add(
            InviteCode(
                code_hash=hash_invite_code("INVITE-POOL"),
                initial_quota_usd=5,
                max_uses=2,
                used_count=0,
            )
        )
        await s.commit()

    stream_started = asyncio.Event()
    interrupt_requested = asyncio.Event()

    class PausedModelAdapter(QueuedModelAdapter):
        async def stream(self, *args, **kwargs) -> AsyncIterator[LLMDelta]:
            async with aclosing(super().stream(*args, **kwargs)) as deltas:
                yield await anext(deltas)
                stream_started.set()
                await interrupt_requested.wait()
                async for delta in deltas:
                    yield delta

    paused_adapter = PausedModelAdapter([LLMResult(content="A" * 200, finish_reason="stop")])

    cfg = Settings(
        env="test",
        data_dir=tmp_path / "ws_pool",
        default_llm_base_url="https://mock.llm.local/v1",
        default_llm_api_key="sk-trial",
        default_llm_model="deepseek-chat",
    )
    app = create_app(
        settings=cfg,
        db=db,
        coordinator=InMemoryCoordinator(),
        model_factory=lambda _c, _h: paused_adapter,
        enable_process_pool=True,
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_reg = await client.post(
                "/api/auth/register",
                json={
                    "username": "pooluser",
                    "email": "pool@reverie.dev",
                    "password": "StrongPassword123!",
                    "invite_code": "INVITE-POOL",
                },
            )
            assert r_reg.status_code == 201
            headers = {"X-CSRF-Token": r_reg.json()["csrf_token"]}
            project_id = (await client.get("/api/projects")).json()[0]["id"]

            # Real ProcessPoolExecutor companion parsing check.
            pdf_bytes = _make_sample_pdf_bytes("ProcessPool Isolated PDF Payload")
            r_up = await client.post(
                f"/api/projects/{project_id}/files?await_parse=true",
                headers=headers,
                files={"file": ("isolated.pdf", pdf_bytes, "application/pdf")},
            )
            assert r_up.status_code == 201, r_up.text
            assert r_up.json()["parse_status"] == "completed"
            prev = await client.get(
                f"/api/projects/{project_id}/files/preview",
                params={"path": "isolated.pdf"},
            )
            assert prev.json()["parse_status"] == "ready"
            assert prev.json()["parsed_path"] == r_up.json()["parsed_path"]
            assert "ProcessPool Isolated PDF Payload" in prev.json()["parsed_content"]

            # Start slow turn in background via TurnManager, interrupt mid-stream, and inspect SSE events.
            sess_id = (
                await client.post(
                    "/api/sessions",
                    headers=headers,
                    json={"project_id": project_id, "title": "Interrupt Test"},
                )
            ).json()["id"]

            async def _trigger_interrupt() -> None:
                try:
                    await asyncio.wait_for(stream_started.wait(), timeout=10)
                    r_int = await client.post(f"/api/sessions/{sess_id}/interrupt", headers=headers)
                    assert r_int.status_code == 200
                    assert r_int.json()["was_active"] is True
                finally:
                    interrupt_requested.set()

            int_task = asyncio.create_task(_trigger_interrupt())
            r_stream = await client.post(
                f"/api/sessions/{sess_id}/messages",
                headers=headers,
                json={"content": "Write a very long response"},
            )
            await int_task
            assert r_stream.status_code == 200
            evs, done = _parse_sse_events(r_stream.text)
            assert done is True
            assert any(e["type"] == "agent/interrupt" for e in evs)
            assert any(e["type"] == "turn/end" and e["data"]["stop_reason"] == "interrupted" for e in evs)

    await db.dispose()
