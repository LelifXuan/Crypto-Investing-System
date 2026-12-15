import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.schemas.market import CandleRead
from app.services import order_flow_reader as reader
from app.services.order_flow import calculate_order_flow
from app.services.order_flow_source import FlowInput, FlowSourceError

IID = "xmu-usdt"
SYMBOL = "MU-USDT-SWAP"
BASE = datetime(2026, 9, 7, tzinfo=UTC)
HOUR = timedelta(hours=1)


def ts(t):
    return int(t.timestamp()) * 1000


def candle(t, price, tf="1h", opening=None):
    opening = price if opening is None else opening
    return CandleRead(
        candle_id=0,
        instrument_id=SYMBOL,
        source="fixture",
        ts_open=t,
        timeframe=tf,
        open=opening,
        high=max(price, opening),
        low=min(price, opening),
        close=price,
        volume=1,
    )


def sample(values, start=BASE):
    rows = [candle(start + i * HOUR, v) for i, v in enumerate(values)]
    amounts = {ts(x.ts_open): D(100) for x in rows}
    return FlowInput(SYMBOL, rows, amounts, {k: (D(60), D(40)) for k in amounts}, [], {})


def calc(data):
    return calculate_order_flow(data, IID, "1h", data.candles[-1].ts_open + HOUR)


def test_trade_side_differs_from_lower_candle_polarity_and_requires_complete_same_market():
    d = sample([103])
    d.candles[0] = candle(BASE, 103, opening=100)
    d.intrabars = [
        candle(BASE + timedelta(minutes=5 * i), price, "5m", opening=opening)
        for i, (opening, price) in enumerate(
            [(100, 103), (103, 102)] + [(102, 102)] * 9 + [(102, 103)]
        )
    ]
    d.intrabar_quotes = {ts(b.ts_open): D(5) for b in d.intrabars}
    d.intrabar_quotes[ts(d.intrabars[1].ts_open)] = D(45)
    result = calc(d)
    b = result.bars[0]
    assert b.reported == "20" and b.normalized_pct == "20" and b.estimated == "-80"
    assert b.change_pct == "3" and b.estimated_signal == "price_up_flow_down"
    assert b.reported_signal == "aligned" and not b.absorption
    assert result.stats[1].events == 1 and result.stats[1].horizons[0].samples == 0
    d.intrabars[1].instrument_id = "XMU-USDT"
    assert calc(d).bars[0].estimated is None
    d.intrabars.pop(1)
    assert calc(d).bars[0].estimated is None
    d.candles[0].instrument_id = "XMU-USDT"
    with pytest.raises(ValueError, match="flow_window_invalid"):
        calc(d)


def test_gap_segment_reset_and_no_artificial_zero():
    d = sample([90, 92, 94, 93, 95, 96])
    d.takers.pop(ts(BASE + HOUR))
    d.takers[ts(BASE + 2 * HOUR)] = (D(45), D(44))
    d.takers[ts(BASE + 3 * HOUR)] = (D(60), D(39))
    d.takers[ts(BASE + 4 * HOUR)] = (D(0), D(0))
    d.takers[ts(BASE + 5 * HOUR)] = (D(50), D(50))
    rows = calc(d).bars
    assert [b.quality for b in rows] == [
        "matched",
        "missing",
        "uncertain",
        "partial",
        "missing",
        "matched",
    ]
    assert [b.segment for b in rows] == [1, None, None, 2, None, 3]
    assert [b.cvd for b in rows] == ["20", None, None, "21", None, "0"]
    assert rows[2].reported_signal == "unknown" and rows[2].reported == "1"
    assert rows[-1].reported_signal == "neutral"


def test_forward_paths_use_signal_close_and_require_maturity():
    d = sample([100, 90, 120, 80])
    d.candles[0] = candle(BASE, 100, opening=70)
    d.takers[ts(BASE)] = (D(20), D(80))
    res = calc(d)
    assert res.bars[0].absorption
    one, three, five, ten = res.stats[0].horizons
    assert one.aligned == 1 and D(one.mean_pct) == 10 and D(one.mae_pct) == 0
    assert D(three.mfe_pct) == 20 and D(three.mae_pct) == 20
    assert five.samples == ten.samples == 0 and ten.mean_pct is None and three.payoff is None
    assert res.stats[1].eligible == 0


