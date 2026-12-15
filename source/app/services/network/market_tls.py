"""Verified TLS configuration for the public Gate and OKX chart clients."""

import asyncio
import logging
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _Preparation:
    task: asyncio.Task[ssl.SSLContext | bool]
    users: int = 0


# ASGI request tasks do not inherit lifespan ContextVars. Use one entry per
# serving loop, removed when its last application exits. No HTTP state is shared.
_active: dict[asyncio.AbstractEventLoop, _Preparation] = {}


async def _prepare() -> ssl.SSLContext | bool:
    try:
        # Match HTTPX's verified trust_env=False default. A proxy transport
        # otherwise loads the same CA bundle again on the event-loop thread.
        return await asyncio.to_thread(httpx.create_ssl_context, verify=True, trust_env=False)
    except Exception as exc:
        # An offline startup must remain possible. True lets HTTPX retry its
        # normal verified setup on demand and propagate any persistent error.
        logger.warning("market_tls_preparation_failed error=%s", type(exc).__name__)
        return True


@asynccontextmanager
async def market_tls_lifespan() -> AsyncIterator[None]:
    loop = asyncio.get_running_loop()
    entry = _active.get(loop)
    if entry is None:
        entry = _Preparation(asyncio.create_task(_prepare(), name="market-tls"))
        _active[loop] = entry
    entry.users += 1
    try:
        yield
    finally:
        entry.users -= 1
        if not entry.users:
            del _active[loop]
            await asyncio.shield(entry.task)


async def market_tls_verify() -> ssl.SSLContext | bool:
    """Only for default HTTP/1.1 market clients without client certificates."""
    entry = _active.get(asyncio.get_running_loop())
    if entry is None:
        return True
    # Cancelling one page load must not interrupt another page or the worker.
    return await asyncio.shield(entry.task)
