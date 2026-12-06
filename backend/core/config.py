"""Environment configuration with strict production safety validation."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from backend.reverie_runtime.context import DEFAULT_MAX_RETRY_AFTER_S
from backend.reverie_runtime.protocols import DEFAULT_MAX_WORKSPACE_BYTES

_DEV_JWT_PLACEHOLDER = "dev-insecure-jwt-secret-change-in-production-32bytes"
_DEV_BYOK_PLACEHOLDER = "0" * 64  # 32-byte hex dev key


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="REVERIE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    env: Literal["dev", "test", "prod"] = "dev"
    app_name: str = "Reverie"

    database_url: str = "postgresql+asyncpg://reverie:reverie@localhost:5432/reverie"
    auto_init_schema: bool = True
    redis_url: str = "redis://localhost:6379/0"

    jwt_secret: str = _DEV_JWT_PLACEHOLDER
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60 * 24 * 7
    cookie_secure: bool = False
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    auth_cookie_name: str = "reverie_access"
    csrf_cookie_name: str = "reverie_csrf"
    csrf_header_name: str = "X-CSRF-Token"

    # 32-byte hex or urlsafe base64 key used for AES-256-GCM BYOK encryption.
    byok_master_key: str = _DEV_BYOK_PLACEHOLDER

    data_dir: Path = Field(default_factory=lambda: Path("var/workspaces"))
    max_workspace_bytes: int = Field(default=DEFAULT_MAX_WORKSPACE_BYTES, gt=0)
    max_upload_bytes: int = 50 * 1024 * 1024  # 50 MiB per file

    rate_limit_per_min: int = 20
    user_event_queue_size: int = Field(default=128, gt=0)
    turn_lock_ttl_seconds: int = Field(default=360, gt=0)
    step_timeout_s: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    turn_timeout_s: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    llm_max_retry_after_s: float = Field(default=DEFAULT_MAX_RETRY_AFTER_S, ge=0, allow_inf_nan=False)

    default_llm_protocol: Literal["openai", "anthropic"] = "openai"
    default_llm_base_url: str = ""
    default_llm_api_key: str = ""
    default_llm_model: str = "deepseek-chat"
    default_llm_models: list[str] = Field(default_factory=list)
    session_title_polish: bool = False

    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    admin_bootstrap_invite: str = ""
    bootstrap_open_first_admin: bool = True
    enable_eval_api: bool = False

    # Sandbox configuration: 'auto' resolves to 'worker' in prod and 'local' in dev/test.
    sandbox_mode: Literal["auto", "worker", "local"] = "auto"
    sandbox_socket_path: str = "/run/reverie-sandbox/worker.sock"
    sandbox_container_workspace_base: str = "/workspace"

    # Optional Hybrid RAG cloud Embedding / Rerank APIs (fallback to deterministic local in dev/test).
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = "text-embedding-3-small"
    embedding_dim: int = 1536
    rerank_base_url: str = ""
    rerank_api_key: str = ""
    rerank_model: str = "BAAI/bge-reranker-v2-m3"

    # Dynamic skills directory override and optional web search provider credentials.
    skills_dir: Path | None = None
    bocha_api_key: str = Field(default="", repr=False)
    tavily_api_key: str = Field(default="", repr=False)
    searxng_url: str = ""
    exa_api_key: str = Field(default="", repr=False)

    # Directories explicitly designated for redacted evaluation publications.
    eval_runs_dirs: list[Path] = Field(
        default_factory=lambda: [Path("eval/fixtures/runs")]
    )

    @property
    def platform_models(self) -> list[str]:
        seen: set[str] = set()
        models: list[str] = []
        for raw in (self.default_llm_model, *self.default_llm_models):
            m = str(raw or "").strip()
            if m and m not in seen:
                seen.add(m)
                models.append(m)
        return models

    @property
    def effective_sandbox_mode(self) -> Literal["worker", "local"]:
        if self.sandbox_mode == "auto":
            return "worker" if self.env == "prod" else "local"
        return self.sandbox_mode

    @model_validator(mode="after")
    def _validate_production_invariants(self) -> Settings:
        self.admin_bootstrap_invite = self.admin_bootstrap_invite.strip()
        if self.env == "prod":
            if self.jwt_secret == _DEV_JWT_PLACEHOLDER or len(self.jwt_secret) < 32:
                raise ValueError("REVERIE_JWT_SECRET must be set to >=32 random chars in prod")
            if self.byok_master_key == _DEV_BYOK_PLACEHOLDER:
                raise ValueError("REVERIE_BYOK_MASTER_KEY must be configured in prod")
            if not self.cookie_secure:
                raise ValueError("REVERIE_COOKIE_SECURE must be true in prod")
            if self.sandbox_mode == "local":
                raise ValueError(
                    "REVERIE_SANDBOX_MODE='local' is forbidden in prod; use 'worker' (network_mode: none)"
                )
        if self.admin_bootstrap_invite and not 4 <= len(self.admin_bootstrap_invite) <= 128:
            raise ValueError("REVERIE_ADMIN_BOOTSTRAP_INVITE must contain 4 to 128 characters")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