@pytest.mark.parametrize("low", [True, False])
@pytest.mark.parametrize("hidden", [True, False])
def test_pivot_clock_and_no_cross_segment(low, hidden):
    values = [10, 11, 15, 12, 11, 10, 12, 14 if hidden else 16, 12, 10, 9]
    d = sample([30 - x for x in values] if low else values)
    if low == hidden:
        d.takers = {k: (s, b) for k, (b, s) in d.takers.items()}
    result = calc(d)
    obs = next(x for x in result.divergences if x.second_at == BASE + 7 * HOUR)
    assert obs.kind == ("隐性" if hidden else "常规") + ("底背离" if low else "顶背离")
    assert obs.known_at == BASE + 10 * HOUR
    assert result.stats[2].horizons[0].aligned == 1
    short = calculate_order_flow(d, IID, "1h", BASE + 9 * HOUR)
    assert not short.divergences and len(short.bars) == 9
    d.takers.pop(ts(BASE + 5 * HOUR))
    assert not calc(d).divergences


def test_preview_is_separate_from_week_and_discarded_on_partial_data():
    current = BASE + 7 * timedelta(days=1)
    d = sample([110])
    d.candles[0].timeframe = "1w"
    d.preview = sample([101, 100], start=current)
    d.preview.candles[0] = candle(current, 101, opening=100)
    d.preview.candles[1] = candle(current + HOUR, 100, opening=101)
    result = calculate_order_flow(d, IID, "1w", current + 2 * HOUR)
    assert result.preview.reported == "40" and result.preview.estimated == "0"
    assert result.preview.cvd is None and result.preview.reported_signal == "unknown"
    assert len(result.bars) == 1 and result.stats[0].eligible == 1
    d.preview.takers.pop(ts(current))
    other = calculate_order_flow(d, IID, "1w", current + 2 * HOUR)
    assert other.preview is None and result.stats == other.stats and result.bars == other.bars


async def test_endpoint_cache_isolation_singleflight_and_failed_refresh(monkeypatch, tmp_path):
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)

    async def source(*_):
        await asyncio.sleep(0.05)
        return sample([110, 115], now - 2 * HOUR)

    fetch = AsyncMock(side_effect=source)
    monkeypatch.setattr(reader, "load_order_flow", fetch)
    monkeypatch.setattr(reader, "app_paths", SimpleNamespace(cache_dir=tmp_path))
    monkeypatch.setattr(reader, "settings", SimpleNamespace(research_external_reads_enabled=True))
    results = await asyncio.gather(*(reader.read_order_flow(IID, "1h") for _ in range(4)))
    assert fetch.await_count == 1 and all(x.status == "ready" for x in results)
    cache = next(tmp_path.rglob("*.json"))
    before = cache.read_bytes()
    fetch.side_effect = FlowSourceError("okx_unavailable")
    assert (await reader.read_order_flow(IID, "1h")).status == "ready" and fetch.await_count == 1
    stale = await reader.read_order_flow(IID, "1h", force=True)
    assert (
        stale.status == "stale" and stale.bars == results[0].bars and cache.read_bytes() == before
    )
    assert (await reader.read_order_flow("xamd-usdt", "1h")).status == "unavailable"
    assert (await reader.read_order_flow("../xmu-usdt", "1h")).status == "unsupported"
    assert (await reader.read_order_flow(IID, "1M")).status == "unsupported"
    cache.write_bytes(b"{}")
    assert (await reader.read_order_flow(IID, "1h")).status == "unavailable"


def test_registered_order_flow_schema():
    from app.main import app

    schema = app.openapi()
    route = schema["paths"]["/api/v1/analysis/order-flow"]["get"]
    assert route["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "OrderFlowRead"
    )


@pytest.mark.parametrize(
    ("tf", "hours", "delta_tf", "band_tf"),
    [
        ("1w", 168, "1h", "1d"),
        ("1d", 24, "1h", "4h"),
        ("4h", 4, "15m", "1h"),
        ("1h", 1, "5m", None),
    ],
)
def test_flow_band_has_own_ladder_and_keeps_outer_when_children_missing(
    tf, hours, delta_tf, band_tf
):
    data = sample(
        [70, 72, 74, 78, 83, 93, 110, 103, 96, 92, 88, 85, 89, 93, 97, 100, 98, 92, 80, 72]
    )
    for i, bar in enumerate(data.candles):
        bar.ts_open = BASE + timedelta(hours=hours * i)
        bar.timeframe = tf
    data.candles[11].low = D("80")
    data.quote_volumes = {ts(x.ts_open): D(100) for x in data.candles}
    data.takers = {k: (D(60), D(40)) for k in data.quote_volumes}
    result = calculate_order_flow(data, IID, tf, data.candles[-1].ts_open + hours * HOUR)
    assert result.lower_timeframe == delta_tf and result.band_timeframe == band_tf
    item = result.patterns[0]
    assert item.inner_low is item.inner_high is None
    assert (item.neck_low, item.neck_high) == ("80", "85")
    assert (band_tf or "最低观察周期") in item.note


