from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.schemas.btc_derivatives_sources import (
    EndpointProbeResult,
    NormalizedOptionQuote,
    NormalizedPerpSnapshot,
)
from app.schemas.btc_price_oi import PerpPriceOiWindow
from app.services.btc_derivatives.futures_oi import FUTURES_OI_VERSION
from app.services.btc_derivatives.option_quantity import bind_okx_quantities, catalogue_gap
from app.services.btc_derivatives.perpetual_contract import EXPECTED_PERPETUALS
from app.services.btc_derivatives.price_oi_pairing import public_price_oi_window
from app.services.btc_derivatives.sources.bybit_catalog import complete_catalog, fetch_catalog
from app.services.btc_derivatives.sources.bybit_inputs import bybit_perpetual
from app.services.btc_derivatives.sources.cache import LiveSourceCache
from app.services.btc_derivatives.sources.deribit_inputs import deribit_dated_gaps, deribit_futures
from app.services.btc_derivatives.sources.funding_inputs import (
    attach_binance_funding,
)
from app.services.btc_derivatives.sources.history_inputs import normalize_binance_history, number
from app.services.btc_derivatives.sources.http import SourceHttpClient
from app.services.btc_derivatives.sources.hyperliquid_inputs import hyperliquid_perpetual
from app.services.btc_derivatives.sources.normalizer import (
    normalize_binance_perp,
    normalize_bybit_options,
    normalize_okx_options,
)
from app.services.btc_derivatives.sources.option_clock import bind_option_clocks
from app.services.btc_derivatives.sources.option_inputs import deribit_options, option_index
from app.services.btc_derivatives.sources.perpetual_inputs import (
    bitget_perpetual,
    okx_perpetuals,
    perpetual_gaps,
)
from app.services.btc_derivatives.sources.registry import (
    EndpointSpec,
    ProviderSpec,
)


def _list(payload: Any, *path: str) -> list[dict[str, Any]]:
    value = payload
    for key in path:
        if not isinstance(value, dict):
            return []
        value = value.get(key)
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


@dataclass
class AdapterResult:
    provider: str
    options: list[NormalizedOptionQuote] = field(default_factory=list)
    perps: list[NormalizedPerpSnapshot] = field(default_factory=list)
    history: list[dict[str, Any]] = field(default_factory=list)
    price_oi_windows: list[PerpPriceOiWindow] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    missing_fields: list[str] = field(default_factory=list)
    endpoint_success: int = 0
    endpoint_total: int = 0
    latency_ms: float | None = None


@dataclass
class _FetchFlight:
    task: asyncio.Task
    readers: int = 0


