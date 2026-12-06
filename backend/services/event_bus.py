"""User notifications and session cursor wakeups, with optional Redis fanout."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timezone
from typing import Any

from backend.core.redis import CoordinationBackend, RedisCoordinator
from backend.models import Session

logger = logging.getLogger(__name__)

RESYNC_REQUIRED = "stream/resync_required"
_COALESCED_FIELDS = {
    "session.status_changed": ("session_id", "updated_at"),
    "project.files_changed": ("project_id", "files_revision"),
}


class UserEventQueue:
    """Bounded notification buffer with one terminal resync signal on overflow."""

    def __init__(self, maxsize: int) -> None:
        self.maxsize = maxsize
        self._pending: dict[object, tuple[str, dict[str, Any]]] = {}
        self._ready = asyncio.Event()
        self._overflowed = False

    def put_nowait(self, kind: str, data: dict[str, Any]) -> None:
        if self._overflowed:
            return
        key: object = object()
        if kind in _COALESCED_FIELDS:
            id_field, version_field = _COALESCED_FIELDS[kind]
            key = (kind, data[id_field])
            previous = self._pending.get(key)
            if previous is not None:
                if data[version_field] < previous[1][version_field]:
                    return
                del self._pending[key]
        if self.qsize() >= self.maxsize:
            self._pending.clear()
            self._overflowed = True
            self._pending[RESYNC_REQUIRED] = (RESYNC_REQUIRED, {"v": 1})
        else:
            self._pending[key] = (kind, data)
        self._ready.set()

    def qsize(self) -> int:
        return len(self._pending)

    def get_nowait(self) -> tuple[str, dict[str, Any]]:
        if not self._pending:
            raise asyncio.QueueEmpty
        notification = self._pending.pop(next(iter(self._pending)))
        if not self._pending:
            self._ready.clear()
        return notification

    async def get(self) -> tuple[str, dict[str, Any]]:
        while not self._pending:
            await self._ready.wait()
        return self.get_nowait()


def task_state(session: Session) -> str:
    if session.status in {"running", "awaiting_approval", "awaiting_input"}:
        return "running"
    return "unread" if session.has_unread else "idle"


class EventBus:
    def __init__(self, coordinator: CoordinationBackend, *, user_queue_size: int = 128) -> None:
        if user_queue_size < 1:
            raise ValueError("User event queue size must be positive")
        self._redis = coordinator.client if isinstance(coordinator, RedisCoordinator) else None
        self._sender = uuid.uuid4().hex
        self._user_queue_size = user_queue_size
        self._users: dict[str, set[UserEventQueue]] = defaultdict(set)
        self._sessions: dict[str, set[asyncio.Event]] = defaultdict(set)
        self._listener: asyncio.Task | None = None
        self._listening = asyncio.Event()

    def start(self) -> None:
        if self._redis is not None:
            self._listener = asyncio.create_task(self._listen())

    async def close(self) -> None:
        if self._listener is not None:
            self._listener.cancel()
            await asyncio.gather(self._listener, return_exceptions=True)

    @asynccontextmanager
    async def user_subscription(
        self, user_id: uuid.UUID,
    ) -> AsyncIterator[UserEventQueue]:
        key = f"user:events:{user_id}"
        queue = UserEventQueue(self._user_queue_size)
        self._users[key].add(queue)
        try:
            if self._redis is not None:
                try:
                    await asyncio.wait_for(self._listening.wait(), timeout=1)
                except TimeoutError:
                    pass
            yield queue
        finally:
            self._users[key].discard(queue)
            if not self._users[key]:
                del self._users[key]

    @asynccontextmanager
    async def session_subscription(self, session_id: uuid.UUID | str) -> AsyncIterator[asyncio.Event]:
        key = f"session:events:{session_id}"
        wake = asyncio.Event()
        self._sessions[key].add(wake)
        try:
            yield wake
        finally:
            self._sessions[key].discard(wake)
            if not self._sessions[key]:
                del self._sessions[key]

    def _dispatch(self, key: str, message: dict) -> None:
        for wake in self._sessions.get(key, ()):
            wake.set()
        for queue in self._users.get(key, ()):
            queue.put_nowait(message["event"], message["data"])

    async def _publish(self, key: str, **message) -> None:
        self._dispatch(key, message)
        if self._redis is not None:
            try:
                await asyncio.wait_for(
                    self._redis.publish(key, json.dumps({"sender": self._sender, **message})),
                    timeout=1,
                )
            except Exception:
                logger.warning("Redis event publish failed for %s", key, exc_info=True)

    async def _listen(self) -> None:
        while True:
            try:
                async with self._redis.pubsub() as subscription:
                    await subscription.psubscribe("user:events:*", "session:events:*")
                    subscribed = set()
                    async for item in subscription.listen():
                        if item["type"] == "psubscribe":
                            subscribed.add(item["channel"])
                            if len(subscribed) == 2:
                                self._listening.set()
                        if item["type"] != "pmessage":
                            continue
                        try:
                            message = json.loads(item["data"])
                            if message.get("sender") != self._sender:
                                self._dispatch(item["channel"], message)
                        except (KeyError, TypeError, ValueError, AttributeError):
                            logger.warning("Invalid Redis event envelope")
            except Exception:
                logger.warning("Redis event subscription disconnected", exc_info=True)
            finally:
                self._listening.clear()
            await asyncio.sleep(1)

    async def wake_session(self, session_id: uuid.UUID | str) -> None:
        await self._publish(f"session:events:{session_id}")

    async def session_changed(self, session: Session, reason: str, *, op: str = "upsert") -> None:
        updated_at = session.updated_at
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=timezone.utc)
        updated_at = updated_at.astimezone(timezone.utc)
        await self._publish(
            f"user:events:{session.user_id}", event="session.status_changed",
            data={
                "v": 1, "session_id": str(session.id), "project_id": str(session.project_id),
                "op": op, "status": session.status, "task_state": task_state(session),
                "has_unread": session.has_unread, "updated_at": updated_at.isoformat(), "reason": reason,
                "title": session.title,
            },
        )

    async def files_changed(
        self, owner_id: uuid.UUID, project_id: uuid.UUID, revision: int, *, op: str = "invalidate",
    ) -> None:
        await self._publish(
            f"user:events:{owner_id}", event="project.files_changed",
            data={"v": 1, "project_id": str(project_id), "files_revision": revision, "op": op},
        )

    async def memory_changed(self, owner_id: uuid.UUID) -> None:
        await self._publish(f"user:events:{owner_id}", event="memory.changed", data={"v": 1})
