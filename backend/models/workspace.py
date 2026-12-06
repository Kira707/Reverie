"""Projects, sessions, and append-only session events ORM models (tables 5-7)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.core.database import Base
from backend.models.types import GUID, BigIntPK, JSONBType


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (Index("ix_projects_owner_id", "owner_id"),)

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    rag_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    default_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="standard")
    files_revision: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    kb_generation: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    lifecycle: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    settings_json: Mapped[dict[str, Any]] = mapped_column(
        JSONBType, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    sessions: Mapped[list[Session]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )


class Session(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        Index("ix_sessions_user_updated", "user_id", "updated_at"),
        Index("ix_sessions_project_id", "project_id"),
        Index("ix_sessions_parent_id", "parent_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True
    )
    parent_turn_id: Mapped[str | None] = mapped_column(String(64))
    parent_lease_epoch: Mapped[int | None] = mapped_column(BigInteger)
    parent_lease_token: Mapped[str | None] = mapped_column(String(64))
    forked_from_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True
    )
    forked_at_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False, default="New Session")
    title_locked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="standard")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="idle")
    approval_mode: Mapped[str | None] = mapped_column(String(24))
    lease_epoch: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    active_turn_id: Mapped[str | None] = mapped_column(String(64))
    lifecycle: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    is_pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_unread: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    preset_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), nullable=True)
    agent_role: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_overrides_json: Mapped[dict[str, Any]] = mapped_column(
        JSONBType, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    project: Mapped[Project] = relationship(back_populates="sessions")
    events: Mapped[list[SessionEventRecord]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="SessionEventRecord.seq",
    )


class SessionEventRecord(Base):
    __tablename__ = "session_events"
    __table_args__ = (
        UniqueConstraint("session_id", "seq", name="uq_session_events_session_seq"),
        Index("ix_session_events_session_type", "session_id", "type"),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    session_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(48), nullable=False)
    time_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSONBType, nullable=False, default=dict)

    session: Mapped[Session] = relationship(back_populates="events")


class MessageFeedback(Base):
    __tablename__ = "message_feedback"
    __table_args__ = (
        UniqueConstraint("owner_id", "session_id", "turn_id", "head_seq", name="uq_message_feedback_reply"),
        Index("ix_message_feedback_session", "session_id"),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    session_id: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False)
    turn_id: Mapped[str] = mapped_column(String(64), nullable=False)
    head_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    expectation: Mapped[str] = mapped_column(String(280), nullable=False)
    trace: Mapped[dict[str, Any]] = mapped_column(JSONBType, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
