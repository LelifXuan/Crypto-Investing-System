"""美股交易所交易日历（NYSE，P08.1/P08.2 / G-D02 / G-X1）。

依据
- ``docs/trading-workspace-implementation-roadmap-20261111.md`` §13（P08.1 产品身份、
  P08.2 历史与日历：G-D02「拆股、提前休市、换月反例齐全」）。
- ``docs/execution/w0a-source-calendar-gaps-20261116.md`` §3 / G-X1：本仓库此前
  **没有任何** NYSE 假日表、提前休市、夏令时或换月规则；``traditional-unverified``
  只能声明「未接入」。
- 算法合同 §4 A01：交易日历定义的周K中，周内假日、提前休市、夏令时都不是数据缺口。

实现方式：直接实现 ``series_publication.TradingCalendar`` 协议（``calendar_id`` /
``availability`` / ``is_trading_day`` / ``expected_bar_count`` / ``aggregate_weekly``），
**不新建第二套协议、不复制第二套周K口径**。周聚合直接复用
``series_publication.aggregate_weekly``，因此「按日判定 → 假日自然缺席」的规则只有一份。

日历数据（显式登记表，非按年外推）
-----------------------------------
每个年份是 ``CalendarYearRegistration``，带来源、取回日期、核验状态与豁免说明。
逐项转录自 NYSE 官方 *Markets > Hours & Calendars* 页面（2026-11-17 取回）：

- 2026：NYSE 官方 hours-calendars 页面，2026-11-17 取回，official_source_verified
- 2027：NYSE 官方 hours-calendars 页面，2026-11-17 取回，official_source_verified
- 2028：NYSE 官方 hours-calendars 页面，2026-11-17 取回，official_source_verified
- 2025 及更早：未登记，not_registered（调用即 raise）
- 2029 及更晚：未登记，not_registered（调用即 raise）

**2025 及以前、2029 及以后没有登记**：本卡只做静态核对，未从官方取得这些年份的年度公告，
因此不按「每年 10 个假日」的规则外推。未登记年份的任何日级判定都会抛
``CalendarNotIntegratedError``（``reason_code=equity_calendar_year_not_registered``），
周聚合也会因此拒绝整周——绝不退化成「每周 5 天」。

提前休市（early close，13:00 ET 收盘）与半日
--------------------------------------------
半日仍是「一个交易日、一根日线」，只是 UTC 收盘时刻提前（EST 18:00Z / EDT 17:00Z）。
因此半日**不是**数据缺口：
- ``expected_bar_count("1d", start=half_day) == 1``；
- 该周的 ``expected_bar_count("1w")`` 只减去真假日，不因半日减少；
- ``expected_bar_count`` 与实际 bar 数不符时才叫缺口，且由 ``daily_coverage`` 明确区分
  「正常休市 / 待定 / 真实缺口」（见下）。

夏令时（DST）
-------------
交易日按 **America/New_York** 的交易所本地日期判定；开盘 09:30 ET、收盘 16:00 ET
（半日 13:00 ET）折算为 UTC 时使用 ``zoneinfo``，不硬编码 -5/-4。于是：
- 常规交易时段 EST 14:30—21:00Z / EDT 13:30—20:00Z；
- DST 切换发生在周日凌晨，切换日不是交易日；
- 因两个端点都落在同一 UTC 日期内，``DailyBar``（00:00 UTC 日对齐）可以无歧义地
  承载美股日线；``test_every_session_endpoint_stays_inside_its_own_utc_date`` 逐日守卫该前提
  （2026—2028 共 753 个交易日）。

缺口 vs 休市（G-D06 缺失/不适用/过期必须分开）
-----------------------------------------------
``NYSECalendar.daily_coverage()`` 把一个日期区间逐日分成互斥的六类：
``present_days``（已到且已终结）、``missing_days``（交易日应到未到 → 真实缺口）、
``pending_days``（交易日但超出 ``closed_by_ms`` → 尚不可知，不是缺口）、
``closed_days``（周末/假日 → 正常休市，不是缺口）、``unexpected_bar_days``
（休市日却有 bar → 契约违约）、``beyond_boundary_days``（有 bar 但超出可知边界 →
不得提前使用）。六类并集必须恰好覆盖区间（构造时校验），因此不存在「悄悄吞掉一天」。
``early_close_days`` 是 ``present_days`` 上的标记（半日已到），不新增第七个桶。

可知时间边界（``closed_by_ms``）口径
------------------------------------
共享聚合器把日线定稿点放在 ``ts_open + 24h``、把周定稿点放在「下周一 00:00 UTC」。
对美股这是**保守下界**（周五 20:00/21:00Z 已收盘），本模块不改共享口径；需要会话级
可知时间时用 ``daily_coverage``（按真实 ``session.close_ms`` 判定 pending）。
两套时钟同时存在是刻意的：聚合要可回放，覆盖报告要能区分「今天还没收盘」与「少了一根」。

换月/合约（P08.2 范畴）
-----------------------
``contract_roll_schedule()`` 只返回 ``not_implemented`` 的结构化占位，不编造换月日期。
商品期货换月规则属 P08.2；现金股票本身没有合约换月。

与 series 层注册表的关系
-------------------------
``series_publication.CALENDAR_REGISTRY`` 本卡只读，因此 ``calendar_id="nyse-us"``
尚未注册进那一张表（``resolve_calendar("nyse-us")`` 仍会拒绝）；本模块提供自己的
``EQUITY_CALENDAR_REGISTRY`` / ``resolve_equity_calendar``。等 series 层解冻后，
把 ``NYSE_US`` 加入那张表即可，无需改本模块任何逻辑。
"""

from __future__ import annotations

from calendar import timegm
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from enum import Enum
from functools import lru_cache
from types import MappingProxyType
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.schemas.trading_workspace import AvailabilityState
from app.services.trading_workspace.series_publication import (
    PERIOD_DAY,
    PERIOD_WEEK,
    CalendarAvailability,
    CalendarContractError,
    CalendarNotIntegratedError,
    DailyBar,
    TradingCalendar,
    VolumeCaliber,
    WeeklyAggregation,
)
from app.services.trading_workspace.series_publication import (
    aggregate_weekly as _aggregate_weekly,
)

__all__ = [
    "CALENDAR_DATA_RETRIEVED_ON",
    "CALENDAR_NYSE_US",
    "EARLY_CLOSE_ET",
    "EQUITY_CALENDAR_REGISTRY",
    "EQUITY_RULE_NOTES",
    "EXCHANGE_TIMEZONE",
    "NYSE_CALENDAR_SOURCE_URL",
    "NYSE_REGISTERED_YEARS",
    "NYSE_US",
    "REASON_BAR_BEYOND_BOUNDARY",
    "REASON_BAR_ON_CLOSED_DAY",
    "REASON_CONTRACT_ROLL_NOT_IMPLEMENTED",
    "REASON_EQUITY_YEAR_NOT_REGISTERED",
    "REASON_EQUITY_YEAR_UNVERIFIED",
    "REASON_MISSING_TRADING_DAY",
    "REASON_PENDING_TRADING_DAY",
    "REASON_TIMEZONE_DATA_MISSING",
    "REGULAR_CLOSE_ET",
    "REGULAR_OPEN_ET",
    "CalendarVerification",
    "CalendarYearRegistration",
    "ContractRollSchedule",
    "ContractRollStatus",
    "DailyCoverage",
    "EarlyClose",
    "EquitySession",
    "EquityWeek",
    "EquityWeeklyTradingDays",
    "Holiday",
    "NYSECalendar",
    "contract_roll_schedule",
    "daily_bar_dates",
    "equity_calendar_availability",
    "require_equity_calendar",
    "resolve_equity_calendar",
]

