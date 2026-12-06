"""Add per-reply feedback and protect manually named sessions."""

from alembic import context, op
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, UniqueConstraint, false, inspect

from backend.models.types import BigIntPK, GUID, JSONBType

revision = "0005_message_feedback"
down_revision = "0004_private_memory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = None if context.is_offline_mode() else inspect(op.get_bind())
    if inspector is None or "title_locked" not in {column["name"] for column in inspector.get_columns("sessions")}:
        op.add_column("sessions", Column("title_locked", Boolean, nullable=False, server_default=false()))
        op.execute("UPDATE sessions SET title_locked = TRUE WHERE title <> 'New Session'")
    if inspector is None or "message_feedback" not in inspector.get_table_names():
        op.create_table(
            "message_feedback",
            Column("id", BigIntPK, primary_key=True, autoincrement=True),
            Column("owner_id", GUID(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            Column("session_id", GUID(), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False),
            Column("turn_id", String(64), nullable=False),
            Column("head_seq", Integer, nullable=False),
            Column("category", String(32), nullable=False),
            Column("expectation", String(280), nullable=False),
            Column("trace", JSONBType, nullable=False),
            Column("created_at", DateTime(timezone=True), nullable=False),
            UniqueConstraint("owner_id", "session_id", "turn_id", "head_seq", name="uq_message_feedback_reply"),
        )
        op.create_index("ix_message_feedback_session", "message_feedback", ["session_id"])


def downgrade() -> None:
    op.drop_table("message_feedback")
    op.drop_column("sessions", "title_locked")
