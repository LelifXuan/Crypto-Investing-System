"""Native OKX spot candles for the registered market catalog, not research series.

The existing archive uses OKX's UTC+8 day/week boundaries (16:00 UTC).
Keep those native bars; using 1Dutc/1Wutc would create overlapping identities.
"""

from datetime import UTC, datetime

from app.db.models.market import MarketCandle
from app.integrations.okx_research import HISTORY_PATH, OKXResearchClient, ResearchSourceError
from app.schemas.research import ResearchCandle

NATIVE_BARS = {"1h": "1H", "4h": "4H", "1d": "1D", "1w": "1W"}
BAR_MS = {"1h": 3600000, "4h": 14400000, "1d": 86400000, "1w": 604800000}


def okx_spot_reference(instrument) -> tuple[str, str, str]:
    metadata = instrument.metadata_json or {}
    mapping = metadata.get("okx", {})
    symbol = mapping.get("instId")
    if (
        instrument.venue.lower() != "okx"
        or str(mapping.get("product_type", "")).lower() != "spot"
        or symbol != instrument.symbol
        or symbol != f"{instrument.base_ccy}-{instrument.quote_ccy}"
    ):
        raise ValueError("okx_spot_mapping_unavailable")
    return "okx:spot", symbol, instrument.settle_ccy


async def fetch_okx_spot_candles(instrument, timeframe: str, limit: int) -> list[MarketCandle]:
    _, symbol, _ = okx_spot_reference(instrument)
    if timeframe not in NATIVE_BARS:
        raise ValueError("okx_timeframe_unsupported")
    client = OKXResearchClient()
    rows = {}
    after = None
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    for _ in range((limit + 299) // 300 + 1):
        params = {"instId": symbol, "bar": NATIVE_BARS[timeframe], "limit": "300"}
        if after is not None:
            params["after"] = str(after)
        payload = await client._get(HISTORY_PATH, params)
        if not payload["data"]:
            break
        stamps = []
        for raw in payload["data"]:
            if not isinstance(raw, list) or len(raw) != 9 or raw[8] not in {"0", "1"}:
                raise ResearchSourceError("okx_invalid_candle_shape")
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
            stamps.append(candle.ts_open)
            # Do not archive mutable or future bars as closed observations.
            if not candle.closed or candle.ts_open + BAR_MS[timeframe] > now_ms:
                continue
            old = rows.get(candle.ts_open)
            if old is not None and old != candle:
                raise ResearchSourceError("okx_conflicting_closed_candle")
            rows[candle.ts_open] = candle
        oldest = min(stamps)
        if after is not None and oldest >= after:
            raise ResearchSourceError("okx_pagination_no_progress")
        after = oldest
        if len(rows) >= limit:
            break
    return [
        MarketCandle(
            instrument_id=instrument.instrument_id,
            timeframe=timeframe,
            ts_open=datetime.fromtimestamp(row.ts_open / 1000, UTC),
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            volume=row.volume,
            source="okx:history-candles",
        )
        for row in (rows[key] for key in sorted(rows)[-limit:])
    ]
