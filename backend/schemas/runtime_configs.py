"""Runtime skills hot-scan diagnostics and runtime_configs CRUD schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class SkillItemOut(BaseModel):
    name: str
    description: str
    mode: str
    triggers: list[str] = Field(default_factory=list)
    source_path: str
    scripts: list[str] = Field(default_factory=list)
    references: list[str] = Field(default_factory=list)


class SkillDiagnosticOut(BaseModel):
    path: str
    line_no: int
    message: str


class SkillsScanResponse(BaseModel):
    skills: list[SkillItemOut]
    diagnostics: list[SkillDiagnosticOut]


RuntimeConfigKind = Literal["skill", "character", "preset", "lorebook", "mcp_server"]


class RuntimeConfigCreate(BaseModel):
    kind: RuntimeConfigKind
    name: str = Field(min_length=1, max_length=128)
    is_public: bool = False
    enabled: bool = True
    payload: dict[str, Any] = Field(default_factory=dict)


class RuntimeConfigUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    is_public: bool | None = None
    enabled: bool | None = None
    payload: dict[str, Any] | None = None


class RuntimeConfigOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    owner_id: uuid.UUID
    kind: str
    name: str
    is_public: bool
    enabled: bool
    payload: dict[str, Any]
    created_at: datetime
    updated_at: datetime