# ---------------------------------------------------------------------------
# 常量与原因码
# ---------------------------------------------------------------------------

CALENDAR_NYSE_US = "nyse-us"
EXCHANGE_TIMEZONE = "America/New_York"

# 交易所本地时钟（ET）。半日是 13:00 ET 收盘（NYSE 官方日历口径）。
REGULAR_OPEN_ET = time(9, 30)
REGULAR_CLOSE_ET = time(16, 0)
EARLY_CLOSE_ET = time(13, 0)

NYSE_CALENDAR_SOURCE_URL = "https://www.nyse.com/markets/hours-calendars"
CALENDAR_DATA_RETRIEVED_ON = date(2026, 11, 17)

REASON_EQUITY_YEAR_NOT_REGISTERED = "equity_calendar_year_not_registered"
REASON_EQUITY_YEAR_UNVERIFIED = "equity_calendar_year_unverified"
REASON_TIMEZONE_DATA_MISSING = "equity_calendar_timezone_data_missing"
REASON_CONTRACT_ROLL_NOT_IMPLEMENTED = "contract_roll_not_implemented"

REASON_MISSING_TRADING_DAY = "equity_trading_day_bar_missing"
REASON_PENDING_TRADING_DAY = "equity_trading_day_bar_pending"
REASON_BAR_ON_CLOSED_DAY = "equity_bar_on_exchange_closed_day"
REASON_BAR_BEYOND_BOUNDARY = "equity_bar_beyond_known_time_boundary"

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

EQUITY_RULE_NOTES: dict[str, str] = {
    "registry_discipline": (
        "假日/半日只能来自 CalendarYearRegistration 登记表（来源 + 取回日期 + 核验状态）。"
        "当年公告不在表内时抛 CalendarNotIntegratedError，禁止按「每年固定假日」外推。"
    ),
    "weekend_rule": (
        "周六/周日休市是交易所时段惯例（周一至周五），不是按年登记的假日；"
        "周六的元旦不补到周五（2028-01-01 即此例，2027-12-31 正常交易）。"
    ),
    "unregistered_year": (
        "未登记年份 → is_trading_day / expected_bar_count / session / daily_coverage 全部 raise；"
        "跨该年份的周（如 2025-12-29..2026-01-04）聚合失败，不产生「5 天周」的假周K。"
    ),
    "half_day": (
        "半日 = 一个交易日 + 一根日线，收盘 13:00 ET（EST 18:00Z / EDT 17:00Z）。"
        "expected_bar_count('1d') 仍为 1，该周期望日线数不减；半日不构成缺口。"
    ),
    "dst": (
        "交易日按 America/New_York 本地日期；09:30—16:00 ET 用 zoneinfo 折算 UTC"
        "（EST 14:30—21:00Z / EDT 13:30—20:00Z），不硬编码 -5/-4。"
        "DST 切换在周日凌晨，切换日不是交易日。"
    ),
    "week_aggregation": (
        "周K由该周实际交易日聚合：week_start 为周一（与 research_horizons / "
        "series_publication 同一口径），expected_bar_count('1w') = 该周交易日数（半日照计）。"
        "bar_count == expected_bar_count 且无 pending 才算完整周。"
    ),
    "gap_vs_closure": (
        "daily_coverage 六类互斥划分：present / missing（真实缺口）/ pending（未知）/ "
        "closed（周末或假日，正常休市）/ unexpected（休市日有bar）/ beyond_boundary。"
        "六类并集必须恰好覆盖区间；休市日缺席绝不进 missing。"
    ),
    "known_time_boundary": (
        "共享聚合器把日线定稿点放在 ts_open+24h、周定稿点放在下周一 00:00Z，对美股是保守"
        "下界（周五 20:00/21:00Z 已收盘）；不改共享口径。需要会话级时钟时用 daily_coverage"
        "（按 session.close_ms 判定 pending / beyond_boundary）。"
    ),
    "contract_roll": (
        "contract_roll_schedule() 只返回 status=not_implemented 的结构化占位；"
        "商品换月规则属 P08.2，现金股票无合约换月。不编造换月日期。"
    ),
}


# ---------------------------------------------------------------------------
# 校验辅助
# ---------------------------------------------------------------------------


def _require_date(name: str, value: Any) -> date:
    """只接受 ``date``：``datetime`` 与字符串都拒绝（API 边界不做隐式转换）。"""
    if isinstance(value, datetime):
        raise TypeError(f"{name} must be datetime.date (exchange local date), got datetime")
    if not isinstance(value, date):
        raise TypeError(f"{name} must be datetime.date, got {type(value).__name__}")
    return value


