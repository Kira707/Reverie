"""In-memory append-only EventStore for unit tests, offline eval, and RL rollouts."""

from __future__ import annotations

import asyncio
import copy
from collections import defaultdict
from typing import Any

from ..events import SessionEvent, now_ms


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

    async def read(self, session_id: str, after_seq: int = -1) -> list[SessionEvent]:
        async with self._locks[session_id]:
            log = self._logs.get(session_id, [])
            return [
                SessionEvent.from_dict(ev.to_dict())
                for ev in log
                if ev.seq > after_seq
            ]
