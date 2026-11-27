"""Session lineage, event pagination, SSE requests, and structured prompt view schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class SessionCreate(BaseModel):
    project_id: uuid.UUID
    title: str = Field(default="New Session", min_length=1, max_length=255)
    mode: Literal["standard", "plan", "goal"] = "standard"
    preset_id: uuid.UUID | None = None
    agent_role: str | None = Field(default=None, max_length=64)
    model_overrides_json: dict[str, Any] = Field(default_factory=dict)


class SessionUsageSummary(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    step_count: int = 0
    child_session_count: int = 0


class SessionOut(BaseModel):
    """Session list & lineage item; preserves full parent/fork tree plus lightweight metrics."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    user_id: uuid.UUID
    parent_id: uuid.UUID | None = None
    forked_from_id: uuid.UUID | None = None
    forked_at_seq: int | None = None
    title: str
    mode: str
    status: str
    preset_id: uuid.UUID | None = None
    agent_role: str | None = None
    step_count: int = 0
    total_tokens: int = 0
    model_overrides_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class GoalProgressOut(BaseModel):
    steps_used: int = 0
    max_steps: int = 12
    cost_usd: float = 0.0
    max_cost_usd: float = 1.0
    consecutive_errors: int = 0
    max_consecutive_errors: int = 3
    completed: bool = False
    tripped_breaker: str | None = None


class SessionDetailOut(SessionOut):
    usage: SessionUsageSummary
    latest_seq: int = -1
    goal_progress: GoalProgressOut | None = None


class SendMessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=100_000)
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    mode: Literal["standard", "plan", "goal"] | None = None
    model_overrides: dict[str, Any] | None = None
    api_key_id: uuid.UUID | None = None
    goal_contract: dict[str, Any] | None = None


class CompactRequest(BaseModel):
    keep_hint: str = Field(default="", max_length=2000)
    api_key_id: uuid.UUID | None = None


class CompactResponse(BaseModel):
    session_id: uuid.UUID
    compacted: bool
    tier: Literal["none", "l1", "l2"] = "none"
    covers_to_seq: int = -1
    pruned_count: int = 0
    estimated_saved_tokens: int = 0
    summary: str = ""


class ApprovalRequest(BaseModel):
    approved: bool
    reason: str = Field(default="", max_length=1000)


class RollbackResponse(BaseModel):
    session_id: uuid.UUID
    rolled_back_user_seq: int
    reverted_to_seq: int
    restored_user_text: str


class SessionEventOut(BaseModel):
    seq: int
    type: str
    time_ms: int
    data: dict[str, Any]


class EventPageResponse(BaseModel):
    session_id: uuid.UUID
    events: list[SessionEventOut]
    has_more: bool
    next_before: int | None = None
    next_after: int | None = None
    total_count: int


class PromptBlockOut(BaseModel):
    id: str
    category: str
    label: str
    role: str
    content: str
    seq_range: list[int] | None = None
    estimated_tokens: int
    cached_prefix: bool


class StructuredPromptViewOut(BaseModel):
    session_id: uuid.UUID
    messages: list[dict[str, Any]]
    blocks: list[PromptBlockOut]
    total_estimated_tokens: int
    cached_prefix_tokens: int
    context_window: int
