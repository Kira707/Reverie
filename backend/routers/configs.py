"""Account quota, BYOK keys, admin invites, runtime skills scan, and runtime_configs CRUD."""

from __future__ import annotations

import asyncio
import uuid

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings
from backend.core.errors import NotFoundError
from backend.models import RuntimeConfig, User
from backend.reverie_runtime.context_engine import DEFAULT_SKILLS_DIR, scan_skills
from backend.routers.deps import (
    get_current_user,
    get_db,
    get_quota_service,
    get_settings_dep,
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
from backend.schemas.runtime_configs import (
    RuntimeConfigCreate,
    RuntimeConfigKind,
    RuntimeConfigOut,
    RuntimeConfigUpdate,
    SkillDiagnosticOut,
    SkillItemOut,
    SkillsScanResponse,
)
from backend.services.quota_service import QuotaService

router = APIRouter(tags=["account", "admin", "runtime"])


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


@router.get("/api/runtime/skills", response_model=SkillsScanResponse)
async def list_runtime_skills(
    _user: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings_dep),
) -> SkillsScanResponse:
    """Hot-scan SKILL.md directories without restart and surface line-accurate parse diagnostics."""
    skills_dir = settings.skills_dir or DEFAULT_SKILLS_DIR
    scan = await asyncio.to_thread(scan_skills, skills_dir)
    return SkillsScanResponse(
        skills=[SkillItemOut(**s.to_dict()) for s in scan.skills],
        diagnostics=[SkillDiagnosticOut(**d.to_dict()) for d in scan.diagnostics],
    )


@router.get("/api/runtime/configs", response_model=list[RuntimeConfigOut])
async def list_runtime_configs(
    kind: RuntimeConfigKind | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[RuntimeConfigOut]:
    stmt = select(RuntimeConfig).where(
        or_(RuntimeConfig.owner_id == user.id, RuntimeConfig.is_public.is_(True))
    )
    if kind is not None:
        stmt = stmt.where(RuntimeConfig.kind == kind)
    stmt = stmt.order_by(RuntimeConfig.updated_at.desc())
    rows = (await db.execute(stmt)).scalars().all()
    return [RuntimeConfigOut.model_validate(r) for r in rows]


@router.post("/api/runtime/configs", response_model=RuntimeConfigOut, status_code=201)
async def create_runtime_config(
    payload: RuntimeConfigCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> RuntimeConfigOut:
    record = RuntimeConfig(
        owner_id=user.id,
        kind=payload.kind,
        name=payload.name.strip(),
        is_public=payload.is_public,
        enabled=payload.enabled,
        payload=dict(payload.payload),
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)
    return RuntimeConfigOut.model_validate(record)


@router.patch("/api/runtime/configs/{config_id}", response_model=RuntimeConfigOut)
async def update_runtime_config(
    config_id: uuid.UUID,
    payload: RuntimeConfigUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> RuntimeConfigOut:
    record = await db.get(RuntimeConfig, config_id)
    if record is None or record.owner_id != user.id:
        raise NotFoundError("Runtime config not found")
    if payload.name is not None:
        record.name = payload.name.strip()
    if payload.is_public is not None:
        record.is_public = payload.is_public
    if payload.enabled is not None:
        record.enabled = payload.enabled
    if payload.payload is not None:
        record.payload = dict(payload.payload)
    await db.commit()
    await db.refresh(record)
    return RuntimeConfigOut.model_validate(record)


@router.delete("/api/runtime/configs/{config_id}", status_code=204)
async def delete_runtime_config(
    config_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    record = await db.get(RuntimeConfig, config_id)
    if record is None or record.owner_id != user.id:
        raise NotFoundError("Runtime config not found")
    await db.delete(record)
    await db.commit()
    return Response(status_code=204)
