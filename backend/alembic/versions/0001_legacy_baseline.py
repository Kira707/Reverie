"""Baseline for a clean database or an existing unversioned Reverie schema."""

from alembic import context, op
from sqlalchemy import (
    BigInteger, Boolean, Column, DateTime, ForeignKey, Integer, LargeBinary,
    Numeric, String, Text, UniqueConstraint, inspect,
)

from backend.models.types import BigIntPK, GUID, JSONBType, TSVectorType, Vector1536Type

revision = "0001_legacy_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    if context.get_context().dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    existing = set() if context.is_offline_mode() else set(inspect(op.get_bind()).get_table_names())

    if "users" not in existing:
        op.create_table(
            "users",
            Column('id', GUID(), primary_key=True),
            Column('username', String(64), unique=True, nullable=False),
            Column('display_name', String(64), nullable=False),
            Column('avatar_url', String(1024), nullable=True),
            Column('email', String(255), unique=True, nullable=False),
            Column('password_hash', String(255), nullable=False),
            Column('role', String(16), nullable=False),
            Column('status', String(16), nullable=False),
            Column('is_demo', Boolean, nullable=False),
            Column('preferences_json', JSONBType, nullable=False),
            Column('expires_at', DateTime(timezone=True), nullable=True),
            Column('created_at', DateTime(timezone=True), nullable=False),
        )

    if "invite_codes" not in existing:
        op.create_table(
            "invite_codes",
            Column('code_hash', String(64), primary_key=True),
            Column('created_by', GUID(), ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
            Column('initial_quota_usd', Numeric(12, 6), nullable=False),
            Column('max_uses', Integer, nullable=False),
            Column('used_count', Integer, nullable=False),
            Column('expires_at', DateTime(timezone=True), nullable=True),
            Column('note', Text, nullable=True),
            Column('created_at', DateTime(timezone=True), nullable=False),
        )
        op.create_index('ix_invite_codes_created_by', 'invite_codes', ['created_by'])

    if "user_quotas" not in existing:
        op.create_table(
            "user_quotas",
            Column('user_id', GUID(), ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
            Column('quota_usd_limit', Numeric(12, 6), nullable=False),
            Column('quota_usd_used', Numeric(12, 6), nullable=False),
            Column('updated_at', DateTime(timezone=True), nullable=False),
        )

    if "user_api_keys" not in existing:
        op.create_table(
            "user_api_keys",
            Column('id', GUID(), primary_key=True),
            Column('user_id', GUID(), ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            Column('provider', String(64), nullable=False),
            Column('protocol', String(24), nullable=False),
            Column('label', String(128), nullable=False),
            Column('base_url', String(512), nullable=False),
            Column('encrypted_key', LargeBinary, nullable=False),
            Column('default_model', String(128), nullable=False),
            Column('enabled_models_json', JSONBType, nullable=False),
            Column('is_active', Boolean, nullable=False),
            Column('created_at', DateTime(timezone=True), nullable=False),
            Column('updated_at', DateTime(timezone=True), nullable=False),
        )
        op.create_index('ix_user_api_keys_user_id', 'user_api_keys', ['user_id'])

    if "projects" not in existing:
        op.create_table(
            "projects",
            Column('id', GUID(), primary_key=True),
            Column('owner_id', GUID(), ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            Column('name', String(128), nullable=False),
            Column('description', Text, nullable=False),
            Column('is_default', Boolean, nullable=False),
            Column('rag_enabled', Boolean, nullable=False),
            Column('default_mode', String(16), nullable=False),
            Column('settings_json', JSONBType, nullable=False),
            Column('created_at', DateTime(timezone=True), nullable=False),
            Column('updated_at', DateTime(timezone=True), nullable=False),
        )
        op.create_index('ix_projects_owner_id', 'projects', ['owner_id'])

    if "sessions" not in existing:
        op.create_table(
            "sessions",
            Column('id', GUID(), primary_key=True),
            Column('project_id', GUID(), ForeignKey('projects.id', ondelete='CASCADE'), nullable=False),
            Column('user_id', GUID(), ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            Column('parent_id', GUID(), ForeignKey('sessions.id', ondelete='SET NULL'), nullable=True),
            Column('forked_from_id', GUID(), ForeignKey('sessions.id', ondelete='SET NULL'), nullable=True),
            Column('forked_at_seq', Integer, nullable=True),
            Column('title', String(255), nullable=False),
            Column('mode', String(16), nullable=False),
            Column('status', String(32), nullable=False),
            Column('is_pinned', Boolean, nullable=False),
            Column('has_unread', Boolean, nullable=False),
            Column('preset_id', GUID(), nullable=True),
            Column('agent_role', String(64), nullable=True),
            Column('model_overrides_json', JSONBType, nullable=False),
            Column('created_at', DateTime(timezone=True), nullable=False),
            Column('updated_at', DateTime(timezone=True), nullable=False),
        )
        op.create_index('ix_sessions_user_updated', 'sessions', ['user_id', 'updated_at'])
        op.create_index('ix_sessions_project_id', 'sessions', ['project_id'])
        op.create_index('ix_sessions_parent_id', 'sessions', ['parent_id'])

    if "session_events" not in existing:
        op.create_table(
            "session_events",
            Column('id', BigIntPK, primary_key=True, autoincrement=True),
            Column('session_id', GUID(), ForeignKey('sessions.id', ondelete='CASCADE'), nullable=False),
            Column('seq', Integer, nullable=False),
            Column('type', String(48), nullable=False),
            Column('time_ms', BigInteger, nullable=False),
            Column('data', JSONBType, nullable=False),
            UniqueConstraint('session_id', 'seq', name='uq_session_events_session_seq'),
        )
        op.create_index('ix_session_events_session_type', 'session_events', ['session_id', 'type'])

    if "knowledge_chunks" not in existing:
        op.create_table(
            "knowledge_chunks",
            Column('id', GUID(), primary_key=True),
            Column('project_id', GUID(), ForeignKey('projects.id', ondelete='CASCADE'), nullable=False),
            Column('doc_name', String(255), nullable=False),
            Column('page_no', Integer, nullable=True),
            Column('chunk_index', Integer, nullable=False),
            Column('content', Text, nullable=False),
            Column('embedding', Vector1536Type, nullable=True),
            Column('tsv', TSVectorType, nullable=True),
            Column('metadata', JSONBType, nullable=False),
        )
        op.create_index('ix_knowledge_chunks_project_id', 'knowledge_chunks', ['project_id'])
        op.create_index('ix_knowledge_chunks_embedding_hnsw', 'knowledge_chunks', ['embedding'], postgresql_using='hnsw', postgresql_ops={'embedding': 'vector_cosine_ops'})
        op.create_index('ix_knowledge_chunks_tsv_gin', 'knowledge_chunks', ['tsv'], postgresql_using='gin')

    if "runtime_configs" not in existing:
        op.create_table(
            "runtime_configs",
            Column('id', GUID(), primary_key=True),
            Column('owner_id', GUID(), ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            Column('kind', String(32), nullable=False),
            Column('name', String(128), nullable=False),
            Column('is_public', Boolean, nullable=False),
            Column('enabled', Boolean, nullable=False),
            Column('payload', JSONBType, nullable=False),
            Column('created_at', DateTime(timezone=True), nullable=False),
            Column('updated_at', DateTime(timezone=True), nullable=False),
        )
        op.create_index('ix_runtime_configs_owner_kind', 'runtime_configs', ['owner_id', 'kind'])


def downgrade() -> None:
    raise NotImplementedError("The baseline may represent pre-existing tables")
