"""Rebuild both archive-bound changes and their exact v24 human interpretation."""

from datetime import datetime

from app.schemas.research_divergence import ResearchDivergenceContext
from app.schemas.research_divergence_evolution import (
    ResearchDivergenceEvolution,
    ResearchDivergenceEvolutionAttachment,
)
from app.schemas.research_divergence_evolution_reading import (
    DivergenceEvolutionPeriodReading,
    ResearchDivergenceEvolutionReading,
)
from app.services.research_capture_pool import capture_inputs
from app.services.research_divergence_capture import number, period, utc
from app.services.research_divergence_evolution import ResearchDivergenceEvolutionService


def evolution_projection(state):
    raw = state.get("divergenceEvolution")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("divergence_evolution_shape_invalid")
    if raw.get("schema_version") == "research-divergence-evolution-attachment-v1":
        attachment = ResearchDivergenceEvolutionAttachment.model_validate(raw)
        raw = {
            **attachment.model_dump(mode="python"),
            "schema_version": "research-divergence-evolution-v1",
            "current": _bound_current(state, attachment.as_of),
        }
    # Always apply the complete cross-root/clock validators, including when
    # current came from its separately verified capture field.
    return ResearchDivergenceEvolution.model_validate(raw)


def _bound_current(state, as_of):
    """A fresh v1 read may coexist with an older same-root supplement.

    Only the outer knowledge cutoff may differ. Native frames, events, roots,
    source clocks and status must still match; the old cutoff is independently
    rebuilt against the archive before capture can append anything.
    """
    current = ResearchDivergenceContext.model_validate(
        (state.get("divergences") or {}).get("current")
    )
    return current.model_copy(update={"as_of": as_of})


def evolution_dependencies(request):
    result = {"divergence_snapshot_ids": (), "divergence_attempt_ids": ()}
    if request.output.get("version") not in {
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }:
        return result
    state = capture_inputs(request)
    value = state.get("divergenceEvolution")
    if value is not None:
        read = evolution_projection(state)
        result.update(
            divergence_snapshot_ids=tuple(sorted(read.dependency_snapshot_ids)),
            divergence_attempt_ids=tuple(sorted(read.dependency_attempt_ids)),
        )
    return result


def _weekly(weekly, event_id, tf):
    if not event_id:
        return dict(weeklyStatus="not_compared", weeklyContacts=(), weeklySummary="")
    observation = (
        next((o for o in weekly.observations if o.event_id == event_id), None) if weekly else None
    )
    status = observation.status if observation else weekly.status if weekly else "not_compared"
    unavailable = {
        "not_requested": "未绑定日线来源",
        "not_known": "日线来源当时不可知",
        "unreadable": "日线档案不可读",
        "source_after_price": "日线截止晚于本周期",
        "insufficient_history": "完整周历史不足",
        "history_gapped": "周线前缀存在缺口",
        "source_lag": "最近完整周缺失",
        "unsupported_precision": "价格精度不支持",
        "not_compared": "没有可比较的触位投影",
    }
    if status != "projected" or observation is None:
        return dict(
            weeklyStatus=status,
            weeklyContacts=(),
            weeklySummary=f"{period(tf)}形成位置：周线{unavailable.get(status, '投影缺失')}。",
        )
    contacts = tuple(
        "周线"
        + c.label.replace("Fib retracement ", "Fib回撤").replace("Fib extension ", "Fib拓展")
        + " "
        + number(c.lower)
        + ("" if c.lower == c.upper else "至" + number(c.upper))
        + "（触碰根收盘在"
        + {"below": "下方", "inside": "其内", "above": "上方"}[c.close_position]
        + "）"
        for c in observation.contacts
    )
    missing = (
        "；EMA" + "/".join(map(str, observation.missing_ema_periods)) + "完整周不足"
        if observation.missing_ema_periods
        else ""
    )
    fib = (
        "当时已确认"
        if observation.fibonacci_status == "ready"
        else "当时结构不足"
        if observation.fibonacci_status == "insufficient_structure"
        else "当时不可用"
    )
    return dict(
        weeklyStatus=status,
        weeklyContacts=contacts,
        weeklySummary=f"{period(tf)}形成位置："
        + ("、".join(contacts) if contacts else "未与可计算周线参考相交")
        + "。按日线档案保留前缀回算，非当时已观察记录；"
        + f"仅用触碰前已闭合{observation.closed_weeks}周，截至"
        + utc(observation.basis_close_ms)
        + missing
        + f"；Fib {fib}。",
    )


