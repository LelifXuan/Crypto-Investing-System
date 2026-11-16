"""W2-A2 / P02.2 测试：因果摆动 → 结构位桥接（G-A03）。

覆盖任务卡 W2-A2-p02.2-structure-bridge 的验收项：

- **只取已确认锚点**：候选尾端（``SwingLayer.candidate``）不得进入结构位集合；
- **确认时钟正确性**：``confirmed_at_index`` 来自摆动链路记录的确认事实
  （``SwingAnchor.confirmed_close_ms``），不是"现在"，且晚于可用窗口的确认被丢弃；
- **趋势判定**：单边（up/down）、混合、等高/等低、数据不足（unknown）分档明确，
  非趋势**不得**被写成"震荡"（区间是独立输出）；
- **角色配对**：支撑必须在阻力下方，错配报 ``mixed`` 且不交换角色；
- **区间识别**：上下沿 + 触点 + 时间范围，且只在可核验的现有候选上出现；
- **未来数据防护**：``as_of`` 之后形成的确认不进结果；1000 组"截断 + 追加"序列中，
  历史 ``as_of`` 的结果指纹必须一致（G-A03 的 1000 组未来追加用例）；
- 边界：同根高低极值（双极值）、缺口、重启恢复、未来扩展、确认延迟（含周线口径）。

断言原则：锚点价格/位置/确认根都**手工写死**为摆动链路的实测事实（不是从被测模块
反推），趋势与区间的期望值来自算法规格 §6 的逐字条件。
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256

import pytest

from app.schemas.research import ResearchCandle, ResearchHistory, ResearchSeries
from app.schemas.research_swing_checkpoint import SwingRestartState
from app.services.research_swing import CausalSwingEngine, build_swing_frame
from app.services.trading_workspace.setups import (
    Bar,
    LevelKind,
    SetupInputs,
    StructureContext,
    StructureLevel,
    StructureTrend,
    evaluate_setups,
)
from app.services.trading_workspace.structure_bridge import (
    BAR_TIME_BASES,
    BRIDGE_PARAMETERS,
    DEGREES,
    STRUCTURE_BRIDGE_VERSION,
    BridgeParameters,
    ConfirmedAnchorRecord,
    DropReason,
    StructureBridgeError,
    build_structure_bridge,
    build_structure_context,
    classify_trend,
    detect_ranges,
)

D = Decimal
START = datetime(2026, 1, 1, tzinfo=timezone.utc)
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
OPEN_MS = (START - EPOCH).days * 86_400_000


# ---------------------------------------------------------------------------
# fixture 构造（只生成历史，不参与判定）
# ---------------------------------------------------------------------------


def zigzag(knots, *, start="100", step=6, tail=4, leading=8):
    """折线路径：每个目标点用 ``step`` 根 K 线匀速走完，尾部横盘 ``tail`` 根。

    与 ``tests/test_research_swing.py`` 同一形态族（不是新算法，只是把已知能产生
    已确认锚点的路径写成函数），因此摆动链路给出的锚点位置是稳定的实测事实。
    """
    values = [D(start)] * leading
    for target in knots:
        origin = values[-1]
        delta = (D(target) - origin) / step
        values.extend(origin + delta * index for index in range(1, step + 1))
    values.extend([values[-1]] * tail)
    return values


UPTREND = zigzag([110, 101, 122, 112, 134, 123, 146, 134, 158])
DOWNTREND = zigzag([90, 99, 78, 88, 66, 77, 54, 66, 42])
EQUAL_BOX = zigzag([110, 100, 110, 100, 110, 100, 110, 100])


def series_of(timeframe="4h"):
    return ResearchSeries(asset="BTC", product="SPOT", timeframe=timeframe)


def candles_of(values, *, timeframe="4h", spread="1"):
    series = series_of(timeframe)
    duration = series.duration_ms
    offset = D(spread)
    return tuple(
        ResearchCandle(
            ts_open=OPEN_MS + index * duration,
            open=value,
            high=value + offset,
            low=value - offset,
            close=value,
            volume="1",
            quote_volume="100",
            closed=True,
        )
        for index, value in enumerate(values)
    )


def history_of(values, *, timeframe="4h", spread="1"):
    series = series_of(timeframe)
    candles = candles_of(values, timeframe=timeframe, spread=spread)
    return ResearchHistory(
        series=series,
        candles=candles,
        received_at=START + timedelta(milliseconds=(len(candles) + 2) * series.duration_ms),
        source_url="https://www.okx.com/api/v5/market/history-candles",
    )


def frame_of(history):
    return build_swing_frame(
        history, as_of=history.received_at, reconstructed_at=history.received_at
    )


def bars_of(history, *, basis="close"):
    """摆动帧 K 线 → ``setups.Bar``；``closed_at`` 默认是收盘时刻。"""
    duration = history.series.duration_ms
    return tuple(
        Bar(
            index=index,
            open=candle.open,
            high=candle.high,
            low=candle.low,
            close=candle.close,
            closed_at=EPOCH
            + timedelta(milliseconds=candle.ts_open + (duration if basis == "close" else 0)),
        )
        for index, candle in enumerate(history.candles)
    )


def as_of_of(bars, index):
    return bars[index].closed_at


def bridge_of(values, *, timeframe="4h", degree="local", spread="1", as_of_index=None):
    history = history_of(values, timeframe=timeframe, spread=spread)
    frame = frame_of(history)
    bars = bars_of(history)
    as_of = as_of_of(bars, len(bars) - 1 if as_of_index is None else as_of_index)
    return build_structure_bridge(frame, bars=bars, as_of=as_of, degree=degree)


def record_of(kind, price, bar_index, confirmed_at_index):
    """手工 ``ConfirmedAnchorRecord``（趋势/区间规则的单测输入；不经摆动链路）。"""
    level = StructureLevel.of(
        "support" if kind == "low" else "resistance",
        price,
        bar_index,
        confirmed_at_index,
        f"local:{kind}",
    )
    return ConfirmedAnchorRecord(
        anchor_id=f"swing-anchor:{sha256(f'{kind}:{price}:{bar_index}'.encode()).hexdigest()}",
        degree="local",
        kind=kind,
        relation="first_" + kind,
        price=D(price),
        bar_index=bar_index,
        confirmed_at_index=confirmed_at_index,
        open_ms=OPEN_MS + bar_index * 14_400_000,
        confirmed_close_ms=OPEN_MS + (confirmed_at_index + 1) * 14_400_000,
        reversal_threshold=D("1"),
        level=level,
    )


# ---------------------------------------------------------------------------
# 一、桥接口径：摆动事实 → 结构字段
# ---------------------------------------------------------------------------


def test_confirmed_anchors_map_to_levels_with_fractal_plus_three_confirmation_clock():
    """已确认锚点 → 结构位：价格/角色/位置/确认根都逐项对应摆动链路事实。"""
    history = history_of(UPTREND)
    frame = frame_of(history)
    bars = bars_of(history)
    result = build_structure_bridge(frame, bars=bars, as_of=as_of_of(bars, len(bars) - 1))

    assert result.trend is StructureTrend.UP
    expected = [
        (LevelKind.SUPPORT, D("100"), 19, 27, "local:first_low"),
        (LevelKind.RESISTANCE, D("123"), 25, 33, "local:first_high"),
        (LevelKind.SUPPORT, D("111"), 31, 39, "local:HL"),
        (LevelKind.RESISTANCE, D("135"), 37, 45, "local:HH"),
        (LevelKind.SUPPORT, D("122"), 43, 51, "local:HL"),
        (LevelKind.RESISTANCE, D("147"), 49, 57, "local:HH"),
    ]
    assert [
        (lv.kind, lv.price, lv.bar_index, lv.confirmed_at_index, lv.label) for lv in result.levels
    ] == expected
    # 确认根来自摆动链路记录的确认事实（确认点摆动自身的确认窗口收盘），
    # 不是"现在"（最后一根的索引是 65），且严格晚于锚点根。
    for record in result.anchors:
        assert record.confirmed_at_index > record.bar_index
        assert record.confirmed_at_index < len(bars) - 1
        assert bars[record.confirmed_at_index].closed_at == EPOCH + timedelta(
            milliseconds=record.confirmed_close_ms
        )
        # 锚点根自己的收盘时刻也必须是这一根（不是相邻根）。
        assert bars[record.bar_index].closed_at == EPOCH + timedelta(
            milliseconds=record.open_ms + history.series.duration_ms
        )
    # 结构位价格必须是锚点所在 K 线的真实极值（同一来源序列，不投影成 float）。
    for level in result.levels:
        bar = bars[level.bar_index]
        assert level.price == (bar.high if level.kind is LevelKind.RESISTANCE else bar.low)


def test_candidate_tail_never_enters_the_level_set():
    """候选尾端（未确认摆动）不生成结构位；它只出现在摆动帧的 candidate 上。"""
    history = history_of(UPTREND)
    frame = frame_of(history)
    bars = bars_of(history)
    result = build_structure_bridge(frame, bars=bars, as_of=as_of_of(bars, len(bars) - 1))

    layer = next(layer for layer in frame.layers if layer.degree == "local")
    assert layer.candidate is not None
    candidate_open_ms = layer.candidate.point.open_ms
    assert all(record.open_ms != candidate_open_ms for record in result.anchors)
    # 候选点的价格也不在结构位集合里（该点是新的最高/最低，与已确认锚点不同）。
    assert layer.candidate.point.price not in {level.price for level in result.levels}
    # 每个结构位都能指回摆动链路的原始锚点 id 与冻结阈值。
    assert all(record.anchor_id.startswith("swing-anchor:") for record in result.anchors)
    assert all(record.reversal_threshold > 0 for record in result.anchors)


def test_each_degree_is_an_independent_structure_view():
    """local / intermediate / major 各自用自己的已确认锚点，不互相顶替。"""
    history = history_of(UPTREND)
    frame = frame_of(history)
    bars = bars_of(history)
    as_of = as_of_of(bars, len(bars) - 1)
    local = build_structure_bridge(frame, bars=bars, as_of=as_of, degree="local")
    major = build_structure_bridge(frame, bars=bars, as_of=as_of, degree="major")

    assert [level.price for level in local.levels] != [level.price for level in major.levels]
    assert local.trend is StructureTrend.UP
    # major 层此刻只确认了一个低点 → 数据不足，不能借用 local 的多头结论。
    assert major.trend is StructureTrend.UNKNOWN
    assert major.evidence.reason == "insufficient_confirmed_extremes"
    with pytest.raises(StructureBridgeError, match="unknown_degree"):
        build_structure_bridge(frame, bars=bars, as_of=as_of, degree="weekly")


# ---------------------------------------------------------------------------
# 二、趋势判定
# ---------------------------------------------------------------------------


def test_uptrend_requires_both_higher_highs_and_higher_lows():
    """向上 = 同层最近两个高点、低点分别抬高（HH + HL 同时成立）。"""
    result = bridge_of(UPTREND)
    assert result.trend is StructureTrend.UP
    assert result.evidence.reason == "higher_highs_and_higher_lows"
    assert (result.evidence.high_relation, result.evidence.low_relation) == ("HH", "HL")
    assert result.evidence.relation_source == "retained_anchor_prices"
    assert result.evidence.confirmed_highs >= 2 and result.evidence.confirmed_lows >= 2


def test_downtrend_is_the_mirror_of_uptrend():
    result = bridge_of(DOWNTREND)
    assert result.trend is StructureTrend.DOWN
    assert result.evidence.reason == "lower_highs_and_lower_lows"
    assert (result.evidence.high_relation, result.evidence.low_relation) == ("LH", "LL")


def test_equal_highs_are_a_transition_not_a_range_by_themselves():
    """等高（EH）使"高点抬高 + 低点抬高"不成立 → mixed；区间必须另有可核验证据。"""
    result = bridge_of(EQUAL_BOX)
    assert result.trend is StructureTrend.MIXED
    assert result.evidence.reason == "equal_extreme_breaks_trend_identity"
    assert result.evidence.high_relation == "EH"
    # 该 fixture 的低点是等低（EL），同样不构成趋势。
    assert result.evidence.low_relation == "EL"
    # 但区间确实存在：上下沿来自已确认锚点，不是"非趋势 ⇒ 震荡"的默认结论。
    assert result.range is not None
    assert result.range.status.value == "confirmed_anchor_candidate"


def test_mixed_relations_are_reported_without_calling_them_a_range():
    """高点上移 + 低点下移（扩张）→ mixed，且区间候选不存在。"""
    values = zigzag([120, 90, 145, 70, 170, 50, 195])
    result = bridge_of(values)
    assert result.trend is StructureTrend.MIXED
    assert result.evidence.reason == "mixed_high_low_relations"
    assert (result.evidence.high_relation, result.evidence.low_relation) == ("HH", "LL")
    assert result.ranges == ()


def test_insufficient_extremes_is_unknown_not_a_range():
    """同层已确认高点或低点不足两个 → unknown（数据不足），不是震荡。"""
    values = zigzag([110, 101])
    result = bridge_of(values)
    assert result.trend is StructureTrend.UNKNOWN
    assert result.evidence.reason == "insufficient_confirmed_extremes"
    assert result.evidence.last_high is None or result.evidence.last_low is None
    assert result.ranges == ()


def test_support_above_resistance_is_a_role_conflict_and_roles_are_never_swapped():
    """方向与角色错配 → mixed（结构冲突）；绝不为了凑出方向而交换多空角色。"""
    records = (
        record_of("low", "90", 10, 13),
        record_of("high", "110", 16, 19),
        record_of("low", "95", 22, 25),
        record_of("high", "120", 28, 31),
        record_of("low", "130", 34, 37),  # 最近支撑跑到最近阻力上方 = 角色错配
    )
    evidence = classify_trend(records)
    assert evidence.trend is StructureTrend.MIXED
    assert evidence.reason == "role_conflict_support_not_below_resistance"
    assert evidence.last_low is records[-1]
    assert evidence.last_high is records[-2]
    # 角色映射没有被反转：低点仍是 SUPPORT，高点仍是 RESISTANCE。
    assert evidence.last_low.level.kind is LevelKind.SUPPORT
    assert evidence.last_high.level.kind is LevelKind.RESISTANCE
    assert evidence.last_low.price > evidence.last_high.price


def test_role_conflict_wins_over_insufficient_extremes():
    """只有一个高点和一个低点时，错配仍是**已知**冲突，不能降级成"数据不足"。"""
    records = (record_of("high", "100", 10, 13), record_of("low", "140", 16, 19))
    evidence = classify_trend(records)
    assert evidence.trend is StructureTrend.MIXED
    assert evidence.reason == "role_conflict_support_not_below_resistance"


@pytest.mark.parametrize(
    "knots",
    [
        [110, 101, 122, 112, 134, 123, 146, 134, 158],
        [90, 99, 78, 88, 66, 77, 54, 66, 42],
        [110, 100, 110, 100, 110, 100, 110, 100],
        [120, 90, 145, 70, 170, 50, 195],
    ],
)
def test_complete_swing_anchor_sequences_never_report_a_role_conflict(knots):
    """完整交替的摆动锚点上不会出现角色错配：该门禁只拦"锚点被排除后"的越界。

    错配分支若在日常输入上频繁触发，说明桥接把锚点顺序搞错了；若它完全不触发，
    说明它只是防御性检查——两种情形的正确性含义不同，所以用参数化样本钉住。
    """
    result = bridge_of(zigzag(knots))
    assert result.evidence.reason != "role_conflict_support_not_below_resistance"
    if result.evidence.last_high is not None and result.evidence.last_low is not None:
        assert result.evidence.last_low.price < result.evidence.last_high.price


# ---------------------------------------------------------------------------
# 三、区间识别
# ---------------------------------------------------------------------------


def test_range_requires_edges_touches_and_a_time_span():
    """区间 = 上下沿 + 触点 + 时间范围，全部来自已确认锚点（可核验候选）。"""
    result = bridge_of(EQUAL_BOX)
    band = result.range
    assert band is not None
    assert (band.lower_edge, band.upper_edge) == (D("99"), D("111"))
    assert band.touches_per_edge == 2
    assert band.lower_touches and band.upper_touches
    assert all(item.level.kind is LevelKind.SUPPORT for item in band.lower_touches)
    assert all(item.level.kind is LevelKind.RESISTANCE for item in band.upper_touches)
    # 时间范围必须覆盖**全部**触点（两侧都算），并给出跨根数。
    touches = (*band.lower_touches, *band.upper_touches)
    assert band.first_bar_index == min(item.bar_index for item in touches)
    assert band.last_bar_index == max(item.bar_index for item in touches)
    assert band.span_bars == band.last_bar_index - band.first_bar_index + 1
    assert band.confirmed_at_index == max(
        item.confirmed_at_index for item in (*band.lower_touches, *band.upper_touches)
    )
    assert band.deviation_ratio <= band.edge_tolerance_ratio


def test_trending_structure_produces_no_range_candidate():
    """单边结构里上下沿同向倾斜 → 不是箱体（区间不能靠"非趋势"反推）。"""
    assert bridge_of(UPTREND).ranges == ()
    assert bridge_of(DOWNTREND).ranges == ()


def test_range_edges_reject_a_sloped_band_even_when_each_edge_is_tight():
    """两条边各自收紧但整体倾斜（上升通道）不是水平区间：漂移项必须参与判定。"""
    records = (
        record_of("high", "100", 10, 13),
        record_of("low", "90", 16, 19),
        record_of("high", "150", 22, 25),
        record_of("low", "140", 28, 31),
    )
    # 每侧只有两个点，均值与点位的偏差为 0；倾斜只能由首末漂移暴露。
    assert detect_ranges(records, BRIDGE_PARAMETERS, degree="local") == ()


# ---------------------------------------------------------------------------
# 四、未来数据防护（G-A03）
# ---------------------------------------------------------------------------


def test_confirmations_after_as_of_are_dropped_and_counted():
    """晚于可用窗口的确认一律丢弃：不是"还没画出来"，而是"当时根本不知道"。"""
    history = history_of(UPTREND)
    frame = frame_of(history)
    bars = bars_of(history)
    # as_of 落在第一个锚点的确认根之前一根 → 该锚点当时尚未确认。
    early = build_structure_bridge(frame, bars=bars, as_of=as_of_of(bars, 26))
    assert early.levels == ()
    assert len(early.dropped) == 6
    assert {item.reason for item in early.dropped} == {DropReason.CONFIRMATION_AFTER_AS_OF}
    assert early.trend is StructureTrend.UNKNOWN
    # 到确认根收盘即可见（含等号：确认根自己的收盘就是可知时刻）。
    on_time = build_structure_bridge(frame, bars=bars, as_of=as_of_of(bars, 27))
    assert len(on_time.levels) == 1
    assert on_time.levels[0].bar_index == 19


def test_future_bars_are_ignored_and_counted_not_silently_used():
    """ "含未来 K 线的完整序列" 与 "截断到 as_of 的序列" 必须给出同一结论。"""
    history = history_of(UPTREND)
    frame = frame_of(history)
    bars = bars_of(history)
    full = build_structure_bridge(frame, bars=bars, as_of=as_of_of(bars, 45))
    prefix = build_structure_bridge(frame, bars=bars[:46], as_of=as_of_of(bars, 45))

    assert full.future_bars_ignored == len(bars) - 46
    assert prefix.future_bars_ignored == 0
    assert full.fingerprint() == prefix.fingerprint()
    assert full.levels == prefix.levels


def test_ambiguous_dual_extreme_bar_is_counted_only_after_its_confirmation_close():
    """同根高低极值：它本身不生成锚点，且只有确认根收盘之后才进入因果计数。"""
    values = list(UPTREND)
    series = series_of()
    duration = series.duration_ms
    candles = [
        ResearchCandle(
            ts_open=OPEN_MS + index * duration,
            open=value,
            high=D("200") if index == 40 else value + 1,
            low=D("20") if index == 40 else value - 1,
            close=value,
            volume="1",
            quote_volume="100",
            closed=True,
        )
        for index, value in enumerate(values)
    ]
    history = ResearchHistory(
        series=series,
        candles=tuple(candles),
        received_at=START + timedelta(milliseconds=(len(candles) + 2) * duration),
        source_url="u",
    )
    frame = frame_of(history)
    bars = bars_of(history)
    assert len(frame.ambiguous_bars) == 1

    before = build_structure_bridge(frame, bars=bars, as_of=as_of_of(bars, 39))
    after = build_structure_bridge(frame, bars=bars, as_of=as_of_of(bars, 42))
    assert before.ambiguous_bar_count == 0
    assert after.ambiguous_bar_count == 1
    # 双极值根的价格既不当支撑也不当阻力（OHLC 无法揭示根内先后）。
    assert D("200") not in {level.price for level in after.levels}
    assert D("20") not in {level.price for level in after.levels}


def test_historical_as_of_fingerprint_is_stable_under_1000_truncate_and_append_groups():
    """G-A03：1000 组「截断 + 追加」中，历史 as_of 结果指纹必须逐位一致。"""
    groups = 1000
    seed_source = random.Random(20261116)
    mismatches = 0
    checked_levels = 0
    for _group in range(groups):
        rng = random.Random(seed_source.getrandbits(32))
        values = [D("100")]
        for _ in range(39):
            values.append(max(D("10"), values[-1] + D(rng.choice([-9, -6, -3, 3, 6, 9]))))
        cut = rng.randint(24, 36)
        history = history_of(values)
        truncated = history_of(values[:cut])
        full_frame = frame_of(history)
        trunc_frame = frame_of(truncated)
        full_bars = bars_of(history)
        trunc_bars = bars_of(truncated)
        as_of = as_of_of(trunc_bars, cut - 1)

        extended = build_structure_bridge(full_frame, bars=full_bars, as_of=as_of)
        prefix = build_structure_bridge(trunc_frame, bars=trunc_bars, as_of=as_of)
        if extended.fingerprint() != prefix.fingerprint():
            mismatches += 1
        if extended.levels != prefix.levels or extended.context != prefix.context:
            mismatches += 1
        checked_levels += len(prefix.levels)
        assert all(level.confirmed_at_index <= cut - 1 for level in prefix.levels)

    assert mismatches == 0
    # 样本必须真的覆盖到结构（否则"一致"只是因为全空）。
    assert checked_levels >= groups


def test_as_of_coordinate_basis_and_grid_are_validated_not_guessed():
    """K 线口径/栅格/索引错位必须显式拒绝，不能"看起来像"就继续。"""
    history = history_of(UPTREND)
    frame = frame_of(history)
    bars = bars_of(history)
    as_of = as_of_of(bars, len(bars) - 1)

    with pytest.raises(StructureBridgeError, match="bar_time_basis_mismatch"):
        build_structure_bridge(frame, bars=bars, as_of=as_of, bar_time_basis="open")
    with pytest.raises(StructureBridgeError, match="unknown_bar_time_basis"):
        build_structure_bridge(frame, bars=bars, as_of=as_of, bar_time_basis="midnight")

    # 显式"close"声明与 close 口径一致；显式"open"在 open 口径上同样成立。
    open_bars = bars_of(history, basis="open")
    open_result = build_structure_bridge(frame, bars=open_bars, as_of=as_of, bar_time_basis="open")
    close_result = build_structure_bridge(frame, bars=bars, as_of=as_of, bar_time_basis="close")
    assert open_result.levels == close_result.levels
    assert open_result.fingerprint() == close_result.fingerprint()

    # 默认 "auto"：两种口径都自动判对，且与显式声明给出同一结论
    # （生产路径 service.build_bars 两种 closed_at 都可能产出）。
    for candidate in (bars, open_bars):
        auto = build_structure_bridge(frame, bars=candidate, as_of=as_of)
        assert auto.fingerprint() == close_result.fingerprint()

    shifted = tuple(
        Bar(
            index=bar.index,
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            closed_at=bar.closed_at + timedelta(minutes=30),
        )
        for bar in bars
    )
    with pytest.raises(StructureBridgeError, match="bar_grid_mismatch"):
        build_structure_bridge(frame, bars=shifted, as_of=as_of)

    sparse = tuple(
        Bar(
            index=bar.index + 1,
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            closed_at=bar.closed_at,
        )
        for bar in bars
    )
    with pytest.raises(ValueError, match="dense 0-based series"):
        build_structure_bridge(frame, bars=sparse, as_of=as_of)


# ---------------------------------------------------------------------------
# 五、缺口 / 重启恢复 / 确认延迟
# ---------------------------------------------------------------------------


def test_a_gap_in_the_caller_series_drops_the_anchor_instead_of_misplacing_it():
    """调用方序列缺一根：该锚点丢弃并留痕，**不得**整体错位挂到相邻 K 线。"""
    history = history_of(UPTREND)
    frame = frame_of(history)
    bars = bars_of(history)
    as_of = as_of_of(bars, len(bars) - 1)
    reference = build_structure_bridge(frame, bars=bars, as_of=as_of)

    missing = 31  # 第三个锚点（支撑 111）所在根
    kept = [bar for bar in bars if bar.index != missing]
    renumbered = tuple(
        Bar(
            index=position,
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            closed_at=bar.closed_at,
        )
        for position, bar in enumerate(kept)
    )
    gapped = build_structure_bridge(frame, bars=renumbered, as_of=as_of)

    assert [item.reason for item in gapped.dropped] == [DropReason.ANCHOR_BAR_MISSING]
    assert gapped.dropped[0].price == D("111")
    assert D("111") not in {level.price for level in gapped.levels}
    # 其余结构位按"缺少那一根之后"的真实位置重新定位，价格不变、位置各自前移一格。
    expected = [
        (level.price, level.bar_index - (1 if level.bar_index > missing else 0))
        for level in reference.levels
        if level.price != D("111")
    ]
    assert [(level.price, level.bar_index) for level in gapped.levels] == expected


def test_restart_from_checkpoint_reproduces_the_same_structure():
    """重启恢复：checkpoint → restore → 追加剩余 K 线，结构结论逐位一致。"""
    history = history_of(UPTREND)
    full_frame = frame_of(history)
    bars = bars_of(history)
    as_of = as_of_of(bars, len(bars) - 1)
    expected = build_structure_bridge(full_frame, bars=bars, as_of=as_of)

    clocks = dict(
        source_url=history.source_url,
        source_available_at=history.received_at,
        as_of=history.received_at,
        reconstructed_at=history.received_at,
    )
    cut = 40
    engine = CausalSwingEngine(history.series)
    for candle in history.candles[:cut]:
        engine.append(candle)
    state = engine.checkpoint(**clocks)
    wire = state.model_dump_json()
    restored = CausalSwingEngine.restore(SwingRestartState.model_validate_json(wire))
    for candle in history.candles[cut:]:
        restored.append(candle)
    restarted = restored.frame(**clocks)

    assert restarted == full_frame
    assert state.model_dump_json() == wire
    result = build_structure_bridge(restarted, bars=bars, as_of=as_of)
    assert result.fingerprint() == expected.fingerprint()
    assert result.levels == expected.levels


def test_confirmation_delay_excludes_a_fresh_swing_until_its_confirmation_bar_closes():
    """确认延迟：锚点根收盘时结构还不可用，必须等到确认根收盘（周线同口径）。"""
    history = history_of(UPTREND, timeframe="1d")
    frame = frame_of(history)
    bars = bars_of(history)
    layer = next(item for item in frame.layers if item.degree == "local")
    first = layer.anchors[0]

    anchor_close_ms = first.point.open_ms + history.series.duration_ms
    anchor_index = next(
        index
        for index, bar in enumerate(bars)
        if (bar.closed_at - EPOCH).total_seconds() * 1000 == anchor_close_ms
    )
    at_anchor = build_structure_bridge(frame, bars=bars, as_of=as_of_of(bars, anchor_index))
    assert at_anchor.levels == ()
    assert at_anchor.dropped[0].reason is DropReason.CONFIRMATION_AFTER_AS_OF

    confirmed_index = next(
        index
        for index, bar in enumerate(bars)
        if (bar.closed_at - EPOCH).total_seconds() * 1000 == first.confirmed_close_ms
    )
    # 确认根严格晚于锚点根（这里晚 8 根：摆动链路由后续确认点自己的窗口收盘确认）。
    assert confirmed_index > anchor_index
    at_confirmation = build_structure_bridge(
        frame, bars=bars, as_of=as_of_of(bars, confirmed_index)
    )
    assert [level.bar_index for level in at_confirmation.levels] == [anchor_index]


def test_weekly_degree_view_uses_daily_confirmation_clocks_without_a_fake_weekly_bar():
    """周线视图的结构在**日线**摆动上确认：周/日/4h 各自独立，不共享一根假周K。"""
    daily_history = history_of(UPTREND, timeframe="1d")
    h4_history = history_of(
        zigzag([110, 101, 122, 112, 134, 123, 146, 134, 158], step=3), timeframe="4h"
    )
    daily_frame = frame_of(daily_history)
    h4_frame = frame_of(h4_history)
    assert daily_frame.series.timeframe == "1d"
    assert h4_frame.series.timeframe == "4h"
    # 同一段价格路径在不同周期得到不同的根号与确认时钟，不能互换。
    daily_bars = bars_of(daily_history)
    h4_bars = bars_of(h4_history)
    daily = build_structure_bridge(
        daily_frame, bars=daily_bars, as_of=as_of_of(daily_bars, len(daily_bars) - 1)
    )
    h4 = build_structure_bridge(h4_frame, bars=h4_bars, as_of=as_of_of(h4_bars, len(h4_bars) - 1))
    assert daily.levels and h4.levels
    assert [level.bar_index for level in daily.levels] != [level.bar_index for level in h4.levels]
    # 日线帧不能拿到 4h 的坐标：栅格不同 → 明确拒绝而不是错位。
    with pytest.raises(StructureBridgeError, match="bar_grid_mismatch"):
        build_structure_bridge(daily_frame, bars=h4_bars, as_of=as_of_of(h4_bars, len(h4_bars) - 1))


# ---------------------------------------------------------------------------
# 六、口径、身份与消费方接线
# ---------------------------------------------------------------------------


def test_parameters_and_version_are_explicitly_research_only():
    """参数与版本显式登记：区间阈值是试验起点，不是已校准形态参数。"""
    assert STRUCTURE_BRIDGE_VERSION == "trading-workspace-structure-bridge-v1"
    assert BRIDGE_PARAMETERS.research_only is True
    assert BRIDGE_PARAMETERS.version == STRUCTURE_BRIDGE_VERSION
    assert DEGREES == ("local", "intermediate", "major")
    metadata = BRIDGE_PARAMETERS.as_metadata()
    assert metadata["research_only"] == "true"
    assert metadata["range.touch_candidates"] == "2,3,4"
    with pytest.raises(ValueError, match="below range_max_width_ratio"):
        BridgeParameters(range_min_width_ratio=D("0.5"), range_max_width_ratio=D("0.4"))
    assert BAR_TIME_BASES == ("auto", "close", "open")


def test_result_exposes_the_audit_trail_without_leaking_frame_metadata_into_identity():
    """指纹只覆盖业务内容；frame_id / as_of 等重建元数据不得改变历史结论。"""
    history = history_of(UPTREND)
    frame = frame_of(history)
    bars = bars_of(history)
    as_of = as_of_of(bars, len(bars) - 1)
    result = build_structure_bridge(frame, bars=bars, as_of=as_of)

    payload = result.as_dict()
    assert payload["version"] == STRUCTURE_BRIDGE_VERSION
    assert payload["trend"] == "up"
    assert payload["frame"]["frame_id"] == frame.frame_id
    assert payload["dropped"] == []
    assert all(isinstance(item["price"], str) for item in payload["levels"])
    # 同一输入重建的帧（不同 reconstructed_at）业务指纹必须相同。
    later = history.model_copy(update={"received_at": history.received_at})
    rebuilt = build_swing_frame(
        later,
        as_of=history.received_at,
        reconstructed_at=history.received_at + timedelta(days=3),
    )
    assert rebuilt.frame_id == frame.frame_id
    assert build_structure_bridge(rebuilt, bars=bars, as_of=as_of).fingerprint() == (
        result.fingerprint()
    )
    assert result.bars_used == len(bars)
    assert result.future_bars_ignored == 0


def test_bridge_output_is_a_valid_setup_input_structure():
    """桥接产物直接喂给 ``setups``：趋势/角色配对满足消费方的硬前提。"""
    history = history_of(UPTREND)
    frame = frame_of(history)
    bars = bars_of(history)
    as_of = as_of_of(bars, len(bars) - 1)
    context = build_structure_context(frame, bars=bars, as_of=as_of)
    assert isinstance(context, StructureContext)
    assert context.trend is StructureTrend.UP
    assert all(isinstance(level, StructureLevel) for level in context.levels)
    assert all(level.confirmed_at_index <= len(bars) - 1 for level in context.levels)

    # 每个结构位在确认根上都要能被 setups 的"正确一侧"判定接受（不伪造越位）。
    for level in context.levels:
        close = bars[level.confirmed_at_index].close
        if level.kind is LevelKind.SUPPORT:
            assert level.price < close
        else:
            assert level.price > close
    inputs = SetupInputs(
        instrument=bridge_instrument(),
        profile=bridge_profile(),
        as_of=as_of,
        bars=bars,
        atr=[D("2")] * len(bars),
        structure=context,
    )
    evaluations = evaluate_setups(inputs)
    # 结构已确认多头 → 多头规则必须进入判定（不是被结构门禁直接拒绝）。
    long_pullback = next(
        item
        for item in evaluations
        if item.setup.value == "trend_pullback" and item.direction.value == "long"
    )
    assert "structure_trend_confirmed" not in long_pullback.failed_conditions
    short_pullback = next(
        item
        for item in evaluations
        if item.setup.value == "trend_pullback" and item.direction.value == "short"
    )
    assert short_pullback.reason == "structure_conflict"


def test_production_service_build_bars_output_is_accepted_by_the_bridge():
    """生产路径 ``service.build_bars``（closed_at = ts_open）必须无需额外参数即可桥接。

    该函数在调用方未给 ``closed_at`` 时用 ``ts_open`` 当边界字段，因此桥接默认
    ``bar_time_basis="auto"`` 必须把这一口径识别成 ``"open"``；否则要么整体错位一根，
    要么直接抛错让真实请求全部失败。
    """
    from app.services.trading_workspace import service as workspace_service

    history = history_of(UPTREND)
    frame = frame_of(history)
    rows = [
        {
            "ts_open": EPOCH + timedelta(milliseconds=candle.ts_open),
            "open": candle.open,
            "high": candle.high,
            "low": candle.low,
            "close": candle.close,
        }
        for candle in history.candles
    ]
    as_of = EPOCH + timedelta(milliseconds=history.candles[-1].ts_open + history.series.duration_ms)
    service_bars = workspace_service.build_bars(rows, as_of=as_of)
    assert service_bars[0].closed_at == EPOCH + timedelta(milliseconds=history.candles[0].ts_open)

    bridged = build_structure_bridge(frame, bars=service_bars, as_of=as_of)
    expected = build_structure_bridge(frame, bars=bars_of(history), as_of=as_of)
    assert bridged.fingerprint() == expected.fingerprint()
    assert bridged.levels == expected.levels
    assert bridged.trend is StructureTrend.UP


def bridge_instrument():
    from app.schemas.trading_workspace import Instrument, Market

    return Instrument(
        instrument_id="BTC-USDT-PERP",
        market=Market.CRYPTO,
        asset="BTC",
        venue="OKX",
        product="perp",
        quote_currency="USDT",
        settle_currency="USDT",
        multiplier=D("1"),
        tick_size=D("0.1"),
        lot_size=D("0.001"),
        calendar_id="crypto-24x7",
        valid_from=START,
        shortable=True,
    )


def bridge_profile():
    from app.services.trading_workspace.profiles import get_profile

    return get_profile("crypto_h4")


def test_bridge_is_pure_and_does_not_mutate_its_inputs():
    """纯函数：调用前后帧与 K 线序列都不变（可重复调用、可回放）。"""
    history = history_of(UPTREND)
    frame = frame_of(history)
    bars = bars_of(history)
    as_of = as_of_of(bars, len(bars) - 1)
    snapshot = (frame.model_dump(mode="json"), bars)

    first = build_structure_bridge(frame, bars=bars, as_of=as_of)
    second = build_structure_bridge(frame, bars=bars, as_of=as_of)
    assert first.fingerprint() == second.fingerprint()
    assert (frame.model_dump(mode="json"), bars) == snapshot


def test_bridge_stays_optional_and_only_depends_on_swing_schema():
    """桥接保持可选模块：依赖面只有 research_swing 的 schema 类型（纯数据）。

    原断言是「__init__ 不得出现 structure_bridge」——那是给执行代理的越权保护
    （编排方案 §2：公共导出表由主控维护）。主控统一追加模块命名空间导出后，
    真正要守护的不变量是依赖面：桥接只消费 schema 类型，不 import 研究摆动服务
    的实现/状态机，因此包级导出不会把重实现链路拖进任何部署。
    """
    import inspect

    import app.services.trading_workspace as package
    from app.services.trading_workspace import structure_bridge

    assert "structure_bridge" in package.__all__, "M 已统一导出模块命名空间"
    source = inspect.getsource(structure_bridge)
    assert "from app.schemas.research_swing import" in source
    assert "from app.services.research_swing import" not in source
    assert "import app.services.research_swing" not in source
