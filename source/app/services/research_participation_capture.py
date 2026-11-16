"""Independent v26 source reconstruction, dependency roots and Chinese interpretation."""

from datetime import datetime

from app.schemas.research_participation_comparison import ParticipationComparisonContext
from app.schemas.research_participation_reading import ResearchParticipationReading
from app.services.research_capture_pool import capture_inputs
from app.services.research_compression_capture import utc
from app.services.research_divergence_capture import number, period
from app.services.research_participation_comparison_reader import (
    ResearchParticipationComparisonService,
)

KINDS = {
    "regular_bullish": "常规底背离",
    "regular_bearish": "常规顶背离",
    "hidden_bullish": "隐性底背离",
    "hidden_bearish": "隐性顶背离",
    "none": "未形成严格背离",
}
LABELS = {"obv": "OBV", "spot_cvd": "现货CVD", "swap_cvd": "合约CVD"}
NOTE = (
    "量能比较使用原始区间增量，不相减已舍入累计值；价格与成交证据不重复计票。"
    "归档发布不是最早首知，也不是过去已发出的交易信号；"
    "严格背离不表示统计显著性或未来收益。"
)


def _view(state, timeframe):
    return next(
        (
            view.get("snapshot")
            for view in state["data"]["prices"]
            if view["series"]["asset"] == state["asset"]
            and view["series"]["product"] == state["product"]
            and view["series"]["timeframe"] == timeframe
        ),
        None,
    )


def _inputs(state):
    if type(state.get("participationError")) is not bool or "participation" not in state:
        raise ValueError("participation_capture_flags_invalid")
    value = (
        ParticipationComparisonContext.model_validate(state["participation"])
        if state["participation"] is not None
        else None
    )
    cutoff = datetime.fromisoformat(state["data"]["generated_at"].replace("Z", "+00:00"))
    if value:
        if (
            value.asset != state["asset"]
            or value.product != state["product"]
            or value.as_of > cutoff
        ):
            raise ValueError("participation_capture_scope_or_clock_invalid")
        for frame, timeframe in ((value.four_hour, "4h"), (value.daily, "1d")):
            if frame is None:
                continue
            root = _view(state, timeframe)
            if (
                root is None
                or frame.snapshot_id != root["snapshot_id"]
                or frame.input_hash != root["analysis"]["input_hash"]
                or frame.history_document != root["history_document"]
                or frame.limit != 12
                or frame.expiry_bars != 12
            ):
                raise ValueError("participation_capture_price_or_parameter_invalid")
    return value, cutoff


def _references(context):
    if context is None:
        return []
    values = [context.four_hour.snapshot_id]
    if context.daily:
        values.append(context.daily.snapshot_id)
    for kind in ("spot", "swap", "oi"):
        source = getattr(context, kind).source
        values.extend(
            value
            for value in (source.attempt_id, source.latest_attempt_id, source.close_witness_fact_id)
            if value is not None
        )
    return list(dict.fromkeys(values))


def participation_dependencies(request):
    result = dict(participation_attempt_ids=(), participation_witness_fact_ids=())
    if request.output.get("version") != "research-reading-v26":
        return result
    context, _ = _inputs(capture_inputs(request))
    if context:
        sources = [getattr(context, kind).source for kind in ("spot", "swap", "oi")]
        result["participation_attempt_ids"] = tuple(
            sorted(
                {
                    identity
                    for source in sources
                    for identity in (source.attempt_id, source.latest_attempt_id)
                    if identity is not None
                }
            )
        )
        result["participation_witness_fact_ids"] = tuple(
            sorted(
                {
                    source.close_witness_fact_id
                    for source in sources
                    if source.close_witness_fact_id is not None
                }
            )
        )
    return result


def _signed(value):
    return ("+" if value > 0 else "") + number(value)


