"""Session management, streaming turn requests, telemetry status, and turn trace schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.reverie_runtime.tools.approval import ApprovalMode, DEFAULT_APPROVAL_MODE
from backend.schemas.auth import QuotaOut, ThinkingEffort
from backend.schemas.feedback import FeedbackReceipt

SessionTaskState = Literal["running", "unread", "idle"]


class SessionCreate(BaseModel):
    project_id: uuid.UUID | None = None
    title: str = Field(default="New Session", min_length=1, max_length=255)
    mode: Literal["standard", "plan", "goal"] = "standard"
    approval_mode: ApprovalMode | None = None
    preset_id: uuid.UUID | None = None
    agent_role: str | None = Field(default=None, max_length=64)
    provider_id: str | None = Field(default=None, max_length=128)
    model_id: str | None = Field(default=None, max_length=128)
    thinking_effort: ThinkingEffort | None = None
    model_overrides_json: dict[str, Any] = Field(default_factory=dict)


class SessionUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    is_pinned: bool | None = None
    has_unread: bool | None = None
    mode: Literal["standard", "plan", "goal"] | None = None
    approval_mode: ApprovalMode | None = None
    preset_id: uuid.UUID | None = None
    provider_id: str | None = Field(default=None, max_length=128)
    model_id: str | None = Field(default=None, max_length=128)
    thinking_effort: ThinkingEffort | None = None


class DuplicateSessionRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)


class SessionUsageSummary(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0
    cache_hit_rate: float = 0.0
    cost_usd: float = 0.0
    step_count: int = 0
    child_session_count: int = 0


class SessionOut(BaseModel):
    """Session list item with pin ordering, tri-state indicator, and explicit model selection."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    user_id: uuid.UUID
    parent_id: uuid.UUID | None = None
    forked_from_id: uuid.UUID | None = None
    forked_at_seq: int | None = None
    title: str
    mode: str
    approval_mode: ApprovalMode = DEFAULT_APPROVAL_MODE
    status: str
    task_state: SessionTaskState = "idle"
    is_pinned: bool = False
    has_unread: bool = False
    preset_id: uuid.UUID | None = None
    agent_role: str | None = None
    provider_id: str | None = None
    model_id: str | None = None
    thinking_effort: ThinkingEffort | None = None
    step_count: int = 0
    total_tokens: int = 0
    model_overrides_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class SessionSearchHit(BaseModel):
    session_id: uuid.UUID
    project_id: uuid.UUID
    project_name: str
    title: str
    updated_at: datetime
    source: Literal["title", "user", "assistant"]
    snippet: str


class ProjectWithSessionsOut(BaseModel):
    files_revision: int = 0
    id: uuid.UUID
    owner_id: uuid.UUID
    name: str
    description: str
    is_default: bool = False
    rag_enabled: bool = False
    default_mode: str = "standard"
    settings_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime
    sessions: list[SessionOut] = Field(default_factory=list)


class ProjectTreeResponse(BaseModel):
    projects: list[ProjectWithSessionsOut] = Field(default_factory=list)


class GoalContractPayload(BaseModel):
    objective: str = ""
    acceptance_criteria: list[str] = Field(default_factory=list)
    max_steps: int | None = Field(default=None, gt=0, strict=True)
    max_cost_usd: float | None = Field(default=None, gt=0, allow_inf_nan=False, strict=True)
    max_consecutive_errors: int = Field(default=3, ge=1, le=20)


class GoalProgressOut(BaseModel):
    steps_used: int = 0
    max_steps: int | None = Field(default=None, gt=0, strict=True)
    cost_usd: float = 0.0
    max_cost_usd: float | None = Field(default=None, gt=0, allow_inf_nan=False, strict=True)
    consecutive_errors: int = 0
    max_consecutive_errors: int = 3
    completed: bool = False
    tripped_breaker: str | None = None


class SessionDetailOut(SessionOut):
    parent_title: str | None = None
    usage: SessionUsageSummary
    latest_seq: int = -1
    goal_progress: GoalProgressOut | None = None
    feedback: list[FeedbackReceipt] = Field(default_factory=list)


class SendMessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=100_000)
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    mode: Literal["standard", "plan", "goal"] | None = None
    approval_mode: ApprovalMode | None = None
    provider_id: str | None = Field(default=None, max_length=128)
    model_id: str | None = Field(default=None, max_length=128)
    thinking_effort: ThinkingEffort | None = None
    # Legacy alias kept for compatibility; temperature/max_tokens are ignored at gateway.
    model_overrides: dict[str, Any] | None = None
    api_key_id: uuid.UUID | None = None
    goal_contract: GoalContractPayload | None = None


