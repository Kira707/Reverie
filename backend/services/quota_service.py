"""Auth, profile/settings persistence, quota billing, and two-level model provider resolution."""

from __future__ import annotations

import asyncio
import base64
import binascii
import secrets
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any, Literal
from weakref import WeakValueDictionary

import httpx
from sqlalchemy import exists, literal, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from backend.core.config import Settings
from backend.core.errors import (
    AuthError,
    ConflictError,
    NotFoundError,
    QuotaError,
    ValidationError,
)
from backend.core.security import (
    decrypt_api_key,
    encrypt_api_key,
    hash_invite_code,
    hash_password,
    mask_api_key,
    verify_password,
)
from backend.models import InviteCode, Session, UsageLedger, User, UserApiKey, UserQuota
from backend.reverie_runtime.llm.profiles import ModelProfile, match_model_profile
from backend.reverie_runtime.tools.builtin.web import SSRFSafeAsyncHTTPTransport
from backend.schemas.auth import (
    WEB_SEARCH_KEY_FIELDS,
    ApiKeyCreate,
    ApiKeyOut,
    ApiKeyUpdate,
    DiscoveredModelOut,
    DiscoverModelsRequest,
    DiscoverModelsResponse,
    InviteCodeCreate,
    ModelCapabilities,
    ProfileUpdate,
    ProviderCreate,
    ProviderOut,
    ProviderProtocol,
    ProviderUpdate,
    UserPreferencesOut,
    UserSettingsUpdate,
)

PLATFORM_PROVIDER_ID = "platform"
_ANTHROPIC_VERSION = "2023-06-01"
_BOOTSTRAP_QUOTA = Decimal("1.000000")
_WEB_SEARCH_KEYS = "web_search_encrypted_keys"
_TRIAL_EXHAUSTED = "体验额度已用尽，请在模型设置中配置自定义模型服务后继续使用。"
_quota_locks: WeakValueDictionary[uuid.UUID, asyncio.Lock] = WeakValueDictionary()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _clean_models(models: list[str] | None, fallback: str = "") -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in models or []:
        m = str(raw or "").strip()
        if m and m not in seen:
            seen.add(m)
            out.append(m)
    fb = fallback.strip()
    if fb and fb not in seen:
        out.append(fb)
    return out


def _validate_provider_url(url: str) -> str:
    clean = url.strip().rstrip("/")
    try:
        parsed = httpx.URL(clean)
    except httpx.InvalidURL:
        raise ValidationError("Invalid provider base URL") from None
    if parsed.scheme not in ("http", "https") or not parsed.host or parsed.userinfo or parsed.fragment:
        raise ValidationError("Provider base URL must use HTTP(S) without credentials or a fragment")
    return clean


async def _scope_provider_credentials(request: httpx.Request) -> None:
    origin = (request.url.scheme, request.url.host, request.url.port)
    if request.extensions.setdefault("provider_origin", origin) != origin:
        request.headers.pop("Authorization", None)
        request.headers.pop("x-api-key", None)


def create_user_provider_client(*, timeout: float) -> httpx.AsyncClient:
    """Create a client for user-configured providers with no shared upstream cookies."""
    return httpx.AsyncClient(
        transport=SSRFSafeAsyncHTTPTransport(), trust_env=False, timeout=timeout,
        follow_redirects=True, max_redirects=5,
        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=())),
        event_hooks={"request": [_scope_provider_credentials]},
    )


@dataclass(frozen=True, slots=True)
class ResolvedLLMCredentials:
    base_url: str
    api_key: str
    model_id: str
    is_byok: bool
    protocol: Literal["openai", "anthropic"] = "openai"
    provider_id: str = PLATFORM_PROVIDER_ID
    model_capabilities: dict[str, Any] = field(default_factory=dict)
    profile: ModelProfile = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "profile", match_model_profile(self.model_id, self.model_capabilities))

    @property
    def context_window(self) -> int:
        return self.profile.context_window


def _dump_model_capabilities(capabilities: ModelCapabilities) -> dict[str, object]:
    return {
        model_id: capability.model_dump(exclude_none=True)
        for model_id, capability in capabilities.items()
    }


def _model_capabilities(record: UserApiKey, model_id: str) -> dict[str, Any]:
    capabilities = (record.model_capabilities_json or {}).get(model_id)
    return capabilities if isinstance(capabilities, dict) else {}


