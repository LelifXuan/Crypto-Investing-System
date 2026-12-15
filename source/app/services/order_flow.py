"""Independent OKX swap observations. The host spot/futures chart contributes no prices."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal as D
from decimal import localcontext
from typing import NamedTuple

from app.schemas.order_flow import FlowBar, FlowPattern, OrderFlowRead
from app.services.closed_candles import candle_close_at, select_closed_window, utc
from app.services.order_flow_review import review
from app.services.order_flow_source import LOWER, SYMBOLS, FlowInput, latest_rebase
from app.services.order_flow_study import number, study
from app.services.structure.neckline import NECKLINE_LOWER, refine_neckline_band
from app.services.structure.reversals import reversal_observations

STAGES = {
    "testing_second_extreme": "第二极值试探中",
    "awaiting_neckline": "等待收盘穿越颈线",
    "confirmed": "颈线已确认",
    "retested": "回测带内",
    "reclaimed": "已收复颈线带",
}
VARIANTS = {
    "equal": "近等高",
    "left_higher": "左峰较高",
    "right_higher": "右峰较高",
    "left_lower": "左底较低",
    "right_lower": "右底较低",
}
GOLD_NOTE = "黄金参考使用独立的 XAU 永续合约，和 XAUT 现货分开统计。"


def _ms(at):
    return int(at.timestamp()) * 1000


def _valid_amount(value):
    return (
        isinstance(value, D)
        and value.is_finite()
        and value >= 0
        and (not value or abs(value.adjusted()) <= 100)
    )


def _sign(value):
    return (value > 0) - (value < 0)


def _signal(body, delta):
    if delta is None:
        return "unknown"
    if not body or not delta:
        return "neutral"
    if body * delta > 0:
        return "aligned"
    return "price_up_flow_down" if body > 0 else "price_down_flow_up"


def _estimates(data, rows, tf, as_of):
    # Assign a lower bar's whole quote volume to its candle direction. A doji
    # uses previous close then previous sign. Never guess across a missing bar.
    lower = LOWER[tf]
    sub = select_closed_window(data.intrabars, lower, as_of=as_of).candles
    if (
        not sub
        or sub[0].instrument_id != data.symbol
        or sub[0].timeframe != lower
        or sub[0].source != rows[0].source
    ):
        return {}
    packed = {}
    direction = previous = None
    for bar in sub:
        direction = (
            _sign(bar.close - bar.open)
            or (previous is not None and _sign(bar.close - previous))
            or direction
        )
        previous = bar.close
        q = data.intrabar_quotes.get(_ms(bar.ts_open))
        if direction and _valid_amount(q):
            packed[bar.ts_open] = (bar, q, q * direction)
    results = {}
    for row in rows:
        cursor = row.ts_open
        end = candle_close_at(cursor, tf)
        subset = []
        while cursor < end and cursor in packed:
            subset.append(packed[cursor])
            cursor = candle_close_at(cursor, lower)
        if cursor != end or not subset:
            continue
        if (
            subset[0][0].open,
            max(a.high for a, _, _ in subset),
            min(a.low for a, _, _ in subset),
            subset[-1][0].close,
        ) != (row.open, row.high, row.low, row.close):
            continue
        total = sum(v for _, v, _ in subset)
        if abs(total - data.quote_volumes[_ms(row.ts_open)]) <= D(".001") and total > 0:
            results[row.ts_open] = sum(v for _, _, v in subset)
    return results


def _band_evidence(item, refined, bars):
    """Describe the latest closed test in its own contract, never backfill a level."""
    last = bars[-1]
    low, high = D(refined["low"]), D(refined["high"])
    title = "内带" if refined["status"] == "refined" else "外带"
    close = D(last.close)
    location = "内" if low <= close <= high else ("上方" if close > high else "下方")
    note = f"最近收在{title}{location}。"
    if D(last.low) <= high and D(last.high) >= low:
        if last.reported_signal == "price_up_flow_down":
            note += "触带时收涨、主动卖额占优，观察承接。"
        elif last.reported_signal == "price_down_flow_up":
            note += "触带时收跌、主动买额占优，观察抛压。"
        elif last.reported_signal == "aligned":
            note += "触带时价格与主动差额同向。"
        elif last.reported_signal == "unknown":
            note += "触带时主动成交证据不足。"
    if item["confirmation_time"]:
        confirmed = utc(item["confirmation_time"])
        origin = next((b for b in bars if b.close_at == confirmed), None)
        if origin and origin.close_at < last.close_at and D(origin.quote_volume) > 0:
            ratio = D(last.quote_volume) / D(origin.quote_volume)
            note += f"最近成交额为首次穿越时的 {ratio:.2f} 倍。"
    return note


def _observations(rows, data, tf, as_of, bars):
    patterns = []
    items = reversal_observations(data.symbol, tf, rows)
    target = NECKLINE_LOWER.get(tf)
    children = data.band_candles(tf) if items and target else []
    for item in items:
        left, _, right = item["anchors"]
        band = item["neckline_band"]
        top = item["pattern_type"] == "double_top"
        name = VARIANTS[item["variant"]] if top or item["variant"] != "equal" else "近等低"
        refined = (
            refine_neckline_band(
                children,
                instrument_id=data.symbol,
                source=rows[0].source,
                timeframe=target,
                left_at=candle_close_at(utc(left["time"]), tf),
                right_at=utc(right["time"]),
                as_of=as_of,
                outer_low=D(band["low"]),
                outer_high=D(band["high"]),
                pattern_type=item["pattern_type"],
            )
            if target
            else {**band, "status": "unchanged"}
        )
        ok = refined["status"] == "refined"
        if not target:
            note = "1h 为最低观察周期，保留外带。"
        elif ok:
            labels = {"support": "支撑", "resistance": "压力"}
            before, after = (labels[refined[k]["role"]] for k in ("left", "right"))
            note = f"{target} 内带由左侧{before}与右侧{after}确定，左右各两根确认。"
            if refined["sensitive"]:
                note += "改变摆动确认根数时结果有变化。"
        elif refined["reason"] in {"missing_flanking_swing", "coincident_swings"}:
            note = f"{target} 双侧支撑或压力不足，保留外带。"
        else:
            note = f"{target} 行情或中心极值未通过核验，保留外带。"
        vol = item["volume_evidence"]
        relation = {"higher": "放大", "lower": "收缩", "equal": "持平"}.get(vol["second_vs_first"])
        if relation:
            note += f"第二处成交量较第一处{relation}。"
        note += _band_evidence(item, refined, bars)
        patterns.append(
            FlowPattern(
                name=name + (" M 顶" if top else " W 底"),
                stage="已跌回颈线带下方"
                if not top and item["stage"] == "reclaimed"
                else STAGES[item["stage"]],
                neck_low=band["low"],
                neck_high=band["high"],
                inner_low=refined["low"] if ok else None,
                inner_high=refined["high"] if ok else None,
                first=left["price"],
                second=right["price"],
                note=note,
            )
        )
    return patterns


def _context(prior, row):
    if len(prior) < 20:
        return None
    hi = max(x.high for x in prior[-20:])
    lo = min(x.low for x in prior[-20:])
    if row.close > hi:
        return "收盘突破前 20 根高点"
    if row.close < lo:
        return "收盘跌破前 20 根低点"
    if row.low <= lo and row.high >= hi:
        return "触及前 20 根上下沿"
    if row.low <= lo:
        return "下探前 20 根低点后收回"
    if row.high >= hi:
        return "上探前 20 根高点后回落"
    return "前 20 根区间内"


def _series(rows, tf, quotes, takers, estimated):
    result = []
    cvd = None
    segment = 0
    for i, row in enumerate(rows):
        t = _ms(row.ts_open)
        amount = quotes[t]
        buy, sell = takers.get(t, (None, None))
        quality = "missing"
        delta = normalized = None
        if _valid_amount(buy) and _valid_amount(sell) and buy + sell > 0 and amount > 0:
            # The exchange can report a different scope from total candle
            # turnover. Fail closed when that gap can reverse the sign.
            total = buy + sell
            delta = buy - sell
            gap = abs(total - amount)
            quality = (
                "matched" if gap <= D(".0001") else "uncertain" if gap >= abs(delta) else "partial"
            )
            normalized = 100 * delta / total
        else:
            buy = sell = None
        if quality in {"matched", "partial"}:
            if cvd is None:
                segment += 1
                cvd = D(0)
            cvd += delta
        else:
            cvd = None
        body = row.close - row.open
        signal = _signal(body, delta if cvd is not None else None)
        candidate = {
            "price_up_flow_down": "主动卖出占优，可能有被动买盘承接",
            "price_down_flow_up": "主动买入占优，可能有被动卖盘承接",
        }.get(signal)
        if candidate and i and result[-1].reported_signal == signal:
            candidate = "连续出现，" + candidate
        change = 100 * body / row.open
        spread = row.high - row.low
        est = estimated.get(row.ts_open)
        result.append(
            FlowBar(
                open_at=row.ts_open,
                close_at=candle_close_at(row.ts_open, tf),
                open=number(row.open),
                high=number(row.high),
                low=number(row.low),
                close=number(row.close),
                quote_volume=number(amount),
                buy=number(buy),
                sell=number(sell),
                reported=number(delta),
                estimated=number(est),
                normalized_pct=number(normalized),
                change_pct=number(change),
                efficiency=number(abs(change) * 1000000 / amount) if amount else None,
                position_pct=number(100 * (row.close - row.low) / spread) if spread else None,
                reported_signal=signal,
                estimated_signal=_signal(body, est),
                segment=segment if cvd is not None else None,
                cvd=number(cvd),
                quality=quality,
                absorption=candidate,
                context=_context(rows[:i], row),
            )
        )
    return result


class _Prices(NamedTuple):
    ts_open: datetime
    open: D
    high: D
    low: D
    close: D


def valid_flow_history(report: OrderFlowRead) -> bool:
    """Reconcile the cached closed sequence without fetching or inferring missing trades."""
    tf = report.timeframe
    if not 1 <= len(report.bars) <= 100 or report.lower_timeframe != LOWER[tf]:
        return False
    prices, quotes, takers, estimates = [], {}, {}, {}
    expected = report.bars[0].open_at
    for b in report.bars:
        if b.open_at != expected or candle_close_at(expected, tf) != b.close_at:
            return False
        expected = b.close_at
        p = _Prices(b.open_at, D(b.open), D(b.high), D(b.low), D(b.close))
        if not all(_valid_amount(v) and v > 0 for v in p[1:]) or not (
            p.low <= min(p.open, p.close) <= max(p.open, p.close) <= p.high
        ):
            return False
        prices.append(p)
        t = _ms(b.open_at)
        quotes[t] = D(b.quote_volume)
        if not _valid_amount(quotes[t]):
            return False
        if b.buy is not None and b.sell is not None:
            takers[t] = D(b.buy), D(b.sell)
        if b.estimated is not None:
            estimates[b.open_at] = D(b.estimated)
            if not _valid_amount(estimates[b.open_at].copy_abs()):
                return False
    # Replay the same decimal arithmetic used at publication. In particular a
    # missing observation starts a new CVD segment, even after a cache hit.
    with localcontext() as ctx:
        ctx.prec = 50
        bars = _series(prices, tf, quotes, takers, estimates)
        if bars != report.bars or not any(b.cvd is not None for b in bars):
            return False
        divergences, stats = study(bars)
        if divergences != report.divergences or stats != report.stats:
            return False
        if report.review:
            # The original base volumes are absent. Recheck the confirmation
            # clock and cohorts without reconstructing historical patterns.
            for cohort in report.review.cohorts:
                for event in cohort.events:
                    if (
                        not 0 <= event.index < len(bars)
                        or event.known_at != bars[event.index].close_at
                    ):
                        return False
    return True


def weekly_preview(preview, symbol, expected_start, as_of, *, source="okx:history-candles"):
    with localcontext() as ctx:
        ctx.prec = 50
        return _weekly_preview(preview, symbol, expected_start, as_of, source)


def _weekly_preview(preview, symbol, expected_start, as_of, source):
    # Current weekly API values can be one-sided until final settlement. Build
    # an isolated preview from complete, reconciled hourly buckets only.
    if not preview or preview.symbol != symbol:
        return None
    rows = select_closed_window(preview.candles, "1h", as_of=as_of).candles
    if (
        not rows
        or len(rows) >= 168
        or rows[0].ts_open != expected_start
        or rows[0].instrument_id != symbol
        or rows[0].timeframe != "1h"
        or rows[0].source != source
        or candle_close_at(rows[-1].ts_open, "1h")
        != as_of.replace(minute=0, second=0, microsecond=0)
    ):
        return None
    total = buy = sell = estimated = D(0)
    prev = direction = None
    for row in rows:
        t = _ms(row.ts_open)
        b, s = preview.takers.get(t, (None, None))
        amount = preview.quote_volumes.get(t)
        if not all(map(_valid_amount, (b, s, amount))) or abs(b + s - amount) > D(".0001"):
            return None
        total += amount
        buy += b
        sell += s
        direction = (
            _sign(row.close - row.open)
            or (prev is not None and _sign(row.close - prev))
            or direction
        )
        prev = row.close
        if direction is None and amount:
            estimated = None
        if estimated is not None and direction:
            estimated += direction * amount
    if not total or not buy + sell:
        return None
    high = max(row.high for row in rows)
    low = min(row.low for row in rows)
    opening = rows[0].open
    last = rows[-1].close
    change = 100 * (last - opening) / opening
    return FlowBar(
        open_at=expected_start,
        close_at=candle_close_at(rows[-1].ts_open, "1h"),
        open=number(opening),
        high=number(high),
        low=number(low),
        close=number(last),
        quote_volume=number(total),
        buy=number(buy),
        sell=number(sell),
        reported=number(buy - sell),
        estimated=number(estimated),
        normalized_pct=number(100 * (buy - sell) / (buy + sell)),
        change_pct=number(change),
        efficiency=number(abs(change) * 1000000 / total),
        position_pct=number(100 * (last - low) / (high - low)) if high > low else None,
        reported_signal="unknown",
        estimated_signal="unknown",
        cvd=None,
        segment=None,
        quality="matched",
        absorption=None,
        context=None,
    )


def calculate_order_flow(
    data: FlowInput, instrument_id: str, timeframe: str, as_of, *, primary_only: bool = False
) -> OrderFlowRead:
    as_of = utc(as_of)
    rows = select_closed_window(data.candles, timeframe, as_of=as_of).candles
    boundary = latest_rebase(data.symbol, as_of)
    if boundary:
        rows = [row for row in rows if row.ts_open >= boundary]
    if (
        not rows
        or data.symbol != SYMBOLS[instrument_id]
        or rows[0].instrument_id != data.symbol
        or rows[0].timeframe != timeframe
        or not rows[0].source
        or not all(_valid_amount(data.quote_volumes.get(_ms(x.ts_open))) for x in rows)
    ):
        raise ValueError("flow_window_invalid")
    with localcontext() as ctx:
        ctx.prec = 50
        estimates = {} if primary_only else _estimates(data, rows, timeframe, as_of)
        bars = _series(rows, timeframe, data.quote_volumes, data.takers, estimates)
        observations, stats = study(bars)
        if primary_only:
            stats = [s for s in stats if s.basis != "estimated"]
        patterns = [] if primary_only else _observations(rows, data, timeframe, as_of, bars)
        notes = [GOLD_NOTE] if instrument_id == "xaut-usdt" else []
        if boundary and len(rows) < 100:
            notes.append(
                f"合约于 {boundary:%Y-%m-%d} 调整计价，仅统计调整后的 {len(rows)} 根完整 K 线。"
            )
        if not primary_only and len(estimates) < len(rows):
            notes.append(f"低周期估算覆盖 {len(estimates)}/{len(rows)} 根。")
        if any(b.quality == "partial" for b in bars):
            notes.append("部分主动成交总额与行情成交额有差异。")
        if any(b.quality in {"missing", "uncertain"} for b in bars):
            notes.append("缺窗或总额差异足以改变符号时中断 CVD，跳过对应信号。")
        if not any(b.cvd is not None for b in bars):
            raise ValueError("no_reliable_order_flow")
        return OrderFlowRead(
            instrument_id=instrument_id,
            timeframe=timeframe,
            symbol=data.symbol,
            generated_at=as_of,
            status="ready",
            message="".join(notes) or None,
            lower_timeframe=LOWER[timeframe],
            band_timeframe=NECKLINE_LOWER.get(timeframe),
            bars=bars,
            stats=stats,
            review=None if primary_only else review(bars, observations, rows, timeframe),
            divergences=observations,
            patterns=patterns,
            preview=weekly_preview(
                data.preview, data.symbol, bars[-1].close_at, as_of, source=rows[-1].source
            )
            if timeframe == "1w" and not primary_only
            else None,
        )
