"""Authentication endpoints: invite registration, login, logout, and current user."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings
from backend.core.errors import AuthError
from backend.core.security import create_access_token, generate_csrf_token
from backend.models import User
from backend.routers.deps import (
    get_current_user,
    get_db,
    get_project_service,
    get_quota_service,
    get_settings_dep,
)
from backend.schemas.auth import AuthResponse, LoginRequest, RegisterRequest, UserOut
from backend.schemas.projects import ProjectCreate
from backend.services.project_service import ProjectService
from backend.services.quota_service import QuotaService

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _issue_session_cookies(response: Response, user: User, settings: Settings) -> str:
    jwt_token = create_access_token(
        user_id=str(user.id),
        role=user.role,
        secret=settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
        expire_minutes=settings.jwt_expire_minutes,
    )
    csrf_token = generate_csrf_token()
    max_age = settings.jwt_expire_minutes * 60
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=jwt_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=max_age,
        path="/",
    )
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=csrf_token,
        httponly=False,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=max_age,
        path="/",
    )
    return csrf_token


@router.post("/register", response_model=AuthResponse, status_code=201)
async def register(
    payload: RegisterRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    quota_service: QuotaService = Depends(get_quota_service),
    project_service: ProjectService = Depends(get_project_service),
) -> AuthResponse:
    user = await quota_service.register_user(
        db,
        username=payload.username,
        display_name=payload.display_name,
        email=payload.email,
        password=payload.password,
        invite_code=payload.invite_code,
    )
    # Project creation commits the account, quota, invite and default project together.
    await project_service.create_project(
        db,
        user.id,
        ProjectCreate(
            name="默认文件夹",
            description="Default workspace ready for autonomous retrieval and analysis.",
            seed_demo_paper=True,
            is_default=True,
        ),
    )
    csrf_token = _issue_session_cookies(response, user, settings)
    return AuthResponse(user=UserOut.model_validate(user), csrf_token=csrf_token)


@router.post("/login", response_model=AuthResponse)
async def login(
    payload: LoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    quota_service: QuotaService = Depends(get_quota_service),
) -> AuthResponse:
    user = await quota_service.authenticate_user(
        db,
        username_or_email=payload.username_or_email,
        password=payload.password,
    )
    csrf_token = _issue_session_cookies(response, user, settings)
    return AuthResponse(user=UserOut.model_validate(user), csrf_token=csrf_token)


@router.post("/logout", status_code=204)
async def logout(
    response: Response,
    settings: Settings = Depends(get_settings_dep),
) -> Response:
    response.delete_cookie(settings.auth_cookie_name, path="/")
    response.delete_cookie(settings.csrf_cookie_name, path="/")
    response.status_code = 204
    return response


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(get_current_user)) -> UserOut:
    return UserOut.model_validate(user)


@router.get("/session", response_model=UserOut | None)
async def auth_session(
    request: Request, response: Response, db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
) -> UserOut | None:
    response.headers["Cache-Control"] = "no-store"
    try:
        user = await get_current_user(request, db, settings)
    except AuthError:
        return None
    return UserOut.model_validate(user)
