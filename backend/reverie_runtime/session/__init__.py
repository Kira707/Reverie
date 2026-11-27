"""Session event store implementations, deterministic projection, and 3-tier compaction."""

from __future__ import annotations

from .compaction import CompactionResult, compact_session, should_auto_compact
from .memory_store import MemoryEventStore
from .projection import build_structured_prompt_view, derive_messages, estimate_tokens

__all__ = [
    "CompactionResult",
    "MemoryEventStore",
    "build_structured_prompt_view",
    "compact_session",
    "derive_messages",
    "estimate_tokens",
    "should_auto_compact",
]
