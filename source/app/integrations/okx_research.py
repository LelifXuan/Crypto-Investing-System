"""Public-only OKX adapter. Does not share candles with legacy Gate series."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

import httpx

from app.schemas.research import ResearchCandle, ResearchHistory, ResearchSeries
from app.services.network.http_client_factory import client_for_source

BASE_URL = "https://www.okx.com"
HISTORY_PATH = "/api/v5/market/history-candles"
logger = logging.getLogger(__name__)


class ResearchSourceError(RuntimeError):
    """A source failure is availability, never a market direction."""


class OKXResearchRateLimit:
    """Share the public request budget across concurrent series and retries."""

    def __init__(self):
        self._lock = asyncio.Lock()
        self._last_request = 0.0

    async def acquire(self):
        async with self._lock:
            loop = asyncio.get_running_loop()
            delay = 0.25 - (loop.time() - self._last_request)
            if delay > 0:
                await asyncio.sleep(delay)
            self._last_request = loop.time()


class OKXResearchClient:
    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        observer: Callable[[str, dict, bytes, datetime], Awaitable[None]] | None = None,
        rate_limit: OKXResearchRateLimit | None = None,
    ):
        self._client = client
        self._observer = observer
        self._rate_limit = rate_limit or OKXResearchRateLimit()
        self._request_lock = asyncio.Lock()

    async def _get(self, path: str, params: dict) -> dict:
        # This is a low-frequency research reader: <= 4 req/s per instance,
        # sequential pagination, bounded retries, and no execution credentials.
        async with self._request_lock:
            for attempt in range(3):
                await self._rate_limit.acquire()
                try:
                    if self._client is not None:
                        response = await self._client.get(BASE_URL + path, params=params)
                    else:
                        async with client_for_source("okx", timeout=20, trust_env=False) as client:
                            response = await client.get(BASE_URL + path, params=params)
                    if response.status_code == 429 or response.status_code >= 500:
                        if attempt < 2:
                            await asyncio.sleep(1 + attempt)
                            continue
                    response.raise_for_status()
                    result = response.json()
                    if not isinstance(result, dict):
                        raise ResearchSourceError("okx_invalid_response_shape")
                    if result.get("code") == "50011" and attempt < 2:
                        await asyncio.sleep(1 + attempt)
                        continue
                    if result.get("code") != "0" or not isinstance(result.get("data"), list):
                        raise ResearchSourceError(f"okx_api_error:{result.get('code', 'invalid')}")
                    if self._observer:
                        await self._observer(
                            BASE_URL + path,
                            params.copy(),
                            response.content,
                            datetime.now(timezone.utc),
                        )
                    if attempt:
                        logger.info("okx_request_recovered attempt=%s/3", attempt + 1)
                    return result
                except httpx.TransportError as exc:
                    # Keep the source factory's detected proxy on every
                    # attempt. A transient CONNECT/TLS failure must not end
                    # pagination immediately or trigger a direct-route escape.
                    logger.warning(
                        "okx_transport_failed attempt=%s/3 error=%s retry=%s",
                        attempt + 1,
                        type(exc).__name__,
                        attempt < 2,
                    )
                    if attempt < 2:
                        await asyncio.sleep(1 + attempt)
                        continue
                    raise ResearchSourceError(f"okx_unavailable:{type(exc).__name__}") from exc
                except (httpx.HTTPError, ValueError) as exc:
                    raise ResearchSourceError(f"okx_unavailable:{type(exc).__name__}") from exc
        raise ResearchSourceError("okx_rate_limited")

    async def history(self, series: ResearchSeries, *, max_bars: int = 5000) -> ResearchHistory:
        # C71/D1：OKX 专用 client 只服务 okx 序列。Gate 身份不得拿来请求 OKX
        # （HTTP 前拒绝，不取数、不贴标签）。Gate 取源走 Gate 归档链路。
        if series.provider != "okx":
            raise ResearchSourceError(f"okx_client_rejects_non_okx_series:{series.provider}")
        if not 1 <= max_bars <= 10000:
            raise ValueError("max_bars outside 1..10000")
        rows: dict[int, ResearchCandle] = {}
        after: int | None = None
        exhausted = False
        for _page in range((max_bars + 299) // 300 + 2):
            params = {"instId": series.instrument, "bar": series.okx_bar, "limit": "300"}
            if after is not None:
                params["after"] = str(after)
            payload = await self._get(HISTORY_PATH, params)
            data = payload["data"]
            if not data:
                exhausted = True
                break
            page_stamps = []
            for raw in data:
                if not isinstance(raw, list) or len(raw) != 9 or raw[8] not in {"0", "1"}:
                    raise ResearchSourceError("okx_invalid_candle_shape")
                try:
                    candle = ResearchCandle(
                        ts_open=int(raw[0]),
                        open=raw[1],
                        high=raw[2],
                        low=raw[3],
                        close=raw[4],
                        volume=raw[5],
                        quote_volume=raw[7],
                        closed=raw[8] == "1",
                    )
                except (TypeError, ValueError) as exc:
                    raise ResearchSourceError("okx_invalid_candle_value") from exc
                page_stamps.append(candle.ts_open)
                previous = rows.get(candle.ts_open)
                if previous and previous != candle:
                    # The current open bar may change. Conflicting closed facts
                    # need a new retrieval rather than silently mixing revisions.
                    if previous.closed and candle.closed:
                        raise ResearchSourceError("okx_conflicting_closed_candle")
                    candle = previous if previous.closed else candle
                rows[candle.ts_open] = candle
            oldest = min(page_stamps)
            if after is not None and oldest >= after:
                raise ResearchSourceError("okx_pagination_no_progress")
            after = oldest
            if len(rows) >= max_bars:
                break
        if not rows:
            raise ResearchSourceError("okx_instrument_or_history_unavailable")
        return ResearchHistory(
            series=series,
            candles=tuple(rows[key] for key in sorted(rows)[-max_bars:]),
            received_at=datetime.now(timezone.utc),
            source_url=BASE_URL + HISTORY_PATH,
            exhausted=exhausted,
        )
