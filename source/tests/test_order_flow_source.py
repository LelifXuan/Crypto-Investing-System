"""Public OKX swap reader tests. No credentials, database, or live HTTP."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from app.services import order_flow_source as flow

HOUR = 3_600_000
MONDAY = datetime(2026, 3, 16, tzinfo=UTC)
NOW = MONDAY + timedelta(hours=161, minutes=33)
NOW_MS = int(NOW.timestamp()) * 1000
STEPS = {
    "1Wutc": 168 * HOUR,
    "1Dutc": 24 * HOUR,
    "4H": 4 * HOUR,
    "1H": HOUR,
    "15m": 900_000,
    "5m": 300_000,
}


class Exchange:
    def __init__(self):
        self.calls = []
        self.active = self.peak = 0
        self.change = None

    async def __call__(self, request):
        assert request.url.host == "www.okx.com"
        assert request.method == "GET"
        params = dict(request.url.params)
        self.calls.append(params)
        tf = params.get("period") or params["bar"]
        step = STEPS[tf]
        current = int(MONDAY.timestamp()) * 1000 if tf == "1Wutc" else NOW_MS // step * step
        self.active += 1
        self.peak = max(self.active, self.peak)
        try:
            await asyncio.sleep(0)
            if "period" in params:
                assert request.url.path == "/api/v5/rubik/stat/taker-volume-contract"
                assert params["unit"] == "2" and params["limit"] == "100"
                assert ("end" in params) == (tf != "1Wutc")
                stop = int(params.get("end", current + step))
                rows = [[str(stop - i * step), "10.01", "13.3950"] for i in range(1, 101)]
            else:
                assert request.url.path == "/api/v5/market/history-candles"
                assert params["limit"] == "300"
                stop = int(params.get("after", current + step))
                rows = [
                    [
                        str(t),
                        "100",
                        "102",
                        "99",
                        "101",
                        "12.3",
                        "888",
                        "23.4050",
                        "1" if t < current else "0",
                    ]
                    for t in range(stop - step, stop - 301 * step, -step)
                ]
            if self.change:
                await self.change(params, rows)
            return httpx.Response(200, json={"code": "0", "data": rows})
        finally:
            self.active -= 1


@pytest.fixture
def exchange(monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz):
            assert tz is UTC
            return NOW

    async def tls():
        return True

    async def acquire(self):
        pass

    market = Exchange()

    def client(name, **options):
        assert name == "okx" and options["verify"]
        return httpx.AsyncClient(transport=httpx.MockTransport(market), trust_env=False)

    monkeypatch.setattr(flow, "datetime", Frozen)
    monkeypatch.setattr(flow, "market_tls_verify", tls)
    monkeypatch.setattr(flow.http_client_factory, "client_for_source", client)
    monkeypatch.setattr(flow.OKXResearchRateLimit, "acquire", acquire)
    return market


async def test_partial_launch_week_and_current_week_are_separate(exchange):
    data = await flow.load_order_flow("xmu-usdt", "1w")
    assert {p["instId"] for p in exchange.calls} == {"MU-USDT-SWAP"}
    assert [c.ts_open for c in data.candles] == [MONDAY - timedelta(days=7)]
    assert len(data.intrabars) == 168 and len(data.daily) == 7
    assert data.band_candles("1w") == data.daily
    assert data.intrabars[-1].ts_open == MONDAY - timedelta(hours=1)
    assert data.daily[-1].ts_open == MONDAY - timedelta(days=1)
    assert data.candles[0].instrument_id == data.symbol
    assert data.candles[0].volume == Decimal("12.3")
    assert list(data.quote_volumes.values()) == [Decimal("23.4050")]
    assert list(data.takers.values()) == [(Decimal("13.3950"), Decimal("10.01"))]
    assert data.warnings == ()
    preview = data.preview
    assert preview and preview.symbol == data.symbol
    assert len(preview.candles) == len(preview.takers) == len(preview.quote_volumes) == 161
    assert preview.candles[0].ts_open == MONDAY
    assert preview.candles[-1].ts_open == MONDAY + timedelta(hours=160)
    assert preview.takers.keys() == preview.quote_volumes.keys()


@pytest.mark.parametrize(
    ("tf", "count", "lower", "ratio"),
    [("1d", 17, "1h", 24), ("4h", 100, "15m", 16), ("1h", 100, "5m", 12)],
)
async def test_other_periods_exclude_forming_and_prelisting_rows(exchange, tf, count, lower, ratio):
    first = []
    data = await flow.load_order_flow("xmu-usdt", tf, first.append)
    assert len(first) == 1 and not first[0].intrabars and first[0].preview is None
    assert first[0].candles is data.candles and first[0].takers is data.takers
    assert first[0].quote_volumes is data.quote_volumes
    assert len(data.candles) == len(data.takers) == count
    assert len(data.intrabars) == len(data.intrabar_quotes) == count * ratio
    assert not data.daily and data.preview is None and not data.warnings
    assert data.intrabars[0].ts_open == data.candles[0].ts_open
    assert data.intrabars[0].timeframe == lower
    assert data.candles[-1].ts_open < NOW.replace(minute=0)
    if tf == "1d":
        assert data.candles[0].ts_open == datetime(2026, 3, 5, tzinfo=UTC)
    if tf == "1h":
        assert data.band_candles(tf) == []


@pytest.mark.parametrize(("parent", "target", "count"), [("1d", "4h", 6), ("4h", "1h", 4)])
async def test_structural_rollups_preserve_delta_inputs_and_request_budget(
    exchange, parent, target, count
):
    async def change(params, rows):
        if params.get("bar") == flow._BAR[parent]:
            for row in rows:
                row[7] = str(Decimal(row[7]) * count * 4)

    exchange.change = change
    data = await flow.load_order_flow("xmu-usdt", parent)
    first = data.intrabars[:4]
    first[0].open = Decimal("99.1")
    first[1].high = Decimal("102.001")
    first[2].low = Decimal("98.99")
    first[3].close = Decimal("101.9")
    data.candles[0].open = first[0].open
    data.candles[0].high = first[1].high
    data.candles[0].low = first[2].low
    inputs = [row.model_dump() for row in data.intrabars]
    bars = data.band_candles(parent)
    assert len(bars) == count * len(data.candles)
    assert bars[0].ts_open == data.candles[0].ts_open
    assert bars[count].ts_open == data.candles[1].ts_open
    assert bars[1].ts_open == first[0].ts_open + timedelta(
        hours=24 // count if parent == "1d" else 1
    )
    assert all(row.timeframe == target for row in bars)
    assert (bars[0].open, bars[0].high, bars[0].low, bars[0].close, bars[0].volume) == tuple(
        map(Decimal, ("99.1", "102.001", "98.99", "101.9", "49.2"))
    )
    assert [row.model_dump() for row in data.intrabars] == inputs
    assert {p["bar"] for p in exchange.calls if "bar" in p} == {
        flow._BAR[parent],
        flow._BAR[flow.LOWER[parent]],
    }


async def test_unreconciled_parent_leaves_a_gap_in_neckline_history(exchange):
    data = await flow.load_order_flow("xmu-usdt", "1d")
    data.quote_volumes = {t: q * 24 for t, q in data.quote_volumes.items()}
    data.intrabars[24].instrument_id = "BTC-USDT-SWAP"
    data.intrabars[48].source = "another-venue"
    data.intrabars[72].timeframe = "15m"
    data.intrabars[96].ts_open += timedelta(seconds=1)
    data.intrabars[120].low = Decimal("90")
    stamp = int(data.candles[6].ts_open.timestamp()) * 1000
    data.intrabar_quotes[stamp] += Decimal("0.002")
    data.intrabar_quotes.pop(stamp + 24 * HOUR)
    del data.intrabars[192]
    bars = data.band_candles("1d")
    assert len(bars) == (len(data.candles) - 8) * 6
    assert bars[5].ts_open == data.candles[0].ts_open + timedelta(hours=20)
    assert bars[6].ts_open == data.candles[9].ts_open
    data.intrabars.insert(0, data.intrabars[0])
    assert data.band_candles("1d") == []


async def test_bounded_pages_and_shared_concurrency(exchange):
    btc, gold = await asyncio.gather(
        flow.load_order_flow("btc-usdt-perp", "1w"), flow.load_order_flow("xaut-usdt", "1h")
    )
    assert exchange.peak == 3 and exchange.active == 0 and not flow._budgets
    assert len(btc.candles) == 100 and len(btc.intrabars) == 40 * 168
    assert len(btc.daily) == 700
    assert btc.warnings == ("takers_partial",)
    assert sum(p["instId"] == "BTC-USDT-SWAP" for p in exchange.calls) == 31
    assert gold.symbol == "XAU-USDT-SWAP" and "gold_proxy_contract" in gold.warnings
    assert flow.SYMBOLS["xant-usdt"] == "ANTHROPIC-USDT-SWAP"
    assert flow.SYMBOLS["xqqq-usdt"] == "QQQ-USDT-SWAP"


@pytest.mark.parametrize("missing", ["hours", "takers", "timeout"])
async def test_optional_preview_is_all_or_nothing(exchange, monkeypatch, missing):
    async def change(params, rows):
        if missing == "hours" and params.get("after") == str(NOW_MS // HOUR * HOUR):
            rows.pop(3)
        if params.get("period") == "1H":
            if missing == "takers":
                rows.pop(3)
            if missing == "timeout":
                await asyncio.Event().wait()

    exchange.change = change
    monkeypatch.setattr(flow, "_SUPPLEMENT_SECONDS", 0.2)
    data = await flow.load_order_flow("xmu-usdt", "1w")
    assert data.preview is None and len(data.intrabars) == 168 and len(data.takers) == 1
    assert not exchange.active


async def test_gap_discards_entire_incomplete_parent_and_older_estimates(exchange):
    async def change(params, rows):
        if params.get("bar") == "5m" and int(params["after"]) == NOW_MS // HOUR * HOUR:
            rows.pop(13)

    exchange.change = change
    data = await flow.load_order_flow("xmu-usdt", "1h")
    assert data.warnings == ("intrabars_partial",) and len(data.takers) == 100
    assert len(data.intrabars) == 12
    assert data.intrabars[0].ts_open == data.candles[-1].ts_open


async def test_malformed_hourly_series_stops_pagination_but_preserves_weekly_data(exchange):
    async def change(params, rows):
        if params.get("bar") == "1H":
            rows[0][8] = []

    exchange.change = change
    data = await flow.load_order_flow("btc-usdt-perp", "1w")
    assert data.preview is None and not data.intrabars
    assert len(data.candles) == 100 and len(data.daily) == 700
    assert "intrabars_unavailable" in data.warnings
    assert sum(p.get("bar") == "1H" for p in exchange.calls) <= 4


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("empty", "no_closed_takers"),
        ("negative", "invalid_taker_volume"),
        ("conflict", "invalid_taker_volume"),
        ("phase", "invalid_candle"),
        ("stale", "stale_candles"),
        ("bad_decimal", "okx_unavailable"),
    ],
)
async def test_unusable_primary_series_never_falls_back(exchange, fault, reason):
    async def change(params, rows):
        if "period" in params:
            if fault == "empty":
                rows.clear()
            if fault == "negative":
                rows[0][1] = "-0.03"
            if fault == "conflict":
                rows.append([rows[0][0], "42", "12"])
        else:
            if fault == "phase":
                rows[1][0] = str(int(rows[1][0]) - 8 * HOUR)
            if fault == "stale":
                rows[1][-1] = "0"
            if fault == "bad_decimal":
                rows[1][7] = "NaN"

    exchange.change = change
    with pytest.raises(flow.FlowSourceError, match=reason):
        await flow.load_order_flow("xmu-usdt", "1d")
    assert len(exchange.calls) == 2


async def test_unknown_market_or_timeframe_rejected_locally(exchange):
    with pytest.raises(flow.FlowSourceError, match="unsupported_instrument"):
        await flow.load_order_flow("MU-USDT-SWAP", "1w")
    with pytest.raises(flow.FlowSourceError, match="unsupported_timeframe"):
        await flow.load_order_flow("xmu-usdt", "5m")
    assert not exchange.calls


@pytest.mark.parametrize(("hours", "requests"), [(0, 0), (1, 2), (100, 2), (101, 3), (167, 3)])
async def test_week_preview_requests_only_elapsed_hours(exchange, hours, requests, monkeypatch):
    # MockTransport closes its candles against the fixture clock too.
    end = MONDAY + timedelta(hours=hours, minutes=30)
    monkeypatch.setitem(globals(), "NOW_MS", int(end.timestamp()) * 1000)
    data = await flow.load_week_preview(
        "xmu-usdt", MONDAY, MONDAY + timedelta(hours=hours, minutes=30)
    )
    assert len(exchange.calls) == requests
    assert all((params.get("bar") or params.get("period")) == "1H" for params in exchange.calls)
    if hours:
        assert len(data.candles) == len(data.takers) == hours
        assert data.candles[-1].ts_open == MONDAY + timedelta(hours=hours - 1)
    else:
        assert data is None


@pytest.mark.parametrize("offset", [-1, 168])
async def test_preview_rejects_other_week(exchange, offset):
    with pytest.raises(flow.FlowSourceError, match="invalid_preview_window"):
        await flow.load_week_preview("xmu-usdt", MONDAY, MONDAY + timedelta(hours=offset))
    assert not exchange.calls
