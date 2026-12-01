"""PostgreSQL-backed persistent EventStore implementing reverie_runtime.protocols.EventStore."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.models import Session, SessionEventRecord
from backend.reverie_runtime.events import CONVERSATION_EVENT_TYPES, LLM_USAGE, SessionEvent, now_ms


class PgEventStore:
    """Append-only SQLAlchemy 2.0 EventStore with per-session serialized ``seq`` allocation."""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession],
        record_usage: Callable[[AsyncSession, uuid.UUID, dict[str, Any]], Awaitable[bool]] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._record_usage = record_usage

    @staticmethod
    def _to_uuid(session_id: str | uuid.UUID) -> uuid.UUID:
        return session_id if isinstance(session_id, uuid.UUID) else uuid.UUID(str(session_id))

    async def append(self, session_id: str, type: str, data: dict[str, Any]) -> SessionEvent:
        created = await self.append_many(session_id, [(type, data)])
        return created[0]

    async def append_many(
        self, session_id: str, entries: list[tuple[str, dict[str, Any]]]
    ) -> list[SessionEvent]:
        if not entries:
            return []
        sid = self._to_uuid(session_id)
        ts = now_ms()
        async with self._session_factory() as db:
            # Lock the parent session row on PostgreSQL so concurrent writers never collide on seq.
            stmt_lock = select(Session.id).where(Session.id == sid)
            if db.bind and db.bind.dialect.name == "postgresql":
                stmt_lock = stmt_lock.with_for_update()
            await db.execute(stmt_lock)

            max_seq_res = await db.execute(
                select(func.coalesce(func.max(SessionEventRecord.seq), -1)).where(
                    SessionEventRecord.session_id == sid
                )
            )
            base_seq = int(max_seq_res.scalar_one()) + 1

            records: list[SessionEventRecord] = []
            events: list[SessionEvent] = []
            for offset, (ev_type, data) in enumerate(entries):
                seq = base_seq + offset
                records.append(
                    SessionEventRecord(
                        session_id=sid,
                        seq=seq,
                        type=ev_type,
                        time_ms=ts,
                        data=dict(data),
                    )
                )
                events.append(SessionEvent(seq=seq, type=ev_type, time_ms=ts, data=dict(data)))

            db.add_all(records)
            if self._record_usage is not None:
                for event in events:
                    if event.type == LLM_USAGE:
                        await self._record_usage(db, sid, event.data)
            await db.commit()
            return events

    async def read(self, session_id: str, after_seq: int = -1) -> list[SessionEvent]:
        sid = self._to_uuid(session_id)
        async with self._session_factory() as db:
            stmt = (
                select(SessionEventRecord)
                .where(
                    SessionEventRecord.session_id == sid,
                    SessionEventRecord.seq > after_seq,
                )
                .order_by(SessionEventRecord.seq.asc())
            )
            rows = (await db.execute(stmt)).scalars().all()
            return [
                SessionEvent(seq=r.seq, type=r.type, time_ms=r.time_ms, data=dict(r.data or {}))
                for r in rows
            ]

    async def read_page(
        self,
        session_id: str | uuid.UUID,
        *,
        before: int | None = None,
        after: int | None = None,
        limit: int = 50,
        conversation_only: bool = False,
    ) -> tuple[list[SessionEvent], bool, int]:
        """Cursor pagination returning ``(events_asc, has_more, total_count)``."""
        sid = self._to_uuid(session_id)
        clamped_limit = max(1, min(200, limit))
        async with self._session_factory() as db:
            base_filters = [SessionEventRecord.session_id == sid]
            if conversation_only:
                base_filters.append(SessionEventRecord.type.in_(CONVERSATION_EVENT_TYPES))

            total_count = int(
                (
                    await db.execute(
                        select(func.count(SessionEventRecord.id)).where(*base_filters)
                    )
                ).scalar_one()
            )

            filters = list(base_filters)
            if after is not None:
                filters.append(SessionEventRecord.seq > after)
                order_clause = SessionEventRecord.seq.asc()
                reverse_after = False
            elif before is not None:
                filters.append(SessionEventRecord.seq < before)
                order_clause = SessionEventRecord.seq.desc()
                reverse_after = True
            else:
                order_clause = SessionEventRecord.seq.desc()
                reverse_after = True

            stmt = (
                select(SessionEventRecord)
                .where(*filters)
                .order_by(order_clause)
                .limit(clamped_limit + 1)
            )
            rows = list((await db.execute(stmt)).scalars().all())
            has_more = len(rows) > clamped_limit
            rows = rows[:clamped_limit]
            if reverse_after:
                rows.reverse()

            events = [
                SessionEvent(seq=r.seq, type=r.type, time_ms=r.time_ms, data=dict(r.data or {}))
                for r in rows
            ]
            return events, has_more, total_count
