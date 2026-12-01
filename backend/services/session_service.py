"""Session lifecycle, project-session tree, pin/unread states, duplicate, status, and turn trace."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from collections import defaultdict
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, cast, get_args

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ConflictError, NotFoundError, ValidationError
from backend.core.redis import CoordinationBackend
from backend.models import Project, Session, SessionEventRecord, User
from backend.reverie_runtime.context import RuntimeContext, RuntimeMode
from backend.reverie_runtime.events import (
    AGENT_ERROR,
    ASSISTANT_MESSAGE,
    LLM_USAGE,
    SESSION_FORKED,
    SESSION_START,
    STEP_START,
    TURN_END,
    TURN_START,
    USER_MESSAGE,
    SessionEvent,
    now_ms,
)
from backend.reverie_runtime.llm.profiles import (
    DEFAULT_AUTO_COMPACT_THRESHOLD,
    ModelProfile,
    match_model_profile,
)
from backend.reverie_runtime.loop.modes import GoalContract, compute_goal_progress, mode_epoch_events
from backend.reverie_runtime.loop.runner import load_default_system_prompt
from backend.reverie_runtime.session.compaction import compact_session as run_compaction
from backend.reverie_runtime.session.compaction import latest_main_usage
from backend.reverie_runtime.session.projection import (
    _filter_rolled_back,
    build_structured_prompt_view,
    build_turn_trace,
    list_session_turns,
    unique_usage,
)
from backend.reverie_runtime.tools import build_default_registry
from backend.reverie_runtime.tools.approval import (
    ApprovalMode,
    DEFAULT_APPROVAL_MODE,
    legacy_approval_mode,
)
from backend.schemas.auth import QuotaOut
from backend.schemas.sessions import (
    CompactResponse,
    ContextTelemetryOut,
    EventPageResponse,
    GoalProgressOut,
    ProjectTreeResponse,
    ProjectWithSessionsOut,
    PromptBlockOut,
    SessionCreate,
    SessionDetailOut,
    SessionEventOut,
    SessionOut,
    SessionStatusOut,
    SessionTaskState,
    SessionUpdate,
    SessionUsageSummary,
    StructuredPromptViewOut,
    TurnSummaryOut,
    TurnTraceBlockOut,
    TurnTraceOut,
)
from backend.services.interactions import WAITING_STATUSES, find_pending_interaction
from backend.services.pg_event_store import PgEventStore
from backend.services.project_service import ProjectService
from backend.services.quota_service import PLATFORM_PROVIDER_ID, QuotaService

if TYPE_CHECKING:
    from backend.services.turn_manager import TurnManager

_DISALLOWED_USER_OVERRIDES = frozenset(
    {"temperature", "max_tokens", "max_completion_tokens", "max_output_tokens"}
)
_APPROVAL_MODES = get_args(ApprovalMode)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def sanitize_model_overrides(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Strip routine temperature/max_tokens overrides while preserving model/provider/effort."""
    if not raw:
        return {}
    return {k: v for k, v in raw.items() if k not in _DISALLOWED_USER_OVERRIDES and v is not None}


def _compute_task_state(sess: Session) -> SessionTaskState:
    if sess.status == "running" or sess.status in WAITING_STATUSES:
        return "running"
    if sess.has_unread:
        return "unread"
    return "idle"


def resolve_approval_mode(
    override: str | None, session_mode: str | None,
    project_settings: dict[str, Any], user_prefs: dict[str, Any],
) -> ApprovalMode:
    defaults = {**user_prefs, **project_settings}
    for mode in (override, session_mode, defaults.get("approval_mode")):
        if mode in _APPROVAL_MODES:
            return cast(ApprovalMode, mode)
    return legacy_approval_mode(
        bool(defaults.get("auto_approve_writes", True)), bool(defaults.get("auto_approve_exec", False))
    )


def _total_tokens(data: dict[str, Any]) -> int:
    return int(data.get("total_tokens") or (
        int(data.get("prompt_tokens") or 0) + int(data.get("completion_tokens") or 0)
    ))


def _sum_usage_tokens(log: Iterable[SessionEvent]) -> int:
    seen: set[str] = set()
    return sum(_total_tokens(ev.data) for ev in log if ev.type == LLM_USAGE and unique_usage(ev.data, seen))


