"""Session lifecycle, lineage listing, Fork, Rollback, status reconciliation, and Prompt View."""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ConflictError, NotFoundError, ValidationError
from backend.core.redis import CoordinationBackend
from backend.models import Project, Session, SessionEventRecord
from backend.reverie_runtime.context import RuntimeContext, RuntimeMode
from backend.reverie_runtime.events import (
    AGENT_ERROR,
    ASSISTANT_MESSAGE,
    LLM_USAGE,
    SESSION_FORKED,
    SESSION_START,
    STEP_START,
    TOOL_APPROVAL,
    TOOL_RESULT,
    TURN_END,
    TURN_ROLLED_BACK,
    USER_MESSAGE,
    SessionEvent,
    now_ms,
)
from backend.reverie_runtime.llm.profiles import match_model_profile
from backend.reverie_runtime.loop.modes import GoalContract, compute_goal_progress
from backend.reverie_runtime.loop.runner import load_default_system_prompt
from backend.reverie_runtime.session.compaction import compact_session as run_compaction
from backend.reverie_runtime.session.projection import (
    _filter_rolled_back,
    build_structured_prompt_view,
)
from backend.reverie_runtime.tools import build_default_registry
from backend.schemas.sessions import (
    CompactResponse,
    EventPageResponse,
    GoalProgressOut,
    PromptBlockOut,
    RollbackResponse,
    SessionCreate,
    SessionDetailOut,
    SessionEventOut,
    SessionOut,
    SessionUsageSummary,
    StructuredPromptViewOut,
)
from backend.services.pg_event_store import PgEventStore

if TYPE_CHECKING:
    from backend.services.turn_manager import TurnManager


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _derive_reconciled_status(log: list[SessionEvent]) -> str:
    """Infer true session status from the immutable event log after a lost worker."""
    active = _filter_rolled_back(log)
    if not active:
        return "idle"

    resolved_calls = {
        str(ev.data.get("tool_call_id"))
        for ev in active
        if ev.type == TOOL_RESULT
    }
    for ev in reversed(active):
        if ev.type == TURN_END:
            return "error" if ev.data.get("stop_reason") == "error" else "idle"
        if ev.type == TOOL_APPROVAL:
            call_id = str(ev.data.get("tool_call_id") or "")
            if call_id and call_id not in resolved_calls:
                return "awaiting_approval"
        if ev.type == AGENT_ERROR:
            return "error"
    return "idle"


