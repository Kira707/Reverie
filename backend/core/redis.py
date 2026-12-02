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


# Execution presence is separate from ownership and survives until cleanup finishes.
_WORK_LEASE_LUA = """
local key, token, op = KEYS[1], ARGV[1], ARGV[2]
local clock = redis.call('TIME')
local now = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000)
redis.call('ZREMRANGEBYSCORE', key, '-inf', now)
if op == 'count' then
    if token ~= '' then
        return redis.call('ZSCORE', key, token) and 1 or 0
    end
    return redis.call('ZCARD', key)
end
if op == 'renew' and not redis.call('ZSCORE', key, token) then
    return 0
end
local ttl_ms = tonumber(ARGV[3])
redis.call('ZADD', key, now + ttl_ms, token)
if redis.call('PTTL', key) < ttl_ms then
    redis.call('PEXPIRE', key, ttl_ms)
end
return 1
"""


class CoordinationBackend(Protocol):
    async def check_rate_limit(self, user_id: str, limit: int = 20, window_s: int = 60) -> None: ...
    async def acquire_turn_lock(self, session_id: str, owner_token: str, ttl_s: int = 360) -> bool: ...
    async def renew_turn_lock(self, session_id: str, owner_token: str, ttl_s: int = 360) -> bool: ...
    async def release_turn_lock(self, session_id: str, owner_token: str) -> None: ...
    async def get_turn_owner(self, session_id: str) -> str | None: ...
    async def register_work(self, scope: str, token: str, ttl_s: int) -> None: ...
    async def renew_work(self, scope: str, token: str, ttl_s: int) -> bool: ...
    async def release_work(self, scope: str, token: str) -> None: ...
    async def has_work(self, scope: str, *, token: str | None = None) -> bool: ...
    async def publish_interrupt(self, session_id: str, ttl_s: int = 60) -> None: ...
    async def has_interrupt(self, session_id: str) -> bool: ...
    async def clear_interrupt(self, session_id: str) -> None: ...
    async def get_embedding_cache(self, sha256_key: str) -> list[float] | None: ...
    async def set_embedding_cache(
        self, sha256_key: str, vector: list[float], ttl_s: int = 3600
    ) -> None: ...
    async def close(self) -> None: ...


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

    async def acquire_turn_lock(self, session_id: str, owner_token: str, ttl_s: int = 360) -> bool:
        result = await self._client.set(
            self._turn_lock_key(session_id),
            owner_token,
            nx=True,
            ex=ttl_s,
        )
        return bool(result)

    async def renew_turn_lock(self, session_id: str, owner_token: str, ttl_s: int = 360) -> bool:
        renewed = await self._client.eval(
            _RENEW_LOCK_LUA,
            1,
            self._turn_lock_key(session_id),
            owner_token,
            str(ttl_s),
        )
        return bool(int(renewed))

    async def release_turn_lock(self, session_id: str, owner_token: str) -> None:
        await self._client.eval(
            _RELEASE_LOCK_LUA,
            1,
            self._turn_lock_key(session_id),
            owner_token,
        )

    async def get_turn_owner(self, session_id: str) -> str | None:
        value = await self._client.get(self._turn_lock_key(session_id))
        return str(value) if value is not None else None

    @staticmethod
    def _work_key(scope: str) -> str:
        return f"work:active:{scope}"

    async def register_work(self, scope: str, token: str, ttl_s: int) -> None:
        await self._client.eval(
            _WORK_LEASE_LUA, 1, self._work_key(scope), token, "register", ttl_s * 1000,
        )

    async def renew_work(self, scope: str, token: str, ttl_s: int) -> bool:
        return bool(await self._client.eval(
            _WORK_LEASE_LUA, 1, self._work_key(scope), token, "renew", ttl_s * 1000,
        ))

    async def release_work(self, scope: str, token: str) -> None:
        await self._client.zrem(self._work_key(scope), token)

    async def has_work(self, scope: str, *, token: str | None = None) -> bool:
        return bool(await self._client.eval(
            _WORK_LEASE_LUA, 1, self._work_key(scope), token or "", "count",
        ))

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


class InMemoryCoordinator:
    """In-process async coordinator strictly for unit/integration tests without Redis."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._rate_hits: dict[str, list[float]] = {}
        self._turn_locks: dict[str, tuple[str, float]] = {}
        self._work_leases: dict[str, dict[str, float]] = {}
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

    async def acquire_turn_lock(self, session_id: str, owner_token: str, ttl_s: int = 360) -> bool:
        async with self._lock:
            now = time.monotonic()
            existing = self._turn_locks.get(session_id)
            if existing is not None and existing[1] > now:
                return False
            self._turn_locks[session_id] = (owner_token, now + ttl_s)
            return True

    async def renew_turn_lock(self, session_id: str, owner_token: str, ttl_s: int = 360) -> bool:
        async with self._lock:
            existing = self._turn_locks.get(session_id)
            now = time.monotonic()
            if existing is None or existing[0] != owner_token or existing[1] <= now:
                return False
            self._turn_locks[session_id] = (owner_token, now + ttl_s)
            return True

    async def release_turn_lock(self, session_id: str, owner_token: str) -> None:
        async with self._lock:
            existing = self._turn_locks.get(session_id)
            if existing is not None and existing[0] == owner_token:
                self._turn_locks.pop(session_id, None)

    async def get_turn_owner(self, session_id: str) -> str | None:
        async with self._lock:
            now = time.monotonic()
            existing = self._turn_locks.get(session_id)
            if existing is None or existing[1] <= now:
                self._turn_locks.pop(session_id, None)
                return None
            return existing[0]

    async def register_work(self, scope: str, token: str, ttl_s: int) -> None:
        async with self._lock:
            self._work_leases.setdefault(scope, {})[token] = time.monotonic() + ttl_s

    async def renew_work(self, scope: str, token: str, ttl_s: int) -> bool:
        async with self._lock:
            jobs = self._work_leases.get(scope, {})
            now = time.monotonic()
            if jobs.get(token, 0) <= now:
                return False
            jobs[token] = now + ttl_s
            return True

    async def release_work(self, scope: str, token: str) -> None:
        async with self._lock:
            jobs = self._work_leases.get(scope)
            if jobs is not None:
                jobs.pop(token, None)
                if not jobs:
                    self._work_leases.pop(scope, None)

    async def has_work(self, scope: str, *, token: str | None = None) -> bool:
        async with self._lock:
            now = time.monotonic()
            jobs = {token: deadline for token, deadline in self._work_leases.get(scope, {}).items()
                    if deadline > now}
            if jobs:
                self._work_leases[scope] = jobs
            else:
                self._work_leases.pop(scope, None)
            return token in jobs if token is not None else bool(jobs)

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
