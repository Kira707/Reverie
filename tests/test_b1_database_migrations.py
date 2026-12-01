"""B1.1 migration checks for clean and unversioned databases."""

from __future__ import annotations

import asyncio
from io import StringIO
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from backend.core.database import DatabaseManager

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
        assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == "0002_b1_1_schema"
        if legacy:
            project = await conn.execute(text("SELECT name, kb_generation FROM projects"))
            assert project.one() == ("Existing project", 1)
            chunk = await conn.execute(text("SELECT content, generation FROM knowledge_chunks"))
            assert chunk.one() == ("Existing chunk", 1)
            invite = await conn.execute(text("SELECT grant_role, used_count FROM invite_codes"))
            assert invite.one() == ("user", 2)
    await db.dispose()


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
