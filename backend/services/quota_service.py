"""Invite redemption, trial quota accounting, and encrypted BYOK key resolution."""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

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
from backend.models import InviteCode, User, UserApiKey, UserQuota
from backend.schemas.auth import ApiKeyCreate, ApiKeyOut, ApiKeyUpdate, InviteCodeCreate


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


@dataclass(frozen=True, slots=True)
class ResolvedLLMCredentials:
    base_url: str
    api_key: str
    model_id: str
    is_byok: bool


class QuotaService:
    """Auth registration, invite redemption, atomic quota billing, and BYOK management."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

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

    async def register_user(
        self,
        db: AsyncSession,
        *,
        username: str,
        email: str,
        password: str,
        invite_code: str,
        role: str = "user",
    ) -> User:
        code_hash = hash_invite_code(invite_code)
        invite = await db.get(InviteCode, code_hash)
        if invite is None:
            raise AuthError("Invalid invite code")
        now = _utcnow()
        exp = _as_utc(invite.expires_at)
        if exp is not None and exp <= now:
            raise AuthError("Invite code has expired")
        if invite.used_count >= invite.max_uses:
            raise AuthError("Invite code has reached its usage limit")

        existing = await db.execute(
            select(User).where(or_(User.username == username, User.email == email))
        )
        if existing.scalar_one_or_none() is not None:
            raise ConflictError("Username or email is already registered")

        # Atomic conditional increment prevents invite over-redemption under concurrency.
        res = await db.execute(
            update(InviteCode)
            .where(
                InviteCode.code_hash == code_hash,
                InviteCode.used_count < InviteCode.max_uses,
            )
            .values(used_count=InviteCode.used_count + 1)
        )
        if res.rowcount != 1:
            raise AuthError("Invite code has already been exhausted")

        user = User(
            username=username.strip(),
            email=email.strip().lower(),
            password_hash=hash_password(password),
            role=role,
            status="active",
        )
        db.add(user)
        await db.flush()

        quota = UserQuota(
            user_id=user.id,
            quota_usd_limit=invite.initial_quota_usd,
            quota_usd_used=Decimal("0"),
        )
        db.add(quota)
        await db.commit()
        await db.refresh(user)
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
            raise QuotaError(
                "Trial quota exhausted. Please configure a personal BYOK API key to continue."
            )

    async def charge_usage(self, db: AsyncSession, user_id: uuid.UUID, cost_usd: float) -> None:
        if cost_usd <= 0:
            return
        delta = Decimal(str(round(cost_usd, 6)))
        await db.execute(
            update(UserQuota)
            .where(UserQuota.user_id == user_id)
            .values(
                quota_usd_used=UserQuota.quota_usd_used + delta,
                updated_at=_utcnow(),
            )
        )
        await db.commit()

    def _aad(self, user_id: uuid.UUID) -> bytes:
        return f"reverie:byok:{user_id}".encode("utf-8")

    def _to_api_key_out(self, record: UserApiKey) -> ApiKeyOut:
        plaintext = decrypt_api_key(
            record.encrypted_key,
            self._settings.byok_master_key,
            aad=self._aad(record.user_id),
        )
        return ApiKeyOut(
            id=record.id,
            provider=record.provider,
            label=record.label,
            base_url=record.base_url,
            masked_key=mask_api_key(plaintext),
            default_model=record.default_model,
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
        encrypted = encrypt_api_key(
            payload.api_key,
            self._settings.byok_master_key,
            aad=self._aad(user_id),
        )
        record = UserApiKey(
            user_id=user_id,
            provider=payload.provider.strip(),
            label=payload.label.strip(),
            base_url=payload.base_url.strip().rstrip("/"),
            encrypted_key=encrypted,
            default_model=payload.default_model.strip(),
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
            raise NotFoundError("API key not found")
        if payload.label is not None:
            record.label = payload.label.strip()
        if payload.base_url is not None:
            record.base_url = payload.base_url.strip().rstrip("/")
        if payload.default_model is not None:
            record.default_model = payload.default_model.strip()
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
        record = await db.get(UserApiKey, key_id)
        if record is None or record.user_id != user_id:
            raise NotFoundError("API key not found")
        await db.delete(record)
        await db.commit()

    async def resolve_llm_credentials(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        *,
        api_key_id: uuid.UUID | None = None,
        model_override: str | None = None,
    ) -> ResolvedLLMCredentials:
        """Select user's BYOK key if configured, otherwise enforce platform trial quota."""
        key_record: UserApiKey | None = None
        if api_key_id is not None:
            key_record = await db.get(UserApiKey, api_key_id)
            if key_record is None or key_record.user_id != user_id:
                raise NotFoundError("Requested BYOK API key not found")
        else:
            stmt = (
                select(UserApiKey)
                .where(UserApiKey.user_id == user_id, UserApiKey.is_active.is_(True))
                .order_by(UserApiKey.updated_at.desc())
                .limit(1)
            )
            key_record = (await db.execute(stmt)).scalar_one_or_none()

        if key_record is not None:
            secret = decrypt_api_key(
                key_record.encrypted_key,
                self._settings.byok_master_key,
                aad=self._aad(user_id),
            )
            return ResolvedLLMCredentials(
                base_url=key_record.base_url,
                api_key=secret,
                model_id=model_override or key_record.default_model,
                is_byok=True,
            )

        await self.check_trial_quota(db, user_id)
        if not self._settings.default_llm_base_url or not self._settings.default_llm_api_key:
            raise ValidationError(
                "No personal BYOK API key is active and no platform default LLM credentials are configured."
            )
        return ResolvedLLMCredentials(
            base_url=self._settings.default_llm_base_url,
            api_key=self._settings.default_llm_api_key,
            model_id=model_override or self._settings.default_llm_model,
            is_byok=False,
        )