@pytest.mark.parametrize(
    "damage", ["clock", "gap", "quality", "cvd", "early", "signal", "receipt", "review"]
)
def test_cache_rechecks_confirmation_clock_and_segments(tmp_path, damage):
    d = sample([10, 11, 15, 12, 11, 10, 12, 16, 12, 10, 9])
    d.takers = {k: (s, b) for k, (b, s) in d.takers.items()}
    report = calc(d)
    assert report.divergences
    path = tmp_path / "order.json"
    reader._save(path, report)
    assert reader._read(path, IID, "1h", report.generated_at) == report
    if damage == "clock":
        report.bars[6].close_at = report.generated_at + HOUR
    elif damage == "gap":
        report.bars.pop(6)
    elif damage == "quality":
        report.bars[5].quality = "uncertain"
    elif damage == "cvd":
        report.bars[4].cvd = "99999999999"
    elif damage == "early":
        report.divergences[0].known_at = report.bars[7].close_at
    elif damage == "signal":
        report.bars[3].reported_signal = "price_up_flow_down"
    elif damage == "receipt":
        report.bars[4].buy = "4000"
    else:
        event = next(x for c in report.review.cohorts for x in c.events)
        event.known_at -= HOUR
    path.write_text(report.model_dump_json(), encoding="utf8")
    assert reader._read(path, IID, "1h", report.generated_at) is None


@pytest.mark.parametrize("damage", ["prices", "takers", "estimates"])
async def test_force_refresh_preserves_complete_window_on_short_response(
    tmp_path, monkeypatch, damage
):
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    data = sample([100, 101, 102], now - 3 * HOUR)
    data.intrabars = [
        candle(now - 3 * HOUR + timedelta(minutes=5 * i), 100 + i // 12, "5m") for i in range(36)
    ]
    data.intrabar_quotes = {
        ts(b.ts_open): D(8 if i % 12 else 12) for i, b in enumerate(data.intrabars)
    }
    old = calc(data)
    assert old.bars[-1].estimated is not None
    path = tmp_path / "order.json"
    reader._save(path, old)
    before = path.read_bytes()
    if damage == "prices":
        data.candles.pop(0)
    elif damage == "takers":
        data.takers.pop(ts(now - 2 * HOUR))
    else:
        data.intrabar_quotes.pop(ts(now - 2 * HOUR))
    monkeypatch.setattr(reader, "load_order_flow", AsyncMock(return_value=data))
    result = await reader._refresh(path, IID, "1h", old)
    assert result.status == "stale" and result.bars == old.bars
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "boundary",
    [
        datetime(2026, 6, 30, 8, tzinfo=UTC),
        datetime(2026, 11, 12, 9, 30, tzinfo=UTC),
    ],
)
def test_anthropic_rebase_breaks_prices_cvd_and_cached_history(boundary, tmp_path):
    start = boundary.replace(minute=0) - 3 * HOUR
    data = sample([1000, 1001, 999, 100, 102, 101], start)
    data.symbol = "ANTHROPIC-USDT-SWAP"
    for b in data.candles:
        b.instrument_id = data.symbol
    old = calculate_order_flow(data, "xant-usdt", "1h", boundary - timedelta(minutes=1))
    path = tmp_path / "ant.json"
    reader._save(path, old)
    assert reader._read(path, "xant-usdt", "1h", old.generated_at)
    assert reader._read(path, "xant-usdt", "1h", boundary) is None
    report = calculate_order_flow(data, "xant-usdt", "1h", start + 6 * HOUR)
    assert len(report.bars) == (2 if boundary.minute else 3)
    assert report.bars[0].open_at >= boundary and report.bars[0].cvd == "20"
    assert report.stats[0].eligible == len(report.bars) and not report.divergences
    assert str(boundary.date()) in report.message
    reader._save(path, report)
    assert reader._read(path, "xant-usdt", "1h", report.generated_at) == report
