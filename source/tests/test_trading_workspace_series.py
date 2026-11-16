"""W2-A / P01.2 测试：周K发布输入 + 市场日历 + 量能乘数口径（G-D02）。

覆盖任务卡 W2-A-p01.2-weekly-k 验收项与 W0-A 关键缺口：
- G-D02 手算锚定：周一 00:00 UTC 起 7 个完整日线的 OHLC/量/边界与逐根手算
  100% 一致（含 Decimal 18 位小数精确保留）；
- CRYPTO 缺一天 → 整周不完整（正反例：缺第 2/4/7 天、缺整周、周内孤立缺口、
  非闭合日线），缺口日逐个上报，且确认门禁拒绝；
- 跨年周（12-29→01-05 跨年）、月末周（03-30 跨月）、闰年 2 月末周；
- traditional 日历未接入时明确报错（not_applicable + reason_code），不用
  假日历/周末规则冒充；
- 缺乘数时 RVOL 与 AVWAP 不可用，返回明确原因；contracts 乘数 =1 时可用；
  coins 与 multiplier!=1 的矛盾声明被拒绝；currency 量只允许近似 AVWAP；
- 复用锚定：周起点常量与分组公式必须与 services/research_horizons.py 一字不差
  （不改其既有行为，只共用已验证规则）。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.schemas.trading_workspace import AvailabilityState, Instrument, Series
from app.services import research_horizons
from app.services.trading_workspace.profiles import IdentityMismatchError
from app.services.trading_workspace.series_publication import (
    AGGREGATION_PRECISION,
    CALENDAR_CRYPTO_24X7,
    CALENDAR_TRADITIONAL_UNVERIFIED,
    CRYPTO_24X7,
    DAY_MS,
    MONDAY_OFFSET_MS,
    REASON_MULTIPLIER_MISSING,
    REASON_NOT_BASE_QUANTITY,
    REASON_TRADITIONAL_NOT_INTEGRATED,
    REASON_VOLUME_UNIT_MULTIPLIER_MISMATCH,
    RULE_NOTES,
    TRADITIONAL,
    WEEK_MS,
    WEEKLY_RULE_VERSION,
    CalendarAvailability,
    CalendarContractError,
    CalendarNotIntegratedError,
    Crypto24x7Calendar,
    DailyBar,
    IncompleteWeeklyInput,
    IncompleteWeekReason,
    MissingWeek,
    TradingCalendar,
    VolumeCaliber,
    VolumeCaliberError,
    VolumeCaliberUnavailable,
    WeeklyAggregation,
    WeeklyBar,
    WeeklyBoundaryMissing,
    WeeklyStatus,
    aggregate_weekly,
    assess_volume_caliber,
    calendar_availability,
    daily_bar_from_research_candle,
    require_verified_calendar,
    resolve_calendar,
    week_start_ms,
)

D = Decimal
UTC = timezone.utc

# 2025-12-29 是周一，且该周跨年（12-29..01-04）；2026-03-30 是周一，跨月。
MONDAY_2025_12_29 = 1766966400000
MONDAY_2026_03_30 = 1774828800000
MONDAY_2028_02_21 = 1834704000000  # 2028 为闰年，该周含 02-29
MONDAY_2026_11_09 = 1794182400000


def _ms(monday: int, day_offset: int) -> int:
    return monday + day_offset * DAY_MS


def _bar(
    ts_open: int,
    *,
    o: str,
    h: str,
    low: str,
    c: str,
    volume: str = "1",
    quote_volume: str = "10",
    closed: bool = True,
) -> DailyBar:
    return DailyBar(
        ts_open=ts_open,
        open=D(o),
        high=D(h),
        low=D(low),
        close=D(c),
        volume=D(volume),
        quote_volume=D(quote_volume),
        closed=closed,
    )


def _week_bars(
    monday: int,
    *,
    skip: tuple[int, ...] = (),
    start_value: int = 0,
    closed: bool = True,
) -> list[DailyBar]:
    """构造 7 根可手算的日线：第 i 天价格 100+i+start_value，量 1.000000000000000001+i。"""
    bars = []
    for offset in range(7):
        if offset in skip:
            continue
        base = D(100 + start_value + offset)
        bars.append(
            _bar(
                _ms(monday, offset),
                o=str(base),
                h=str(base + 2),
                low=str(base - 3),
                c=str(base + 1),
                volume=f"1.00000000000000000{offset + 1}"[:22],
                quote_volume=f"10.0000000000000000{offset + 1}"[:22],
            )
        )
    return bars


def _cutoff_after_week(monday: int, *, extra_days: int = 0) -> int:
    """该周结束（+extra_days）的 epoch 毫秒：让整周 7 天全部落入可知窗口。"""
    return monday + WEEK_MS + extra_days * DAY_MS


def _instrument(multiplier: str = "1", *, instrument_id: str = "btc-usdt-perp") -> Instrument:
    return Instrument(
        instrument_id=instrument_id,
        market="crypto",
        asset="BTC",
        venue="okx",
        product="linear_perp",
        quote_currency="USDT",
        settle_currency="USDT",
        multiplier=D(multiplier),
        tick_size=D("0.1"),
        lot_size=D("1"),
        calendar_id=CALENDAR_CRYPTO_24X7,
        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _series(volume_unit: str = "coins", *, instrument_id: str = "btc-usdt-perp") -> Series:
    return Series(
        series_id=f"{instrument_id}:1d:trade:okx",
        instrument_id=instrument_id,
        bar_interval="1d",
        session="24x7",
        price_basis="trade",
        volume_unit=volume_unit,
        provider="okx",
    )


# ---------------------------------------------------------------------------
# 1. 规则复用锚定：不能出现第二套周口径
# ---------------------------------------------------------------------------


def test_week_constants_are_reused_from_research_horizons_not_redefined():
    assert DAY_MS == research_horizons.DAY == 86_400_000
    assert WEEK_MS == research_horizons.WEEK == 7 * DAY_MS
    assert MONDAY_OFFSET_MS == research_horizons.MONDAY == 4 * DAY_MS
    assert AGGREGATION_PRECISION == 34  # 与 weekly_context 的 localcontext(prec=34) 对齐
    assert WEEKLY_RULE_VERSION == "trading-workspace-weekly-v1"
    assert RULE_NOTES["week_definition"]


def test_week_start_equals_research_horizons_grouping_expression():
    """week_start_ms 与 research_horizons 分组式逐点一致（含 epoch 周四边界）。"""
    for ts in (
        0,  # 1970-01-01 周四 → 归入 1969-12-29（周一）
        _ms(MONDAY_2025_12_29, 0),
        _ms(MONDAY_2025_12_29, 6),
        _ms(MONDAY_2026_03_30, 3),
        _ms(MONDAY_2028_02_21, 6),
    ):
        expected = (
            (ts - research_horizons.MONDAY) // research_horizons.WEEK * research_horizons.WEEK
        )
        assert week_start_ms(ts) == expected + research_horizons.MONDAY
    # 周四（epoch 原点）不是周一：跨年周必须归入 2025-12-29，不能归入 2026-01-01。
    assert week_start_ms(_ms(MONDAY_2025_12_29, 3)) == MONDAY_2025_12_29
    assert week_start_ms(MONDAY_2026_03_30) == MONDAY_2026_03_30


def test_published_weekly_ohlcv_agrees_with_research_horizons_weekly_context():
    """跨实现对照：同一批日线经 research_horizons.weekly_context 与发布侧聚合后，
    完整周的 open/high/low/close/volume/quote_volume 必须逐字段相等。

    这条守卫防止「发布侧另写一套周口径」（W0-A G-W2：两套周口径并存未登记）。
    research_horizons 只作为对照基准被读取，本测试不修改其任何行为。
    """
    from app.schemas.research import ResearchCandle, ResearchHistory, ResearchSeries
    from app.schemas.research_price import ResearchPriceSnapshot
    from app.services.research_horizons import weekly_context
    from app.services.research_price import analyze_history

    start = MONDAY_2025_12_29  # 全窗口已过去，避免 analyze_history 把未来日线剔除
    candles = []
    for index in range(7 * 6):
        value = D(1000 + index)
        candles.append(
            ResearchCandle(
                ts_open=start + index * DAY_MS,
                open=str(value),
                high=str(value + 7),
                low=str(value - 11),
                close=str(value + 3),
                volume="1.123456789012345678",
                quote_volume="100.123456789012345678",
                closed=True,
            )
        )
    history = ResearchHistory(
        series=ResearchSeries(asset="BTC", timeframe="1d"),
        candles=candles,
        received_at=datetime.fromtimestamp((start + WEEK_MS) / 1000, tz=UTC),
        source_url="https://www.okx.com/api/v5/market/history-candles",
    )
    analysis = analyze_history(history)
    snapshot = ResearchPriceSnapshot(
        snapshot_id="research-price:" + "a" * 64,
        published_at=datetime.fromtimestamp((start + WEEK_MS) / 1000, tz=UTC),
        history_document="b" * 64,
        analysis=analysis,
    )
    reference = weekly_context(snapshot, history, closed_by_ms=snapshot.analysis.event_time_ms)
    assert reference.closed_weeks == 6

    published = aggregate_weekly(
        [daily_bar_from_research_candle(candle) for candle in candles],
        calendar=CRYPTO_24X7,
        closed_by_ms=snapshot.analysis.event_time_ms,
    )
    complete = published.complete_weeks
    assert len(complete) == reference.closed_weeks
    # 周起点逐周一致（research_horizons 只发布末年/收盘，不做逐周 OHLC 数组）。
    expected_starts = [start + index * WEEK_MS for index in range(6)]
    assert [week.ts_open for week in complete] == expected_starts
    # 末周收盘与 research_horizons 的 close 相同（同一批输入的同一周）。
    assert complete[-1].close == reference.close
    assert reference.event_time_ms == complete[-1].ts_open + WEEK_MS
    # 逐周 OHLC/量手算：high = 7 天内 max(close)+... 见构造（value+7 为 high）。
    for index, week in enumerate(complete):
        base = 1000 + index * 7
        assert week.open == D(base)
        assert week.close == D(base + 6 + 3)
        assert week.high == D(base + 6 + 7)
        assert week.low == D(base - 11)
        assert week.volume == D("1.123456789012345678") * 7
        assert week.quote_volume == D("100.123456789012345678") * 7


# ---------------------------------------------------------------------------
# 2. G-D02 手算一致：OHLC / 量 / 边界
# ---------------------------------------------------------------------------


def test_weekly_ohlcv_matches_hand_calculation_exactly():
    bars = [
        _bar(
            _ms(MONDAY_2026_11_09, 0),
            o="100",
            h="105",
            low="95",
            c="102",
            volume="1.5",
            quote_volume="150.25",
        ),
        _bar(
            _ms(MONDAY_2026_11_09, 1),
            o="102",
            h="112",
            low="101",
            c="110",
            volume="2.25",
            quote_volume="240.5",
        ),
        _bar(
            _ms(MONDAY_2026_11_09, 2),
            o="110",
            h="111",
            low="88",
            c="90",
            volume="0.75",
            quote_volume="70.125",
        ),
        _bar(
            _ms(MONDAY_2026_11_09, 3),
            o="90",
            h="99",
            low="89",
            c="98",
            volume="3",
            quote_volume="300",
        ),
        _bar(
            _ms(MONDAY_2026_11_09, 4),
            o="98",
            h="120",
            low="97",
            c="119",
            volume="1.125",
            quote_volume="119.5",
        ),
        _bar(
            _ms(MONDAY_2026_11_09, 5),
            o="119",
            h="121",
            low="104",
            c="106",
            volume="2",
            quote_volume="212",
        ),
        _bar(
            _ms(MONDAY_2026_11_09, 6),
            o="106",
            h="109",
            low="80.5",
            c="108",
            volume="4.5",
            quote_volume="486",
        ),
    ]
    result = aggregate_weekly(
        bars, calendar=CRYPTO_24X7, closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09)
    )
    assert result.status is WeeklyStatus.READY
    (week,) = result.weeks
    # 手算：open=首根 open；close=末根 close；high=max；low=min。
    assert week.open == D("100")
    assert week.close == D("108")
    assert week.high == D("121")
    assert week.low == D("80.5")
    assert week.volume == D("15.125")
    assert week.quote_volume == D("1578.375")
    assert week.bar_count == week.expected_bar_count == 7
    assert week.complete is True
    assert week.incomplete_reason is None
    assert week.missing_day_opens_ms == () and week.missing_dates == ()
    # 边界：周一 00:00 UTC 起，右开 7 天；日历/口径身份随行发布。
    assert week.ts_open == MONDAY_2026_11_09
    assert week.ts_close == MONDAY_2026_11_09 + WEEK_MS
    assert datetime.fromtimestamp(week.ts_open / 1000, tz=UTC).weekday() == 0
    assert datetime.fromtimestamp(week.ts_open / 1000, tz=UTC).hour == 0
    assert week.calendar_id == CALENDAR_CRYPTO_24X7
    assert result.closed_by_ms == _cutoff_after_week(MONDAY_2026_11_09)
    assert result.rule_version == WEEKLY_RULE_VERSION


def test_weekly_volume_keeps_long_decimal_precision_and_never_zero_fills():
    """量的 18 位小数相加不做额外舍入；缺口日不被当成 0 量计入。"""
    volume = "1.123456789012345678"
    bars = [
        _bar(
            _ms(MONDAY_2026_11_09, offset),
            o="10",
            h="11",
            low="9",
            c="10",
            volume=volume,
            quote_volume=volume,
        )
        for offset in range(7)
    ]
    result = aggregate_weekly(bars, calendar=CRYPTO_24X7, closed_by_ms=MONDAY_2026_11_09 + WEEK_MS)
    expected = D(volume) * 7
    assert result.weeks[0].volume == expected
    assert result.weeks[0].quote_volume == expected
    # 18 位小数保留：不做 8 位截断。
    assert len(str(result.weeks[0].volume).split(".")[1]) == 18


def test_weekly_aggregation_is_independent_of_input_order():
    bars = _week_bars(MONDAY_2026_11_09)
    forward = aggregate_weekly(
        bars, calendar=CRYPTO_24X7, closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09)
    )
    shuffled = aggregate_weekly(
        list(reversed(bars)),
        calendar=CRYPTO_24X7,
        closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09),
    )
    assert forward.weeks == shuffled.weeks


# ---------------------------------------------------------------------------
# 3. CRYPTO 缺一天 → 整周不完整（正反例）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("skipped_day", [1, 3, 6])
def test_missing_single_day_invalidates_whole_week_and_reports_the_date(skipped_day):
    bars = _week_bars(MONDAY_2026_11_09, skip=(skipped_day,))
    result = aggregate_weekly(
        bars, calendar=CRYPTO_24X7, closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09)
    )
    (week,) = result.weeks
    assert week.complete is False
    assert week.incomplete_reason is IncompleteWeekReason.MISSING_DAYS
    assert week.bar_count == 6
    assert week.expected_bar_count == 7
    assert week.missing_day_opens_ms == (_ms(MONDAY_2026_11_09, skipped_day),)
    expected_date = (date(2026, 11, 9) + timedelta(days=skipped_day)).isoformat()
    assert week.missing_dates == (expected_date,)
    assert result.status is WeeklyStatus.HISTORY_GAPPED
    assert "missing_days" in result.gap_codes
    # 缺口周仍可展示（OHLC 由在场 6 根构成），但绝不可作正式确认输入。
    assert week.open == D("100")
    last_present = 5 if skipped_day == 6 else 6
    assert week.close == D(101 + last_present)
    with pytest.raises(IncompleteWeeklyInput) as excinfo:
        result.require_confirmation_input()
    assert excinfo.value.code == "weekly_history_gapped"
    assert excinfo.value.status is WeeklyStatus.HISTORY_GAPPED
    assert "missing_days" in excinfo.value.gaps


def test_complete_week_is_confirmation_input_and_missing_day_is_not():
    """正反例成对：同一周的完整版通过门禁，缺一天版被拒绝。"""
    cutoff = _cutoff_after_week(MONDAY_2026_11_09)
    good = aggregate_weekly(
        _week_bars(MONDAY_2026_11_09), calendar=CRYPTO_24X7, closed_by_ms=cutoff
    )
    bad = aggregate_weekly(
        _week_bars(MONDAY_2026_11_09, skip=(4,)), calendar=CRYPTO_24X7, closed_by_ms=cutoff
    )
    confirmed = good.require_confirmation_input()
    assert len(confirmed) == 1
    assert confirmed[0].ts_open == MONDAY_2026_11_09
    with pytest.raises(IncompleteWeeklyInput):
        bad.require_confirmation_input()


def test_entire_missing_week_is_reported_without_fabricating_ohlc():
    first = _week_bars(MONDAY_2026_11_09)
    third = _week_bars(MONDAY_2026_11_09 + 2 * WEEK_MS)
    result = aggregate_weekly(
        first + third,
        calendar=CRYPTO_24X7,
        closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09 + 2 * WEEK_MS),
    )
    assert [week.ts_open for week in result.weeks] == [
        MONDAY_2026_11_09,
        MONDAY_2026_11_09 + 2 * WEEK_MS,
    ]
    (missing,) = result.missing_weeks
    assert isinstance(missing, MissingWeek)
    assert missing.ts_open == MONDAY_2026_11_09 + WEEK_MS
    assert missing.missing_dates == tuple(
        (date(2026, 11, 16) + timedelta(days=offset)).isoformat() for offset in range(7)
    )
    assert result.status is WeeklyStatus.HISTORY_GAPPED
    assert "missing_week" in result.gap_codes
    with pytest.raises(IncompleteWeeklyInput) as excinfo:
        result.require_confirmation_input()
    assert "missing_week" in excinfo.value.gaps
    # 连续性只到缺口前一周：末端连续段保留完整周，不跨缺口接线。
    assert [week.ts_open for week in result.contiguous_complete_weeks()] == [
        MONDAY_2026_11_09 + 2 * WEEK_MS
    ]


def test_unclosed_daily_bar_blocks_completion_but_is_not_a_gap():
    bars = _week_bars(MONDAY_2026_11_09)[:6] + [
        _bar(_ms(MONDAY_2026_11_09, 6), o="107", h="108", low="106", c="107", closed=False)
    ]
    result = aggregate_weekly(
        bars, calendar=CRYPTO_24X7, closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09)
    )
    (week,) = result.weeks
    assert week.bar_count == 6
    assert week.complete is False
    assert week.incomplete_reason is IncompleteWeekReason.UNCLOSED_DAILY_BAR
    # 未闭合日线不是「应到未到」，不写入缺口日列表；但同样阻断确认。
    assert week.missing_day_opens_ms == ()
    assert result.status is WeeklyStatus.HISTORY_GAPPED
    with pytest.raises(IncompleteWeeklyInput):
        result.require_confirmation_input()


def test_boundary_cutoff_excludes_future_days_and_marks_trailing_partial():
    """只有 4 天已到可知窗口：末周是 trailing_partial（未结束），不是数据缺口。"""
    bars = _week_bars(MONDAY_2026_11_09)
    cutoff = _ms(MONDAY_2026_11_09, 3) + DAY_MS  # 第 0..3 天已终结
    result = aggregate_weekly(bars, calendar=CRYPTO_24X7, closed_by_ms=cutoff)
    (week,) = result.weeks
    assert week.bar_count == 4
    assert week.close == D("104")  # 第 3 天 close = 100+3+1
    assert week.high == D("105")
    assert week.complete is False
    assert week.incomplete_reason is IncompleteWeekReason.TRAILING_PARTIAL
    assert week.missing_day_opens_ms == ()
    assert week.pending_dates == tuple(
        (date(2026, 11, 13) + timedelta(days=offset)).isoformat() for offset in range(3)
    )
    assert result.status is WeeklyStatus.PARTIAL_EDGES
    # 部分边缘不是确认输入，但也不冒充 history_gapped。
    with pytest.raises(IncompleteWeeklyInput) as excinfo:
        result.require_confirmation_input()
    assert excinfo.value.code == "weekly_no_complete_week"


def test_confirmation_requires_known_time_boundary():
    result = aggregate_weekly(_week_bars(MONDAY_2026_11_09), calendar=CRYPTO_24X7)
    assert result.boundary_supplied is False
    # 无边界时最后一组的缺失只能按待定处理（不能凭空断言缺口）。
    (week,) = result.weeks
    assert week.complete is True
    with pytest.raises(WeeklyBoundaryMissing):
        result.require_confirmation_input()


def test_empty_input_is_empty_status_and_refuses_confirmation():
    result = aggregate_weekly([], calendar=CRYPTO_24X7, closed_by_ms=MONDAY_2026_11_09)
    assert result.status is WeeklyStatus.EMPTY
    assert result.weeks == () and result.missing_weeks == ()
    with pytest.raises(IncompleteWeeklyInput) as excinfo:
        result.require_confirmation_input()
    assert excinfo.value.code == "weekly_input_empty"


def test_week_with_only_pending_bars_is_listed_not_silently_dropped():
    """最新一周只有未闭合日线：不产出 OHLC，但必须报出周起点（不能凭空消失）。"""
    closed_week = _week_bars(MONDAY_2026_11_09)
    pending_week_start = MONDAY_2026_11_09 + WEEK_MS
    pending_bars = [
        _bar(_ms(pending_week_start, offset), o="10", h="11", low="9", c="10", closed=False)
        for offset in range(2)
    ]
    result = aggregate_weekly(
        closed_week + pending_bars,
        calendar=CRYPTO_24X7,
        closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09),
    )
    assert [week.ts_open for week in result.weeks] == [MONDAY_2026_11_09]
    assert result.weeks[0].complete is True
    assert result.pending_week_opens_ms == (pending_week_start,)
    assert result.pending_week_dates == ("2026-11-16",)
    # 有输入但未定稿 ≠ 整周完全缺失：不得报 missing_weeks。
    assert result.missing_weeks == ()
    assert result.status is WeeklyStatus.READY


def test_pending_week_interleaved_between_published_weeks_is_a_sequence_break():
    """未定稿周夹在两个已发布周之间：序列中断，不得当作连续历史确认。"""
    before = _week_bars(MONDAY_2026_11_09)
    pending_start = MONDAY_2026_11_09 + WEEK_MS
    after = _week_bars(MONDAY_2026_11_09 + 2 * WEEK_MS, start_value=14)
    pending_bars = [
        _bar(_ms(pending_start, offset), o="10", h="11", low="9", c="10", closed=False)
        for offset in range(7)
    ]
    result = aggregate_weekly(
        before + pending_bars + after,
        calendar=CRYPTO_24X7,
        closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09 + 2 * WEEK_MS),
    )
    assert [week.ts_open for week in result.weeks] == [
        MONDAY_2026_11_09,
        MONDAY_2026_11_09 + 2 * WEEK_MS,
    ]
    assert result.pending_week_opens_ms == (pending_start,)
    assert result.status is WeeklyStatus.HISTORY_GAPPED
    assert "pending_week_interleaved" in result.gap_codes
    # 末端连续段只能取到最后一个已发布周，不能跨过中断接线。
    assert [week.ts_open for week in result.contiguous_complete_weeks()] == [
        MONDAY_2026_11_09 + 2 * WEEK_MS
    ]
    with pytest.raises(IncompleteWeeklyInput) as excinfo:
        result.require_confirmation_input()
    assert excinfo.value.code == "weekly_history_gapped"
    assert "pending_week_interleaved" in excinfo.value.gaps


def test_only_pending_input_is_partial_not_empty():
    pending_bars = [
        _bar(_ms(MONDAY_2026_11_09, offset), o="10", h="11", low="9", c="10", closed=False)
        for offset in range(3)
    ]
    result = aggregate_weekly(
        pending_bars, calendar=CRYPTO_24X7, closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09)
    )
    assert result.weeks == ()
    assert result.pending_week_opens_ms == (MONDAY_2026_11_09,)
    assert result.status is WeeklyStatus.PARTIAL_EDGES
    with pytest.raises(IncompleteWeeklyInput) as excinfo:
        result.require_confirmation_input()
    assert excinfo.value.code == "weekly_no_complete_week"
    # 缺「截至何时可知」的边界是更根本的问题：先报边界缺失。
    without_boundary = aggregate_weekly(pending_bars, calendar=CRYPTO_24X7)
    with pytest.raises(WeeklyBoundaryMissing):
        without_boundary.require_confirmation_input()


def test_leading_partial_week_is_not_reported_as_data_gap():
    """数据从周三开始：首周是覆盖边界（leading_partial），不是缺 2 天数据。"""
    bars = _week_bars(MONDAY_2026_11_09)[2:]
    result = aggregate_weekly(
        bars, calendar=CRYPTO_24X7, closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09)
    )
    (week,) = result.weeks
    assert week.complete is False
    assert week.incomplete_reason is IncompleteWeekReason.LEADING_PARTIAL
    assert week.missing_day_opens_ms == ()
    assert result.status is WeeklyStatus.PARTIAL_EDGES
    assert result.gap_codes == ("leading_partial",)


def test_internal_gap_outranks_leading_edge_for_the_first_week():
    """首周同时有覆盖起点和内部缺口时，内部缺口优先（不当成边缘截断吞掉）。"""
    bars = _week_bars(MONDAY_2026_11_09, skip=(5,))[2:]
    result = aggregate_weekly(
        bars, calendar=CRYPTO_24X7, closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09)
    )
    (week,) = result.weeks
    assert week.incomplete_reason is IncompleteWeekReason.MISSING_DAYS
    assert week.missing_day_opens_ms == (_ms(MONDAY_2026_11_09, 5),)
    assert result.status is WeeklyStatus.HISTORY_GAPPED


# ---------------------------------------------------------------------------
# 4. 跨年周 / 月末周 / 闰年边界
# ---------------------------------------------------------------------------


def test_cross_year_week_uses_monday_start_not_calendar_year():
    """2025-12-29 周一 → 周覆盖 12-29..01-04：跨年但只有一周，边界仍是周一。"""
    result = aggregate_weekly(
        _week_bars(MONDAY_2025_12_29),
        calendar=CRYPTO_24X7,
        closed_by_ms=_cutoff_after_week(MONDAY_2025_12_29),
    )
    (week,) = result.weeks
    assert week.ts_open == MONDAY_2025_12_29
    assert week.ts_close == MONDAY_2025_12_29 + WEEK_MS
    assert week.ts_close == 1767571200000  # 2026-01-05T00:00:00Z
    assert datetime.fromtimestamp(week.ts_open / 1000, tz=UTC).isoformat() == (
        "2025-12-29T00:00:00+00:00"
    )
    assert datetime.fromtimestamp(week.ts_close / 1000, tz=UTC).isoformat() == (
        "2026-01-05T00:00:00+00:00"
    )
    assert week.complete is True
    # 跨年周不会被拆成两个「半周」。
    assert week.bar_count == 7


def test_month_end_week_spans_two_months_without_splitting():
    """2026-03-30 周一 → 03-30..04-05 跨月；聚合不按自然月切分。"""
    result = aggregate_weekly(
        _week_bars(MONDAY_2026_03_30),
        calendar=CRYPTO_24X7,
        closed_by_ms=_cutoff_after_week(MONDAY_2026_03_30),
    )
    (week,) = result.weeks
    assert week.bar_count == 7
    first = datetime.fromtimestamp(week.ts_open / 1000, tz=UTC).date()
    last = datetime.fromtimestamp((week.ts_open + 6 * DAY_MS) / 1000, tz=UTC).date()
    assert (first.month, first.day) == (3, 30)
    assert (last.month, last.day) == (4, 5)
    assert week.complete is True


def test_leap_year_february_week_includes_feb_29():
    """2028-02-21 周一 → 02-21..02-27；02-28 周含闰日 02-29，仍是 7 天。"""
    first_week = _week_bars(MONDAY_2028_02_21, start_value=0)
    second_week = _week_bars(MONDAY_2028_02_21 + WEEK_MS, start_value=7)
    result = aggregate_weekly(
        first_week + second_week,
        calendar=CRYPTO_24X7,
        closed_by_ms=_cutoff_after_week(MONDAY_2028_02_21 + WEEK_MS),
    )
    assert [week.bar_count for week in result.weeks] == [7, 7]
    assert all(week.complete for week in result.weeks)
    feb29 = datetime(2028, 2, 29, tzinfo=UTC)
    assert any(
        datetime.fromtimestamp(week.ts_open / 1000, tz=UTC)
        <= feb29
        < datetime.fromtimestamp(week.ts_close / 1000, tz=UTC)
        for week in result.weeks
    )
    # 跨年/闰年不改变「缺一日整周不完整」：闰年周缺 02-29 同样失效。
    gapped = aggregate_weekly(
        _week_bars(MONDAY_2028_02_21 + WEEK_MS, skip=(1,)),
        calendar=CRYPTO_24X7,
        closed_by_ms=_cutoff_after_week(MONDAY_2028_02_21 + WEEK_MS),
    )
    (week,) = gapped.weeks
    assert week.missing_dates == ("2028-02-29",)
    assert week.complete is False


# ---------------------------------------------------------------------------
# 5. 日历接口：crypto-24x7 真实可用 / traditional 明确未接入
# ---------------------------------------------------------------------------


def test_crypto_calendar_satisfies_protocol_and_declares_7_day_weeks():
    assert isinstance(CRYPTO_24X7, TradingCalendar)
    assert isinstance(Crypto24x7Calendar(), TradingCalendar)
    assert CRYPTO_24X7.calendar_id == CALENDAR_CRYPTO_24X7 == "crypto-24x7"
    availability = CRYPTO_24X7.availability
    assert isinstance(availability, CalendarAvailability)
    assert availability.state is AvailabilityState.READY
    assert availability.usable is True
    # 每一天都是交易日；一周期望 7 根日线；单日期望 1 根。
    for day in (date(2026, 11, 16), date(2026, 1, 1), date(2026, 12, 25)):
        assert CRYPTO_24X7.is_trading_day(day) is True
        assert CRYPTO_24X7.expected_bar_count("1d", start=day) == 1
    assert CRYPTO_24X7.expected_bar_count("1w", start=date(2026, 11, 12)) == 7
    with pytest.raises(ValueError):
        CRYPTO_24X7.expected_bar_count("4h", start=date(2026, 11, 12))
    with pytest.raises(TypeError):
        CRYPTO_24X7.is_trading_day(datetime(2026, 11, 16, tzinfo=UTC))  # 只收 date


def test_traditional_calendar_declares_not_applicable_instead_of_faking_holidays():
    availability = TRADITIONAL.availability
    assert TRADITIONAL.calendar_id == CALENDAR_TRADITIONAL_UNVERIFIED
    assert availability.state is AvailabilityState.NOT_APPLICABLE
    assert availability.usable is False
    assert availability.reason_code == REASON_TRADITIONAL_NOT_INTEGRATED
    assert "not integrated" in availability.detail
    assert "W0-A" in availability.evidence
    # 不抛异常的查询入口给前端渲染「日历未接入」。
    assert calendar_availability(CALENDAR_TRADITIONAL_UNVERIFIED) == availability


@pytest.mark.parametrize(
    ("call", "method"),
    [
        (lambda cal: cal.is_trading_day(date(2026, 11, 16)), "is_trading_day"),
        (lambda cal: cal.expected_bar_count("1w", start=date(2026, 11, 16)), "expected_bar_count"),
        (lambda cal: cal.aggregate_weekly([]), "aggregate_weekly"),
    ],
)
def test_traditional_calendar_refuses_every_operation(call, method):
    with pytest.raises(CalendarNotIntegratedError) as excinfo:
        call(TRADITIONAL)
    error = excinfo.value
    assert error.calendar_id == CALENDAR_TRADITIONAL_UNVERIFIED
    assert error.reason_code == REASON_TRADITIONAL_NOT_INTEGRATED
    assert error.availability is AvailabilityState.NOT_APPLICABLE
    assert method in str(error)
    # 明确不可用，不存在「有默认值但没告诉调用方」的路径。
    assert isinstance(error, ValueError)


def test_traditional_calendar_cannot_be_used_as_weekly_aggregation_input():
    """即使传入日线，traditional 聚合也必须报未接入，不得按 7×24 或周末规则算出周K。"""
    bars = _week_bars(MONDAY_2026_11_09)
    with pytest.raises(CalendarNotIntegratedError):
        TRADITIONAL.aggregate_weekly(bars, closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09))
    with pytest.raises(CalendarNotIntegratedError):
        aggregate_weekly(
            bars, calendar=TRADITIONAL, closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09)
        )


def test_calendar_registry_resolves_only_registered_ids():
    assert resolve_calendar("crypto-24x7") is CRYPTO_24X7
    assert resolve_calendar("traditional-unverified") is TRADITIONAL
    assert require_verified_calendar("crypto-24x7") is CRYPTO_24X7
    with pytest.raises(CalendarNotIntegratedError) as excinfo:
        require_verified_calendar("traditional-unverified")
    assert excinfo.value.reason_code == REASON_TRADITIONAL_NOT_INTEGRATED
    with pytest.raises(CalendarNotIntegratedError) as excinfo:
        resolve_calendar("nyse")
    assert excinfo.value.availability is AvailabilityState.UNAVAILABLE
    assert "not registered" in str(excinfo.value)
    assert calendar_availability("nyse").state is AvailabilityState.UNAVAILABLE


def test_calendar_must_be_self_consistent_between_day_checks_and_bar_count():
    """协议自洽守卫：日历自己声明的 1w 期望根数与逐日判定必须一致。"""

    class InconsistentCalendar(Crypto24x7Calendar):
        def expected_bar_count(self, period: str, *, start: date | None = None) -> int:
            return 5  # 谎报：逐日判定给出 7

    bars = _week_bars(MONDAY_2026_11_09)
    with pytest.raises(CalendarContractError):
        aggregate_weekly(
            bars,
            calendar=InconsistentCalendar(),
            closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09),
        )


def test_calendar_with_holidays_treats_closed_days_as_expected_absence():
    """未来真实交易所日历的接法：周内假日不算缺口（协议已支持，无需改聚合）。"""

    class SixDayCalendar(Crypto24x7Calendar):
        calendar_id = "test-six-day"

        def is_trading_day(self, day: date) -> bool:
            return day.weekday() != 6  # 周日休市

        def expected_bar_count(self, period: str, *, start: date | None = None) -> int:
            if period == "1d":
                return 1 if self.is_trading_day(start) else 0
            if period != "1w" or start is None:
                raise ValueError("unsupported period")
            monday = start - timedelta(days=start.weekday())
            return sum(
                1 for offset in range(7) if self.is_trading_day(monday + timedelta(days=offset))
            )

    calendar = SixDayCalendar()
    bars = [
        bar for bar in _week_bars(MONDAY_2026_11_09) if bar.ts_open != _ms(MONDAY_2026_11_09, 6)
    ]
    result = aggregate_weekly(
        bars, calendar=calendar, closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09)
    )
    (week,) = result.weeks
    assert week.expected_bar_count == 6
    assert week.bar_count == 6
    assert week.complete is True  # 休市日缺席不是缺口
    assert week.missing_day_opens_ms == ()
    assert result.require_confirmation_input()[0].ts_open == MONDAY_2026_11_09
    # 同一周若把休市日也塞进日线，属于日历外数据：明确拒绝而不是静默丢弃。
    with pytest.raises(ValueError, match="daily_bar_outside_calendar"):
        aggregate_weekly(
            _week_bars(MONDAY_2026_11_09),
            calendar=calendar,
            closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09),
        )


def test_weekly_bar_and_aggregation_reject_contradictory_states():
    bar = _bar(_ms(MONDAY_2026_11_09, 0), o="10", h="11", low="9", c="10")
    with pytest.raises(ValueError):
        WeeklyBar(
            ts_open=MONDAY_2026_11_09 + DAY_MS,  # 非周一
            ts_close=MONDAY_2026_11_09 + DAY_MS + WEEK_MS,
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            volume=bar.volume,
            quote_volume=bar.quote_volume,
            bar_count=7,
            expected_bar_count=7,
            calendar_id=CALENDAR_CRYPTO_24X7,
        )
    with pytest.raises(ValueError):
        # complete（reason=None）却上报缺口日：自相矛盾状态必须拒绝。
        WeeklyBar(
            ts_open=MONDAY_2026_11_09,
            ts_close=MONDAY_2026_11_09 + WEEK_MS,
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            volume=bar.volume,
            quote_volume=bar.quote_volume,
            bar_count=6,
            expected_bar_count=7,
            calendar_id=CALENDAR_CRYPTO_24X7,
            missing_day_opens_ms=(_ms(MONDAY_2026_11_09, 6),),
        )
    with pytest.raises(ValueError):
        MissingWeek(
            ts_open=MONDAY_2026_11_09,
            ts_close=MONDAY_2026_11_09 + WEEK_MS,
            calendar_id=CALENDAR_CRYPTO_24X7,
            trading_day_opens_ms=(_ms(MONDAY_2026_11_09, 12),),  # 周外
        )


def test_duplicate_daily_bars_are_refused_not_deduplicated():
    bars = _week_bars(MONDAY_2026_11_09)
    with pytest.raises(ValueError, match="duplicate_daily_bar"):
        aggregate_weekly(bars + [bars[0]], calendar=CRYPTO_24X7)
    with pytest.raises(TypeError):
        aggregate_weekly([{"ts_open": bars[0].ts_open}], calendar=CRYPTO_24X7)  # 非 DailyBar


def test_research_archive_candle_adapter_matches_direct_construction():
    from app.schemas.research import ResearchCandle

    candle = ResearchCandle(
        ts_open=MONDAY_2026_11_09,
        open="100",
        high="102",
        low="99",
        close="101",
        volume="1.5",
        quote_volume="150",
        closed=True,
    )
    adapted = daily_bar_from_research_candle(candle)
    assert adapted == DailyBar(
        ts_open=MONDAY_2026_11_09,
        open=D("100"),
        high=D("102"),
        low=D("99"),
        close=D("101"),
        volume=D("1.5"),
        quote_volume=D("150"),
        closed=True,
    )
    with pytest.raises(TypeError):
        daily_bar_from_research_candle(object())


# ---------------------------------------------------------------------------
# 6. 单位与乘数校验：缺乘数时 RVOL / AVWAP 不可用
# ---------------------------------------------------------------------------


def test_missing_multiplier_makes_rvol_and_avwap_unavailable_with_reason():
    """W0-A M1：multiplier=0 是未登记哨兵，绝不按 1 处理。"""
    caliber = assess_volume_caliber(_series("contracts"), _instrument("0"))
    assert isinstance(caliber, VolumeCaliber)
    assert caliber.multiplier == D("0")
    assert caliber.rvol_available is False
    assert caliber.avwap_available is False
    assert caliber.quantity_verified is False
    assert caliber.rvol_reason == REASON_MULTIPLIER_MISSING
    assert caliber.avwap_reason == REASON_MULTIPLIER_MISSING
    assert caliber.quantity_reason == REASON_MULTIPLIER_MISSING
    assert caliber.availability("rvol20") is AvailabilityState.UNAVAILABLE
    assert caliber.availability("avwap") is AvailabilityState.UNAVAILABLE
    with pytest.raises(VolumeCaliberUnavailable) as excinfo:
        caliber.require_rvol()
    assert excinfo.value.metric == "rvol20"
    assert excinfo.value.reason == REASON_MULTIPLIER_MISSING
    with pytest.raises(VolumeCaliberUnavailable):
        caliber.require_avwap()
    with pytest.raises(VolumeCaliberUnavailable):
        caliber.require_avwap(approximate=True)


def test_verified_contract_multiplier_enables_rvol_and_avwap():
    caliber = assess_volume_caliber(_series("contracts"), _instrument("0.01"))
    assert caliber.multiplier == D("0.01")
    assert caliber.rvol_available is True
    assert caliber.avwap_available is True
    assert caliber.availability("rvol20") is AvailabilityState.READY
    assert caliber.quantity_verified is True
    assert caliber.require_rvol() is None
    assert caliber.require_avwap() is None
    assert any("verified" in note for note in caliber.notes)


def test_base_quantity_units_require_multiplier_one():
    """coins/shares 已是标的数量：multiplier=1 一致；!=1 是两处声明互相矛盾。"""
    ok = assess_volume_caliber(_series("coins"), _instrument("1"))
    assert ok.rvol_available is True and ok.avwap_available is True
    contradictory = assess_volume_caliber(_series("coins"), _instrument("0.01"))
    assert contradictory.rvol_available is False
    assert contradictory.quantity_reason == REASON_VOLUME_UNIT_MULTIPLIER_MISMATCH
    with pytest.raises(VolumeCaliberUnavailable):
        contradictory.require_rvol()
    shares = assess_volume_caliber(
        _series("shares", instrument_id="spy-us"),
        _instrument("1", instrument_id="spy-us"),
    )
    assert shares.volume_unit == "shares" and shares.rvol_available is True


def test_currency_notional_volume_allows_rvol_but_not_exact_avwap():
    """A01：无可核验成交量的指数/现货代理不强行计算真实 VWAP。"""
    caliber = assess_volume_caliber(_series("currency"), _instrument("1"))
    assert caliber.rvol_available is True
    assert caliber.avwap_available is False
    assert caliber.avwap_reason == REASON_NOT_BASE_QUANTITY
    assert caliber.avwap_approximate_available is True
    assert caliber.quantity_verified is False
    assert caliber.availability("avwap") is AvailabilityState.UNAVAILABLE
    with pytest.raises(VolumeCaliberUnavailable) as excinfo:
        caliber.require_avwap()
    assert excinfo.value.metric == "avwap"
    assert caliber.require_avwap(approximate=True) is None


def test_volume_caliber_refuses_cross_identity_and_invalid_units():
    with pytest.raises(IdentityMismatchError):
        assess_volume_caliber(_series("coins"), _instrument("1", instrument_id="eth-usdt-perp"))
    with pytest.raises(VolumeCaliberError) as excinfo:
        assess_volume_caliber(
            Series(
                series_id="bad:1d:trade:okx",
                instrument_id="btc-usdt-perp",
                bar_interval="1d",
                session="24x7",
                price_basis="trade",
                volume_unit="USD",  # 货币不是成交量单位（G-D01 单位反例）
                provider="okx",
            ),
            _instrument("1"),
        )
    assert "volume_unit" in str(excinfo.value)
    with pytest.raises(TypeError):
        assess_volume_caliber({"volume_unit": "coins"}, _instrument("1"))


def test_weekly_volume_publishability_follows_caliber():
    bars = _week_bars(MONDAY_2026_11_09)
    cutoff = _cutoff_after_week(MONDAY_2026_11_09)
    bare = aggregate_weekly(bars, calendar=CRYPTO_24X7, closed_by_ms=cutoff)
    assert bare.volume_publishable is False
    assert bare.volume_publish_reason == "volume_caliber_not_supplied"
    unverified = aggregate_weekly(
        bars,
        calendar=CRYPTO_24X7,
        closed_by_ms=cutoff,
        volume_caliber=assess_volume_caliber(_series("contracts"), _instrument("0")),
    )
    assert unverified.volume_publishable is False
    assert unverified.volume_publish_reason == REASON_MULTIPLIER_MISSING
    verified = aggregate_weekly(
        bars,
        calendar=CRYPTO_24X7,
        closed_by_ms=cutoff,
        volume_caliber=assess_volume_caliber(_series("contracts"), _instrument("0.01")),
    )
    assert verified.volume_publishable is True
    assert verified.volume_publish_reason is None
    # 周 OHLC 本身不受量能口径影响：量能不可发布 ≠ 价格不可展示。
    assert verified.weeks[0].close == unverified.weeks[0].close == D("107")


def test_aggregation_exposes_identity_and_series_level_contiguity():
    weeks = [
        _week_bars(MONDAY_2026_11_09 + index * WEEK_MS, start_value=index * 7) for index in range(4)
    ]
    bars = [bar for week in weeks for bar in week]
    result = aggregate_weekly(
        bars,
        calendar=CRYPTO_24X7,
        closed_by_ms=_cutoff_after_week(MONDAY_2026_11_09 + 3 * WEEK_MS),
    )
    assert isinstance(result, WeeklyAggregation)
    assert result.calendar_id == CALENDAR_CRYPTO_24X7
    assert len(result.weeks) == 4
    assert result.status is WeeklyStatus.READY
    assert len(result.contiguous_complete_weeks()) == 4
    # 周 close 就是每周末根日线的 close（手算：100 + index*7 + 6 + 1）。
    assert [week.close for week in result.weeks] == [D(107), D(114), D(121), D(128)]


def test_aggregate_weekly_requires_calendar_protocol_object():
    bars = _week_bars(MONDAY_2026_11_09)
    with pytest.raises(TypeError):
        aggregate_weekly(bars, calendar=object())  # noqa: B017  # 非协议对象
    with pytest.raises(TypeError):
        aggregate_weekly(bars, calendar=CRYPTO_24X7, closed_by_ms="2026-11-16")
    with pytest.raises(ValueError):
        aggregate_weekly(bars, calendar=CRYPTO_24X7, closed_by_ms=-1)
