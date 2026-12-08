"""Authentication, profile, settings, quota, and two-level model provider schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    AliasChoices,
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    TypeAdapter,
    field_validator,
    model_validator,
)

ProviderProtocol = Literal["openai", "anthropic"]
ThinkingEffort = Literal["off", "low", "medium", "high"]
ThemePreference = Literal["system", "light", "dark"]
WebSearchProvider = Literal["bocha", "tavily", "searxng", "exa", "bing_cn", "ddg_lite"]
WEB_SEARCH_KEY_FIELDS = ("bocha_api_key", "tavily_api_key", "exa_api_key")
_HTTP_URL = TypeAdapter(AnyHttpUrl)


class UserPreferencesOut(BaseModel):
    theme: ThemePreference = "system"
    language: str = "zh-CN"
    default_provider_id: str = "platform"
    default_model_id: str = ""
    default_thinking_effort: ThinkingEffort = "medium"
    auto_approve_writes: bool = True
    auto_approve_exec: bool = False
    auto_compact: bool = True
    memory_enabled: bool = False
    memory_auto_suggest: bool = False
    max_steps: int | None = Field(default=None, gt=0, strict=True)
    searxng_url: str | None = None


class UserSettingsUpdate(BaseModel):
    theme: ThemePreference | None = None
    language: str | None = Field(default=None, min_length=2, max_length=32)
    default_provider_id: str | None = Field(default=None, max_length=128)
    default_model_id: str | None = Field(default=None, max_length=128)
    default_thinking_effort: ThinkingEffort | None = None
    auto_approve_writes: bool | None = None
    auto_approve_exec: bool | None = None
    auto_compact: bool | None = None
    memory_enabled: bool | None = None
    memory_auto_suggest: bool | None = None
    max_steps: int | None = Field(default=None, gt=0, strict=True)
    searxng_url: str | None = Field(default=None, max_length=512)
    # Search credentials are write-only. Null clears an account override.
    bocha_api_key: SecretStr | None = Field(default=None, repr=False)
    tavily_api_key: SecretStr | None = Field(default=None, repr=False)
    exa_api_key: SecretStr | None = Field(default=None, repr=False)

    @field_validator("searxng_url")
    @classmethod
    def _validate_searxng_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        url = _HTTP_URL.validate_python(value)
        if any(part is not None for part in (url.username, url.password, url.query, url.fragment)):
            raise ValueError("SearXNG URL must omit credentials, query and fragment")
        return str(url)


class WebSearchProbeRequest(BaseModel):
    provider: WebSearchProvider


class WebSearchProbeOut(BaseModel):
    provider: WebSearchProvider
    reachable: bool
    status: str


class ProfileUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    avatar_url: str | None = Field(default=None, max_length=1024)


class RegisterRequest(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=8, max_length=128)
    invite_code: str | None = Field(default=None, min_length=4, max_length=128)


class LoginRequest(BaseModel):
    username_or_email: str = Field(min_length=2, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    username: str
    display_name: str = ""
    avatar_url: str | None = None
    email: str
    role: str
    status: str
    is_demo: bool
    preferences: UserPreferencesOut = Field(default_factory=UserPreferencesOut)
    expires_at: datetime | None = None
    created_at: datetime

    @model_validator(mode="before")
    @classmethod
    def _populate_display_and_prefs(cls, data: Any) -> Any:
        if hasattr(data, "__dict__"):
            raw_prefs = getattr(data, "preferences_json", None) or {}
            disp = (getattr(data, "display_name", "") or "").strip() or getattr(
                data, "username", ""
            )
            return {
                "id": data.id,
                "username": data.username,
                "display_name": disp,
                "avatar_url": getattr(data, "avatar_url", None),
                "email": data.email,
                "role": data.role,
                "status": data.status,
                "is_demo": data.is_demo,
                "preferences": UserPreferencesOut.model_validate(raw_prefs),
                "expires_at": data.expires_at,
                "created_at": data.created_at,
            }
        if isinstance(data, dict):
            if not (data.get("display_name") or "").strip() and data.get("username"):
                data = {**data, "display_name": data["username"]}
            if "preferences" not in data and "preferences_json" in data:
                data = {
                    **data,
                    "preferences": UserPreferencesOut.model_validate(
                        data.get("preferences_json") or {}
                    ),
                }
        return data


class AuthResponse(BaseModel):
    user: UserOut
    csrf_token: str


class QuotaOut(BaseModel):
    quota_usd_limit: float
    quota_usd_used: float
    quota_usd_remaining: float
    updated_at: datetime


class ModelCapabilityOverride(BaseModel):
    context_window: int | None = Field(default=None, gt=0, strict=True)
    max_output_tokens: int | None = Field(default=None, gt=0, strict=True)
    auto_compact_soft_tokens: int | None = Field(default=None, gt=0, strict=True)


ModelCapabilities = dict[
    Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)],
    ModelCapabilityOverride,
]
_CAPABILITIES_INPUT = AliasChoices("model_capabilities", "model_capabilities_json")


class ProviderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    protocol: ProviderProtocol = "openai"
    base_url: str = Field(min_length=8, max_length=512)
    api_key: str = Field(min_length=1, max_length=512)
    enabled_models: list[str] = Field(default_factory=list)
    model_capabilities: ModelCapabilities = Field(
        default_factory=dict, validation_alias=_CAPABILITIES_INPUT
    )
    is_active: bool = True


class ProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    protocol: ProviderProtocol | None = None
    base_url: str | None = Field(default=None, min_length=8, max_length=512)
    api_key: str | None = Field(default=None, min_length=1, max_length=512)
    enabled_models: list[str] | None = None
    model_capabilities: ModelCapabilities | None = Field(
        default=None, validation_alias=_CAPABILITIES_INPUT
    )
    is_active: bool | None = None


class ProviderOut(BaseModel):
    id: str
    name: str
    protocol: ProviderProtocol = "openai"
    base_url: str = ""
    masked_key: str | None = None
    enabled_models: list[str] = Field(default_factory=list)
    model_capabilities: ModelCapabilities = Field(default_factory=dict)
    is_active: bool = True
    is_builtin: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ProvidersListResponse(BaseModel):
    providers: list[ProviderOut]


class DiscoverModelsRequest(BaseModel):
    provider_id: str | None = None
    protocol: ProviderProtocol | None = None
    base_url: str | None = Field(default=None, min_length=8, max_length=512)
    api_key: str | None = Field(default=None, min_length=1, max_length=512)


class DiscoveredModelOut(BaseModel):
    id: str
    owned_by: str = ""


class DiscoverModelsResponse(BaseModel):
    reachable: bool
    protocol: ProviderProtocol
    latency_ms: int = 0
    models: list[DiscoveredModelOut] = Field(default_factory=list)
    error: str | None = None


# Legacy-compatible API key schemas kept for smooth backend migration.
class ApiKeyCreate(BaseModel):
    provider: str = Field(min_length=1, max_length=64)
    protocol: ProviderProtocol = "openai"
    label: str = Field(min_length=1, max_length=128)
    base_url: str = Field(min_length=8, max_length=512)
    api_key: str = Field(min_length=4, max_length=512)
    default_model: str = Field(default="", max_length=128)
    enabled_models: list[str] = Field(default_factory=list)
    model_capabilities: ModelCapabilities = Field(
        default_factory=dict, validation_alias=_CAPABILITIES_INPUT
    )
    is_active: bool = True


class ApiKeyUpdate(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=128)
    protocol: ProviderProtocol | None = None
    base_url: str | None = Field(default=None, min_length=8, max_length=512)
    api_key: str | None = Field(default=None, min_length=4, max_length=512)
    default_model: str | None = Field(default=None, max_length=128)
    enabled_models: list[str] | None = None
    model_capabilities: ModelCapabilities | None = Field(
        default=None, validation_alias=_CAPABILITIES_INPUT
    )
    is_active: bool | None = None


class ApiKeyOut(BaseModel):
    id: uuid.UUID
    provider: str
    protocol: ProviderProtocol = "openai"
    label: str
    base_url: str
    masked_key: str
    default_model: str
    enabled_models: list[str] = Field(default_factory=list)
    model_capabilities: ModelCapabilities = Field(default_factory=dict)
    is_active: bool
    created_at: datetime
    updated_at: datetime


class InviteCodeCreate(BaseModel):
    initial_quota_usd: float = Field(default=2.0, ge=0.0, le=1000.0)
    max_uses: int = Field(default=1, ge=1, le=10000)
    expires_in_days: int | None = Field(default=30, ge=1, le=3650)
    note: str = Field(default="", max_length=255)


class InviteCodeOut(BaseModel):
    code: str
    initial_quota_usd: float
    max_uses: int
    used_count: int
    expires_at: datetime | None = None
    note: str | None = None
