"""PostgreSQL-backed persistent EventStore implementing reverie_runtime.protocols.EventStore."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.core.errors import ConflictError, NotFoundError
from backend.models import Session, SessionEventRecord
from backend.reverie_runtime.events import CONVERSATION_EVENT_TYPES, LLM_USAGE, SessionEvent, now_ms


class PgEventStore:
    """Append-only SQLAlchemy 2.0 EventStore with per-session serialized ``seq`` allocation."""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession],
        record_usage: Callable[[AsyncSession, uuid.UUID, dict[str, Any]], Awaitable[bool]] | None = None,
        *,
        expected_lease_epoch: int | None = None,
        on_append: Callable[[AsyncSession, Session, list[SessionEvent]], Awaitable[None]] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._record_usage = record_usage
        self._expected_lease_epoch = expected_lease_epoch
        self._on_append = on_append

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
        async with self._session_factory() as db:
            sess = await self.lock_session(db, session_id)
            events = await self.append_many_in_tx(
                db, session_id, entries, expected_lease_epoch=self._expected_lease_epoch
            )
            if self._on_append is not None:
                await self._on_append(db, sess, events)
            await db.commit()
            return events

    async def lock_session(self, db: AsyncSession, session_id: str | uuid.UUID) -> Session:
        sid = self._to_uuid(session_id)
        stmt = select(Session).where(Session.id == sid).execution_options(populate_existing=True)
        if db.get_bind().dialect.name == "sqlite":
            # SQLite has no row locks. Start a write transaction before inspecting state.
            await db.execute(
                update(Session).where(Session.id == sid)
                .values(lease_epoch=Session.lease_epoch, updated_at=Session.updated_at)
                .execution_options(synchronize_session=False)
            )
        else:
            stmt = stmt.with_for_update()
        sess = (await db.execute(stmt)).scalar_one_or_none()
        if sess is None:
            raise NotFoundError("Session not found")
        return sess

    async def append_many_in_tx(
        self, db: AsyncSession, session_id: str, entries: list[tuple[str, dict[str, Any]]],
        *, expected_lease_epoch: int | None = None,
    ) -> list[SessionEvent]:
        """Append using the caller's locked session row and transaction."""
        if not entries:
            return []
        sid = self._to_uuid(session_id)
        if expected_lease_epoch is not None:
            await db.flush()
            actual_epoch = await db.scalar(select(Session.lease_epoch).where(Session.id == sid))
            if actual_epoch != expected_lease_epoch:
                raise ConflictError("Turn lease changed", code="stale_lease")

        max_seq = await db.scalar(
            select(func.coalesce(func.max(SessionEventRecord.seq), -1)).where(
                SessionEventRecord.session_id == sid
            )
        )
        base_seq = int(max_seq) + 1
        ts = now_ms()
        events = [
            SessionEvent(seq=base_seq + offset, type=ev_type, time_ms=ts, data=dict(data))
            for offset, (ev_type, data) in enumerate(entries)
        ]
        db.add_all([
            SessionEventRecord(
                session_id=sid, seq=event.seq, type=event.type, time_ms=ts, data=event.data,
            )
            for event in events
        ])
        if self._record_usage is not None:
            for event in events:
                if event.type == LLM_USAGE:
                    await self._record_usage(db, sid, event.data)
        # Flush before another in-transaction append, even with autoflush disabled.
        await db.flush()
        return events

    async def read(self, session_id: str, after_seq: int = -1) -> list[SessionEvent]:
        async with self._session_factory() as db:
            return await self.read_in_tx(db, session_id, after_seq=after_seq)

    async def read_in_tx(
        self, db: AsyncSession, session_id: str, *, after_seq: int = -1,
    ) -> list[SessionEvent]:
        stmt = (
            select(SessionEventRecord)
            .where(
                SessionEventRecord.session_id == self._to_uuid(session_id),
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
