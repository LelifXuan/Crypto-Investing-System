"""Server mirror of the versioned macro presentation, after source verification."""

from datetime import UTC, datetime, timedelta
from fractions import Fraction

from app.schemas.research_macro_reading import ResearchMacroReleaseReading

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
PROVIDERS = {
    "investing_calendar": "Investing日历",
    "forex_factory": "Forex Factory日历",
    "reuters_survey": "Reuters调查报道",
}
PAIR_LABELS = {
    "unavailable": "—",
    "actual_only": "预期—",
    "forecast_only": "公布—",
    "scope_mismatch": "口径不符",
    "ambiguous_event": "参考月份待明确",
    "unproven_pre_release": "缺少事前快照依据",
    "conflicting_vintage": "同快照数值冲突",
    "stale_actual": "上次公布版本",
    "missing_forecast_value": "预期—",
}


def at(value):
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.astimezone(UTC) if result.tzinfo else None
    except ValueError:
        return None


def utc(value):
    parsed = at(value)
    return parsed.strftime("%Y-%m-%d %H:%M") if parsed else "—"


def number(value):
    if value is None:
        return "—"
    try:
        exact = Fraction(value)
    except (ValueError, TypeError, ZeroDivisionError):
        return "—"
    scaled = abs(exact) * 100
    whole, remainder = divmod(scaled.numerator, scaled.denominator)
    cents = whole + (remainder * 2 >= scaled.denominator)
    if not cents and exact:
        return ">-0.01" if exact < 0 else "<0.01"
    fraction = f"{cents % 100:02d}".rstrip("0")
    return (
        ("-" if exact < 0 and cents else "")
        + f"{cents // 100:,}"
        + ("." + fraction if fraction else "")
    )


def unknown():
    return ResearchMacroReleaseReading(
        status="unknown",
        changeKind="not_compared",
        events=(),
        summary="",
        details="",
        references=(),
    )


def _price(reaction, view, state, as_of, when, stale):
    if reaction is None or reaction["status"] != "observed":
        return "unknown"
    series = reaction["series"]
    if (series["asset"], series["product"]) != (state["asset"], state["product"]):
        return "unknown"
    snapshot = (view or {}).get("snapshot")
    if not stale and (
        snapshot is None
        or snapshot["snapshot_id"] != reaction["snapshot_id"]
        or snapshot["analysis"]["input_hash"] != reaction["input_hash"]
        or snapshot["history_document"] != reaction["history_document"]
        or at(snapshot["analysis"]["available_at"]) != at(reaction["source_available_at"])
        or at(snapshot["published_at"]) != at(reaction["source_published_at"])
        or any(
            snapshot["analysis"]["series"].get(key) != series[key]
            for key in (
                "asset",
                "product",
                "timeframe",
                "provider",
                "quote",
                "bar_timezone",
            )
        )
    ):
        return "unknown"
    return (
        "up"
        if Fraction(reaction["percent_change"]) > 0
        else "down"
        if Fraction(reaction["percent_change"]) < 0
        else "flat"
    )


