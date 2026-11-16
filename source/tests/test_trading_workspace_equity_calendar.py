"""W4-A / P08.1-P08.2 测试：NYSE 交易日历（G-D01 / G-D02 / G-D06 / G-X1）。

覆盖任务卡验收项与 W0-A 缺口：
- 协议复用：``NYSECalendar`` 结构上满足 ``series_publication.TradingCalendar``，
  周聚合直接走共享 ``aggregate_weekly``（不另建第二套周口径/第二套协议）；
- 登记表纪律：2026/2027/2028 逐项来自 NYSE 官方日历（来源 + 取回日期 + 核验状态）；
  2025 及更早、2029 及更晚**未登记**，日级判定与周聚合一律 ``CalendarNotIntegratedError``，
  不退化成「每周 5 天」；
- 假日：2028-01-01 为周六、官方不观察元旦 → 2027-12-31 正常交易；2026-07-03 观察 07-04；
- 半日：感恩节次日/平安夜 13:00 ET 收盘，仍算 1 个交易日、1 根日线，**不是数据缺口**；
  半日周 ``expected_bar_count('1w') == 4``，完整聚合且可作正式确认输入；
- 夏令时：EST 14:30—21:00Z / EDT 13:30—20:00Z；切换周前后逐日核验；
  所有交易日的会话端点都落在同一 UTC 日期内（``DailyBar`` 日对齐的前提）；
- 跨年周：2026-12-28..2027-01-03（含 2027-01-01 假日）期望 4 天、可完整聚合；
  跨入未登记年份（2025-12-29..2026-01-04）明确拒绝，不产生「5 天周」假周K；
- 缺口 vs 休市：``daily_coverage`` 六类互斥并集恰好覆盖区间；休市缺席不进 missing；
- 非完整周不得正式确认：真缺一个交易日 → HISTORY_GAPPED 且 ``require_confirmation_input`` raise；
- 与 CRYPTO 的口径对照：同一批 4 根日线在 crypto-24x7 下是缺口、在 NYSE 下是完整周，
  证明「假日不算缺口」由日历驱动，且 CRYPTO 行为未被改动；
- 换月：``contract_roll_schedule()`` 只返回 ``not_implemented`` 占位，不编造日期。
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import pytest

from app.schemas.trading_workspace import AvailabilityState
from app.services.trading_workspace.equity_calendar import (
    CALENDAR_DATA_RETRIEVED_ON,
    CALENDAR_NYSE_US,
    EARLY_CLOSE_ET,
    EQUITY_CALENDAR_REGISTRY,
    EQUITY_RULE_NOTES,
    EXCHANGE_TIMEZONE,
    NYSE_CALENDAR_SOURCE_URL,
    NYSE_REGISTERED_YEARS,
    NYSE_US,
    REASON_BAR_BEYOND_BOUNDARY,
    REASON_BAR_ON_CLOSED_DAY,
    REASON_CONTRACT_ROLL_NOT_IMPLEMENTED,
    REASON_EQUITY_YEAR_NOT_REGISTERED,
    REASON_EQUITY_YEAR_UNVERIFIED,
    REASON_MISSING_TRADING_DAY,
    REASON_PENDING_TRADING_DAY,
    REGULAR_CLOSE_ET,
    REGULAR_OPEN_ET,
    CalendarVerification,
    CalendarYearRegistration,
    ContractRollStatus,
    EarlyClose,
    EquitySession,
    Holiday,
    NYSECalendar,
    contract_roll_schedule,
    daily_bar_dates,
    equity_calendar_availability,
    require_equity_calendar,
    resolve_equity_calendar,
)
from app.services.trading_workspace.series_publication import (
    CALENDAR_CRYPTO_24X7,
    CRYPTO_24X7,
    DAY_MS,
    WEEK_MS,
    CalendarContractError,
    CalendarNotIntegratedError,
    DailyBar,
    IncompleteWeeklyInput,
    IncompleteWeekReason,
    TradingCalendar,
    WeeklyStatus,
    aggregate_weekly,
)

D = Decimal
UTC = timezone.utc

# 2026-11-23 是周一；该周含感恩节（11-26 休市）与次日半日（11-27 13:00 收盘）。
MONDAY_2026_11_23 = 1795392000000
# 2026-11-09 是周一；该周 5 个交易日、没有假日（对照基线）。
MONDAY_2026_11_09 = 1794182400000
# 2026-12-21 是周一；该周 12-25 圣诞休市。
MONDAY_2026_12_21 = 1797811200000
# 2026-12-28 是周一；该周跨年，2027-01-01 休市。
MONDAY_2026_12_28 = 1798416000000
# 2025-12-29 是周一；该周跨入 2026，但 2025 未登记。
MONDAY_2025_12_29 = 1766966400000
# 2028-07-03 是周一；该周 07-04 休市、07-03 为半日（EDT 17:00Z 收盘）。
MONDAY_2028_07_03 = 1846195200000


def _ms(monday: int, offset: int) -> int:
    return monday + offset * DAY_MS


def _bar(
    ts_open: int,
    *,
    o: str = "100",
    h: str = "105",
    low: str = "95",
    c: str = "101",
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


def _bars_for(days: tuple[date, ...], *, volume: str = "1") -> list[DailyBar]:
    """按日期构造可手算日线：第 i 天价格 100+i，量固定。"""
    stamps = [int((datetime.combine(day, time(0), tzinfo=UTC)).timestamp() * 1000) for day in days]
    return [
        _bar(
            ts,
            o=str(100 + index),
            h=str(107 + index),
            low=str(93 + index),
            c=str(101 + index),
            volume=volume,
            quote_volume=volume,
        )
        for index, ts in enumerate(stamps)
    ]


def _utc(day: date) -> int:
    return int(datetime.combine(day, time(0), tzinfo=UTC).timestamp() * 1000)


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# 1. 协议复用：不得另建协议或第二套周口径
# ---------------------------------------------------------------------------


def test_nyse_calendar_satisfies_the_shared_trading_calendar_protocol():
    assert isinstance(NYSE_US, TradingCalendar)  # runtime_checkable 结构检查
    assert NYSE_US.calendar_id == CALENDAR_NYSE_US == "nyse-us"
    assert NYSE_US.availability.calendar_id == CALENDAR_NYSE_US
    # 不是 traditional-unverified 冒充，也不是 crypto-24x7 改名。
    assert CALENDAR_NYSE_US not in {"traditional-unverified", CALENDAR_CRYPTO_24X7}


def test_week_aggregation_is_delegated_to_the_shared_aggregator():
    """同一批日线经两份入口（方法 / 共享函数）必须逐字段一致。"""
    days = (date(2026, 11, 9), date(2026, 11, 10), date(2026, 11, 11), date(2026, 11, 12))
    bars = _bars_for(days)
    cutoff = MONDAY_2026_11_09 + WEEK_MS
    via_method = NYSE_US.aggregate_weekly(bars, closed_by_ms=cutoff)
    via_function = aggregate_weekly(bars, calendar=NYSE_US, closed_by_ms=cutoff)
    assert via_method.weeks == via_function.weeks
    assert via_method.calendar_id == NYSE_US.calendar_id == CALENDAR_NYSE_US


def test_equity_registry_does_not_silently_accept_crypto_calendar_ids():
    """传统资产注册表不返回默认日历顶替；crypto 的 id 不会在这里被「兼容」。"""
    assert resolve_equity_calendar(CALENDAR_NYSE_US) is NYSE_US
    assert require_equity_calendar(CALENDAR_NYSE_US) is NYSE_US
    with pytest.raises(CalendarNotIntegratedError) as excinfo:
        resolve_equity_calendar(CALENDAR_CRYPTO_24X7)
    assert excinfo.value.reason_code == "calendar_not_registered"
    assert equity_calendar_availability("nyse-lse").state is AvailabilityState.UNAVAILABLE
    # 注册表不可被运行时改写。
    with pytest.raises(TypeError):
        EQUITY_CALENDAR_REGISTRY["nyse-us"] = CRYPTO_24X7  # type: ignore[index]


def test_rule_notes_document_every_normative_rule():
    for key in (
        "registry_discipline",
        "weekend_rule",
        "unregistered_year",
        "half_day",
        "dst",
        "week_aggregation",
        "gap_vs_closure",
        "known_time_boundary",
        "contract_roll",
    ):
        assert EQUITY_RULE_NOTES[key].strip()


# ---------------------------------------------------------------------------
# 2. 登记表：来源、有效期、核验状态（G-D01）
# ---------------------------------------------------------------------------


def test_registered_years_carry_official_source_and_verification_status():
    assert NYSE_REGISTERED_YEARS == NYSE_US.years
    assert NYSE_US.registered_years == (2026, 2027, 2028)
    for registration in NYSE_REGISTERED_YEARS:
        assert registration.source_url == NYSE_CALENDAR_SOURCE_URL
        assert registration.retrieved_on == CALENDAR_DATA_RETRIEVED_ON
        assert registration.verification is CalendarVerification.OFFICIAL_SOURCE_VERIFIED
        assert registration.is_verified is True
        assert registration.effective_from == date(registration.year, 1, 1)
        assert registration.effective_through == date(registration.year, 12, 31)
        assert registration.source_label.strip()
        # 每个已登记年份都必须是「显式列举」，不是按年循环生成的占位。
        assert registration.holidays
    assert NYSE_US.unverified_years == ()
    # 覆盖窗口 = 首个/末个已登记年份的整年，不外推。
    assert NYSE_US.coverage_window == (date(2026, 1, 1), date(2028, 12, 31))
    assert NYSE_US.availability.state is AvailabilityState.READY
    assert NYSE_US.availability.reason_code is None
    assert "2026" in NYSE_US.availability.evidence
    assert EXCHANGE_TIMEZONE == "America/New_York"


def test_year_availability_reports_each_year_without_raising():
    """逐年前端提示：已登记年 ready，未登记年 unavailable + reason_code。"""
    assert NYSE_US.year_availability(2026).state is AvailabilityState.READY
    assert NYSE_US.year_availability(2026).reason_code is None
    assert "10 holidays" in NYSE_US.year_availability(2026).detail
    assert "2 early closes" in NYSE_US.year_availability(2026).detail
    for year in (2025, 2029):
        availability = NYSE_US.year_availability(year)
        assert availability.state is AvailabilityState.UNAVAILABLE
        assert availability.reason_code == REASON_EQUITY_YEAR_NOT_REGISTERED
        assert str(year) in availability.detail
        assert NYSE_CALENDAR_SOURCE_URL in availability.evidence
    assert NYSE_US.year_availability(2028).state is AvailabilityState.READY
    assert "9 holidays" in NYSE_US.year_availability(2028).detail


@pytest.mark.parametrize("year", [2025, 2024, 2019, 2029, 2030])
def test_unregistered_years_are_refused_instead_of_extrapolated(year):
    """未登记年份：日级判定 / 周期望 / 会话 / 覆盖全部 raise（不按 5 天兜底）。"""
    day = date(year, 6, 1)
    assert NYSE_US.covers(day) is False
    with pytest.raises(CalendarNotIntegratedError) as excinfo:
        NYSE_US.is_trading_day(day)
    error = excinfo.value
    assert error.calendar_id == CALENDAR_NYSE_US
    assert error.reason_code == REASON_EQUITY_YEAR_NOT_REGISTERED
    assert error.availability is AvailabilityState.UNAVAILABLE
    assert str(year) in str(error)
    with pytest.raises(CalendarNotIntegratedError):
        NYSE_US.expected_bar_count("1d", start=day)
    with pytest.raises(CalendarNotIntegratedError):
        NYSE_US.expected_bar_count("1w", start=day)
    with pytest.raises(CalendarNotIntegratedError):
        NYSE_US.session(day)
    with pytest.raises(CalendarNotIntegratedError):
        NYSE_US.daily_coverage(start=day, end=day, bar_days=())


def test_unregistered_year_refuses_weekly_aggregation_instead_of_inventing_a_week():
    """跨入 2025 的周不得聚合出「5 天完整周」——直接拒绝整周。"""
    bars = [_bar(MONDAY_2025_12_29 + offset * DAY_MS) for offset in range(4)]
    with pytest.raises(CalendarNotIntegratedError) as excinfo:
        NYSE_US.aggregate_weekly(bars, closed_by_ms=MONDAY_2025_12_29 + WEEK_MS)
    assert excinfo.value.reason_code == REASON_EQUITY_YEAR_NOT_REGISTERED
    # 2026-01-01 所在的周一就是 2025-12-29：周期望同样拒绝，而不是给出 4 或 5。
    with pytest.raises(CalendarNotIntegratedError):
        NYSE_US.expected_bar_count("1w", start=date(2026, 1, 1))


def test_registered_but_unverified_year_is_refused_and_declared():
    unverified = CalendarYearRegistration(
        year=2029,
        source_label="placeholder draft, not reviewed",
        source_url=NYSE_CALENDAR_SOURCE_URL,
        retrieved_on=CALENDAR_DATA_RETRIEVED_ON,
        verification=CalendarVerification.OFFICIAL_SOURCE_UNREVIEWED,
        holidays=(Holiday(date(2029, 1, 1), "New Year's Day"),),
    )
    calendar = NYSECalendar(years=NYSE_US.years + (unverified,))
    assert calendar.unverified_years == (2029,)
    assert calendar.availability.state is AvailabilityState.READY  # 仍有已核验年份可用
    assert "2029" in calendar.availability.detail
    with pytest.raises(CalendarNotIntegratedError) as excinfo:
        calendar.is_trading_day(date(2029, 1, 2))
    assert excinfo.value.reason_code == REASON_EQUITY_YEAR_UNVERIFIED

    # 全部年份都未核验时，整体可用态直接降为 unavailable（前端显示「未核验」）。
    only_unverified = NYSECalendar(years=(unverified,))
    assert only_unverified.availability.state is AvailabilityState.UNAVAILABLE
    assert only_unverified.availability.reason_code == REASON_EQUITY_YEAR_UNVERIFIED


def test_registry_rejects_weekend_holidays_duplicates_and_unordered_tables():
    with pytest.raises(CalendarContractError):
        # 2027-01-02 是周六：NYSE 会把这种节日挪到工作日，登记原日期就是错的。
        Holiday(date(2027, 1, 2), "New Year's Day")
    with pytest.raises(CalendarContractError):
        Holiday(date(2026, 1, 1), "  ")
    with pytest.raises(CalendarContractError):
        EarlyClose(date(2026, 11, 28), "weekend half day")
    with pytest.raises(CalendarContractError):
        # 半日必须早于常规收盘。
        EarlyClose(date(2026, 11, 27), "not a half day", close_et=time(16, 0))
    with pytest.raises(CalendarContractError):
        CalendarYearRegistration(
            year=2026,
            source_label="dup",
            source_url=NYSE_CALENDAR_SOURCE_URL,
            retrieved_on=CALENDAR_DATA_RETRIEVED_ON,
            verification=CalendarVerification.OFFICIAL_SOURCE_VERIFIED,
            holidays=(
                Holiday(date(2026, 1, 1), "New Year's Day"),
                Holiday(date(2026, 1, 1), "New Year's Day"),
            ),
        )
    with pytest.raises(CalendarContractError):
        CalendarYearRegistration(
            year=2026,
            source_label="unordered",
            source_url=NYSE_CALENDAR_SOURCE_URL,
            retrieved_on=CALENDAR_DATA_RETRIEVED_ON,
            verification=CalendarVerification.OFFICIAL_SOURCE_VERIFIED,
            holidays=(
                Holiday(date(2026, 5, 25), "Memorial Day"),
                Holiday(date(2026, 1, 1), "New Year's Day"),
            ),
        )
    with pytest.raises(CalendarContractError):
        # 同一天既全日休市又半日：自相矛盾。
        CalendarYearRegistration(
            year=2026,
            source_label="overlap",
            source_url=NYSE_CALENDAR_SOURCE_URL,
            retrieved_on=CALENDAR_DATA_RETRIEVED_ON,
            verification=CalendarVerification.OFFICIAL_SOURCE_VERIFIED,
            holidays=(Holiday(date(2026, 11, 27), "Day after Thanksgiving"),),
            early_closes=(EarlyClose(date(2026, 11, 27), "Day after Thanksgiving"),),
        )
    with pytest.raises(CalendarContractError):
        # 假日不属于该年：登记错年份必须暴露。
        CalendarYearRegistration(
            year=2026,
            source_label="wrong year",
            source_url=NYSE_CALENDAR_SOURCE_URL,
            retrieved_on=CALENDAR_DATA_RETRIEVED_ON,
            verification=CalendarVerification.OFFICIAL_SOURCE_VERIFIED,
            holidays=(Holiday(date(2027, 1, 1), "New Year's Day"),),
        )
    with pytest.raises(CalendarContractError):
        NYSECalendar(years=(NYSE_REGISTERED_YEARS[0], NYSE_REGISTERED_YEARS[0]))


# ---------------------------------------------------------------------------
# 3. 交易日真值：假日 / 周末 / 观察日移位（G-D02）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2026, 1, 1), False),  # New Year's Day（周四）
        (date(2026, 1, 2), True),
        (date(2026, 1, 19), False),  # MLK
        (date(2026, 2, 16), False),  # Washington's Birthday
        (date(2026, 4, 3), False),  # Good Friday
        (date(2026, 5, 25), False),  # Memorial Day
        (date(2026, 6, 19), False),  # Juneteenth
        (date(2026, 7, 2), True),  # 独立日前一天正常交易
        (date(2026, 7, 3), False),  # 观察 07-04（周六）
        (date(2026, 9, 7), False),  # Labor Day
        (date(2026, 11, 26), False),  # Thanksgiving
        (date(2026, 11, 27), True),  # 半日，仍是交易日
        (date(2026, 12, 24), True),  # 平安夜半日
        (date(2026, 12, 25), False),  # Christmas
        (date(2026, 12, 28), True),
        (date(2026, 11, 21), False),  # 周六
        (date(2026, 11, 22), False),  # 周日
    ],
)
def test_2026_trading_day_truth_table(day, expected):
    assert NYSE_US.is_trading_day(day) is expected


def test_2028_new_year_is_not_observed_on_a_weekend():
    """2028-01-01 为周六，NYSE 官方不观察元旦：前一天 2027-12-31 正常交易。

    这是「按年登记」而非「每年固定假日」的关键反例：若按规则外推，会误把
    2027-12-31 标成休市、并凭空多出一个 2027-12-31 的假日。
    """
    assert date(2028, 1, 1).weekday() == 5
    assert NYSE_US.is_trading_day(date(2027, 12, 31)) is True
    assert NYSE_US.is_trading_day(date(2028, 1, 1)) is False  # 周六
    assert NYSE_US.is_trading_day(date(2028, 1, 3)) is True
    names = {holiday.name for holiday in NYSE_US.registered_holidays(2028)}
    assert not any("New Year" in name for name in names)
    # 2027 的圣诞观察在 12-24（12-25 是周六）。
    observed = {
        holiday.observed_for
        for holiday in NYSE_US.registered_holidays(2027)
        if holiday.observed_for
    }
    assert date(2027, 12, 25) in observed
    assert NYSE_US.is_trading_day(date(2027, 12, 24)) is False


def test_weekly_expected_bar_count_follows_registered_holidays():
    assert NYSE_US.expected_bar_count("1w", start=date(2026, 11, 9)) == 5  # 无假日周
    assert NYSE_US.expected_bar_count("1w", start=date(2026, 11, 23)) == 4  # 感恩节
    assert NYSE_US.expected_bar_count("1w", start=date(2026, 12, 21)) == 4  # 圣诞
    assert NYSE_US.expected_bar_count("1w", start=date(2027, 6, 14)) == 4  # Juneteenth 观察
    # 07-04 是周日，观察日落在 07-05（下周一）：本周仍是 5 天，下一周才是 4 天。
    assert NYSE_US.expected_bar_count("1w", start=date(2027, 6, 28)) == 5
    assert NYSE_US.expected_bar_count("1w", start=date(2027, 7, 5)) == 4
    # 半日不减少期望根数：2026-11-27 仍是 1 天。
    assert NYSE_US.expected_bar_count("1d", start=date(2026, 11, 27)) == 1
    assert NYSE_US.expected_bar_count("1d", start=date(2026, 11, 26)) == 0
    assert NYSE_US.expected_bar_count("1d", start=date(2026, 11, 21)) == 0
    with pytest.raises(ValueError):
        NYSE_US.expected_bar_count("4h", start=date(2026, 11, 9))
    with pytest.raises(ValueError):
        NYSE_US.expected_bar_count("1d")


def test_expected_bar_count_is_self_consistent_with_is_trading_day():
    """协议自洽：1w 期望根数 == 该周逐日 is_trading_day 为真的天数。"""
    cursor = date(2026, 1, 5)
    while cursor < date(2028, 12, 25):
        counted = NYSE_US.expected_bar_count("1w", start=cursor)
        per_day = sum(
            1 for offset in range(7) if NYSE_US.is_trading_day(cursor + timedelta(days=offset))
        )
        assert counted == per_day, cursor
        assert 0 < counted <= 5  # 美股一周最多 5 个交易日
        cursor += timedelta(days=7)


# ---------------------------------------------------------------------------
# 4. 半日：不是数据缺口
# ---------------------------------------------------------------------------


def test_half_day_session_keeps_one_daily_bar_and_shortens_the_close_only():
    session = NYSE_US.session(date(2026, 11, 27))
    assert isinstance(session, EquitySession)
    assert session.is_trading_day is True
    assert session.is_early_close is True
    assert session.open_et == REGULAR_OPEN_ET
    assert session.close_et == EARLY_CLOSE_ET == time(13, 0)
    assert _iso(session.open_ms or 0) == "2026-11-27T14:30:00Z"  # EST
    assert _iso(session.close_ms or 0) == "2026-11-27T18:00:00Z"
    assert session.duration_ms == 3 * 3600 * 1000 + 30 * 60 * 1000  # 3.5h
    # 常规日为 6.5h。
    assert NYSE_US.session(date(2026, 11, 25)).duration_ms == 6 * 3600 * 1000 + 30 * 60 * 1000


def test_half_day_week_aggregates_completely_and_is_a_confirmation_input():
    """感恩节周只有 4 个交易日（含 1 个半日）：聚合完整、可正式确认。"""
    days = (
        date(2026, 11, 23),
        date(2026, 11, 24),
        date(2026, 11, 25),
        date(2026, 11, 27),
    )
    bars = _bars_for(days, volume="2.5")
    result = NYSE_US.aggregate_weekly(bars, closed_by_ms=MONDAY_2026_11_23 + WEEK_MS)
    assert result.status is WeeklyStatus.READY
    (week,) = result.weeks
    assert week.bar_count == week.expected_bar_count == 4
    assert week.complete is True
    assert week.incomplete_reason is None
    assert week.missing_dates == ()  # 11-26 假日、11-28/29 周末都不是缺口
    assert week.open == D("100")
    assert week.close == D("104")  # 最后一根是 11-27
    assert week.volume == D("10.0")  # 4 × 2.5，不被假日补 0
    assert week.calendar_id == CALENDAR_NYSE_US
    week_start = datetime.fromtimestamp(week.ts_open / 1000, tz=UTC)
    assert week_start.weekday() == 0 and week_start.hour == 0
    assert result.require_confirmation_input() == (week,)


def test_weekly_report_records_trading_days_holidays_and_half_days():
    days = (date(2026, 11, 23), date(2026, 11, 24), date(2026, 11, 25), date(2026, 11, 27))
    result = NYSE_US.aggregate_weekly(_bars_for(days), closed_by_ms=MONDAY_2026_11_23 + WEEK_MS)
    (row,) = NYSE_US.weekly_trading_day_report(result)
    assert row.trading_days == 4  # 日历期望交易日数
    assert row.observed_bars == 4
    assert row.matches_calendar is True
    assert row.missing_bars == 0
    assert row.holiday_days == (date(2026, 11, 26),)
    assert row.early_close_days == (date(2026, 11, 27),)
    week = NYSE_US.week(date(2026, 11, 25))
    assert week.trading_day_count == 4
    assert week.has_early_close is True
    assert week.week_start == date(2026, 11, 23)
    assert week.week_end_exclusive == date(2026, 11, 30)
    # 周末不算「假日」：只有工作日被交易所关闭才进 holiday_days。
    assert date(2026, 11, 28) not in week.holiday_days


def test_holiday_absence_is_not_a_gap_but_a_missing_trading_day_is():
    """正反例成对：假日缺席 → 完整；缺一个真实交易日 → HISTORY_GAPPED 且拒绝确认。"""
    days = (date(2026, 11, 23), date(2026, 11, 24), date(2026, 11, 25), date(2026, 11, 27))
    cutoff = MONDAY_2026_11_23 + WEEK_MS
    good = NYSE_US.aggregate_weekly(_bars_for(days), closed_by_ms=cutoff)
    bad = NYSE_US.aggregate_weekly(
        _bars_for((date(2026, 11, 23), date(2026, 11, 24), date(2026, 11, 25))),
        closed_by_ms=cutoff,
    )
    (good_week,) = good.weeks
    (bad_week,) = bad.weeks
    assert good_week.complete is True
    assert bad_week.complete is False
    assert bad_week.incomplete_reason is IncompleteWeekReason.MISSING_DAYS
    assert bad_week.missing_dates == ("2026-11-27",)  # 半日不能当成「可缺」
    assert bad_week.bar_count == 3
    assert bad_week.expected_bar_count == 4
    assert bad.status is WeeklyStatus.HISTORY_GAPPED
    assert "missing_days" in bad.gap_codes
    with pytest.raises(IncompleteWeeklyInput) as excinfo:
        bad.require_confirmation_input()
    assert excinfo.value.code == "weekly_history_gapped"


def test_bar_on_a_registered_holiday_is_a_contract_violation():
    """休市日却有日线：不是「多了一根」，而是日历/输入不一致，必须报错。"""
    days = (date(2026, 11, 23), date(2026, 11, 24), date(2026, 11, 25), date(2026, 11, 26))
    with pytest.raises(ValueError) as excinfo:
        NYSE_US.aggregate_weekly(_bars_for(days), closed_by_ms=MONDAY_2026_11_23 + WEEK_MS)
    assert "daily_bar_outside_calendar" in str(excinfo.value)
    assert "2026-11-26" in str(excinfo.value)


@pytest.mark.parametrize(
    ("last_day", "cutoff_offset_days"),
    [(4, 5), (4, 6)],  # 数据只到周五，边界在周六/周日
)
def test_non_complete_week_is_never_confirmed(last_day, cutoff_offset_days):
    """周只有 4 根、边界已越过周末：仍缺第 5 个交易日 → 不得确认。"""
    days = tuple(date(2026, 11, 9) + timedelta(days=offset) for offset in range(last_day))
    bars = _bars_for(days)
    cutoff = MONDAY_2026_11_09 + cutoff_offset_days * DAY_MS
    result = NYSE_US.aggregate_weekly(bars, closed_by_ms=cutoff)
    (week,) = result.weeks
    assert week.expected_bar_count == 5
    assert week.bar_count == 4
    assert week.incomplete_reason is IncompleteWeekReason.MISSING_DAYS
    with pytest.raises(IncompleteWeeklyInput):
        result.require_confirmation_input()


# ---------------------------------------------------------------------------
# 5. 夏令时（DST）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("day", "offset_hours", "open", "close"),
    [
        (date(2026, 3, 6), -5, "2026-03-06T14:30:00Z", "2026-03-06T21:00:00Z"),  # 春季切换前
        (date(2026, 3, 9), -4, "2026-03-09T13:30:00Z", "2026-03-09T20:00:00Z"),  # 春季切换后
        (date(2026, 10, 30), -4, "2026-10-30T13:30:00Z", "2026-10-30T20:00:00Z"),  # 秋季切换前
        (date(2026, 11, 2), -5, "2026-11-02T14:30:00Z", "2026-11-02T21:00:00Z"),  # 秋季切换后
    ],
)
def test_session_utc_endpoints_follow_dst(day, offset_hours, open, close):
    session = NYSE_US.session(day)
    assert session.is_trading_day is True
    assert session.utc_offset_hours == offset_hours
    assert _iso(session.open_ms or 0) == open
    assert _iso(session.close_ms or 0) == close
    assert session.duration_ms == 6 * 3600 * 1000 + 30 * 60 * 1000  # 时长不变


def test_dst_transition_days_are_sundays_and_not_trading_days():
    """2026 春季 03-08（周日）→ 03-09 起 EDT；秋季 11-01（周日）→ 11-02 起 EST。"""
    for transition in (date(2026, 3, 8), date(2026, 11, 1), date(2027, 3, 14), date(2027, 11, 7)):
        assert transition.weekday() == 6  # 周日
        assert NYSE_US.is_trading_day(transition) is False
    assert NYSE_US.session(date(2026, 3, 6)).utc_offset_hours == -5
    assert NYSE_US.session(date(2026, 3, 9)).utc_offset_hours == -4
    assert NYSE_US.session(date(2026, 10, 30)).utc_offset_hours == -4
    assert NYSE_US.session(date(2026, 11, 2)).utc_offset_hours == -5


def test_half_day_close_uses_the_same_dst_offset_as_its_open():
    """EDT 半日：13:30Z 开盘、17:00Z 收盘；不能一半 EDT 一半 EST。"""
    session = NYSE_US.session(date(2028, 7, 3))
    assert session.is_early_close is True
    assert session.utc_offset_hours == -4
    assert _iso(session.open_ms or 0) == "2028-07-03T13:30:00Z"
    assert _iso(session.close_ms or 0) == "2028-07-03T17:00:00Z"
    # 该周 07-04 休市 → 期望 4 天（半日照计 1 天）。
    assert NYSE_US.expected_bar_count("1w", start=date(2028, 7, 3)) == 4


def test_every_session_endpoint_stays_inside_its_own_utc_date():
    """``DailyBar`` 是 00:00 UTC 日对齐：美股会话不得跨越 UTC 日期边界。"""
    checked = 0
    for year in (2026, 2027, 2028):
        cursor = date(year, 1, 1)
        while cursor.year == year:
            session = NYSE_US.session(cursor)
            if session.is_trading_day:
                assert session.open_ms is not None and session.close_ms is not None
                open_day = datetime.fromtimestamp(session.open_ms / 1000, tz=UTC).date()
                close_day = datetime.fromtimestamp(session.close_ms / 1000, tz=UTC).date()
                assert open_day == cursor == close_day, (cursor, open_day, close_day)
                assert datetime.fromtimestamp(session.open_ms / 1000, tz=UTC).strftime("%H:%M") in {
                    "13:30",
                    "14:30",
                }
                assert datetime.fromtimestamp(session.close_ms / 1000, tz=UTC).strftime(
                    "%H:%M"
                ) in {"17:00", "18:00", "20:00", "21:00"}
                checked += 1
            cursor += timedelta(days=1)
    assert checked == 251 * 3  # 三个已登记年份各 251 个交易日


def test_session_rejects_type_confusion():
    with pytest.raises(TypeError):
        NYSE_US.is_trading_day(datetime(2026, 11, 9, tzinfo=UTC))  # datetime 不是 date
    with pytest.raises(TypeError):
        NYSE_US.session("2026-11-09")  # 字符串不做隐式转换
    with pytest.raises(TypeError):
        NYSE_US.expected_bar_count("1d", start=datetime(2026, 11, 9, tzinfo=UTC))


# ---------------------------------------------------------------------------
# 6. 跨年周
# ---------------------------------------------------------------------------


def test_cross_year_week_within_registered_years_is_complete():
    """2026-12-28 → 2027-01-03：周一至周四交易、2027-01-01 休市、周末休市 → 4 天。"""
    assert NYSE_US.expected_bar_count("1w", start=date(2026, 12, 28)) == 4
    days = (
        date(2026, 12, 28),
        date(2026, 12, 29),
        date(2026, 12, 30),
        date(2026, 12, 31),
    )
    result = NYSE_US.aggregate_weekly(_bars_for(days), closed_by_ms=MONDAY_2026_12_28 + WEEK_MS)
    assert result.status is WeeklyStatus.READY
    (week,) = result.weeks
    assert week.bar_count == week.expected_bar_count == 4
    assert week.complete is True
    assert week.missing_dates == ()
    assert week.ts_open == MONDAY_2026_12_28
    assert datetime.fromtimestamp(week.ts_close / 1000, tz=UTC).date() == date(2027, 1, 4)
    assert result.require_confirmation_input() == (week,)
    # 2027-01-01 是休市（不是缺口）；周内假日清单如实记录。
    (row,) = NYSE_US.weekly_trading_day_report(result)
    assert row.holiday_days == (date(2027, 1, 1),)
    assert row.matches_calendar is True


def test_cross_year_week_into_an_unregistered_year_is_refused():
    days = (date(2025, 12, 29), date(2025, 12, 30), date(2025, 12, 31))
    with pytest.raises(CalendarNotIntegratedError) as excinfo:
        NYSE_US.aggregate_weekly(_bars_for(days), closed_by_ms=MONDAY_2025_12_29 + WEEK_MS)
    assert excinfo.value.reason_code == REASON_EQUITY_YEAR_NOT_REGISTERED
    # 2028 年末周（2028-12-25..12-31）全在已登记年份内：期望 4 天（圣诞 + 周末）。
    assert NYSE_US.expected_bar_count("1w", start=date(2028, 12, 25)) == 4


# ---------------------------------------------------------------------------
# 7. 缺口 vs 休市（G-D06 五类区分）
# ---------------------------------------------------------------------------


def test_daily_coverage_partitions_the_span_into_disjoint_buckets():
    days = (date(2026, 11, 23), date(2026, 11, 24), date(2026, 11, 25), date(2026, 11, 27))
    coverage = NYSE_US.daily_coverage(
        start=date(2026, 11, 23),
        end=date(2026, 11, 29),
        bar_days=days,
        closed_by_ms=MONDAY_2026_11_23 + WEEK_MS,
    )
    assert coverage.calendar_id == CALENDAR_NYSE_US
    assert coverage.present_days == days
    assert coverage.missing_days == ()
    assert coverage.pending_days == ()
    # 假日 + 周末 = 正常休市，不是缺口。
    assert coverage.closed_days == (date(2026, 11, 26), date(2026, 11, 28), date(2026, 11, 29))
    assert coverage.exchange_closure_count == 3
    assert coverage.expected_bar_count == 4
    assert coverage.admitted_bar_count == 4
    assert coverage.early_close_days == (date(2026, 11, 27),)
    assert coverage.has_real_gap is False
    assert coverage.is_calendar_coherent is True
    assert coverage.is_complete is True
    assert coverage.reason_codes == ()
    # 六类并集恰好覆盖 7 天（由构造校验，这里再做一次显式断言）。
    classified = (
        set(coverage.present_days) | set(coverage.missing_days) | set(coverage.pending_days)
    )
    classified |= set(coverage.closed_days) | set(coverage.unexpected_bar_days)
    classified |= set(coverage.beyond_boundary_days)
    assert len(classified) == 7


def test_daily_coverage_separates_real_gap_from_exchange_closure():
    days = (date(2026, 11, 23), date(2026, 11, 24), date(2026, 11, 25))
    gap = NYSE_US.daily_coverage(
        start=date(2026, 11, 23),
        end=date(2026, 11, 29),
        bar_days=days,
        closed_by_ms=MONDAY_2026_11_23 + WEEK_MS,
    )
    assert gap.missing_days == (date(2026, 11, 27),)  # 半日交易日缺席 = 真实缺口
    assert gap.has_real_gap is True
    assert gap.is_complete is False
    assert gap.reason_codes == (REASON_MISSING_TRADING_DAY,)
    assert gap.missing_dates == ("2026-11-27",)
    assert gap.closed_dates == ("2026-11-26", "2026-11-28", "2026-11-29")
    # 同一区间若只是假日缺席，则不是缺口。
    holiday_only = NYSE_US.daily_coverage(
        start=date(2026, 11, 26),
        end=date(2026, 11, 26),
        bar_days=(),
        closed_by_ms=MONDAY_2026_11_23 + WEEK_MS,
    )
    assert holiday_only.missing_days == ()
    assert holiday_only.closed_days == (date(2026, 11, 26),)
    assert holiday_only.expected_bar_count == 0
    assert holiday_only.is_complete is True


def test_daily_coverage_marks_pending_without_a_known_time_boundary():
    """无 ``closed_by_ms``：缺席的交易日只能待定，不得断言「应到未到」。"""
    days = (date(2026, 11, 23), date(2026, 11, 24), date(2026, 11, 25))
    coverage = NYSE_US.daily_coverage(
        start=date(2026, 11, 23), end=date(2026, 11, 29), bar_days=days
    )
    assert coverage.pending_days == (date(2026, 11, 27),)
    assert coverage.missing_days == ()
    assert coverage.is_complete is False
    assert coverage.reason_codes == (REASON_PENDING_TRADING_DAY,)


def test_daily_coverage_flags_bar_on_holiday_and_bar_beyond_boundary():
    # 假日（11-26）却有 bar：契约违约，不是「多一根」。
    unexpected = NYSE_US.daily_coverage(
        start=date(2026, 11, 23),
        end=date(2026, 11, 29),
        bar_days=(
            date(2026, 11, 23),
            date(2026, 11, 24),
            date(2026, 11, 25),
            date(2026, 11, 26),
            date(2026, 11, 27),
        ),
        closed_by_ms=MONDAY_2026_11_23 + WEEK_MS,
    )
    assert unexpected.unexpected_bar_days == (date(2026, 11, 26),)
    assert unexpected.is_calendar_coherent is False
    assert unexpected.is_complete is False
    assert unexpected.reason_codes == (REASON_BAR_ON_CLOSED_DAY,)
    assert unexpected.supplied_bar_count == 5
    assert unexpected.admitted_bar_count == 4

    # 半日 13:00 ET（18:00Z）收盘；边界早于收盘 → 该 bar 超出可知边界。
    session = NYSE_US.session(date(2026, 11, 27))
    assert session.close_ms is not None
    early_cutoff = session.close_ms - 60 * 60 * 1000  # 17:00Z，收盘前 1 小时
    beyond = NYSE_US.daily_coverage(
        start=date(2026, 11, 27),
        end=date(2026, 11, 27),
        bar_days=(date(2026, 11, 27),),
        closed_by_ms=early_cutoff,
    )
    assert beyond.beyond_boundary_days == (date(2026, 11, 27),)
    assert beyond.present_days == ()
    assert beyond.reason_codes == (REASON_BAR_BEYOND_BOUNDARY,)
    assert beyond.early_close_days == ()  # 不在 present 里，不能算已到半日


def test_daily_coverage_rejects_out_of_span_and_duplicate_bar_days():
    with pytest.raises(ValueError):
        NYSE_US.daily_coverage(
            start=date(2026, 11, 23),
            end=date(2026, 11, 27),
            bar_days=(date(2026, 11, 20),),
        )
    with pytest.raises(ValueError):
        NYSE_US.daily_coverage(
            start=date(2026, 11, 23),
            end=date(2026, 11, 27),
            bar_days=(date(2026, 11, 23), date(2026, 11, 23)),
        )
    with pytest.raises(TypeError):
        NYSE_US.daily_coverage(
            start=date(2026, 11, 23),
            end=date(2026, 11, 27),
            bar_days=(_bar(MONDAY_2026_11_23),),  # DailyBar 不是 date
        )
    with pytest.raises(ValueError):
        NYSE_US.daily_coverage(start=date(2026, 11, 27), end=date(2026, 11, 23), bar_days=())


def test_daily_bar_dates_helper_converts_day_aligned_bars():
    bars = [_bar(MONDAY_2026_11_23 + offset * DAY_MS) for offset in (2, 0, 1)]
    assert daily_bar_dates(bars) == (
        date(2026, 11, 23),
        date(2026, 11, 24),
        date(2026, 11, 25),
    )
    with pytest.raises(ValueError):
        daily_bar_dates([_bar(MONDAY_2026_11_23), _bar(MONDAY_2026_11_23)])


# ---------------------------------------------------------------------------
# 8. 与 CRYPTO 的口径对照：同一批日线，不同日历得出不同结论
# ---------------------------------------------------------------------------


def test_same_four_bars_are_a_gap_for_crypto_and_a_complete_week_for_nyse():
    """4 根日线（跳过 11-26）：NYSE 完整、crypto-24x7 缺日。

    这条测试把「假日不算缺口」钉在日历上：聚合器是同一份代码，结论差异只来自日历。
    """
    days = (date(2026, 11, 23), date(2026, 11, 24), date(2026, 11, 25), date(2026, 11, 27))
    bars = _bars_for(days)
    cutoff = MONDAY_2026_11_23 + WEEK_MS

    nyse = NYSE_US.aggregate_weekly(bars, closed_by_ms=cutoff)
    crypto = aggregate_weekly(bars, calendar=CRYPTO_24X7, closed_by_ms=cutoff)
    assert nyse.status is WeeklyStatus.READY
    assert nyse.weeks[0].complete is True
    assert nyse.weeks[0].expected_bar_count == 4
    assert crypto.status is WeeklyStatus.HISTORY_GAPPED
    assert crypto.weeks[0].complete is False
    assert crypto.weeks[0].expected_bar_count == 7
    assert crypto.weeks[0].missing_dates == (
        "2026-11-26",
        "2026-11-28",
        "2026-11-29",
    )
    with pytest.raises(IncompleteWeeklyInput):
        crypto.require_confirmation_input()
    # 两条链路的周起点口径完全一致（同一 Monday 00:00 UTC 锚）。
    assert nyse.weeks[0].ts_open == crypto.weeks[0].ts_open == MONDAY_2026_11_23


def test_crypto_calendar_is_unchanged_and_still_declares_every_day_a_trading_day():
    assert CRYPTO_24X7.is_trading_day(date(2026, 11, 26)) is True
    assert CRYPTO_24X7.expected_bar_count("1w", start=date(2026, 11, 23)) == 7
    assert NYSE_US is not CRYPTO_24X7
    assert NYSE_US.expected_bar_count("1w", start=date(2026, 11, 23)) == 4


# ---------------------------------------------------------------------------
# 9. 换月占位（P08.2 范畴）
# ---------------------------------------------------------------------------


def test_contract_roll_schedule_is_an_explicit_not_implemented_placeholder():
    schedule = contract_roll_schedule(instrument_id="gc-futures")
    assert schedule.status is ContractRollStatus.NOT_IMPLEMENTED
    assert schedule.status.value == "not_implemented"
    assert schedule.reason_code == REASON_CONTRACT_ROLL_NOT_IMPLEMENTED
    assert schedule.instrument_id == "gc-futures"
    assert schedule.calendar_id == CALENDAR_NYSE_US
    assert schedule.usable is False  # 不能当「本品种无换月」使用
    assert "P08.2" in schedule.evidence
    # 日历对象上的同名入口行为一致（同一个占位，不是两份实现）。
    assert NYSE_US.contract_roll_schedule(instrument_id="gc-futures") == schedule
    assert NYSE_US.contract_roll_schedule() == contract_roll_schedule()
    with pytest.raises(ValueError):
        contract_roll_schedule(calendar_id="  ")
    with pytest.raises(ValueError):
        contract_roll_schedule(instrument_id="   ")


# ---------------------------------------------------------------------------
# 10. 结构校验与边界
# ---------------------------------------------------------------------------


def test_equity_session_rejects_inconsistent_shapes():
    with pytest.raises(ValueError):
        EquitySession(
            day=date(2026, 11, 26),
            is_trading_day=False,
            is_early_close=False,
            open_et=None,
            close_et=None,
            open_ms=None,
            close_ms=None,
            utc_offset_hours=-5,
            closure_reason=None,  # 休市必须说明原因
        )
    with pytest.raises(ValueError):
        EquitySession(
            day=date(2026, 11, 25),
            is_trading_day=True,
            is_early_close=False,
            open_et=REGULAR_OPEN_ET,
            close_et=REGULAR_CLOSE_ET,
            open_ms=1_000,
            close_ms=500,  # close 早于 open
            utc_offset_hours=-5,
        )
    with pytest.raises(ValueError):
        EquitySession(
            day=date(2026, 11, 25),
            is_trading_day=True,
            is_early_close=False,
            open_et=REGULAR_OPEN_ET,
            close_et=REGULAR_CLOSE_ET,
            open_ms=1_000,
            close_ms=2_000,
            utc_offset_hours=0,  # 只接受 -5 / -4
        )


def test_week_helper_rejects_non_monday_anchor_and_unknown_year():
    week = NYSE_US.week(date(2026, 11, 26))
    assert week.week_start == date(2026, 11, 23)
    with pytest.raises(TypeError):
        NYSE_US.week(datetime(2026, 11, 26, tzinfo=UTC))
    with pytest.raises(CalendarNotIntegratedError):
        NYSE_US.week(date(2029, 1, 2))
        with pytest.raises(TypeError):
            NYSE_US.weekly_trading_day_report("not-a-publication")  # type: ignore[arg-type]
    crypto_result = aggregate_weekly(
        _bars_for((date(2026, 11, 23),)),
        calendar=CRYPTO_24X7,
        closed_by_ms=MONDAY_2026_11_23 + WEEK_MS,
    )
    with pytest.raises(ValueError):
        # calendar_id 不一致的发布结果不能套用 NYSE 的交易日报告。
        NYSE_US.weekly_trading_day_report(crypto_result)


# --- 2026-11-17 集成：注册进 series_publication 的日历注册表 -----------------


def test_nyse_calendar_is_resolvable_through_series_publication():
    """P08.1 集成缺口（原报告第 1 条）：resolve_calendar 必须能取到 NYSE 日历。"""
    from app.services.trading_workspace import series_publication as publication

    calendar = publication.resolve_calendar("nyse-us")
    assert calendar.calendar_id == "nyse-us"
    # 必须与 equity 模块的 NYSE_US 是同一实现，不得回落到 crypto-24x7
    from app.services.trading_workspace import equity_calendar

    assert calendar is equity_calendar.NYSE_US


def test_unregistered_calendar_still_refused_after_registration():
    """登记 NYSE 不得让未注册 id 变成可用（不返回默认日历顶替）。"""
    from app.services.trading_workspace import series_publication as publication

    with pytest.raises(publication.CalendarNotIntegratedError):
        publication.resolve_calendar("lse-uk")


def test_crypto_and_traditional_calendars_unaffected_by_registration():
    from app.services.trading_workspace import series_publication as publication

    assert publication.resolve_calendar("crypto-24x7").calendar_id == "crypto-24x7"
    assert (
        publication.resolve_calendar("traditional-unverified").calendar_id
        == "traditional-unverified"
    )