def _metric(metric):
    label = LABELS[metric.name]
    if metric.status == "not_native_timeframe":
        return f"{label}：未作日线替代。"
    coverage = f"{metric.actual_buckets}/{metric.required_buckets}根"
    if metric.status == "coverage_missing":
        return f"{label}：覆盖{coverage}，不跨缺口比较。"
    if metric.status == "unsupported_precision":
        return f"{label}：精度不支持，本项不可比较。"
    scope = "跨市场旁证" if metric.relation_to_price == "cross_market_context" else "同市场"
    unit = "张" if metric.unit == "contracts" else metric.unit
    amount = (
        f"{_signed(metric.raw_change)} {unit}"
        if metric.name == "obv"
        else f"{_signed(metric.raw_change)} USD（供应方金额口径）"
    )
    return f"{label}：锚点间变化{amount}；{KINDS[metric.kind]}；{scope}。"


def _oi(value):
    if value.status == "not_native_timeframe":
        return "数量OI：未作日线替代。"
    coverage = f"{value.actual_buckets}/{value.required_buckets}根"
    if value.status == "coverage_missing":
        return f"数量OI：端点缺失，覆盖{coverage}。"
    if value.status == "unsupported_precision":
        return "数量OI：精度不支持，本项不可比较。"
    percent = (
        "基数0，百分比—" if value.percent_change is None else f"{_signed(value.percent_change)}%"
    )
    return (
        f"数量OI：{number(value.first_quantity)}至{number(value.second_quantity)} {value.unit}，"
        f"变化{_signed(value.change)} {value.unit}（{percent}）；中间覆盖{coverage}，"
        "仅比较端点存量，不据此判断多空。"
    )


def _pair(pair, timeframe):
    label = "低点" if pair.first.role == "support" else "高点"
    boundary = "中间高点" if pair.first.role == "support" else "中间低点"
    if pair.lifecycle == "candidate":
        lifecycle = f"价格摆动候选，还需{pair.pending_right_bars}根右侧完整K线。"
    elif pair.lifecycle == "watching":
        lifecycle = f"价格摆动已确认，仍待收盘越过{boundary}{number(pair.neckline.price)}。"
    elif pair.lifecycle == "price_confirmed":
        lifecycle = (
            f"归档价格于{utc(pair.confirmation_close_ms)}收盘越过"
            f"{boundary}{number(pair.neckline.price)}。"
        )
    elif pair.lifecycle == "invalidated":
        lifecycle = (
            f"归档价格于{utc(pair.invalidation_close_ms)}收盘越过"
            f"第二{label}{number(pair.second.price)}，该观察已失效。"
        )
    else:
        lifecycle = f"价格观察期限于{utc(pair.expiry_close_ms)}结束；到期不等于交易亏损。"
    clocks = [
        metric.knowledge_floor_at
        for metric in pair.metrics
        if metric.knowledge_floor_at is not None
    ]
    if pair.quantity_oi.knowledge_floor_at:
        clocks.append(pair.quantity_oi.knowledge_floor_at)
    return dict(
        pairId=pair.pair_id,
        label=f"{period(timeframe)}{label}配对",
        anchorText=(
            f"{period(timeframe)}{label}锚点K线：{utc(pair.first.open_ms)} "
            f"{number(pair.first.price)}，至{utc(pair.second.open_ms)} "
            f"{number(pair.second.price)}。"
        ),
        lifecycleText=lifecycle,
        obvText=_metric(pair.metrics[0]),
        spotText=_metric(pair.metrics[1]),
        swapText=_metric(pair.metrics[2]),
        oiText=_oi(pair.quantity_oi),
        clockText=f"指标按锚点K线收盘采样；所选比较资料不早于{utc(max(clocks))}。"
        if clocks
        else "指标按锚点K线收盘采样；比较资料时钟未齐备。",
    )


def _blank(timeframe, error):
    message = "读取失败，暂不可比较" if error else "来源未绑定，暂不可比较"
    return dict(
        status="unknown",
        snapshotId=None,
        focus=f"{period(timeframe)}量能配对：{message}。",
        pairs=[],
        noteText="",
        references=[],
    )