class SessionService:
    """Session lineage CRUD, Fork, Rollback tombstone, and Inspector projections."""

    def __init__(self, event_store: PgEventStore, default_model: str = "deepseek-chat") -> None:
        self._store = event_store
        self._default_model = default_model

    async def create_session(
        self, db: AsyncSession, user_id: uuid.UUID, payload: SessionCreate
    ) -> SessionOut:
        project = await db.get(Project, payload.project_id)
        if project is None or project.owner_id != user_id:
            raise NotFoundError("Project not found")

        sess = Session(
            project_id=payload.project_id,
            user_id=user_id,
            title=payload.title.strip(),
            mode=payload.mode,
            status="idle",
            preset_id=payload.preset_id,
            agent_role=payload.agent_role,
            model_overrides_json=dict(payload.model_overrides_json),
        )
        db.add(sess)
        await db.commit()
        await db.refresh(sess)

        await self._store.append(
            str(sess.id),
            SESSION_START,
            {
                "mode": sess.mode,
                "project_id": str(sess.project_id),
                "parent_id": str(sess.parent_id) if sess.parent_id else None,
            },
        )
        return self._to_session_out(sess, step_count=0, total_tokens=0)

    async def get_owned_session(
        self, db: AsyncSession, user_id: uuid.UUID, session_id: uuid.UUID
    ) -> Session:
        sess = await db.get(Session, session_id)
        if sess is None or sess.user_id != user_id:
            raise NotFoundError("Session not found")
        return sess

    @staticmethod
    def _to_session_out(
        sess: Session, *, step_count: int, total_tokens: int
    ) -> SessionOut:
        return SessionOut(
            id=sess.id,
            project_id=sess.project_id,
            user_id=sess.user_id,
            parent_id=sess.parent_id,
            forked_from_id=sess.forked_from_id,
            forked_at_seq=sess.forked_at_seq,
            title=sess.title,
            mode=sess.mode,
            status=sess.status,
            preset_id=sess.preset_id,
            agent_role=sess.agent_role,
            step_count=step_count,
            total_tokens=total_tokens,
            model_overrides_json=dict(sess.model_overrides_json or {}),
            created_at=sess.created_at,
            updated_at=sess.updated_at,
        )

    async def list_sessions(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        *,
        project_id: uuid.UUID | None = None,
        q: str | None = None,
    ) -> list[SessionOut]:
        """Return complete session lineage (including parent_id children & forks) with metrics."""
        stmt = select(Session).where(Session.user_id == user_id)
        if project_id is not None:
            stmt = stmt.where(Session.project_id == project_id)
        stmt = stmt.order_by(Session.updated_at.desc())
        sessions = list((await db.execute(stmt)).scalars().all())
        if not sessions:
            return []

        session_ids = [s.id for s in sessions]
        ev_rows = (
            await db.execute(
                select(
                    SessionEventRecord.session_id,
                    SessionEventRecord.type,
                    SessionEventRecord.data,
                ).where(
                    SessionEventRecord.session_id.in_(session_ids),
                    SessionEventRecord.type.in_((STEP_START, LLM_USAGE, USER_MESSAGE)),
                )
            )
        ).all()

        step_counts: dict[uuid.UUID, int] = defaultdict(int)
        token_totals: dict[uuid.UUID, int] = defaultdict(int)
        user_texts: dict[uuid.UUID, list[str]] = defaultdict(list)

        for sid, ev_type, data in ev_rows:
            payload = data or {}
            if ev_type == STEP_START:
                step_counts[sid] += 1
            elif ev_type == LLM_USAGE:
                total = int(
                    payload.get("total_tokens")
                    or (
                        int(payload.get("prompt_tokens") or 0)
                        + int(payload.get("completion_tokens") or 0)
                    )
                )
                token_totals[sid] += total
            elif ev_type == USER_MESSAGE and q:
                user_texts[sid].append(str(payload.get("content") or ""))

        query_lower = (q or "").strip().lower()
        results: list[SessionOut] = []
        for sess in sessions:
            if query_lower:
                title_hit = query_lower in sess.title.lower()
                msg_hit = any(query_lower in txt.lower() for txt in user_texts.get(sess.id, []))
                if not (title_hit or msg_hit):
                    continue
            results.append(
                self._to_session_out(
                    sess,
                    step_count=step_counts[sess.id],
                    total_tokens=token_totals[sess.id],
                )
            )
        return results

    async def reconcile_status(
        self,
        db: AsyncSession,
        sess: Session,
        *,
        turn_manager: TurnManager,
        coordinator: CoordinationBackend,
    ) -> Session:
        """Self-heal stale ``running`` sessions when no active worker holds the lock."""
        if sess.status != "running":
            return sess
        sid_str = str(sess.id)
        if turn_manager.is_running_locally(sid_str):
            return sess
        owner = await coordinator.get_turn_owner(sid_str)
        if owner is not None:
            return sess

        log = await self._store.read(sid_str)
        healed = _derive_reconciled_status(log)
        sess.status = healed
        sess.updated_at = _utcnow()
        await db.commit()
        await db.refresh(sess)
        return sess

    async def get_session_detail(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        turn_manager: TurnManager,
        coordinator: CoordinationBackend,
    ) -> SessionDetailOut:
        sess = await self.get_owned_session(db, user_id, session_id)
        sess = await self.reconcile_status(
            db, sess, turn_manager=turn_manager, coordinator=coordinator
        )

        # Aggregate usage across this session plus any direct child subagent sessions.
        child_ids = list(
            (
                await db.execute(
                    select(Session.id).where(
                        Session.parent_id == sess.id, Session.user_id == user_id
                    )
                )
            )
            .scalars()
            .all()
        )
        all_ids = [sess.id, *child_ids]

        rows = (
            await db.execute(
                select(
                    SessionEventRecord.session_id,
                    SessionEventRecord.seq,
                    SessionEventRecord.type,
                    SessionEventRecord.data,
                ).where(SessionEventRecord.session_id.in_(all_ids))
            )
        ).all()

        prompt_t = completion_t = cached_t = total_t = step_c = own_steps = own_tokens = 0
        cost_usd = 0.0
        latest_seq = -1

        for sid, seq, ev_type, data in rows:
            if sid == sess.id and seq > latest_seq:
                latest_seq = seq
            payload = data or {}
            if ev_type == STEP_START:
                step_c += 1
                if sid == sess.id:
                    own_steps += 1
            elif ev_type == LLM_USAGE:
                pt = int(payload.get("prompt_tokens") or 0)
                ct = int(payload.get("completion_tokens") or 0)
                ca = int(payload.get("cached_tokens") or 0)
                tt = int(payload.get("total_tokens") or (pt + ct))
                prompt_t += pt
                completion_t += ct
                cached_t += ca
                total_t += tt
                cost_usd += float(payload.get("cost_usd") or 0.0)
                if sid == sess.id:
                    own_tokens += tt

        goal_progress: GoalProgressOut | None = None
        if sess.mode == "goal":
            raw_contract = (sess.model_overrides_json or {}).get("goal_contract")
            contract = (
                GoalContract.from_dict(raw_contract)
                if isinstance(raw_contract, dict)
                else GoalContract(objective=sess.title)
            )
            own_log = await self._store.read(str(sess.id))
            gp = compute_goal_progress(own_log, contract)
            goal_progress = GoalProgressOut(**gp.to_dict())

        return SessionDetailOut(
            **self._to_session_out(sess, step_count=own_steps, total_tokens=own_tokens).model_dump(),
            usage=SessionUsageSummary(
                prompt_tokens=prompt_t,
                completion_tokens=completion_t,
                cached_tokens=cached_t,
                total_tokens=total_t,
                cost_usd=round(cost_usd, 8),
                step_count=step_c,
                child_session_count=len(child_ids),
            ),
            latest_seq=latest_seq,
            goal_progress=goal_progress,
        )

    async def delete_session(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        turn_manager: TurnManager,
    ) -> None:
        sess = await self.get_owned_session(db, user_id, session_id)
        if turn_manager.is_running_locally(str(sess.id)):
            await turn_manager.request_interrupt(str(sess.id))
        await db.delete(sess)
        await db.commit()

    async def fork_session(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        at_seq: int,
    ) -> SessionOut:
        source = await self.get_owned_session(db, user_id, session_id)
        log = await self._store.read(str(source.id))
        active = _filter_rolled_back(log)

        target_ev = next((ev for ev in active if ev.seq == at_seq), None)
        if target_ev is None or target_ev.type != ASSISTANT_MESSAGE:
            raise ValidationError(
                f"Fork sequence {at_seq} must reference an active assistant/message event"
            )

        forked = Session(
            project_id=source.project_id,
            user_id=user_id,
            parent_id=source.parent_id,
            forked_from_id=source.id,
            forked_at_seq=at_seq,
            title=f"{source.title} (Fork #{at_seq})",
            mode=source.mode,
            status="idle",
            preset_id=source.preset_id,
            agent_role=source.agent_role,
            model_overrides_json=dict(source.model_overrides_json or {}),
        )
        db.add(forked)
        await db.flush()

        # Copy immutable history up to at_seq, then append session/forked boundary event.
        copied_events = [ev for ev in log if ev.seq <= at_seq]
        records = [
            SessionEventRecord(
                session_id=forked.id,
                seq=idx,
                type=ev.type,
                time_ms=ev.time_ms,
                data=dict(ev.data),
            )
            for idx, ev in enumerate(copied_events)
        ]
        records.append(
            SessionEventRecord(
                session_id=forked.id,
                seq=len(copied_events),
                type=SESSION_FORKED,
                time_ms=now_ms(),
                data={"from_session_id": str(source.id), "at_seq": at_seq},
            )
        )
        db.add_all(records)
        await db.commit()
        await db.refresh(forked)

        step_count = sum(1 for ev in copied_events if ev.type == STEP_START)
        total_tokens = sum(
            int(ev.data.get("total_tokens") or 0)
            for ev in copied_events
            if ev.type == LLM_USAGE
        )
        return self._to_session_out(forked, step_count=step_count, total_tokens=total_tokens)

    async def rollback_last_turn(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        turn_manager: TurnManager,
    ) -> RollbackResponse:
        sess = await self.get_owned_session(db, user_id, session_id)
        if sess.status == "running" or turn_manager.is_running_locally(str(sess.id)):
            raise ConflictError("Cannot rollback while a turn is actively running; interrupt it first")

        log = await self._store.read(str(sess.id))
        active = _filter_rolled_back(log)

        # Prefer rolling back the latest non-synthetic user message; fallback to latest user message.
        user_events = [ev for ev in active if ev.type == USER_MESSAGE]
        if not user_events:
            raise ValidationError("No active user message available to rollback")
        non_synthetic = [ev for ev in user_events if not ev.data.get("is_synthetic")]
        target = non_synthetic[-1] if non_synthetic else user_events[-1]

        reverted_to_seq = target.seq - 1
        await self._store.append(
            str(sess.id),
            TURN_ROLLED_BACK,
            {"target_user_seq": target.seq, "reverted_to_seq": reverted_to_seq},
        )
        sess.status = "idle"
        sess.updated_at = _utcnow()
        await db.commit()

        return RollbackResponse(
            session_id=sess.id,
            rolled_back_user_seq=target.seq,
            reverted_to_seq=reverted_to_seq,
            restored_user_text=str(target.data.get("content") or ""),
        )

    async def compact_session(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        keep_hint: str = "",
        api_key_id: uuid.UUID | None = None,
        turn_manager: TurnManager,
    ) -> CompactResponse:
        sess = await self.get_owned_session(db, user_id, session_id)
        if sess.status == "running" or turn_manager.is_running_locally(str(sess.id)):
            raise ConflictError("Cannot compact while a turn is actively running")

        model_override = (sess.model_overrides_json or {}).get("model")
        adapter = await turn_manager.build_model_adapter(
            db,
            user_id,
            api_key_id=api_key_id,
            model_override=str(model_override) if model_override else None,
        )
        ctx = RuntimeContext(
            session_id=str(sess.id),
            project_id=str(sess.project_id),
            workspace_root=turn_manager.workspace_dir(sess.project_id),
            store=self._store,
            model=adapter,
            tools=build_default_registry(),
            system_prompt=load_default_system_prompt(),
            execution_mode=sess.mode,
            runtime_mode=RuntimeMode.LIVE,
        )
        res = await run_compaction(ctx, keep_hint=keep_hint, force=True)
        sess.updated_at = _utcnow()
        await db.commit()
        return CompactResponse(
            session_id=sess.id,
            compacted=res.compacted,
            tier=res.tier,
            covers_to_seq=res.covers_to_seq,
            pruned_count=len(res.pruned_calls),
            estimated_saved_tokens=res.estimated_saved_tokens,
            summary=res.summary,
        )

    async def get_events_page(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        before: int | None = None,
        after: int | None = None,
        limit: int = 50,
        conversation_only: bool = False,
    ) -> EventPageResponse:
        await self.get_owned_session(db, user_id, session_id)
        events, has_more, total_count = await self._store.read_page(
            session_id,
            before=before,
            after=after,
            limit=limit,
            conversation_only=conversation_only,
        )
        next_before = events[0].seq if (events and has_more and after is None) else None
        next_after = events[-1].seq if (events and has_more and after is not None) else None
        return EventPageResponse(
            session_id=session_id,
            events=[
                SessionEventOut(seq=e.seq, type=e.type, time_ms=e.time_ms, data=e.data)
                for e in events
            ],
            has_more=has_more,
            next_before=next_before,
            next_after=next_after,
            total_count=total_count,
        )

    async def get_prompt_view(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
    ) -> StructuredPromptViewOut:
        sess = await self.get_owned_session(db, user_id, session_id)
        log = await self._store.read(str(sess.id))
        registry = build_default_registry()
        view = build_structured_prompt_view(log, tools_schema=registry.schemas())

        model_id = str((sess.model_overrides_json or {}).get("model") or self._default_model)
        profile = match_model_profile(model_id)
        return StructuredPromptViewOut(
            session_id=sess.id,
            messages=view["messages"],
            blocks=[PromptBlockOut(**b) for b in view["blocks"]],
            total_estimated_tokens=view["total_estimated_tokens"],
            cached_prefix_tokens=view["cached_prefix_tokens"],
            context_window=profile.context_window,
        )
