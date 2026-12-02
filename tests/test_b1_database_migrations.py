"""B1.1 migration checks for clean and unversioned databases."""

from __future__ import annotations

import asyncio
import json
import uuid
from io import StringIO
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from backend.core.config import Settings
from backend.core.database import DatabaseManager
from backend.core.redis import InMemoryCoordinator
from backend.main import create_app
from backend.models import Session
from backend.reverie_runtime.llm.types import LLMDelta, LLMResult, LLMToolCall
from backend.services.session_service import resolve_approval_mode

_ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


@pytest.mark.parametrize("legacy", [False, True])
async def test_upgrade_head_on_sqlite(tmp_path: Path, legacy: bool) -> None:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'migration.db').as_posix()}"
    config = Config(_ALEMBIC_INI, attributes={"database_url": url})
    db = DatabaseManager.from_url(url)
    if legacy:
        await asyncio.to_thread(command.upgrade, config, "0001_legacy_baseline")
        assert not await db.schema_is_ready()
        async with db.engine.begin() as conn:
            await conn.execute(text("DROP TABLE alembic_version"))
            await conn.execute(text("""
                INSERT INTO users
                    (id, username, display_name, email, password_hash, role, status, is_demo,
                     preferences_json, created_at)
                VALUES ('u1', 'legacy', '', 'legacy@example.com', 'hash', 'user', 'active', 0,
                        '{}', CURRENT_TIMESTAMP)
            """))
            await conn.execute(text("""
                INSERT INTO projects
                    (id, owner_id, name, description, is_default, rag_enabled, default_mode,
                     settings_json, created_at, updated_at)
                VALUES ('p1', 'u1', 'Existing project', '', 1, 1, 'standard',
                        '{}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """))
            await conn.execute(text("""
                INSERT INTO knowledge_chunks
                    (id, project_id, doc_name, chunk_index, content, metadata)
                VALUES ('k1', 'p1', 'legacy.md', 0, 'Existing chunk', '{}')
            """))
            await conn.execute(text("""
                INSERT INTO invite_codes (code_hash, initial_quota_usd, max_uses, used_count, created_at)
                VALUES ('legacy-hash', 1.0, 5, 2, CURRENT_TIMESTAMP)
            """))

    await asyncio.to_thread(command.upgrade, config, "head")
    await asyncio.to_thread(command.upgrade, config, "head")
    assert await db.schema_is_ready()
    async with db.engine.connect() as conn:
        assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == "0003_r3_session_ownership"
        if legacy:
            project = await conn.execute(text("SELECT name, kb_generation FROM projects"))
            assert project.one() == ("Existing project", 1)
            chunk = await conn.execute(text("SELECT content, generation FROM knowledge_chunks"))
            assert chunk.one() == ("Existing chunk", 1)
            invite = await conn.execute(text("SELECT grant_role, used_count FROM invite_codes"))
            assert invite.one() == ("user", 2)
    await db.dispose()


