"""Agent session CRUD, quick-start, pin/read/duplicate, SSE turns, status, and turn trace endpoints."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ConflictError
from backend.core.redis import CoordinationBackend
from backend.models import User
from backend.routers.deps import (
    get_coordinator,
    get_current_user,
    get_db,
    get_project_service,
    get_quota_service,
    get_session_service,
    get_turn_manager,
    require_admin,
)
from backend.schemas.feedback import FeedbackCreate, FeedbackReceipt, RedactedFeedbackPage
from backend.schemas.sessions import (
    ApprovalRequest,
    ApprovalResolution,
    CompactRequest,
    CompactResponse,
    DuplicateSessionRequest,
    EventPageResponse,
    QuickStartRequest,
    QuestionResolution,
    RollbackResponse,
    SendMessageRequest,
    SessionCreate,
    SessionDetailOut,
    SessionOut,
    SessionSearchHit,
    SessionStatusOut,
    SessionUpdate,
    StructuredPromptViewOut,
    TurnSummaryOut,
    TurnTraceOut,
)
from backend.services.project_service import ProjectService
from backend.services.quota_service import QuotaService
from backend.services.session_service import SessionService
from backend.services.session_titles import fallback_title
from backend.services.turn_manager import TurnManager

router = APIRouter(prefix="/api/sessions", tags=["sessions"])

_SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


@router.get("", response_model=list[SessionOut])
async def list_sessions(
    project_id: uuid.UUID | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
) -> list[SessionOut]:
    return await session_service.list_sessions(db, user.id, project_id=project_id, q=q)


@router.get("/search", response_model=list[SessionSearchHit])
async def search_sessions(
    q: str = Query(min_length=1, max_length=200),
    limit: int = Query(default=20, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
) -> list[SessionSearchHit]:
    return await session_service.search_sessions(db, user.id, q=q, limit=limit)


@router.post("", response_model=SessionOut, status_code=201)
async def create_session(
    payload: SessionCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
    session_service: SessionService = Depends(get_session_service),
) -> SessionOut:
    return await session_service.create_session(
        db, user.id, payload, project_service=project_service
    )


@router.post("/quick-start")
async def quick_start_session(
    payload: QuickStartRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    project_service: ProjectService = Depends(get_project_service),
    session_service: SessionService = Depends(get_session_service),
    turn_manager: TurnManager = Depends(get_turn_manager),
) -> StreamingResponse:
    """Create a session in the default project (or specified project) and stream its first turn."""
    created = await session_service.create_session(
        db,
        user.id,
        SessionCreate(
            project_id=payload.project_id,
            title=payload.title or fallback_title(payload.content),
            mode=payload.mode or "standard",
            preset_id=payload.preset_id,
            provider_id=payload.provider_id,
            model_id=payload.model_id,
            thinking_effort=payload.thinking_effort,
            model_overrides_json=payload.model_overrides or {},
        ),
        project_service=project_service,
        auto_title=payload.title is None,
    )
    await turn_manager.start_turn(
        user_id=user.id,
        session_id=created.id,
        content=payload.content,
        attachments=payload.attachments,
        mode=payload.mode,
        approval_mode=payload.approval_mode,
        provider_id=payload.provider_id,
        model_id=payload.model_id,
        thinking_effort=payload.thinking_effort,
        model_overrides=payload.model_overrides,
        api_key_id=payload.api_key_id,
        goal_contract=payload.goal_contract.model_dump() if payload.goal_contract else None,
    )
    headers = {
        **_SSE_HEADERS,
        "X-Session-Id": str(created.id),
        "X-Project-Id": str(created.project_id),
    }
    return StreamingResponse(
        turn_manager.stream_sse(created.id, after_seq=-1, stop_at_pause=True),
        media_type="text/event-stream",
        headers=headers,
    )


@router.get("/feedback/redacted", response_model=RedactedFeedbackPage)
async def list_redacted_feedback(
    after: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
) -> RedactedFeedbackPage:
    return await session_service.export_redacted_feedback(db, after, limit)


@router.post("/{session_id}/feedback", response_model=FeedbackReceipt)
async def record_feedback(
    session_id: uuid.UUID,
    payload: FeedbackCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
) -> FeedbackReceipt:
    return await session_service.record_feedback(db, user.id, session_id, payload)


@router.get("/{session_id}", response_model=SessionDetailOut)
async def get_session(
    session_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
    turn_manager: TurnManager = Depends(get_turn_manager),
    coordinator: CoordinationBackend = Depends(get_coordinator),
) -> SessionDetailOut:
    return await session_service.get_session_detail(
        db, user.id, session_id, turn_manager=turn_manager, coordinator=coordinator
    )


@router.patch("/{session_id}", response_model=SessionOut)
async def update_session(
    session_id: uuid.UUID,
    payload: SessionUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
) -> SessionOut:
    return await session_service.update_session(db, user.id, session_id, payload)


@router.post("/{session_id}/read", response_model=SessionOut)
async def mark_session_read(
    session_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
) -> SessionOut:
    return await session_service.mark_read(db, user.id, session_id)


@router.delete("/{session_id}", status_code=204)
async def delete_session(
    session_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
    turn_manager: TurnManager = Depends(get_turn_manager),
) -> Response:
    await session_service.delete_session(db, user.id, session_id, turn_manager=turn_manager)
    return Response(status_code=204)


@router.post("/{session_id}/messages")
async def send_message(
    session_id: uuid.UUID,
    payload: SendMessageRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    turn_manager: TurnManager = Depends(get_turn_manager),
) -> StreamingResponse:
    user_id = user.id
    await db.close()
    cursor_seq = await turn_manager.start_turn(
        user_id=user_id,
        session_id=session_id,
        content=payload.content,
        attachments=payload.attachments,
        mode=payload.mode,
        approval_mode=payload.approval_mode,
        provider_id=payload.provider_id,
        model_id=payload.model_id,
        thinking_effort=payload.thinking_effort,
        model_overrides=payload.model_overrides,
        api_key_id=payload.api_key_id,
        goal_contract=payload.goal_contract.model_dump() if payload.goal_contract else None,
    )
    return StreamingResponse(
        turn_manager.stream_sse(session_id, after_seq=cursor_seq, stop_at_pause=True),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.get("/{session_id}/messages", response_model=EventPageResponse)
async def list_session_messages(
    session_id: uuid.UUID,
    before: int | None = Query(default=None, ge=0),
    after: int | None = Query(default=None, ge=-1),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
) -> EventPageResponse:
    """User-facing paginated conversation history (excludes low-level debug events)."""
    return await session_service.get_events_page(
        db,
        user.id,
        session_id,
        before=before,
        after=after,
        limit=limit,
        conversation_only=True,
    )


@router.get("/{session_id}/stream")
async def reconnect_stream(
    session_id: uuid.UUID,
    after_seq: int | None = Query(default=None, ge=-1),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
    turn_manager: TurnManager = Depends(get_turn_manager),
    coordinator: CoordinationBackend = Depends(get_coordinator),
) -> StreamingResponse:
    session = await session_service.get_owned_session(db, user.id, session_id)
    await session_service.reconcile_status(db, session, turn_manager=turn_manager, coordinator=coordinator)
    await db.close()
    if after_seq is None:
        try:
            after_seq = max(-1, int(last_event_id)) if last_event_id else -1
        except ValueError:
            after_seq = -1
    return StreamingResponse(
        turn_manager.stream_sse(session_id, after_seq=after_seq),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post("/{session_id}/interactions/{suspension_id}/resolve")
async def resolve_interaction(
    session_id: uuid.UUID,
    suspension_id: str,
    payload: Annotated[ApprovalResolution | QuestionResolution, Field(discriminator="kind")],
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    turn_manager: TurnManager = Depends(get_turn_manager),
) -> StreamingResponse:
    user_id = user.id
    await db.close()
    cursor_seq = await turn_manager.resolve_interaction(
        user_id=user_id, session_id=session_id, suspension_id=suspension_id, decision=payload,
    )
    return StreamingResponse(
        turn_manager.stream_sse(session_id, after_seq=cursor_seq, stop_at_pause=True),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post("/{session_id}/approvals/{call_id}")
async def submit_approval(
    session_id: uuid.UUID,
    call_id: str,
    payload: ApprovalRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    turn_manager: TurnManager = Depends(get_turn_manager),
) -> StreamingResponse:
    user_id = user.id
    await db.close()
    cursor_seq = await turn_manager.start_resume(
        user_id=user_id,
        session_id=session_id,
        call_id=call_id,
        approved=payload.approved,
        reason=payload.reason,
    )
    return StreamingResponse(
        turn_manager.stream_sse(session_id, after_seq=cursor_seq, stop_at_pause=True),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post("/{session_id}/interrupt")
async def interrupt_session(
    session_id: uuid.UUID,
    user: User = Depends(get_current_user),
    turn_manager: TurnManager = Depends(get_turn_manager),
) -> dict[str, object]:
    active = await turn_manager.request_interrupt(str(session_id), user_id=user.id)
    return {"session_id": str(session_id), "interrupt_requested": True, "was_active": active}


@router.post("/{session_id}/duplicate", response_model=SessionOut, status_code=201)
async def duplicate_session(
    session_id: uuid.UUID,
    payload: DuplicateSessionRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
) -> SessionOut:
    body = payload or DuplicateSessionRequest()
    return await session_service.duplicate_session(db, user.id, session_id, title=body.title)


@router.post("/{session_id}/fork", response_model=SessionOut, status_code=201)
async def fork_session(
    session_id: uuid.UUID,
    seq: int = Query(..., ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
) -> SessionOut:
    return await session_service.fork_session(db, user.id, session_id, at_seq=seq)


@router.post("/{session_id}/rollback", response_model=RollbackResponse)
async def rollback_session(
    session_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
    turn_manager: TurnManager = Depends(get_turn_manager),
    coordinator: CoordinationBackend = Depends(get_coordinator),
) -> RollbackResponse:
    if turn_manager.is_running_locally(str(session_id)):
        await session_service.get_owned_session(db, user.id, session_id)
        raise ConflictError("Cannot roll back an active turn", code="turn_active")
    return await session_service.rollback_session(db, user.id, session_id, coordinator=coordinator)


@router.post("/{session_id}/compact", response_model=CompactResponse)
async def compact_session(
    session_id: uuid.UUID,
    payload: CompactRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
    turn_manager: TurnManager = Depends(get_turn_manager),
) -> CompactResponse:
    body = payload or CompactRequest()
    return await session_service.compact_session(
        db,
        user.id,
        session_id,
        keep_hint=body.keep_hint,
        provider_id=body.provider_id,
        model_id=body.model_id,
        api_key_id=body.api_key_id,
        turn_manager=turn_manager,
    )


@router.get("/{session_id}/status", response_model=SessionStatusOut)
async def get_session_status(
    session_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
    turn_manager: TurnManager = Depends(get_turn_manager),
    coordinator: CoordinationBackend = Depends(get_coordinator),
    quota_service: QuotaService = Depends(get_quota_service),
) -> SessionStatusOut:
    return await session_service.get_session_status(
        db,
        user.id,
        session_id,
        turn_manager=turn_manager,
        coordinator=coordinator,
        quota_service=quota_service,
    )


@router.get("/{session_id}/turns", response_model=list[TurnSummaryOut])
async def list_session_turns_endpoint(
    session_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
) -> list[TurnSummaryOut]:
    return await session_service.list_turns(db, user.id, session_id)


@router.get("/{session_id}/turns/{turn_index}/trace", response_model=TurnTraceOut)
async def get_session_turn_trace(
    session_id: uuid.UUID,
    turn_index: int,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
    project_service: ProjectService = Depends(get_project_service),
) -> TurnTraceOut:
    return await session_service.get_turn_trace(db, user.id, session_id, turn_index, project_service=project_service)


@router.get("/{session_id}/events/page", response_model=EventPageResponse)
async def get_events_page(
    session_id: uuid.UUID,
    before: int | None = Query(default=None, ge=0),
    after: int | None = Query(default=None, ge=-1),
    limit: int = Query(default=50, ge=1, le=200),
    conversation_only: bool = Query(default=True),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
) -> EventPageResponse:
    return await session_service.get_events_page(
        db,
        user.id,
        session_id,
        before=before,
        after=after,
        limit=limit,
        conversation_only=conversation_only,
    )


@router.get("/{session_id}/prompt-view", response_model=StructuredPromptViewOut)
async def get_prompt_view(
    session_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
    quota_service: QuotaService = Depends(get_quota_service),
    project_service: ProjectService = Depends(get_project_service),
) -> StructuredPromptViewOut:
    return await session_service.get_prompt_view(
        db, user.id, session_id, quota_service=quota_service, project_service=project_service,
    )