class QuotaService:
    """Auth, user profile/settings, invite redemption, quota accounting, and Provider management."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._admission_engine: AsyncEngine | None = None

    async def create_invite_code(
        self,
        db: AsyncSession,
        *,
        created_by: uuid.UUID | None,
        payload: InviteCodeCreate,
        raw_code: str | None = None,
    ) -> tuple[str, InviteCode]:
        code = (raw_code or f"REV-{secrets.token_urlsafe(9).upper()}").strip()
        expires_at = (
            _utcnow() + timedelta(days=payload.expires_in_days)
            if payload.expires_in_days is not None
            else None
        )
        invite = InviteCode(
            code_hash=hash_invite_code(code),
            created_by=created_by,
            initial_quota_usd=Decimal(str(payload.initial_quota_usd)),
            max_uses=payload.max_uses,
            used_count=0,
            expires_at=expires_at,
            note=payload.note or None,
        )
        db.add(invite)
        await db.commit()
        await db.refresh(invite)
        return code, invite

    async def seed_admin_bootstrap_invite(self, db: AsyncSession) -> None:
        code = self._settings.admin_bootstrap_invite
        if not code:
            return

        code_hash = hash_invite_code(code)
        invite = InviteCode.__table__
        insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        await db.execute(
            insert(invite)
            .from_select(
                ["code_hash", "initial_quota_usd", "max_uses", "used_count", "grant_role", "created_at"],
                select(
                    literal(code_hash),
                    literal(_BOOTSTRAP_QUOTA),
                    literal(1),
                    literal(0),
                    literal("admin"),
                    literal(_utcnow(), type_=invite.c.created_at.type),
                ).where(~exists().select_from(User)),
            )
            .on_conflict_do_nothing(index_elements=[invite.c.code_hash])
        )
        await db.commit()

    async def register_user(
        self,
        db: AsyncSession,
        *,
        username: str,
        display_name: str | None = None,
        email: str,
        password: str,
        invite_code: str | None = None,
    ) -> User:
        """Stage the user, quota and invite redemption in the caller's transaction."""
        if invite_code is None and (
            self._settings.env == "prod" or not self._settings.bootstrap_open_first_admin
        ):
            raise AuthError("An invite code is required")

        password_hash = hash_password(password)
        code_hash = hash_invite_code(invite_code) if invite_code is not None else None
        # SQLite serializes writers; reserve the write transaction before any eligibility read.
        dialect = db.get_bind().dialect.name
        if dialect == "sqlite":
            await db.execute(text("BEGIN IMMEDIATE"))

        if code_hash is None:
            if dialect == "postgresql":
                # Conflicts with concurrent user inserts, including ordinary registrations.
                await db.execute(text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))
            if await db.scalar(select(exists().select_from(User))):
                raise AuthError("An invite code is required")
            role, initial_quota = "admin", _BOOTSTRAP_QUOTA
        else:
            result = await db.execute(
                update(InviteCode)
                .where(
                    InviteCode.code_hash == code_hash,
                    InviteCode.used_count < InviteCode.max_uses,
                    or_(InviteCode.expires_at.is_(None), InviteCode.expires_at > _utcnow()),
                )
                .values(used_count=InviteCode.used_count + 1)
                .returning(InviteCode.grant_role, InviteCode.initial_quota_usd)
            )
            claim = result.one_or_none()
            if claim is None:
                raise AuthError("Invite code is invalid, expired, or exhausted")
            role, initial_quota = claim
            if role == "admin":
                if dialect == "postgresql":
                    await db.execute(text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))
                if await db.scalar(select(exists().where(User.role == "admin"))):
                    raise AuthError("An administrator has already been registered")

        clean_username = username.strip()
        clean_display = (display_name or "").strip() or clean_username
        user = User(
            username=clean_username,
            display_name=clean_display,
            email=email.strip().lower(),
            password_hash=password_hash,
            role=role,
            status="active",
            preferences_json=UserPreferencesOut().model_dump(),
        )
        db.add(user)
        try:
            await db.flush()
        except IntegrityError as exc:
            raise ConflictError("Username or email is already registered") from exc

        quota = UserQuota(
            user_id=user.id,
            quota_usd_limit=initial_quota,
            quota_usd_used=Decimal("0"),
        )
        db.add(quota)
        return user

    async def authenticate_user(
        self, db: AsyncSession, *, username_or_email: str, password: str
    ) -> User:
        ident = username_or_email.strip()
        stmt = select(User).where(
            or_(User.username == ident, User.email == ident.lower())
        )
        user = (await db.execute(stmt)).scalar_one_or_none()
        if user is None or not verify_password(password, user.password_hash):
            raise AuthError("Invalid username/email or password")
        if user.status != "active":
            raise AuthError("Account is disabled")
        exp = _as_utc(user.expires_at)
        if exp is not None and exp <= _utcnow():
            raise AuthError("Demo account has expired")
        return user

    async def update_profile(
        self, db: AsyncSession, user: User, payload: ProfileUpdate
    ) -> User:
        if payload.display_name is not None:
            user.display_name = payload.display_name.strip()
        if payload.avatar_url is not None:
            user.avatar_url = payload.avatar_url.strip() or None
        await db.commit()
        await db.refresh(user)
        return user

    def get_user_settings(self, user: User) -> UserPreferencesOut:
        return UserPreferencesOut.model_validate(user.preferences_json or {})

    def resolve_web_search_keys(self, user_id: uuid.UUID, preferences: dict[str, Any]) -> dict[str, str]:
        stored = preferences.get(_WEB_SEARCH_KEYS)
        stored = stored if isinstance(stored, dict) else {}
        resolved: dict[str, str] = {}
        for field_name in WEB_SEARCH_KEY_FIELDS:
            ciphertext = stored.get(field_name)
            if isinstance(ciphertext, str) and ciphertext:
                try:
                    resolved[field_name] = decrypt_api_key(
                        base64.b64decode(ciphertext, validate=True),
                        self._settings.byok_master_key,
                        aad=f"web-search:{user_id}:{field_name}".encode(),
                    )
                except (binascii.Error, AuthError, ValidationError):
                    pass
            if field_name not in resolved:
                resolved[field_name] = getattr(self._settings, field_name)
        return resolved

    def web_search_metadata(self, user_id: uuid.UUID, preferences: dict[str, Any]) -> dict[str, str]:
        user_url = preferences.get("searxng_url")
        user_url = user_url.strip() if isinstance(user_url, str) else ""
        return {
            **self.resolve_web_search_keys(user_id, preferences),
            "searxng_url": user_url or self._settings.searxng_url,
            "searxng_admin_url": "" if user_url else self._settings.searxng_url,
        }

    async def update_user_settings(
        self, db: AsyncSession, user: User, payload: UserSettingsUpdate
    ) -> UserPreferencesOut:
        preferences = user.preferences_json or {}
        current = UserPreferencesOut.model_validate(preferences).model_dump()
        updates = payload.model_dump(exclude_unset=True)
        stored = preferences.get(_WEB_SEARCH_KEYS)
        keys = dict(stored) if isinstance(stored, dict) else {}
        for field_name in WEB_SEARCH_KEY_FIELDS:
            if field_name in updates:
                secret = updates.pop(field_name)
                value = secret.get_secret_value().strip() if secret is not None else ""
                if len(value) > 512 or (value and not (value.isascii() and value.isprintable())):
                    raise ValidationError("Invalid web search API key")
                if value:
                    ciphertext = encrypt_api_key(
                        value, self._settings.byok_master_key,
                        aad=f"web-search:{user.id}:{field_name}".encode(),
                    )
                    keys[field_name] = base64.b64encode(ciphertext).decode("ascii")
                else:
                    keys.pop(field_name, None)
        current.update({
            k: v for k, v in updates.items() if v is not None or k in {"max_steps", "searxng_url"}
        })
        validated = UserPreferencesOut.model_validate(current)
        user.preferences_json = validated.model_dump()
        if keys:
            user.preferences_json[_WEB_SEARCH_KEYS] = keys
        await db.commit()
        await db.refresh(user)
        return validated

    async def get_quota(self, db: AsyncSession, user_id: uuid.UUID) -> UserQuota:
        quota = await db.get(UserQuota, user_id)
        if quota is None:
            quota = UserQuota(
                user_id=user_id,
                quota_usd_limit=Decimal("0"),
                quota_usd_used=Decimal("0"),
            )
            db.add(quota)
            await db.commit()
            await db.refresh(quota)
        return quota

    async def check_trial_quota(self, db: AsyncSession, user_id: uuid.UUID) -> None:
        quota = await self.get_quota(db, user_id)
        if quota.quota_usd_used >= quota.quota_usd_limit:
            raise QuotaError(_TRIAL_EXHAUSTED)

    @asynccontextmanager
    async def admit_platform_call(
        self, session_factory: async_sessionmaker[AsyncSession], user_id: uuid.UUID,
    ) -> AsyncIterator[Decimal]:
        """Serialize calls for an account until the usage transaction has committed."""
        async def check_remaining(db: AsyncSession) -> Decimal:
            remaining = await db.scalar(select(
                UserQuota.quota_usd_limit - UserQuota.quota_usd_used
            ).where(UserQuota.user_id == user_id))
            if remaining is None or remaining <= 0:
                raise QuotaError(_TRIAL_EXHAUSTED)
            return remaining

        async with _quota_locks.setdefault(user_id, asyncio.Lock()):
            async with session_factory() as db:
                bind = db.get_bind()
                if bind.dialect.name == "sqlite":
                    # SQLite is the single-process development/test backend.
                    remaining = await check_remaining(db)
                    await db.rollback()
                    yield remaining
                    return

            # Read a fresh snapshot after locking without holding a ledger-pool connection.
            if self._admission_engine is None:
                self._admission_engine = create_async_engine(
                    bind.url, poolclass=NullPool, isolation_level="READ COMMITTED",
                )
            key = int.from_bytes(user_id.bytes[:8], "big", signed=True)
            async with AsyncSession(self._admission_engine) as db:
                await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
                yield await check_remaining(db)

    async def record_usage(
        self, db: AsyncSession, session_id: uuid.UUID, data: dict[str, Any], *,
        user_id: uuid.UUID, is_byok: bool,
    ) -> bool:
        """Insert one physical call and charge its owner in the caller's transaction."""
        usage_id = data.get("usage_id")
        if not usage_id:
            return False
        session = await db.get(Session, session_id)
        if session is None or session.user_id != user_id:
            raise NotFoundError("Session not found for usage accounting")
        root = session
        while root.parent_id is not None:
            parent = await db.get(Session, root.parent_id)
            if parent is None or parent.user_id != user_id:
                break
            root = parent

        insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        cost = Decimal(str(data.get("cost_usd") or 0)).quantize(Decimal("0.000001"))
        row = insert(UsageLedger).values(
            usage_id=usage_id, user_id=user_id, session_id=session_id, root_session_id=root.id,
            turn_id=data["turn_id"], mode_epoch_id=data.get("mode_epoch_id"),
            purpose=data["purpose"], model_id=data.get("model_id") or data["model"], is_byok=is_byok,
            prompt_tokens=data["prompt_tokens"], completion_tokens=data["completion_tokens"],
            cached_tokens=data["cached_tokens"], cost_usd=cost,
        ).on_conflict_do_nothing(index_elements=[UsageLedger.usage_id]).returning(UsageLedger.usage_id)
        if (await db.execute(row)).scalar_one_or_none() is None:
            return False

        if not is_byok and cost > 0:
            quota = insert(UserQuota).values(
                user_id=user_id, quota_usd_limit=Decimal("0"), quota_usd_used=cost, updated_at=_utcnow()
            ).on_conflict_do_update(
                index_elements=[UserQuota.user_id],
                set_={"quota_usd_used": UserQuota.quota_usd_used + cost, "updated_at": _utcnow()},
            )
            await db.execute(quota)
        return True

    def _aad(self, user_id: uuid.UUID) -> bytes:
        return f"reverie:byok:{user_id}".encode("utf-8")

    def _decrypt(self, record: UserApiKey) -> str:
        return decrypt_api_key(
            record.encrypted_key,
            self._settings.byok_master_key,
            aad=self._aad(record.user_id),
        )

    def _to_provider_out(self, record: UserApiKey) -> ProviderOut:
        plaintext = self._decrypt(record)
        models = _clean_models(list(record.enabled_models_json or []), fallback=record.default_model)
        proto: ProviderProtocol = (
            "anthropic" if record.protocol == "anthropic" else "openai"
        )
        return ProviderOut(
            id=str(record.id),
            name=record.label,
            protocol=proto,
            base_url=record.base_url,
            masked_key=mask_api_key(plaintext),
            enabled_models=models,
            model_capabilities=record.model_capabilities_json or {},
            is_active=record.is_active,
            is_builtin=False,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )

    def _builtin_provider_out(self) -> ProviderOut:
        available = bool(
            self._settings.default_llm_base_url and self._settings.default_llm_api_key
        )
        return ProviderOut(
            id=PLATFORM_PROVIDER_ID,
            name="内置体验模型",
            protocol=self._settings.default_llm_protocol,
            base_url="",
            masked_key=None,
            enabled_models=self._settings.platform_models if available else [],
            is_active=available,
            is_builtin=True,
        )

    async def list_providers(self, db: AsyncSession, user_id: uuid.UUID) -> list[ProviderOut]:
        rows = (
            await db.execute(
                select(UserApiKey)
                .where(UserApiKey.user_id == user_id)
                .order_by(UserApiKey.created_at.desc())
            )
        ).scalars().all()
        return [self._builtin_provider_out(), *(self._to_provider_out(r) for r in rows)]

    async def create_provider(
        self, db: AsyncSession, user_id: uuid.UUID, payload: ProviderCreate
    ) -> ProviderOut:
        base_url = _validate_provider_url(payload.base_url)
        models = _clean_models(payload.enabled_models)
        encrypted = encrypt_api_key(
            payload.api_key,
            self._settings.byok_master_key,
            aad=self._aad(user_id),
        )
        record = UserApiKey(
            user_id=user_id,
            provider=payload.protocol,
            protocol=payload.protocol,
            label=payload.name.strip(),
            base_url=base_url,
            encrypted_key=encrypted,
            default_model=models[0] if models else "",
            enabled_models_json=models,
            model_capabilities_json=_dump_model_capabilities(payload.model_capabilities),
            is_active=payload.is_active,
        )
        db.add(record)
        await db.commit()
        await db.refresh(record)
        return self._to_provider_out(record)

    async def update_provider(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        provider_id: uuid.UUID,
        payload: ProviderUpdate,
    ) -> ProviderOut:
        record = await db.get(UserApiKey, provider_id)
        if record is None or record.user_id != user_id:
            raise NotFoundError("Model provider not found")
        if payload.name is not None:
            record.label = payload.name.strip()
        if payload.protocol is not None:
            record.protocol = payload.protocol
            record.provider = payload.protocol
        if payload.base_url is not None:
            record.base_url = _validate_provider_url(payload.base_url)
        if payload.enabled_models is not None:
            models = _clean_models(payload.enabled_models)
            record.enabled_models_json = models
            record.default_model = models[0] if models else ""
        if payload.model_capabilities is not None:
            record.model_capabilities_json = _dump_model_capabilities(payload.model_capabilities)
        if payload.is_active is not None:
            record.is_active = payload.is_active
        if payload.api_key is not None:
            record.encrypted_key = encrypt_api_key(
                payload.api_key,
                self._settings.byok_master_key,
                aad=self._aad(user_id),
            )
        await db.commit()
        await db.refresh(record)
        return self._to_provider_out(record)

    async def delete_provider(
        self, db: AsyncSession, user_id: uuid.UUID, provider_id: uuid.UUID
    ) -> None:
        record = await db.get(UserApiKey, provider_id)
        if record is None or record.user_id != user_id:
            raise NotFoundError("Model provider not found")
        await db.delete(record)
        await db.commit()

    async def discover_provider_models(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        payload: DiscoverModelsRequest,
        *,
        user_provider_client: httpx.AsyncClient | None = None,
    ) -> DiscoverModelsResponse:
        """Proxy model-list & reachability probe from backend so API keys never leak to browsers."""
        protocol: ProviderProtocol
        base_url: str
        api_key: str

        if payload.provider_id:
            if payload.provider_id == PLATFORM_PROVIDER_ID:
                models = [DiscoveredModelOut(id=m, owned_by="builtin") for m in self._settings.platform_models]
                reachable = bool(self._settings.default_llm_base_url and self._settings.default_llm_api_key)
                return DiscoverModelsResponse(
                    reachable=reachable,
                    protocol=self._settings.default_llm_protocol,
                    latency_ms=0,
                    models=models,
                    error=None if reachable else "内置体验服务未配置",
                )
            try:
                pid = uuid.UUID(payload.provider_id)
            except ValueError as exc:
                raise ValidationError("Invalid provider_id") from exc
            record = await db.get(UserApiKey, pid)
            if record is None or record.user_id != user_id:
                raise NotFoundError("Model provider not found")
            protocol = payload.protocol or ("anthropic" if record.protocol == "anthropic" else "openai")
            base_url = _validate_provider_url(payload.base_url or record.base_url)
            api_key = payload.api_key or self._decrypt(record)
        else:
            if not payload.base_url or not payload.api_key:
                raise ValidationError("Either provider_id or (base_url + api_key) must be provided")
            protocol = payload.protocol or "openai"
            base_url = _validate_provider_url(payload.base_url)
            api_key = payload.api_key

        if protocol == "anthropic":
            url = base_url if base_url.endswith("/models") else (
                f"{base_url}/models" if base_url.endswith("/v1") else f"{base_url}/v1/models"
            )
            headers = {
                "x-api-key": api_key,
                "anthropic-version": _ANTHROPIC_VERSION,
                "Accept": "application/json",
            }
        else:
            url = base_url if base_url.endswith("/models") else f"{base_url}/models"
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
            }

        started = time.monotonic()
        owns_client = user_provider_client is None
        client = user_provider_client or create_user_provider_client(timeout=20.0)

        try:
            resp = await client.get(url, headers=headers, timeout=20.0)
            latency_ms = int((time.monotonic() - started) * 1000)
            if resp.status_code >= 400:
                return DiscoverModelsResponse(
                    reachable=False,
                    protocol=protocol,
                    latency_ms=latency_ms,
                    models=[],
                    error=f"Upstream HTTP {resp.status_code}: {resp.text[:240]}",
                )
            data = resp.json()
            raw_list = data.get("data") if isinstance(data, dict) else (data if isinstance(data, list) else [])
            discovered: list[DiscoveredModelOut] = []
            seen: set[str] = set()
            for item in raw_list or []:
                if isinstance(item, dict) and item.get("id"):
                    mid = str(item["id"]).strip()
                    if mid and mid not in seen:
                        seen.add(mid)
                        discovered.append(
                            DiscoveredModelOut(
                                id=mid,
                                owned_by=str(item.get("owned_by") or item.get("type") or ""),
                            )
                        )
            discovered.sort(key=lambda m: m.id.lower())
            return DiscoverModelsResponse(
                reachable=True,
                protocol=protocol,
                latency_ms=latency_ms,
                models=discovered,
            )
        except Exception as exc:
            latency_ms = int((time.monotonic() - started) * 1000)
            return DiscoverModelsResponse(
                reachable=False,
                protocol=protocol,
                latency_ms=latency_ms,
                models=[],
                error=str(exc)[:240],
            )
        finally:
            if owns_client:
                await client.aclose()

    # ------------------------------------------------------------------
    # Legacy /api/account/api-keys wrappers (delegating to same table)
    # ------------------------------------------------------------------
    def _to_api_key_out(self, record: UserApiKey) -> ApiKeyOut:
        plaintext = self._decrypt(record)
        models = _clean_models(list(record.enabled_models_json or []), fallback=record.default_model)
        proto: ProviderProtocol = (
            "anthropic" if record.protocol == "anthropic" else "openai"
        )
        return ApiKeyOut(
            id=record.id,
            provider=record.provider,
            protocol=proto,
            label=record.label,
            base_url=record.base_url,
            masked_key=mask_api_key(plaintext),
            default_model=record.default_model or (models[0] if models else ""),
            enabled_models=models,
            model_capabilities=record.model_capabilities_json or {},
            is_active=record.is_active,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )

    async def list_api_keys(self, db: AsyncSession, user_id: uuid.UUID) -> list[ApiKeyOut]:
        rows = (
            await db.execute(
                select(UserApiKey)
                .where(UserApiKey.user_id == user_id)
                .order_by(UserApiKey.created_at.desc())
            )
        ).scalars().all()
        return [self._to_api_key_out(r) for r in rows]

    async def create_api_key(
        self, db: AsyncSession, user_id: uuid.UUID, payload: ApiKeyCreate
    ) -> ApiKeyOut:
        base_url = _validate_provider_url(payload.base_url)
        models = _clean_models(payload.enabled_models, fallback=payload.default_model)
        encrypted = encrypt_api_key(
            payload.api_key,
            self._settings.byok_master_key,
            aad=self._aad(user_id),
        )
        record = UserApiKey(
            user_id=user_id,
            provider=payload.provider.strip(),
            protocol=payload.protocol,
            label=payload.label.strip(),
            base_url=base_url,
            encrypted_key=encrypted,
            default_model=payload.default_model.strip() or (models[0] if models else ""),
            enabled_models_json=models,
            model_capabilities_json=_dump_model_capabilities(payload.model_capabilities),
            is_active=payload.is_active,
        )
        db.add(record)
        await db.commit()
        await db.refresh(record)
        return self._to_api_key_out(record)

    async def update_api_key(
        self, db: AsyncSession, user_id: uuid.UUID, key_id: uuid.UUID, payload: ApiKeyUpdate
    ) -> ApiKeyOut:
        record = await db.get(UserApiKey, key_id)
        if record is None or record.user_id != user_id:
            raise NotFoundError("Model provider not found")
        if payload.label is not None:
            record.label = payload.label.strip()
        if payload.protocol is not None:
            record.protocol = payload.protocol
        if payload.base_url is not None:
            record.base_url = _validate_provider_url(payload.base_url)
        if payload.enabled_models is not None:
            models = _clean_models(payload.enabled_models, fallback=payload.default_model or "")
            record.enabled_models_json = models
            if payload.default_model is None and models:
                record.default_model = models[0]
        if payload.default_model is not None:
            record.default_model = payload.default_model.strip()
            record.enabled_models_json = _clean_models(
                list(record.enabled_models_json or []), fallback=record.default_model
            )
        if payload.model_capabilities is not None:
            record.model_capabilities_json = _dump_model_capabilities(payload.model_capabilities)
        if payload.is_active is not None:
            record.is_active = payload.is_active
        if payload.api_key is not None:
            record.encrypted_key = encrypt_api_key(
                payload.api_key,
                self._settings.byok_master_key,
                aad=self._aad(user_id),
            )
        await db.commit()
        await db.refresh(record)
        return self._to_api_key_out(record)

    async def delete_api_key(
        self, db: AsyncSession, user_id: uuid.UUID, key_id: uuid.UUID
    ) -> None:
        await self.delete_provider(db, user_id, key_id)

    # ------------------------------------------------------------------
    # Explicit, transparent Provider + Model resolution (zero black-box routing)
    # ------------------------------------------------------------------
    async def resolve_llm_credentials(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        *,
        provider_id: str | None = None,
        model_id: str | None = None,
        api_key_id: uuid.UUID | None = None,
        model_override: str | None = None,
        user_preferences: dict[str, Any] | None = None,
        create_missing_quota: bool = True,
    ) -> ResolvedLLMCredentials:
        """Resolve exact (provider, model_id, protocol) deterministically without hidden routing."""
        record, requested_model = await self._resolve_model_route(
            db,
            user_id,
            provider_id=provider_id,
            model_id=model_id or model_override,
            api_key_id=api_key_id,
            user_preferences=user_preferences,
        )
        if record is None:
            return await self._resolve_platform_credentials(
                db, user_id, requested_model, create_missing_quota=create_missing_quota
            )
        return self._creds_from_provider(record, requested_model)

    async def resolve_model_profile(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        *,
        provider_id: str | None = None,
        model_id: str | None = None,
        user_preferences: dict[str, Any] | None = None,
    ) -> tuple[str, str, ModelProfile]:
        """Read the selected route's capabilities without decrypting keys or checking quota."""
        record, requested_model = await self._resolve_model_route(
            db, user_id, provider_id=provider_id, model_id=model_id, user_preferences=user_preferences
        )
        if record is None:
            final_model = self._platform_model_id(requested_model)
            return PLATFORM_PROVIDER_ID, final_model, match_model_profile(final_model)
        final_model = self._provider_model_id(record, requested_model)
        profile = match_model_profile(final_model, _model_capabilities(record, final_model))
        return str(record.id), final_model, profile

    async def _resolve_model_route(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        *,
        provider_id: str | None = None,
        model_id: str | None = None,
        api_key_id: uuid.UUID | None = None,
        user_preferences: dict[str, Any] | None = None,
    ) -> tuple[UserApiKey | None, str]:
        chosen_model = (model_id or "").strip()
        chosen_provider = (provider_id or "").strip()
        if not chosen_provider and api_key_id is not None:
            chosen_provider = str(api_key_id)

        # Fallback to explicit user default preference when omitted by caller.
        if not chosen_provider and isinstance(user_preferences, dict):
            pref_pid = str(user_preferences.get("default_provider_id") or "").strip()
            if pref_pid:
                chosen_provider = pref_pid
            if not chosen_model:
                chosen_model = str(user_preferences.get("default_model_id") or "").strip()

        # 1. Explicit platform built-in experience provider.
        if chosen_provider == PLATFORM_PROVIDER_ID:
            return None, chosen_model

        # 2. Explicit custom provider UUID.
        if chosen_provider:
            try:
                pid = uuid.UUID(chosen_provider)
            except ValueError as exc:
                raise ValidationError(f"Invalid provider_id: {chosen_provider!r}") from exc
            record = await db.get(UserApiKey, pid)
            if record is None or record.user_id != user_id:
                raise NotFoundError("Requested model provider not found")
            if not record.is_active:
                raise ValidationError(f"Model provider '{record.label}' is disabled")
            return record, chosen_model

        # 3. No provider specified anywhere: prefer built-in platform if configured;
        # otherwise use user's active custom provider if available.
        if self._settings.default_llm_base_url and self._settings.default_llm_api_key:
            return None, chosen_model

        stmt = (
            select(UserApiKey)
            .where(UserApiKey.user_id == user_id, UserApiKey.is_active.is_(True))
            .order_by(UserApiKey.updated_at.desc())
            .limit(1)
        )
        fallback_rec = (await db.execute(stmt)).scalar_one_or_none()
        if fallback_rec is not None:
            return fallback_rec, chosen_model

        raise ValidationError(
            "未配置可用模型服务，请先在模型设置中添加自定义服务商或启用内置体验模型。"
        )

    @staticmethod
    def _provider_model_id(record: UserApiKey, requested_model: str) -> str:
        models = _clean_models(list(record.enabled_models_json or []), fallback=record.default_model)
        final_model = requested_model or (models[0] if models else record.default_model)
        if not final_model:
            raise ValidationError(
                f"模型服务 '{record.label}' 未启用任何模型，请先拉取或手动添加模型 ID。"
            )
        return final_model

    def _creds_from_provider(
        self, record: UserApiKey, requested_model: str
    ) -> ResolvedLLMCredentials:
        final_model = self._provider_model_id(record, requested_model)
        proto: ProviderProtocol = (
            "anthropic" if record.protocol == "anthropic" else "openai"
        )
        return ResolvedLLMCredentials(
            base_url=record.base_url,
            api_key=self._decrypt(record),
            model_id=final_model,
            is_byok=True,
            protocol=proto,
            provider_id=str(record.id),
            model_capabilities=_model_capabilities(record, final_model),
        )

    def _platform_model_id(self, requested_model: str) -> str:
        allowed = self._settings.platform_models
        return requested_model or (allowed[0] if allowed else self._settings.default_llm_model)

    async def _resolve_platform_credentials(
        self, db: AsyncSession, user_id: uuid.UUID, requested_model: str,
        *, create_missing_quota: bool = True,
    ) -> ResolvedLLMCredentials:
        quota = (
            await self.get_quota(db, user_id) if create_missing_quota else await db.get(UserQuota, user_id)
        )
        if quota is None or quota.quota_usd_used >= quota.quota_usd_limit:
            raise QuotaError(_TRIAL_EXHAUSTED)
        if not self._settings.default_llm_base_url or not self._settings.default_llm_api_key:
            raise ValidationError("当前未配置内置体验模型服务，请在设置中添加自定义模型服务。")
        return ResolvedLLMCredentials(
            base_url=self._settings.default_llm_base_url,
            api_key=self._settings.default_llm_api_key,
            model_id=self._platform_model_id(requested_model),
            is_byok=False,
            protocol=self._settings.default_llm_protocol,
            provider_id=PLATFORM_PROVIDER_ID,
        )