@pytest.mark.parametrize("already_at_b11", [False, True])
async def test_legacy_write_policy_still_suspends_mutations_after_migration(tmp_path, already_at_b11):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'approvals.db').as_posix()}"
    config = Config(_ALEMBIC_INI, attributes={"database_url": url})
    db = DatabaseManager.from_url(url)
    old_revision = "0002_b1_1_schema" if already_at_b11 else "0001_legacy_baseline"
    await asyncio.to_thread(command.upgrade, config, old_revision)

    user_id, project_id, session_id, new_session_id = [uuid.uuid4() for _ in range(4)]
    async with db.engine.begin() as conn:
        if already_at_b11:
            # Reproduce the original 0002 column definition from deployed databases.
            await conn.execute(text("ALTER TABLE sessions DROP COLUMN approval_mode"))
            await conn.execute(text(
                "ALTER TABLE sessions ADD COLUMN approval_mode VARCHAR(24) NOT NULL DEFAULT 'auto_edit'"
            ))
        await conn.execute(text("""
            INSERT INTO users
                (id, username, display_name, email, password_hash, role, status, is_demo,
                 preferences_json, created_at)
            VALUES (:id, 'legacy', '', 'legacy@example.test', 'hash', 'user', 'active', 0,
                    :prefs, CURRENT_TIMESTAMP)
        """), {"id": str(user_id), "prefs": json.dumps({"auto_approve_writes": already_at_b11})})
        await conn.execute(text("""
            INSERT INTO user_quotas (user_id, quota_usd_limit, quota_usd_used, updated_at)
            VALUES (:user, 5, 0, CURRENT_TIMESTAMP)
        """), {"user": str(user_id)})
        await conn.execute(text("""
            INSERT INTO projects
                (id, owner_id, name, description, is_default, rag_enabled, default_mode,
                 settings_json, created_at, updated_at)
            VALUES (:id, :user, 'Legacy project', '', 1, 0, 'standard',
                    :settings, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        """), {
            "id": str(project_id), "user": str(user_id),
            "settings": '{"auto_approve_writes": false}' if already_at_b11 else '{}',
        })
        inserts = [(session_id, None, "{}")]
        if already_at_b11:
            inserts.append((new_session_id, session_id, '{"session":{"approval_mode":"auto_edit"}}'))
        for sid, parent, snapshot in inserts:
            await conn.execute(text("""
                INSERT INTO sessions
                    (id, project_id, user_id, parent_id, title, mode, status, is_pinned, has_unread,
                     model_overrides_json, created_at, updated_at)
                VALUES (:id, :project, :user, :parent, 'Fixture', 'standard', 'idle', 0, 0,
                        '{}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """), {"id": str(sid), "project": str(project_id), "user": str(user_id),
                   "parent": str(parent) if parent else None})
            await conn.execute(text("""
                INSERT INTO session_events (session_id, seq, type, time_ms, data)
                VALUES (:id, 0, 'session/start', 0, :snapshot)
            """), {"id": str(sid), "snapshot": snapshot})

    await asyncio.to_thread(command.upgrade, config, "head")
    assert await db.schema_is_ready()
    async with db.session_factory() as session:
        assert (await session.get(Session, session_id)).approval_mode is None
        if already_at_b11:
            explicit = await session.get(Session, new_session_id)
            assert explicit.approval_mode == "auto_edit"
            assert explicit.parent_id == session_id

    class WriteModel:
        model_id = "deepseek-chat"
        context_window = 8192

        async def stream(self, *_args, **_kwargs):
            yield LLMDelta(finish_reason="tool_calls", result=LLMResult(
                content="", finish_reason="tool_calls", tool_calls=[
                    LLMToolCall("legacy-write", "write", '{"path":"guarded.txt","content":"guarded"}'),
                ],
            ))

    app = create_app(
        settings=Settings(
            _env_file=None, env="test", database_url=url, data_dir=tmp_path / "workspaces",
            default_llm_base_url="https://mock.local/v1", default_llm_api_key="test-key",
        ),
        db=db, coordinator=InMemoryCoordinator(), model_factory=lambda *_args: WriteModel(),
        enable_process_pool=False,
    )
    try:
        async with app.router.lifespan_context(app):
            manager = app.state.turn_manager
            cursor = await manager.start_turn(user_id=user_id, session_id=session_id, content="Write guarded.txt")
            assert cursor == 0
            async with asyncio.timeout(3):
                await manager._executions[str(session_id)].task
            log = await app.state.event_store.read(str(session_id))
            assert log[0].type == "session/start"
            assert log[-2].type == "tool/approval" and log[-2].data["name"] == "write"
            assert log[-1].type == "step/end" and log[-1].data["suspended"] is True
            async with db.session_factory() as session:
                assert (await session.get(Session, session_id)).status == "awaiting_approval"
            assert not (app.state.project_service.workspace_path(project_id) / "guarded.txt").exists()
    finally:
        await db.dispose()


def test_legacy_approval_modes_fail_closed_and_preserve_explicit_policy():
    assert resolve_approval_mode(None, None, {}, {}) == "confirm_mutations"
    assert resolve_approval_mode(None, None, {"auto_approve_writes": "true"}, {}) == "confirm_mutations"
    malformed = {"auto_approve_writes": True, "auto_approve_exec": "true"}
    assert resolve_approval_mode(None, None, malformed, {}) == "confirm_mutations"
    assert resolve_approval_mode(None, None, {}, {"auto_approve_writes": True}) == "auto_edit"
    mixed = {"auto_approve_writes": False, "auto_approve_exec": True}
    assert resolve_approval_mode(None, None, mixed, {}) == "confirm_mutations"
    assert resolve_approval_mode(None, "auto_edit", mixed, {}) == "auto_edit"


def test_postgres_migration_renders_native_types_and_indexes() -> None:
    output = StringIO()
    config = Config(
        _ALEMBIC_INI, output_buffer=output,
        attributes={"database_url": "postgresql+asyncpg://localhost/reverie"},
    )
    command.upgrade(config, "head", sql=True)
    ddl = output.getvalue()
    assert ddl.index("CREATE EXTENSION IF NOT EXISTS vector") < ddl.index("VECTOR(1536)")
    assert "USING hnsw (embedding vector_cosine_ops)" in ddl
    assert "USING gin (tsv)" in ddl
    assert "ADD COLUMN model_capabilities_json JSONB DEFAULT '{}'" in ddl
    assert "CREATE TABLE usage_ledger" in ddl
    assert "cost_usd NUMERIC(12, 6) NOT NULL" in ddl
