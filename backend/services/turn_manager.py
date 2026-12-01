"""Background asyncio.Task turn runner with dual-protocol adapters, mode sync, and fine-grained extensions."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Callable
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
    MODE_CHANGED,
    SESSION_START,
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
from backend.reverie_runtime.protocols import ModelAdapter, Sandbox
from backend.reverie_runtime.sandbox import LocalRestrictedSandbox, SandboxWorkerClient
from backend.reverie_runtime.session.projection import _filter_rolled_back, latest_snapshot
from backend.reverie_runtime.tools import (
    ApprovalPolicy,
    MCPBridge,
    MCPServerConfig,
    build_runtime_registry,
)
from backend.services.extension_service import ExtensionService
from backend.services.pg_event_store import PgEventStore
from backend.services.project_service import ProjectService
from backend.services.quota_service import QuotaService, ResolvedLLMCredentials
from backend.services.session_service import sanitize_model_overrides

if TYPE_CHECKING:
    from backend.services.rag_service import RAGService

ModelFactory = Callable[[ResolvedLLMCredentials, httpx.AsyncClient | None], ModelAdapter]

_SLASH_MODE_RE = re.compile(r"^\s*/(plan|goal|standard)(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)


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

    def metered_store(self, user_id: uuid.UUID, creds: ResolvedLLMCredentials) -> PgEventStore:
        record = partial(self._quota.record_usage, user_id=user_id, is_byok=creds.is_byok)
        return PgEventStore(self._session_factory, record_usage=record)

    async def request_interrupt(self, session_id: str) -> bool:
        await self._coordinator.publish_interrupt(session_id)
        ctrl = self._interrupts.get(session_id)
        if ctrl is not None:
            ctrl.trigger("user_requested")
            return True
        return self.is_running_locally(session_id)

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
        mode_override: str | None = None,
        provider_id: str | None = None,
        model_id: str | None = None,
        thinking_effort: str | None = None,
        model_overrides: dict[str, Any] | None = None,
        api_key_id: uuid.UUID | None = None,
        goal_contract: dict[str, Any] | None = None,
    ) -> tuple[RuntimeContext, MCPBridge, dict[str, Any] | None]:
        await self._coordinator.check_rate_limit(
            str(user_id), limit=self._settings.rate_limit_per_min, window_s=60
        )

        sid_str = str(session_id)
        user_mode_switch_ev: dict[str, Any] | None = None
        async with self._session_factory() as db:
            sess = await db.get(Session, session_id)
            if sess is None or sess.user_id != user_id:
                raise NotFoundError("Session not found")

            project = await db.get(Project, sess.project_id)
            if project is None:
                raise NotFoundError("Project not found")

            user = await db.get(User, user_id)
            user_prefs = dict(user.preferences_json or {}) if user is not None else {}

            base_ov = sanitize_model_overrides(sess.model_overrides_json or {})
            req_ov = sanitize_model_overrides(model_overrides or {})
            merged_overrides = {**base_ov, **req_ov}
            if goal_contract is not None:
                merged_overrides["goal_contract"] = dict(goal_contract)
            active_goal_contract = None
            raw_contract = merged_overrides.get("goal_contract")
            if raw_contract is not None:
                if not isinstance(raw_contract, dict):
                    raise ValidationError("goal_contract must be an object")
                try:
                    validated_contract = GoalContract.from_dict(raw_contract)
                except (ValueError, TypeError, OverflowError) as exc:
                    raise ValidationError(f"Invalid goal_contract: {exc}") from exc
                if (mode_override or sess.mode) == "goal":
                    active_goal_contract = validated_contract
            elif (mode_override or sess.mode) == "goal":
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
            )

            acquired = await self._coordinator.acquire_turn_lock(
                sid_str, self._worker_id, ttl_s=self._settings.turn_lock_ttl_seconds
            )
            if not acquired:
                raise ConflictError("Session already has an active running turn")

            prev_mode = sess.mode
            if mode_override and mode_override != prev_mode:
                sess.mode = mode_override
                user_mode_switch_ev = {
                    "from_mode": prev_mode,
                    "to_mode": mode_override,
                    "trigger": "user",
                    "reason": "User switched execution mode",
                    "goal_contract": active_goal_contract.to_dict() if active_goal_contract else None,
                }
            elif mode_override:
                sess.mode = mode_override

            merged_overrides["provider_id"] = creds.provider_id
            merged_overrides["model_id"] = creds.model_id
            merged_overrides["model"] = creds.model_id
            if eff_effort is not None:
                merged_overrides["thinking_effort"] = eff_effort
            sess.model_overrides_json = merged_overrides
            sess.status = "running"
            sess.has_unread = False
            sess.updated_at = _utcnow()
            await db.commit()

            project_id = sess.project_id
            project_rag_enabled = bool(project.rag_enabled)
            project_settings = dict(project.settings_json or {})
            exec_mode = sess.mode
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
                            RuntimeConfig.kind.in_(("character", "preset", "mcp_server")),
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

        await self._coordinator.clear_interrupt(sid_str)
        interrupt_ctrl = InterruptController(
            external_check=lambda: self._coordinator.has_interrupt(sid_str)
        )
        self._interrupts[sid_str] = interrupt_ctrl

        # Assemble static prefix from base prompt + enabled skills L1 catalogue + optional preset.
        skills_dir = self._settings.skills_dir or DEFAULT_SKILLS_DIR
        sys_parts = [load_default_system_prompt()]
        snapshot = latest_snapshot(_filter_rolled_back(await self._store.read(sid_str)))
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

        mcp_configs: list[MCPServerConfig] = []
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
            elif cfg_row.kind == "mcp_server":
                try:
                    mcp_configs.append(MCPServerConfig.from_dict(cfg_row.name, cfg_row.payload or {}))
                except ValueError:
                    continue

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

        mcp_bridge = MCPBridge()
        for mcp_cfg in mcp_configs:
            try:
                await mcp_bridge.connect_and_register(mcp_cfg, registry)
            except Exception:
                continue

        hooks = make_default_hook_bus()
        context_injector = ContextInjectionEngine(
            skills_dir=None, skills=resolved_skills, lorebook_entries=lore_entries,
        )
        hooks.on_pre_turn(context_injector)
        attach_mode_hooks(hooks, exec_mode, goal_contract=active_goal_contract)
        auto_writes = bool(
            project_settings.get(
                "auto_approve_writes", user_prefs.get("auto_approve_writes", True)
            )
        )
        auto_exec = bool(
            project_settings.get(
                "auto_approve_exec", user_prefs.get("auto_approve_exec", False)
            )
        )
        hooks.on_pre_execute(
            ApprovalPolicy(
                auto_approve_writes=auto_writes,
                auto_approve_exec=auto_exec,
            )
        )

        adapter = self._model_factory(creds, self._http_client)
        # Only forward thinking_effort and non-routine overrides to adapter; temp/max_tokens stripped.
        param_overrides: dict[str, Any] = {}
        if eff_effort is not None:
            param_overrides["thinking_effort"] = eff_effort

        pref_max_steps = user_prefs.get("max_steps")
        metadata: dict[str, Any] = {
            "skills_dir": str(skills_dir),
            "resolved_skills": resolved_skills,
            "skills_catalogue": l1_cat,
            "auto_compact": bool(user_prefs.get("auto_compact", True)),
            "tavily_api_key": self._settings.tavily_api_key,
            "searxng_url": self._settings.searxng_url,
            "child_session_creator": self._make_child_session_creator(
                user_id=user_id, project_id=project_id, parent_session_id=session_id
            ),
        }
        if active_goal_contract is not None:
            metadata["goal_contract"] = active_goal_contract

        ctx = RuntimeContext(
            session_id=sid_str,
            project_id=str(project_id),
            workspace_root=self._projects.workspace_dir(project_id),
            store=self.metered_store(user_id, creds),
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
        return ctx, mcp_bridge, user_mode_switch_ev

    async def _run_background(
        self,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        event_stream: AsyncIterator[SessionEvent],
        mcp_bridge: MCPBridge,
    ) -> None:
        sid_str = str(session_id)
        final_status = "idle"
        saw_turn_end = False
        saw_approval = False
        saw_error = False
        latest_mode: str | None = None
        latest_goal_contract: dict[str, Any] | None = None

        async def _lock_heartbeat() -> None:
            while True:
                await asyncio.sleep(max(10.0, self._settings.turn_lock_ttl_seconds / 6.0))
                await self._coordinator.renew_turn_lock(
                    sid_str, self._worker_id, ttl_s=self._settings.turn_lock_ttl_seconds
                )

        hb_task = asyncio.create_task(_lock_heartbeat())
        try:
            async for ev in event_stream:
                if ev.type == MODE_CHANGED:
                    to_mode = str(ev.data.get("to_mode") or "")
                    if to_mode in ("standard", "plan", "goal"):
                        latest_mode = to_mode
                        if isinstance(ev.data.get("goal_contract"), dict):
                            latest_goal_contract = dict(ev.data["goal_contract"])
                elif ev.type == TOOL_APPROVAL:
                    saw_approval = True
                elif ev.type == AGENT_ERROR:
                    saw_error = True
                elif ev.type == TURN_END:
                    saw_turn_end = True
                    outcome = ev.data.get("outcome")
                    if outcome is not None:
                        saw_error = outcome == "failed"
                    elif ev.data.get("stop_reason") == "error":
                        saw_error = True

                self._broadcast(sid_str, ev)

            if saw_approval and not saw_turn_end:
                final_status = "awaiting_approval"
            elif saw_error:
                final_status = "error"
            else:
                final_status = "idle"
        except Exception as exc:
            final_status = "error"
            ev_err = await self._store.append(
                sid_str,
                AGENT_ERROR,
                {"stage": "runtime", "message": f"Unhandled runtime error: {exc}"},
            )
            self._broadcast(sid_str, ev_err)
        finally:
            hb_task.cancel()
            try:
                await hb_task
            except asyncio.CancelledError:
                pass
            await mcp_bridge.aclose()

            async with self._session_factory() as db:
                sess = await db.get(Session, session_id)
                if sess is not None:
                    sess.status = final_status
                    if latest_mode is not None:
                        sess.mode = latest_mode
                    if latest_goal_contract is not None:
                        ov = dict(sess.model_overrides_json or {})
                        ov["goal_contract"] = latest_goal_contract
                        sess.model_overrides_json = ov
                    # Mark completed background turns as unread until the user opens/acknowledges.
                    if final_status in ("idle", "error"):
                        sess.has_unread = True
                    sess.updated_at = _utcnow()
                    await db.commit()

            await self._coordinator.release_turn_lock(sid_str, self._worker_id)
            self._interrupts.pop(sid_str, None)
            self._broadcast(sid_str, None)
            self._tasks.pop(sid_str, None)

    async def start_turn(
        self,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        content: str,
        attachments: list[dict[str, Any]] | None = None,
        mode: str | None = None,
        provider_id: str | None = None,
        model_id: str | None = None,
        thinking_effort: str | None = None,
        model_overrides: dict[str, Any] | None = None,
        api_key_id: uuid.UUID | None = None,
        goal_contract: dict[str, Any] | None = None,
    ) -> int:
        """Spawn detached background turn task and return pre-turn latest seq for SSE cursor."""
        parsed_mode, clean_content = _parse_slash_mode(content, mode)
        existing = await self._store.read(str(session_id))
        cursor_seq = existing[-1].seq if existing else -1

        ctx, mcp_bridge, mode_ev = await self._prepare_turn(
            user_id=user_id,
            session_id=session_id,
            mode_override=parsed_mode,
            provider_id=provider_id,
            model_id=model_id,
            thinking_effort=thinking_effort,
            model_overrides=model_overrides,
            api_key_id=api_key_id,
            goal_contract=goal_contract,
        )
        sid_str = str(session_id)
        gen = run_turn(ctx, clean_content, attachments=attachments, mode_change=mode_ev)
        task = asyncio.create_task(
            self._run_background(
                user_id=user_id,
                session_id=session_id,
                event_stream=gen,
                mcp_bridge=mcp_bridge,
            )
        )
        self._tasks[sid_str] = task
        return cursor_seq

    async def start_resume(
        self,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        call_id: str,
        approved: bool,
        reason: str = "",
    ) -> int:
        existing = await self._store.read(str(session_id))
        cursor_seq = existing[-1].seq if existing else -1

        ctx, mcp_bridge, _ = await self._prepare_turn(
            user_id=user_id,
            session_id=session_id,
        )
        sid_str = str(session_id)
        gen = resume_turn(ctx, call_id, approved, reason=reason)
        task = asyncio.create_task(
            self._run_background(
                user_id=user_id,
                session_id=session_id,
                event_stream=gen,
                mcp_bridge=mcp_bridge,
            )
        )
        self._tasks[sid_str] = task
        return cursor_seq

    async def stream_sse(
        self, session_id: uuid.UUID, *, after_seq: int = -1
    ) -> AsyncIterator[str]:
        """Subscribe to a session with gapless ``after_seq`` replay and 15s keepalive pings."""
        sid_str = str(session_id)
        queue: asyncio.Queue[SessionEvent | None] = asyncio.Queue(maxsize=256)
        self._subscribers[sid_str].append(queue)
        last_sent_seq = after_seq

        try:
            backlog = await self._store.read(sid_str, after_seq=after_seq)
            for ev in backlog:
                if ev.seq > last_sent_seq:
                    last_sent_seq = ev.seq
                    yield _format_sse(ev)

            if not self.is_running_locally(sid_str):
                tail = await self._store.read(sid_str, after_seq=last_sent_seq)
                for ev in tail:
                    if ev.seq > last_sent_seq:
                        last_sent_seq = ev.seq
                        yield _format_sse(ev)
                yield "data: [DONE]\n\n"
                return

            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=self._heartbeat_s)
                except asyncio.TimeoutError:
                    if not self.is_running_locally(sid_str):
                        yield "data: [DONE]\n\n"
                        return
                    yield ": ping\n\n"
                    continue

                if item is None:
                    yield "data: [DONE]\n\n"
                    return
                if item.seq > last_sent_seq:
                    last_sent_seq = item.seq
                    yield _format_sse(item)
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