def _require_int_ms(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be int epoch milliseconds, got {type(value).__name__}")
    if value < 0:
        raise ValueError(f"{name} must be >= 0, got {value}")
    return value


@lru_cache(maxsize=1)
def _exchange_timezone() -> ZoneInfo:
    """交易所时区。缺 tzdata 时明确拒绝，不静默按 UTC-5 顶替。"""
    try:
        return ZoneInfo(EXCHANGE_TIMEZONE)
    except ZoneInfoNotFoundError as exc:  # pragma: no cover - 依赖运行环境 tzdata
        raise CalendarNotIntegratedError(
            f"timezone data {EXCHANGE_TIMEZONE!r} is unavailable; cannot derive DST-aware "
            "session times (install tzdata) instead of assuming a fixed UTC offset",
            calendar_id=CALENDAR_NYSE_US,
            reason_code=REASON_TIMEZONE_DATA_MISSING,
            availability=AvailabilityState.UNAVAILABLE,
        ) from exc


def _et_clock_ms(day: date, clock: time) -> int:
    """交易所本地 ``day clock`` → epoch 毫秒（DST 由 zoneinfo 解析）。"""
    moment = datetime.combine(day, clock, tzinfo=_exchange_timezone())
    return timegm(moment.utctimetuple()) * 1000


def _utc_offset_hours(day: date) -> int:
    """该日在交易所本地中午的 UTC 偏移小时数（EST=-5 / EDT=-4）。"""
    moment = datetime.combine(day, time(12, 0), tzinfo=_exchange_timezone())
    offset = moment.utcoffset()
    if offset is None:  # pragma: no cover - zoneinfo 的 aware datetime 必有偏移
        raise CalendarContractError(f"cannot resolve UTC offset for {day.isoformat()}")
    hours = int(offset.total_seconds() // 3600)
    if hours not in (-5, -4):
        raise CalendarContractError(
            f"unexpected UTC offset for {day.isoformat()}: {hours}h (expected -5 or -4)"
        )
    return hours


# ---------------------------------------------------------------------------
# 登记表结构
# ---------------------------------------------------------------------------


class CalendarVerification(str, Enum):
    """年份登记表的核验状态。未核验年份不得参与日级判定。"""

    OFFICIAL_SOURCE_VERIFIED = "official_source_verified"
    OFFICIAL_SOURCE_UNREVIEWED = "official_source_unreviewed"


@dataclass(frozen=True, slots=True)
class Holiday:
    """交易所全日休市。``observed_for`` 记录被观察的原始节日日期。"""

    day: date
    name: str
    observed_for: date | None = None

    def __post_init__(self) -> None:
        _require_date("holiday day", self.day)
        if not isinstance(self.name, str) or not self.name.strip():
            raise CalendarContractError(f"holiday {self.day} must carry a non-blank name")
        if self.observed_for is not None:
            _require_date("holiday observed_for", self.observed_for)
        if self.day.weekday() >= 5:
            raise CalendarContractError(
                f"holiday {self.day.isoformat()} ({self.name}) is a weekend; NYSE observes "
                "such holidays on the preceding Friday or following Monday, so the observed "
                "date itself must be a weekday"
            )

    @property
    def is_observed_variant(self) -> bool:
        """是否是把节日挪到工作日观察（如 2026-07-03 观察 07-04）。"""
        return self.observed_for is not None and self.observed_for != self.day


@dataclass(frozen=True, slots=True)
class EarlyClose:
    """提前休市（半日）：仍是一个交易日，只是收盘提前到 13:00 ET。"""

    day: date
    name: str
    close_et: time = EARLY_CLOSE_ET

    def __post_init__(self) -> None:
        _require_date("early close day", self.day)
        if not isinstance(self.name, str) or not self.name.strip():
            raise CalendarContractError(f"early close {self.day} must carry a non-blank name")
        if self.day.weekday() >= 5:
            raise CalendarContractError(
                f"early close {self.day.isoformat()} ({self.name}) is a weekend; a half day "
                "must be a trading weekday"
            )
        if not isinstance(self.close_et, time):
            raise CalendarContractError(f"early close {self.day} close_et must be datetime.time")
        if self.close_et >= REGULAR_CLOSE_ET:
            raise CalendarContractError(
                f"early close {self.day} close_et {self.close_et} must be earlier than "
                f"the regular close {REGULAR_CLOSE_ET}"
            )


@dataclass(frozen=True, slots=True)
class CalendarYearRegistration:
    """一个交易年的官方日历登记（来源、取回日期、核验状态、豁免说明）。

    这是一张**事实表**：只允许从交易所公告逐项转录，不允许按年循环生成。
    """

    year: int
    source_label: str
    source_url: str
    retrieved_on: date
    verification: CalendarVerification
    holidays: tuple[Holiday, ...] = ()
    early_closes: tuple[EarlyClose, ...] = ()
    caveats: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.year, bool) or not isinstance(self.year, int):
            raise CalendarContractError(
                f"calendar year must be int, got {type(self.year).__name__}"
            )
        if not 1900 <= self.year <= 2100:
            raise CalendarContractError(f"calendar year out of range: {self.year}")
        if not isinstance(self.source_label, str) or not self.source_label.strip():
            raise CalendarContractError(f"calendar year {self.year} source_label must not be blank")
        if not isinstance(self.source_url, str) or not self.source_url.startswith(
            ("https://", "http://")
        ):
            raise CalendarContractError(
                f"calendar year {self.year} source_url must be an http(s) URL, "
                f"got {self.source_url!r}"
            )
        _require_date(f"calendar year {self.year} retrieved_on", self.retrieved_on)
        if not isinstance(self.verification, CalendarVerification):
            raise CalendarContractError(
                f"calendar year {self.year} verification must be CalendarVerification, "
                f"got {type(self.verification).__name__}"
            )
        if not isinstance(self.holidays, tuple) or not isinstance(self.early_closes, tuple):
            raise CalendarContractError(
                f"calendar year {self.year} holidays/early_closes must be tuples"
            )
        self._validate_holidays()
        self._validate_early_closes()
        overlap = {item.day for item in self.early_closes} & {item.day for item in self.holidays}
        if overlap:
            raise CalendarContractError(
                f"calendar year {self.year} declares early close on a full-closure holiday: "
                f"{sorted(day.isoformat() for day in overlap)}"
            )
        if not isinstance(self.caveats, tuple):
            raise CalendarContractError(f"calendar year {self.year} caveats must be a tuple")
        for caveat in self.caveats:
            if not isinstance(caveat, str) or not caveat.strip():
                raise CalendarContractError(
                    f"calendar year {self.year} caveats must be non-blank strings"
                )

    def _validate_holidays(self) -> None:
        previous: date | None = None
        for item in self.holidays:
            if not isinstance(item, Holiday):
                raise CalendarContractError(
                    f"calendar year {self.year} holidays must contain Holiday, "
                    f"got {type(item).__name__}"
                )
            if item.day.year != self.year:
                raise CalendarContractError(
                    f"calendar year {self.year} holiday {item.day.isoformat()} is outside the year"
                )
            if previous is not None and item.day <= previous:
                if item.day == previous:
                    raise CalendarContractError(
                        f"calendar year {self.year} declares {item.day.isoformat()} twice"
                    )
                raise CalendarContractError(
                    f"calendar year {self.year} holidays must be strictly increasing; "
                    f"{item.day.isoformat()} follows {previous.isoformat()}"
                )
            previous = item.day

    def _validate_early_closes(self) -> None:
        previous: date | None = None
        for item in self.early_closes:
            if not isinstance(item, EarlyClose):
                raise CalendarContractError(
                    f"calendar year {self.year} early_closes must contain EarlyClose, "
                    f"got {type(item).__name__}"
                )
            if item.day.year != self.year:
                raise CalendarContractError(
                    f"calendar year {self.year} early close {item.day.isoformat()} is outside "
                    "the year"
                )
            if previous is not None and item.day <= previous:
                raise CalendarContractError(
                    f"calendar year {self.year} early closes must be strictly increasing; "
                    f"{item.day.isoformat()} follows {previous.isoformat()}"
                )
            previous = item.day

    @property
    def effective_from(self) -> date:
        return date(self.year, 1, 1)

    @property
    def effective_through(self) -> date:
        """有效期（含）：官方年度日历只覆盖本交易年，不外推。"""
        return date(self.year, 12, 31)

    @property
    def is_verified(self) -> bool:
        return self.verification is CalendarVerification.OFFICIAL_SOURCE_VERIFIED


# ---------------------------------------------------------------------------
# 交易所官方日历登记数据（逐项转录，不按年循环生成）
# ---------------------------------------------------------------------------

# NYSE 官方 2026 年日历（来源见 NYSE_CALENDAR_SOURCE_URL，2026-11-17 取回）。
# 2026-07-03 是观察 07-04（周六）的独立日；2026 年的提前休市只有 11-27 与 12-24。
_NYSE_2026 = CalendarYearRegistration(
    year=2026,
    source_label="NYSE 官方交易日历 2026（Markets > Hours & Calendars）",
    source_url=NYSE_CALENDAR_SOURCE_URL,
    retrieved_on=CALENDAR_DATA_RETRIEVED_ON,
    verification=CalendarVerification.OFFICIAL_SOURCE_VERIFIED,
    holidays=(
        Holiday(date(2026, 1, 1), "New Year's Day"),
        Holiday(date(2026, 1, 19), "Martin Luther King, Jr. Day"),
        Holiday(date(2026, 2, 16), "Washington's Birthday"),
        Holiday(date(2026, 4, 3), "Good Friday"),
        Holiday(date(2026, 5, 25), "Memorial Day"),
        Holiday(date(2026, 6, 19), "Juneteenth National Independence Day"),
        Holiday(date(2026, 7, 3), "Independence Day (observed)", observed_for=date(2026, 7, 4)),
        Holiday(date(2026, 9, 7), "Labor Day"),
        Holiday(date(2026, 11, 26), "Thanksgiving Day"),
        Holiday(date(2026, 12, 25), "Christmas Day"),
    ),
    early_closes=(
        EarlyClose(date(2026, 11, 27), "Day after Thanksgiving"),
        EarlyClose(date(2026, 12, 24), "Christmas Eve"),
    ),
    caveats=(
        "官方年度表不含临时休市（国葬/极端天气等）；临时休市必须新增登记修订，不得外推。",
        "年度表若被交易所修订，必须重新取回并更新 retrieved_on，不覆盖历史读取。",
    ),
)

# NYSE 官方 2027 年日历。2027-06-18 观察 06-19（周六）的 Juneteenth；
# 2027-07-05 观察 07-04（周日）的独立日；2027-12-24 观察 12-25（周六）的圣诞。
_NYSE_2027 = CalendarYearRegistration(
    year=2027,
    source_label="NYSE 官方交易日历 2027（Markets > Hours & Calendars）",
    source_url=NYSE_CALENDAR_SOURCE_URL,
    retrieved_on=CALENDAR_DATA_RETRIEVED_ON,
    verification=CalendarVerification.OFFICIAL_SOURCE_VERIFIED,
    holidays=(
        Holiday(date(2027, 1, 1), "New Year's Day"),
        Holiday(date(2027, 1, 18), "Martin Luther King, Jr. Day"),
        Holiday(date(2027, 2, 15), "Washington's Birthday"),
        Holiday(date(2027, 3, 26), "Good Friday"),
        Holiday(date(2027, 5, 31), "Memorial Day"),
        Holiday(
            date(2027, 6, 18),
            "Juneteenth National Independence Day (observed)",
            observed_for=date(2027, 6, 19),
        ),
        Holiday(date(2027, 7, 5), "Independence Day (observed)", observed_for=date(2027, 7, 4)),
        Holiday(date(2027, 9, 6), "Labor Day"),
        Holiday(date(2027, 11, 25), "Thanksgiving Day"),
        Holiday(date(2027, 12, 24), "Christmas Day (observed)", observed_for=date(2027, 12, 25)),
    ),
    early_closes=(EarlyClose(date(2027, 11, 26), "Day after Thanksgiving"),),
    caveats=(
        "官方年度表不含临时休市（国葬/极端天气等）；临时休市必须新增登记修订，不得外推。",
        "2028-01-01 为周六，官方不观察元旦假期：2027-12-31 正常交易（见 2028 登记）。",
    ),
)

# NYSE 官方 2028 年日历。2028-01-01 为周六，官方明确「不观察元旦假期」，
# 因此本年度假日表没有 New Year's Day —— 这正是「按年登记」而不是「每年固定假日」的证据。
_NYSE_2028 = CalendarYearRegistration(
    year=2028,
    source_label="NYSE 官方交易日历 2028（Markets > Hours & Calendars）",
    source_url=NYSE_CALENDAR_SOURCE_URL,
    retrieved_on=CALENDAR_DATA_RETRIEVED_ON,
    verification=CalendarVerification.OFFICIAL_SOURCE_VERIFIED,
    holidays=(
        Holiday(date(2028, 1, 17), "Martin Luther King, Jr. Day"),
        Holiday(date(2028, 2, 21), "Washington's Birthday"),
        Holiday(date(2028, 4, 14), "Good Friday"),
        Holiday(date(2028, 5, 29), "Memorial Day"),
        Holiday(date(2028, 6, 19), "Juneteenth National Independence Day"),
        Holiday(date(2028, 7, 4), "Independence Day"),
        Holiday(date(2028, 9, 4), "Labor Day"),
        Holiday(date(2028, 11, 23), "Thanksgiving Day"),
        Holiday(date(2028, 12, 25), "Christmas Day"),
    ),
    early_closes=(
        EarlyClose(date(2028, 7, 3), "Independence Day Eve"),
        EarlyClose(date(2028, 11, 24), "Day after Thanksgiving"),
    ),
    caveats=(
        "官方年度表不含临时休市（国葬/极端天气等）；临时休市必须新增登记修订，不得外推。",
        "2028-01-01 为周六，官方不观察元旦假期，本表刻意不含 New Year's Day。",
    ),
)

NYSE_REGISTERED_YEARS: tuple[CalendarYearRegistration, ...] = (
    _NYSE_2026,
    _NYSE_2027,
    _NYSE_2028,
)


# ---------------------------------------------------------------------------
# 会话与周
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EquitySession:
    """某个交易所本地日期的会话（含 DST 折算后的 UTC 端点）。

    休市日 ``open_ms`` / ``close_ms`` 为 ``None``，``closure_reason`` 说明是周末还是假日，
    避免上层把「休市」渲染成「缺数据」。
    """

    day: date
    is_trading_day: bool
    is_early_close: bool
    open_et: time | None
    close_et: time | None
    open_ms: int | None
    close_ms: int | None
    utc_offset_hours: int
    closure_reason: str | None = None

    def __post_init__(self) -> None:
        _require_date("session day", self.day)
        if not isinstance(self.is_trading_day, bool) or not isinstance(self.is_early_close, bool):
            raise TypeError("session is_trading_day/is_early_close must be bool")
        if self.utc_offset_hours not in (-5, -4):
            raise ValueError(
                f"session utc_offset_hours must be -5 or -4, got {self.utc_offset_hours}"
            )
        if not self.is_trading_day:
            if self.is_early_close:
                raise ValueError(f"{self.day} is closed and cannot be an early close")
            if self.open_ms is not None or self.close_ms is not None:
                raise ValueError(f"{self.day} is closed; open_ms/close_ms must be None")
            if self.open_et is not None or self.close_et is not None:
                raise ValueError(f"{self.day} is closed; open_et/close_et must be None")
            if not self.closure_reason:
                raise ValueError(f"{self.day} is closed; closure_reason must be supplied")
            return
        if self.open_ms is None or self.close_ms is None:
            raise ValueError(f"{self.day} is a trading day; open_ms/close_ms must be supplied")
        _require_int_ms("session open_ms", self.open_ms)
        _require_int_ms("session close_ms", self.close_ms)
        if self.open_ms >= self.close_ms:
            raise ValueError(
                f"{self.day} session close must be after open: {self.open_ms} >= {self.close_ms}"
            )
        if self.open_et != REGULAR_OPEN_ET:
            raise ValueError(
                f"{self.day} regular open must be {REGULAR_OPEN_ET}, got {self.open_et}"
            )
        expected_close = EARLY_CLOSE_ET if self.is_early_close else REGULAR_CLOSE_ET
        if self.close_et != expected_close:
            raise ValueError(
                f"{self.day} close_et must be {expected_close} "
                f"(early_close={self.is_early_close}), got {self.close_et}"
            )
        if self.closure_reason is not None:
            raise ValueError(f"{self.day} is open; closure_reason must be None")

    @property
    def duration_ms(self) -> int | None:
        """会话时长（半日 3.5h、常规 6.5h）；休市为 None。只供审计，不参与计数。"""
        if self.open_ms is None or self.close_ms is None:
            return None
        return self.close_ms - self.open_ms


@dataclass(frozen=True, slots=True)
class EquityWeek:
    """一个自然周内的交易日/假日/半日清单（周一 00:00 起，7 天）。"""

    calendar_id: str
    week_start: date
    trading_days: tuple[date, ...]
    holiday_days: tuple[date, ...] = ()
    early_close_days: tuple[date, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.calendar_id, str) or not self.calendar_id.strip():
            raise ValueError("equity week calendar_id must not be blank")
        _require_date("equity week week_start", self.week_start)
        if self.week_start.weekday() != 0:
            raise ValueError(f"equity week must start on Monday, got {self.week_start}")
        week_end = self.week_start + timedelta(days=7)
        for name in ("trading_days", "holiday_days", "early_close_days"):
            values = getattr(self, name)
            if not isinstance(values, tuple):
                raise TypeError(f"equity week {name} must be a tuple")
            previous: date | None = None
            for value in values:
                _require_date(f"equity week {name}", value)
                if not self.week_start <= value < week_end:
                    raise ValueError(f"equity week {name} contains {value} outside the week")
                if previous is not None and value <= previous:
                    raise ValueError(f"equity week {name} must be strictly increasing")
                previous = value
        if set(self.holiday_days) & set(self.trading_days):
            raise ValueError("equity week holiday_days must not overlap trading_days")
        if not set(self.early_close_days) <= set(self.trading_days):
            raise ValueError("equity week early_close_days must be trading days")

    @property
    def week_end_exclusive(self) -> date:
        return self.week_start + timedelta(days=7)

    @property
    def trading_day_count(self) -> int:
        """本周交易日数（半日计 1 天）；与 expected_bar_count('1w') 必须相等。"""
        return len(self.trading_days)

    @property
    def has_early_close(self) -> bool:
        return bool(self.early_close_days)


@dataclass(frozen=True, slots=True)
class EquityWeeklyTradingDays:
    """周K的日历口径记录：日历期望交易日数 vs 实际聚合日线数。"""

    week_start: date
    trading_days: int
    observed_bars: int
    early_close_days: tuple[date, ...] = ()
    holiday_days: tuple[date, ...] = ()

    def __post_init__(self) -> None:
        _require_date("weekly trading days week_start", self.week_start)
        if self.week_start.weekday() != 0:
            raise ValueError(f"weekly trading days must start on Monday, got {self.week_start}")
        for name in ("trading_days", "observed_bars"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"weekly trading days {name} must be int")
            if not 0 <= value <= 7:
                raise ValueError(f"weekly trading days {name} must be within 0..7, got {value}")

    @property
    def matches_calendar(self) -> bool:
        """实际日线数 == 日历期望交易日数（完整周为 True）。"""
        return self.observed_bars == self.trading_days

    @property
    def missing_bars(self) -> int:
        return max(self.trading_days - self.observed_bars, 0)


# ---------------------------------------------------------------------------
# 缺口 vs 休市
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DailyCoverage:
    """日线覆盖报告：把区间逐日分成六个互斥桶（并集必须覆盖整个区间）。

    ``missing_days`` 才是真实缺口；``closed_days`` 是周末/假日（正常休市）；
    ``pending_days`` 是超出可知边界的交易日（尚不可断言）；``unexpected_bar_days``
    是休市日却有 bar（契约违约）；``beyond_boundary_days`` 是有 bar 但超出可知边界。
    """

    calendar_id: str
    start: date
    end: date
    present_days: tuple[date, ...]
    missing_days: tuple[date, ...]
    pending_days: tuple[date, ...]
    closed_days: tuple[date, ...]
    unexpected_bar_days: tuple[date, ...]
    beyond_boundary_days: tuple[date, ...]
    early_close_days: tuple[date, ...]
    expected_bar_count: int
    closed_by_ms: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.calendar_id, str) or not self.calendar_id.strip():
            raise ValueError("daily coverage calendar_id must not be blank")
        _require_date("daily coverage start", self.start)
        _require_date("daily coverage end", self.end)
        if self.start > self.end:
            raise ValueError(f"daily coverage start {self.start} is after end {self.end}")
        if self.closed_by_ms is not None:
            _require_int_ms("daily coverage closed_by_ms", self.closed_by_ms)
        if isinstance(self.expected_bar_count, bool) or not isinstance(
            self.expected_bar_count, int
        ):
            raise TypeError("daily coverage expected_bar_count must be int")
        buckets = (
            "present_days",
            "missing_days",
            "pending_days",
            "closed_days",
            "unexpected_bar_days",
            "beyond_boundary_days",
            "early_close_days",
        )
        seen: list[date] = []
        for name in buckets:
            values = getattr(self, name)
            if not isinstance(values, tuple):
                raise TypeError(f"daily coverage {name} must be a tuple")
            previous: date | None = None
            for value in values:
                _require_date(f"daily coverage {name}", value)
                if not self.start <= value <= self.end:
                    raise ValueError(f"daily coverage {name} contains {value} outside the span")
                if previous is not None and value <= previous:
                    raise ValueError(f"daily coverage {name} must be strictly increasing")
                previous = value
            if name != "early_close_days":
                seen.extend(values)
        if len(set(seen)) != len(seen):
            raise ValueError("daily coverage buckets must be disjoint")
        span_days = (self.end - self.start).days + 1
        if len(seen) != span_days:
            raise ValueError(
                "daily coverage buckets must partition the span: "
                f"{len(seen)} classified != {span_days} calendar days"
            )
        if not set(self.early_close_days) <= set(self.present_days):
            raise ValueError("daily coverage early_close_days must be present trading days")
        if self.expected_bar_count != len(self.present_days) + len(self.missing_days) + len(
            self.pending_days
        ) + len(self.beyond_boundary_days):
            raise ValueError(
                "daily coverage expected_bar_count must equal the trading days in the span"
            )

    @property
    def admitted_bar_count(self) -> int:
        """可直接使用的 bar 数（交易日 + 已到可知边界）。"""
        return len(self.present_days)

    @property
    def supplied_bar_count(self) -> int:
        """调用方提供的 bar 数（含休市日与超出边界两类违约/越界）。"""
        return (
            len(self.present_days) + len(self.unexpected_bar_days) + len(self.beyond_boundary_days)
        )

    @property
    def exchange_closure_count(self) -> int:
        """正常休市天数（周末 + 假日）。这些日子缺席不是数据缺口。"""
        return len(self.closed_days)

    @property
    def has_real_gap(self) -> bool:
        return bool(self.missing_days)

    @property
    def is_calendar_coherent(self) -> bool:
        """无「休市日却有 bar」的契约违约。"""
        return not self.unexpected_bar_days

    @property
    def is_complete(self) -> bool:
        """区间内应有尽有、没有待定、没有越界、没有违约。"""
        return (
            not self.missing_days
            and not self.pending_days
            and self.is_calendar_coherent
            and not self.beyond_boundary_days
            and self.admitted_bar_count == self.expected_bar_count
        )

    @property
    def reason_codes(self) -> tuple[str, ...]:
        """去重后的状态码（供前端/告警区分五类，不用一句「数据缺失」概括）。"""
        codes: list[str] = []
        if self.missing_days:
            codes.append(REASON_MISSING_TRADING_DAY)
        if self.pending_days:
            codes.append(REASON_PENDING_TRADING_DAY)
        if self.unexpected_bar_days:
            codes.append(REASON_BAR_ON_CLOSED_DAY)
        if self.beyond_boundary_days:
            codes.append(REASON_BAR_BEYOND_BOUNDARY)
        return tuple(codes)

    @property
    def missing_dates(self) -> tuple[str, ...]:
        return tuple(day.isoformat() for day in self.missing_days)

    @property
    def closed_dates(self) -> tuple[str, ...]:
        return tuple(day.isoformat() for day in self.closed_days)


