"""Independent typed input, provenance and exact Chinese reconstruction for v25."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.schemas.research_compression import ResearchCompressionContext
from app.schemas.research_compression_episode import CompressionEpisodeEvolution
from app.schemas.research_compression_reading import (
    CompressionPeriodReading,
    ResearchCompressionReading,
)
from app.services.research_capture_pool import capture_inputs
from app.services.research_compression_episode_reader import CompressionEpisodeService
from app.services.research_compression_reader import ResearchCompressionService
from app.services.research_divergence_capture import number, period


def utc(value):
    if isinstance(value, int):
        value = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=value)
    elif isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def percent(value):
    if value is None:
        return "—"
    value = Decimal(value)
    sign, digits, exponent = value.as_tuple()
    return number(Decimal((sign, digits, exponent + 2))) + "%"


def _percentile(feature):
    return percent(feature.reference.midrank).removesuffix("%")


def _rank(feature):
    r = feature.reference
    if r.status == "ready":
        return f"历史P{_percentile(feature)}（{r.actual}/{r.expected}窗）"
    if r.midrank is not None:
        return f"参照不足，暂存P{_percentile(feature)}（{r.actual}/{r.expected}窗）"
    return f"参照—（{r.actual}/{r.expected}窗）"


def _short_rank(feature):
    r = feature.reference
    return f"P{_percentile(feature)}" if r.status == "ready" else f"参照{r.actual}/{r.expected}"


def _low(feature):
    return feature.reference.status == "ready" and feature.reference.midrank <= Decimal("0.2")


def _unit(value):
    return "张" if value == "contracts" else value


def _view(state, tf):
    return next(
        (
            v
            for v in state["data"]["prices"]
            if (v["series"]["asset"], v["series"]["product"], v["series"]["timeframe"])
            == (state["asset"], state["product"], tf)
        ),
        None,
    )


def _inputs(state):
    read = (
        ResearchCompressionContext.model_validate(state["compression"])
        if state.get("compression") is not None
        else None
    )
    raw = state.get("compressionEpisodes", {})
    errors = state.get("compressionEpisodeErrors", {})
    if (
        type(state.get("compressionError")) is not bool
        or not isinstance(raw, dict)
        or set(raw) != {"fourHour", "daily"}
        or not isinstance(errors, dict)
        or set(errors) != {"fourHour", "daily"}
        or any(type(v) is not bool for v in errors.values())
    ):
        raise ValueError("compression_capture_flags_or_shape_invalid")
    episodes = {
        k: CompressionEpisodeEvolution.model_validate(v) if v is not None else None
        for k, v in raw.items()
    }
    cutoff = datetime.fromisoformat(state["data"]["generated_at"].replace("Z", "+00:00"))
    if read:
        four = _view(state, "4h")["snapshot"]
        day = _view(state, "1d")["snapshot"]
        if (
            read.asset != state["asset"]
            or read.product != state["product"]
            or read.as_of > cutoff
            or four is None
            or read.four_hour.snapshot_id != four["snapshot_id"]
            or read.day_snapshot_id != (day["snapshot_id"] if day else None)
        ):
            raise ValueError("compression_capture_root_or_clock_invalid")
    for tf, key in (("4h", "fourHour"), ("1d", "daily")):
        value = episodes[key]
        if value:
            current = _view(state, tf)["snapshot"]
            if (
                value.as_of > cutoff
                or current is None
                or value.current_snapshot_id != current["snapshot_id"]
                or (
                    value.episode.request.asset,
                    value.episode.request.product,
                    value.episode.request.timeframe,
                )
                != (state["asset"], state["product"], tf)
            ):
                raise ValueError("compression_capture_episode_scope_or_clock_invalid")
    return read, episodes, cutoff


def compression_dependencies(request):
    result = dict(compression_snapshot_ids=(), compression_episode_ids=())
    if request.output.get("version") not in {"research-reading-v25", "research-reading-v26"}:
        return result
    read, episodes, _ = _inputs(capture_inputs(request))
    prices, identities = set(), set()
    if read:
        prices.add(read.four_hour.snapshot_id)
        if read.daily:
            prices.add(read.daily.snapshot_id)
    for value in episodes.values():
        if value:
            prices.update((value.current_snapshot_id, value.episode.request.snapshot_id))
            identities.add(value.episode.episode_id)
    return dict(
        compression_snapshot_ids=tuple(sorted(prices)),
        compression_episode_ids=tuple(sorted(identities)),
    )


def _blank(tf, error=False):
    p = period(tf)
    return dict(
        status="unknown",
        snapshotId=None,
        regime="unknown",
        widthText=f"{p}压缩观测：来源未绑定，不能判别。",
        volatilityText="",
        volumeText="",
        durationText="",
        episodeStatus="unknown" if error else "none",
        episodeId=None,
        episodeText=f"{p}箱体：{'观察暂不可读' if error else '未绑定已记录观察'}。",
        focus=f"{p}压缩观测—（来源未绑定）",
        references=[],
    )


def _volume(frame, tf):
    rows = []
    for v in frame.volume_baselines:
        actual = f"{v.actual_blocks}/{v.expected_blocks}个{frame.window_days}日块"
        baseline = (
            f"基线—（{actual}）"
            if v.median_total is None
            else f"中位数{number(v.median_total)} {_unit(v.unit)}（{actual}）"
        )
        ratio = (
            ("基线0，比例—" if v.median_total == 0 else "比例—")
            if v.ratio is None
            else f"{number(v.ratio)}倍"
        )
        rows.append(
            f"{'原始量' if v.name == 'volume' else '成交额'} "
            f"{number(v.current_total)} {_unit(v.unit)}，{baseline}，{ratio}"
        )
    return period(tf) + "等窗成交：" + "；".join(rows) + "；基线锚定当前窗口开始前，单位不合并。"


def _runs(frame, tf):
    labels = dict(
        range_width="区间", rv="RV", mean_relative_tr="TR", natr14="NATR14", bbw20="BBW20"
    )
    rows = []
    for feature in frame.features:
        run = feature.low_run
        if run is None:
            continue
        text = (
            "参照—"
            if run.status != "ready"
            else (
                ("至少" if run.left_censored else "")
                + str(run.bars)
                + "根"
                + ("（前段不可判）" if run.left_censored else "")
                if run.bars
                else "当前不在P20"
            )
        )
        rows.append(labels[feature.name] + " " + text)
    return (
        f"{period(tf)}完整参照P20连续根数：{'、'.join(rows)}。收盘{utc(frame.end_close_ms)}；"
        f"首次可知{utc(frame.source_available_at)}；核验{utc(frame.as_of)}。"
    )


def _episode_text(value, tf):
    e = value.episode
    states = dict(
        inside="箱内",
        outside_candidate="外侧收盘候选",
        outside_confirmed=f"满足{e.request.terms.confirmation_closes}根外侧收盘条件",
    )
    if value.status == "awaiting_prices":
        action = "等待记录后的完整价格，未回填旧信号。"
    elif value.status == "input_revised":
        action = "重叠OHLCV已修订，价格事件—。"
    elif value.status == "coverage_missing":
        action = "形成或监测区间缺行情，价格事件—。"
    else:
        action = (
            f"档案回放截至{utc(value.observed_through_close_ms)}，"
            f"最近{states.get(value.observed_state, '状态—')}。"
        )
        if value.status == "partial_coverage":
            action += "其后已闭合行情缺失。"
    if value.observations:

        def count(mark):
            return sum(mark in row.markers for row in value.observations)

        action += (
            f"已覆盖段内：外侧收盘起点{count('closed_breakout')}次、"
            f"回箱{count('returned_to_box')}次、反向外侧{count('opposite_close')}次、"
            f"触边外侧{count('retest_held')}次。"
        )
    ending = "观察期限已到。" if value.time_status == "expired" else "所存核验截止下期限尚未结束。"
    return (
        f"{period(tf)}固定箱体{number(e.lower)}至{number(e.upper)} USDT；"
        f"形成价格截止{utc(e.formation.end_close_ms)}，记录{utc(e.recorded_at)}；"
        f"监测从{utc(e.activation_open_ms)}，期限{utc(e.expiry_close_ms)}。{action}{ending}"
    )


def compression_reading(state):
    read, episodes, cutoff = _inputs(state)
    rows = {}
    for tf, key, frame in (
        ("4h", "fourHour", read.four_hour if read else None),
        ("1d", "daily", read.daily if read else None),
    ):
        r = _blank(tf, state["compressionEpisodeErrors"][key])
        view = _view(state, tf)
        if frame:
            features = {f.name: f for f in frame.features}
            w, rv, tr = (features[n] for n in ("range_width", "rv", "mean_relative_tr"))
            old = state["compressionError"] or read.as_of != cutoff or view["status"] != "ready"
            regime = (
                "unknown"
                if w.reference.status != "ready"
                else "low_range_and_volatility"
                if _low(w) and _low(rv) and _low(tr)
                else "low_range_tr_not_low"
                if _low(w) and tr.reference.status == "ready" and not _low(tr)
                else "low_range_only"
                if _low(w)
                else "other"
            )
            label = dict(
                unknown="历史参照不足",
                low_range_and_volatility="区间与波动均处历史低位",
                low_range_tr_not_low="区间收窄，柱内波动未同步处于低分位",
                low_range_only="区间处于低分位，其他波动证据未一致",
                other="区间未处于完整参照P20",
            )[regime]
            baseline = frame.volume_baselines[0]
            r.update(
                status="last_known" if old else "observed",
                snapshotId=frame.snapshot_id,
                regime=regime,
                widthText=(
                    f"{period(tf)}{frame.window_days}日区间{number(frame.low)}至"
                    f"{number(frame.high)} USDT，宽度{percent(w.value)}，{_rank(w)}；{label}。"
                ),
                volatilityText=(
                    f"{period(tf)}同窗年化RV {percent(rv.value)}（{_rank(rv)}），"
                    f"相对TR {percent(tr.value)}（{_rank(tr)}）；"
                    f"原生NATR14 {percent(features['natr14'].value)}、"
                    f"BBW20 {percent(features['bbw20'].value)}（分别14/20根），"
                    f"收盘路径效率{percent(features['path_efficiency'].value)}；"
                    f"NATR计算前缀{frame.natr_seed_bars}根。"
                ),
                volumeText=_volume(frame, tf),
                durationText=_runs(frame, tf),
                focus=(
                    f"{period(tf)}{frame.window_days}日区间{percent(w.value)}（{_short_rank(w)}）；"
                    f"RV {_short_rank(rv)} / TR {_short_rank(tr)}；等窗{_unit(baseline.unit)}"
                    f"成交{'—' if baseline.ratio is None else number(baseline.ratio) + '倍'}。"
                ),
            )
            r["references"].append(frame.snapshot_id)
            if old:
                for name in ("widthText", "volatilityText", "volumeText", "durationText", "focus"):
                    r[name] = "上次观测 · " + r[name]
        value = episodes[key]
        if value:
            old = (
                state["compressionEpisodeErrors"][key]
                or value.as_of != cutoff
                or view["status"] != "ready"
            )
            r.update(
                episodeStatus="last_known" if old else "observed",
                episodeId=value.episode.episode_id,
                episodeText=("上次观测 · " if old else "") + _episode_text(value, tf),
            )
            r["references"].extend(
                (
                    value.current_snapshot_id,
                    value.episode.request.snapshot_id,
                    value.episode.episode_id,
                )
            )
            if frame is None:
                r["snapshotId"] = value.current_snapshot_id
        r["references"] = tuple(dict.fromkeys(r["references"]))
        rows[key] = CompressionPeriodReading(**r)
    alignment = "同截止对照：来源—，未跨截止拼接。"
    if read and read.daily_status == "projected":
        a = {f.name: f for f in read.aligned_four_hour.features}
        d = {f.name: f for f in read.daily.features}
        alignment = (
            f"同截止{utc(read.daily.end_close_ms)}：4H/日线同{read.daily.window_days}日窗，"
            f"RV {percent(a['rv'].value)}/{percent(d['rv'].value)}，"
            f"TR {percent(a['mean_relative_tr'].value)}/{percent(d['mean_relative_tr'].value)}；"
            "最新4H仍按自身收盘单列。"
        )
    elif read:
        alignment = f"同截止对照：日线或对齐来源未完整（{read.daily_status}），未跨截止拼接。"
    if read and any(row.status == "last_known" for row in rows.values()):
        alignment = "上次观测 · " + alignment
    summary = " ".join(
        filter(
            None,
            [
                *(
                    getattr(rows[k], n)
                    for k in ("fourHour", "daily")
                    for n in (
                        "widthText",
                        "volatilityText",
                        "volumeText",
                        "durationText",
                        "episodeText",
                    )
                ),
                alignment,
                "分位与持续根数来自档案前缀回算，不是未来扩张概率；日线与4H同属价格family，不叠加方向票；柱内顺序与交易收益未知。",
            ],
        )
    )
    return ResearchCompressionReading(
        **rows,
        alignmentText=alignment,
        summary=summary,
        focus=rows["daily" if state["timeframe"] == "1d" else "fourHour"].focus,
        references=tuple(dict.fromkeys((*rows["fourHour"].references, *rows["daily"].references))),
    )


async def verify_compression(publications, state, cutoff, now, *, tenant_id=None):
    read, episodes, bound = _inputs(state)
    if bound != cutoff:
        raise ValueError("compression_capture_cutoff_invalid")
    if read:
        actual = await ResearchCompressionService(publications, clock=lambda: now).read(
            asset=state["asset"],
            product=state["product"],
            as_of=read.as_of,
            four_hour_snapshot_id=read.four_hour.snapshot_id,
            day_snapshot_id=read.day_snapshot_id,
            window_days=read.four_hour.window_days,
        )
        if actual != read:
            raise ValueError("compression_capture_projection_changed")
    for tf, key in (("4h", "fourHour"), ("1d", "daily")):
        value = episodes[key]
        if value:
            if tenant_id is None:
                raise ValueError("compression_capture_tenant_required")
            actual = await CompressionEpisodeService(publications, clock=lambda: now).evolve(
                value.episode.episode_id,
                tenant_id=tenant_id,
                as_of=value.as_of,
                current_snapshot_id=_view(state, tf)["snapshot"]["snapshot_id"],
            )
            if actual != value:
                raise ValueError("compression_capture_episode_changed")
    return compression_reading(state)
