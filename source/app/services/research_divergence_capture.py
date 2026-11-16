"""Independently rebuild the bound archive projection and its human interpretation."""

from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, localcontext

from app.schemas.research_divergence import ResearchDivergenceContext
from app.schemas.research_divergence_reading import (
    DivergencePeriodReading,
    ResearchDivergenceReading,
)
from app.services.research_divergence_reader import ResearchDivergenceService

LABELS = {
    "regular_bullish": "底背离",
    "regular_bearish": "顶背离",
    "hidden_bullish": "隐藏底背离",
    "hidden_bearish": "隐藏顶背离",
    "none": "—",
}
NAMES = {"macd_dif": "DIF", "macd_histogram": "柱值", "rsi14": "RSI"}


def number(value):
    if value is None:
        return "—"
    value = Decimal(value)
    with localcontext() as ctx:
        ctx.prec = 256
        cents = value.copy_abs().quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if cents == 0 and value:
        return ">-0.01" if value < 0 else "<0.01"
    whole, fraction = f"{cents:,.2f}".split(".")
    tail = fraction.rstrip("0")
    return ("-" if value < 0 and cents else "") + whole + ("." + tail if tail else "")


def period(tf):
    return "4H" if tf == "4h" else "周线" if tf == "1w" else "日线"


def utc(ms):
    return (
        "—"
        if ms is None
        else (datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=ms)).strftime(
            "%Y-%m-%d %H:%M UTC"
        )
    )


def _view(state, tf):
    return next((p for p in state["data"]["prices"] if p["series"]["timeframe"] == tf), None)


def _describe(frame, view, horizon, status):
    result = DivergencePeriodReading(status=status, references=(frame.snapshot_id,))
    if frame.status != "ready":
        return DivergencePeriodReading()
    events = [
        e for e in frame.events if e.lifecycle in {"candidate", "watching", "price_confirmed"}
    ]
    if not events:
        return result
    item = max(events, key=lambda e: e.second.open_ms)
    tf, bull = frame.series.timeframe, item.first.role == "support"
    side = "long" if bull else "short"
    features = [NAMES[m.name] + LABELS[m.kind] for m in item.metrics if m.kind != "none"]
    for field, label in (("peak_kind", "柱峰"),):
        kind = getattr(item.histogram, field)
        if kind != "none":
            features.append(label + LABELS[kind])
    if item.histogram.area_kind != "none":
        features.append(
            ("负" if item.histogram.second_wave.side == "negative" else "正")
            + "柱完整面积"
            + ("收缩" if item.histogram.area_relation == "smaller" else "扩大")
        )
    kind = next((m.kind for m in item.metrics if m.kind != "none"), None)
    kind = kind or (
        item.histogram.peak_kind if item.histogram.peak_kind != "none" else item.histogram.area_kind
    )
    contacts = tuple(
        dict.fromkeys(
            period(c.source_series.timeframe)
            + c.label.replace("Fib retracement ", "Fib回撤").replace("Fib extension ", "Fib拓展")
            for c in sorted(
                item.contacts, key=lambda c: 0 if c.source_series.timeframe == "1d" else 1
            )
        )
    )
    row = next((r for r in horizon.get("rows", ()) if r["timeframe"] == tf), {})
    filtered = row.get("filter") == ("no_long" if bull else "no_short")
    primary, main = horizon.get("primarySide", "unknown"), horizon.get("primaryTimeframe")
    context = "结构验证"
    if primary != "unknown":
        context = (
            ("顺主线延续观察" if kind.startswith("hidden") else "顺主线回调减弱观察")
            if primary == side
            else (
                ("空头主线中的反弹观察" if bull else "多头主线中的回调观察")
                if main != tf
                else "主周期反向观察"
            )
        )
    higher = next(
        (
            row
            for higher_tf in (("1d", "1w") if tf == "4h" else ("1w",))
            for row in horizon.get("rows", ())
            if row["timeframe"] == higher_tf and row.get("direction") in {"up", "down"}
        ),
        None,
    )
    if higher:
        higher_side = "long" if higher["direction"] == "up" else "short"
        context = (
            period(higher["timeframe"])
            + ("空头" if higher["direction"] == "down" else "多头")
            + "中的"
            + period(tf)
            + ("反弹" if bull else "回调")
            + "观察"
            if higher_side != side
            else "顺" + period(higher["timeframe"]) + "方向的延续观察"
            if kind.startswith("hidden")
            else period(higher["timeframe"]) + "波段内的回调减弱观察"
        )
    if all(m.kind == "none" for m in item.metrics) and item.histogram.peak_kind == "none":
        context = (period(higher["timeframe"]) + "波段内的" if higher else "") + "柱面积差异观察"
    neck, invalid = item.neckline.price, item.second.price
    close = Decimal(view["snapshot"]["analysis"]["close"])
    holding = close > neck if bull else close < neck
    boundary = period(tf) + "收盘" + ("站上" if bull else "跌破") + number(neck)
    stage = (
        f"锚点候选，仍需{item.pending_right_bars}根收盘确认"
        if item.lifecycle == "candidate"
        else "等待" + boundary
        if item.lifecycle == "watching"
        else "已越过验证位" + number(neck)
        if holding
        else "曾越过" + number(neck) + "，当前回到内侧"
    )
    summary = (
        ("上次证据 · " if status == "last_known" else "")
        + period(tf)
        + "："
        + "、".join(features)
        + "；"
        + context
        + "；"
        + stage
        + ("；VEGAS仍过滤该方向" if filtered else "")
        + "。"
    )
    readings = "；".join(
        f"{NAMES[m.name]} {number(m.first)}至{number(m.second)}（{LABELS[m.kind]}）"
        for m in item.metrics
    )
    location = (
        "形成位置：" + "、".join(contacts[:6]) + ("等" if len(contacts) > 6 else "") + "。 "
        if contacts
        else ""
    )
    waves = "完整面积—"
    if item.histogram.area_kind != "none":
        first, second = item.histogram.first_wave, item.histogram.second_wave
        waves = (
            f"前波{first.bars}根、面积{number(first.area_abs)}、每根均值{number(first.mean_abs)}；"
            f"后波{second.bars}根、面积{number(second.area_abs)}、每根均值{number(second.mean_abs)}"
        )
    details = (
        f"{summary} {location}验证位{number(neck)}，失效位{number(invalid)}。 "
        f"配对读数：{readings}。 锚点确认{utc(item.formed_close_ms)}；"
        f"首次价格验证{utc(item.confirmation_close_ms)}。 柱形比较截至锚点形成时；"
        f"{waves}。"
    )
    return result.model_copy(
        update=dict(
            eventId=item.event_id,
            kind=kind,
            side=side,
            stage=item.lifecycle,
            holding=holding,
            filtered=filtered,
            validation=neck,
            invalidation=invalid,
            features=tuple(features),
            contacts=contacts,
            summary=summary,
            details=details,
        )
    )