# ---------------------------------------------------------------------------
# 换月占位
# ---------------------------------------------------------------------------


class ContractRollStatus(str, Enum):
    """换月排期状态。本卡只有 ``not_implemented``。"""

    NOT_IMPLEMENTED = "not_implemented"


@dataclass(frozen=True, slots=True)
class ContractRollSchedule:
    """合约换月排期的结构化占位：明确「未实现」，不返回任何伪造日期。"""

    calendar_id: str
    instrument_id: str | None
    status: ContractRollStatus = ContractRollStatus.NOT_IMPLEMENTED
    reason_code: str = REASON_CONTRACT_ROLL_NOT_IMPLEMENTED
    detail: str = (
        "commodity futures contract roll schedules are P08.2 scope and are not implemented; "
        "this placeholder returns not_implemented instead of fabricating roll dates"
    )
    evidence: str = (
        "roadmap §13 P08.2 (docs/trading-workspace-implementation-roadmap-20261111.md); "
        "W0-A G-X1 (docs/execution/w0a-source-calendar-gaps-20261116.md)"
    )

    def __post_init__(self) -> None:
        if not isinstance(self.calendar_id, str) or not self.calendar_id.strip():
            raise ValueError("contract roll calendar_id must not be blank")
        if self.instrument_id is not None and (
            not isinstance(self.instrument_id, str) or not self.instrument_id.strip()
        ):
            raise ValueError("contract roll instrument_id must be None or a non-blank string")
        if not isinstance(self.status, ContractRollStatus):
            raise ValueError("contract roll status must be ContractRollStatus")

    @property
    def usable(self) -> bool:
        """永远 False：调用方不得把它当成「本品种没有换月」的依据。"""
        return False


