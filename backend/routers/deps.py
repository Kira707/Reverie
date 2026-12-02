"""Shared FastAPI dependencies for DB sessions, authentication, and service access."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timezone

import httpx
from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings
from backend.core.errors import AuthError, PermissionDeniedError
from backend.core.redis import CoordinationBackend
from backend.core.security import decode_access_token
from backend.models import User
from backend.services.extension_service import ExtensionService
from backend.services.project_service import ProjectService
from backend.services.quota_service import QuotaService
from backend.services.rag_service import RAGService
from backend.services.session_service import SessionService
from backend.services.turn_manager import TurnManager


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.db.session_factory() as session:
        yield session


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


def get_coordinator(request: Request) -> CoordinationBackend:
    return request.app.state.coordinator


def get_quota_service(request: Request) -> QuotaService:
    return request.app.state.quota_service


def get_project_service(request: Request) -> ProjectService:
    return request.app.state.project_service


def get_session_service(request: Request) -> SessionService:
    return request.app.state.session_service


def get_turn_manager(request: Request) -> TurnManager:
    return request.app.state.turn_manager


def get_rag_service(request: Request) -> RAGService:
    return request.app.state.rag_service


def get_extension_service(request: Request) -> ExtensionService:
    return request.app.state.extension_service


def get_user_provider_client(request: Request) -> httpx.AsyncClient:
    return request.app.state.user_provider_client


async def get_current_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
) -> User:
    token = request.cookies.get(settings.auth_cookie_name)
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
    if not token:
        raise AuthError("Authentication required")

    payload = decode_access_token(
        token, secret=settings.jwt_secret, algorithm=settings.jwt_algorithm
    )
    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except ValueError as exc:
        raise AuthError("Invalid token subject") from exc

    user = await db.get(User, user_id)
    if user is None or user.status != "active":
        raise AuthError("Account not found or disabled")
    if user.expires_at is not None:
        exp = (
            user.expires_at
            if user.expires_at.tzinfo is not None
            else user.expires_at.replace(tzinfo=timezone.utc)
        )
        if exp <= datetime.now(timezone.utc):
            raise AuthError("Account has expired")
    return user


async def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise PermissionDeniedError("Administrator privileges required")
    return user
