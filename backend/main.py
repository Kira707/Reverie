"""FastAPI application assembly, lifespan resource management, CSRF, and error mapping."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import asynccontextmanager

import httpx
from asyncpg import InterfaceError as AsyncpgInterfaceError
from asyncpg import PostgresError
from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import inspect, select
from sqlalchemy.exc import SQLAlchemyError

from backend.core.config import Settings, get_settings
from backend.core.database import DatabaseManager, lock_schema
from backend.core.errors import PermissionDeniedError, ReverieError
from backend.core.paths import PathContainmentError
from backend.core.redis import CoordinationBackend, RedisCoordinator
from backend.core.security import verify_csrf_token
from backend.models import Session
from backend.routers import auth as auth_router
from backend.routers import configs as configs_router
from backend.routers import eval as eval_router
from backend.routers import events as events_router
from backend.routers import kb as kb_router
from backend.routers import memory as memory_router
from backend.routers import projects as projects_router
from backend.routers import sessions as sessions_router
from backend.services.event_bus import EventBus
from backend.services.extension_service import ExtensionService
from backend.services.interactions import WAITING_STATUSES
from backend.services.pg_event_store import PgEventStore
from backend.services.project_service import ProjectService
from backend.services.quota_service import QuotaService, create_user_provider_client
from backend.services.rag_service import RAGService
from backend.services.session_service import SessionService
from backend.services.turn_manager import ModelFactory, TurnManager

_CSRF_EXEMPT_PATHS = frozenset({"/api/auth/login", "/api/auth/register"})
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def create_app(
    *,
    settings: Settings | None = None,
    db: DatabaseManager | None = None,
    coordinator: CoordinationBackend | None = None,
    model_factory: ModelFactory | None = None,
    enable_process_pool: bool = True,
) -> FastAPI:
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if cfg.env == "prod" and not cfg.admin_bootstrap_invite:
            raise RuntimeError("REVERIE_ADMIN_BOOTSTRAP_INVITE must be configured in prod")
        owns_db = db is None
        db_mgr = db or DatabaseManager.from_url(cfg.database_url)
        owns_coord = coordinator is None
        coord: CoordinationBackend = coordinator or RedisCoordinator(cfg.redis_url)
        http_client = httpx.AsyncClient(timeout=120.0)
        user_provider_client = create_user_provider_client(timeout=120.0)
        parse_pool = ProcessPoolExecutor(max_workers=1) if enable_process_pool else None

        event_bus = EventBus(coord, user_queue_size=cfg.user_event_queue_size)
        event_store = PgEventStore(db_mgr.session_factory)
        quota_service = QuotaService(cfg)
        project_service = ProjectService(
            cfg, parse_pool=parse_pool, session_factory=db_mgr.session_factory,
            event_bus=event_bus, coordinator=coord,
        )
        extension_service = ExtensionService(cfg)
        rag_service = RAGService(
            settings=cfg,
            session_factory=db_mgr.session_factory,
            project_service=project_service,
            coordinator=coord,
            http_client=http_client,
        )
        session_service = SessionService(event_store, default_model=cfg.default_llm_model, event_bus=event_bus)
        turn_manager = TurnManager(
            settings=cfg,
            session_factory=db_mgr.session_factory,
            event_store=event_store,
            coordinator=coord,
            quota_service=quota_service,
            project_service=project_service,
            extension_service=extension_service,
            rag_service=rag_service,
            http_client=http_client,
            user_provider_client=user_provider_client,
            model_factory=model_factory,
            event_bus=event_bus,
        )

        async def recover_session(session_id):
            async with db_mgr.session_factory() as session:
                row = await session.get(Session, session_id)
                if row is not None:
                    await session_service.reconcile_status(
                        session, row, turn_manager=turn_manager, coordinator=coord,
                    )

        turn_manager.reconcile = recover_session
        app.state.event_bus = event_bus
        app.state.settings = cfg
        app.state.db = db_mgr
        app.state.coordinator = coord
        app.state.user_provider_client = user_provider_client
        app.state.event_store = event_store
        app.state.quota_service = quota_service
        app.state.project_service = project_service
        app.state.extension_service = extension_service
        app.state.rag_service = rag_service
        app.state.session_service = session_service
        app.state.turn_manager = turn_manager

        try:
            if cfg.auto_init_schema:
                await db_mgr.init_schema()
            async with db_mgr.session_factory.begin() as session:
                connection = await session.connection()
                if await connection.run_sync(lambda conn: inspect(conn).has_table("runtime_configs")):
                    await connection.run_sync(lock_schema)
                    await extension_service.migrate_mcp_credentials(session)
            if cfg.admin_bootstrap_invite:
                async with db_mgr.session_factory() as session:
                    await quota_service.seed_admin_bootstrap_invite(session)
            event_bus.start()
            async with db_mgr.session_factory() as session:
                connection = await session.connection()
                ids = []
                has_projects = await connection.run_sync(lambda conn: inspect(conn).has_table("projects"))
                if await connection.run_sync(lambda conn: inspect(conn).has_table("sessions")):
                    ids = list(await session.scalars(select(Session.id).where(
                        Session.lifecycle == "active", Session.status.in_(("running", *WAITING_STATUSES)),
                    )))
            if has_projects:
                await project_service.recover_project_workspaces()
            for session_id in ids:
                await recover_session(session_id)
            yield
        finally:
            await turn_manager.shutdown()
            await project_service.shutdown()
            await event_bus.close()
            await user_provider_client.aclose()
            await http_client.aclose()
            if parse_pool is not None:
                parse_pool.shutdown(wait=False, cancel_futures=True)
            if owns_coord:
                await coord.close()
            if owns_db:
                await db_mgr.dispose()

    app = FastAPI(title="Reverie API", version="0.1.0", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Session-Id", "X-Project-Id"],
    )

    @app.middleware("http")
    async def csrf_middleware(request: Request, call_next):
        # Enforce double-submit CSRF verification for cookie-authenticated mutating requests.
        if (
            request.method in _MUTATING_METHODS
            and request.url.path not in _CSRF_EXEMPT_PATHS
            and request.cookies.get(cfg.auth_cookie_name)
        ):
            try:
                verify_csrf_token(
                    request.cookies.get(cfg.csrf_cookie_name),
                    request.headers.get(cfg.csrf_header_name),
                )
            except PermissionDeniedError as exc:
                return JSONResponse(
                    status_code=exc.status_code,
                    content={"error": {"code": exc.code, "message": exc.message, "details": {}}},
                )
        return await call_next(request)

    @app.exception_handler(ReverieError)
    async def reverie_error_handler(_request: Request, exc: ReverieError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        path = request.url.path
        if any(path == prefix or path.startswith(prefix + "/")
               for prefix in ("/api/extensions/mcps", "/api/runtime/configs")):
            return JSONResponse(status_code=422, content={"detail": "Invalid configuration request"})
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(PathContainmentError)
    async def path_error_handler(_request: Request, exc: PathContainmentError) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={
                "error": {"code": "path_security_error", "message": str(exc), "details": {}}
            },
        )

    @app.get("/api/health", tags=["health"])
    async def health(request: Request) -> dict[str, str | bool]:
        return {
            "status": "ok",
            "service": "reverie",
            "live": True,
            "ready": await readiness_failure(request) is None,
        }

    async def readiness_failure(request: Request) -> str | None:
        manager = getattr(request.app.state, "db", None)
        if manager is None:
            return "startup_pending"
        try:
            async with asyncio.timeout(3):
                if not await manager.schema_is_ready():
                    return "schema_incomplete"
        except TimeoutError:
            return "readiness_timeout"
        except (SQLAlchemyError, PostgresError, AsyncpgInterfaceError, OSError):
            return "database_unavailable"
        return None

    @app.get("/api/health/live", tags=["health"])
    async def health_live() -> dict[str, str]:
        return {"status": "ok", "service": "reverie"}

    @app.get("/api/health/ready", tags=["health"])
    async def health_ready(request: Request) -> JSONResponse:
        reason = await readiness_failure(request)
        if reason is not None:
            return JSONResponse({"status": "unavailable", "reason": reason}, status_code=503)
        return JSONResponse({"status": "ok", "service": "reverie"})

    app.include_router(auth_router.router)
    app.include_router(configs_router.router)
    app.include_router(projects_router.router)
    app.include_router(kb_router.router)
    app.include_router(memory_router.router)
    app.include_router(sessions_router.router)
    app.include_router(events_router.router)
    # Offline eval API is disabled by default in user-facing deployments.
    if cfg.enable_eval_api:
        app.include_router(eval_router.router)
    return app


app = create_app()