def contract_roll_schedule(
    *,
    calendar_id: str = CALENDAR_NYSE_US,
    instrument_id: str | None = None,
) -> ContractRollSchedule:
    """换月排期占位接口（P08.2）。显式返回 ``not_implemented``。"""
    return ContractRollSchedule(calendar_id=calendar_id, instrument_id=instrument_id)


def daily_bar_dates(daily_bars: Sequence[DailyBar]) -> tuple[date, ...]:
    """把 ``DailyBar.ts_open``（00:00 UTC）转成 UTC 日历日期序列。"""
    stamps: list[int] = []
    for index, bar in enumerate(daily_bars):
        if not isinstance(bar, DailyBar):
            raise TypeError(f"daily_bars[{index}] must be DailyBar, got {type(bar).__name__}")
        stamps.append(bar.ts_open)
    if len(stamps) != len(set(stamps)):
        raise ValueError("duplicate_daily_bar: daily bars must have unique ts_open")
    return tuple((_EPOCH + timedelta(milliseconds=ts)).date() for ts in sorted(stamps))


# ---------------------------------------------------------------------------
# 日历实现
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NYSECalendar:
    """NYSE 交易日历：实现 ``TradingCalendar`` 协议（P08.1/P08.2）。

    ``availability`` 描述的是**登记表**的整体可用态；每个年份的可用性由
    ``year_registration(year)`` 单独判定：未登记或未核验的年份一律 raise，
    ``is_trading_day`` 不会把未知年份退化成「每周 5 天」。
    """

    calendar_id: str = CALENDAR_NYSE_US
    years: tuple[CalendarYearRegistration, ...] = NYSE_REGISTERED_YEARS
    market_label: str = "NYSE US cash equities"
    _by_year: Mapping[int, CalendarYearRegistration] = field(init=False, repr=False, compare=False)
    _holidays: Mapping[int, Mapping[date, Holiday]] = field(init=False, repr=False, compare=False)
    _early_closes: Mapping[int, Mapping[date, EarlyClose]] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if not isinstance(self.calendar_id, str) or not self.calendar_id.strip():
            raise CalendarContractError("calendar_id must not be blank")
        if not isinstance(self.market_label, str) or not self.market_label.strip():
            raise CalendarContractError("market_label must not be blank")
        if not isinstance(self.years, tuple) or not self.years:
            raise CalendarContractError("NYSE calendar requires a non-empty tuple of years")
        by_year: dict[int, CalendarYearRegistration] = {}
        for registration in self.years:
            if not isinstance(registration, CalendarYearRegistration):
                raise CalendarContractError(
                    "years must contain CalendarYearRegistration, "
                    f"got {type(registration).__name__}"
                )
            if registration.year in by_year:
                raise CalendarContractError(
                    f"calendar year {registration.year} is registered twice"
                )
            by_year[registration.year] = registration
        ordered = tuple(sorted(self.years, key=lambda item: item.year))
        object.__setattr__(self, "years", ordered)
        object.__setattr__(self, "_by_year", MappingProxyType(by_year))
        object.__setattr__(
            self,
            "_holidays",
            MappingProxyType(
                {
                    registration.year: MappingProxyType(
                        {item.day: item for item in registration.holidays}
                    )
                    for registration in ordered
                }
            ),
        )
        object.__setattr__(
            self,
            "_early_closes",
            MappingProxyType(
                {
                    registration.year: MappingProxyType(
                        {item.day: item for item in registration.early_closes}
                    )
                    for registration in ordered
                }
            ),
        )

    # -- 登记表元数据 ------------------------------------------------------

    @property
    def availability(self) -> CalendarAvailability:
        verified = tuple(item.year for item in self.years if item.is_verified)
        unverified = tuple(item.year for item in self.years if not item.is_verified)
        if not verified:
            return CalendarAvailability(
                calendar_id=self.calendar_id,
                state=AvailabilityState.UNAVAILABLE,
                reason_code=REASON_EQUITY_YEAR_UNVERIFIED,
                detail=(
                    f"{self.market_label}: every registered year is unverified "
                    f"({list(unverified)}); day-level queries are refused"
                ),
                evidence="; ".join(self._source_summary(item) for item in self.years),
            )
        detail = (
            f"{self.market_label}: NYSE holiday/early-close tables registered for "
            f"{list(verified)}; unregistered or unverified years raise "
            "CalendarNotIntegratedError instead of assuming a 5-day week"
        )
        if unverified:
            detail += f"; registered but unverified: {list(unverified)}"
        return CalendarAvailability(
            calendar_id=self.calendar_id,
            state=AvailabilityState.READY,
            reason_code=None,
            detail=detail,
            evidence="; ".join(self._source_summary(item) for item in self.years),
        )

    @staticmethod
    def _source_summary(registration: CalendarYearRegistration) -> str:
        return (
            f"{registration.year}: {registration.source_label} "
            f"<{registration.source_url}> retrieved {registration.retrieved_on.isoformat()} "
            f"verification={registration.verification.value}"
        )

    @property
    def registered_years(self) -> tuple[int, ...]:
        return tuple(item.year for item in self.years)

    @property
    def unverified_years(self) -> tuple[int, ...]:
        return tuple(item.year for item in self.years if not item.is_verified)

    @property
    def coverage_window(self) -> tuple[date, date]:
        """登记表覆盖的日期窗口（含两端）；窗口外一律拒绝。"""
        return self.years[0].effective_from, self.years[-1].effective_through

    def covers(self, day: date) -> bool:
        _require_date("covers.day", day)
        return day.year in self._by_year

    def year_availability(self, year: int) -> CalendarAvailability:
        """某年的可用态（不抛异常）：前端据此逐页显示「已登记/未登记/未核验」。"""
        if isinstance(year, bool) or not isinstance(year, int):
            raise TypeError(f"year must be int, got {type(year).__name__}")
        registration = self._by_year.get(year)
        if registration is None:
            return CalendarAvailability(
                calendar_id=self.calendar_id,
                state=AvailabilityState.UNAVAILABLE,
                reason_code=REASON_EQUITY_YEAR_NOT_REGISTERED,
                detail=(
                    f"no exchange calendar registered for {year}; registered years: "
                    f"{list(self.registered_years)}; annual holidays/early closes are not "
                    "extrapolated"
                ),
                evidence="; ".join(self._source_summary(item) for item in self.years),
            )
        availability = CalendarAvailability(
            calendar_id=self.calendar_id,
            state=(
                AvailabilityState.READY
                if registration.is_verified
                else AvailabilityState.UNAVAILABLE
            ),
            reason_code=None if registration.is_verified else REASON_EQUITY_YEAR_UNVERIFIED,
            detail=(
                f"{registration.year}: {len(registration.holidays)} holidays, "
                f"{len(registration.early_closes)} early closes; effective "
                f"{registration.effective_from.isoformat()}.."
                f"{registration.effective_through.isoformat()}; "
                f"verification={registration.verification.value}"
            ),
            evidence=self._source_summary(registration),
        )
        return availability

    def year_registration(self, year: int) -> CalendarYearRegistration:
        """取某年登记；未登记/未核验时明确 raise（reason_code 区分两种情形）。"""
        if isinstance(year, bool) or not isinstance(year, int):
            raise TypeError(f"year must be int, got {type(year).__name__}")
        registration = self._by_year.get(year)
        if registration is None:
            raise CalendarNotIntegratedError(
                f"{self.calendar_id}: no exchange calendar registered for {year}; registered "
                f"years: {list(self.registered_years)}. Annual holidays and early closes are "
                "not extrapolated to unregistered years",
                calendar_id=self.calendar_id,
                reason_code=REASON_EQUITY_YEAR_NOT_REGISTERED,
                availability=AvailabilityState.UNAVAILABLE,
            )
        if not registration.is_verified:
            raise CalendarNotIntegratedError(
                f"{self.calendar_id}: year {year} is registered but not verified "
                f"(verification={registration.verification.value}, source "
                f"{registration.source_url}); refusing day-level decisions",
                calendar_id=self.calendar_id,
                reason_code=REASON_EQUITY_YEAR_UNVERIFIED,
                availability=AvailabilityState.UNAVAILABLE,
            )
        return registration

    def registered_holidays(self, year: int) -> tuple[Holiday, ...]:
        return self.year_registration(year).holidays

    def registered_early_closes(self, year: int) -> tuple[EarlyClose, ...]:
        return self.year_registration(year).early_closes

    # -- TradingCalendar 协议 ---------------------------------------------

    def is_trading_day(self, day: date) -> bool:
        """``day`` 是交易所本地日期（与 UTC 日期同日，见模块 docstring）。"""
        _require_date("is_trading_day.day", day)
        self.year_registration(day.year)  # 未登记年份先 raise，周末也不例外
        if day.weekday() >= 5:
            return False
        return day not in self._holidays[day.year]

    def expected_bar_count(self, period: str, *, start: date | None = None) -> int:
        """``1d``：该日 0/1 根；``1w``：``start`` 所在周的交易日数（半日照计 1）。"""
        if period not in (PERIOD_DAY, PERIOD_WEEK):
            raise ValueError(
                f"unsupported period {period!r}; expected one of {[PERIOD_DAY, PERIOD_WEEK]}"
            )
        if start is None:
            raise ValueError(f"expected_bar_count({period!r}) requires start date")
        _require_date("expected_bar_count.start", start)
        if period == PERIOD_DAY:
            return 1 if self.is_trading_day(start) else 0
        monday = start - timedelta(days=start.weekday())
        return sum(1 for offset in range(7) if self.is_trading_day(monday + timedelta(days=offset)))

    def aggregate_weekly(
        self,
        daily_bars: Sequence[DailyBar],
        *,
        closed_by_ms: int | None = None,
        volume_caliber: VolumeCaliber | None = None,
    ) -> WeeklyAggregation:
        """复用 shared 聚合器：按 ``is_trading_day`` 逐日判定，假日不产生缺口。"""
        return _aggregate_weekly(
            daily_bars,
            calendar=self,
            closed_by_ms=closed_by_ms,
            volume_caliber=volume_caliber,
        )

    # -- 会话 / 周 / 覆盖 --------------------------------------------------

    def session(self, day: date) -> EquitySession:
        """该日会话（含 DST 折算、半日收盘、休市原因）。"""
        _require_date("session day", day)
        self.year_registration(day.year)
        offset_hours = _utc_offset_hours(day)
        if day.weekday() >= 5:
            return EquitySession(
                day=day,
                is_trading_day=False,
                is_early_close=False,
                open_et=None,
                close_et=None,
                open_ms=None,
                close_ms=None,
                utc_offset_hours=offset_hours,
                closure_reason="weekend",
            )
        holiday = self._holidays[day.year].get(day)
        if holiday is not None:
            return EquitySession(
                day=day,
                is_trading_day=False,
                is_early_close=False,
                open_et=None,
                close_et=None,
                open_ms=None,
                close_ms=None,
                utc_offset_hours=offset_hours,
                closure_reason=f"holiday: {holiday.name}",
            )
        early = self._early_closes[day.year].get(day)
        close_et = early.close_et if early is not None else REGULAR_CLOSE_ET
        return EquitySession(
            day=day,
            is_trading_day=True,
            is_early_close=early is not None,
            open_et=REGULAR_OPEN_ET,
            close_et=close_et,
            open_ms=_et_clock_ms(day, REGULAR_OPEN_ET),
            close_ms=_et_clock_ms(day, close_et),
            utc_offset_hours=offset_hours,
            closure_reason=None,
        )

    def session_utc_window(self, day: date) -> tuple[int, int] | None:
        """会话的 UTC 窗口 ``(open_ms, close_ms)``；休市日返回 ``None``。"""
        session = self.session(day)
        if session.open_ms is None or session.close_ms is None:
            return None
        return session.open_ms, session.close_ms

    def week(self, day: date) -> EquityWeek:
        """``day`` 所在自然周（周一 00:00 起 7 天）的交易日/假日/半日清单。"""
        _require_date("week.day", day)
        week_start = day - timedelta(days=day.weekday())
        trading: list[date] = []
        holidays: list[date] = []
        early_closes: list[date] = []
        for offset in range(7):
            current = week_start + timedelta(days=offset)
            session = self.session(current)
            if session.is_trading_day:
                trading.append(current)
                if session.is_early_close:
                    early_closes.append(current)
            elif current.weekday() < 5:
                # 周末不是「假日」；只有工作日被关闭才是交易所假日。
                holidays.append(current)
        return EquityWeek(
            calendar_id=self.calendar_id,
            week_start=week_start,
            trading_days=tuple(trading),
            holiday_days=tuple(holidays),
            early_close_days=tuple(early_closes),
        )

    def weekly_trading_day_report(
        self, publication: WeeklyAggregation
    ) -> tuple[EquityWeeklyTradingDays, ...]:
        """记录每周「日历期望交易日数 / 实际日线数 / 半日 / 假日」。"""
        if not isinstance(publication, WeeklyAggregation):
            raise TypeError(
                f"publication must be WeeklyAggregation, got {type(publication).__name__}"
            )
        if publication.calendar_id != self.calendar_id:
            raise ValueError(
                f"publication calendar {publication.calendar_id!r} != {self.calendar_id!r}"
            )
        rows: list[EquityWeeklyTradingDays] = []
        for week in publication.weeks:
            start = _ms_to_date(week.ts_open)
            calendar_week = self.week(start)
            rows.append(
                EquityWeeklyTradingDays(
                    week_start=start,
                    trading_days=calendar_week.trading_day_count,
                    observed_bars=week.bar_count,
                    early_close_days=calendar_week.early_close_days,
                    holiday_days=calendar_week.holiday_days,
                )
            )
        return tuple(rows)

    def daily_coverage(
        self,
        *,
        start: date,
        end: date,
        bar_days: Iterable[date],
        closed_by_ms: int | None = None,
    ) -> DailyCoverage:
        """把 ``[start, end]`` 逐日分类，区分正常休市 / 待定 / 真实缺口。

        - ``closed_by_ms`` 为 ``None`` 时，缺席的交易日只能记 ``pending``——
          没有可知时钟就不得断言「应到未到」（与 shared 聚合器同一保守原则）。
        - 有 bar 但 ``session.close_ms > closed_by_ms`` 记 ``beyond_boundary``
          （提前泄漏，不得当作已到数据使用）。
        """
        _require_date("daily_coverage.start", start)
        _require_date("daily_coverage.end", end)
        if start > end:
            raise ValueError(f"daily_coverage start {start} is after end {end}")
        cutoff = None if closed_by_ms is None else _require_int_ms("closed_by_ms", closed_by_ms)

        supplied: list[date] = []
        for index, value in enumerate(bar_days):
            if isinstance(value, DailyBar):
                raise TypeError(
                    f"bar_days[{index}] must be datetime.date; "
                    "use daily_bar_dates(daily_bars) for DailyBar inputs"
                )
            supplied.append(_require_date(f"bar_days[{index}]", value))
        if len(supplied) != len(set(supplied)):
            raise ValueError("duplicate_bar_day: bar_days must contain unique dates")
        supplied_set = set(supplied)
        outside = sorted(day for day in supplied_set if not start <= day <= end)
        if outside:
            raise ValueError(
                "bar_day_outside_span: "
                f"{[day.isoformat() for day in outside]} are outside the coverage span "
                f"{start.isoformat()}..{end.isoformat()}"
            )

        present: list[date] = []
        missing: list[date] = []
        pending: list[date] = []
        closed: list[date] = []
        unexpected: list[date] = []
        beyond: list[date] = []
        early_present: list[date] = []
        expected_total = 0

        cursor = start
        while cursor <= end:
            session = self.session(cursor)
            if not session.is_trading_day:
                if cursor in supplied_set:
                    unexpected.append(cursor)
                else:
                    closed.append(cursor)
                cursor += timedelta(days=1)
                continue
            expected_total += 1
            if session.close_ms is None:  # 交易日必有会话端点（EquitySession 已保证）
                raise CalendarContractError(
                    f"calendar {self.calendar_id!r} reports {cursor.isoformat()} as a trading "
                    "day but carries no session close"
                )
            close_ms = session.close_ms
            if cursor in supplied_set:
                if cutoff is not None and close_ms > cutoff:
                    beyond.append(cursor)
                else:
                    present.append(cursor)
                    if session.is_early_close:
                        early_present.append(cursor)
            elif cutoff is not None and close_ms > cutoff:
                pending.append(cursor)
            elif cutoff is None:
                # 无边界：不能断言「该到未到」，只能记为待定。
                pending.append(cursor)
            else:
                missing.append(cursor)
            cursor += timedelta(days=1)

        return DailyCoverage(
            calendar_id=self.calendar_id,
            start=start,
            end=end,
            present_days=tuple(present),
            missing_days=tuple(missing),
            pending_days=tuple(pending),
            closed_days=tuple(closed),
            unexpected_bar_days=tuple(unexpected),
            beyond_boundary_days=tuple(beyond),
            early_close_days=tuple(early_present),
            expected_bar_count=expected_total,
            closed_by_ms=cutoff,
        )

    # -- 换月占位 ----------------------------------------------------------

    def contract_roll_schedule(self, *, instrument_id: str | None = None) -> ContractRollSchedule:
        """商品换月占位（P08.2）；显式 ``not_implemented``，不编造换月日期。"""
        return contract_roll_schedule(calendar_id=self.calendar_id, instrument_id=instrument_id)


