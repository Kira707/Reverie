"""Step 1 verification: core utilities, path security, coordinator, and ORM tables."""

from __future__ import annotations

import os
import time
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from backend.core.config import Settings
from backend.core.database import DatabaseManager
from backend.core.errors import AuthError, PermissionDeniedError, RateLimitError
from backend.core.paths import PathContainmentError, WorkspaceManager, contained_path
from backend.core.redis import InMemoryCoordinator
from backend.core.security import (
    create_access_token,
    decode_access_token,
    decrypt_api_key,
    encrypt_api_key,
    generate_csrf_token,
    hash_invite_code,
    hash_password,
    mask_api_key,
    verify_csrf_token,
    verify_password,
)
from backend.models import (
    InviteCode,
    KnowledgeChunk,
    Project,
    Session,
    SessionEventRecord,
    UsageLedger,
    User,
    UserApiKey,
    UserQuota,
)


def test_prod_config_rejects_insecure_defaults() -> None:
    with pytest.raises(ValueError, match="REVERIE_JWT_SECRET"):
        Settings(env="prod")

    with pytest.raises(ValueError, match="REVERIE_BYOK_MASTER_KEY"):
        Settings(env="prod", jwt_secret="a" * 40)

    with pytest.raises(ValueError, match="REVERIE_COOKIE_SECURE"):
        Settings(env="prod", jwt_secret="a" * 40, byok_master_key="f" * 64, cookie_secure=False)

    ok = Settings(env="prod", jwt_secret="a" * 40, byok_master_key="f" * 64, cookie_secure=True)
    assert ok.env == "prod"


def test_security_primitives() -> None:
    hashed = hash_password("correct-horse-battery")
    assert verify_password("correct-horse-battery", hashed)
    assert not verify_password("wrong-password", hashed)

    token = create_access_token(user_id="u-1", role="admin", secret="s" * 32)
    payload = decode_access_token(token, secret="s" * 32)
    assert payload["sub"] == "u-1"
    assert payload["role"] == "admin"
    with pytest.raises(AuthError):
        decode_access_token(token, secret="x" * 32)

    csrf = generate_csrf_token()
    verify_csrf_token(csrf, csrf)
    with pytest.raises(PermissionDeniedError):
        verify_csrf_token(csrf, "different")

    master_key = "ab" * 32
    blob = encrypt_api_key("sk-test-1234567890", master_key, aad=b"user-1")
    assert decrypt_api_key(blob, master_key, aad=b"user-1") == "sk-test-1234567890"
    with pytest.raises(AuthError):
        decrypt_api_key(blob, master_key, aad=b"user-2")
    assert mask_api_key("sk-test-1234567890") == "sk-...7890"
    assert len(hash_invite_code("INVITE-001")) == 64