class PublicProviderAdapter:
    def __init__(
        self,
        spec: ProviderSpec,
        http: SourceHttpClient,
        cache: LiveSourceCache,
    ) -> None:
        self.spec = spec
        self.http = http
        self.cache = cache
        self._flights: dict[tuple, _FetchFlight] = {}

    def _valid_response(self, endpoint: EndpointSpec, payload: Any) -> bool:
        if self.spec.key == "deribit":
            if endpoint.name == "btc_index":
                return (
                    isinstance(payload, dict)
                    and payload.get("jsonrpc") == "2.0"
                    and payload.get("error") is None
                    and payload.get("testnet", False) is False
                    and isinstance(payload.get("result"), dict)
                    and payload["result"].get("index_name", "btc_usd") == "btc_usd"
                    and number(payload["result"].get("index_price"), positive=True) is not None
                )
            return (
                isinstance(payload, dict)
                and payload.get("error") is None
                and isinstance(payload.get("result"), list)
            )
        if self.spec.key == "hyperliquid":
            return (
                isinstance(payload, list)
                and len(payload) == 2
                and isinstance(payload[0], dict)
                and isinstance(payload[0].get("universe"), list)
                and isinstance(payload[1], list)
                and len(payload[0]["universe"]) == len(payload[1])
            )
        if self.spec.key == "binance_futures":
            if endpoint.name in {"premium_index", "open_interest", "ticker_24h"}:
                return isinstance(payload, dict) and "code" not in payload
            return isinstance(payload, list)
        if self.spec.key == "bybit":
            return (
                isinstance(payload, dict)
                and type(payload.get("retCode")) is int
                and payload["retCode"] == 0
                and isinstance(payload.get("result"), dict)
                and isinstance(payload["result"].get("list"), list)
            )
        if self.spec.key in {"okx", "bitget"}:
            code = "0" if self.spec.key == "okx" else "00000"
            if not isinstance(payload, dict) or payload.get("code") != code:
                return False
            expected_type = (
                dict if self.spec.key == "bitget" and endpoint.name == "open_interest" else list
            )
            return isinstance(payload.get("data"), expected_type)
        if endpoint.name not in {"paired_oi_1h", "paired_mark_1h"}:
            return True
        if self.spec.key == "bybit":
            return (
                isinstance(payload, dict)
                and type(payload.get("retCode")) is int
                and payload["retCode"] == 0
            )
        return isinstance(payload, list)

    async def _fetch(
        self,
        endpoint: EndpointSpec,
        *,
        force: bool,
        diagnostic: bool = False,
        invalid_cache: bool = False,
    ) -> tuple[Any | None, float | None, str | None, datetime | None]:
        # Rebuilding a page is not a request to redownload six-hour catalogues
        # or already bounded history. Only explicit source diagnostics bypass
        # those TTLs; the shared HTTP guard still applies to every actual call.
        if not invalid_cache and (not force or not endpoint.force_refresh and not diagnostic):
            cached = self.cache.read_raw_with_clock(
                self.spec.key, endpoint.name, endpoint.ttl_seconds
            )
            if (
                cached is not None
                and self._valid_response(endpoint, cached[0])
                and (
                    self.spec.key != "bybit"
                    or endpoint.name != "option_instruments"
                    or complete_catalog(cached[0])
                )
            ):
                return cached[0], 0, None, cached[1]
        identity = (
            endpoint.name,
            endpoint.method,
            endpoint.path,
            tuple(sorted((endpoint.params or {}).items())),
            json.dumps(endpoint.json_body, sort_keys=True),
        )
        flight = self._flights.get(identity)
        if flight is None or flight.task.done():
            flight = _FetchFlight(asyncio.create_task(self._fetch_network(endpoint, force=force)))
            self._flights[identity] = flight
        flight.readers += 1
        try:
            # Cancelling one view/job must not cancel a sample another job
            # still needs. When the last reader leaves, reap the real request.
            return await asyncio.shield(flight.task)
        finally:
            flight.readers -= 1
            if flight.readers == 0:
                if self._flights.get(identity) is flight:
                    self._flights.pop(identity)
                if not flight.task.done():
                    flight.task.cancel()
                    await asyncio.gather(flight.task, return_exceptions=True)

    async def _fetch_network(self, endpoint: EndpointSpec, *, force: bool):
        try:
            message = (
                "price_oi_provider_response_unavailable"
                if endpoint.name.startswith("paired_")
                else "provider_response_unavailable"
            )
            if self.spec.key == "bybit" and endpoint.name == "option_instruments":
                payload, latency = await fetch_catalog(self.http, self.spec, endpoint, force=force)
            else:
                payload, latency, _ = await self.http.request(
                    self.spec,
                    endpoint,
                    force=force,
                    decimal_json=True,
                    payload_validator=lambda value: self._valid_response(endpoint, value),
                    invalid_payload_reason=message,
                )
            if not self._valid_response(endpoint, payload):
                if isinstance(self.http, SourceHttpClient):
                    self.http.backoff.failed(self.spec.key, endpoint.name, message)
                raise ValueError(message)
            received = self.cache.write_raw(self.spec.key, endpoint.name, payload)
            return payload, latency, None, received
        except Exception as exc:
            return None, None, str(exc), None

    async def collect(self, *, force: bool = False) -> AdapterResult:
        result = AdapterResult(provider=self.spec.key, endpoint_total=len(self.spec.endpoints))
        fetched = await asyncio.gather(
            *(self._fetch(endpoint, force=force) for endpoint in self.spec.endpoints)
        )
        payloads: dict[str, Any] = {}
        latencies: list[float] = []
        received = {}
        for endpoint, (payload, latency, error, clock) in zip(
            self.spec.endpoints, fetched, strict=True
        ):
            if error:
                result.errors.append(f"{endpoint.name}: {error}")
                continue
            payloads[endpoint.name] = payload
            received[endpoint.name] = clock
            result.endpoint_success += 1
            if latency:
                latencies.append(latency)
        if self.spec.key == "okx" and catalogue_gap(
            payloads, received, as_of=datetime.now(timezone.utc)
        ):
            endpoint = next(
                (item for item in self.spec.endpoints if item.name == "option_instruments"), None
            )
            if endpoint is not None:
                # The cached directory is structurally valid but cannot cover
                # newly listed symbols. Keep HTTP backoff and in-flight sharing.
                latest = self.cache.read_raw_with_clock(
                    "okx", "option_instruments", endpoint.ttl_seconds
                )
                if latest and latest[1] > received["option_instruments"]:
                    payloads["option_instruments"], received["option_instruments"] = latest
                if catalogue_gap(payloads, received, as_of=datetime.now(timezone.utc)):
                    value, latency, error, at = await self._fetch(
                        endpoint, force=True, invalid_cache=True
                    )
                    if error:
                        result.errors.append(f"option_instruments: {error}")
                    elif value is not None and at:
                        payloads["option_instruments"], received["option_instruments"] = value, at
                    if latency:
                        latencies.append(latency)
        result.latency_ms = max(latencies) if latencies else 0
        self._normalize(payloads, result, received_at=received)
        if self.spec.key == "hyperliquid" and received.get("meta_and_contexts"):
            for row in result.perps:
                row.field_timestamps["native_oi_received_at"] = received["meta_and_contexts"]
        result.missing_fields = perpetual_gaps(self.spec.key, result.perps)
        if "options" in self.spec.capabilities and (
            not result.options or any(row.iv is None for row in result.options)
        ):
            result.missing_fields.append("options.iv")
        if any(
            row.premium_currency == "BTC"
            and any(
                getattr(row, native) is not None and getattr(row, field) is None
                for field, native in (
                    ("bid", "native_bid"),
                    ("ask", "native_ask"),
                    ("mark_price", "native_mark"),
                )
            )
            for row in result.options
        ):
            result.missing_fields.append("options.index_conversion")
        if self.spec.key == "bybit" and any(row.premium_currency is None for row in result.options):
            result.missing_fields.append("options.premium_currency")
        if self.spec.key == "okx" and (
            not result.options or any(row.open_interest is None for row in result.options)
        ):
            result.missing_fields.append("options.open_interest")
        if self.spec.key == "okx" and any(row.volume_24h is None for row in result.options):
            result.missing_fields.append("options.volume_24h")
        if self.spec.key == "deribit":
            result.missing_fields.extend(deribit_dated_gaps(result.perps))
        window = public_price_oi_window(
            self.spec.key,
            payloads.get("paired_oi_1h"),
            payloads.get("paired_mark_1h"),
            as_of=datetime.now(timezone.utc),
        )
        if window is not None:
            result.price_oi_windows.append(window)
        # HTTP owns actual attempt/success clocks. Cache hits and deferred
        # requests must not advance them or clear another endpoint's guard.
        return result

    async def probe(self) -> list[EndpointProbeResult]:
        checked_at = datetime.now(timezone.utc)
        output: list[EndpointProbeResult] = []
        for endpoint in self.spec.endpoints:
            _, latency, error, _ = await self._fetch(endpoint, force=True, diagnostic=True)
            output.append(
                EndpointProbeResult(
                    provider=self.spec.key,
                    endpoint=endpoint.name,
                    capability=endpoint.capability,
                    ok=error is None,
                    latency_ms=latency,
                    checked_at=checked_at,
                    error=error,
                )
            )
        return output

    def _normalize(
        self, payloads: dict[str, Any], result: AdapterResult, *, received_at=None
    ) -> None:
        key = self.spec.key
        if key == "deribit":
            result.options = deribit_options(payloads, received_at)
            result.perps = deribit_futures(payloads, received_at=received_at)
        elif key == "okx":
            index, index_at = option_index("okx", payloads, received_at)
            result.options = normalize_okx_options(
                _list(payloads.get("option_instruments"), "data"),
                _list(payloads.get("option_tickers"), "data"),
                _list(payloads.get("option_summary"), "data"),
                collected_at=(received_at or {}).get("option_tickers"),
                index_price=index,
                index_at=index_at,
            )
            bind_okx_quantities(result.options, payloads, received_at)
            result.perps = okx_perpetuals(payloads, received_at=received_at)
        elif key == "bybit":
            result.options = normalize_bybit_options(
                _list(payloads.get("option_instruments"), "result", "list"),
                _list(payloads.get("option_tickers"), "result", "list"),
                metadata_at=(received_at or {}).get("option_instruments"),
                collected_at=(received_at or {}).get("option_tickers"),
            )
            result.perps = [
                bybit_perpetual(payloads.get("linear_tickers"), received_at=received_at)
            ]
        elif key == "binance_futures":
            premium = payloads.get("premium_index") or {}
            result.perps = [
                normalize_binance_perp(
                    premium,
                    open_interest=payloads.get("open_interest") or {},
                    ticker=payloads.get("ticker_24h") or {},
                    received_at=received_at,
                )
            ]
            attach_binance_funding(
                result.perps[0],
                premium,
                payloads.get("funding_info"),
                (received_at or {}).get("funding_info"),
            )
            result.history = normalize_binance_history(
                payloads, as_of=datetime.now(timezone.utc), received_at=received_at
            )
        elif key == "bitget":
            result.perps = [bitget_perpetual(payloads, received_at=received_at)]
        elif key == "hyperliquid":
            result.perps = [
                hyperliquid_perpetual(payloads.get("meta_and_contexts"), received_at=received_at)
            ]
        bind_option_clocks(key, result.options, payloads, received_at)
        # Fixed requested contracts remain in the coverage denominator when an
        # endpoint fails or omits them. These are empty readout slots, no facts.
        for instrument in EXPECTED_PERPETUALS.get(key, ()):
            if any(row.instrument == instrument for row in result.perps):
                continue
            receipts = [
                at for at in (received_at or {}).values() if isinstance(at, datetime) and at.tzinfo
            ]
            result.perps.append(
                NormalizedPerpSnapshot(
                    provider=key,
                    instrument=instrument,
                    normalization_version=FUTURES_OI_VERSION,
                    collected_at=max(receipts, default=datetime.now(timezone.utc)),
                )
            )
