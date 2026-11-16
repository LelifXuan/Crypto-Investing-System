from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from copy import deepcopy
from weakref import WeakSet


class SharedQueryCache:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._entries: dict[str, tuple[float, object]] = {}
        self._inflight: dict[str, asyncio.Task] = {}
        self._tokens: dict[str, object] = {}
        self._revoked: WeakSet[asyncio.Task] = WeakSet()

    @staticmethod
    def _now() -> float:
        return time.monotonic()

    async def get(self, key: str) -> object | None:
        async with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if expires_at <= self._now():
                self._entries.pop(key, None)
                return None
            return deepcopy(value)

    async def set(self, key: str, value: object, ttl_seconds: int) -> object:
        async with self._lock:
            self._tokens[key] = object()
            self._inflight.pop(key, None)
            self._entries[key] = (self._now() + max(1, ttl_seconds), deepcopy(value))
        return value

    async def get_or_set(
        self,
        key: str,
        ttl_seconds: int,
        producer: Callable[[], Awaitable[object]],
    ) -> object:
        while True:
            cached = await self.get(key)
            if cached is not None:
                return cached

            async with self._lock:
                entry = self._entries.get(key)
                if entry is not None and entry[0] > self._now():
                    return deepcopy(entry[1])
                task = self._inflight.get(key)
                owner = task is None
                if owner:
                    token = object()
                    self._tokens[key] = token
                    task = asyncio.create_task(
                        self._produce(key, token, ttl_seconds, producer),
                        name=f"shared-query-cache:{key}",
                    )
                    task.add_done_callback(
                        lambda done: None if done.cancelled() else done.exception()
                    )
                    self._inflight[key] = task
            try:
                return deepcopy(await asyncio.shield(task))
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    if owner and not task.done():
                        # The producer can close over the creating request's
                        # DB session. Stop it before that request releases the
                        # session; other waiters retry with their own producer.
                        async with self._lock:
                            if not task.done():
                                self._revoked.add(task)
                                if self._inflight.get(key) is task:
                                    self._inflight.pop(key, None)
                                if self._tokens.get(key) is token:
                                    self._tokens.pop(key, None)
                                task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                    raise
                if task in self._revoked:
                    continue
                raise

    async def _produce(
        self,
        key: str,
        token: object,
        ttl_seconds: int,
        producer: Callable[[], Awaitable[object]],
    ) -> object:
        try:
            value = await producer()
            async with self._lock:
                if self._tokens.get(key) is token:
                    self._entries[key] = (self._now() + max(1, ttl_seconds), deepcopy(value))
            return value
        finally:
            async with self._lock:
                if self._inflight.get(key) is asyncio.current_task():
                    self._inflight.pop(key, None)

    async def invalidate_prefix(self, prefix: str) -> None:
        async with self._lock:
            keys = {key for key in (*self._entries, *self._tokens) if key.startswith(prefix)}
            for key in keys:
                self._entries.pop(key, None)
                self._tokens.pop(key, None)
                self._inflight.pop(key, None)

    async def clear(self) -> None:
        async with self._lock:
            self._entries.clear()
            self._tokens.clear()
            self._inflight.clear()


shared_query_cache = SharedQueryCache()
