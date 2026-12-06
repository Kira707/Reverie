"""ORM entity registry for all Reverie tables."""

from __future__ import annotations

from backend.core.database import Base
from backend.models.auth import InviteCode, UsageLedger, User, UserApiKey, UserQuota
from backend.models.extensions import KnowledgeChunk, RuntimeConfig
from backend.models.memory import MemoryEntry, MemoryProposal, MemoryRevision
from backend.models.workspace import Project, Session, SessionEventRecord

__all__ = [
    "Base",
    "InviteCode",
    "KnowledgeChunk",
    "MemoryEntry",
    "MemoryProposal",
    "MemoryRevision",
    "Project",
    "RuntimeConfig",
    "Session",
    "SessionEventRecord",
    "UsageLedger",
    "User",
    "UserApiKey",
    "UserQuota",
]
