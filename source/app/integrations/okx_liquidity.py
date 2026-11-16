"""Read-only OKX public liquidity with task-local archived request receipts."""

import asyncio
import json
from contextvars import ContextVar
from datetime import datetime, timezone

from app.integrations.okx_research import BASE_URL, OKXResearchClient, ResearchSourceError
from app.schemas.research_liquidity import LiquidityCapture
from app.schemas.research_price import ResearchSourceDocument
from app.services.research_liquidity_parser import (
    MAX_CLOCK_AHEAD_MS,
    PATHS,
    SPEC_PATH,
    epoch_milliseconds,
    parse_instrument,
    parse_liquidity,
    uint,
)


def unique_json(content):
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("okx_liquidity_duplicate_json_key")
            result[key] = value
        return result

    return json.loads(content, object_pairs_hook=object_pairs)


class OKXLiquidityClient:
    def __init__(self, documents, *, client=None, clock=None):
        self.documents = documents
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._capture = ContextVar("okx_liquidity_documents", default=None)
        self.http = OKXResearchClient(client, observer=self._observe)

    async def _observe(self, url, parameters, body, received_at):
        capture = self._capture.get()
        if capture is None or url not in {BASE_URL + path for path in (SPEC_PATH, *PATHS.values())}:
            raise ResearchSourceError("okx_liquidity_archive_request_mismatch")
        unique_json(body)
        digest = await asyncio.to_thread(self.documents.put, body)
        capture.append(
            ResearchSourceDocument(
                source_url=url, parameters=parameters, body_sha256=digest, received_at=received_at
            )
        )

    async def specification(self, market):
        capture = []
        token = self._capture.set(capture)
        try:
            response = await self.http._get(
                SPEC_PATH, {"instType": market.product, "instId": market.instrument}
            )
            return parse_instrument(market, response["data"]), capture[0]
        except (ResearchSourceError, ValueError, TypeError, KeyError, OSError) as exc:
            exc.liquidity_documents = capture
            raise
        finally:
            self._capture.reset(token)

    async def collect(self, market, kind, specification, specification_document):
        capture = [specification_document]
        token = self._capture.set(capture)
        try:
            if specification.market != market or kind not in PATHS:
                raise ValueError("okx_liquidity_market_or_kind_mismatch")
            parameters = {"instId": market.instrument}
            parameters.update({"sz": "400"} if kind == "book" else {"limit": "500"})
            response = await self.http._get(PATHS[kind], parameters)
            received = capture[-1].received_at
            rows = response["data"]
            if not rows:
                raise ValueError("liquidity_response_missing_or_kind_invalid")
            latest = max(uint(row["ts"]) for row in rows)
            if latest - epoch_milliseconds(received) > MAX_CLOCK_AHEAD_MS:
                raise ResearchSourceError("okx_liquidity_clock_ahead_excessive")
            # Preserve raw receipt clocks. Evidence becomes usable only after
            # local UTC actually reaches the source timestamp; never backdate.
            available = self.clock()
            gap = latest - epoch_milliseconds(available)
            if gap > 0:
                await asyncio.sleep((gap + 2) / 1000)
                available = self.clock()
            data = parse_liquidity(
                specification, kind, rows, received_at=received, available_at=available
            )
            return LiquidityCapture(
                data=data, received_at=received, available_at=available, documents=capture
            )
        except (ResearchSourceError, ValueError, TypeError, KeyError, OSError) as exc:
            exc.liquidity_documents = capture
            raise
        finally:
            self._capture.reset(token)
