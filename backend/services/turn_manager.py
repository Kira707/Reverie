"""Background asyncio.Task turn runner with bounded SSE broadcast queues and full M2 assembly."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import httpx
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.core.config import Settings
from backend.core.errors import ConflictError, NotFoundError
from backend.core.redis import CoordinationBackend
from backend.models import Project, RuntimeConfig, Session
from backend.reverie_runtime.context import RuntimeContext, RuntimeMode
from backend.reverie_runtime.context_engine import (
    DEFAULT_SKILLS_DIR,
    ContextInjectionEngine,
    LorebookEntry,
    build_l1_catalogue,
    parse_character_card_v2,
    parse_lorebook_entries,
    parse_prompt_preset,
    scan_skills,
)
from backend.reverie_runtime.events import (
    AGENT_ERROR,
    LLM_USAGE,
    SESSION_START,
    TOOL_APPROVAL,
    TURN_END,
    SessionEvent,
)
from backend.reverie_runtime.llm import OpenAICompatibleAdapter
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
from backend.reverie_runtime.tools import (
    ApprovalPolicy,
    MCPBridge,
    MCPServerConfig,
    build_runtime_registry,
)
from backend.services.pg_event_store import PgEventStore
from backend.services.project_service import ProjectService
from backend.services.quota_service import QuotaService, ResolvedLLMCredentials

if TYPE_CHECKING:
    from backend.services.rag_service import RAGService

ModelFactory = Callable[[ResolvedLLMCredentials, httpx.AsyncClient | None], ModelAdapter]


def _default_model_factory(
    creds: ResolvedLLMCredentials, client: httpx.AsyncClient | None
) -> ModelAdapter:
    return OpenAICompatibleAdapter(
        base_url=creds.base_url,
        api_key=creds.api_key,
        model_id=creds.model_id,
        client=client,
    )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _format_sse(ev: SessionEvent) -> str:
    payload = json.dumps(ev.to_dict(), ensure_ascii=False)
    return f"data: {payload}\n\n"


class TurnManager:
    """Decouples Agent execution lifetime from HTTP SSE connections and wires M2 capabilities."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        event_store: PgEventStore,
        coordinator: CoordinationBackend,
        quota_service: QuotaService,
        project_service: ProjectService,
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
        api_key_id: uuid.UUID | None = None,
        model_override: str | None = None,
    ) -> ModelAdapter:
        creds = await self._quota.resolve_llm_credentials(
            db,
            user_id,
            api_key_id=api_key_id,
            model_override=model_override,
        )
        return self._model_factory(creds, self._http_client)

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
            prefix = f"{self._settings.sandbox_container_workspace_base.rstrip('/')}/{project_id}"
            return SandboxWorkerClient(
                socket_path=self._settings.sandbox_socket_path,
                workspace_root=ws,
                container_workspace_prefix=prefix,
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
        model_overrides: dict[str, Any] | None = None,
        api_key_id: uuid.UUID | None = None,
        goal_contract: dict[str, Any] | None = None,
    ) -> tuple[RuntimeContext, ResolvedLLMCredentials, MCPBridge]:
        await self._coordinator.check_rate_limit(
            str(user_id), limit=self._settings.rate_limit_per_min, window_s=60
        )

        sid_str = str(session_id)
        async with self._session_factory() as db:
            sess = await db.get(Session, session_id)
            if sess is None or sess.user_id != user_id:
                raise NotFoundError("Session not found")

            project = await db.get(Project, sess.project_id)
            if project is None:
                raise NotFoundError("Project not found")

            merged_overrides = {**(sess.model_overrides_json or {}), **(model_overrides or {})}
            if goal_contract is not None:
                merged_overrides["goal_contract"] = dict(goal_contract)
            requested_model = merged_overrides.get("model")

            creds = await self._quota.resolve_llm_credentials(
                db,
                user_id,
                api_key_id=api_key_id,
                model_override=str(requested_model) if requested_model else None,
            )

            acquired = await self._coordinator.acquire_turn_lock(
                sid_str, self._worker_id, ttl_s=self._settings.turn_lock_ttl_seconds
            )
            if not acquired:
                raise ConflictError("Session already has an active running turn")

            if mode_override:
                sess.mode = mode_override
            if model_overrides or goal_contract is not None:
                sess.model_overrides_json = merged_overrides
            sess.status = "running"
            sess.updated_at = _utcnow()
            await db.commit()

            project_id = sess.project_id
            project_rag_enabled = bool(project.rag_enabled)
            project_settings = dict(project.settings_json or {})
            exec_mode = sess.mode
            sess_title = sess.title
            preset_id = sess.preset_id

            # Load user-enabled RuntimeConfigs (preset/character, lorebooks, MCP servers).
            cfg_rows = list(
                (
                    await db.execute(
                        select(RuntimeConfig).where(
                            RuntimeConfig.enabled.is_(True),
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

        # Assemble static prefix (base prompt + L1 skills catalogue + optional preset/character + mode).
        skills_dir = self._settings.skills_dir or DEFAULT_SKILLS_DIR
        scan = await asyncio.to_thread(scan_skills, skills_dir)
        sys_parts = [load_default_system_prompt()]
        l1_cat = build_l1_catalogue(scan.skills)
        if l1_cat:
            sys_parts.append(l1_cat)

        lore_entries: list[LorebookEntry] = []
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
            if cfg_row.kind == "lorebook":
                lore_entries.extend(parse_lorebook_entries(cfg_row.payload or {}))
            elif cfg_row.kind == "mcp_server":
                try:
                    mcp_configs.append(MCPServerConfig.from_dict(cfg_row.name, cfg_row.payload or {}))
                except ValueError:
                    continue

        active_goal_contract: GoalContract | None = None
        if exec_mode == "goal":
            raw_gc = merged_overrides.get("goal_contract")
            active_goal_contract = (
                GoalContract.from_dict(raw_gc)
                if isinstance(raw_gc, dict)
                else GoalContract(objective=sess_title)
            )

        system_prompt = compose_mode_system_prompt(
            "\n\n".join(sys_parts),
            exec_mode,
            goal_contract=active_goal_contract,
        )

        # Build tool registry (dynamically expose kb_search only when project.rag_enabled is True).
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
                # Unavailable external MCP server should not take down the entire session turn.
                continue

        # Wire HookBus: L3 offload + ContextInjectionEngine + mode policy + ApprovalPolicy.
        hooks = make_default_hook_bus()
        hooks.on_pre_turn(
            ContextInjectionEngine(
                skills_dir=skills_dir,
                lorebook_entries=lore_entries,
            )
        )
        attach_mode_hooks(hooks, exec_mode, goal_contract=active_goal_contract)
        hooks.on_pre_execute(
            ApprovalPolicy(
                auto_approve_writes=bool(project_settings.get("auto_approve_writes", True)),
                auto_approve_exec=bool(project_settings.get("auto_approve_exec", False)),
            )
        )

        adapter = self._model_factory(creds, self._http_client)
        param_overrides = {
            k: v for k, v in merged_overrides.items() if k not in ("model", "goal_contract")
        }
        metadata: dict[str, Any] = {
            "skills_dir": str(skills_dir),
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
            store=self._store,
            model=adapter,
            tools=registry,
            system_prompt=system_prompt,
            execution_mode=exec_mode,
            runtime_mode=RuntimeMode.LIVE,
            max_steps=active_goal_contract.max_steps if active_goal_contract else 20,
            model_overrides=param_overrides,
            sandbox=self._build_sandbox(project_id),
            retriever=self._rag if include_rag else None,
            interrupt=interrupt_ctrl,
            hooks=hooks,
            metadata=metadata,
        )
        return ctx, creds, mcp_bridge

    async def _run_background(
        self,
        *,
        user_id: uuid.UUID,
        session_id: uuid.UUID,
        creds: ResolvedLLMCredentials,
        event_stream: AsyncIterator[SessionEvent],
        mcp_bridge: MCPBridge,
    ) -> None:
        sid_str = str(session_id)
        final_status = "idle"
        saw_turn_end = False
        saw_approval = False
        saw_error = False

        async def _lock_heartbeat() -> None:
            while True:
                await asyncio.sleep(max(10.0, self._settings.turn_lock_ttl_seconds / 6.0))
                await self._coordinator.renew_turn_lock(
                    sid_str, self._worker_id, ttl_s=self._settings.turn_lock_ttl_seconds
                )

        hb_task = asyncio.create_task(_lock_heartbeat())
        try:
            async for ev in event_stream:
                if ev.type == LLM_USAGE and not creds.is_byok:
                    cost = float(ev.data.get("cost_usd") or 0.0)
                    if cost > 0:
                        async with self._session_factory() as db:
                            await self._quota.charge_usage(db, user_id, cost)
                elif ev.type == TOOL_APPROVAL:
                    saw_approval = True
                elif ev.type == AGENT_ERROR:
                    saw_error = True
                elif ev.type == TURN_END:
                    saw_turn_end = True
                    if ev.data.get("stop_reason") == "error":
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
        model_overrides: dict[str, Any] | None = None,
        api_key_id: uuid.UUID | None = None,
        goal_contract: dict[str, Any] | None = None,
    ) -> int:
        """Spawn detached background turn task and return pre-turn latest seq for SSE cursor."""
        existing = await self._store.read(str(session_id))
        cursor_seq = existing[-1].seq if existing else -1

        ctx, creds, mcp_bridge = await self._prepare_turn(
            user_id=user_id,
            session_id=session_id,
            mode_override=mode,
            model_overrides=model_overrides,
            api_key_id=api_key_id,
            goal_contract=goal_contract,
        )
        sid_str = str(session_id)
        gen = run_turn(ctx, content, attachments=attachments)
        task = asyncio.create_task(
            self._run_background(
                user_id=user_id,
                session_id=session_id,
                creds=creds,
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

        ctx, creds, mcp_bridge = await self._prepare_turn(
            user_id=user_id,
            session_id=session_id,
        )
        sid_str = str(session_id)
        gen = resume_turn(ctx, call_id, approved, reason=reason)
        task = asyncio.create_task(
            self._run_background(
                user_id=user_id,
                session_id=session_id,
                creds=creds,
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
