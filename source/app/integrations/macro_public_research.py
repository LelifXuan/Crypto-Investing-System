"""Public reads. Feed-discovered URLs must pass the parser's allowlist."""

import asyncio
import re
import threading
from datetime import UTC, datetime
from time import monotonic

import httpx

from app.integrations.macro_public_parser import (
    RSS,
    MacroSourceError,
    forecasts,
    latest_statement,
    policy_fact,
)
from app.schemas.research_macro import FORECAST_URL
from app.services.network.http_client_factory import client_for_source


class RequestBudget:
    def __init__(self, spacing=1):
        self.spacing, self.next_at, self.lock = spacing, 0, threading.Lock()

    async def acquire(self):
        with self.lock:
            now = monotonic()
            slot = max(now, self.next_at)
            self.next_at = slot + self.spacing
        if slot > now:
            await asyncio.sleep(slot - now)


BUDGET = RequestBudget()


class MacroPublicClient:
    def __init__(self, *, client=None, clock=None, observer=None, budget=None):
        self.client, self.observer = client, observer
        self.clock = clock or (lambda: datetime.now(UTC))
        self.budget = budget or BUDGET

    async def get(self, source, url):
        allowed = (
            source == "fed_policy"
            and (
                url == RSS
                or re.fullmatch(
                    r"https://www\.federalreserve\.gov/newsevents/pressreleases/monetary\d{8}[a-z]\.htm",
                    url,
                )
            )
            or source == "ff_forecasts"
            and url == FORECAST_URL
        )
        if not allowed:
            raise MacroSourceError("macro_public_request_scope_invalid")
        for attempt in range(3):
            await self.budget.acquire()
            try:
                if self.client is None:
                    async with client_for_source(
                        "fed" if source == "fed_policy" else "forex_factory",
                        timeout=15,
                        trust_env=False,
                    ) as client:
                        response = await client.get(url, follow_redirects=False)
                else:
                    response = await self.client.get(url, follow_redirects=False)
            except httpx.HTTPError as error:
                raise MacroSourceError("macro_public_transport_unavailable") from error
            received = self.clock()
            if self.observer:
                await self.observer(source, url, response, received)
            if response.status_code in {401, 403}:
                raise MacroSourceError("macro_public_access_unavailable")
            if response.status_code in {429, 500, 502, 503, 504} and attempt < 2:
                await asyncio.sleep(1 + attempt)
                continue
            if response.status_code != 200:
                raise MacroSourceError("macro_public_http_unavailable")
            if len(response.content) > 1000000:
                raise MacroSourceError("macro_public_document_oversized")
            return response.content, received
        raise MacroSourceError("macro_public_retry_exhausted")

    async def fetch(self, source):
        if source == "fed_policy":
            feed, feed_at = await self.get(source, RSS)
            statement = latest_statement(feed, received_at=feed_at)
            document, at = await self.get(source, statement["url"])
            if at < feed_at:
                raise MacroSourceError("macro_local_clock_moved_backwards")
            return [policy_fact(document.decode("utf-8"), statement, received_at=at)]
        if source == "ff_forecasts":
            document, at = await self.get(source, FORECAST_URL)
            return forecasts(document, received_at=at)
        raise MacroSourceError("macro_public_source_not_supported")
