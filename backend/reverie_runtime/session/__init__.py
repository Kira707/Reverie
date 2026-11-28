"""Session event store implementations, deterministic projection, and 3-tier compaction."""

from __future__ import annotations

from .compaction import CompactionResult, compact_session, should_auto_compact
from .memory_store import MemoryEventStore
from .projection import (
    build_structured_prompt_view,
    build_turn_trace,
    derive_messages,
    estimate_tokens,
    list_session_turns,
)

__all__ = [
    "CompactionResult",
    "MemoryEventStore",
    "build_structured_prompt_view",
    "build_turn_trace",
    "compact_session",
    "derive_messages",
    "estimate_tokens",
    "list_session_turns",
    "should_auto_compact",
]
