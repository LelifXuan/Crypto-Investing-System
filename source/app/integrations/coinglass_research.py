"""Backend-only CoinGlass V4 research reads with exact JSON and explicit scope.

The credential is a request header only. Source bodies are archived separately
from stable parsed rows so an unrelated forming candle cannot revise a closed fact.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from contextvars import ContextVar
from datetime import datetime, timezone
from decimal import Decimal

import httpx
from pydantic import SecretStr

from app.core.config import settings
from app.integrations.okx_research import ResearchSourceError
from app.repositories.research_documents import ResearchDocumentStore
from app.schemas.research import EvidenceFact
from app.services.network.http_client_factory import client_for_source

BASE = "https://open-api-v4.coinglass.com"
ASSETS = {"BTC", "ETH", "HYPE", "OKB"}
DURATION = 14_400_000
ETF_NAMES = {"BTC": "bitcoin", "ETH": "ethereum", "HYPE": "hype"}


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()


def _number(value, *, nonnegative=False) -> Decimal:
    if isinstance(value, (float, bool)) or value is None:
        raise ResearchSourceError("coinglass_inexact_or_missing_number")
    try:
        result = Decimal(value)
    except (TypeError, ValueError, ArithmeticError) as exc:
        raise ResearchSourceError("coinglass_invalid_number") from exc
    if not result.is_finite() or (nonnegative and result < 0):
        raise ResearchSourceError("coinglass_invalid_number")
    return result


class CoinGlassResearchClient:
    participation_version = "reported-okx-participation-v1"

    def __init__(
        self,
        *,
        documents: ResearchDocumentStore,
        credential: SecretStr | None = None,
        client: httpx.AsyncClient | None = None,
        clock=None,
    ):
        self.documents = documents
        self._credential = credential if credential is not None else settings.coinglass_api_key
        self._client = client
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._rate_lock = asyncio.Lock()
        self._pair_lock = asyncio.Lock()
        self._last_request = 0.0
        self._pairs = None
        self._pairs_at = None
        self._pair_document = None
        self._capture = ContextVar("coinglass_archive_capture", default=None)

    async def _archive(self, content):
        digest = await asyncio.to_thread(self.documents.put, content)
        capture = self._capture.get()
        if capture is not None:
            capture.append(digest)
        return digest

    @property
    def configured(self) -> bool:
        return bool(self._credential.get_secret_value().strip())

    async def _response(self, path, params, *, bind=False):
        """One shared paid-source rate budget; response clock precedes parsing/archive work."""
        key = self._credential.get_secret_value().strip()
        if not key:
            raise ResearchSourceError("coinglass_api_key_missing")
        if not path.startswith("/api/") or "?" in path:
            raise ValueError("invalid_coinglass_endpoint")
        async with self._rate_lock:
            loop = asyncio.get_running_loop()
            # Conservative Hobbyist-compatible budget, shared by every call on
            # this client. A single source refresh job reuses this instance.
            delay = 2.1 - (loop.time() - self._last_request)
            if delay > 0:
                await asyncio.sleep(delay)
            self._last_request = loop.time()
            options = {"follow_redirects": False} if bind else {}
            if self._client:
                response = await self._client.get(
                    BASE + path, params=params, headers={"CG-API-KEY": key}, **options
                )
                received = self.clock()
            else:
                async with client_for_source("coinglass", trust_env=False, timeout=20) as client:
                    response = await client.get(
                        BASE + path, params=params, headers={"CG-API-KEY": key}, **options
                    )
                    received = self.clock()
            return response, received

    async def _get_bound(self, path, params):
        from app.integrations.coinglass_participation import bound_response

        return await bound_response(self, path, params)

    async def _get(self, path: str, params: dict) -> tuple[object, str, datetime]:
        key = self._credential.get_secret_value().strip()
        if not key:
            raise ResearchSourceError("coinglass_api_key_missing")
        if not path.startswith("/api/") or "?" in path:
            raise ValueError("invalid_coinglass_endpoint")
        try:
            response, _ = await self._response(path, params)
            if key.encode() in response.content:
                raise ResearchSourceError("coinglass_credential_echo_rejected")
            if response.status_code == 429:
                raise ResearchSourceError("coinglass_rate_limited")
            response.raise_for_status()
            payload = json.loads(response.text, parse_float=Decimal)
        except (httpx.HTTPError, ValueError) as exc:
            raise ResearchSourceError(f"coinglass_unavailable:{type(exc).__name__}") from exc
        if not isinstance(payload, dict):
            raise ResearchSourceError("coinglass_invalid_response")
        code = str(payload.get("code", "invalid"))
        if code != "0":
            message = str(payload.get("msg", "")).lower()
            if code in {"401", "403"}:
                reason = (
                    "endpoint_not_entitled" if "upgrade" in message else "authentication_failed"
                )
            elif code == "429":
                reason = "rate_limited"
            elif code == "400":
                reason = "unsupported_market_or_parameter"
            else:
                reason = "provider_error"
            raise ResearchSourceError(f"coinglass_{reason}")
        if not isinstance(payload.get("data"), (list, dict)):
            raise ResearchSourceError("coinglass_empty_or_invalid_data")
        digest = await self._archive(response.content)
        return payload["data"], digest, self.clock()

    async def _pair(self, asset: str) -> str:
        async with self._pair_lock:
            now = self.clock()
            if (
                self._pairs is None
                or self._pairs_at is None
                or (now - self._pairs_at).total_seconds() > 3600
            ):
                data, digest, at = await self._get(
                    "/api/futures/supported-exchange-pairs", {"exchange": "OKX"}
                )
                if not isinstance(data, dict) or not isinstance(data.get("OKX"), list):
                    raise ResearchSourceError("coinglass_pair_catalog_changed")
                self._pairs, self._pairs_at = data["OKX"], at
                self._pair_document = digest
        if self._pair_document:
            try:
                await asyncio.to_thread(self.documents.get, self._pair_document)
            except ValueError as exc:
                raise ResearchSourceError("coinglass_pair_archive_unavailable") from exc
        capture = self._capture.get()
        if capture is not None and self._pair_document:
            capture.append(self._pair_document)
        expected = f"{asset}-USDT-SWAP"
        if not any(
            row.get("instrument_id") == expected
            and row.get("base_asset") == asset
            and row.get("quote_asset") == "USDT"
            and row.get("settlement_currency") == "USDT"
            for row in self._pairs
        ):
            raise ResearchSourceError("coinglass_okx_usdt_swap_not_supported")
        return expected

    async def fetch(
        self, asset: str, metric: str, *, participation_prior=None, force=False
    ) -> tuple[list[EvidenceFact], dict]:
        # Per-task capture keeps concurrent asset jobs independent, including
        # partial parsed rows and the shared OKX pair catalog on failures.
        capture = []
        token = self._capture.set(capture)
        try:
            facts, metadata = await self._fetch(
                asset, metric, participation_prior=participation_prior, force=force
            )
            return facts, {**metadata, "archive_document_hashes": list(dict.fromkeys(capture))}
        except (ResearchSourceError, ValueError, KeyError, TypeError, OSError) as exc:
            exc.archive_document_hashes = list(dict.fromkeys(capture))
            raise
        finally:
            self._capture.reset(token)

    async def _fetch(
        self, asset: str, metric: str, *, participation_prior=None, force=False
    ) -> tuple[list[EvidenceFact], dict]:
        if asset not in ASSETS:
            raise ValueError("unsupported_research_asset")
        if metric == "flow":
            from app.integrations.coinglass_flow import fetch_flow

            return await fetch_flow(self, asset, prior=participation_prior, force=force)
        params = {"symbol": asset, "interval": "4h", "limit": "180"}
        if metric == "oi":
            path = "/api/futures/open-interest/aggregated-history"
            params["unit"] = "usd"
            name, unit, scope = "aggregate_oi_usd_4h", "USD", "provider_aggregate"
        elif metric == "funding":
            path = "/api/futures/funding-rate/history"
            params.update(exchange="OKX", symbol=await self._pair(asset))
            name, unit, scope = "okx_funding_rate_4h", "percentage_points", "OKX_USDT_SWAP"
        elif metric == "liquidation":
            path = "/api/futures/liquidation/aggregated-history"
            params["exchange_list"] = "Binance,OKX,Bybit"
            name, unit, scope = "selected_venues_liquidation_usd_4h", "USD", "Binance,OKX,Bybit"
        elif metric == "etf" and asset in ETF_NAMES:
            path = f"/api/etf/{ETF_NAMES[asset]}/flow-history"
            params = {}
            name, unit, scope = "etf_net_flow_daily", "USD", "provider_etf_roster"
        else:
            raise ResearchSourceError("coinglass_metric_not_applicable")
        rows, body_hash, received = await self._get(path, params)
        if not isinstance(rows, list):
            raise ResearchSourceError("coinglass_history_schema_changed")
        facts = {}
        now_ms = int(received.timestamp() * 1000)
        for row in rows[-1000:]:
            if not isinstance(row, dict):
                raise ResearchSourceError("coinglass_history_schema_changed")
            stamp = row.get("timestamp" if metric == "etf" else "time")
            if isinstance(stamp, bool) or not isinstance(stamp, int) or stamp < 1_500_000_000_000:
                raise ResearchSourceError("coinglass_invalid_event_timestamp")
            event_ms = stamp if metric == "etf" else stamp + DURATION
            if event_ms > now_ms:
                continue  # Forming OI/funding/liquidation buckets are not closed evidence.
            if metric != "etf" and stamp % DURATION:
                raise ResearchSourceError("coinglass_unaligned_4h_bucket")
            if metric in {"oi", "funding"}:
                values = {
                    field: _number(row[field], nonnegative=metric == "oi")
                    for field in ("open", "high", "low", "close")
                }
                if values["high"] < max(values.values()) or values["low"] > min(values.values()):
                    raise ResearchSourceError("coinglass_inconsistent_ohlc")
            elif metric == "liquidation":
                values = {
                    field: _number(row[field], nonnegative=True)
                    for field in (
                        "aggregated_long_liquidation_usd",
                        "aggregated_short_liquidation_usd",
                    )
                }
            else:
                # A missing constituent flow stays absent. Do not fill it with
                # zero or claim that all ETF issuers have finished reporting.
                values = {"net_flow_usd": _number(row["flow_usd"])}
            row_bytes = _canonical(row)
            revision = hashlib.sha256(row_bytes).hexdigest()
            await self._archive(row_bytes)
            metadata = {
                "scope": scope,
                "interval": "1d" if metric == "etf" else "4h",
                "api_endpoint": BASE + path,
                "parsed_row_sha256": revision,
                "row_archive_kind": "canonical_parsed_json",
                "market_direction": "not_inferred",
            }
            if metric == "etf":
                metadata.update(
                    source_date_precision="date",
                    original_release_time_unknown=True,
                    issuer_breakdown=json.loads(_canonical(row.get("etf_flows", []))),
                )
            else:
                metadata.update(bar_open_ms=stamp, bar_close_ms=event_ms, settlement_payment=False)
            fact = EvidenceFact(
                family="etf" if metric == "etf" else "leverage",
                asset=asset,
                metric=name,
                source="coinglass",
                source_url=BASE + path,
                source_event_id=f"{asset}:{scope}:{name}:{stamp}",
                revision=revision,
                event_time=datetime.fromtimestamp(event_ms / 1000, timezone.utc),
                available_at=received,
                availability_basis="first_observed",
                values=values,
                unit=unit,
                quality="reported",
                formula_version="coinglass-v4-reported-v1",
                metadata=metadata,
            )
            if stamp in facts and facts[stamp] != fact:
                raise ResearchSourceError("coinglass_conflicting_same_bucket")
            facts[stamp] = fact
        if not facts:
            raise ResearchSourceError("coinglass_no_closed_observations")
        return [facts[key] for key in sorted(facts)], {
            "raw_response_sha256": body_hash,
            "received_at": received.isoformat(),
            "scope": scope,
            "endpoint": BASE + path,
        }
