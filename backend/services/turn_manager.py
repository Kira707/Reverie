"""Background asyncio.Task turn runner with dual-protocol adapters, mode sync, and fine-grained extensions."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from typing import TYPE_CHECKING, Any, TypeVar

import httpx
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.core.config import Settings
from backend.core.errors import ConflictError, NotFoundError, QuotaError, ValidationError
from backend.core.redis import CoordinationBackend
from backend.models import Project, RuntimeConfig, Session, User
from backend.reverie_runtime.context import OperationInterrupted, RuntimeContext, RuntimeMode
from backend.reverie_runtime.context_engine import (
    DEFAULT_SKILLS_DIR,
    ContextInjectionEngine,
    LorebookEntry,
    build_l1_catalogue,
    parse_character_card_v2,
    parse_prompt_preset,
)
from backend.reverie_runtime.context_engine.skills import project_skill_versions
from backend.reverie_runtime.events import (
    AGENT_ERROR,
    AGENT_INTERRUPT,
    ASSISTANT_CHUNK,
    CONFIG_SNAPSHOT,
    CONTEXT_INJECTED,
    MODE_CHANGED,
    INTERACTION_QUESTION,
    SESSION_FORKED,
    SESSION_START,
    STEP_END,
    TOOL_APPROVAL,
    TOOL_RESULT,
    TURN_END,
    TURN_ROLLED_BACK,
    TURN_START,
    USER_MESSAGE,
    SessionEvent,
    make_llm_usage_data,
)
from backend.reverie_runtime.llm import AnthropicCompatibleAdapter, OpenAICompatibleAdapter
from backend.reverie_runtime.llm.types import LLMQuotaExceeded
from backend.reverie_runtime.loop import (
    GoalContract,
    HookBus,
    InterruptController,
    attach_mode_hooks,
    load_default_system_prompt,
    make_default_hook_bus,
    resume_turn,
    run_turn,
)
from backend.reverie_runtime.loop.modes import mode_epoch_events
from backend.reverie_runtime.loop.runner import turn_start_entries
from backend.reverie_runtime.protocols import ModelAdapter, Sandbox
from backend.reverie_runtime.sandbox import LocalRestrictedSandbox, SandboxWorkerClient
from backend.reverie_runtime.session.projection import _filter_rolled_back, latest_snapshot
from backend.reverie_runtime.tools import (
    ApprovalPolicy,
    MCPBridge,
    MCPServerConfig,
    build_runtime_registry,
)
from backend.reverie_runtime.tools.approval import ApprovalMode
from backend.reverie_runtime.tools.builtin.subagent import resolve_subagent_role, subagent_system_prompt, subagent_tools
from backend.reverie_runtime.tools.mcp_bridge import mcp_error_code
from backend.reverie_runtime.tools.memory import register_memory_tools
from backend.schemas.sessions import ApprovalResolution, ApprovalResolutionPayload, QuestionResolution
from backend.services.extension_service import ExtensionService
from backend.services.interactions import (
    WAITING_STATUSES,
    find_pending_interaction,
    validate_question_answers,
)
from backend.services.event_bus import EventBus
from backend.services.pg_event_store import PgEventStore
from backend.services.persistent_context import SessionPersistentContext
from backend.services.project_service import ProjectService
from backend.services.quota_service import QuotaService, ResolvedLLMCredentials
from backend.services.session_service import (
    execution_is_live, resolve_approval_mode, sanitize_model_overrides,
)
from backend.services.session_titles import fallback_title, request_title
from backend.services.workspace_trust import authored_rule_hash

if TYPE_CHECKING:
    from backend.services.rag_service import RAGService

_T = TypeVar("_T")

ModelFactory = Callable[[ResolvedLLMCredentials, httpx.AsyncClient | None], ModelAdapter]

_SLASH_MODE_RE = re.compile(r"^\s*/(plan|goal|standard)(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)
_logger = logging.getLogger(__name__)


def _parse_slash_mode(content: str, explicit_mode: str | None) -> tuple[str | None, str]:
    """Recognize leading /plan, /goal, or /standard commands when mode wasn't explicitly set."""
    if explicit_mode:
        return explicit_mode, content
    match = _SLASH_MODE_RE.match(content)
    if not match:
        return None, content
    mode = match.group(1).lower()
    remainder = (match.group(2) or "").strip()
    return mode, remainder or content


def _default_model_factory(
    creds: ResolvedLLMCredentials, client: httpx.AsyncClient | None
) -> ModelAdapter:
    if creds.protocol == "anthropic":
        return AnthropicCompatibleAdapter(
            base_url=creds.base_url,
            api_key=creds.api_key,
            model_id=creds.model_id,
            client=client,
            profile=creds.profile if creds.model_capabilities else None,
        )
    return OpenAICompatibleAdapter(
        base_url=creds.base_url,
        api_key=creds.api_key,
        model_id=creds.model_id,
        client=client,
        profile=creds.profile,
        provider_id=creds.provider_id,
    )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _format_sse(ev: SessionEvent) -> str:
    payload = json.dumps(ev.to_dict(), ensure_ascii=False)
    return f"id: {ev.seq}\ndata: {payload}\n\n"


def _is_suspension_boundary(event: SessionEvent) -> bool:
    return event.type == STEP_END and bool(event.data.get("suspended"))


@dataclass(slots=True)
class TurnExecution:
    interrupt: InterruptController
    owner_token: str = field(default_factory=lambda: uuid.uuid4().hex)
    task: asyncio.Task[Any] | None = None
    anchor_seq: int | None = None
    hard_cancelled: bool = False
    lease_lost: bool = False
    presence_attempted: bool = False

    def cancel(self, reason: str) -> None:
        self.interrupt.request(reason)
        if not self.hard_cancelled and self.task is not None and not self.task.done():
            self.hard_cancelled = True
            self.task.cancel()


