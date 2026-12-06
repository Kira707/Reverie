"""Private, scoped long-term memory and its review queue."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.core.database import Base
from backend.models.types import GUID


class MemoryEntry(Base):
    __tablename__ = "memory_entries"
    __table_args__ = (
        Index("ix_memory_entries_scope", "owner_id", "project_id", "status"),
        CheckConstraint("(scope = 'user' AND project_id IS NULL) OR "
                        "(scope = 'project' AND project_id IS NOT NULL)", name="ck_memory_entry_scope"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("users.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("projects.id", ondelete="CASCADE"))
    scope: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(12))
    version: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MemoryRevision(Base):
    __tablename__ = "memory_revisions"

    entry_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("memory_entries.id", ondelete="CASCADE"), primary_key=True,
    )
    version: Mapped[int] = mapped_column(primary_key=True)
    content: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MemoryProposal(Base):
    __tablename__ = "memory_proposals"
    __table_args__ = (
        UniqueConstraint("owner_id", "scope", "scope_key", "normalized_hash", name="uq_memory_proposal_hash"),
        Index("ix_memory_proposals_session", "owner_id", "session_id", "created_at"),
        CheckConstraint("(scope = 'user' AND project_id IS NULL) OR "
                        "(scope = 'project' AND project_id IS NOT NULL)", name="ck_memory_proposal_scope"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("users.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("projects.id", ondelete="CASCADE"))
    scope: Mapped[str] = mapped_column(String(8))
    scope_key: Mapped[str] = mapped_column(String(36))
    normalized_hash: Mapped[str] = mapped_column(String(64))
    content: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12))
    session_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("sessions.id", ondelete="SET NULL"))
    turn_id: Mapped[str] = mapped_column(String(64))
    entry_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("memory_entries.id", ondelete="SET NULL"))
    origin: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