def _derive_reconciled_status(log: list[SessionEvent]) -> str:
    """Infer true session status from the immutable event log after a lost worker."""
    active = _filter_rolled_back(log)
    if not active:
        return "idle"

    for ev in reversed(active):
        if ev.type == TURN_END:
            return (
                "error" if ev.data.get("outcome") == "failed" or ev.data.get("stop_reason") == "error"
                else "idle"
            )
        if ev.type == AGENT_ERROR:
            return "error"
        if ev.type == TURN_START:
            break
    return "idle"


class SessionService:
    """Session CRUD, project-session tree, pin/read/duplicate, status telemetry, and turn trace."""

    def __init__(self, event_store: PgEventStore, default_model: str = "deepseek-chat") -> None:
        self._store = event_store
        self._default_model = default_model

    async def create_session(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        payload: SessionCreate,
        *,
        project_service: ProjectService | None = None,
    ) -> SessionOut:
        if payload.project_id is None:
            if project_service is None:
                raise ValidationError("project_id is required")
            project = await project_service.ensure_default_project(db, user_id)
        else:
            project = await db.get(Project, payload.project_id)
            if project is None or project.owner_id != user_id:
                raise NotFoundError("Project not found")

        overrides = sanitize_model_overrides(payload.model_overrides_json)
        if payload.provider_id:
            overrides["provider_id"] = payload.provider_id.strip()
        if payload.model_id:
            overrides["model"] = payload.model_id.strip()
            overrides["model_id"] = payload.model_id.strip()
        if payload.thinking_effort:
            overrides["thinking_effort"] = payload.thinking_effort
        user = await db.get(User, user_id)

        sess = Session(
            project_id=project.id,
            user_id=user_id,
            title=payload.title.strip(),
            mode=payload.mode,
            approval_mode=resolve_approval_mode(
                payload.approval_mode, None, project.settings_json or {},
                (user.preferences_json or {}) if user else {},
            ),
            status="idle",
            is_pinned=False,
            has_unread=False,
            preset_id=payload.preset_id,
            agent_role=payload.agent_role,
            model_overrides_json=overrides,
        )
        db.add(sess)
        await db.commit()
        await db.refresh(sess)

        session_out = self._to_session_out(sess, step_count=0, total_tokens=0)
        await self._store.append(
            str(sess.id),
            SESSION_START,
            {
                "mode": sess.mode,
                "project_id": str(sess.project_id),
                "parent_id": str(sess.parent_id) if sess.parent_id else None,
                "title": sess.title,
                "session": session_out.model_dump(mode="json"),
            },
        )
        return session_out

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
        ov = dict(sess.model_overrides_json or {})
        provider_id = ov.get("provider_id")
        model_id = ov.get("model_id") or ov.get("model")
        effort = ov.get("thinking_effort")
        if effort not in ("off", "low", "medium", "high"):
            effort = None
        return SessionOut(
            id=sess.id,
            project_id=sess.project_id,
            user_id=sess.user_id,
            parent_id=sess.parent_id,
            forked_from_id=sess.forked_from_id,
            forked_at_seq=sess.forked_at_seq,
            title=sess.title,
            mode=sess.mode,
            approval_mode=resolve_approval_mode(None, sess.approval_mode, {}, {}),
            status=sess.status,
            task_state=_compute_task_state(sess),
            is_pinned=bool(sess.is_pinned),
            has_unread=bool(sess.has_unread),
            preset_id=sess.preset_id,
            agent_role=sess.agent_role,
            provider_id=str(provider_id) if provider_id else None,
            model_id=str(model_id) if model_id else None,
            thinking_effort=effort,
            step_count=step_count,
            total_tokens=total_tokens,
            model_overrides_json=ov,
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
        """Return sessions ordered by pinned first, then most recently updated."""
        stmt = select(Session).where(Session.user_id == user_id)
        if project_id is not None:
            stmt = stmt.where(Session.project_id == project_id)
        stmt = stmt.order_by(Session.is_pinned.desc(), Session.updated_at.desc())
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

        seen_usage: dict[uuid.UUID, set[str]] = defaultdict(set)
        for sid, ev_type, data in ev_rows:
            payload = data or {}
            if ev_type == STEP_START:
                step_counts[sid] += 1
            elif ev_type == LLM_USAGE and unique_usage(payload, seen_usage[sid]):
                token_totals[sid] += _total_tokens(payload)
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

    async def list_project_tree(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        *,
        project_service: ProjectService,
    ) -> ProjectTreeResponse:
        """Return all user projects with their pinned-sorted child sessions in one payload."""
        projects = await project_service.list_projects(db, user_id)
        sessions = await self.list_sessions(db, user_id)
        by_project: dict[uuid.UUID, list[SessionOut]] = defaultdict(list)
        for s in sessions:
            by_project[s.project_id].append(s)

        nodes = [
            ProjectWithSessionsOut(
                id=p.id,
                owner_id=p.owner_id,
                name=p.name,
                description=p.description,
                is_default=bool(p.is_default),
                rag_enabled=bool(p.rag_enabled),
                default_mode=p.default_mode,
                settings_json=dict(p.settings_json or {}),
                created_at=p.created_at,
                updated_at=p.updated_at,
                sessions=by_project.get(p.id, []),
            )
            for p in projects
        ]
        return ProjectTreeResponse(projects=nodes)

    async def update_session(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        payload: SessionUpdate,
    ) -> SessionOut:
        sess = await self.get_owned_session(db, user_id, session_id)
        if payload.title is not None:
            sess.title = payload.title.strip()
        if payload.is_pinned is not None:
            sess.is_pinned = payload.is_pinned
        if payload.has_unread is not None:
            sess.has_unread = payload.has_unread
        if payload.mode is not None:
            sess.mode = payload.mode
        if payload.approval_mode is not None:
            sess.approval_mode = payload.approval_mode
        if payload.preset_id is not None:
            sess.preset_id = payload.preset_id

        ov = sanitize_model_overrides(dict(sess.model_overrides_json or {}))
        changed_ov = False
        if payload.provider_id is not None:
            ov["provider_id"] = payload.provider_id.strip()
            changed_ov = True
        if payload.model_id is not None:
            ov["model"] = payload.model_id.strip()
            ov["model_id"] = payload.model_id.strip()
            changed_ov = True
        if payload.thinking_effort is not None:
            ov["thinking_effort"] = payload.thinking_effort
            changed_ov = True
        if changed_ov:
            sess.model_overrides_json = ov

        # Avoid bumping updated_at when only toggling read state or pin so recency stays accurate.
        if payload.title is not None or payload.mode is not None or changed_ov:
            sess.updated_at = _utcnow()

        await db.commit()
        await db.refresh(sess)
        log = await self._store.read(str(sess.id))
        steps = sum(1 for e in log if e.type == STEP_START)
        tokens = _sum_usage_tokens(log)
        return self._to_session_out(sess, step_count=steps, total_tokens=tokens)

    async def mark_read(
        self, db: AsyncSession, user_id: uuid.UUID, session_id: uuid.UUID
    ) -> SessionOut:
        return await self.update_session(
            db, user_id, session_id, SessionUpdate(has_unread=False)
        )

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

        sess = await self._store.lock_session(db, sess.id)
        if sess.status != "running" or await coordinator.get_turn_owner(sid_str) is not None:
            await db.commit()
            return sess
        log = await self._store.read_in_tx(db, sid_str)
        pending = find_pending_interaction(sid_str, log, active_turn_id=sess.active_turn_id)
        healed = (
            "awaiting_input" if pending.info.kind == "question" else "awaiting_approval"
        ) if pending else _derive_reconciled_status(log)
        if pending is None:
            sess.active_turn_id = None
        sess.status = healed
        sess.updated_at = _utcnow()
        await db.commit()
        await db.refresh(sess)
        return sess

    async def _collect_session_metrics(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        sess: Session,
    ) -> tuple[SessionUsageSummary, int, int, int, int]:
        tree = select(Session.id).where(Session.id == sess.id).cte(recursive=True)
        tree = tree.union(
            select(Session.id).join(tree, Session.parent_id == tree.c.id).where(Session.user_id == user_id)
        )
        all_ids = list((await db.execute(select(tree.c.id))).scalars())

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

        seen_tree: set[str] = set()
        seen_own: set[str] = set()
        for sid, seq, ev_type, data in rows:
            if sid == sess.id and seq > latest_seq:
                latest_seq = seq
            payload = data or {}
            if ev_type == STEP_START:
                step_c += 1
                if sid == sess.id:
                    own_steps += 1
            elif ev_type == LLM_USAGE:
                tt = _total_tokens(payload)
                if sid == sess.id and unique_usage(payload, seen_own):
                    own_tokens += tt
                if not unique_usage(payload, seen_tree):
                    continue
                pt = int(payload.get("prompt_tokens") or 0)
                ct = int(payload.get("completion_tokens") or 0)
                ca = int(payload.get("cached_tokens") or 0)
                prompt_t += pt
                completion_t += ct
                cached_t += ca
                total_t += tt
                cost_usd += float(payload.get("cost_usd") or 0.0)

        cache_rate = round(cached_t / prompt_t, 4) if prompt_t > 0 else 0.0
        usage = SessionUsageSummary(
            prompt_tokens=prompt_t,
            completion_tokens=completion_t,
            cached_tokens=cached_t,
            total_tokens=total_t,
            cache_hit_rate=cache_rate,
            cost_usd=round(cost_usd, 8),
            step_count=step_c,
            child_session_count=len(all_ids) - 1,
        )
        return usage, own_steps, own_tokens, latest_seq, cached_t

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
        usage, own_steps, own_tokens, latest_seq, _ = await self._collect_session_metrics(
            db, user_id, sess
        )

        goal_progress: GoalProgressOut | None = None
        if sess.mode == "goal":
            raw_contract = (sess.model_overrides_json or {}).get("goal_contract")
            contract = (
                GoalContract.from_dict(raw_contract)
                if isinstance(raw_contract, dict)
                else GoalContract(objective=sess.title)
            )
            own_log = await self._store.read(str(sess.id))
            epoch = mode_epoch_events(own_log)
            if epoch and isinstance(epoch[0].data.get("goal_contract"), dict):
                contract = GoalContract.from_dict(epoch[0].data["goal_contract"])
            if epoch and (epoch[0].data.get("to_mode") or epoch[0].data.get("mode")) == "goal":
                gp = compute_goal_progress(epoch, contract, epoch[0].data.get("mode_epoch_id"))
            else:
                gp = compute_goal_progress([], contract)
            goal_progress = GoalProgressOut(**gp.to_dict())

        return SessionDetailOut(
            **self._to_session_out(sess, step_count=own_steps, total_tokens=own_tokens).model_dump(),
            usage=usage,
            latest_seq=latest_seq,
            goal_progress=goal_progress,
        )

    async def _session_model_profile(
        self, db: AsyncSession, sess: Session, quota_service: QuotaService
    ) -> tuple[str, str, ModelProfile]:
        overrides = sess.model_overrides_json or {}
        provider_id = str(overrides.get("provider_id") or "").strip()
        model_id = str(overrides.get("model_id") or overrides.get("model") or "").strip()
        preferences = None
        if not provider_id:
            user = await db.get(User, sess.user_id)
            preferences = user.preferences_json if user is not None else None
        try:
            return await quota_service.resolve_model_profile(
                db,
                sess.user_id,
                provider_id=provider_id,
                model_id=model_id,
                user_preferences=preferences,
            )
        except (NotFoundError, ValidationError):
            # Status remains readable for historical sessions whose provider was removed.
            model_id = model_id or self._default_model
            return provider_id or PLATFORM_PROVIDER_ID, model_id, match_model_profile(model_id)

    async def get_session_status(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        turn_manager: TurnManager,
        coordinator: CoordinationBackend,
        quota_service: QuotaService,
    ) -> SessionStatusOut:
        """Real-time context occupancy, cache hit rate, session spend, and quota for status popover."""
        sess = await self.get_owned_session(db, user_id, session_id)
        sess = await self.reconcile_status(
            db, sess, turn_manager=turn_manager, coordinator=coordinator
        )
        usage, _, _, _, _ = await self._collect_session_metrics(db, user_id, sess)
        log = await self._store.read(str(sess.id))
        view = build_structured_prompt_view(log)

        provider_id, model_id, profile = await self._session_model_profile(db, sess, quota_service)
        effort = (sess.model_overrides_json or {}).get("thinking_effort")
        if effort not in ("off", "low", "medium", "high"):
            effort = None

        anchor = latest_main_usage(_filter_rolled_back(log))
        latest_prompt = int(anchor.data["prompt_tokens"]) if anchor else 0
        latest_cached = int(anchor.data.get("cached_tokens") or 0) if anchor else 0

        used_tokens = latest_prompt if latest_prompt > 0 else int(view["total_estimated_tokens"])
        limit_tokens = profile.context_window
        usage_ratio = round(min(1.0, used_tokens / limit_tokens), 4) if limit_tokens > 0 else 0.0
        ctx_cache_rate = (
            round(latest_cached / latest_prompt, 4)
            if latest_prompt > 0
            else usage.cache_hit_rate
        )

        q = await quota_service.get_quota(db, user_id)
        q_limit = float(q.quota_usd_limit)
        q_used = float(q.quota_usd_used)
        pending = find_pending_interaction(str(sess.id), log, active_turn_id=sess.active_turn_id)
        active_mode = None
        if sess.active_turn_id:
            active_mode = next((
                event.data.get("approval_mode") for event in reversed(log)
                if event.type == TURN_START and event.data.get("turn_id") == sess.active_turn_id
            ), None)
        return SessionStatusOut(
            session_id=sess.id,
            mode=sess.mode,
            approval_mode=resolve_approval_mode(active_mode, sess.approval_mode, {}, {}),
            status=sess.status,
            pending_interaction=pending.info if pending and sess.status in WAITING_STATUSES else None,
            task_state=_compute_task_state(sess),
            provider_id=provider_id,
            model_id=model_id,
            thinking_effort=effort,
            context_window=limit_tokens,
            auto_compact_soft_tokens=(
                profile.auto_compact_soft_tokens or int(limit_tokens * DEFAULT_AUTO_COMPACT_THRESHOLD)
            ),
            context=ContextTelemetryOut(
                used_tokens=used_tokens,
                limit_tokens=limit_tokens,
                usage_ratio=usage_ratio,
                cached_tokens=latest_cached,
                cache_hit_rate=ctx_cache_rate,
                prefix_cached_tokens=int(view["cached_prefix_tokens"]),
            ),
            session_usage=usage,
            quota=QuotaOut(
                quota_usd_limit=q_limit,
                quota_usd_used=q_used,
                quota_usd_remaining=max(0.0, round(q_limit - q_used, 6)),
                updated_at=q.updated_at,
            ),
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

        return await self._clone_events_into_new_session(
            db,
            user_id=user_id,
            source=source,
            copied_events=[ev for ev in log if ev.seq <= at_seq],
            at_seq=at_seq,
            title=f"{source.title} (Fork #{at_seq})",
            kind="fork",
        )

    async def duplicate_session(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        title: str | None = None,
    ) -> SessionOut:
        """Duplicate a session within the same project preserving full context & runtime state."""
        source = await self.get_owned_session(db, user_id, session_id)
        log = await self._store.read(str(source.id))
        last_seq = log[-1].seq if log else -1
        new_title = (title or f"{source.title} (副本)").strip()
        return await self._clone_events_into_new_session(
            db,
            user_id=user_id,
            source=source,
            copied_events=list(log),
            at_seq=last_seq if last_seq >= 0 else None,
            title=new_title,
            kind="duplicate",
        )

    async def _clone_events_into_new_session(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        source: Session,
        copied_events: list[SessionEvent],
        at_seq: int | None,
        title: str,
        kind: str,
    ) -> SessionOut:
        cloned = Session(
            project_id=source.project_id,
            user_id=user_id,
            parent_id=source.parent_id,
            forked_from_id=source.id,
            forked_at_seq=at_seq,
            title=title,
            mode=source.mode,
            approval_mode=source.approval_mode or DEFAULT_APPROVAL_MODE,
            status="idle",
            is_pinned=False,
            has_unread=False,
            preset_id=source.preset_id,
            agent_role=source.agent_role,
            model_overrides_json=dict(source.model_overrides_json or {}),
        )
        db.add(cloned)
        await db.flush()

        records = [
            SessionEventRecord(
                session_id=cloned.id,
                seq=ev.seq,
                type=ev.type,
                time_ms=ev.time_ms,
                data=dict(ev.data),
            )
            for ev in copied_events
        ]
        records.append(
            SessionEventRecord(
                session_id=cloned.id,
                seq=copied_events[-1].seq + 1 if copied_events else 0,
                type=SESSION_FORKED,
                time_ms=now_ms(),
                data={"from_session_id": str(source.id), "at_seq": at_seq, "kind": kind},
            )
        )
        db.add_all(records)
        await db.commit()
        await db.refresh(cloned)

        step_count = sum(1 for ev in copied_events if ev.type == STEP_START)
        total_tokens = _sum_usage_tokens(copied_events)
        return self._to_session_out(cloned, step_count=step_count, total_tokens=total_tokens)

    async def compact_session(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        keep_hint: str = "",
        provider_id: str | None = None,
        model_id: str | None = None,
        api_key_id: uuid.UUID | None = None,
        turn_manager: TurnManager,
    ) -> CompactResponse:
        sess = await self.get_owned_session(db, user_id, session_id)
        if sess.status == "running" or turn_manager.is_running_locally(str(sess.id)):
            raise ConflictError("Cannot compact while a turn is actively running")

        ov = sess.model_overrides_json or {}
        eff_provider = provider_id or ov.get("provider_id")
        eff_model = model_id or ov.get("model_id") or ov.get("model")
        adapter, creds = await turn_manager.build_model_adapter(
            db,
            user_id,
            provider_id=str(eff_provider) if eff_provider else None,
            model_id=str(eff_model) if eff_model else None,
            api_key_id=api_key_id,
        )
        ctx = RuntimeContext(
            session_id=str(sess.id),
            project_id=str(sess.project_id),
            workspace_root=turn_manager.workspace_dir(sess.project_id),
            store=turn_manager.metered_store(user_id, creds),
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
        conversation_only: bool = True,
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

    async def list_turns(
        self, db: AsyncSession, user_id: uuid.UUID, session_id: uuid.UUID
    ) -> list[TurnSummaryOut]:
        sess = await self.get_owned_session(db, user_id, session_id)
        log = await self._store.read(str(sess.id))
        return [TurnSummaryOut(**t) for t in list_session_turns(log)]

    async def get_turn_trace(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        turn_index: int,
    ) -> TurnTraceOut:
        sess = await self.get_owned_session(db, user_id, session_id)
        log = await self._store.read(str(sess.id))
        trace = build_turn_trace(log, turn_index)
        if trace is None:
            raise NotFoundError(f"Turn {turn_index} not found in session")
        return TurnTraceOut(
            session_id=sess.id,
            turn_index=trace["turn_index"],
            user_seq=trace["user_seq"],
            model_id=trace["model_id"],
            prompt_tokens=trace["prompt_tokens"],
            completion_tokens=trace["completion_tokens"],
            cached_tokens=trace["cached_tokens"],
            total_tokens=trace["total_tokens"],
            cache_hit_rate=trace["cache_hit_rate"],
            cost_usd=trace["cost_usd"],
            blocks=[TurnTraceBlockOut(**b) for b in trace["blocks"]],
            schema_status=trace["schema_status"],
            effective_tools=trace["effective_tools"],
        )

    async def get_prompt_view(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        quota_service: QuotaService,
    ) -> StructuredPromptViewOut:
        sess = await self.get_owned_session(db, user_id, session_id)
        log = await self._store.read(str(sess.id))
        view = build_structured_prompt_view(log)

        _, _, profile = await self._session_model_profile(db, sess, quota_service)
        return StructuredPromptViewOut(
            session_id=sess.id,
            messages=view["messages"],
            blocks=[PromptBlockOut(**b) for b in view["blocks"]],
            total_estimated_tokens=view["total_estimated_tokens"],
            cached_prefix_tokens=view["cached_prefix_tokens"],
            context_window=view["context_window"] or profile.context_window,
            schema_status=view["schema_status"],
            effective_tools=view["effective_tools"],
        )
