"""Immutable event envelope and canonical Reverie event types."""

from __future__ import annotations

import copy
import hashlib
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from .llm.types import LLMError, LLMResult

UsagePurpose = Literal["step", "compaction", "subagent", "goal_report", "error_report", "memory_discovery", "title"]

# --- 1. Session lifecycle ---
SESSION_START = "session/start"
SESSION_FORKED = "session/forked"
CONFIG_SNAPSHOT = "config/snapshot"

# --- 2. Turn & step lifecycle ---
TURN_START = "turn/start"
TURN_END = "turn/end"
TURN_ROLLED_BACK = "turn/rolled_back"
STEP_START = "step/start"
STEP_END = "step/end"

# --- 3. Model interaction ---
USER_MESSAGE = "user/message"
ASSISTANT_CHUNK = "assistant/chunk"
ASSISTANT_MESSAGE = "assistant/message"
LLM_USAGE = "llm/usage"

# --- 4. Tool & subagent coordination ---
TOOL_CALL = "tool/call"
TOOL_APPROVAL = "tool/approval"
TOOL_RESULT = "tool/result"
SUBAGENT_START = "subagent/start"
SUBAGENT_PROGRESS = "subagent/progress"
SUBAGENT_END = "subagent/end"

# --- 5. Context evolution ---
CONTEXT_INJECTED = "context/injected"
MANAGED_CONTEXT_SOURCES = frozenset({"memory", "workspace_instruction"})
COMPACTION_SUMMARY = "compaction/summary"

# --- 6. Control & error ---
MODE_CHANGED = "mode/changed"
PLAN_APPROVED = "plan/approved"
AGENT_INTERRUPT = "agent/interrupt"
AGENT_ERROR = "agent/error"
INTERACTION_QUESTION = "interaction/question"
INTERACTION_RESOLVED = "interaction/resolved"
INTERACTION_CONSUMED = "interaction/consumed"
GOAL_COMPLETION = "goal/completion"

ALL_EVENT_TYPES: frozenset[str] = frozenset(
    {
        SESSION_START,
        SESSION_FORKED,
        CONFIG_SNAPSHOT,
        TURN_START,
        TURN_END,
        TURN_ROLLED_BACK,
        STEP_START,
        STEP_END,
        USER_MESSAGE,
        ASSISTANT_CHUNK,
        ASSISTANT_MESSAGE,
        LLM_USAGE,
        TOOL_CALL,
        TOOL_APPROVAL,
        TOOL_RESULT,
        SUBAGENT_START,
        SUBAGENT_PROGRESS,
        SUBAGENT_END,
        CONTEXT_INJECTED,
        COMPACTION_SUMMARY,
        MODE_CHANGED,
        PLAN_APPROVED,
        AGENT_INTERRUPT,
        AGENT_ERROR,
        INTERACTION_QUESTION,
        INTERACTION_RESOLVED,
        INTERACTION_CONSUMED,
        GOAL_COMPLETION,
    }
)

# Events shown in conversation-focused pagination (excludes high-frequency chunks/step markers).
CONVERSATION_EVENT_TYPES: frozenset[str] = frozenset(
    {
        USER_MESSAGE,
        ASSISTANT_MESSAGE,
        TOOL_CALL,
        TOOL_APPROVAL,
        INTERACTION_QUESTION,
        INTERACTION_RESOLVED,
        TOOL_RESULT,
        SUBAGENT_START,
        SUBAGENT_END,
        CONTEXT_INJECTED,
        COMPACTION_SUMMARY,
        MODE_CHANGED,
        TURN_ROLLED_BACK,
        AGENT_INTERRUPT,
        AGENT_ERROR,
    }
)


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass(frozen=True, slots=True)
class SessionEvent:
    """Append-only event record; historical events are never mutated or deleted."""

    seq: int
    type: str
    time_ms: int
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "type": self.type,
            "time_ms": self.time_ms,
            "data": copy.deepcopy(self.data),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> SessionEvent:
        return cls(
            seq=int(payload["seq"]),
            type=str(payload["type"]),
            time_ms=int(payload["time_ms"]),
            data=copy.deepcopy(dict(payload.get("data") or {})),
        )


def make_user_message_data(
    content: str,
    *,
    attachments: list[dict[str, Any]] | None = None,
    is_synthetic: bool = False,
) -> dict[str, Any]:
    """Canonical payload for ``user/message`` events (reserves ``is_synthetic`` for Goal continuations)."""
    return {
        "content": content,
        "attachments": list(attachments or []),
        "is_synthetic": bool(is_synthetic),
    }


def context_content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]


def make_context_injected_data(
    source: str, key: str, content: str, *, revoked: bool = False
) -> dict[str, Any]:
    data = {
        "source": source,
        "key": key,
        "content": content,
        "content_hash": context_content_hash(content),
    }
    if revoked:
        data["revoked"] = True
    return data


def make_llm_usage_data(
    result: LLMResult,
    *,
    model_id: str,
    turn_id: str,
    purpose: UsagePurpose,
    mode_epoch_id: str | None = None,
    request_seq: int | None = None,
) -> dict[str, Any]:
    usage = result.usage
    return {
        "usage_id": uuid.uuid4().hex,
        "turn_id": turn_id,
        "mode_epoch_id": mode_epoch_id,
        "purpose": purpose,
        "model": result.model or model_id,
        "model_id": model_id,
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
        "cached_tokens": usage.cached_tokens,
        "total_tokens": usage.total_tokens or usage.prompt_tokens + usage.completion_tokens,
        "cost_usd": usage.cost_usd,
        "request_seq": request_seq,
    }


def make_failed_llm_usage_data(
    error: LLMError,
    *,
    model_id: str,
    turn_id: str,
    purpose: UsagePurpose,
    mode_epoch_id: str | None = None,
    request_seq: int | None = None,
) -> dict[str, Any]:
    from .llm.types import LLMResult, LLMUsage

    data = make_llm_usage_data(
        LLMResult(content="", usage=error.usage or LLMUsage()),
        model_id=model_id, turn_id=turn_id, purpose=purpose,
        mode_epoch_id=mode_epoch_id, request_seq=request_seq,
    )
    data.update(failed=True, usage_available=error.usage is not None, error_kind=error.kind)
    return data


def make_tool_result_data(
    *,
    tool_call_id: str,
    name: str,
    content: str,
    is_error: bool = False,
    artifacts: list[dict[str, Any]] | None = None,
    stops_turn: bool = False,
    ui_diff: str | None = None,
    citations: list[dict[str, Any]] | None = None,
    source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Canonical payload for ``tool/result`` events.

    ``ui_diff`` and ``citations`` are structured UI metadata and are NEVER merged into LLM ``content``.
    """
    data: dict[str, Any] = {
        "tool_call_id": tool_call_id,
        "name": name,
        "content": content,
        "is_error": bool(is_error),
        "artifacts": list(artifacts or []),
        "stops_turn": bool(stops_turn),
    }
    if ui_diff is not None:
        data["ui_diff"] = ui_diff
    if citations:
        data["citations"] = list(citations)
    if source:
        data["source_kind"] = source["source_kind"]
        data["source"] = source
    return data