def divergence_reading(state, horizon):
    result = ResearchDivergenceReading(
        fourHour=DivergencePeriodReading(), daily=DivergencePeriodReading()
    )
    raw = (state.get("divergences") or {}).get("current")
    if raw is None:
        return result
    read = ResearchDivergenceContext.model_validate(raw)
    cutoff = datetime.fromisoformat(state["data"]["generated_at"].replace("Z", "+00:00"))
    rows = {}
    for tf, key, frame in (("4h", "fourHour", read.four_hour), ("1d", "daily", read.daily)):
        if frame is None:
            continue
        p = _view(state, tf)
        stale = (
            state.get("priceReadError")
            or (state.get("divergenceErrors") or {}).get("current")
            or read.as_of != cutoff
            or p["status"] != "ready"
        )
        rows[key] = _describe(frame, p, horizon, "last_known" if stale else "observed")
    result = result.model_copy(update=rows)
    refs = tuple(dict.fromkeys((*result.fourHour.references, *result.daily.references)))
    selected = result.daily if state["timeframe"] == "1d" else result.fourHour
    return result.model_copy(
        update=dict(
            references=refs,
            summary=" ".join(
                r.details for r in (result.fourHour, result.daily) if r.summary != "—"
            ),
            focus=" ".join(
                (
                    [result.daily.summary]
                    if state["timeframe"] == "4h" and result.daily.summary != "—"
                    else []
                )
                + ([] if selected.summary == "—" else [selected.summary])
            ),
        )
    )


async def verify_divergence_context(publications, state, horizon, cutoff, now):
    values, flags = (
        state.get("divergences", {"current": None}),
        state.get("divergenceErrors", {"current": False}),
    )
    if (
        not isinstance(values, dict)
        or set(values) != {"current"}
        or not isinstance(flags, dict)
        or set(flags) != {"current"}
        or type(flags["current"]) is not bool
    ):
        raise ValueError("divergence_inputs_invalid")
    raw = values["current"]
    if raw is not None:
        read = ResearchDivergenceContext.model_validate(raw)
        ids = {
            tf: (_view(state, tf).get("snapshot") or {}).get("snapshot_id") for tf in ("4h", "1d")
        }
        if (
            read.asset != state["asset"]
            or read.product != state["product"]
            or read.as_of > cutoff
            or read.four_hour.snapshot_id != ids["4h"]
            or read.day_snapshot_id != ids["1d"]
            or read.four_hour.limit != 12
            or read.four_hour.expiry_bars != 12
        ):
            raise ValueError("divergence_scope_or_clock_invalid")
        actual = await ResearchDivergenceService(publications, clock=lambda: now).read(
            asset=state["asset"],
            product=state["product"],
            as_of=read.as_of,
            four_hour_snapshot_id=ids["4h"],
            day_snapshot_id=ids["1d"],
        )
        if actual != read:
            raise ValueError("divergence_projection_changed")
    return divergence_reading(state, horizon)
