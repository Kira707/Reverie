"""PostgreSQL-backed persistent EventStore implementing reverie_runtime.protocols.EventStore."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import and_, case, func, or_, select, true, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from backend.core.errors import ConflictError, NotFoundError
from backend.models import Session, SessionEventRecord
from backend.reverie_runtime.events import (
    ASSISTANT_CHUNK, CONVERSATION_EVENT_TYPES, INTERACTION_QUESTION, INTERACTION_RESOLVED,
    LLM_USAGE, SESSION_FORKED, STEP_END, TOOL_APPROVAL, TURN_END, TURN_START, SessionEvent, now_ms,
)
from backend.reverie_runtime.session.projection import CONTEXT_BOUNDARY_TYPES, context_read_bounds


class PgEventStore:
    """Append-only SQLAlchemy 2.0 EventStore with per-session serialized ``seq`` allocation."""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession],
        record_usage: Callable[[AsyncSession, uuid.UUID, dict[str, Any]], Awaitable[bool]] | None = None,
        *,
        expected_lease_epoch: int | None = None,
        before_append: Callable[[AsyncSession], Awaitable[None]] | None = None,
        on_append: Callable[[AsyncSession, Session, list[SessionEvent]], Awaitable[None]] | None = None,
        after_append: Callable[[Session, list[SessionEvent]], Awaitable[None]] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._record_usage = record_usage
        self._expected_lease_epoch = expected_lease_epoch
        self._before_append = before_append
        self._on_append = on_append
        self._after_append = after_append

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
            if self._before_append is not None:
                await self._before_append(db)
            sess = await self.lock_session(db, session_id)
            if sess.lifecycle != "active":
                raise ConflictError("Session is being deleted", code="resource_draining")
            events = await self.append_many_in_tx(
                db, session_id, entries, expected_lease_epoch=self._expected_lease_epoch
            )
            if self._on_append is not None:
                await self._on_append(db, sess, events)
            await db.commit()
        if self._after_append is not None:
            await self._after_append(sess, events)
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

    async def read(
        self, session_id: str, after_seq: int = -1, *,
        include_types: tuple[str, ...] | None = None, exclude_types: tuple[str, ...] = (),
    ) -> list[SessionEvent]:
        async with self._session_factory() as db:
            return await self.read_in_tx(
                db, session_id, after_seq=after_seq, include_types=include_types, exclude_types=exclude_types,
            )

    async def read_context(
        self, session_id: str, *, truncate: bool = True, retain_types: tuple[str, ...] = (),
    ) -> list[SessionEvent]:
        async with self._session_factory() as db:
            if not truncate:
                return await self.read_in_tx(db, session_id, exclude_types=(ASSISTANT_CHUNK,))
            # Both reads are bounded by the same append-only watermark under READ COMMITTED.
            last = await self.last_seq(db, session_id)
            boundaries = await self.read_in_tx(
                db, session_id, include_types=CONTEXT_BOUNDARY_TYPES, through_seq=last,
            )
            cutoff, keep = context_read_bounds(boundaries)
            return await self.read_in_tx(
                db, session_id, after_seq=cutoff, include_seqs=keep,
                through_seq=last, exclude_types=(ASSISTANT_CHUNK,), retain_types=retain_types,
            )

    async def last_seq(self, db: AsyncSession, session_id: str | uuid.UUID) -> int:
        return int(await db.scalar(select(func.coalesce(func.max(SessionEventRecord.seq), -1)).where(
            SessionEventRecord.session_id == self._to_uuid(session_id)
        )))

    async def stream_page(self, session_id: uuid.UUID, after_seq: int) -> list[SessionEvent]:
        async with self._session_factory() as db:
            return await self.read_in_tx(db, str(session_id), after_seq=after_seq, limit=200)

    async def stream_attempt(
        self, session_id: uuid.UUID, after_seq: int, *, first: bool, anchor_seq: int | None = None,
    ) -> tuple[int | None, int | None, str] | None:
        """Read the attempt and its own durable boundary in a single statement."""
        sid = self._to_uuid(session_id)
        event = SessionEventRecord
        attempt = aliased(SessionEventRecord)
        anchors = select(attempt.seq, attempt.data["turn_id"].as_string().label("turn_id")).where(
            attempt.session_id == sid,
            or_(attempt.type == TURN_START, and_(
                attempt.type == INTERACTION_RESOLVED,
                attempt.data["resolution"].as_string().in_(("approved", "denied", "answered", "skipped")),
            )),
        )
        if anchor_seq is not None:
            anchors = anchors.where(attempt.seq == anchor_seq)
        elif first:
            anchors = anchors.where(attempt.seq > after_seq).order_by(attempt.seq.asc())
        else:
            last_fork = select(func.coalesce(func.max(event.seq), -1)).where(
                event.session_id == sid, event.type == SESSION_FORKED,
            ).scalar_subquery()
            anchors = anchors.where(attempt.seq > last_fork).order_by(attempt.seq.desc())
        anchor = anchors.limit(1).subquery()
        attach = true() if first or anchor_seq is not None else Session.status.in_(
            ("running", "awaiting_approval", "waiting_approval", "awaiting_input")
        )
        event_turn_id = event.data["turn_id"].as_string()
        requests = (TOOL_APPROVAL, INTERACTION_QUESTION)
        tail = aliased(SessionEventRecord)
        tail_turn_id = tail.data["turn_id"].as_string()
        has_suspension_tail = select(tail.seq).where(
            tail.session_id == event.session_id, tail.seq == event.seq + 1,
            tail.type == STEP_END, tail.data["suspended"].as_boolean().is_(True),
            or_(tail_turn_id == anchor.c.turn_id, tail_turn_id.is_(None)),
        ).correlate(event, anchor).exists()
        final = select(case(
            (and_(event.type.in_(requests), has_suspension_tail), event.seq + 1),
            else_=event.seq,
        )).where(
            event.session_id == sid, event.seq > anchor.c.seq,
            event.type.in_((TURN_END, *requests)),
            or_(event_turn_id == anchor.c.turn_id, event_turn_id.is_(None)),
        ).order_by(event.seq).limit(1).correlate(anchor).scalar_subquery()
        query = (
            select(anchor.c.seq, final, Session.status)
            .select_from(Session).outerjoin(anchor, attach).where(Session.id == sid)
        )
        async with self._session_factory() as db:
            row = (await db.execute(query)).one_or_none()
            return tuple(row) if row is not None else None

    async def read_in_tx(
        self, db: AsyncSession, session_id: str, *, after_seq: int = -1,
        limit: int | None = None,
        include_types: tuple[str, ...] | None = None, exclude_types: tuple[str, ...] = (),
        through_seq: int | None = None, include_seqs: set[int] | None = None,
        retain_types: tuple[str, ...] = (),
    ) -> list[SessionEvent]:
        cursor = SessionEventRecord.seq > after_seq
        if include_seqs:
            cursor = or_(cursor, SessionEventRecord.seq.in_(include_seqs))
        if retain_types:
            cursor = or_(cursor, SessionEventRecord.type.in_(retain_types))
        stmt = (
            select(SessionEventRecord)
            .where(
                SessionEventRecord.session_id == self._to_uuid(session_id),
                cursor,
            )
            .order_by(SessionEventRecord.seq.asc())
        )
        if through_seq is not None:
            stmt = stmt.where(SessionEventRecord.seq <= through_seq)
        if exclude_types:
            stmt = stmt.where(SessionEventRecord.type.not_in(exclude_types))
        if include_types is not None:
            stmt = stmt.where(SessionEventRecord.type.in_(include_types))
        if limit is not None:
            stmt = stmt.limit(limit)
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
