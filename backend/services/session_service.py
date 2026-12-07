"""Session lifecycle, project-session tree, pin/unread states, duplicate, status, and turn trace."""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Awaitable, Callable, Iterable
from collections import defaultdict
from datetime import datetime, timezone
from functools import partial
from html import unescape
from typing import TYPE_CHECKING, Any, cast, get_args

from pydantic import ValidationError as SchemaValidationError
from sqlalchemy import BigInteger, Float, case, cast as sql_cast, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.core.errors import ConflictError, NotFoundError, QuotaError, ValidationError
from backend.core.redis import CoordinationBackend
from backend.models import MessageFeedback, Project, Session, SessionEventRecord, User
from backend.reverie_runtime.context import RuntimeContext, RuntimeMode
from backend.reverie_runtime.context_engine.managed import ManagedContext, hydrate
from backend.reverie_runtime.context_engine.skills import project_skill_versions
from backend.reverie_runtime.events import (
    AGENT_ERROR,
    AGENT_INTERRUPT,
    ASSISTANT_CHUNK,
    INTERACTION_QUESTION,
    INTERACTION_RESOLVED,
    MODE_CHANGED,
    TOOL_APPROVAL,
    TOOL_CALL,
    TOOL_RESULT,
    ASSISTANT_MESSAGE,
    LLM_USAGE,
    SESSION_FORKED,
    SESSION_START,
    STEP_START,
    SUBAGENT_START,
    TURN_END,
    TURN_START,
    TURN_ROLLED_BACK,
    USER_MESSAGE,
    SessionEvent,
    now_ms,
)
from backend.reverie_runtime.llm.profiles import (
    DEFAULT_AUTO_COMPACT_THRESHOLD,
    ModelProfile,
    match_model_profile,
)
from backend.reverie_runtime.llm.types import LLMQuotaExceeded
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
    legacy_approval_mode,
)
from backend.schemas.auth import QuotaOut
from backend.schemas.feedback import FeedbackCreate, FeedbackReceipt, RedactedFeedback, RedactedFeedbackPage
from backend.schemas.sessions import (
    CompactResponse,
    ContextTelemetryOut,
    EventPageResponse,
    GoalProgressOut,
    ProjectTreeResponse,
    ProjectWithSessionsOut,
    RollbackResponse,
    PromptBlockOut,
    SessionCreate,
    SessionDetailOut,
    SessionEventOut,
    SessionOut,
    SessionSearchHit,
    SessionStatusOut,
    SessionTaskState,
    SessionUpdate,
    SessionUsageSummary,
    StructuredPromptViewOut,
    TurnSummaryOut,
    TurnTraceBlockOut,
    TurnTraceOut,
)
from backend.services.event_bus import EventBus, task_state
from backend.services.interactions import WAITING_STATUSES, find_pending_interaction
from backend.services.pg_event_store import PgEventStore
from backend.services.persistent_context import confirmed_context, instruction_context
from backend.services.project_service import ProjectService
from backend.services.quota_service import PLATFORM_PROVIDER_ID, QuotaService


if TYPE_CHECKING:
    from backend.services.turn_manager import TurnManager


