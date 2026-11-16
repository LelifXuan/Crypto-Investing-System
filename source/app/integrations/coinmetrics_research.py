"""Public daily exchange-transfer client; no account or trading credentials."""

import asyncio
import json
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from time import monotonic

import httpx

from app.integrations.coinmetrics_parser import (
    METRICS,
    CoinMetricsSourceError,
    report_gap,
    row_fact,
)
from app.services.network.http_client_factory import client_for_source

BASE = "https://community-api.coinmetrics.io"
REFERENCE_PATH = "/v4/reference-data/asset-metrics"
FLOW_PATH = "/v4/timeseries/asset-metrics"


class RequestBudget:
    """One process-wide reservation budget, safe across threads and loops."""

    def __init__(self, *, spacing=0.8, clock=monotonic, sleep=asyncio.sleep):
        self.spacing, self.clock, self.sleep = spacing, clock, sleep
        self.lock, self.next_at = threading.Lock(), 0

    async def acquire(self):
        with self.lock:
            now = self.clock()
            reserved = max(now, self.next_at)
            self.next_at = reserved + self.spacing
        if reserved > now:
            await self.sleep(reserved - now)


BUDGET = RequestBudget()


def strict_json(raw):
    def reject_constant(value):
        raise ValueError("nonfinite JSON constant")

    try:
        value = json.loads(raw, parse_float=Decimal, parse_constant=reject_constant)
    except (ValueError, UnicodeError) as exc:
        raise CoinMetricsSourceError("coinmetrics_document_invalid_json") from exc
    if not isinstance(value, dict) or value.get("error") or not isinstance(value.get("data"), list):
        raise CoinMetricsSourceError("coinmetrics_document_schema_changed")
    return value


class CoinMetricsClient:
    def __init__(self, *, client=None, clock=None, observer=None, budget=None):
        self.client = client
        self.clock = clock or (lambda: datetime.now(UTC))
        self.observer, self.budget = observer, budget or BUDGET
        self.omitted_reports = []

    async def get(self, path, params):
        # Both paths and metrics are code-owned. No API key or credentials,
        # and no user-supplied pagination/redirect URL is ever followed.
        if path not in {REFERENCE_PATH, FLOW_PATH}:
            raise CoinMetricsSourceError("coinmetrics_request_path_invalid")
        for attempt in range(3):
            await self.budget.acquire()
            try:
                if self.client is None:
                    async with client_for_source(
                        "coinmetrics", timeout=15, trust_env=False
                    ) as client:
                        response = await client.get(
                            BASE + path, params=params, follow_redirects=False
                        )
                else:
                    response = await self.client.get(
                        BASE + path, params=params, follow_redirects=False
                    )
            except httpx.HTTPError as exc:
                raise CoinMetricsSourceError("coinmetrics_transport_unavailable") from exc
            received_at = self.clock()
            if self.observer:
                await self.observer(path, params, response, received_at)
            if response.status_code == 429 or response.status_code >= 500:
                if attempt < 2:
                    await asyncio.sleep(1 + attempt)
                    continue
            if response.status_code in {401, 403}:
                raise CoinMetricsSourceError("coinmetrics_endpoint_not_entitled")
            if response.status_code != 200:
                raise CoinMetricsSourceError("coinmetrics_http_unavailable")
            if len(response.content) > 2000000:
                raise CoinMetricsSourceError("coinmetrics_response_too_large")
            return strict_json(response.content), received_at
        raise CoinMetricsSourceError("coinmetrics_retry_budget_exhausted")

    async def flows(self, asset, *, days=8):
        if asset not in {"BTC", "ETH"} or type(days) is not int or not 1 <= days <= 14:
            raise CoinMetricsSourceError("coinmetrics_request_scope_invalid")
        now = self.clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise CoinMetricsSourceError("coinmetrics_clock_requires_timezone")
        now = now.astimezone(UTC)
        metrics = ",".join(METRICS.values())
        reference, reference_at = await self.get(REFERENCE_PATH, {"metrics": metrics})
        params = {
            "assets": asset.lower(),
            "metrics": metrics,
            "frequency": "1d",
            "start_time": (now.date() - timedelta(days=days)).isoformat(),
            "end_time": (now.date() - timedelta(days=1)).isoformat(),
            "page_size": days + 1,
        }
        document, received_at = await self.get(FLOW_PATH, params)
        if not reference_at <= received_at:
            raise CoinMetricsSourceError("coinmetrics_local_clock_moved_backwards")
        results, self.omitted_reports = parse_window(
            document, reference, asset=asset, received_at=received_at, days=days, requested_at=now
        )
        return results


def parse_window(document, reference, *, asset, received_at, days, requested_at):
    results, labels, gaps = [], set(), []
    rows = document["data"]
    if document.get("next_page_url") or not 1 <= len(rows) <= days:
        raise CoinMetricsSourceError("coinmetrics_window_incomplete_or_empty")
    for row in rows:
        gap = report_gap(row, reference, asset=asset, received_at=received_at)
        label = datetime.fromisoformat(row["time"].replace("Z", "+00:00")).date()
        if (
            label in labels
            or not requested_at.date() - timedelta(days=days) <= label < requested_at.date()
        ):
            raise CoinMetricsSourceError("coinmetrics_response_window_or_duplicate_invalid")
        labels.add(label)
        if gap:
            gaps.append(gap)
            continue
        fact, normalized = row_fact(row, reference, asset=asset, received_at=received_at)
        results.append((fact, normalized))
    if not results:
        raise CoinMetricsSourceError("coinmetrics_no_complete_reports")
    return sorted(results, key=lambda pair: pair[0].event_time), gaps