def _ms_to_date(ts_open: int) -> date:
    """epoch 毫秒 → UTC 日期（datetime 基线加法，负值也稳定）。"""
    _require_int_ms("ts_open", ts_open)
    return (_EPOCH + timedelta(milliseconds=ts_open)).date()


NYSE_US = NYSECalendar()

EQUITY_CALENDAR_REGISTRY: Mapping[str, TradingCalendar] = MappingProxyType(
    {NYSE_US.calendar_id: NYSE_US}
)


def resolve_equity_calendar(calendar_id: str) -> TradingCalendar:
    """按 id 取传统资产日历；未注册 id 明确拒绝（不返回默认日历顶替）。"""
    if not isinstance(calendar_id, str) or not calendar_id.strip():
        raise CalendarNotIntegratedError(
            "calendar_id must be a non-blank string",
            calendar_id=str(calendar_id),
            reason_code="calendar_not_registered",
            availability=AvailabilityState.UNAVAILABLE,
        )
    calendar = EQUITY_CALENDAR_REGISTRY.get(calendar_id)
    if calendar is None:
        raise CalendarNotIntegratedError(
            f"calendar_id {calendar_id!r} is not registered in the equity calendar registry; "
            f"known calendars: {sorted(EQUITY_CALENDAR_REGISTRY)}",
            calendar_id=calendar_id,
            reason_code="calendar_not_registered",
            availability=AvailabilityState.UNAVAILABLE,
        )
    return calendar


