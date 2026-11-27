"""Pydantic API request/response schemas (frozen M1 contract)."""

from __future__ import annotations

from .auth import (
    ApiKeyCreate,
    ApiKeyOut,
    ApiKeyUpdate,
    AuthResponse,
    InviteCodeCreate,
    InviteCodeOut,
    LoginRequest,
    QuotaOut,
    RegisterRequest,
    UserOut,
)
from .projects import (
    FileEntry,
    FilePreviewResponse,
    FileTreeResponse,
    ProjectCreate,
    ProjectOut,
    ProjectUpdate,
    UploadResponse,
)
from .sessions import (
    ApprovalRequest,
    EventPageResponse,
    PromptBlockOut,
    RollbackResponse,
    SendMessageRequest,
    SessionCreate,
    SessionDetailOut,
    SessionEventOut,
    SessionOut,
    SessionUsageSummary,
    StructuredPromptViewOut,
)

__all__ = [
    "ApiKeyCreate",
    "ApiKeyOut",
    "ApiKeyUpdate",
    "ApprovalRequest",
    "AuthResponse",
    "EventPageResponse",
    "FileEntry",
    "FilePreviewResponse",
    "FileTreeResponse",
    "InviteCodeCreate",
    "InviteCodeOut",
    "LoginRequest",
    "ProjectCreate",
    "ProjectOut",
    "ProjectUpdate",
    "PromptBlockOut",
    "QuotaOut",
    "RegisterRequest",
    "RollbackResponse",
    "SendMessageRequest",
    "SessionCreate",
    "SessionDetailOut",
    "SessionEventOut",
    "SessionOut",
    "SessionUsageSummary",
    "StructuredPromptViewOut",
    "UploadResponse",
    "UserOut",
]
