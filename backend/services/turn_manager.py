"""Background asyncio.Task turn runner with dual-protocol adapters, mode sync, and fine-grained extensions."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, aclosing
from datetime import datetime, timezone
from functools import partial
from typing import TYPE_CHECKING, Any

import httpx
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.core.config import Settings
from backend.core.errors import ConflictError, NotFoundError, ValidationError
from backend.core.redis import CoordinationBackend
from backend.models import Project, RuntimeConfig, Session, User
from backend.reverie_runtime.context import RuntimeContext, RuntimeMode
from backend.reverie_runtime.context_engine import (
    DEFAULT_SKILLS_DIR,
    ContextInjectionEngine,
    LorebookEntry,
    build_l1_catalogue,
    parse_character_card_v2,
    parse_prompt_preset,
)
from backend.reverie_runtime.events import (
    AGENT_ERROR,
    INTERACTION_QUESTION,
    SESSION_FORKED,
    SESSION_START,
    STEP_END,
    TOOL_APPROVAL,
    TURN_END,
    SessionEvent,
)
from backend.reverie_runtime.llm import AnthropicCompatibleAdapter, OpenAICompatibleAdapter
from backend.reverie_runtime.loop import (
    GoalContract,
    InterruptController,
    attach_mode_hooks,
    compose_mode_system_prompt,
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
from backend.reverie_runtime.tools.mcp_bridge import mcp_error_code
from backend.schemas.sessions import ApprovalResolution, ApprovalResolutionPayload, QuestionResolution
from backend.services.extension_service import ExtensionService
from backend.services.interactions import (
    WAITING_STATUSES,
    find_pending_interaction,
    validate_question_answers,
)
from backend.services.pg_event_store import PgEventStore
from backend.services.project_service import ProjectService
from backend.services.quota_service import QuotaService, ResolvedLLMCredentials
from backend.services.session_service import resolve_approval_mode, sanitize_model_overrides

if TYPE_CHECKING:
    from backend.services.rag_service import RAGService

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
    return f"data: {payload}\n\n"


def _is_suspension_boundary(event: SessionEvent) -> bool:
    return event.type == STEP_END and bool(event.data.get("suspended"))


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
        extension_service: ExtensionService | None = None,
        rag_service: RAGService | None = None,
        http_client: httpx.AsyncClient | None = None,
        model_factory: ModelFactory | None = None,
        heartbeat_interval_s: float = 15.0,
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
        self._model_factory = model_factory or _default_model_factory
        self._heartbeat_s = heartbeat_interval_s
        self._worker_id = f"worker-{uuid.uuid4().hex[:8]}"

        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._interrupts: dict[str, InterruptController] = {}
        self._subscribers: dict[str, list[asyncio.Queue[SessionEvent | None]]] = defaultdict(list)

    def is_running_locally(self, session_id: str) -> bool:
        task = self._tasks.get(session_id)
        return task is not None and not task.done()

    def workspace_dir(self, project_id: uuid.UUID):
        return self._projects.workspace_dir(project_id)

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
        return self._model_factory(creds, self._http_client), creds

    def metered_store(
        self, user_id: uuid.UUID, creds: ResolvedLLMCredentials, *,
        expected_lease_epoch: int | None = None,
        on_append: Callable[[AsyncSession, Session, list[SessionEvent]], Awaitable[None]] | None = None,
    ) -> PgEventStore:
        record = partial(self._quota.record_usage, user_id=user_id, is_byok=creds.is_byok)
        return PgEventStore(
            self._session_factory, record_usage=record,
            expected_lease_epoch=expected_lease_epoch, on_append=on_append,
        )

    async def request_interrupt(self, session_id: str, *, user_id: uuid.UUID | None = None) -> bool:
        async with self._session_factory() as db:
            sess = await self._store.lock_session(db, session_id)
            if user_id is not None and sess.user_id != user_id:
                raise NotFoundError("Session not found")
            if sess.status in WAITING_STATUSES:
                log = await self._store.read_in_tx(db, session_id)
                pending = find_pending_interaction(session_id, log, active_turn_id=sess.active_turn_id)
                if pending is None:
                    return False
                events = await self._store.append_many_in_tx(db, session_id, pending.close_turn("cancelled"))
                sess.status = "idle"
                sess.active_turn_id = None
                sess.updated_at = _utcnow()
                await db.commit()
                for event in events:
                    self._broadcast(session_id, event)
                return True
            if sess.status != "running":
                return False
            await self._coordinator.publish_interrupt(session_id)
            ctrl = self._interrupts.get(session_id)
            if ctrl is not None:
                ctrl.trigger("user_requested")
            return True

    def _broadcast(self, session_id: str, item: SessionEvent | None) -> None:
        queues = list(self._subscribers.get(session_id, []))
        for q in queues:
            try:
                q.put_nowait(item)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(item)
                except asyncio.QueueEmpty:
                    pass

    def _build_sandbox(self, project_id: uuid.UUID) -> Sandbox:
        ws = self._projects.workspace_dir(project_id)
        if self._settings.effective_sandbox_mode == "worker":
            return SandboxWorkerClient(
                socket_path=self._settings.sandbox_socket_path,
                workspace_root=ws,
                project_id=str(project_id),
            )
        return LocalRestrictedSandbox(ws)

    def _make_child_session_creator(
        self, *, user_id: uuid.UUID, project_id: uuid.UUID, parent_session_id: uuid.UUID
    ):
        async def _create_child(agent_role: str, title_hint: str) -> str:
            async with self._session_factory() as db:
                child = Session(
                    project_id=project_id,
                    user_id=user_id,
                    parent_id=parent_session_id,
                    title=f"[{agent_role}] {title_hint[:80]}",
                    mode="standard",
                    status="idle",
                    agent_role=agent_role,
                )
                db.add(child)
                await db.commit()
                await db.refresh(child)
                child_id = str(child.id)
            await self._store.append(
                child_id,
                SESSION_START,
                {
                    "mode": "standard",
                    "project_id": str(project_id),
                    "parent_id": str(parent_session_id),
                    "agent_role": agent_role,
                },
            )
            return child_id

        return _create_child

    async def _prepare_turn(
        self,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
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
    ) -> int:
        sid_str = str(session_id)
        owner_token = f"{self._worker_id}:{uuid.uuid4().hex}"
        user_mode_switch_ev: dict[str, Any] | None = None
        async with self._session_factory() as db:
            sess = await self._store.lock_session(db, session_id)
            if sess.user_id != user_id:
                raise NotFoundError("Session not found")

            log = await self._store.read_in_tx(db, sid_str)
            cursor = log[-1].seq if log else -1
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
            elif sess.status == "running" and await self._coordinator.get_turn_owner(sid_str) is not None:
                raise ConflictError("Session already has an active running turn")
            if sess.lifecycle != "active":
                raise ConflictError("Session is unavailable")

            await self._coordinator.check_rate_limit(
                str(user_id), limit=self._settings.rate_limit_per_min, window_s=60
            )
            project = await db.get(Project, sess.project_id)
            if project is None:
                raise NotFoundError("Project not found")

            user = await db.get(User, user_id)
            user_prefs = dict(user.preferences_json or {}) if user is not None else {}

            project_settings = dict(project.settings_json or {})
            resume = pending if decision is not None else None
            exec_mode = mode_override or sess.mode
            if resume is not None:
                boundary = resume.mode_boundary.data
                exec_mode = boundary.get("to_mode") or boundary.get("mode") or sess.mode
                approval_override = resume.turn.data.get("approval_mode")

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

            interrupt_ctrl = InterruptController(
                external_check=lambda: self._coordinator.has_interrupt(sid_str)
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

            system_prompt = compose_mode_system_prompt(
                "\n\n".join(sys_parts),
                exec_mode,
                goal_contract=active_goal_contract,
            )

            include_rag = bool(project_rag_enabled and self._rag is not None)
            registry = build_runtime_registry(
                include_sandbox=True,
                include_workflow=True,
                include_rag=include_rag,
                include_web=True,
                include_subagent=True,
            )

            hooks = make_default_hook_bus()
            context_injector = ContextInjectionEngine(
                skills_dir=None, skills=resolved_skills, lorebook_entries=lore_entries,
            )
            hooks.on_pre_turn(context_injector)
            attach_mode_hooks(hooks, exec_mode, goal_contract=active_goal_contract)
            hooks.on_pre_execute(ApprovalPolicy(approval_mode=approval_mode))

            adapter = self._model_factory(creds, self._http_client)
            # Only forward thinking_effort and non-routine overrides to adapter; temp/max_tokens stripped.
            param_overrides: dict[str, Any] = {}
            if eff_effort is not None:
                param_overrides["thinking_effort"] = eff_effort

            pref_max_steps = user_prefs.get("max_steps")
            metadata: dict[str, Any] = {
                "approval_mode": approval_mode,
                "skills_dir": str(skills_dir),
                "resolved_skills": resolved_skills,
                "skills_catalogue": l1_cat,
                "auto_compact": bool(user_prefs.get("auto_compact", True)),
                **self._quota.web_search_metadata(user_id, user_prefs),
                "child_event_store": self.metered_store(user_id, creds),
                "child_session_creator": self._make_child_session_creator(
                    user_id=user_id, project_id=project_id, parent_session_id=session_id
                ),
            }
            if active_goal_contract is not None:
                metadata["goal_contract"] = active_goal_contract

            lease_epoch = sess.lease_epoch + 1

            async def park_session(
                tx: AsyncSession, locked: Session, events: list[SessionEvent],
            ) -> None:
                if locked.status != "running":
                    raise ConflictError("Turn lease is no longer running", code="stale_lease")
                if not _is_suspension_boundary(events[-1]):
                    return
                locked.status = (
                    "awaiting_input" if events[-2].type == INTERACTION_QUESTION else "awaiting_approval"
                )
                if await interrupt_ctrl.is_interrupted():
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
                # The session row still excludes another admission until the pause is committed.
                await self._coordinator.release_turn_lock(sid_str, owner_token)

            ctx = RuntimeContext(
                session_id=sid_str,
                project_id=str(project_id),
                workspace_root=self._projects.workspace_dir(project_id),
                store=self.metered_store(
                    user_id, creds, expected_lease_epoch=lease_epoch, on_append=park_session,
                ),
                model=adapter,
                tools=registry,
                system_prompt=system_prompt,
                execution_mode=exec_mode,
                runtime_mode=RuntimeMode.LIVE,
                max_steps=pref_max_steps,
                model_overrides=param_overrides,
                sandbox=self._build_sandbox(project_id),
                retriever=self._rag if include_rag else None,
                interrupt=interrupt_ctrl,
                max_workspace_bytes=self._settings.max_workspace_bytes,
                step_timeout_s=self._settings.step_timeout_s,
                turn_timeout_s=self._settings.turn_timeout_s,
                hooks=hooks,
                metadata=metadata,
            )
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

            if not await self._coordinator.acquire_turn_lock(
                sid_str, owner_token, ttl_s=self._settings.turn_lock_ttl_seconds
            ):
                raise ConflictError("Session already has an active running turn")
            try:
                await self._coordinator.clear_interrupt(sid_str)
                merged_overrides.update(provider_id=creds.provider_id, model_id=creds.model_id, model=creds.model_id)
                if eff_effort is not None:
                    merged_overrides["thinking_effort"] = eff_effort
                sess.model_overrides_json = merged_overrides
                sess.status = "running"
                sess.mode = exec_mode
                sess.active_turn_id = turn_id
                sess.lease_epoch = lease_epoch
                sess.has_unread = False
                sess.updated_at = _utcnow()
                written = await self._store.append_many_in_tx(db, sid_str, entries)
                await db.commit()
            except BaseException:
                await self._coordinator.release_turn_lock(sid_str, owner_token)
                raise

        if resume is not None and decision is not None:
            gen = resume_turn(
                ctx, resume.info.call_id, decision.resolution == "approved",
                interaction_seq=resume.request.seq, resolution=decision.resolution, payload=payload,
                reason=(payload or {}).get("reason", ""),
            )
        else:
            gen = run_turn(ctx, content or "", started=written[-len(start_entries):])
        self._interrupts[sid_str] = interrupt_ctrl
        self._tasks[sid_str] = asyncio.create_task(self._run_background(
            session_id=session_id, ctx=ctx, event_stream=gen, mcp_configs=mcp_configs,
            owner_token=owner_token, lease_epoch=lease_epoch, turn_id=turn_id,
        ))
        return cursor

    async def _run_background(
        self,
        *,
        session_id: uuid.UUID,
        ctx: RuntimeContext,
        event_stream: AsyncIterator[SessionEvent],
        mcp_configs: list[MCPServerConfig],
        owner_token: str,
        lease_epoch: int,
        turn_id: str,
    ) -> None:
        sid_str = str(session_id)
        mcp_stack = AsyncExitStack()
        final_status = "idle"
        saw_error = False

        async def _lock_heartbeat() -> None:
            while True:
                await asyncio.sleep(max(10.0, self._settings.turn_lock_ttl_seconds / 6.0))
                if not await self._coordinator.renew_turn_lock(
                    sid_str, owner_token, ttl_s=self._settings.turn_lock_ttl_seconds
                ):
                    return

        hb_task = asyncio.create_task(_lock_heartbeat())
        try:
            async with aclosing(event_stream):
                for index, config in enumerate(mcp_configs):
                    if ctx.interrupt and await ctx.interrupt.is_requested():
                        break
                    bridge = MCPBridge()
                    connected = False
                    error = None
                    try:
                        await bridge.connect_and_register(config, ctx.tools)
                        mcp_stack.push_async_callback(bridge.close_safely)
                        connected = True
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
                            sid_str, index, config.transport, bridge.stage, code,
                        )
                async for ev in event_stream:
                    if ev.type == AGENT_ERROR:
                        saw_error = True
                    elif ev.type == TURN_END:
                        saw_error = ev.data.get("outcome") == "failed" or ev.data.get("stop_reason") == "error"
                    self._broadcast(sid_str, ev)
            if saw_error:
                final_status = "error"
        except Exception as exc:
            final_status = "error"
            try:
                ev_err = await ctx.store.append(
                    sid_str, AGENT_ERROR,
                    {"stage": "runtime", "message": f"Unhandled runtime error: {exc}", "turn_id": turn_id},
                )
            except (ConflictError, NotFoundError):
                pass
            else:
                self._broadcast(sid_str, ev_err)
        finally:
            hb_task.cancel()
            try:
                await asyncio.gather(hb_task, return_exceptions=True)
                await mcp_stack.aclose()
            finally:
                try:
                    async with self._session_factory() as db:
                        sess = await self._store.lock_session(db, session_id)
                        if sess.lease_epoch == lease_epoch and sess.status == "running":
                            sess.status = final_status
                            sess.active_turn_id = None
                            sess.mode = ctx.execution_mode
                            contract = ctx.metadata.get("goal_contract")
                            if isinstance(contract, GoalContract):
                                sess.model_overrides_json = {
                                    **sess.model_overrides_json, "goal_contract": contract.to_dict(),
                                }
                            sess.has_unread = True
                            sess.updated_at = _utcnow()
                            await self._coordinator.release_turn_lock(sid_str, owner_token)
                            await db.commit()
                except NotFoundError:
                    pass
                finally:
                    try:
                        await self._coordinator.release_turn_lock(sid_str, owner_token)
                    finally:
                        if self._tasks.get(sid_str) is asyncio.current_task():
                            self._interrupts.pop(sid_str, None)
                            self._tasks.pop(sid_str, None)
                            self._broadcast(sid_str, None)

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
        """Subscribe to a session with gapless ``after_seq`` replay and 15s keepalive pings."""
        sid_str = str(session_id)
        queue: asyncio.Queue[SessionEvent | None] = asyncio.Queue(maxsize=256)
        self._subscribers[sid_str].append(queue)
        last_sent_seq = after_seq

        try:
            completed = False
            while True:
                # The queue signals that committed events are available.
                tail = await self._store.read(sid_str, after_seq=last_sent_seq)
                for event in tail:
                    last_sent_seq = event.seq
                    yield _format_sse(event)
                    if stop_at_pause and _is_suspension_boundary(event):
                        yield "data: [DONE]\n\n"
                        return
                if completed or (tail and _is_suspension_boundary(tail[-1])):
                    break
                if not self.is_running_locally(sid_str):
                    completed = True
                    continue
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=self._heartbeat_s)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                completed = item is None
                while item is not None and not queue.empty():
                    item = queue.get_nowait()
                    completed = item is None
            yield "data: [DONE]\n\n"
        finally:
            subs = self._subscribers.get(sid_str)
            if subs and queue in subs:
                subs.remove(queue)
                if not subs:
                    self._subscribers.pop(sid_str, None)

    async def shutdown(self) -> None:
        for _sid, ctrl in list(self._interrupts.items()):
            ctrl.trigger("server_shutdown")
        tasks = list(self._tasks.values())
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