def require_equity_calendar(calendar_id: str) -> TradingCalendar:
    """只返回可用日历；未核验/未接入的整体拒绝在入口处完成。"""
    calendar = resolve_equity_calendar(calendar_id)
    availability = calendar.availability
    if not availability.usable:
        raise CalendarNotIntegratedError(
            f"calendar_id {calendar_id!r} is not usable: {availability.detail}",
            calendar_id=calendar_id,
            reason_code=availability.reason_code or "calendar_not_registered",
            availability=availability.state,
        )
    return calendar


def equity_calendar_availability(calendar_id: str) -> CalendarAvailability:
    """不抛异常的可用态查询（前端「日历未接入」提示用）。"""
    calendar = EQUITY_CALENDAR_REGISTRY.get(calendar_id) if isinstance(calendar_id, str) else None
    if calendar is None:
        return CalendarAvailability(
            calendar_id=str(calendar_id),
            state=AvailabilityState.UNAVAILABLE,
            reason_code="calendar_not_registered",
            detail=f"calendar_id {calendar_id!r} is not registered in the equity registry",
            evidence="equity_calendar.EQUITY_CALENDAR_REGISTRY",
        )
    return calendar.availability


# ---------------------------------------------------------------------------
# 与 series_publication.CALENDAR_REGISTRY 的挂接（P08.1 集成，2026-11-17）
# ---------------------------------------------------------------------------
# equity_calendar 依赖 series_publication 的协议与错误类型，反向在其模块级 import
# 会成环；因此这里在**本模块导入时**把 NYSE 日历登记进去。若 series_publication
# 尚未导入（调用方直接 import equity_calendar 的极端情形），登记失败不致命——
# 但那时 resolve_calendar("nyse-us") 会明确拒绝，不会静默回落到 crypto-24x7。
def _register_with_series_publication() -> str | None:
    """把 NYSE 日历登记到 series_publication 注册表；返回实际 calendar_id。"""
    try:
        from app.services.trading_workspace import series_publication as publication
    except Exception:  # noqa: BLE001 — 极端导入顺序下不阻断本模块可用性
        return None
    register = getattr(publication, "register_calendar", None)
    if register is None:
        return None
    register(NYSE_US)
    return NYSE_US.calendar_id


NYSE_CALENDAR_ID_REGISTERED = _register_with_series_publication()
