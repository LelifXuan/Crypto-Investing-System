"""Minimal existing BTC endpoints, using the same native field contracts as the page."""

from app.services.btc_derivatives.contract_oi_history import native_point
from app.services.btc_derivatives.funding_contract import epoch_clock
from app.services.btc_derivatives.sources.adapters import AdapterResult
from app.services.btc_derivatives.sources.normalizer import normalize_simple_perp

NATIVE_OI_ENDPOINTS = {
    "deribit": ("future_book",),
    "okx": ("open_interest", "open_interest_usd"),
    "bybit": ("linear_tickers",),
    "binance_futures": ("open_interest",),
    "bitget": ("ticker", "open_interest"),
    "hyperliquid": ("meta_and_contexts",),
}


async def collect_native_oi(adapter):
    import asyncio

    provider = adapter.spec.key
    endpoints = {endpoint.name: endpoint for endpoint in adapter.spec.endpoints}
    payloads, receipts, errors = {}, {}, []

    async def fetch(name):
        try:
            payload, _, error, received = await adapter._fetch(endpoints[name], force=False)
        except Exception as exc:
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
            return
        if error is not None or payload is None or received is None:
            errors.append(f"{name}: {error or 'native_oi_source_unavailable'}")
        else:
            payloads[name], receipts[name] = payload, received

    plan = NATIVE_OI_ENDPOINTS[provider]
    await asyncio.gather(*(fetch(name) for name in (plan[:1] if provider == "bitget" else plan)))

    def normalize():
        result = AdapterResult(provider=provider)
        if provider == "binance_futures":
            raw = payloads.get("open_interest") or {}
            if raw.get("symbol") != "BTCUSDT":
                return []
            clock = epoch_clock(raw.get("time"))
            row = normalize_simple_perp(
                provider,
                raw["symbol"],
                open_interest_contracts=raw.get("openInterest"),
                native_oi_unit="BTC",
                timestamp=raw.get("time"),
            )
            if clock:
                row.field_timestamps["native_open_interest"] = clock
                row.field_sources["native_open_interest"] = "open_interest.openInterest"
            result.perps = [row]
        else:
            adapter._normalize(payloads, result, received_at=receipts)
        rows = []
        for row in result.perps:
            name = plan[0]
            if provider == "okx":
                name = "open_interest" if row.instrument == "BTC-USDT-SWAP" else "open_interest_usd"
            if (
                provider == "bitget"
                and row.field_sources.get("native_open_interest") != "ticker.holdingAmount"
            ):
                name = "open_interest"
            received = receipts.get(name)
            if received is None:
                continue
            row.collected_at = received
            row.oi_comparison = None
            if provider == "hyperliquid":
                row.field_timestamps["native_oi_received_at"] = received
            if native_point(row) is not None:
                rows.append(row)
        return rows

    rows = normalize()
    if provider == "bitget" and not rows:
        await fetch("open_interest")
        rows = normalize()
    if provider == "okx":
        for instrument in {"BTC-USDT-SWAP", "BTC-USD-SWAP"} - {row.instrument for row in rows}:
            errors.append(f"native_oi_unavailable:{instrument}")
    if provider == "deribit" and not any(row.instrument == "BTC-PERPETUAL" for row in rows):
        errors.append("native_oi_unavailable:BTC-PERPETUAL")
    return rows, errors