def _period(context, timeframe, state, references, cutoff):
    frame = context.four_hour if timeframe == "4h" else context.daily
    if frame is None:
        return _blank(timeframe, state["participationError"])
    last = state["participationError"] or context.as_of < cutoff
    selected = [
        next((pair for pair in reversed(frame.pairs) if pair.first.role == role), None)
        for role in ("support", "resistance")
    ]
    selected = sorted(
        (pair for pair in selected if pair is not None), key=lambda pair: pair.second.open_ms
    )
    pairs = [_pair(pair, timeframe) for pair in selected]
    reason = {
        "history_gapped": "价格历史不连续",
        "unsupported_profile": "价格口径不支持",
        "unsupported_precision": "价格精度不支持",
    }.get(frame.status)
    if reason:
        detail = reason + "，不作判别"
    elif not selected:
        detail = "未形成合格价格配对"
    else:
        short = []
        for metric in selected[-1].metrics:
            if timeframe != "4h" and metric.name != "obv":
                continue
            status = (
                KINDS[metric.kind]
                if metric.status == "observed"
                else "覆盖不足"
                if metric.status == "coverage_missing"
                else "不可算"
                if metric.status == "unsupported_precision"
                else "未替代"
            )
            short.append(LABELS[metric.name] + status)
        detail = "；".join(short) + "（归档比较）"
    return dict(
        status="last_known" if last else "observed",
        snapshotId=frame.snapshot_id,
        pairs=pairs,
        focus=f"{'上次核验 · ' if last else ''}{period(timeframe)}量能配对：{detail}。",
        noteText=f"已核验{frame.checked_pairs}个合格价格配对，保留最近{len(frame.pairs)}个，展示最近高、低点各一对；无背离也保留。",
        references=references,
    )


def participation_reading(state):
    context, cutoff = _inputs(state)
    references = _references(context)
    four = (
        _period(context, "4h", state, references, cutoff)
        if context
        else _blank("4h", state["participationError"])
    )
    daily = (
        _period(context, "1d", state, references, cutoff)
        if context
        else _blank("1d", state["participationError"])
    )
    rows = []
    if context:
        for kind, label in (("spot", "现货CVD"), ("swap", "合约CVD"), ("oi", "数量OI")):
            source = getattr(context, kind).source
            if source.availability not in {"ready", "stale"}:
                message = (
                    "尚未观察到来源" if source.availability == "not_observed" else "来源暂不可用"
                )
                rows.append(f"{label}：{message}。")
            else:
                basis = (
                    "请求范围已绑定"
                    if source.scope_basis == "archived_request_verified"
                    else "仅发布方范围声明"
                )
                rows.append(
                    f"{label}：{basis}；核验{utc(source.checked_at)}；归档发布{utc(source.published_at)}"
                    f"{'；过期或回退归档' if source.availability == 'stale' else ''}"
                    f"{'；最新读取采用有效旧档' if source.read_fallback else ''}。"
                )
    sources = "".join(rows) if context else "主动成交与数量OI的来源、覆盖和时钟尚未绑定。"
    texts = []
    for reading in (four, daily):
        texts.append(reading["focus"])
        for pair in reading["pairs"]:
            texts.extend(
                pair[key]
                for key in (
                    "anchorText",
                    "lifecycleText",
                    "obvText",
                    "spotText",
                    "swapText",
                    "oiText",
                    "clockText",
                )
            )
    return ResearchParticipationReading(
        fourHour=four,
        daily=daily,
        sourceText=sources,
        noteText=NOTE,
        summary="".join([*texts, sources, NOTE]),
        focus=(daily if state["timeframe"] == "1d" else four)["focus"],
        references=references,
    )


async def verify_participation(publications, request, now):
    state = capture_inputs(request)
    context, _ = _inputs(state)
    if context:
        day = _view(state, "1d")
        canonical = await ResearchParticipationComparisonService(
            publications, clock=lambda: now
        ).read(
            asset=state["asset"],
            product=state["product"],
            as_of=context.as_of,
            four_hour_snapshot_id=context.four_hour.snapshot_id,
            day_snapshot_id=day["snapshot_id"] if day else None,
            limit=12,
            expiry_bars=12,
        )
        if canonical != context:
            raise ValueError("participation_capture_inputs_changed")
    return participation_reading(state)
