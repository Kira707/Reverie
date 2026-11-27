"""Agent session CRUD, SSE streaming turns, reconnect replay, Fork, Rollback, and Inspector endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.redis import CoordinationBackend
from backend.models import User
from backend.routers.deps import (
    get_coordinator,
    get_current_user,
    get_db,
    get_session_service,
    get_turn_manager,
)
from backend.schemas.sessions import (
    ApprovalRequest,
    CompactRequest,
    CompactResponse,
    EventPageResponse,
    RollbackResponse,
    SendMessageRequest,
    SessionCreate,
    SessionDetailOut,
    SessionOut,
    StructuredPromptViewOut,
)
from backend.services.session_service import SessionService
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


@router.post("", response_model=SessionOut, status_code=201)
async def create_session(
    payload: SessionCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
) -> SessionOut:
    return await session_service.create_session(db, user.id, payload)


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
    turn_manager: TurnManager = Depends(get_turn_manager),
) -> StreamingResponse:
    cursor_seq = await turn_manager.start_turn(
        user_id=user.id,
        session_id=session_id,
        content=payload.content,
        attachments=payload.attachments,
        mode=payload.mode,
        model_overrides=payload.model_overrides,
        api_key_id=payload.api_key_id,
        goal_contract=payload.goal_contract,
    )
    return StreamingResponse(
        turn_manager.stream_sse(session_id, after_seq=cursor_seq),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.get("/{session_id}/stream")
async def reconnect_stream(
    session_id: uuid.UUID,
    after_seq: int = Query(default=-1, ge=-1),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
    turn_manager: TurnManager = Depends(get_turn_manager),
) -> StreamingResponse:
    await session_service.get_owned_session(db, user.id, session_id)
    return StreamingResponse(
        turn_manager.stream_sse(session_id, after_seq=after_seq),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post("/{session_id}/approvals/{call_id}")
async def submit_approval(
    session_id: uuid.UUID,
    call_id: str,
    payload: ApprovalRequest,
    user: User = Depends(get_current_user),
    turn_manager: TurnManager = Depends(get_turn_manager),
) -> StreamingResponse:
    cursor_seq = await turn_manager.start_resume(
        user_id=user.id,
        session_id=session_id,
        call_id=call_id,
        approved=payload.approved,
        reason=payload.reason,
    )
    return StreamingResponse(
        turn_manager.stream_sse(session_id, after_seq=cursor_seq),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post("/{session_id}/interrupt")
async def interrupt_session(
    session_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_service: SessionService = Depends(get_session_service),
    turn_manager: TurnManager = Depends(get_turn_manager),
) -> dict[str, object]:
    await session_service.get_owned_session(db, user.id, session_id)
    active = await turn_manager.request_interrupt(str(session_id))
    return {"session_id": str(session_id), "interrupt_requested": True, "was_active": active}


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
) -> RollbackResponse:
    return await session_service.rollback_last_turn(
        db, user.id, session_id, turn_manager=turn_manager
    )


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
        api_key_id=body.api_key_id,
        turn_manager=turn_manager,
    )


@router.get("/{session_id}/events/page", response_model=EventPageResponse)
async def get_events_page(
    session_id: uuid.UUID,
    before: int | None = Query(default=None, ge=0),
    after: int | None = Query(default=None, ge=-1),
    limit: int = Query(default=50, ge=1, le=200),
    conversation_only: bool = Query(default=False),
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
) -> StructuredPromptViewOut:
    return await session_service.get_prompt_view(db, user.id, session_id)
