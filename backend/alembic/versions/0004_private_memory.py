"""Add private memory, immutable revision identities, and proposal review."""

from alembic import context, op
from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, inspect

from backend.models.types import GUID

revision = "0004_private_memory"
down_revision = "0003_r3_session_ownership"
branch_labels = None
depends_on = None


def upgrade() -> None:
    existing = set() if context.is_offline_mode() else set(inspect(op.get_bind()).get_table_names())
    scope_check = "(scope = 'user' AND project_id IS NULL) OR (scope = 'project' AND project_id IS NOT NULL)"
    if "memory_entries" not in existing:
        op.create_table(
            "memory_entries",
            Column("id", GUID(), primary_key=True),
            Column("owner_id", GUID(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            Column("project_id", GUID(), ForeignKey("projects.id", ondelete="CASCADE")),
            Column("scope", String(8), nullable=False),
            Column("status", String(12), nullable=False),
            Column("version", Integer, nullable=False),
            Column("created_at", DateTime(timezone=True), nullable=False),
            CheckConstraint(scope_check, name="ck_memory_entry_scope"),
        )
        op.create_index("ix_memory_entries_scope", "memory_entries", ["owner_id", "project_id", "status"])
    if "memory_revisions" not in existing:
        op.create_table(
            "memory_revisions",
            Column("entry_id", GUID(), ForeignKey("memory_entries.id", ondelete="CASCADE"), primary_key=True),
            Column("version", Integer, primary_key=True),
            Column("content", Text),
            Column("status", String(12), nullable=False),
            Column("created_at", DateTime(timezone=True), nullable=False),
        )
    if "memory_proposals" not in existing:
        op.create_table(
            "memory_proposals",
            Column("id", GUID(), primary_key=True),
            Column("owner_id", GUID(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            Column("project_id", GUID(), ForeignKey("projects.id", ondelete="CASCADE")),
            Column("scope", String(8), nullable=False),
            Column("scope_key", String(36), nullable=False),
            Column("normalized_hash", String(64), nullable=False),
            Column("content", Text),
            Column("status", String(12), nullable=False),
            Column("session_id", GUID(), ForeignKey("sessions.id", ondelete="SET NULL")),
            Column("turn_id", String(64), nullable=False),
            Column("entry_id", GUID(), ForeignKey("memory_entries.id", ondelete="SET NULL")),
            Column("origin", String(12), nullable=False),
            Column("created_at", DateTime(timezone=True), nullable=False),
            CheckConstraint(scope_check, name="ck_memory_proposal_scope"),
            UniqueConstraint("owner_id", "scope", "scope_key", "normalized_hash", name="uq_memory_proposal_hash"),
        )
        op.create_index("ix_memory_proposals_session", "memory_proposals", ["owner_id", "session_id", "created_at"])


def downgrade() -> None:
    op.drop_table("memory_proposals")
    op.drop_table("memory_revisions")
    op.drop_table("memory_entries")