def _search_snippet(content: str, query: str) -> str:
    """Collapse message formatting and retain surrounding text up to 240 characters."""
    text = unescape(content)
    text = re.sub(r"<!--.*?-->|</?[a-z][\w:-]*(?:\s[^<>]*)?/?>", "", text, flags=re.I | re.S)
    text = re.sub(r"!?\[([^\]\n]+)\]\([^\n)]*\)", r"\1", text)
    text = re.sub(r"(?m)^[ \t]*(?:#{1,6}\s+|>\s*|```[^\n]*)", "", text)
    text = re.sub(r"(\*\*|__|`)(?=\S)(.+?)\1", r"\2", text)
    text = " ".join(text.split())
    match = re.search(re.escape(" ".join(query.split())), text, flags=re.I)
    start = max(0, match.start() - (240 - len(match.group())) // 2) if match else 0
    start = min(start, max(0, len(text) - 240))
    end = start + 240
    return ("…" if start else "") + text[start:end].strip() + ("…" if end < len(text) else "")


_DISALLOWED_USER_OVERRIDES = frozenset(
    {"temperature", "max_tokens", "max_completion_tokens", "max_output_tokens"}
)
_PUBLIC_FEEDBACK_TOOLS = frozenset({
    "glob", "grep", "read", "write", "edit", "run_command", "run_python", "kb_search", "subagent",
    "ask_user", "submit_plan", "complete_goal", "switch_mode", "todo_write", "load_skill",
    "memory_search", "memory_propose", "web_search", "web_fetch",
})
_APPROVAL_MODES = get_args(ApprovalMode)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def sanitize_model_overrides(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Strip routine temperature/max_tokens overrides while preserving model/provider/effort."""
    if not raw:
        return {}
    return {k: v for k, v in raw.items() if k not in _DISALLOWED_USER_OVERRIDES and v is not None}


def resolve_approval_mode(
    override: str | None, session_mode: str | None,
    project_settings: dict[str, Any], user_prefs: dict[str, Any],
    *, creating: bool = False,
) -> ApprovalMode:
    defaults = {**user_prefs, **project_settings}
    for mode in (override, session_mode, defaults.get("approval_mode") if creating else None):
        if mode in _APPROVAL_MODES:
            return cast(ApprovalMode, mode)
    auto_writes = defaults.get("auto_approve_writes", creating)
    auto_exec = defaults.get("auto_approve_exec", False)
    if not isinstance(auto_writes, bool) or not isinstance(auto_exec, bool):
        return "confirm_mutations"
    return legacy_approval_mode(auto_writes, auto_exec)


async def child_execution_owner(
    db: AsyncSession, child: Session, coordinator: CoordinationBackend,
) -> str | None:
    """Return the lease token of the exact parent attempt supervising this child."""
    if (
        child.parent_id is None or child.parent_turn_id is None
        or child.parent_lease_epoch is None or child.parent_lease_token is None
    ):
        return None
    parent = (await db.execute(select(Session.active_turn_id, Session.lease_epoch).where(
        Session.id == child.parent_id, Session.status == "running",
    ))).one_or_none()
    if parent is None or parent != (child.parent_turn_id, child.parent_lease_epoch):
        return None
    owner = await coordinator.get_turn_owner(str(child.parent_id))
    return owner if owner == child.parent_lease_token else None


async def execution_is_live(
    db: AsyncSession, sess: Session, coordinator: CoordinationBackend,
) -> bool:
    if sess.parent_lease_token is not None:
        return await child_execution_owner(db, sess, coordinator) is not None
    return await coordinator.get_turn_owner(str(sess.id)) is not None


def _total_tokens(data: dict[str, Any]) -> int:
    return int(data.get("total_tokens") or (
        int(data.get("prompt_tokens") or 0) + int(data.get("completion_tokens") or 0)
    ))


def _sum_usage_tokens(log: Iterable[SessionEvent]) -> int:
    seen: set[str] = set()
    return sum(_total_tokens(ev.data) for ev in log if ev.type == LLM_USAGE and unique_usage(ev.data, seen))


_RECOVERY_TYPES = (
    TURN_START, TURN_END, TOOL_CALL, TOOL_RESULT, TURN_ROLLED_BACK, SESSION_FORKED, AGENT_ERROR,
    TOOL_APPROVAL, INTERACTION_QUESTION, INTERACTION_RESOLVED, MODE_CHANGED,
)


def _open_turns(log: list[SessionEvent], active_turn_id: str | None) -> dict[str, dict[str, None]]:
    """Pair matching turn IDs. Legacy untagged calls belong to the enclosing turn."""
    opened: dict[str, dict[str, None]] = {}
    ended: set[str] = set()
    current = None
    for event in _filter_rolled_back(log):
        turn_id = event.data.get("turn_id")
        if event.type == SESSION_FORKED:
            opened.clear()
            ended.clear()
            current = None
        elif event.type == TURN_START:
            current = turn_id or f"legacy-{event.seq}"
            opened[current] = {}
            ended.discard(current)
        elif event.type == TURN_END:
            turn_id = turn_id or current or active_turn_id or "legacy"
            if turn_id:
                opened.pop(turn_id, None)
                ended.add(turn_id)
            if current == turn_id:
                current = None
        elif event.type in (TOOL_CALL, TOOL_RESULT):
            call_id = event.data.get("tool_call_id") or event.data.get("call_id")
            if not call_id:
                continue
            turn_id = turn_id or current or active_turn_id or "legacy"
            if event.type == TOOL_CALL and turn_id not in ended:
                opened.setdefault(turn_id, {})[str(call_id)] = None
            elif turn_id in opened:
                opened[turn_id].pop(str(call_id), None)
                if turn_id == "legacy" and not opened[turn_id]:
                    del opened[turn_id]
    return opened


class SessionService:
    """Session CRUD, project-session tree, pin/read/duplicate, status telemetry, and turn trace."""

    def __init__(
        self, event_store: PgEventStore, default_model: str = "deepseek-chat", *, event_bus: EventBus | None = None,
    ) -> None:
        self._store = event_store
        self._default_model = default_model
        self._bus = event_bus

    async def create_session(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        payload: SessionCreate,
        *,
        project_service: ProjectService | None = None,
        auto_title: bool | None = None,
    ) -> SessionOut:
        if payload.project_id is None:
            if project_service is None:
                raise ValidationError("project_id is required")
            project = await project_service.ensure_default_project(db, user_id)
        else:
            project = await ProjectService.lock_project(db, payload.project_id)
            if project is None or project.owner_id != user_id:
                raise NotFoundError("Project not found")
        if payload.project_id is None:
            project = await ProjectService.lock_project(db, project.id)
        ProjectService.require_active(project)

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
            title_locked=("title" in payload.model_fields_set) if auto_title is None else not auto_title,
            mode=payload.mode,
            approval_mode=resolve_approval_mode(
                payload.approval_mode, None, project.settings_json or {},
                (user.preferences_json or {}) if user else {},
                creating=True,
            ),
            status="idle",
            is_pinned=False,
            has_unread=False,
            preset_id=payload.preset_id,
            agent_role=payload.agent_role,
            model_overrides_json=overrides,
        )
        db.add(sess)
        await db.flush()
        session_out = self._to_session_out(sess, step_count=0, total_tokens=0)
        await self._store.append_many_in_tx(db, str(sess.id), [(SESSION_START, {
            "mode": sess.mode, "project_id": str(sess.project_id), "parent_id": None,
            "title": sess.title, "session": session_out.model_dump(mode="json"),
        })])
        await db.commit()
        return session_out

    async def get_owned_session(
        self, db: AsyncSession, user_id: uuid.UUID, session_id: uuid.UUID
    ) -> Session:
        sess = await db.get(Session, session_id)
        if sess is None or sess.user_id != user_id:
            raise NotFoundError("Session not found")
        return sess

    async def record_feedback(
        self, db: AsyncSession, user_id: uuid.UUID, session_id: uuid.UUID, payload: FeedbackCreate,
    ) -> FeedbackReceipt:
        session = await self._lock_owned_session(db, user_id, session_id)
        if session.active_turn_id == payload.turn_id and session.status in {"running", *WAITING_STATUSES}:
            raise ConflictError("Wait for the final reply before sending feedback")

        events = _filter_rolled_back(await self._store.read_in_tx(db, str(session_id), include_types=(
            TURN_START, TURN_END, TURN_ROLLED_BACK, ASSISTANT_MESSAGE, TOOL_CALL, TOOL_RESULT, SUBAGENT_START,
        )))
        starts = [event for event in events if event.type == TURN_START]
        start = next((event for event in starts if event.data.get("turn_id") == payload.turn_id), None)
        if start is None:
            raise NotFoundError("Final reply not found")
        next_start = next((event.seq for event in starts if event.seq > start.seq), None)
        turn = [event for event in events if event.seq >= start.seq and (next_start is None or event.seq < next_start)]
        reply = next((event for event in reversed(turn) if event.type == ASSISTANT_MESSAGE), None)
        if (reply is None or reply.seq != payload.head_seq or reply.data.get("tool_calls")
            or not str(reply.data.get("content") or "").strip()):
            raise NotFoundError("Final reply not found")

        mode = next((event.data.get("mode") for event in turn if event.type == TURN_START), None)
        outcome = next((event.data.get("outcome") for event in reversed(turn) if event.type == TURN_END), None)
        trace = {
            "mode": mode if mode in ("standard", "plan", "goal") else "unknown",
            "outcome": outcome if outcome in ("completed", "blocked", "failed", "interrupted") else "unknown",
            "tool_calls": sum(event.type == TOOL_CALL for event in turn),
            "tool_errors": sum(event.type == TOOL_RESULT and bool(event.data.get("is_error")) for event in turn),
            "delegated_tasks": sum(event.type == SUBAGENT_START for event in turn),
            "tool_outcomes": [{
                "tool": event.data["name"] if event.data.get("name") in _PUBLIC_FEEDBACK_TOOLS else "extension",
                "outcome": "error" if event.data.get("is_error") else "success",
            } for event in turn if event.type == TOOL_RESULT][:40],
        }
        existing = await db.scalar(select(MessageFeedback).where(
            MessageFeedback.owner_id == user_id, MessageFeedback.session_id == session_id,
            MessageFeedback.turn_id == payload.turn_id, MessageFeedback.head_seq == payload.head_seq,
        ))
        if existing is None:
            existing = MessageFeedback(owner_id=user_id, session_id=session_id, **payload.model_dump(), trace=trace)
            db.add(existing)
            await db.flush()
            receipt = self._feedback_receipt(existing)
            await db.commit()
            return receipt
        if existing.category != payload.category or existing.expectation != payload.expectation:
            existing.category = payload.category
            existing.expectation = payload.expectation
            receipt = self._feedback_receipt(existing)
            await db.commit()
            return receipt
        return self._feedback_receipt(existing)

    @staticmethod
    def _feedback_receipt(row: MessageFeedback) -> FeedbackReceipt:
        return FeedbackReceipt(feedback_id=str(row.id), turn_id=row.turn_id, head_seq=row.head_seq,
                               category=row.category, expectation=row.expectation)

    @staticmethod
    async def export_redacted_feedback(db: AsyncSession, after: int, limit: int) -> RedactedFeedbackPage:
        rows = (await db.execute(select(MessageFeedback.id, MessageFeedback.category, MessageFeedback.trace)
            .where(MessageFeedback.id > after).order_by(MessageFeedback.id).limit(limit + 1))).all()
        return RedactedFeedbackPage(
            items=[RedactedFeedback(category=row.category, trace=row.trace) for row in rows[:limit]],
            next_cursor=rows[limit - 1].id if len(rows) > limit else None,
        )

    async def _lock_owned_session(
        self, db: AsyncSession, user_id: uuid.UUID, session_id: uuid.UUID,
    ) -> Session:
        sess = await self.get_owned_session(db, user_id, session_id)
        project = await ProjectService.lock_project(db, sess.project_id)
        ProjectService.require_active(project)
        sess = await self._store.lock_session(db, session_id)
        if sess.lifecycle != "active":
            raise ConflictError("Session is being deleted", code="resource_draining")
        return sess

    @staticmethod
    def _to_session_out(
        sess: Session, *, step_count: int, total_tokens: int, approval_mode: ApprovalMode | None = None,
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
            approval_mode=approval_mode or resolve_approval_mode(None, sess.approval_mode, {}, {}),
            status=sess.status,
            task_state=cast(SessionTaskState, task_state(sess)),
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

    @staticmethod
    async def _session_approval_mode(
        db: AsyncSession, sess: Session, override: str | None = None,
    ) -> ApprovalMode:
        if override in _APPROVAL_MODES or sess.approval_mode in _APPROVAL_MODES:
            return resolve_approval_mode(override, sess.approval_mode, {}, {})
        project = await db.get(Project, sess.project_id)
        user = await db.get(User, sess.user_id)
        return resolve_approval_mode(
            override, sess.approval_mode, (project.settings_json or {}) if project else {},
            (user.preferences_json or {}) if user else {},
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
        inherited_projects = {s.project_id for s in sessions if s.approval_mode is None}
        project_settings = {}
        user_prefs = {}
        if inherited_projects:
            project_settings = dict((await db.execute(select(Project.id, Project.settings_json).where(
                Project.id.in_(inherited_projects),
            ))).all())
            user = await db.get(User, user_id)
            user_prefs = (user.preferences_json or {}) if user else {}
        grouped = self._usage_metrics(db, session_ids, grouped=True)
        metrics = {row.session_id: row for row in await db.execute(grouped)}
        user_texts: dict[uuid.UUID, list[str]] = defaultdict(list)
        if q and q.strip():
            rows = await db.execute(select(
                SessionEventRecord.session_id, SessionEventRecord.data["content"].as_string()
            ).where(
                SessionEventRecord.session_id.in_(session_ids), SessionEventRecord.type == USER_MESSAGE,
            ))
            for sid, content in rows:
                user_texts[sid].append(str(content or ""))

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
                    step_count=metrics[sess.id].steps if sess.id in metrics else 0,
                    total_tokens=metrics[sess.id].total if sess.id in metrics else 0,
                    approval_mode=resolve_approval_mode(
                        None, sess.approval_mode, project_settings.get(sess.project_id) or {}, user_prefs,
                    ),
                )
            )
        return results

    async def search_sessions(
        self, db: AsyncSession, user_id: uuid.UUID, *, q: str, limit: int = 20,
    ) -> list[SessionSearchHit]:
        query = q.strip()
        if not query:
            return []

        message = aliased(SessionEventRecord)
        rollback = aliased(SessionEventRecord)
        hit = aliased(SessionEventRecord)
        title_match = func.lower(Session.title).contains(query.lower(), autoescape=True)
        body = message.data["content"].as_string()
        # Match the same inclusive sequence ranges as the runtime projection.
        reverted = select(rollback.id).where(
            rollback.session_id == message.session_id,
            rollback.type == TURN_ROLLED_BACK,
            rollback.data["target_user_seq"].as_integer() <= message.seq,
            message.seq <= rollback.seq,
        ).correlate(message).exists()
        latest_match = select(message.id).where(
            message.session_id == Session.id,
            message.type.in_((USER_MESSAGE, ASSISTANT_MESSAGE)),
            func.lower(body).contains(query.lower(), autoescape=True),
            ~reverted,
        ).order_by(message.seq.desc()).limit(1).correlate(Session).scalar_subquery()

        rows = await db.execute(
            select(
                Session.id, Session.project_id, Project.name, Session.title, Session.updated_at,
                title_match, hit.type, hit.data["content"].as_string(),
            )
            .join(Project, Project.id == Session.project_id)
            .outerjoin(hit, hit.id == latest_match)
            .where(Session.user_id == user_id, Project.owner_id == user_id, title_match | hit.id.is_not(None))
            .order_by(Session.updated_at.desc(), Session.id)
            .limit(limit)
        )
        return [
            SessionSearchHit(
                session_id=sid, project_id=pid, project_name=name, title=title, updated_at=updated_at,
                source="title" if title_hit else "user" if event_type == USER_MESSAGE else "assistant",
                snippet=_search_snippet(title if title_hit else content or "", query),
            )
            for sid, pid, name, title, updated_at, title_hit, event_type, content in rows
        ]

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
                files_revision=p.files_revision,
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
        sess = await self._lock_owned_session(db, user_id, session_id)
        if payload.title is not None:
            title = payload.title.strip()
            if not title:
                raise ValidationError("Title must contain text")
            sess.title = title
            sess.title_locked = True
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
        if self._bus is not None:
            if payload.title is not None:
                await self._bus.session_changed(sess, "renamed")
            elif payload.has_unread is not None:
                await self._bus.session_changed(sess, "read" if not payload.has_unread else "unread")
        steps, tokens = await self._own_metrics(db, sess.id)
        return self._to_session_out(
            sess, step_count=steps, total_tokens=tokens,
            approval_mode=await self._session_approval_mode(db, sess),
        )

    async def mark_read(
        self, db: AsyncSession, user_id: uuid.UUID, session_id: uuid.UUID
    ) -> SessionOut:
        return await self.update_session(
            db, user_id, session_id, SessionUpdate(has_unread=False)
        )

    @staticmethod
    async def _recovery_log(db: AsyncSession, session_id: uuid.UUID) -> list[SessionEvent]:
        event = SessionEventRecord
        light = event.type.in_((TOOL_CALL, TOOL_RESULT, AGENT_ERROR))
        rows = await db.execute(select(
            event.seq, event.type, event.time_ms,
            case((~light, event.data)).label("payload"),
            case((light, event.data["turn_id"].as_string())).label("turn_id"),
            case((light, func.coalesce(
                event.data["tool_call_id"].as_string(), event.data["call_id"].as_string(),
            ))).label("call_id"),
        ).where(event.session_id == session_id, event.type.in_(_RECOVERY_TYPES)).order_by(event.seq))
        return [
            SessionEvent(seq, kind, time_ms, payload if payload is not None else {
                "turn_id": turn_id, "tool_call_id": call_id,
            })
            for seq, kind, time_ms, payload, turn_id, call_id in rows
        ]

    async def reconcile_status(
        self,
        db: AsyncSession,
        sess: Session,
        *,
        turn_manager: TurnManager,
        coordinator: CoordinationBackend,
    ) -> Session:
        """Recover abandoned attempts under the same row lock used by turn admission."""
        sid = str(sess.id)
        if sess.lifecycle != "active":
            return sess
        if await execution_is_live(db, sess, coordinator):
            return sess

        # The common terminal path is read-only. Recheck after taking the write lock.
        log = await self._recovery_log(db, sess.id)
        if sess.status not in WAITING_STATUSES and sess.status != "running" and not _open_turns(log, sess.active_turn_id):
            return sess
        sess = await self._store.lock_session(db, sess.id)
        if sess.lifecycle != "active" or await execution_is_live(db, sess, coordinator):
            await db.commit()
            return sess
        log = await self._recovery_log(db, sess.id)
        try:
            pending = find_pending_interaction(sid, log, active_turn_id=sess.active_turn_id)
        except SchemaValidationError:
            pending = None
        opened = _open_turns(log, sess.active_turn_id)
        if pending is not None:
            opened.pop(pending.info.turn_id, None)
        if opened:
            entries = []
            for turn_id, call_ids in opened.items():
                entries.extend([
                    (AGENT_INTERRUPT, {
                        "turn_id": turn_id, "reason": "worker_lost", "recovered": True,
                        "unresolved_call_ids": list(call_ids),
                    }),
                    (TURN_END, {
                        "turn_id": turn_id, "outcome": "incomplete", "stop_reason": "interrupted",
                        "recovered": True,
                    }),
                ])
            sess.lease_epoch += 1
            await self._store.append_many_in_tx(db, sid, entries)
            sess.status = "error"
            sess.has_unread = True
            sess.active_turn_id = None
        elif pending is not None:
            healed = "awaiting_input" if pending.info.kind == "question" else "awaiting_approval"
            if sess.status == healed and sess.active_turn_id == pending.info.turn_id:
                await db.commit()
                return sess
            sess.status = healed
            sess.active_turn_id = pending.info.turn_id
        elif sess.status == "running" or sess.status in WAITING_STATUSES:
            terminal = next((
                event for event in reversed(_filter_rolled_back(log))
                if event.type in (TURN_END, AGENT_ERROR) and (
                    sess.active_turn_id is None or event.data.get("turn_id") in (None, sess.active_turn_id)
                )
            ), None)
            failed = terminal is not None and (
                terminal.type == AGENT_ERROR or terminal.data.get("outcome") in {"failed", "incomplete"}
                or terminal.data.get("stop_reason") == "error"
            )
            sess.status = "error" if failed else "idle"
            sess.has_unread = True
            sess.active_turn_id = None
        else:
            await db.commit()
            return sess
        sess.parent_lease_token = None
        sess.updated_at = _utcnow()
        await db.commit()
        if self._bus is not None:
            await self._bus.session_changed(sess, "worker_lost" if opened else "reconciled")
            await self._bus.wake_session(sid)
        return sess

    @staticmethod
    def _usage_metrics(db: AsyncSession, session_ids, *, grouped: bool):
        """Aggregate usage events, including historical unmetered/copy events absent from the ledger."""
        event = SessionEventRecord
        data = event.data

        def integer(key: str):
            return func.coalesce(sql_cast(func.nullif(data[key].as_string(), ""), BigInteger), 0)

        prompt = integer("prompt_tokens")
        completion = integer("completion_tokens")
        usage_id = data["usage_id"].as_string()
        if db.get_bind().dialect.name == "postgresql":
            string_id = func.jsonb_typeof(data["usage_id"]) == "string"
        else:
            string_id = func.json_type(data, "$.usage_id") == "text"
        usage = event.type == LLM_USAGE
        usage_id = case((usage & string_id, func.nullif(usage_id, "")))
        ranking = [usage_id]
        if grouped:
            ranking.insert(0, event.session_id)
        rows = select(
            event.session_id, event.type,
            case((usage, prompt), else_=0).label("prompt"),
            case((usage, completion), else_=0).label("completion"),
            case((usage, integer("cached_tokens")), else_=0).label("cached"),
            case((usage, func.coalesce(func.nullif(integer("total_tokens"), 0), prompt + completion)),
                 else_=0).label("total"),
            case((usage, sql_cast(func.nullif(data["cost_usd"].as_string(), ""), Float)), else_=0).label("cost"),
            usage_id.label("usage_id"),
            func.row_number().over(partition_by=ranking, order_by=event.id).label("usage_rank"),
        ).where(
            event.session_id.in_(session_ids), event.type.in_((STEP_START, LLM_USAGE)),
        ).subquery()
        columns = (rows.c.session_id,) if grouped else ()
        stmt = select(
            *columns,
            func.count().filter(rows.c.type == STEP_START).label("steps"),
            *(func.coalesce(func.sum(rows.c[key]), 0).label(key)
              for key in ("prompt", "completion", "cached", "total", "cost")),
        ).where((rows.c.usage_id.is_(None)) | (rows.c.usage_rank == 1) | (rows.c.type == STEP_START))
        return stmt.group_by(rows.c.session_id) if grouped else stmt

    async def _own_metrics(self, db: AsyncSession, session_id: uuid.UUID) -> tuple[int, int]:
        row = (await db.execute(self._usage_metrics(db, [session_id], grouped=False))).one()
        return row.steps, row.total

    async def _collect_session_metrics(
        self, db: AsyncSession, user_id: uuid.UUID, sess: Session,
    ) -> tuple[SessionUsageSummary, int, int, int, int]:
        tree = select(Session.id).where(Session.id == sess.id).cte("session_tree", recursive=True)
        tree = tree.union_all(
            select(Session.id).join(tree, Session.parent_id == tree.c.id).where(Session.user_id == user_id)
        )
        scope = select(tree.c.id)
        row = (await db.execute(self._usage_metrics(db, scope, grouped=False))).one()
        descendants = int(await db.scalar(select(func.count()).select_from(tree))) - 1
        own_steps, own_tokens = await self._own_metrics(db, sess.id) if descendants else (row.steps, row.total)
        latest_seq = await self._store.last_seq(db, sess.id)
        usage = SessionUsageSummary(
            prompt_tokens=row.prompt,
            completion_tokens=row.completion,
            cached_tokens=row.cached,
            total_tokens=row.total,
            cache_hit_rate=round(row.cached / row.prompt, 4) if row.prompt else 0.0,
            cost_usd=round(row.cost, 8),
            step_count=row.steps,
            child_session_count=descendants,
        )
        return usage, own_steps, own_tokens, latest_seq, row.cached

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
            own_log = await self._store.read_context(str(sess.id), truncate=False)
            epoch = mode_epoch_events(own_log)
            if epoch and isinstance(epoch[0].data.get("goal_contract"), dict):
                contract = GoalContract.from_dict(epoch[0].data["goal_contract"])
            if epoch and (epoch[0].data.get("to_mode") or epoch[0].data.get("mode")) == "goal":
                gp = compute_goal_progress(epoch, contract, epoch[0].data.get("mode_epoch_id"))
            else:
                gp = compute_goal_progress([], contract)
            goal_progress = GoalProgressOut(**gp.to_dict())

        details = self._to_session_out(
            sess, step_count=own_steps, total_tokens=own_tokens,
            approval_mode=await self._session_approval_mode(db, sess),
        )
        parent_title = await db.scalar(select(Session.title).where(
            Session.id == sess.parent_id, Session.user_id == user_id,
        )) if sess.parent_id is not None else None
        feedback = await db.scalars(select(MessageFeedback).where(
            MessageFeedback.owner_id == user_id, MessageFeedback.session_id == session_id,
        ).order_by(MessageFeedback.head_seq))
        return SessionDetailOut(
            **details.model_dump(),
            parent_title=parent_title,
            usage=usage,
            latest_seq=latest_seq,
            goal_progress=goal_progress,
            feedback=[self._feedback_receipt(row) for row in feedback],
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
        log = await self._store.read_context(str(sess.id), truncate=False)
        view = build_structured_prompt_view(log)

        provider_id, model_id, profile = await self._session_model_profile(db, sess, quota_service)
        effort = (sess.model_overrides_json or {}).get("thinking_effort")
        if effort not in ("off", "low", "medium", "high"):
            effort = None

        active_log = _filter_rolled_back(log)
        anchor = latest_main_usage(active_log)
        if sess.parent_id is not None:
            anchor = next((event for event in reversed(active_log) if (
                event.type == LLM_USAGE and event.data.get("purpose") == "subagent"
                and not event.data.get("failed") and event.data.get("prompt_tokens")
                and (anchor is None or event.seq > anchor.seq)
            )), anchor)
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
            approval_mode=await self._session_approval_mode(db, sess, active_mode),
            status=sess.status,
            pending_interaction=pending.info if pending and sess.status in WAITING_STATUSES else None,
            task_state=cast(SessionTaskState, task_state(sess)),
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
        drain_timeout: float = 5,
    ) -> None:
        try:
            async with asyncio.timeout(drain_timeout):
                sess = await self._store.lock_session(db, session_id)
                if sess.user_id != user_id:
                    raise NotFoundError("Session not found")
                targets = [session_id]
                owners = {}
                if sess.status == "running" and sess.parent_id is not None:
                    parent_owner = await child_execution_owner(db, sess, turn_manager.coordinator)
                    if parent_owner is not None:
                        targets.append(sess.parent_id)
                        owners[sess.parent_id] = parent_owner
                sess.lifecycle = "deleting"
                await db.commit()
                await turn_manager.drain(targets, timeout=None, owner_tokens=owners)
        except TimeoutError as exc:
            await db.rollback()
            raise ConflictError("Session is still draining; retry deletion", code="resource_draining") from exc
        sess = await self._store.lock_session(db, session_id)
        await db.execute(delete(Session).where(Session.id == session_id))
        await db.commit()
        if self._bus is not None:
            await self._bus.session_changed(sess, "deleted", op="deleted")
            await self._bus.wake_session(session_id)

    async def rollback_session(
        self, db: AsyncSession, user_id: uuid.UUID, session_id: uuid.UUID,
        *, coordinator: CoordinationBackend,
    ) -> RollbackResponse:
        sess = await self._lock_owned_session(db, user_id, session_id)
        if sess.status == "running" or sess.status in WAITING_STATUSES or await coordinator.get_turn_owner(str(session_id)):
            raise ConflictError("Cannot roll back an active turn", code="turn_active")
        log = await self._store.read_in_tx(db, str(session_id), include_types=(USER_MESSAGE, TURN_ROLLED_BACK))
        target = next((
            event for event in reversed(_filter_rolled_back(log))
            if event.type == USER_MESSAGE and not event.data.get("is_synthetic")
        ), None)
        if target is None:
            raise ConflictError("No user message to roll back", code="nothing_to_rollback")
        restored = str(target.data.get("content") or "")
        reverted = target.seq - 1
        await self._store.append_many_in_tx(db, str(session_id), [(TURN_ROLLED_BACK, {
            "target_user_seq": target.seq, "reverted_to_seq": reverted,
        })])
        sess.status = "idle"
        sess.active_turn_id = None
        sess.has_unread = False
        sess.updated_at = _utcnow()
        await db.commit()
        if self._bus is not None:
            await self._bus.session_changed(sess, "rolled_back")
            await self._bus.wake_session(session_id)
        return RollbackResponse(
            session_id=session_id, rolled_back_user_seq=target.seq,
            reverted_to_seq=reverted, restored_user_text=restored,
        )

    async def fork_session(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        at_seq: int,
    ) -> SessionOut:
        source = await self._lock_owned_session(db, user_id, session_id)
        log = await self._store.read_in_tx(db, str(source.id))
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
        source = await self._lock_owned_session(db, user_id, session_id)
        log = await self._store.read_in_tx(db, str(source.id))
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
            title_locked=True,
            mode=source.mode,
            approval_mode=source.approval_mode,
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
        return self._to_session_out(
            cloned, step_count=step_count, total_tokens=total_tokens,
            approval_mode=await self._session_approval_mode(db, cloned),
        )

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
        await db.close()

        async def compact(
            sess: Session, guard: Callable[[Session], Awaitable[None]],
        ) -> CompactResponse:
            ov = sess.model_overrides_json or {}
            eff_provider = provider_id or ov.get("provider_id")
            eff_model = model_id or ov.get("model_id") or ov.get("model")
            async with db as tx:
                adapter, creds = await turn_manager.build_model_adapter(
                    tx, user_id,
                    provider_id=str(eff_provider) if eff_provider else None,
                    model_id=str(eff_model) if eff_model else None,
                    api_key_id=api_key_id,
                )

            async def on_append(_tx: AsyncSession, locked: Session, _events: list[SessionEvent]) -> None:
                await guard(locked)

            persistent = turn_manager.persistent_context(user_id, sess.project_id, sess.id)
            ctx = RuntimeContext(
                session_id=str(sess.id),
                project_id=str(sess.project_id),
                workspace_root=turn_manager.workspace_dir(sess.project_id),
                store=turn_manager.metered_store(
                    user_id, creds, expected_lease_epoch=sess.lease_epoch, on_append=on_append,
                ),
                model=adapter,
                tools=build_default_registry(),
                system_prompt=load_default_system_prompt(),
                execution_mode=sess.mode,
                runtime_mode=RuntimeMode.LIVE,
                managed_context=persistent.context,
                metadata={"allowed_project_skills": {}},
                llm_call_admission=None if creds.is_byok else partial(turn_manager.admit_platform_call, user_id),
            )
            persistent.ctx = ctx
            try:
                res = await run_compaction(ctx, keep_hint=keep_hint, force=True)
            except LLMQuotaExceeded as exc:
                raise QuotaError(str(exc)) from exc
            async with db as tx:
                locked = await self._store.lock_session(tx, sess.id)
                await guard(locked)
                locked.updated_at = _utcnow()
                await tx.commit()
            return CompactResponse(
                session_id=sess.id,
                compacted=res.compacted,
                tier=res.tier,
                covers_to_seq=res.covers_to_seq,
                pruned_count=len(res.pruned_calls),
                estimated_saved_tokens=res.estimated_saved_tokens,
                summary=res.summary,
            )

        return await turn_manager.run_maintenance(user_id, session_id, compact)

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
        log = await self._store.read_in_tx(db, str(sess.id), exclude_types=(ASSISTANT_CHUNK,))
        return [TurnSummaryOut(**t) for t in list_session_turns(log)]

    async def get_turn_trace(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        turn_index: int,
        *,
        project_service: ProjectService | None = None,
    ) -> TurnTraceOut:
        sess = await self.get_owned_session(db, user_id, session_id)
        log = await self._store.read_in_tx(db, str(sess.id), exclude_types=(ASSISTANT_CHUNK,))
        desired, skills = await self._managed_inspector_context(db, sess, project_service)
        trace = build_turn_trace(hydrate(log, desired, skills), turn_index)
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

    @staticmethod
    async def _managed_inspector_context(
        db: AsyncSession, sess: Session, project_service: ProjectService | None,
    ) -> tuple[list[ManagedContext], dict[str, str] | None]:
        desired = await confirmed_context(db, sess.user_id, sess.project_id)
        project = await db.get(Project, sess.project_id)
        if project is not None and project_service is not None:
            instruction = await project_service.inspect_instruction(project)
            desired.extend(instruction_context(instruction, project.id))
            skills = await project_service.resolve_project_skills(project, sess.user_id)
            return desired, project_skill_versions(skills)
        return desired, None

    async def get_prompt_view(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        quota_service: QuotaService,
        project_service: ProjectService | None = None,
    ) -> StructuredPromptViewOut:
        sess = await self.get_owned_session(db, user_id, session_id)
        log = await self._store.read_context(str(sess.id))
        desired, skills = await self._managed_inspector_context(db, sess, project_service)
        log = hydrate(log, desired, skills)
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
