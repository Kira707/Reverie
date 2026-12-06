"""Authenticated, user-initiated memory review and management."""

import uuid

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import User
from backend.routers.deps import get_current_user, get_db
from backend.schemas.memory import MemoryOut, MemoryReview, MemoryUpdate
from backend.services.memory_service import list_memory, review_proposal, update_memory

router = APIRouter(prefix="/api/memory", tags=["memory"])


@router.get("", response_model=MemoryOut)
async def get_memory(
    project_id: uuid.UUID | None = None, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
) -> MemoryOut:
    return await list_memory(db, user.id, project_id)


@router.post("/proposals/{proposal_id}/review", status_code=204)
async def review(
    proposal_id: uuid.UUID, payload: MemoryReview, request: Request,
    db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
) -> Response:
    await review_proposal(db, user.id, proposal_id, payload.action)
    await request.app.state.event_bus.memory_changed(user.id)
    return Response(status_code=204)


@router.patch("/entries/{entry_id}", status_code=204)
async def edit(
    entry_id: uuid.UUID, payload: MemoryUpdate, request: Request,
    db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
) -> Response:
    await update_memory(db, user.id, entry_id, payload)
    await request.app.state.event_bus.memory_changed(user.id)
    return Response(status_code=204)
