"""Authenticated SSE notifications for the signed-in user's workspaces."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import User
from backend.routers.deps import get_current_user, get_db
from backend.services.event_bus import RESYNC_REQUIRED

router = APIRouter(prefix="/api", tags=["events"])


@router.get("/events")
async def stream_events(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    user_id = user.id
    await db.close()
    bus = request.app.state.event_bus

    async def frames():
        async with bus.user_subscription(user_id) as notifications:
            yield 'event: stream/ready\ndata: {"v":1}\n\n'
            while True:
                try:
                    kind, data = await asyncio.wait_for(notifications.get(), timeout=15)
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                if kind == RESYNC_REQUIRED:
                    return

    return StreamingResponse(
        frames(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
