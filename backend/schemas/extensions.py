"""Unified extension management schemas (Skills, MCP, Presets/Characters, Lorebooks) & token estimates."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

InjectionMode = Literal["pull", "auto"]
McpTransport = Literal["stdio", "sse", "streamable_http"]
MCP_SECRET_MASK = "••••••••"


class SkillExtensionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    content: str = Field(min_length=1, max_length=100_000)
    enabled: bool = True
    injection_mode: InjectionMode = "pull"
    triggers: list[str] = Field(default_factory=list)


class SkillExtensionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=1000)
    content: str | None = Field(default=None, min_length=1, max_length=100_000)
    enabled: bool | None = None
    injection_mode: InjectionMode | None = None
    triggers: list[str] | None = None


class SkillExtensionOut(BaseModel):
    id: str
    name: str
    description: str
    content: str
    enabled: bool = True
    injection_mode: InjectionMode = "pull"
    triggers: list[str] = Field(default_factory=list)
    is_builtin: bool = False
    is_overridden: bool = False
    scripts: list[str] = Field(default_factory=list)
    references: list[str] = Field(default_factory=list)
    estimated_tokens: int = 0
    updated_at: datetime | None = None


class _McpCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    enabled: bool = True


class McpStdioCreate(_McpCreate):
    transport: Literal["stdio"]
    command: str = Field(min_length=1, max_length=4096)
    args: list[str] = Field(default_factory=list)
    cwd: str | None = Field(default=None, max_length=4096)
    env: dict[str, str] = Field(default_factory=dict, repr=False)


class _McpRemoteCreate(_McpCreate):
    url: str = Field(min_length=1, max_length=512)
    headers: dict[str, str] = Field(default_factory=dict, repr=False)


class McpSseCreate(_McpRemoteCreate):
    transport: Literal["sse"]


class McpStreamableHttpCreate(_McpRemoteCreate):
    transport: Literal["streamable_http"]


McpExtensionCreate = Annotated[
    McpStdioCreate | McpSseCreate | McpStreamableHttpCreate, Field(discriminator="transport")
]


class McpExtensionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=128)
    enabled: bool | None = None
    transport: McpTransport | None = None
    url: str | None = Field(default=None, max_length=512)
    command: str | None = Field(default=None, max_length=4096)
    args: list[str] | None = None
    cwd: str | None = Field(default=None, max_length=4096)
    headers: dict[str, str | None] | None = Field(
        default=None, repr=False,
        description="Omit a key or send the response mask to keep it. Send a string to replace or null to delete.",
    )
    env: dict[str, str | None] | None = Field(
        default=None, repr=False,
        description="Omit a key or send the response mask to keep it. Send a string to replace or null to delete.",
    )
    confirm_header_reuse: bool = Field(
        default=False, description="Allow remaining stored headers to be sent to a changed origin.",
    )


class McpExtensionOut(BaseModel):
    id: uuid.UUID
    name: str
    enabled: bool = True
    transport: McpTransport
    url: str | None = None
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    cwd: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    env: dict[str, str] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class McpConnectionTestOut(BaseModel):
    status: Literal["ok", "failed"]
    transport: McpTransport
    elapsed_ms: int
    tools: list[str] = Field(default_factory=list)
    stage: str | None = None
    error_code: str | None = None
    message: str | None = None


class PresetExtensionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    kind: Literal["preset", "character"] = "preset"
    enabled: bool = True
    system_prompt: str = Field(default="", max_length=100_000)
    description: str = Field(default="", max_length=4000)
    personality: str = Field(default="", max_length=4000)
    scenario: str = Field(default="", max_length=4000)
    first_message: str = Field(default="", max_length=8000)
    extra: dict[str, Any] = Field(default_factory=dict)


class PresetExtensionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    enabled: bool | None = None
    system_prompt: str | None = Field(default=None, max_length=100_000)
    description: str | None = Field(default=None, max_length=4000)
    personality: str | None = Field(default=None, max_length=4000)
    scenario: str | None = Field(default=None, max_length=4000)
    first_message: str | None = Field(default=None, max_length=8000)
    extra: dict[str, Any] | None = None


class PresetExtensionOut(BaseModel):
    id: uuid.UUID
    name: str
    kind: Literal["preset", "character"] = "preset"
    enabled: bool = True
    system_prompt: str = ""
    description: str = ""
    personality: str = ""
    scenario: str = ""
    first_message: str = ""
    estimated_tokens: int = 0
    created_at: datetime
    updated_at: datetime


class LorebookExtensionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    content: str = Field(min_length=1, max_length=100_000)
    enabled: bool = True
    injection_mode: InjectionMode = "auto"
    always_inject: bool = False
    keywords: list[str] = Field(default_factory=list)
    priority: int = 0
    case_sensitive: bool = False
    is_regex: bool = False


class LorebookExtensionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    content: str | None = Field(default=None, min_length=1, max_length=100_000)
    enabled: bool | None = None
    injection_mode: InjectionMode | None = None
    always_inject: bool | None = None
    keywords: list[str] | None = None
    priority: int | None = None
    case_sensitive: bool | None = None
    is_regex: bool | None = None


class LorebookExtensionOut(BaseModel):
    id: uuid.UUID
    name: str
    content: str
    enabled: bool = True
    injection_mode: InjectionMode = "auto"
    always_inject: bool = False
    keywords: list[str] = Field(default_factory=list)
    priority: int = 0
    case_sensitive: bool = False
    is_regex: bool = False
    estimated_tokens: int = 0
    created_at: datetime
    updated_at: datetime


class TokenBudgetItemOut(BaseModel):
    id: str
    category: Literal["skill", "lorebook", "preset"]
    name: str
    injection_mode: str
    estimated_tokens: int


class ExtensionTokenEstimateOut(BaseModel):
    total_auto_injected_tokens: int = 0
    skill_auto_tokens: int = 0
    lorebook_auto_tokens: int = 0
    items: list[TokenBudgetItemOut] = Field(default_factory=list)


class ExtensionsOverviewOut(BaseModel):
    skills: list[SkillExtensionOut] = Field(default_factory=list)
    mcps: list[McpExtensionOut] = Field(default_factory=list)
    presets: list[PresetExtensionOut] = Field(default_factory=list)
    lorebooks: list[LorebookExtensionOut] = Field(default_factory=list)
    token_estimate: ExtensionTokenEstimateOut = Field(default_factory=ExtensionTokenEstimateOut)