class QuickStartRequest(SendMessageRequest):
    project_id: uuid.UUID | None = None
    title: str | None = Field(default=None, min_length=1, max_length=255)
    preset_id: uuid.UUID | None = None


class CompactRequest(BaseModel):
    keep_hint: str = Field(default="", max_length=2000)
    provider_id: str | None = Field(default=None, max_length=128)
    model_id: str | None = Field(default=None, max_length=128)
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


class ApprovalResolutionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=1000)


class ApprovalResolution(BaseModel):
    kind: Literal["approval"]
    resolution: Literal["approved", "denied"]
    payload: ApprovalResolutionPayload | None = None


class QuestionResolutionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answers: dict[str, str | list[str]]


class QuestionResolution(BaseModel):
    kind: Literal["question"]
    resolution: Literal["answered", "skipped"]
    payload: QuestionResolutionPayload | None = None


class InteractionQuestion(BaseModel):
    id: str
    question: str
    options: list[str] = Field(default_factory=list)
    multi_select: bool = False
    allow_free_text: bool = True


class PendingInteractionOut(BaseModel):
    suspension_id: str
    kind: Literal["approval", "question"]
    call_id: str
    turn_id: str
    mode_epoch_id: str | None = None
    questions: list[InteractionQuestion] | None = None
    name: str | None = None
    arguments: str | None = None
    reason: str | None = None
    effective_permission: str | None = None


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


class ContextTelemetryOut(BaseModel):
    used_tokens: int = 0
    limit_tokens: int = 128000
    usage_ratio: float = 0.0
    cached_tokens: int = 0
    cache_hit_rate: float = 0.0
    prefix_cached_tokens: int = 0


class SessionStatusOut(BaseModel):
    session_id: uuid.UUID
    mode: str
    approval_mode: ApprovalMode = DEFAULT_APPROVAL_MODE
    status: str = "idle"
    pending_interaction: PendingInteractionOut | None = None
    task_state: SessionTaskState
    provider_id: str | None = None
    model_id: str | None = None
    thinking_effort: ThinkingEffort | None = None
    context_window: int
    auto_compact_soft_tokens: int
    context: ContextTelemetryOut
    session_usage: SessionUsageSummary
    quota: QuotaOut


class TurnSummaryOut(BaseModel):
    turn_index: int
    user_seq: int
    end_seq: int
    user_preview: str = ""
    model_id: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0
    cache_hit_rate: float = 0.0
    cost_usd: float = 0.0


class TurnTraceBlockOut(BaseModel):
    id: str
    role: str
    kind: str
    title: str
    content: str
    estimated_tokens: int
    cache_hit: bool
    trust_level: str | None = None
    source: dict[str, Any] | None = None
    plan_phase: Literal["plan_drafting", "plan_approved"] | None = None
    context_source: Literal["memory", "workspace_instruction"] | None = None
    context_key: str | None = None
    context_version: int | str | None = None


class TurnTraceOut(BaseModel):
    session_id: uuid.UUID
    schema_status: Literal["available", "unavailable"] = "unavailable"
    effective_tools: list[dict[str, Any]] = Field(default_factory=list)
    turn_index: int
    user_seq: int
    model_id: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0
    cache_hit_rate: float = 0.0
    cost_usd: float = 0.0
    blocks: list[TurnTraceBlockOut] = Field(default_factory=list)


class PromptBlockOut(BaseModel):
    context_source: Literal["memory", "workspace_instruction"] | None = None
    context_key: str | None = None
    context_version: int | str | None = None
    id: str
    category: str
    label: str
    role: str
    content: str
    seq_range: list[int] | None = None
    estimated_tokens: int
    cached_prefix: bool
    trust_level: str | None = None
    source: dict[str, Any] | None = None
    plan_phase: Literal["plan_drafting", "plan_approved"] | None = None


class StructuredPromptViewOut(BaseModel):
    session_id: uuid.UUID
    schema_status: Literal["available", "unavailable"] = "unavailable"
    effective_tools: list[dict[str, Any]] = Field(default_factory=list)
    messages: list[dict[str, Any]]
    blocks: list[PromptBlockOut]
    total_estimated_tokens: int
    cached_prefix_tokens: int
    context_window: int


class RollbackResponse(BaseModel):
    session_id: uuid.UUID
    rolled_back_user_seq: int
    reverted_to_seq: int
    restored_user_text: str
