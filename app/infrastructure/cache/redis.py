import asyncio
import hashlib
import inspect
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import redis.asyncio as redis
from redis.exceptions import RedisError

from app.core.config import IS_WORKER_RUNTIME, get_settings

logger = logging.getLogger(__name__)
MISSING = object()
# The Workers runtime cannot open TLS/TCP Redis connections reliably; any failure falls back
# to the process-local TTL cache instead of failing the request.
_CACHE_ERRORS: tuple[type[BaseException], ...] = (Exception,) if IS_WORKER_RUNTIME else (RedisError, OSError)


class LocalTTLCache:
    """Process-local emergency fallback, never presented as a distributed cache."""

    def __init__(self) -> None:
        self.values: dict[str, tuple[float, Any]] = {}

    def get(self, key: str) -> Any:
        item = self.values.get(key)
        if not item:
            return None
        expires, value = item
        if expires < time.monotonic():
            self.values.pop(key, None)
            return None
        return value

    def set(self, key: str, value: Any, ttl: int) -> None:
        self.values[key] = (time.monotonic() + ttl, value)

    def add(self, key: str, value: Any, ttl: int) -> bool:
        if self.get(key) is not None:
            return False
        self.set(key, value, ttl)
        return True

    def delete(self, key: str) -> None:
        self.values.pop(key, None)

    def incr(self, key: str, ttl: int, amount: int = 1) -> int:
        value = int(self.get(key) or 0) + amount
        self.set(key, value, ttl)
        return value


class _NullPubSub:
    """No-op Pub/Sub used by the Worker-local cache fallback."""

    async def subscribe(self, *args, **kwargs) -> None:
        return None

    async def unsubscribe(self, *args, **kwargs) -> None:
        return None

    async def close(self) -> None:
        return None

    async def listen(self):
        while True:
            await asyncio.Event().wait()
            yield {}  # pragma: no cover - only reached if the event is ever set


class _NullRedisClient:
    """Stand-in client so in-process WebSocket fan-out still works on Workers."""

    async def publish(self, *args, **kwargs) -> int:
        return 0

    def pubsub(self) -> _NullPubSub:
        return _NullPubSub()


class SafeRedisCache:
    def __init__(self) -> None:
        settings = get_settings()
        # Workers isolates get a fresh event loop per invocation and cannot hold persistent
        # TCP/TLS Redis connections; use the in-isolate TTL fallback there.
        self.use_redis = not IS_WORKER_RUNTIME
        if self.use_redis:
            self.pool = redis.ConnectionPool.from_url(
                settings.redis_url,
                max_connections=settings.redis_max_connections,
                socket_timeout=settings.redis_socket_timeout,
                socket_connect_timeout=settings.redis_socket_timeout,
            )
            self.client = redis.Redis(connection_pool=self.pool)
        else:
            self.pool = None
            self.client = _NullRedisClient()
        self.fallback = LocalTTLCache()
        self.metrics = {'hits': 0, 'misses': 0, 'errors': 0}

    async def close(self) -> None:
        if not self.use_redis:
            return
        await self.client.aclose()
        await self.pool.disconnect()

    async def ping(self) -> bool:
        if not self.use_redis:
            return False
        try:
            result = self.client.ping()
            return bool(await result if inspect.isawaitable(result) else result)
        except Exception:  # noqa: BLE001 - Redis ping failure simply returns False
            return False

    def _error(self, operation: str, exc: Exception) -> None:
        self.metrics['errors'] += 1
        logger.warning('Redis %s failed; using local fallback: %s', operation, type(exc).__name__)

    async def get_json(self, key: str, default: Any = None) -> Any:
        if self.use_redis:
            try:
                raw = await self.client.get(key)
                if raw is None:
                    self.metrics['misses'] += 1
                    return self.fallback.get(key) if self.fallback.get(key) is not None else default
                self.metrics['hits'] += 1
                return json.loads(raw)
            except _CACHE_ERRORS as exc:
                self._error('get', exc)
        value = self.fallback.get(key)
        return default if value is None else value

    async def set_json(self, key: str, value: Any, ttl: int) -> None:
        if self.use_redis:
            try:
                await self.client.set(key, json.dumps(value, default=str), ex=ttl)
            except _CACHE_ERRORS as exc:
                self._error('set', exc)
        self.fallback.set(key, value, ttl)

    async def add(self, key: str, value: Any, ttl: int) -> bool:
        if self.use_redis:
            try:
                return bool(await self.client.set(key, value, ex=ttl, nx=True))
            except _CACHE_ERRORS as exc:
                self._error('add', exc)
        return self.fallback.add(key, value, ttl)

    async def delete(self, *keys: str) -> None:
        if not keys:
            return
        if self.use_redis:
            try:
                await self.client.delete(*keys)
            except _CACHE_ERRORS as exc:
                self._error('delete', exc)
        for key in keys:
            self.fallback.delete(key)

    async def increment(self, key: str, ttl: int, amount: int = 1) -> int:
        if self.use_redis:
            try:
                async with self.client.pipeline(transaction=True) as pipe:
                    pipe.incrby(key, amount)
                    pipe.expire(key, ttl, nx=True)
                    count, _ = await pipe.execute()
                    return int(count)
            except _CACHE_ERRORS as exc:
                self._error('increment', exc)
        return self.fallback.incr(key, ttl, amount)

    async def get_or_set_json(self, key: str, builder: Callable[[], Awaitable[Any]], ttl: int) -> Any:
        value = await self.get_json(key, MISSING)
        if value is not MISSING:
            return value
        lock_key = f'lock:{key}'
        if await self.add(lock_key, 1, 10):
            try:
                value = await builder()
                await self.set_json(key, value, ttl)
                return value
            finally:
                await self.delete(lock_key)
        for _ in range(3):
            await asyncio.sleep(0.05)
            value = await self.get_json(key, MISSING)
            if value is not MISSING:
                return value
        return await builder()

    async def namespace_version(self, namespace: str) -> int:
        return int(await self.get_json(f'ns:{namespace}', 0) or 0)

    async def bump_namespace(self, namespace: str) -> None:
        await self.increment(f'ns:{namespace}', 60 * 60 * 24 * 365)

    async def rate_limit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        count = await self.increment(key, window_seconds)
        return count <= limit, max(0, limit - count)

    def pubsub(self):
        return self.client.pubsub()


cache = SafeRedisCache()


def filter_hash(params: dict[str, Any]) -> str:
    normalized = json.dumps(params, sort_keys=True, default=str, separators=(',', ':'))
    return hashlib.sha256(normalized.encode()).hexdigest()[:20]
