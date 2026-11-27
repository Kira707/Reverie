"""Project workspace and document upload/preview schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    default_mode: Literal["standard", "plan", "goal"] = "standard"
    settings_json: dict[str, Any] = Field(default_factory=dict)
    seed_demo_paper: bool = False


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    rag_enabled: bool | None = None
    default_mode: Literal["standard", "plan", "goal"] | None = None
    settings_json: dict[str, Any] | None = None


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    owner_id: uuid.UUID
    name: str
    description: str
    rag_enabled: bool
    default_mode: str
    settings_json: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class FileEntry(BaseModel):
    path: str
    name: str
    is_dir: bool
    size_bytes: int
    modified_ms: int


class FileTreeResponse(BaseModel):
    project_id: uuid.UUID
    entries: list[FileEntry]


class FilePreviewResponse(BaseModel):
    path: str
    content: str
    size_bytes: int
    truncated: bool = False
    parsed_path: str | None = None


class UploadResponse(BaseModel):
    path: str
    size_bytes: int
    parse_status: Literal["none", "queued", "completed", "failed"] = "none"
    parsed_path: str | None = None
