"""Project workspace, hierarchical file tree, and file CRUD schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ParseStatus = Literal["none", "queued", "ready", "failed"]
PreviewKind = Literal["text", "markdown", "pdf", "image", "csv", "html", "binary"]
ProjectSkillStatus = Literal["experimental", "active", "disabled"]


class WorkspaceInstructionOut(BaseModel):
    provenance: Literal["authored", "external"]
    state: Literal["absent", "pending", "applied", "disabled", "unavailable"]
    rel_path: str | None = None
    content_hash: str | None = None


class WorkspaceInstructionUpdate(BaseModel):
    action: Literal["enable", "disable"]
    rel_path: Literal["REVERIE.md", "AGENTS.md", "CLAUDE.md"]
    content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class ProjectSkillOut(BaseModel):
    name: str
    description: str
    path: str
    status: ProjectSkillStatus
    revision: str
    document_sha256: str
    resources: list[str]


class ProjectSkillsOut(BaseModel):
    skills: list[ProjectSkillOut]
    diagnostics: list[str]


class ProjectSkillUpdate(BaseModel):
    status: ProjectSkillStatus
    expected_revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    default_mode: Literal["standard", "plan", "goal"] = "standard"
    settings_json: dict[str, Any] = Field(default_factory=dict)
    seed_demo_paper: bool = False
    is_default: bool = False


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
    is_default: bool = False
    rag_enabled: bool
    files_revision: int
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
    parse_status: ParseStatus = "none"


class FileTreeNode(BaseModel):
    path: str
    name: str
    is_dir: bool
    size_bytes: int = 0
    modified_ms: int = 0
    parse_status: ParseStatus = "none"
    is_example: bool = False
    children: list[FileTreeNode] = Field(default_factory=list)


class FileTreeResponse(BaseModel):
    files_revision: int = 0
    project_id: uuid.UUID
    tree: list[FileTreeNode] = Field(default_factory=list)
    entries: list[FileEntry] = Field(default_factory=list)


class FileCreateRequest(BaseModel):
    path: str = Field(min_length=1, max_length=512)
    is_dir: bool = False
    content: str = ""


class FileRenameRequest(BaseModel):
    old_path: str = Field(min_length=1, max_length=512)
    new_path: str = Field(min_length=1, max_length=512)


class FilePreviewResponse(BaseModel):
    path: str
    content: str
    size_bytes: int
    truncated: bool = False
    parsed_path: str | None = None
    preview_kind: PreviewKind
    editable: bool
    etag: str
    inline_url: str | None = None
    parse_status: ParseStatus = "none"
    parse_error: str | None = None
    parsed_content: str | None = None
    first_line: int | None = None
    last_line: int | None = None
    total_lines: int | None = None


class FileUpdateRequest(BaseModel):
    path: str = Field(min_length=1, max_length=512)
    content: str
    expected_etag: str | None = None


class FileUpdateResponse(BaseModel):
    path: str
    size_bytes: int
    modified_ms: int
    etag: str
    files_revision: int


class UploadResponse(BaseModel):
    path: str
    size_bytes: int
    parse_status: ParseStatus = "none"
    parsed_path: str | None = None
    parse_error: str | None = None
