"""In-memory append-only EventStore for unit tests, offline eval, and RL rollouts."""

from __future__ import annotations

import asyncio
import copy
from collections import defaultdict
from typing import Any

from ..events import ASSISTANT_CHUNK, SessionEvent, now_ms
from .projection import CONTEXT_BOUNDARY_TYPES, context_read_bounds


class MemoryEventStore:
    """Thread/task-safe in-memory EventStore guaranteeing monotonic contiguous ``seq``."""

    def __init__(self) -> None:
        self._logs: dict[str, list[SessionEvent]] = defaultdict(list)
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def append(self, session_id: str, type: str, data: dict[str, Any]) -> SessionEvent:
        events = await self.append_many(session_id, [(type, data)])
        return events[0]

    async def append_many(
        self, session_id: str, entries: list[tuple[str, dict[str, Any]]]
    ) -> list[SessionEvent]:
        if not entries:
            return []
        async with self._locks[session_id]:
            log = self._logs[session_id]
            base_seq = len(log)
            ts = now_ms()
            created: list[SessionEvent] = []
            for offset, (ev_type, data) in enumerate(entries):
                ev = SessionEvent(
                    seq=base_seq + offset,
                    type=ev_type,
                    time_ms=ts,
                    data=copy.deepcopy(data),
                )
                log.append(ev)
                created.append(SessionEvent.from_dict(ev.to_dict()))
            return created

    async def read(
        self, session_id: str, after_seq: int = -1, *,
        include_types: tuple[str, ...] | None = None, exclude_types: tuple[str, ...] = (),
    ) -> list[SessionEvent]:
        async with self._locks[session_id]:
            log = self._logs.get(session_id, [])
            return [
                SessionEvent.from_dict(ev.to_dict())
                for ev in log
                if ev.seq > after_seq and ev.type not in exclude_types
                and (include_types is None or ev.type in include_types)
            ]

    async def read_context(
        self, session_id: str, *, truncate: bool = True, retain_types: tuple[str, ...] = (),
    ) -> list[SessionEvent]:
        async with self._locks[session_id]:
            log = self._logs.get(session_id, [])
            cutoff, keep = context_read_bounds([
                event for event in log if event.type in CONTEXT_BOUNDARY_TYPES
            ]) if truncate else (-1, set())
            return [
                SessionEvent.from_dict(event.to_dict()) for event in log
                if event.type != ASSISTANT_CHUNK and (
                    event.seq > cutoff or event.seq in keep or event.type in retain_types
                )
            ]