class TurnManager:
    """Decouples Agent execution lifetime from HTTP SSE connections and wires runtime capabilities."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        event_store: PgEventStore,
        coordinator: CoordinationBackend,
        quota_service: QuotaService,
        project_service: ProjectService,
        user_provider_client: httpx.AsyncClient,
        extension_service: ExtensionService | None = None,
        rag_service: RAGService | None = None,
        http_client: httpx.AsyncClient | None = None,
        model_factory: ModelFactory | None = None,
        heartbeat_interval_s: float = 15.0,
        event_bus: EventBus | None = None,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._store = event_store
        self._coordinator = coordinator
        self._quota = quota_service
        self._projects = project_service
        self._extensions = extension_service or ExtensionService(settings)
        self._rag = rag_service
        self._http_client = http_client
        self._user_provider_client = user_provider_client
        self._model_factory = model_factory or _default_model_factory
        self._heartbeat_s = heartbeat_interval_s
        self._bus = event_bus or EventBus(coordinator, user_queue_size=settings.user_event_queue_size)

        self._executions: dict[str, TurnExecution] = {}
        self._memory_tasks: set[asyncio.Task] = set()
        self.reconcile: Callable[[uuid.UUID], Awaitable[None]] | None = None

    def is_running_locally(self, session_id: str) -> bool:
        handle = self._executions.get(session_id)
        return handle is not None and handle.task is not None and not handle.task.done()

    @property
    def coordinator(self) -> CoordinationBackend:
        return self._coordinator

    def workspace_dir(self, project_id: uuid.UUID):
        return self._projects.workspace_dir(project_id)

    def _adapter_for_credentials(self, creds: ResolvedLLMCredentials) -> ModelAdapter:
        client = self._user_provider_client if creds.is_byok else self._http_client
        return self._model_factory(creds, client)

    async def build_model_adapter(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        *,
        provider_id: str | None = None,
        model_id: str | None = None,
        api_key_id: uuid.UUID | None = None,
        model_override: str | None = None,
    ) -> tuple[ModelAdapter, ResolvedLLMCredentials]:
        user = await db.get(User, user_id)
        prefs = dict(user.preferences_json or {}) if user is not None else None
        creds = await self._quota.resolve_llm_credentials(
            db,
            user_id,
            provider_id=provider_id,
            model_id=model_id,
            api_key_id=api_key_id,
            model_override=model_override,
            user_preferences=prefs,
        )
        return self._adapter_for_credentials(creds), creds

    def metered_store(
        self, user_id: uuid.UUID, creds: ResolvedLLMCredentials, *,
        expected_lease_epoch: int | None = None,
        before_append: Callable[[AsyncSession], Awaitable[None]] | None = None,
        on_append: Callable[[AsyncSession, Session, list[SessionEvent]], Awaitable[None]] | None = None,
        after_append: Callable[[Session, list[SessionEvent]], Awaitable[None]] | None = None,
    ) -> PgEventStore:
        record = partial(self._quota.record_usage, user_id=user_id, is_byok=creds.is_byok)
        return PgEventStore(
            self._session_factory, record_usage=record,
            expected_lease_epoch=expected_lease_epoch, before_append=before_append,
            on_append=on_append, after_append=after_append,
        )

    @asynccontextmanager
    async def admit_platform_call(self, user_id: uuid.UUID) -> AsyncIterator[None]:
        try:
            async with self._quota.admit_platform_call(self._session_factory, user_id):
                yield
        except QuotaError as exc:
            raise LLMQuotaExceeded(str(exc)) from exc

    def persistent_context(
        self, user_id: uuid.UUID, project_id: uuid.UUID, session_id: uuid.UUID,
    ) -> SessionPersistentContext:
        return SessionPersistentContext(
            self._session_factory, self._projects, self._bus, self._store, owner_id=user_id,
            project_id=project_id, session_id=session_id,
        )

    @asynccontextmanager
    async def admit_subagent_group(self, user_id: uuid.UUID):
        """Give the group an exclusive, fresh account balance through settlement."""
        try:
            async with self._quota.admit_platform_call(self._session_factory, user_id) as remaining:
                yield remaining
        except QuotaError as exc:
            raise LLMQuotaExceeded(str(exc)) from exc

    async def request_interrupt(self, session_id: str, *, user_id: uuid.UUID | None = None) -> bool:
        async with self._session_factory() as db:
            sess = await self._store.lock_session(db, session_id)
            if user_id is not None and sess.user_id != user_id:
                raise NotFoundError("Session not found")
            if sess.lifecycle != "active":
                raise ConflictError("Session is being deleted", code="resource_draining")
            if sess.status in WAITING_STATUSES:
                log = await self._store.read_in_tx(db, session_id)
                pending = find_pending_interaction(session_id, log, active_turn_id=sess.active_turn_id)
                if pending is None:
                    return False
                await self._store.append_many_in_tx(db, session_id, pending.close_turn("cancelled"))
                sess.status = "idle"
                sess.active_turn_id = None
                sess.updated_at = _utcnow()
                await db.commit()
                await self._bus.session_changed(sess, "cancelled")
                await self._bus.wake_session(session_id)
                return True
            if sess.status != "running":
                return False
            await self._coordinator.publish_interrupt(session_id)
            handle = self._executions.get(session_id)
            if handle is not None:
                handle.interrupt.request("user_requested")
            return True

    async def drain(
        self, session_ids: list[uuid.UUID], *, timeout: float | None = 5,
        owner_tokens: dict[uuid.UUID, str] | None = None,
    ) -> None:
        """Cancel local handles and wait for remote leases to be released."""
        targets = {str(sid): (owner_tokens or {}).get(sid) for sid in session_ids}

        async def active(sid: str) -> bool:
            token = targets[sid]
            handle = self._executions.get(sid)
            if (
                handle is not None and handle.task is not None and not handle.task.done()
                and (token is None or handle.owner_token == token)
            ):
                return True
            owner = await self._coordinator.get_turn_owner(sid)
            return (
                (owner is not None and (token is None or owner == token))
                or await self._coordinator.has_work(f"turn:{sid}", token=token)
            )

        try:
            async with asyncio.timeout(timeout):
                for sid, token in targets.items():
                    handle = self._executions.get(sid)
                    if handle is not None and (token is None or handle.owner_token == token):
                        handle.cancel("resource_deleting")
                await asyncio.gather(*(self._coordinator.publish_interrupt(
                    sid if token is None else f"{sid}:{token}",
                ) for sid, token in targets.items()))
                pending = list(targets)
                while pending:
                    running = await asyncio.gather(*(active(sid) for sid in pending))
                    pending = [sid for sid, remains in zip(pending, running) if remains]
                    if pending:
                        await asyncio.sleep(0.05)
        except Exception as exc:
            if not isinstance(exc, TimeoutError):
                _logger.warning("Could not confirm turn drain", exc_info=True)
            raise ConflictError("Resource is still draining; retry deletion", code="resource_draining") from exc

    async def _prepare_turn(self, *, user_id: uuid.UUID, session_id: uuid.UUID, **kwargs: Any) -> int:
        sid = str(session_id)
        if self.is_running_locally(sid):
            async with self._session_factory() as db:
                session = await db.get(Session, session_id)
                if session is None or session.user_id != user_id:
                    raise NotFoundError("Session not found")
                if session.lifecycle != "active":
                    raise ConflictError("Session is being deleted", code="resource_draining")
            code = "stale_interaction" if kwargs.get("decision") is not None else "conflict"
            raise ConflictError("Session already has an active running turn", code=code)

        ready: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        handle = self._make_handle(sid)

        async def supervise() -> None:
            try:
                await self._execute_turn(user_id=user_id, session_id=session_id, handle=handle, ready=ready, **kwargs)
            except asyncio.CancelledError:
                if not ready.done():
                    ready.set_exception(ConflictError("Turn cancelled before admission", code="resource_draining"))
                raise
            except Exception as exc:
                if not ready.done():
                    ready.set_exception(exc)
                else:
                    _logger.exception("Turn supervisor failed for %s", sid)
            finally:
                await self._release_execution(session_id, handle)

        def ensure_ready(completed: asyncio.Task) -> None:
            if not ready.done():
                ready.set_exception(ConflictError("Turn cancelled before admission", code="resource_draining"))

        self._register_handle(sid, handle, supervise()).add_done_callback(ensure_ready)
        # HTTP cancellation does not cancel the admitted execution.
        try:
            return await asyncio.shield(ready)
        except asyncio.CancelledError:
            ready.add_done_callback(lambda completed: completed.exception())
            raise

    def _make_handle(self, sid: str) -> TurnExecution:
        return TurnExecution(InterruptController(external_check=lambda: self._coordinator.has_interrupt(sid)))

    def _register_handle(
        self, sid: str, handle: TurnExecution, execution: Coroutine[Any, Any, _T],
    ) -> asyncio.Task[_T]:
        task = handle.task = asyncio.create_task(execution)
        self._executions[sid] = handle

        def forget(_completed: asyncio.Task) -> None:
            if self._executions.get(sid) is handle:
                self._executions.pop(sid, None)

        task.add_done_callback(forget)
        return task

    async def _acquire_execution(self, sid: str, handle: TurnExecution) -> bool:
        ttl = self._settings.turn_lock_ttl_seconds
        if not await self._coordinator.acquire_turn_lock(sid, handle.owner_token, ttl_s=ttl):
            return False
        handle.presence_attempted = True
        await self._coordinator.register_work(f"turn:{sid}", handle.owner_token, max(30, ttl))
        await self._coordinator.clear_interrupt(sid)
        return True

    async def _release_execution(self, session_id: uuid.UUID, handle: TurnExecution) -> None:
        sid = str(session_id)
        try:
            async with asyncio.timeout(2):
                await self._coordinator.release_turn_lock(sid, handle.owner_token)
        except (Exception, asyncio.CancelledError):
            _logger.exception("Could not release turn lease for %s", sid)
        try:
            if handle.presence_attempted:
                async with asyncio.timeout(2):
                    await self._coordinator.release_work(f"turn:{sid}", handle.owner_token)
        except (Exception, asyncio.CancelledError):
            _logger.exception("Could not release execution presence for %s", sid)
        try:
            if handle.lease_lost and self.reconcile is not None:
                await self.reconcile(session_id)
        except (Exception, asyncio.CancelledError):
            _logger.exception("Could not reconcile lost lease for %s", sid)
        try:
            await self._bus.wake_session(sid)
        except (Exception, asyncio.CancelledError):
            _logger.exception("Could not publish turn wakeup for %s", sid)

    async def run_maintenance(
        self, user_id: uuid.UUID, session_id: uuid.UUID,
        work: Callable[[Session, Callable[[Session], Awaitable[None]]], Awaitable[_T]],
    ) -> _T:
        """Reserve a session lease for an operation that does not create a turn."""
        sid = str(session_id)
        if self.is_running_locally(sid):
            raise ConflictError("Session already has an active running turn")
        handle = self._make_handle(sid)

        async def execute() -> _T:
            monitors = ()
            try:
                async with self._session_factory() as db:
                    sess = await db.get(Session, session_id)
                    if sess is None or sess.user_id != user_id:
                        raise NotFoundError("Session not found")
                    self._projects.require_active(await self._projects.lock_project(db, sess.project_id))
                    sess = await self._store.lock_session(db, session_id)
                    if sess.lifecycle != "active":
                        raise ConflictError("Session is being deleted", code="resource_draining")
                    if (
                        sess.status == "running"
                        or (sess.parent_lease_token is not None and await execution_is_live(db, sess, self._coordinator))
                        or not await self._acquire_execution(sid, handle)
                    ):
                        raise ConflictError("Session already has an active running turn")
                    sess.lease_epoch += 1
                    epoch = sess.lease_epoch
                    await db.commit()

                async def guard(locked: Session) -> None:
                    if (
                        locked.lifecycle != "active" or locked.lease_epoch != epoch
                        or await self._coordinator.get_turn_owner(sid) != handle.owner_token
                    ):
                        raise ConflictError("Turn lease changed", code="stale_lease")

                monitors = self._monitor_lease(session_id, handle)
                return await work(sess, guard)
            finally:
                await self._stop_monitors(sid, monitors)
                await self._release_execution(session_id, handle)

        task = self._register_handle(sid, handle, execute())
        try:
            return await task
        except asyncio.CancelledError as exc:
            if asyncio.current_task().cancelling():
                raise
            code = "stale_lease" if handle.lease_lost else "resource_draining"
            raise ConflictError("Session operation was cancelled", code=code) from exc

    def _build_sandbox(self, project_id: uuid.UUID) -> Sandbox:
        ws = self.workspace_dir(project_id)
        if self._settings.effective_sandbox_mode == "worker":
            return SandboxWorkerClient(
                socket_path=self._settings.sandbox_socket_path,
                workspace_root=ws,
                project_id=str(project_id),
                max_workspace_bytes=self._settings.max_workspace_bytes,
            )
        return LocalRestrictedSandbox(ws, max_workspace_bytes=self._settings.max_workspace_bytes)

    def _make_child_session_creator(
        self, *, user_id: uuid.UUID, project_id: uuid.UUID, parent_session_id: uuid.UUID,
        parent_turn_id: str, parent_lease_epoch: int, parent_lease_token: str,
        guard_parent: Callable[[AsyncSession], Awaitable[None]],
        model_selection: dict[str, Any],
    ):
        async def _create_child(agent_role: str, title_hint: str) -> str:
            async with self._session_factory() as db:
                self._projects.require_active(await self._projects.lock_project(db, project_id))
                await guard_parent(db)
                child = Session(
                    project_id=project_id,
                    user_id=user_id,
                    parent_id=parent_session_id,
                    parent_turn_id=parent_turn_id,
                    parent_lease_epoch=parent_lease_epoch,
                    parent_lease_token=parent_lease_token,
                    title=f"[{agent_role}] {title_hint[:80]}",
                    title_locked=True,
                    mode="standard",
                    status="idle",
                    agent_role=agent_role,
                    approval_mode="confirm_mutations",
                    model_overrides_json=model_selection,
                )
                db.add(child)
                await db.flush()
                child_id = str(child.id)
                await self._store.append_many_in_tx(db, child_id, [(SESSION_START, {
                    "mode": "standard", "project_id": str(project_id),
                    "parent_id": str(parent_session_id), "agent_role": agent_role,
                })])
                await db.commit()
            return child_id

        return _create_child

    async def _execute_turn(
        self,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        handle: TurnExecution,
        ready: asyncio.Future[int],
        content: str | None = None,
        attachments: list[dict[str, Any]] | None = None,
        mode_override: str | None = None,
        approval_override: ApprovalMode | None = None,
        decision: ApprovalResolution | QuestionResolution | None = None,
        suspension_id: str | None = None,
        legacy_call_id: str | None = None,
        provider_id: str | None = None,
        model_id: str | None = None,
        thinking_effort: str | None = None,
        model_overrides: dict[str, Any] | None = None,
        api_key_id: uuid.UUID | None = None,
        goal_contract: dict[str, Any] | None = None,
    ) -> None:
        sid_str = str(session_id)
        owner_token, interrupt_ctrl = handle.owner_token, handle.interrupt
        user_mode_switch_ev: dict[str, Any] | None = None
        async with self._session_factory() as db:
            sess = await db.get(Session, session_id)
            if sess is None or sess.user_id != user_id:
                raise NotFoundError("Session not found")

            if sess.lifecycle != "active":
                raise ConflictError("Session is unavailable", code="resource_draining")
            if (
                sess.status == "running" or sess.parent_lease_token is not None
                or (sess.parent_id is not None and sess.parent_turn_id is None)
            ):
                if await execution_is_live(db, sess, self._coordinator):
                    raise ConflictError("Session already has an active running turn")
                if self.reconcile is not None:
                    await db.rollback()
                    await self.reconcile(session_id)
                    sess = await db.get(Session, session_id)
                    if sess is None:
                        raise NotFoundError("Session not found")
            cursor = await self._store.last_seq(db, session_id)
            delegated_session = sess.parent_id is not None or sess.parent_turn_id is not None
            if delegated_session:
                mode_override = "standard"
                approval_override = "confirm_mutations"
                goal_contract = None
            history_types = None if sess.status in WAITING_STATUSES else (
                CONFIG_SNAPSHOT, MODE_CHANGED, TURN_START, TURN_ROLLED_BACK,
            )
            log = await self._store.read_in_tx(
                db, sid_str, exclude_types=(ASSISTANT_CHUNK,), include_types=history_types, through_seq=cursor,
            )
            original_epoch = sess.lease_epoch
            original_status = sess.status
            original_updated_at = sess.updated_at
            initial_request = None
            if not sess.title_locked and not delegated_session:
                if content and not any(event.type == TURN_START for event in log):
                    initial_request = content
                elif decision is not None and sum(event.type == TURN_START for event in log) == 1:
                    initial_request = next((
                        event.data.get("content") for event in log
                        if event.type == USER_MESSAGE and not event.data.get("is_synthetic")
                    ), None)
            pending = (
                find_pending_interaction(sid_str, log, active_turn_id=sess.active_turn_id)
                if sess.status in WAITING_STATUSES else None
            )
            if decision is not None:
                if legacy_call_id is not None:
                    # A reused provider call ID cannot identify which card the client clicked.
                    inherited_until = next((e.seq for e in reversed(log) if e.type == SESSION_FORKED), -1)
                    matches = pending is not None and pending.info.call_id == legacy_call_id and not any(
                        inherited_until < e.seq < pending.request.seq and e.type == TOOL_APPROVAL
                        and (e.data.get("call_id") or e.data.get("tool_call_id")) == legacy_call_id
                        for e in log
                    )
                else:
                    matches = pending is not None and pending.info.suspension_id == suspension_id
                if not matches or pending is None or pending.info.kind != decision.kind:
                    raise ConflictError("Interaction is no longer active", code="stale_interaction")
                if isinstance(decision, QuestionResolution):
                    validate_question_answers(pending, decision)
            await self._coordinator.check_rate_limit(
                str(user_id), limit=self._settings.rate_limit_per_min, window_s=60
            )
            project = await db.get(Project, sess.project_id)
            if project is None:
                raise NotFoundError("Project not found")
            self._projects.require_active(project)

            user = await db.get(User, user_id)
            user_prefs = dict(user.preferences_json or {}) if user is not None else {}

            project_settings = dict(project.settings_json or {})
            resume = pending if decision is not None else None
            exec_mode = mode_override or sess.mode
            resumed_instruction = False
            if resume is not None:
                boundary = resume.mode_boundary.data
                exec_mode = boundary.get("to_mode") or boundary.get("mode") or sess.mode
                approval_override = resume.turn.data.get("approval_mode")
                prior_rules = {
                    event.data["key"]: event.data for event in _filter_rolled_back(log)
                    if event.type == CONTEXT_INJECTED and event.data.get("source") == "workspace_instruction"
                }
                resumed_instruction = any(not rule.get("revoked") for rule in prior_rules.values())

            approval_mode = resolve_approval_mode(
                approval_override, sess.approval_mode, project_settings, user_prefs
            )
            base_ov = sanitize_model_overrides(sess.model_overrides_json or {})
            req_ov = sanitize_model_overrides(model_overrides or {})
            merged_overrides = {**base_ov, **req_ov}
            if goal_contract is not None:
                merged_overrides["goal_contract"] = dict(goal_contract)
            active_goal_contract = None
            raw_contract = (
                resume.mode_boundary.data.get("goal_contract") if resume is not None
                else merged_overrides.get("goal_contract")
            )
            if raw_contract is not None:
                if not isinstance(raw_contract, dict):
                    raise ValidationError("goal_contract must be an object")
                try:
                    validated_contract = GoalContract.from_dict(raw_contract)
                except (ValueError, TypeError, OverflowError) as exc:
                    raise ValidationError(f"Invalid goal_contract: {exc}") from exc
                if exec_mode == "goal":
                    active_goal_contract = validated_contract
            elif exec_mode == "goal":
                active_goal_contract = GoalContract(objective=sess.title)

            eff_provider = (
                (provider_id or "").strip()
                or (str(api_key_id) if api_key_id else "")
                or str(merged_overrides.get("provider_id") or "").strip()
                or None
            )
            eff_model = (
                (model_id or "").strip()
                or str(merged_overrides.get("model_id") or merged_overrides.get("model") or "").strip()
                or None
            )
            eff_effort = (
                (thinking_effort or "").strip().lower()
                or str(merged_overrides.get("thinking_effort") or "").strip().lower()
                or str(user_prefs.get("default_thinking_effort") or "").strip().lower()
                or None
            )
            if eff_effort not in ("off", "low", "medium", "high"):
                eff_effort = None

            creds = await self._quota.resolve_llm_credentials(
                db,
                user_id,
                provider_id=eff_provider,
                model_id=eff_model,
                api_key_id=api_key_id,
                user_preferences=user_prefs,
                create_missing_quota=False,
            )

            if mode_override and mode_override != sess.mode:
                user_mode_switch_ev = {
                    "from_mode": sess.mode,
                    "to_mode": mode_override,
                    "trigger": "user",
                    "reason": "User switched execution mode",
                    "goal_contract": active_goal_contract.to_dict() if active_goal_contract else None,
                }

            project_id = sess.project_id
            project_rag_enabled = bool(project.rag_enabled)
            preset_id = sess.preset_id

            # Resolve latest per-item fine-grained extensions (Skills, Lorebooks, Presets, MCPs).
            resolved_skills = await self._extensions.resolve_enabled_runtime_skills(db, user_id)
            project_skills = await self._projects.resolve_project_skills(project, user_id)
            project_skill_names = {skill.name for skill in project_skills}
            lore_entries: list[LorebookEntry] = list(
                await self._extensions.resolve_enabled_lorebook_entries(db, user_id)
            )
            cfg_rows = list(
                (
                    await db.execute(
                        select(RuntimeConfig).where(
                            RuntimeConfig.enabled.is_(True),
                            RuntimeConfig.kind.in_(("character", "preset")),
                            or_(
                                RuntimeConfig.owner_id == user_id,
                                RuntimeConfig.is_public.is_(True),
                            ),
                        )
                    )
                )
                .scalars()
                .all()
            )

            # Assemble static prefix from base prompt + enabled skills L1 catalogue + optional preset.
            skills_dir = self._settings.skills_dir or DEFAULT_SKILLS_DIR
            sys_parts = [load_default_system_prompt()]
            snapshot = latest_snapshot(_filter_rolled_back(log))
            if snapshot is None:
                l1_cat = build_l1_catalogue(resolved_skills)
            elif "skills_catalogue" in snapshot.data:
                l1_cat = snapshot.data["skills_catalogue"]
            else:
                # Older snapshots embedded the catalogue directly in the system prompt.
                sections = str(snapshot.data.get("system_prompt") or "").split("\n\n")
                l1_cat = next((part for part in sections if part.startswith("## Available Skills (")), "")
            if l1_cat:
                sys_parts.append(l1_cat)
            effective_skills = [
                *project_skills, *(skill for skill in resolved_skills if skill.name not in project_skill_names),
            ]
            effective_catalogue = build_l1_catalogue(effective_skills)

            mcp_configs = await self._extensions.resolve_enabled_mcp_configs(db, user_id)
            for cfg_row in cfg_rows:
                if preset_id is not None and cfg_row.id == preset_id:
                    if cfg_row.kind == "character":
                        card = parse_character_card_v2(cfg_row.payload or {})
                        sys_parts.append(card.render_static_block())
                        lore_entries.extend(card.lorebook_entries)
                    elif cfg_row.kind == "preset":
                        preset = parse_prompt_preset(cfg_row.payload or {}, fallback_name=cfg_row.name)
                        if preset.system_prefix:
                            sys_parts.append(preset.system_prefix)
                        lore_entries.extend(preset.lorebook_entries)

            system_prompt = "\n\n".join(sys_parts)

            include_rag = bool(project_rag_enabled and self._rag is not None)
            registry = build_runtime_registry(
                include_sandbox=True,
                include_workflow=True,
                include_rag=include_rag,
                include_web=True,
                include_subagent=True,
            )
            persistent = self.persistent_context(user_id, project_id, session_id)
            if delegated_session:
                registry = subagent_tools(registry, include_kb=include_rag)
                system_prompt = subagent_system_prompt(resolve_subagent_role(sess.agent_role) or "explore")
                mcp_configs = []
                hooks = HookBus()
                l1_cat = ""
            else:
                hooks = make_default_hook_bus()
            if not delegated_session and user_prefs.get("memory_enabled", False):
                register_memory_tools(registry, persistent)

            if not delegated_session:
                hooks.on_pre_turn(ContextInjectionEngine(
                    skills_dir=None, skills=effective_skills, lorebook_entries=lore_entries,
                    tail_skill_catalogue=(
                        effective_catalogue or "No skills currently enabled."
                        if effective_catalogue != l1_cat else None
                    ),
                ))
            attach_mode_hooks(hooks, exec_mode, goal_contract=active_goal_contract)
            hooks.on_pre_execute(ApprovalPolicy(approval_mode=approval_mode))

            adapter = self._adapter_for_credentials(creds)
            # Only forward thinking_effort and non-routine overrides to adapter; temp/max_tokens stripped.
            param_overrides: dict[str, Any] = {}
            if eff_effort is not None:
                param_overrides["thinking_effort"] = eff_effort

            pref_max_steps = user_prefs.get("max_steps")
            lease_epoch = sess.lease_epoch + 1

            async def check_lease(locked: Session) -> None:
                if (
                    locked.lease_epoch != lease_epoch or locked.status != "running"
                    or locked.active_turn_id != turn_id
                    or locked.lifecycle != "active"
                    or await self._coordinator.get_turn_owner(sid_str) != owner_token
                ):
                    raise ConflictError("Turn lease is no longer running", code="stale_lease")

            async def guard_parent(tx: AsyncSession) -> None:
                await check_lease(await self._store.lock_session(tx, session_id))

            async def update_child_boundary(
                _tx: AsyncSession, child: Session, events: list[SessionEvent],
            ) -> None:
                if (
                    child.parent_id != session_id or child.parent_turn_id != turn_id
                    or child.parent_lease_epoch != lease_epoch or child.parent_lease_token != owner_token
                    or await self._coordinator.get_turn_owner(sid_str) != owner_token
                ):
                    raise ConflictError("Subagent execution lease changed", code="stale_lease")
                boundary = events[-1]
                if boundary.type == TURN_START:
                    if child.status != "idle" or child.active_turn_id is not None:
                        raise ConflictError("Subagent already has a running turn", code="stale_lease")
                    child.status = "running"
                    child.active_turn_id = boundary.data["turn_id"]
                    child.updated_at = _utcnow()
                elif child.status != "running" or child.active_turn_id is None:
                    raise ConflictError("Subagent execution is no longer running", code="stale_lease")
                elif boundary.type == TURN_END:
                    if boundary.data.get("turn_id") != child.active_turn_id:
                        raise ConflictError("Subagent turn changed", code="stale_lease")
                    child.status = (
                        "error" if boundary.data.get("outcome") in {"failed", "incomplete"} else "idle"
                    )
                    child.active_turn_id = None
                    child.parent_lease_token = None
                    child.updated_at = _utcnow()

            async def publish_tool_files(events: list[SessionEvent]) -> None:
                if any(
                    event.type == TOOL_RESULT and (
                        event.data.get("artifacts")
                        or (
                            not event.data.get("is_error")
                            and (
                                event.data.get("name") in {"write", "edit", "run_python", "run_command"}
                                or (event.data.get("name") == "web_fetch"
                                    and (event.data.get("source") or {}).get("saved_path"))
                            )
                        )
                    )
                    for event in events
                ):
                    try:
                        await self._projects.runtime_files_changed(project_id)
                    except Exception:
                        _logger.exception("Could not publish runtime file changes for %s", project_id)

            async def after_child_append(child: Session, events: list[SessionEvent]) -> None:
                await self._bus.wake_session(child.id)
                if events[-1].type in (TURN_START, TURN_END):
                    await self._bus.session_changed(child, "started" if child.status == "running" else "finished")
                await publish_tool_files(events)

            async def record_authored_rule(path: str, digest: str) -> None:
                async with self._session_factory() as tx:
                    locked_project = await self._projects.lock_project(tx, project_id)
                    self._projects.require_active(locked_project)
                    await guard_parent(tx)
                    locked_project.settings_json = authored_rule_hash(locked_project.settings_json or {}, path, digest)
                    await tx.commit()

            metadata: dict[str, Any] = {
                "approval_mode": approval_mode,
                "skills_dir": str(skills_dir),
                "resolved_skills": resolved_skills,
                "skills_catalogue": l1_cat,
                "auto_compact": bool(user_prefs.get("auto_compact", True)),
                "record_authored_rule": record_authored_rule,
                "workspace_instructions_active": resumed_instruction,
                "resolve_project_skills": persistent.project_skills,
                "allowed_project_skills": project_skill_versions(project_skills),
                **self._quota.web_search_metadata(user_id, user_prefs),
                "child_event_store": self.metered_store(
                    user_id, creds, before_append=guard_parent, on_append=update_child_boundary,
                    after_append=after_child_append,
                ),
            }
            if active_goal_contract is not None:
                metadata["goal_contract"] = active_goal_contract
            if delegated_session:
                metadata = {"approval_mode": "confirm_mutations", "subagent_depth": 1, "auto_compact": False}

            async def update_boundary(
                tx: AsyncSession, locked: Session, events: list[SessionEvent],
            ) -> None:
                await check_lease(locked)
                terminal = events[-1]
                if terminal.type == TURN_END:
                    locked.status = "error" if (
                        terminal.data.get("outcome") in {"failed", "incomplete"}
                        or terminal.data.get("stop_reason") == "error"
                    ) else "idle"
                    locked.active_turn_id = None
                    locked.has_unread = True
                elif not _is_suspension_boundary(terminal):
                    return
                else:
                    locked.status = (
                        "awaiting_input" if events[-2].type == INTERACTION_QUESTION else "awaiting_approval"
                    )
                if _is_suspension_boundary(terminal) and await interrupt_ctrl.is_interrupted():
                    current = find_pending_interaction(
                        sid_str, await self._store.read_in_tx(tx, sid_str), active_turn_id=locked.active_turn_id
                    )
                    if current is not None:
                        events.extend(await self._store.append_many_in_tx(
                            tx, sid_str, current.close_turn("cancelled"), expected_lease_epoch=lease_epoch,
                        ))
                        locked.status = "idle"
                        locked.active_turn_id = None
                locked.mode = ctx.execution_mode
                contract = ctx.metadata.get("goal_contract")
                if isinstance(contract, GoalContract):
                    locked.model_overrides_json = {**locked.model_overrides_json, "goal_contract": contract.to_dict()}
                locked.updated_at = _utcnow()

            async def after_append(locked: Session, events: list[SessionEvent]) -> None:
                await self._bus.wake_session(sid_str)
                if locked.status != "running":
                    reason = "paused" if locked.status in WAITING_STATUSES else (
                        "error" if locked.status == "error" else "finished"
                    )
                    await self._bus.session_changed(locked, reason)
                await publish_tool_files(events)

            ctx = RuntimeContext(
                session_id=sid_str,
                project_id=str(project_id),
                workspace_root=self.workspace_dir(project_id),
                store=self.metered_store(
                    user_id, creds, expected_lease_epoch=lease_epoch, on_append=update_boundary,
                    after_append=after_append,
                ),
                model=adapter,
                tools=registry,
                managed_context=None if delegated_session else persistent.context,
                system_prompt=system_prompt,
                execution_mode=exec_mode,
                runtime_mode=RuntimeMode.LIVE,
                max_steps=pref_max_steps,
                model_overrides=param_overrides,
                sandbox=None if delegated_session else self._build_sandbox(project_id),
                retriever=self._rag if include_rag else None,
                interrupt=interrupt_ctrl,
                max_workspace_bytes=self._settings.max_workspace_bytes,
                step_timeout_s=self._settings.step_timeout_s,
                turn_timeout_s=self._settings.turn_timeout_s,
                max_retry_after_s=self._settings.llm_max_retry_after_s,
                llm_call_admission=None if creds.is_byok else partial(self.admit_platform_call, user_id),
                hooks=hooks,
                metadata=metadata,
            )
            persistent.ctx = ctx
            entries: list[tuple[str, dict[str, Any]]] = []
            if resume is not None and decision is not None:
                payload = decision.payload.model_dump() if decision.payload else None
                entries.append(resume.settled(decision.resolution, payload))
                turn_id = resume.info.turn_id
            else:
                if pending is not None:
                    entries.extend(pending.close_turn("superseded"))
                turn_id = uuid.uuid4().hex
                previous = mode_epoch_events(log) if user_mode_switch_ev else []
                start_entries = turn_start_entries(
                    ctx, hooks, turn_id, content or "", attachments=attachments,
                    mode_change=user_mode_switch_ev,
                    previous_epoch_id=previous[0].data.get("mode_epoch_id") if previous else None,
                )
                entries.extend(start_entries)

            metadata["child_session_creator"] = self._make_child_session_creator(
                user_id=user_id, project_id=project_id, parent_session_id=session_id,
                parent_turn_id=turn_id, parent_lease_epoch=lease_epoch, parent_lease_token=owner_token,
                guard_parent=guard_parent,
                model_selection={"provider_id": creds.provider_id, "model_id": creds.model_id,
                                 **({"thinking_effort": eff_effort} if eff_effort is not None else {})},
            )
            if not creds.is_byok:
                metadata["subagent_group_admission"] = partial(self.admit_subagent_group, user_id)
            await db.rollback()
            project = await self._projects.lock_project(db, project_id)
            self._projects.require_active(project)
            sess = await self._store.lock_session(db, session_id)
            if sess.lifecycle != "active":
                raise ConflictError("Session is unavailable", code="resource_draining")
            if (
                sess.lease_epoch != original_epoch or sess.status != original_status
                or sess.updated_at != original_updated_at
                or await self._store.last_seq(db, session_id) != cursor
            ):
                raise ConflictError("Session changed during turn preparation", code="stale_interaction")
            if (
                sess.status == "running"
                or (sess.parent_lease_token is not None and await execution_is_live(db, sess, self._coordinator))
                or not await self._acquire_execution(sid_str, handle)
            ):
                raise ConflictError("Session already has an active running turn")
            merged_overrides.update(provider_id=creds.provider_id, model_id=creds.model_id, model=creds.model_id)
            if eff_effort is not None:
                merged_overrides["thinking_effort"] = eff_effort
            sess.model_overrides_json = merged_overrides
            if initial_request and not sess.title_locked and decision is None:
                sess.title = fallback_title(initial_request)
            sess.status = "running"
            sess.mode = exec_mode
            sess.active_turn_id = turn_id
            sess.lease_epoch = lease_epoch
            sess.parent_lease_token = None
            sess.has_unread = False
            sess.updated_at = _utcnow()
            written = await self._store.append_many_in_tx(db, sid_str, entries)
            await db.commit()

        if resume is not None and decision is not None:
            gen = resume_turn(
                ctx, resume.info.call_id, decision.resolution == "approved",
                interaction_seq=resume.request.seq, resolution=decision.resolution, payload=payload,
                reason=(payload or {}).get("reason", ""),
            )
        else:
            gen = run_turn(ctx, content or "", started=written[-len(start_entries):])

        async def record_discovery_usage(data: dict) -> None:
            # Meter the auxiliary request without appending anything to the conversation.
            async with self._session_factory() as tx:
                await self._quota.record_usage(tx, session_id, data, user_id=user_id, is_byok=creds.is_byok)
                await tx.commit()

        async def polish_title() -> None:
            async with asyncio.timeout(6), ctx.admit_llm_call():
                title, result = await request_title(ctx, initial_request or "")
                await record_discovery_usage(make_llm_usage_data(
                    result, model_id=ctx.model.model_id, turn_id=turn_id, purpose="title",
                ))
            if title:
                await self._save_polished_title(session_id, fallback_title(initial_request or ""), title)

        handle.anchor_seq = written[-1].seq
        await self._run_background(
            session_id=session_id, ctx=ctx, event_stream=gen, mcp_configs=mcp_configs,
            handle=handle, ready=ready, turn_id=turn_id, cursor=cursor, admitted=sess,
            discovery=partial(persistent.discover, turn_id, record_discovery_usage)
            if not delegated_session and user_prefs.get("memory_enabled", False) and user_prefs.get("memory_auto_suggest", False) else None,
            title_polish=polish_title if initial_request and self._settings.session_title_polish else None,
        )

    async def _save_polished_title(self, session_id: uuid.UUID, expected_title: str, title: str) -> None:
        async with self._session_factory() as db:
            session = await self._store.lock_session(db, session_id)
            if session.title_locked or session.title != expected_title or session.lifecycle != "active":
                return
            await db.execute(update(Session).where(Session.id == session_id)
                             .values(title=title, updated_at=Session.updated_at).execution_options(synchronize_session=False))
            await db.commit()
            await db.refresh(session, ["title", "updated_at"])
            await self._bus.session_changed(session, "title_polished")

    def _monitor_lease(self, session_id: uuid.UUID, handle: TurnExecution) -> tuple[asyncio.Task, ...]:
        sid = str(session_id)
        ttl = self._settings.turn_lock_ttl_seconds
        owner_token = handle.owner_token

        async def heartbeat() -> None:
            while True:
                await asyncio.sleep(ttl / 6)
                try:
                    async with asyncio.timeout(min(ttl / 3, 5)):
                        if await self._coordinator.renew_turn_lock(sid, owner_token, ttl_s=ttl):
                            continue
                except Exception:
                    _logger.exception("Turn heartbeat failed for %s", sid)
                handle.lease_lost = True
                handle.cancel("lease_lost")
                return

        async def watch_deletion() -> None:
            loop = asyncio.get_running_loop()
            presence_ttl = max(30, ttl)
            renew_at = loop.time() + presence_ttl / 6
            while True:
                await asyncio.sleep(0.1)
                try:
                    async with asyncio.timeout(2):
                        if handle.presence_attempted and loop.time() >= renew_at:
                            if not await self._coordinator.renew_work(
                                f"turn:{sid}", owner_token, presence_ttl,
                            ):
                                handle.lease_lost = True
                                handle.cancel("lease_lost")
                                return
                            renew_at = loop.time() + presence_ttl / 6
                        if handle.hard_cancelled:
                            continue
                        if await self._coordinator.has_interrupt(f"{sid}:{owner_token}"):
                            handle.cancel("resource_deleting")
                            return
                        if not await self._coordinator.has_interrupt(sid):
                            continue
                    async with self._session_factory() as db:
                        deleting = await db.scalar(select(Session.id).join(Project).where(
                            Session.id == session_id,
                            or_(Session.lifecycle == "deleting", Project.lifecycle == "deleting"),
                        ))
                    if deleting is not None:
                        handle.cancel("resource_deleting")
                except Exception:
                    _logger.exception("Could not check deletion signal for %s", sid)

        return asyncio.create_task(heartbeat()), asyncio.create_task(watch_deletion())

    @staticmethod
    async def _stop_monitors(sid: str, tasks: tuple[asyncio.Task, ...]) -> None:
        try:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        except (Exception, asyncio.CancelledError):
            _logger.exception("Could not stop turn monitors for %s", sid)

    async def _run_background(
        self,
        *,
        session_id: uuid.UUID,
        ctx: RuntimeContext,
        event_stream: AsyncIterator[SessionEvent],
        mcp_configs: list[MCPServerConfig],
        handle: TurnExecution,
        ready: asyncio.Future[int],
        turn_id: str,
        cursor: int,
        admitted: Session,
        discovery: Callable[[], Awaitable[None]] | None = None,
        title_polish: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        sid = str(session_id)
        mcp_stack = AsyncExitStack()
        owner_token = handle.owner_token

        background = self._monitor_lease(session_id, handle)
        try:
            await self._bus.session_changed(admitted, "started")
            await self._bus.wake_session(sid)
            ready.set_result(cursor)
            async with aclosing(event_stream):
                for index, config in enumerate(mcp_configs):
                    if await ctx.interrupt.is_requested():
                        break
                    bridge = MCPBridge()
                    connected = False
                    error = None
                    try:
                        await bridge.connect_interruptibly(config, ctx.tools, ctx.interrupt)
                        mcp_stack.push_async_callback(bridge.close_safely)
                        connected = True
                    except OperationInterrupted:
                        break
                    except (Exception, asyncio.CancelledError) as exc:
                        error = exc
                    finally:
                        if not connected:
                            await bridge.close_safely()
                    if error is not None:
                        if isinstance(error, asyncio.CancelledError):
                            if not bridge.close_error_code or asyncio.current_task().cancelling():
                                raise error
                            code = bridge.close_error_code
                        else:
                            code = mcp_error_code(error)
                        _logger.warning(
                            "MCP setup failed: session=%s server_index=%s transport=%s stage=%s code=%s",
                            sid, index, config.transport, bridge.stage, code,
                        )
                async for event in event_stream:
                    if event.type == TURN_END and event.data.get("outcome") == "completed":
                        for operation, purpose in ((discovery, "Memory discovery"), (title_polish, "Session title")):
                            if operation is not None:
                                task = asyncio.create_task(self._run_auxiliary(operation, purpose))
                                self._memory_tasks.add(task)
                                task.add_done_callback(self._memory_tasks.discard)
        except (ConflictError, NotFoundError):
            handle.lease_lost = True
            handle.interrupt.request("lease_lost")
        except Exception:
            _logger.exception("Unhandled runtime error for %s", sid)
        finally:
            # The lease is kept while MCP and the runtime unwind. The terminal append is fenced.
            try:
                await mcp_stack.aclose()
            except (Exception, asyncio.CancelledError):
                _logger.exception("Could not close MCP connections for %s", sid)
            await self._stop_monitors(sid, background)
            try:
                async with self._session_factory() as db:
                    sess = await db.get(Session, session_id)
                    needs_terminal = sess is not None and sess.status == "running" and sess.lifecycle == "active"
                if needs_terminal and await self._coordinator.get_turn_owner(sid) == owner_token:
                    interrupted = handle.interrupt.is_set() and not handle.lease_lost
                    await ctx.store.append_many(sid, [
                        (AGENT_INTERRUPT if interrupted else AGENT_ERROR, {
                            "stage": "runtime", "turn_id": turn_id,
                            "reason": handle.interrupt.reason if interrupted else "runtime_error",
                            "message": "Turn stopped before completion",
                        }),
                        (TURN_END, {
                            "turn_id": turn_id, "outcome": "interrupted" if interrupted else "failed",
                            "stop_reason": "interrupted" if interrupted else "error",
                        }),
                    ])
            except (ConflictError, NotFoundError):
                pass
            except (Exception, asyncio.CancelledError):
                _logger.exception("Could not persist turn failure for %s", sid)

    @staticmethod
    async def _run_auxiliary(operation: Callable[[], Awaitable[None]], purpose: str) -> None:
        try:
            async with asyncio.timeout(12):
                await operation()
        except Exception as exc:
            _logger.info("%s did not finish (%s)", purpose, type(exc).__name__)

    async def start_turn(
        self,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        content: str,
        attachments: list[dict[str, Any]] | None = None,
        mode: str | None = None,
        approval_mode: ApprovalMode | None = None,
        provider_id: str | None = None,
        model_id: str | None = None,
        thinking_effort: str | None = None,
        model_overrides: dict[str, Any] | None = None,
        api_key_id: uuid.UUID | None = None,
        goal_contract: dict[str, Any] | None = None,
    ) -> int:
        """Spawn detached background turn task and return pre-turn latest seq for SSE cursor."""
        parsed_mode, clean_content = _parse_slash_mode(content, mode)
        return await self._prepare_turn(
            user_id=user_id,
            session_id=session_id,
            content=clean_content,
            attachments=attachments,
            mode_override=parsed_mode,
            approval_override=approval_mode,
            provider_id=provider_id,
            model_id=model_id,
            thinking_effort=thinking_effort,
            model_overrides=model_overrides,
            api_key_id=api_key_id,
            goal_contract=goal_contract,
        )

    async def resolve_interaction(
        self, *, user_id: uuid.UUID, session_id: uuid.UUID, suspension_id: str,
        decision: ApprovalResolution | QuestionResolution,
    ) -> int:
        return await self._prepare_turn(
            user_id=user_id, session_id=session_id, suspension_id=suspension_id, decision=decision,
        )

    async def start_resume(
        self,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        call_id: str,
        approved: bool,
        reason: str = "",
    ) -> int:
        return await self._prepare_turn(
            user_id=user_id, session_id=session_id, legacy_call_id=call_id,
            decision=ApprovalResolution(
                kind="approval", resolution="approved" if approved else "denied",
                payload=ApprovalResolutionPayload(reason=reason) if reason else None,
            ),
        )

    async def stream_sse(
        self, session_id: uuid.UUID, *, after_seq: int = -1, stop_at_pause: bool = False,
    ) -> AsyncIterator[str]:
        """Replay committed pages. Notifications only wake the cursor reader."""
        last_sent_seq = after_seq
        anchor = final_seq = None
        async with self._bus.session_subscription(session_id) as wake:
            while True:
                wake.clear()
                page = await self._store.stream_page(session_id, last_sent_seq)
                if final_seq is None or (not page and last_sent_seq < final_seq):
                    state = await self._store.stream_attempt(
                        session_id, after_seq, first=stop_at_pause, anchor_seq=anchor,
                    )
                    if state is None:
                        return
                    anchor, final_seq, status = state
                for event in page:
                    if final_seq is not None and event.seq > final_seq:
                        break
                    last_sent_seq = event.seq
                    yield _format_sse(event)
                if final_seq is not None and last_sent_seq >= final_seq:
                    handle = self._executions.get(str(session_id))
                    cleanup_task = handle.task if handle is not None and handle.anchor_seq == anchor else None
                    if cleanup_task is not None and not cleanup_task.done():
                        await asyncio.wait({cleanup_task}, timeout=self._heartbeat_s)
                        if not cleanup_task.done():
                            yield ": ping\n\n"
                            continue
                    yield "data: [DONE]\n\n"
                    return
                if page:
                    continue
                if status != "running" and anchor is None:
                    yield "data: [DONE]\n\n"
                    return
                try:
                    await asyncio.wait_for(wake.wait(), timeout=self._heartbeat_s)
                except TimeoutError:
                    if self.reconcile is not None and await self._coordinator.get_turn_owner(str(session_id)) is None:
                        await self.reconcile(session_id)
                    yield ": ping\n\n"

    async def shutdown(self) -> None:
        handles = list(self._executions.values())
        for handle in handles:
            handle.cancel("server_shutdown")
        tasks = [handle.task for handle in handles if handle.task is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        discoveries = list(self._memory_tasks)
        for task in discoveries:
            task.cancel()
        if discoveries:
            await asyncio.gather(*discoveries, return_exceptions=True)
