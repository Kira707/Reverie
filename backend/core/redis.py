"""Async Redis client for sliding-window rate limits, turn locks, and interrupt signals."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Protocol

from redis.asyncio import Redis

from backend.core.errors import RateLimitError

# Atomic sliding-window ZSET rate limiter: prune expired, check count, record hit.
_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

redis.call('ZREMRANGEBYSCORE', key, 0, now_ms - window_ms)
local count = redis.call('ZCARD', key)
if count >= limit then
    return 0
end
redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms)
return 1
"""

# Atomic compare-and-delete / compare-and-expire for turn worker locks.
_RELEASE_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""

_RENEW_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
end
return 0
"""


class CoordinationBackend(Protocol):
    async def check_rate_limit(self, user_id: str, limit: int = 20, window_s: int = 60) -> None: ...
    async def acquire_turn_lock(self, session_id: str, worker_id: str, ttl_s: int = 360) -> bool: ...
    async def renew_turn_lock(self, session_id: str, worker_id: str, ttl_s: int = 360) -> bool: ...
    async def release_turn_lock(self, session_id: str, worker_id: str) -> None: ...
    async def get_turn_owner(self, session_id: str) -> str | None: ...
    async def publish_interrupt(self, session_id: str, ttl_s: int = 60) -> None: ...
    async def has_interrupt(self, session_id: str) -> bool: ...
    async def clear_interrupt(self, session_id: str) -> None: ...
    async def get_embedding_cache(self, sha256_key: str) -> list[float] | None: ...
    async def set_embedding_cache(
        self, sha256_key: str, vector: list[float], ttl_s: int = 3600
    ) -> None: ...
    async def close(self) -> None: ...
    async def publish_project_files_changed(
        self, owner_id: uuid.UUID, project_id: uuid.UUID, revision: int,
    ) -> None: ...


class RedisCoordinator:
    """Production Redis 7 coordinator matching Section 4.2 keyspace."""

    def __init__(self, redis_url: str) -> None:
        self._client: Redis = Redis.from_url(redis_url, decode_responses=True)

    @property
    def client(self) -> Redis:
        return self._client

    @staticmethod
    def _rl_key(user_id: str) -> str:
        return f"rl:user:{user_id}:min"

    @staticmethod
    def _turn_lock_key(session_id: str) -> str:
        return f"turn:active:{session_id}"

    @staticmethod
    def _interrupt_key(session_id: str) -> str:
        return f"turn:interrupt:{session_id}"

    async def check_rate_limit(self, user_id: str, limit: int = 20, window_s: int = 60) -> None:
        now_ms = int(time.time() * 1000)
        member = f"{now_ms}:{uuid.uuid4().hex[:8]}"
        allowed = await self._client.eval(
            _SLIDING_WINDOW_LUA,
            1,
            self._rl_key(user_id),
            str(now_ms),
            str(window_s * 1000),
            str(limit),
            member,
        )
        if not int(allowed):
            raise RateLimitError(f"Rate limit exceeded ({limit} requests / {window_s}s)")

    async def acquire_turn_lock(self, session_id: str, worker_id: str, ttl_s: int = 360) -> bool:
        result = await self._client.set(
            self._turn_lock_key(session_id),
            worker_id,
            nx=True,
            ex=ttl_s,
        )
        return bool(result)

    async def renew_turn_lock(self, session_id: str, worker_id: str, ttl_s: int = 360) -> bool:
        renewed = await self._client.eval(
            _RENEW_LOCK_LUA,
            1,
            self._turn_lock_key(session_id),
            worker_id,
            str(ttl_s),
        )
        return bool(int(renewed))

    async def release_turn_lock(self, session_id: str, worker_id: str) -> None:
        await self._client.eval(
            _RELEASE_LOCK_LUA,
            1,
            self._turn_lock_key(session_id),
            worker_id,
        )

    async def get_turn_owner(self, session_id: str) -> str | None:
        value = await self._client.get(self._turn_lock_key(session_id))
        return str(value) if value is not None else None

    async def publish_interrupt(self, session_id: str, ttl_s: int = 60) -> None:
        key = self._interrupt_key(session_id)
        pipe = self._client.pipeline()
        pipe.set(key, "1", ex=ttl_s)
        pipe.publish(key, "interrupt")
        await pipe.execute()

    async def has_interrupt(self, session_id: str) -> bool:
        return bool(await self._client.exists(self._interrupt_key(session_id)))

    async def clear_interrupt(self, session_id: str) -> None:
        await self._client.delete(self._interrupt_key(session_id))

    async def get_embedding_cache(self, sha256_key: str) -> list[float] | None:
        raw = await self._client.get(f"emb:cache:{sha256_key}")
        if raw is None:
            return None
        return [float(x) for x in json.loads(raw)]

    async def set_embedding_cache(
        self, sha256_key: str, vector: list[float], ttl_s: int = 3600
    ) -> None:
        await self._client.set(f"emb:cache:{sha256_key}", json.dumps(vector), ex=ttl_s)

    async def close(self) -> None:
        await self._client.aclose()

    async def publish_project_files_changed(
        self, owner_id: uuid.UUID, project_id: uuid.UUID, revision: int,
    ) -> None:
        await self._client.publish(
            f"user:events:{owner_id}",
            json.dumps({
                "type": "project.files_changed", "project_id": str(project_id),
                "files_revision": revision,
            }),
        )


class InMemoryCoordinator:
    """In-process async coordinator strictly for unit/integration tests without Redis."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._rate_hits: dict[str, list[float]] = {}
        self._turn_locks: dict[str, tuple[str, float]] = {}
        self._interrupts: dict[str, float] = {}
        self._emb_cache: dict[str, tuple[list[float], float]] = {}

    async def check_rate_limit(self, user_id: str, limit: int = 20, window_s: int = 60) -> None:
        async with self._lock:
            now = time.monotonic()
            cutoff = now - window_s
            hits = [t for t in self._rate_hits.get(user_id, []) if t > cutoff]
            if len(hits) >= limit:
                self._rate_hits[user_id] = hits
                raise RateLimitError(f"Rate limit exceeded ({limit} requests / {window_s}s)")
            hits.append(now)
            self._rate_hits[user_id] = hits

    async def acquire_turn_lock(self, session_id: str, worker_id: str, ttl_s: int = 360) -> bool:
        async with self._lock:
            now = time.monotonic()
            existing = self._turn_locks.get(session_id)
            if existing is not None and existing[1] > now:
                return False
            self._turn_locks[session_id] = (worker_id, now + ttl_s)
            return True

    async def renew_turn_lock(self, session_id: str, worker_id: str, ttl_s: int = 360) -> bool:
        async with self._lock:
            existing = self._turn_locks.get(session_id)
            if existing is None or existing[0] != worker_id:
                return False
            self._turn_locks[session_id] = (worker_id, time.monotonic() + ttl_s)
            return True

    async def release_turn_lock(self, session_id: str, worker_id: str) -> None:
        async with self._lock:
            existing = self._turn_locks.get(session_id)
            if existing is not None and existing[0] == worker_id:
                self._turn_locks.pop(session_id, None)

    async def get_turn_owner(self, session_id: str) -> str | None:
        async with self._lock:
            now = time.monotonic()
            existing = self._turn_locks.get(session_id)
            if existing is None or existing[1] <= now:
                self._turn_locks.pop(session_id, None)
                return None
            return existing[0]

    async def publish_interrupt(self, session_id: str, ttl_s: int = 60) -> None:
        async with self._lock:
            self._interrupts[session_id] = time.monotonic() + ttl_s

    async def has_interrupt(self, session_id: str) -> bool:
        async with self._lock:
            exp = self._interrupts.get(session_id)
            if exp is None or exp <= time.monotonic():
                self._interrupts.pop(session_id, None)
                return False
            return True

    async def clear_interrupt(self, session_id: str) -> None:
        async with self._lock:
            self._interrupts.pop(session_id, None)

    async def get_embedding_cache(self, sha256_key: str) -> list[float] | None:
        async with self._lock:
            item = self._emb_cache.get(sha256_key)
            if item is None or item[1] <= time.monotonic():
                self._emb_cache.pop(sha256_key, None)
                return None
            return list(item[0])

    async def set_embedding_cache(
        self, sha256_key: str, vector: list[float], ttl_s: int = 3600
    ) -> None:
        async with self._lock:
            self._emb_cache[sha256_key] = (list(vector), time.monotonic() + ttl_s)

    async def close(self) -> None:
        return None

    async def publish_project_files_changed(
        self, owner_id: uuid.UUID, project_id: uuid.UUID, revision: int,
    ) -> None:
        # The in-memory coordinator has no notification subscribers.
        return None