def test_contained_path_security(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    ok = contained_path(ws, "docs/paper.md")
    assert ok == (ws / "docs" / "paper.md").resolve()

    for bad in [
        "../outside.txt",
        "a/../../outside.txt",
        "/etc/passwd",
        "\\Windows\\System32",
        "C:\\Windows\\win.ini",
        "dir/\x00evil.txt",
    ]:
        with pytest.raises(PathContainmentError):
            contained_path(ws, bad)

    # Symlink escape check (skip only if OS privileges disallow symlink creation).
    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret", encoding="utf-8")
    link_path = ws / "escape_link.txt"
    try:
        os.symlink(outside, link_path)
    except OSError:
        pytest.skip("OS does not allow unprivileged symlinks")
    else:
        with pytest.raises(PathContainmentError):
            contained_path(ws, "escape_link.txt")

    mgr = WorkspaceManager(ws, max_bytes=16)
    (ws / "a.txt").write_bytes(b"0123456789")
    with pytest.raises(ValueError, match="quota"):
        mgr.check_quota(10)


async def test_coordinator_rate_limit_and_locks() -> None:
    coord = InMemoryCoordinator()
    for _ in range(3):
        await coord.check_rate_limit("u1", limit=3, window_s=60)
    with pytest.raises(RateLimitError):
        await coord.check_rate_limit("u1", limit=3, window_s=60)

    assert await coord.acquire_turn_lock("s1", "w1", ttl_s=30)
    assert not await coord.acquire_turn_lock("s1", "w2", ttl_s=30)
    assert await coord.get_turn_owner("s1") == "w1"
    await coord.release_turn_lock("s1", "w2")  # wrong owner cannot release
    assert await coord.get_turn_owner("s1") == "w1"
    await coord.release_turn_lock("s1", "w1")
    assert await coord.get_turn_owner("s1") is None

    assert not await coord.has_interrupt("s1")
    await coord.publish_interrupt("s1")
    assert await coord.has_interrupt("s1")
    await coord.clear_interrupt("s1")
    assert not await coord.has_interrupt("s1")


async def test_tables_schema_and_constraints() -> None:
    db = DatabaseManager.from_url("sqlite+aiosqlite:///:memory:")
    await db.init_schema()
    await db.init_schema()
    assert await db.schema_is_ready()
    async with db.engine.begin() as conn:
        tables = await conn.run_sync(lambda sync_conn: set(inspect(sync_conn).get_table_names()))

    expected_tables = {
        "users",
        "invite_codes",
        "user_quotas",
        "user_api_keys",
        "projects",
        "sessions",
        "session_events",
        "knowledge_chunks",
        "runtime_configs",
        "usage_ledger",
        "memory_entries",
        "memory_revisions",
        "memory_proposals",
        "message_feedback",
    }
    assert tables == expected_tables

    async with db.session_factory() as s:
        user = User(username="alice", email="alice@example.com", password_hash="hash")
        s.add(user)
        await s.flush()

        s.add(UserQuota(user_id=user.id, quota_usd_limit=Decimal("5.0"), quota_usd_used=Decimal("0")))
        invite = InviteCode(code_hash=hash_invite_code("CODE-1"), created_by=user.id)
        api_key = UserApiKey(
            user_id=user.id, provider="mock", label="Test", base_url="https://example.com",
            encrypted_key=b"placeholder",
        )
        s.add_all([invite, api_key])
        proj = Project(owner_id=user.id, name="Demo Paper")
        s.add(proj)
        await s.flush()

        sess = Session(project_id=proj.id, user_id=user.id, title="Main", agent_role=None)
        s.add(sess)
        await s.flush()

        now_ms = int(time.time() * 1000)
        chunk = KnowledgeChunk(
            project_id=proj.id, doc_name="example.txt", chunk_index=0, content="example",
        )
        usage = UsageLedger(
            usage_id="test-usage", user_id=user.id, session_id=sess.id, root_session_id=sess.id,
            turn_id="first-turn", model_id="mock", is_byok=False, prompt_tokens=5,
            completion_tokens=1, cached_tokens=2, cost_usd=Decimal("0.123456"),
        )
        s.add_all([chunk, usage])
        s.add(SessionEventRecord(session_id=sess.id, seq=0, type="session/start", time_ms=now_ms, data={}))
        await s.commit()
        await s.refresh(usage)
        assert (sess.approval_mode, sess.lease_epoch, sess.active_turn_id, sess.lifecycle) == (
            None, 0, None, "active",
        )
        assert (sess.parent_turn_id, sess.parent_lease_epoch, sess.parent_lease_token) == (None, None, None)
        assert (proj.files_revision, proj.kb_generation, proj.lifecycle) == (0, 1, "active")
        assert (chunk.source_path, chunk.source_sha256, chunk.generation) == ("", "", 1)
        assert invite.grant_role == "user"
        assert api_key.model_capabilities_json == {}
        assert (usage.purpose, usage.mode_epoch_id, usage.cost_usd) == (
            "step", None, Decimal("0.123456"),
        )

        # Verify unique constraint (session_id, seq)
        s.add(SessionEventRecord(session_id=sess.id, seq=0, type="turn/start", time_ms=now_ms, data={}))
        with pytest.raises(IntegrityError):
            await s.commit()
        await s.rollback()

    await db.dispose()
