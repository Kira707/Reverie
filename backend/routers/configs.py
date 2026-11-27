"""Account quota, BYOK API key management, and admin invite issuance endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import User
from backend.routers.deps import (
    get_current_user,
    get_db,
    get_quota_service,
    require_admin,
)
from backend.schemas.auth import (
    ApiKeyCreate,
    ApiKeyOut,
    ApiKeyUpdate,
    InviteCodeCreate,
    InviteCodeOut,
    QuotaOut,
)
from backend.services.quota_service import QuotaService

router = APIRouter(tags=["account", "admin"])


@router.get("/api/account/quota", response_model=QuotaOut)
async def get_quota(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    quota_service: QuotaService = Depends(get_quota_service),
) -> QuotaOut:
    q = await quota_service.get_quota(db, user.id)
    limit = float(q.quota_usd_limit)
    used = float(q.quota_usd_used)
    return QuotaOut(
        quota_usd_limit=limit,
        quota_usd_used=used,
        quota_usd_remaining=max(0.0, round(limit - used, 6)),
        updated_at=q.updated_at,
    )


@router.get("/api/account/api-keys", response_model=list[ApiKeyOut])
async def list_api_keys(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    quota_service: QuotaService = Depends(get_quota_service),
) -> list[ApiKeyOut]:
    return await quota_service.list_api_keys(db, user.id)


@router.post("/api/account/api-keys", response_model=ApiKeyOut, status_code=201)
async def create_api_key(
    payload: ApiKeyCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    quota_service: QuotaService = Depends(get_quota_service),
) -> ApiKeyOut:
    return await quota_service.create_api_key(db, user.id, payload)


@router.patch("/api/account/api-keys/{key_id}", response_model=ApiKeyOut)
async def update_api_key(
    key_id: uuid.UUID,
    payload: ApiKeyUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    quota_service: QuotaService = Depends(get_quota_service),
) -> ApiKeyOut:
    return await quota_service.update_api_key(db, user.id, key_id, payload)


@router.delete("/api/account/api-keys/{key_id}", status_code=204)
async def delete_api_key(
    key_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    quota_service: QuotaService = Depends(get_quota_service),
) -> Response:
    await quota_service.delete_api_key(db, user.id, key_id)
    return Response(status_code=204)


@router.post("/api/admin/invite-codes", response_model=InviteCodeOut, status_code=201)
async def create_invite_code(
    payload: InviteCodeCreate,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    quota_service: QuotaService = Depends(get_quota_service),
) -> InviteCodeOut:
    code, invite = await quota_service.create_invite_code(
        db, created_by=admin.id, payload=payload
    )
    return InviteCodeOut(
        code=code,
        initial_quota_usd=float(invite.initial_quota_usd),
        max_uses=invite.max_uses,
        used_count=invite.used_count,
        expires_at=invite.expires_at,
        note=invite.note,
    )
