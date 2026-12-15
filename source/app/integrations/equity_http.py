"""Bounded transport recovery for read-only US equity history requests."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

import httpx

log = logging.getLogger("uvicorn.error")


async def request_history(
    source: str, send: Callable[[], Awaitable[httpx.Response]]
) -> httpx.Response:
    """Retry transient failures on the same route, inside the reader's single 15-second deadline.

    Only used for public GETs and FINRA's read-only query POST. Reuse the
    request parameters and observation cutoff. Parse and validate only once.
    """
    delays = (0.25, 0.75)
    attempt = 1
    while True:
        try:
            response = await send()
        except (
            httpx.NetworkError,
            httpx.TimeoutException,
            httpx.ProxyError,
            httpx.RemoteProtocolError,
        ) as error:
            if attempt > len(delays):
                raise
            reason = type(error).__name__
        else:
            if (
                attempt > len(delays)
                or response.status_code not in (500, 502, 503, 504)
                or "Retry-After" in response.headers
            ):
                response.raise_for_status()
                if attempt > 1:
                    log.info("equity_http_recovered source=%s attempt=%s", source, attempt)
                return response
            reason = f"http_{response.status_code}"
        log.warning("equity_http_retry source=%s attempt=%s reason=%s", source, attempt + 1, reason)
        await asyncio.sleep(delays[attempt - 1])
        attempt += 1
