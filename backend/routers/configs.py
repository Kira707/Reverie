"""Account profile/settings/quota, two-level model providers, and unified extensions CRUD."""

from __future__ import annotations

import asyncio
import uuid

import httpx
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings
from backend.core.errors import NotFoundError, ValidationError
from backend.models import RuntimeConfig, User
from backend.reverie_runtime.context_engine import DEFAULT_SKILLS_DIR, scan_skills
from backend.reverie_runtime.tools.builtin.web import probe_web_search_provider
from backend.routers.deps import (
    get_current_user,
    get_db,
    get_extension_service,
    get_quota_service,
    get_settings_dep,
    get_user_provider_client,
    require_admin,
)
from backend.schemas.auth import (
    ApiKeyCreate,
    ApiKeyOut,
    ApiKeyUpdate,
    DiscoverModelsRequest,
    DiscoverModelsResponse,
    InviteCodeCreate,
    InviteCodeOut,
    ProfileUpdate,
    ProviderCreate,
    ProviderOut,
    ProvidersListResponse,
    ProviderUpdate,
    QuotaOut,
    UserOut,
    UserPreferencesOut,
    UserSettingsUpdate,
    WebSearchProbeOut,
    WebSearchProbeRequest,
)
from backend.schemas.extensions import (
    ExtensionsOverviewOut,
    ExtensionTokenEstimateOut,
    LorebookExtensionCreate,
    LorebookExtensionOut,
    LorebookExtensionUpdate,
    McpConnectionTestOut,
    McpExtensionCreate,
    McpExtensionOut,
    McpExtensionUpdate,
    PresetExtensionCreate,
    PresetExtensionOut,
    PresetExtensionUpdate,
    SkillExtensionCreate,
    SkillExtensionOut,
    SkillExtensionUpdate,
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
from backend.services.extension_service import ExtensionService
from backend.services.quota_service import QuotaService

router = APIRouter(tags=["account", "providers", "extensions", "admin"])


# ------------------------------------------------------------------
# Account Profile, General Settings & Quota
# ------------------------------------------------------------------
@router.patch("/api/account/profile", response_model=UserOut)
async def update_profile(
    payload: ProfileUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    quota_service: QuotaService = Depends(get_quota_service),
) -> UserOut:
    updated = await quota_service.update_profile(db, user, payload)
    return UserOut.model_validate(updated)


@router.get("/api/account/settings", response_model=UserPreferencesOut)
async def get_settings(
    user: User = Depends(get_current_user),
    quota_service: QuotaService = Depends(get_quota_service),
) -> UserPreferencesOut:
    return quota_service.get_user_settings(user)


@router.patch("/api/account/settings", response_model=UserPreferencesOut)
async def update_settings(
    payload: UserSettingsUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    quota_service: QuotaService = Depends(get_quota_service),
) -> UserPreferencesOut:
    return await quota_service.update_user_settings(db, user, payload)


@router.post("/api/account/settings/web-search/test", response_model=WebSearchProbeOut)
async def test_search_provider(
    payload: WebSearchProbeRequest,
    user: User = Depends(get_current_user),
    quota_service: QuotaService = Depends(get_quota_service),
) -> WebSearchProbeOut:
    metadata = quota_service.web_search_metadata(user.id, user.preferences_json or {})
    status = await probe_web_search_provider(payload.provider, metadata)
    return WebSearchProbeOut(
        provider=payload.provider, reachable=status in {"ok", "no_results"}, status=status
    )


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


# ------------------------------------------------------------------
# Two-Level Model Providers (Built-in + Custom OpenAI / Anthropic)
# ------------------------------------------------------------------
@router.get("/api/providers", response_model=ProvidersListResponse)
async def list_providers(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    quota_service: QuotaService = Depends(get_quota_service),
) -> ProvidersListResponse:
    items = await quota_service.list_providers(db, user.id)
    return ProvidersListResponse(providers=items)


@router.post("/api/providers", response_model=ProviderOut, status_code=201)
async def create_provider(
    payload: ProviderCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    quota_service: QuotaService = Depends(get_quota_service),
) -> ProviderOut:
    """Create a provider with optional token capability overrides per model ID."""
    return await quota_service.create_provider(db, user.id, payload)


@router.post("/api/providers/discover-models", response_model=DiscoverModelsResponse)
async def discover_provider_models(
    payload: DiscoverModelsRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    quota_service: QuotaService = Depends(get_quota_service),
    user_provider_client: httpx.AsyncClient = Depends(get_user_provider_client),
) -> DiscoverModelsResponse:
    return await quota_service.discover_provider_models(
        db, user.id, payload, user_provider_client=user_provider_client
    )


@router.patch("/api/providers/{provider_id}", response_model=ProviderOut)
async def update_provider(
    provider_id: uuid.UUID,
    payload: ProviderUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    quota_service: QuotaService = Depends(get_quota_service),
) -> ProviderOut:
    """Update a provider. A supplied model capability map replaces the stored map."""
    return await quota_service.update_provider(db, user.id, provider_id, payload)


@router.delete("/api/providers/{provider_id}", status_code=204)
async def delete_provider(
    provider_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    quota_service: QuotaService = Depends(get_quota_service),
) -> Response:
    await quota_service.delete_provider(db, user.id, provider_id)
    return Response(status_code=204)


# ------------------------------------------------------------------
# Unified Extensions (Skills / MCP / Presets & Characters / Lorebooks)
# ------------------------------------------------------------------
@router.get("/api/extensions", response_model=ExtensionsOverviewOut)
async def get_extensions_overview(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> ExtensionsOverviewOut:
    return await ext_service.get_overview(db, user.id)


@router.get("/api/extensions/token-estimate", response_model=ExtensionTokenEstimateOut)
async def get_extension_token_estimate(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> ExtensionTokenEstimateOut:
    return await ext_service.estimate_auto_injection_tokens(db, user.id)


@router.get("/api/extensions/skills", response_model=list[SkillExtensionOut])
async def list_extension_skills(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> list[SkillExtensionOut]:
    return await ext_service.list_skills(db, user.id)


@router.post("/api/extensions/skills", response_model=SkillExtensionOut, status_code=201)
async def create_extension_skill(
    payload: SkillExtensionCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> SkillExtensionOut:
    return await ext_service.create_skill(db, user.id, payload)


@router.patch("/api/extensions/skills/{skill_id}", response_model=SkillExtensionOut)
async def update_extension_skill(
    skill_id: str,
    payload: SkillExtensionUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> SkillExtensionOut:
    return await ext_service.update_skill(db, user.id, skill_id, payload)


@router.delete("/api/extensions/skills/{skill_id}", status_code=204)
async def delete_extension_skill(
    skill_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> Response:
    await ext_service.delete_skill(db, user.id, skill_id)
    return Response(status_code=204)


@router.get("/api/extensions/mcps", response_model=list[McpExtensionOut])
async def list_extension_mcps(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> list[McpExtensionOut]:
    return await ext_service.list_mcps(db, user.id)


@router.post("/api/extensions/mcps", response_model=McpExtensionOut, status_code=201)
async def create_extension_mcp(
    payload: McpExtensionCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> McpExtensionOut:
    return await ext_service.create_mcp(db, user.id, payload)


@router.get("/api/extensions/mcps/{mcp_id}", response_model=McpExtensionOut)
async def get_extension_mcp(
    mcp_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> McpExtensionOut:
    return await ext_service.get_mcp(db, user.id, mcp_id)


@router.post("/api/extensions/mcps/{mcp_id}/test", response_model=McpConnectionTestOut)
async def test_extension_mcp(
    mcp_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> McpConnectionTestOut:
    return await ext_service.test_mcp(db, user.id, mcp_id)


@router.patch("/api/extensions/mcps/{mcp_id}", response_model=McpExtensionOut)
async def update_extension_mcp(
    mcp_id: uuid.UUID,
    payload: McpExtensionUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> McpExtensionOut:
    return await ext_service.update_mcp(db, user.id, mcp_id, payload)


@router.delete("/api/extensions/mcps/{mcp_id}", status_code=204)
async def delete_extension_mcp(
    mcp_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> Response:
    await ext_service.delete_mcp(db, user.id, mcp_id)
    return Response(status_code=204)


@router.get("/api/extensions/presets", response_model=list[PresetExtensionOut])
async def list_extension_presets(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> list[PresetExtensionOut]:
    return await ext_service.list_presets(db, user.id)


@router.post("/api/extensions/presets", response_model=PresetExtensionOut, status_code=201)
async def create_extension_preset(
    payload: PresetExtensionCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> PresetExtensionOut:
    return await ext_service.create_preset(db, user.id, payload)


@router.patch("/api/extensions/presets/{preset_id}", response_model=PresetExtensionOut)
async def update_extension_preset(
    preset_id: uuid.UUID,
    payload: PresetExtensionUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> PresetExtensionOut:
    return await ext_service.update_preset(db, user.id, preset_id, payload)


@router.delete("/api/extensions/presets/{preset_id}", status_code=204)
async def delete_extension_preset(
    preset_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> Response:
    await ext_service.delete_preset(db, user.id, preset_id)
    return Response(status_code=204)


@router.get("/api/extensions/lorebooks", response_model=list[LorebookExtensionOut])
async def list_extension_lorebooks(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> list[LorebookExtensionOut]:
    return await ext_service.list_lorebooks(db, user.id)


@router.post("/api/extensions/lorebooks", response_model=LorebookExtensionOut, status_code=201)
async def create_extension_lorebook(
    payload: LorebookExtensionCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> LorebookExtensionOut:
    return await ext_service.create_lorebook(db, user.id, payload)


@router.patch("/api/extensions/lorebooks/{lorebook_id}", response_model=LorebookExtensionOut)
async def update_extension_lorebook(
    lorebook_id: uuid.UUID,
    payload: LorebookExtensionUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> LorebookExtensionOut:
    return await ext_service.update_lorebook(db, user.id, lorebook_id, payload)


@router.delete("/api/extensions/lorebooks/{lorebook_id}", status_code=204)
async def delete_extension_lorebook(
    lorebook_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    ext_service: ExtensionService = Depends(get_extension_service),
) -> Response:
    await ext_service.delete_lorebook(db, user.id, lorebook_id)
    return Response(status_code=204)


# ------------------------------------------------------------------
# Admin Invites & Legacy Compatibility Routes
# ------------------------------------------------------------------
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
        RuntimeConfig.kind != "mcp_server",
        or_(RuntimeConfig.owner_id == user.id, RuntimeConfig.is_public.is_(True)),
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
    if payload.kind == "mcp_server":
        raise ValidationError("Use the dedicated MCP extension API")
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
    if record is None or record.owner_id != user.id or record.kind == "mcp_server":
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
    if record is None or record.owner_id != user.id or record.kind == "mcp_server":
        raise NotFoundError("Runtime config not found")
    await db.delete(record)
    await db.commit()
    return Response(status_code=204)
