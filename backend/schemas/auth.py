"""Authentication, quota, invite code, and BYOK API key Pydantic schemas."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class RegisterRequest(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=8, max_length=128)
    invite_code: str = Field(min_length=4, max_length=128)


class LoginRequest(BaseModel):
    username_or_email: str = Field(min_length=2, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    username: str
    email: str
    role: str
    status: str
    is_demo: bool
    expires_at: datetime | None = None
    created_at: datetime


class AuthResponse(BaseModel):
    user: UserOut
    csrf_token: str


class QuotaOut(BaseModel):
    quota_usd_limit: float
    quota_usd_used: float
    quota_usd_remaining: float
    updated_at: datetime


class ApiKeyCreate(BaseModel):
    provider: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=128)
    base_url: str = Field(min_length=8, max_length=512)
    api_key: str = Field(min_length=4, max_length=512)
    default_model: str = Field(min_length=1, max_length=128)
    is_active: bool = True


class ApiKeyUpdate(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=128)
    base_url: str | None = Field(default=None, min_length=8, max_length=512)
    api_key: str | None = Field(default=None, min_length=4, max_length=512)
    default_model: str | None = Field(default=None, min_length=1, max_length=128)
    is_active: bool | None = None


class ApiKeyOut(BaseModel):
    id: uuid.UUID
    provider: str
    label: str
    base_url: str
    masked_key: str
    default_model: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class InviteCodeCreate(BaseModel):
    initial_quota_usd: float = Field(default=2.0, ge=0.0, le=1000.0)
    max_uses: int = Field(default=1, ge=1, le=10000)
    expires_in_days: int | None = Field(default=30, ge=1, le=3650)
    note: str = Field(default="", max_length=500)


class InviteCodeOut(BaseModel):
    code: str
    initial_quota_usd: float
    max_uses: int
    used_count: int
    expires_at: datetime | None = None
    note: str | None = None