def _awaiting(reaction, view, state, as_of, when, stale):
    snapshot = (view or {}).get("snapshot")
    if stale or reaction is None or reaction["status"] != "not_yet_closed" or snapshot is None:
        return False
    if (
        snapshot["snapshot_id"] != reaction["snapshot_id"]
        or snapshot["analysis"]["input_hash"] != reaction["input_hash"]
    ):
        return False
    event = at(when)
    if (
        event is None
        or event > as_of
        or at(reaction["source_available_at"]) > as_of
        or at(reaction["source_published_at"]) > as_of
    ):
        return False
    duration = timedelta(hours=4)
    return as_of < EPOCH + ((event - EPOCH) // duration + 1) * duration


def _event(event, state, as_of, stale):
    release = event["release"]
    definitions = [
        (f"us_{core}{release}_{change}", label)
        for core, change, label in (
            ("", "mom", "总体环比"),
            ("", "yoy", "总体同比"),
            ("core_", "mom", "核心环比"),
            ("core_", "yoy", "核心同比"),
        )
    ]
    head = event["actual_head"]
    if head and head["measures"] and head["event_time"] is None:
        return None
    actuals = {m["record"]["fact"]["metric"]: m["record"] for m in head["measures"]} if head else {}
    forecasts = {(f["forecast_id"], f["metric"]): f for f in event["forecasts"]}
    references = [
        identity
        for m in (head or {}).get("measures", ())
        for identity in (m["record"]["fact_id"], m["import_id"])
    ]
    rows, sources = [], []
    for metric, label in definitions:
        p = next(p for p in event["comparisons"] if p["metric"] == metric)
        record = actuals.get(metric)
        selected = forecasts.get((p["forecast_id"], metric))
        phrase = None
        if selected:
            references.append(selected["forecast_id"])
            if selected["source_attempt_id"]:
                references.append(selected["source_attempt_id"])
            snapshot = (
                utc(selected["source_snapshot_at"]) + " UTC"
                if selected["source_snapshot_at"]
                else selected["source_published_on"]
                or (
                    utc(selected["source_published_at"]) + " UTC"
                    if selected["source_published_at"]
                    else "—"
                )
            )
            sources.append(
                f"{PROVIDERS[selected['provider']]}，快照{snapshot}，"
                f"系统收录{utc(selected['known_at'])} UTC"
            )
        if p["status"] == "paired":
            phrase = label + (
                "符合所存预期"
                if p["classification"] == "in_line"
                else ("高于" if p["classification"] == "above" else "低于")
                + "所存预期"
                + number(abs(Fraction(p["difference_pp"])))
                + "个百分点"
            )
            difference = (
                "差"
                + ("+" if Fraction(p["difference_pp"]) > 0 else "")
                + number(p["difference_pp"])
                + "个百分点"
            )
        else:
            difference = PAIR_LABELS[p["status"]]
        actual = number(record["fact"]["values"]["actual"]) + "%" if record else "—"
        forecast = (
            number(selected["value"]) + "%" if selected and selected["value"] is not None else "—"
        )
        rows.append(
            dict(
                metric=metric,
                phrase=phrase,
                detail=f"{label}：公布{actual} / 预期{forecast} / {difference}",
                paired=p["status"] == "paired",
            )
        )
    directions, summaries, price_details = {}, [], []
    window = "unavailable"
    for period, key, label in (("4h", "fourHour", "4H"), ("1d", "daily", "日线")):
        reaction = next((r for r in event["reactions"] if r["series"]["timeframe"] == period), None)
        view = next(
            (
                v
                for v in state["data"]["prices"]
                if (
                    v["series"]["asset"],
                    v["series"]["product"],
                    v["series"]["timeframe"],
                )
                == (state["asset"], state["product"], period)
            ),
            None,
        )
        directions[key] = _price(reaction, view, state, as_of, event["scheduled_at"], stale)
        if period == "4h":
            window = (
                "observed"
                if directions[key] != "unknown"
                else "not_yet_closed"
                if _awaiting(reaction, view, state, as_of, event["scheduled_at"], stale)
                else "unavailable"
            )
        if directions[key] == "unknown":
            continue
        references.append(reaction["snapshot_id"])
        change = (
            "持平"
            if directions[key] == "flat"
            else ("上涨" if directions[key] == "up" else "下跌")
            + number(abs(Fraction(reaction["percent_change"])))
            + "%"
        )
        summaries.append(f"{state['asset']}公告前后{label}收盘{change}")
        before = (EPOCH + timedelta(milliseconds=reaction["before_close_ms"])).strftime(
            "%Y-%m-%d %H:%M"
        )
        after = (EPOCH + timedelta(milliseconds=reaction["after_close_ms"])).strftime(
            "%Y-%m-%d %H:%M"
        )
        gaps = (
            number(Fraction(reaction["before_event_gap_ms"], 60000)),
            number(Fraction(reaction["after_event_gap_ms"], 60000)),
        )
        price_details.append(
            f"{label}：{before}至{after} UTC，"
            f"{number(reaction['before_close'])}至{number(reaction['after_close'])} USDT；"
            f"端点距公告前{gaps[0]}分钟、后{gaps[1]}分钟"
        )
    facts = [r for r in (rows[2], rows[0]) if r["phrase"]] or [r for r in rows if r["paired"]][:2]
    label = (event["reference_month"] + " " if event["reference_month"] else "") + release.upper()
    when = f"（{utc(event['scheduled_at'])} UTC）" if event["scheduled_at"] else ""
    content = "；".join(r["phrase"] for r in facts) or "公布已记录，预期对照—"
    summary = (
        f"{label}{when}：{content}；{summaries[0] if summaries else '价格反应—'}。"
        if actuals
        else ""
    )
    details = f"{label}{when}：" + "；".join(r["detail"] for r in rows)
    if sources:
        details += "。预期来源：" + "；".join(dict.fromkeys(sources))
    if price_details:
        details += "。" + "；".join(price_details)
    return dict(
        release=release,
        referenceMonth=event["reference_month"],
        scheduledAt=event["scheduled_at"],
        classification=event["classification"],
        availability="last_known"
        if stale or head and head["status"] == "stale"
        else "observed"
        if actuals or forecasts
        else "unknown",
        actualMetrics=[m for m, _ in definitions if m in actuals],
        pairedMetrics=[r["metric"] for r in rows if r["paired"]],
        fourHour=directions["fourHour"],
        daily=directions["daily"],
        fourHourWindow=window,
        summary=summary,
        details=details + "。",
        references=list(dict.fromkeys(references)),
    )


def macro_reading(state, read):
    if read is None:
        return unknown()
    raw = read.model_dump(mode="json")
    cutoff, as_of = at(state["data"]["generated_at"]), read.current.as_of
    stale = bool(state.get("macroReleasesError")) or as_of != cutoff
    events = [
        result
        for e in raw["current"]["events"]
        if (result := _event(e, state, as_of, stale)) is not None
    ]
    observed = [e for e in events if e["availability"] != "unknown"]
    status = (
        "unknown"
        if not observed
        else "last_known"
        if stale or any(e["availability"] == "last_known" for e in observed)
        else "observed"
    )
    summary = ("上次宏观观察：" if stale else "") + " ".join(
        e["summary"] for e in events if e["summary"]
    )
    return ResearchMacroReleaseReading(
        status=status,
        changeKind=raw["change_kind"],
        events=events,
        summary=summary if status != "unknown" and summary else "",
        details=" ".join(e["details"] for e in observed),
        references=list(dict.fromkeys(identity for e in events for identity in e["references"])),
    )


def context_text(state, context):
    """Match the reader's compact policy/schedule text; old source inputs stay raw."""
    cutoff = at(state["data"]["generated_at"])
    policy_summary = ""
    summaries, details, references = (
        [context.summary],
        [context.details],
        list(context.references),
    )
    view = state.get("macroContext")
    if view:
        source = next((s for s in view["sources"] if s["source"] == "fed_policy"), None)
        if source and source.get("publication_attempt_id") and source["facts"]:
            record = source["facts"][0]
            fact = record["fact"]
            clocks = [
                at(value)
                for value in (
                    view["as_of"],
                    source["published_at"],
                    record["recorded_at"],
                    fact["event_time"],
                    fact["available_at"],
                )
            ]
            if all(value is not None and value <= cutoff for value in clocks):
                current = (
                    not state.get("macroContextError")
                    and at(view["as_of"]) == cutoff
                    and source["status"] == "ready"
                )
                text = (
                    ("" if current else "上次政策文档：")
                    + f"{utc(fact['event_time'])} UTC联邦基金目标区间为"
                    + f"{number(fact['values']['lower'])}%至{number(fact['values']['upper'])}%。"
                )
                details.append(text)
                references.extend((record["fact_id"], source["publication_attempt_id"]))
                if current and cutoff - at(fact["event_time"]) <= timedelta(hours=48):
                    summaries.append(text)
                    policy_summary = text
    calendar = state.get("calendar")
    if calendar and calendar["status"] == "schedule_only" and at(calendar["as_of"]) <= cutoff:
        labels = {
            "us_cpi": "美国CPI",
            "us_ppi": "美国PPI",
            "us_nfp": "美国非农",
            "fomc": "FOMC",
        }
        events = [
            e
            for e in calendar["events"]
            if at(e["available_at"]) <= cutoff
            and (
                at(e["scheduled_at"]) >= cutoff
                if e["time_precision"] == "minute"
                else at(e["local_day_end"]) > cutoff
            )
        ]
        events.sort(key=lambda e: at(e["scheduled_at"] or e["local_day_start"]))
        if events:
            event = events[0]
            current = not state.get("calendarError") and at(calendar["as_of"]) == cutoff
            label = (
                "今日已列事件"
                if event["time_precision"] == "date" and at(event["local_day_start"]) <= cutoff
                else "下一已列事件"
            )
            when = (
                utc(event["scheduled_at"]) + " UTC"
                if event["time_precision"] == "minute"
                else event["local_date"] + "（纽约日期）"
            )
            text = f"{label if current else '上次排期'}：{labels[event['event_key']]}，{when}。"
            details.append(text)
            references.append(calendar["calendar_id"])
            summaries.append(text)
    return dict(
        summary=" ".join(text for text in summaries if text) or "—",
        releaseSummary=context.summary,
        policySummary=policy_summary,
        details=" ".join(text for text in details if text),
        references=list(dict.fromkeys(references)),
    )
