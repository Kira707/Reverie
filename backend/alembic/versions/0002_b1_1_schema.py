"""Add B1.1 control, generation, invite, and accounting fields."""

from alembic import context, op
from sqlalchemy import (
    BigInteger, Boolean, Column, DateTime, ForeignKey, Integer, Numeric, String, inspect,
)

from backend.models.types import GUID, JSONBType

revision = "0002_b1_1_schema"
down_revision = "0001_legacy_baseline"
branch_labels = None
depends_on = None

_ADDITIONS = {
    "sessions": (
        Column("approval_mode", String(24), nullable=False, server_default="auto_edit"),
        Column("lease_epoch", BigInteger, nullable=False, server_default="0"),
        Column("active_turn_id", String(64)),
        Column("lifecycle", String(16), nullable=False, server_default="active"),
    ),
    "projects": (
        Column("files_revision", BigInteger, nullable=False, server_default="0"),
        Column("kb_generation", Integer, nullable=False, server_default="1"),
        Column("lifecycle", String(16), nullable=False, server_default="active"),
    ),
    "knowledge_chunks": (
        Column("source_path", String(512), nullable=False, server_default=""),
        Column("source_sha256", String(64), nullable=False, server_default=""),
        Column("generation", Integer, nullable=False, server_default="1"),
    ),
    "user_api_keys": (
        Column("model_capabilities_json", JSONBType, nullable=False, server_default="{}"),
    ),
    "invite_codes": (
        Column("grant_role", String(16), nullable=False, server_default="user"),
    ),
}


def upgrade() -> None:
    # Databases initialized via create_all can already contain these additions.
    inspector = None if context.is_offline_mode() else inspect(op.get_bind())
    for table, additions in _ADDITIONS.items():
        existing = {col["name"] for col in inspector.get_columns(table)} if inspector else set()
        for column in additions:
            if column.name not in existing:
                op.add_column(table, column)

    if inspector is None or not inspector.has_table("usage_ledger"):
        op.create_table(
            "usage_ledger",
            Column("usage_id", String(64), primary_key=True),
            Column("user_id", GUID(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            Column(
                "session_id", GUID(), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
            ),
            Column("root_session_id", GUID(), nullable=False),
            Column("turn_id", String(64), nullable=False),
            Column("mode_epoch_id", String(64)),
            Column("purpose", String(24), nullable=False, server_default="step"),
            Column("model_id", String(128), nullable=False),
            Column("is_byok", Boolean, nullable=False),
            Column("prompt_tokens", Integer, nullable=False),
            Column("completion_tokens", Integer, nullable=False),
            Column("cached_tokens", Integer, nullable=False),
            Column("cost_usd", Numeric(12, 6), nullable=False),
            Column("created_at", DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("usage_ledger")
    for table, additions in reversed(_ADDITIONS.items()):
        for column in reversed(additions):
            op.drop_column(table, column.name)
