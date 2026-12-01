"""Immutable event envelope and 25 canonical Reverie event types."""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field
from typing import Any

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
SUBAGENT_END = "subagent/end"

# --- 5. Context evolution ---
CONTEXT_INJECTED = "context/injected"
COMPACTION_SUMMARY = "compaction/summary"

# --- 6. Control & error ---
MODE_CHANGED = "mode/changed"
AGENT_INTERRUPT = "agent/interrupt"
AGENT_ERROR = "agent/error"
INTERACTION_QUESTION = "interaction/question"
INTERACTION_RESOLVED = "interaction/resolved"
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
        SUBAGENT_END,
        CONTEXT_INJECTED,
        COMPACTION_SUMMARY,
        MODE_CHANGED,
        AGENT_INTERRUPT,
        AGENT_ERROR,
        INTERACTION_QUESTION,
        INTERACTION_RESOLVED,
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
    return data