def _changes(change, tf):
    if change is None:
        return dict(changeKind="not_compared", changeSummary="", notice="")
    if change.kind != "compared":
        text = f"{period(tf)}背离对照：{change.summary}"
        return dict(
            changeKind=change.kind,
            changeSummary=text,
            notice=text
            if change.kind in {"input_revised", "method_changed", "basis_changed"}
            else "",
        )
    items = sorted(
        (c for c in change.changes if c.kind not in {"continued", "observation_updated"}),
        key=lambda c: (
            0 if c.market_event else 1 if c.kind == "expired" else 2,
            -c.second_open_ms,
            c.event_id,
        ),
    )[:4]
    rows = [
        ("低点" if c.role == "support" else "高点")
        + f"配对（{utc(c.second_open_ms)}）：{c.summary}"
        + (
            f"；沿用前序验证位{number(c.validation)}、失效位{number(c.invalidation)}"
            if c.price_basis == "previous_frozen_pair"
            else ""
        )
        + ("；当前有限检测窗口已不含该配对" if not c.current_projection_contains_pair else "")
        + ("；当前重估几何另有修订" if c.geometry_revised else "")
        + (
            "；周线参考输入或覆盖变化"
            if c.weekly_change in {"revised", "basis_changed", "coverage_changed"}
            else ""
        )
        for c in items
    ]
    basis = (
        "窗口起点变化，动量重算不作同口径强弱对比；价格仍沿用前序冻结配对。"
        if change.basis_changed
        else ""
    )
    text = f"{period(tf)}背离对照：{basis}" + (
        "。".join(rows) + "。" if rows else "没有新的价格生命周期变化。"
    )
    # Keep every comparison in the folded reason; the page-head notice selects
    # a price/lifecycle event before a newly detected pair from the same close.
    important = next((i for i, c in enumerate(items) if c.market_event), None)
    if important is None:
        important = next((i for i, c in enumerate(items) if c.kind == "expired"), 0)
    notice = (
        f"{period(tf)}背离对照："
        + (rows[important] + "。" if rows else "")
        + ("动量计算起点变化；价格仍按前序冻结边界核验。" if basis else "")
        if rows or basis
        else ""
    )
    return dict(changeKind=change.kind, changeSummary=text, notice=notice)


def _focus(row, tf):
    if not row.weeklySummary or row.weeklyStatus != "projected":
        return row.weeklySummary
    contacts = [c.split("（", 1)[0] for c in row.weeklyContacts[:3]]
    return (
        ("上次证据 · " if row.status == "last_known" else "")
        + period(tf)
        + "周线触位（档案回算）："
        + (
            "、".join(contacts) + ("等" if len(row.weeklyContacts) > 3 else "")
            if contacts
            else "未与可计算周线参考相交"
        )
        + "。"
    )


def evolution_reading(state, divergence):
    result = ResearchDivergenceEvolutionReading(
        fourHour=DivergenceEvolutionPeriodReading(), daily=DivergenceEvolutionPeriodReading()
    )
    raw = state.get("divergenceEvolution")
    if raw is None:
        return result
    read = evolution_projection(state)
    if read.current != _bound_current(state, read.as_of):
        return result
    cutoff = datetime.fromisoformat(state["data"]["generated_at"].replace("Z", "+00:00"))
    rows = {}
    for tf, key, weekly, change in (
        ("4h", "fourHour", read.weekly_four_hour, read.four_hour),
        ("1d", "daily", read.weekly_daily, read.daily),
    ):
        base = divergence[key]
        if base["status"] == "unknown":
            continue
        old = (
            base["status"] == "last_known"
            or state.get("divergenceEvolutionError")
            or read.as_of != cutoff
        )
        values = dict(
            status="last_known" if old else "observed",
            eventId=base["eventId"],
            **_weekly(weekly, base["eventId"], tf),
            **_changes(change, tf),
        )
        if old:
            for name in ("weeklySummary", "changeSummary", "notice"):
                if values[name]:
                    values[name] = "上次证据 · " + values[name]
        rows[key] = DivergenceEvolutionPeriodReading(**values)
    result = result.model_copy(update=rows)
    return result.model_copy(
        update=dict(
            references=tuple(dict.fromkeys(read.dependency_snapshot_ids)),
            summary=" ".join(
                text
                for row in (result.fourHour, result.daily)
                for text in (row.weeklySummary, row.changeSummary)
                if text
            ),
            focus=_focus(
                result.daily if state["timeframe"] == "1d" else result.fourHour,
                state["timeframe"],
            ),
            notice=" ".join(row.notice for row in (result.fourHour, result.daily) if row.notice),
        )
    )


async def verify_divergence_evolution(publications, state, divergence, cutoff, now):
    if type(state.get("divergenceEvolutionError", False)) is not bool:
        raise ValueError("divergence_evolution_error_flag_invalid")
    raw = state.get("divergenceEvolution")
    if raw is not None:
        read = evolution_projection(state)
        current = _bound_current(state, read.as_of)
        if (
            read.asset != state["asset"]
            or read.product != state["product"]
            or read.as_of > cutoff
            or read.current != current
        ):
            raise ValueError("divergence_evolution_scope_or_clock_invalid")
        actual = await ResearchDivergenceEvolutionService(publications, clock=lambda: now).read(
            asset=state["asset"],
            product=state["product"],
            as_of=read.as_of,
            four_hour_snapshot_id=read.current.four_hour.snapshot_id,
            day_snapshot_id=read.current.day_snapshot_id,
        )
        if actual != read:
            raise ValueError("divergence_evolution_projection_changed")
    return evolution_reading(state, divergence)
