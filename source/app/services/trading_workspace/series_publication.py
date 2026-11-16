"""交易工作区周K发布输入与市场日历（W2-A / P01.2）。

依据 docs/trading-workspace-algorithm-spec-20261111.md §4（A01）与
docs/execution/w0a-source-calendar-gaps-20261116.md（G-W1 / G-C1 / G-M1 / G-X1）。

周K口径（与 ``services/research_horizons.py`` 同一条已验证规则，常量直接复用）
- CRYPTO 完整周 = 周一 00:00 UTC 起的 7 个完整日线。周起点公式
  ``(ts_open - MONDAY) // WEEK * WEEK + MONDAY``，其中 ``MONDAY = 4*DAY``
  是因为 Unix epoch 是周四（research_horizons.py:12-14 的原注释）。
- 缺任一日 → 该周 ``incomplete_reason=MISSING_DAYS``，**不得作正式确认输入**；
  缺口日期逐日上报（``missing_day_opens_ms`` / ``missing_dates``），不压缩日历
  时间、不用相邻周补齐。
- 整周完全缺失 → 进 ``missing_weeks``，同样阻断确认输入（不假装连续）。
- 非 ``closed`` 日线与超出可知边界（``closed_by_ms``）的日线一律不进周 OHLC，
  只用于把所属周标成不完整；这与 research_horizons 的 ``if bar.closed`` 与
  ``bar.ts_open + DAY <= cutoff`` 规则一致（那里是剔除，这里是标注后剔除，
  不改变「周 OHLC 只由完整已闭合日线构成」的口径）。
- 历史起点/终点边缘的不完整周（leading/trailing partial）如实标注，但不冒充
  数据缺口（status 记为 ``partial_edges`` 而非 ``history_gapped``）。
- ``require_confirmation_input()`` 是「可作正式确认」的唯一出口：未提供可知
  边界、空输入或存在内部缺口时一律 raise，绝不返回半套周K。

市场日历（``TradingCalendar`` 协议：is_trading_day / expected_bar_count /
aggregate_weekly）
- ``crypto-24x7``：真实可用。每一天都是交易日，一周期望 7 根日线。
- ``traditional-unverified``：W0-A §3 / G-X1 已确认 NYSE/COMEX 的假日、半日、
  夏令时与换月规则整体缺失。本实现**不猜**交易日历：三个方法一律 raise
  ``CalendarNotIntegratedError``（reason_code=traditional_calendar_not_integrated,
  availability=not_applicable），上层据此显示「日历未接入」。不抛异常的查询入口
  是 ``calendar_availability()`` / ``CalendarAvailability``。
- 后续接真实交易所日历只需实现同一协议：聚合按 ``is_trading_day`` 逐日判定，
  周内假日/提前休市不算缺口，聚合逻辑无需改动。``expected_bar_count`` 与
  ``is_trading_day`` 必须自洽，不自洽时抛 ``CalendarContractError``。

单位与乘数（W0-A §4 M1-M8）
- ViewModel 层入口 ``assess_volume_caliber(series, instrument)`` 校验
  ``Series.volume_unit`` 与 ``Instrument.multiplier`` 一致性。
- ``multiplier=0`` 是 contract-v1 允许的「未登记」哨兵（schema ge=0），
  不得按 1 处理（W0-A M3 的 Gate ``quanto_multiplier`` 缺省默 1 就是反面教材）。
- contracts 缺乘数、coins/shares 与乘数矛盾、currency 非基础数量时，RVOL/AVWAP
  返回明确不可用原因（``rvol_reason`` / ``avwap_reason``），不做「先算再解释」。
"""

from __future__ import annotations

from calendar import timegm
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from enum import Enum
from types import MappingProxyType
from typing import Any, Protocol, Sequence, runtime_checkable

from app.schemas.trading_workspace import AvailabilityState, Instrument, Series
from app.services.research_horizons import (
    DAY as _HORIZONS_DAY,
)
from app.services.research_horizons import (
    MONDAY as _HORIZONS_MONDAY,
)
from app.services.research_horizons import (
    WEEK as _HORIZONS_WEEK,
)
from app.services.trading_workspace.profiles import VOLUME_UNITS, IdentityMismatchError

__all__ = [
    "AGGREGATION_PRECISION",
    "CALENDAR_CRYPTO_24X7",
    "CALENDAR_REGISTRY",
    "CALENDAR_TRADITIONAL_UNVERIFIED",
    "CRYPTO_24X7",
    "DAY_MS",
    "DEFAULT_CALENDAR_ID",
    "MONDAY_OFFSET_MS",
    "PERIOD_DAY",
    "PERIOD_WEEK",
    "REASON_CALENDAR_NOT_REGISTERED",
    "REASON_MULTIPLIER_MISSING",
    "REASON_NOT_BASE_QUANTITY",
    "REASON_TRADITIONAL_NOT_INTEGRATED",
    "REASON_VOLUME_UNIT_INVALID",
    "REASON_VOLUME_UNIT_MULTIPLIER_MISMATCH",
    "RULE_NOTES",
    "TRADITIONAL",
    "WEEKLY_RULE_VERSION",
    "WEEK_MS",
    "CalendarAvailability",
    "CalendarContractError",
    "CalendarNotIntegratedError",
    "Crypto24x7Calendar",
    "DailyBar",
    "IncompleteWeekReason",
    "IncompleteWeeklyInput",
    "MissingWeek",
    "SeriesPublicationError",
    "TradingCalendar",
    "TraditionalCalendar",
    "VolumeCaliber",
    "VolumeCaliberError",
    "VolumeCaliberUnavailable",
    "WeeklyAggregation",
    "WeeklyBar",
    "WeeklyBoundaryMissing",
    "WeeklyStatus",
    "aggregate_weekly",
    "assess_volume_caliber",
    "calendar_availability",
    "daily_bar_from_research_candle",
    "require_verified_calendar",
    "resolve_calendar",
    "week_start_ms",
]

# ---------------------------------------------------------------------------
# 规则版本与常量（周起点常量直接从 research_horizons 复用，不复制第二套）
# ---------------------------------------------------------------------------

WEEKLY_RULE_VERSION = "trading-workspace-weekly-v1"

DAY_MS = _HORIZONS_DAY
WEEK_MS = _HORIZONS_WEEK
MONDAY_OFFSET_MS = _HORIZONS_MONDAY

# 聚合环境与 research_horizons.weekly_context 的 localcontext(prec=34) 对齐：
# 7 根 18 位小数的量能相加在此精度内精确，不引入额外舍入。
AGGREGATION_PRECISION = 34

PERIOD_DAY = "1d"
PERIOD_WEEK = "1w"
_SUPPORTED_PERIODS = (PERIOD_DAY, PERIOD_WEEK)

CALENDAR_CRYPTO_24X7 = "crypto-24x7"
CALENDAR_TRADITIONAL_UNVERIFIED = "traditional-unverified"
DEFAULT_CALENDAR_ID = CALENDAR_CRYPTO_24X7

REASON_TRADITIONAL_NOT_INTEGRATED = "traditional_calendar_not_integrated"
REASON_CALENDAR_NOT_REGISTERED = "calendar_not_registered"
REASON_MULTIPLIER_MISSING = "multiplier_missing"
REASON_VOLUME_UNIT_MULTIPLIER_MISMATCH = "volume_unit_multiplier_mismatch"
REASON_NOT_BASE_QUANTITY = "volume_unit_not_base_quantity"
REASON_VOLUME_UNIT_INVALID = "volume_unit_invalid"

RULE_NOTES: dict[str, str] = {
    "week_definition": (
        "CRYPTO 完整周 = 周一 00:00 UTC 起 7 个完整日线（A01）。周起点 "
        "(ts_open - 4*DAY) // 7*DAY * 7*DAY + 4*DAY；常量复用 "
        "services/research_horizons.py 的 DAY/WEEK/MONDAY，不建第二套口径。"
    ),
    "incomplete_week": (
        "缺任一日 → 该周 incomplete_reason=missing_days，不可作正式确认输入，"
        "缺口日逐个上报（Open 时间 + UTC 日期）。整周缺失进 missing_weeks。"
        "不压缩日历时间、不用相邻周夜补、不把缺失日当 0 量。"
    ),
    "closed_only": (
        "周 OHLCV 只由 closed=True 且 ts_open + DAY <= closed_by_ms 的日线构成；"
        "未闭合/超出可知边界的日线只使所属周标记不完整，不进 OHLC"
        "（与 research_horizons 的 closed-only + cutoff 规则一致）。"
    ),
    "partial_edges": (
        "数据起点缺前几天 = leading_partial；数据终点未结束 = trailing_partial。"
        "两类都不冒充数据缺口（status=partial_edges），但同样不是确认输入。"
    ),
    "confirmation_gate": (
        "require_confirmation_input() 要求 closed_by_ms 已提供且无内部缺口；"
        "否则 raise IncompleteWeeklyInput/WeeklyBoundaryMissing。"
    ),
    "calendar": (
        "crypto-24x7 每日皆交易日；traditional-unverified 未接入，"
        "三个方法一律 raise CalendarNotIntegratedError，不用假日历冒充。"
    ),
    "volume_caliber": (
        "multiplier=0 表示未登记（不是 1）；contracts 缺乘数、coins/shares 与乘数"
        "矛盾时 RVOL/AVWAP 均不可用；currency 量只允许 RVOL 与近似 AVWAP。"
    ),
}


# ---------------------------------------------------------------------------
# 错误类型（明确拒绝，不静默降级）
# ---------------------------------------------------------------------------


class SeriesPublicationError(ValueError):
    """周K发布/日历/量能口径的明确拒绝基类。"""


class CalendarContractError(SeriesPublicationError):
    """日历自身不自洽（expected_bar_count 与 is_trading_day 打架）。"""


class CalendarNotIntegratedError(SeriesPublicationError):
    """日历未接入：上层据此显示「日历未接入」，不得用假日历兜底。"""

    def __init__(
        self,
        message: str,
        *,
        calendar_id: str,
        reason_code: str,
        availability: AvailabilityState,
    ) -> None:
        super().__init__(message)
        self.calendar_id = calendar_id
        self.reason_code = reason_code
        self.availability = availability


class WeeklyBoundaryMissing(SeriesPublicationError):
    """未提供可知边界（closed_by_ms）时无法断言周已终结，拒绝确认。"""

    code = "weekly_known_time_boundary_missing"


class IncompleteWeeklyInput(SeriesPublicationError):
    """存在内部缺口/空输入/无完整周：拒绝作为正式确认输入。"""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        status: WeeklyStatus,
        gaps: Sequence[str] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.gaps = tuple(gaps)


class VolumeCaliberError(SeriesPublicationError):
    """Series/Instrument 单位或乘数记录本身非法（无法评估口径）。"""


class VolumeCaliberUnavailable(SeriesPublicationError):
    """口径未核实：该指标不可用，返回明确原因而不是算一个不可信的数值。"""

    def __init__(self, message: str, *, metric: str, reason: str, series_id: str) -> None:
        super().__init__(message)
        self.metric = metric
        self.reason = reason
        self.series_id = series_id


# ---------------------------------------------------------------------------
# 枚举与时间辅助
# ---------------------------------------------------------------------------

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class IncompleteWeekReason(str, Enum):
    """周不完整的如实原因（complete=False 时必有且仅有一个主因）。"""

    MISSING_DAYS = "missing_days"  # 周内有应到未到的日线（数据缺口）
    LEADING_PARTIAL = "leading_partial"  # 数据起点之前的日子（不是缺口）
    TRAILING_PARTIAL = "trailing_partial"  # 周尚未结束 / 超出可知边界
    UNCLOSED_DAILY_BAR = "unclosed_daily_bar"  # 存在未闭合日线，不能定稿


class WeeklyStatus(str, Enum):
    """聚合整体状态；只有 READY 且提供边界时才可能通过确认门禁。"""

    EMPTY = "empty"
    READY = "ready"
    PARTIAL_EDGES = "partial_edges"
    HISTORY_GAPPED = "history_gapped"


def _require_int_ms(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be int epoch milliseconds, got {type(value).__name__}")
    if value < 0:
        raise ValueError(f"{name} must be >= 0, got {value}")
    return value


def _require_decimal(
    name: str, value: Any, *, minimum: Decimal | None = None, strict: bool = False
) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, Decimal):
        raise TypeError(f"{name} must be Decimal, got {type(value).__name__}")
    if not value.is_finite():
        raise ValueError(f"{name} must be finite, got {value!r}")
    if minimum is not None:
        if strict and value <= minimum:
            raise ValueError(f"{name} must be > {minimum}, got {value}")
        if not strict and value < minimum:
            raise ValueError(f"{name} must be >= {minimum}, got {value}")
    return value


def _utc_date(ts_open: int) -> date:
    """UTC epoch 毫秒 → UTC 日期（datetime 基线加法，负值也稳定）。"""
    return (_EPOCH + timedelta(milliseconds=ts_open)).date()


def _date_ms(day: date) -> int:
    if isinstance(day, datetime):
        raise TypeError("expected datetime.date (UTC calendar date), got datetime")
    if not isinstance(day, date):
        raise TypeError(f"expected datetime.date, got {type(day).__name__}")
    return timegm(day.timetuple()) * 1000


def week_start_ms(ts_open: int) -> int:
    """返回 ts_open 所属周的周一 00:00 UTC（epoch 毫秒）。

    与 research_horizons.weekly_context 的分组式
    ``(bar.ts_open - MONDAY) // WEEK * WEEK + MONDAY`` 完全一致。
    """
    _require_int_ms("week_start_ms.ts_open", ts_open)
    return (ts_open - MONDAY_OFFSET_MS) // WEEK_MS * WEEK_MS + MONDAY_OFFSET_MS


def _validate_day_aligned(name: str, ts_open: int, *, start: int | None = None) -> None:
    if ts_open % DAY_MS:
        raise ValueError(
            f"{name} must be aligned to 00:00 UTC (ts_open % {DAY_MS} == 0), got {ts_open}"
        )
    if start is not None and not start <= ts_open < start + WEEK_MS:
        # 不能比较 ts_open % WEEK_MS：epoch 是周四，周日之后余数会回绕。
        raise ValueError(f"{name} is not a day of the week starting at {start}: {ts_open}")


# ---------------------------------------------------------------------------
# 日线输入（发布侧独立结构，解除 ResearchSeries 四币/OKX 硬编码）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DailyBar:
    """周K聚合的日线输入：UTC 日对齐、Decimal 精确、closed 显式。

    与 ``app.schemas.research.ResearchCandle`` 形状一致，但不绑定
    provider/asset/timeframe 的字面量枚举（W0-A G1：发布侧不得再被
    ResearchSeries 的四币 + OKX + USDT 硬编码裁剪）。
    """

    ts_open: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    quote_volume: Decimal
    closed: bool = True

    def __post_init__(self) -> None:
        _require_int_ms("daily bar ts_open", self.ts_open)
        _validate_day_aligned("daily bar ts_open", self.ts_open)
        for name in ("open", "high", "low", "close"):
            _require_decimal(
                f"daily bar {name}", getattr(self, name), minimum=Decimal(0), strict=True
            )
        for name in ("volume", "quote_volume"):
            _require_decimal(f"daily bar {name}", getattr(self, name), minimum=Decimal(0))
        if self.high < max(self.open, self.close, self.low):
            raise ValueError("daily bar high is inconsistent with open/close/low")
        if self.low > min(self.open, self.close, self.high):
            raise ValueError("daily bar low is inconsistent with open/close/high")
        if not isinstance(self.closed, bool):
            raise TypeError(f"daily bar closed must be bool, got {type(self.closed).__name__}")


def daily_bar_from_research_candle(candle: Any) -> DailyBar:
    """把归档日线（research.ResearchCandle 形状）适配为 DailyBar。

    鸭子类型适配：只读取 ts_open/open/high/low/close/volume/quote_volume/closed，
    避免发布侧反向依赖 ResearchSeries 的身份字面量。float 输入由 DailyBar 拒绝。
    """
    try:
        return DailyBar(
            ts_open=candle.ts_open,
            open=candle.open,
            high=candle.high,
            low=candle.low,
            close=candle.close,
            volume=candle.volume,
            quote_volume=candle.quote_volume,
            closed=candle.closed,
        )
    except AttributeError as exc:  # 明确报缺字段，不猜默认值
        raise TypeError(f"object is not a daily candle: {exc}") from None


# ---------------------------------------------------------------------------
# 周K输出
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WeeklyBar:
    """单周聚合（含完整性判定与逐日缺口上报）。

    ``ts_open`` = 周一 00:00 UTC，``ts_close`` = ts_open + 7 天（右开）。
    ``complete`` 由 ``incomplete_reason is None`` 推导，因此不存在
    「complete=True 但有缺口」的矛盾状态。
    """

    ts_open: int
    ts_close: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    quote_volume: Decimal
    bar_count: int
    expected_bar_count: int
    calendar_id: str
    missing_day_opens_ms: tuple[int, ...] = ()
    pending_day_opens_ms: tuple[int, ...] = ()
    incomplete_reason: IncompleteWeekReason | None = None

    def __post_init__(self) -> None:
        _require_int_ms("weekly bar ts_open", self.ts_open)
        if self.ts_close != self.ts_open + WEEK_MS:
            raise ValueError("weekly bar ts_close must equal ts_open + 7 days")
        if week_start_ms(self.ts_open) != self.ts_open:
            raise ValueError("weekly bar ts_open must be a Monday 00:00 UTC week start")
        for name in ("open", "high", "low", "close"):
            _require_decimal(
                f"weekly bar {name}", getattr(self, name), minimum=Decimal(0), strict=True
            )
        for name in ("volume", "quote_volume"):
            _require_decimal(f"weekly bar {name}", getattr(self, name), minimum=Decimal(0))
        if self.high < max(self.open, self.close, self.low):
            raise ValueError("weekly bar high is inconsistent with open/close/low")
        if self.low > min(self.open, self.close, self.high):
            raise ValueError("weekly bar low is inconsistent with open/close/high")
        if isinstance(self.bar_count, bool) or not isinstance(self.bar_count, int):
            raise TypeError("weekly bar bar_count must be int")
        if isinstance(self.expected_bar_count, bool) or not isinstance(
            self.expected_bar_count, int
        ):
            raise TypeError("weekly bar expected_bar_count must be int")
        if not 1 <= self.bar_count <= 7:
            raise ValueError(f"weekly bar bar_count must be within 1..7, got {self.bar_count}")
        if not 1 <= self.expected_bar_count <= 7:
            raise ValueError(
                f"weekly bar expected_bar_count must be within 1..7, got {self.expected_bar_count}"
            )
        if not isinstance(self.calendar_id, str) or not self.calendar_id.strip():
            raise ValueError("weekly bar calendar_id must not be blank")
        _validate_week_day_offsets(
            "weekly bar missing_day_opens_ms", self.missing_day_opens_ms, self.ts_open
        )
        _validate_week_day_offsets(
            "weekly bar pending_day_opens_ms", self.pending_day_opens_ms, self.ts_open
        )
        overlap = set(self.missing_day_opens_ms) & set(self.pending_day_opens_ms)
        if overlap:
            raise ValueError(f"weekly bar missing/pending days overlap: {sorted(overlap)}")
        if self.incomplete_reason is not None and not isinstance(
            self.incomplete_reason, IncompleteWeekReason
        ):
            raise TypeError(
                "weekly bar incomplete_reason must be IncompleteWeekReason or None, "
                f"got {type(self.incomplete_reason).__name__}"
            )
        if self.incomplete_reason is None:
            if self.missing_day_opens_ms or self.pending_day_opens_ms:
                raise ValueError("complete week must not report missing/pending days")
            if self.bar_count != self.expected_bar_count:
                raise ValueError(
                    "complete week must have bar_count == expected_bar_count, "
                    f"got {self.bar_count} vs {self.expected_bar_count}"
                )

    @property
    def complete(self) -> bool:
        """完整周 = 7 个（或日历期望的全部）已闭合日线，可作确认输入。"""
        return self.incomplete_reason is None

    @property
    def missing_dates(self) -> tuple[str, ...]:
        """应到未到的 UTC 日期（ISO），逐日上报，不折算成一根。"""
        return tuple(_utc_date(ts).isoformat() for ts in self.missing_day_opens_ms)

    @property
    def pending_dates(self) -> tuple[str, ...]:
        """超出可知边界、尚不可断言缺失的 UTC 日期。"""
        return tuple(_utc_date(ts).isoformat() for ts in self.pending_day_opens_ms)


def _validate_week_day_offsets(name: str, values: tuple[int, ...], week_start: int) -> None:
    if not isinstance(values, tuple):
        raise TypeError(f"{name} must be a tuple of int epoch milliseconds")
    previous: int | None = None
    for value in values:
        _require_int_ms(name, value)
        _validate_day_aligned(name, value, start=week_start)
        if not week_start <= value < week_start + WEEK_MS:
            raise ValueError(f"{name} contains a day outside the week: {value}")
        if previous is not None and value <= previous:
            raise ValueError(f"{name} must be strictly increasing")
        previous = value


@dataclass(frozen=True, slots=True)
class MissingWeek:
    """整周无任何日线的记录（不伪造 OHLC，只报缺失日期）。"""

    ts_open: int
    ts_close: int
    calendar_id: str
    trading_day_opens_ms: tuple[int, ...]

    def __post_init__(self) -> None:
        _require_int_ms("missing week ts_open", self.ts_open)
        if self.ts_close != self.ts_open + WEEK_MS:
            raise ValueError("missing week ts_close must equal ts_open + 7 days")
        if week_start_ms(self.ts_open) != self.ts_open:
            raise ValueError("missing week ts_open must be a Monday 00:00 UTC week start")
        _validate_week_day_offsets(
            "missing week trading_day_opens_ms", self.trading_day_opens_ms, self.ts_open
        )

    @property
    def missing_dates(self) -> tuple[str, ...]:
        return tuple(_utc_date(ts).isoformat() for ts in self.trading_day_opens_ms)


@dataclass(frozen=True, slots=True)
class WeeklyAggregation:
    """可独立读取的周K发布输入（weeks + 缺口 + 口径身份）。

    消费方口径：
    - 展示/图表：``weeks``（含不完整周，必须读 ``complete``）；
    - 正式确认：只能走 ``require_confirmation_input()``；
    - 趋势/指标：``contiguous_complete_weeks()`` 取末端连续完整段；
    - 量能字段出厂前必须查 ``volume_publishable``（W0-A §6.3：周量不得带着
      未声明口径出厂）。
    """

    calendar_id: str
    weeks: tuple[WeeklyBar, ...]
    missing_weeks: tuple[MissingWeek, ...]
    closed_by_ms: int | None
    volume_caliber: VolumeCaliber | None = None
    rule_version: str = WEEKLY_RULE_VERSION
    # 整周只有未闭合/超出可知边界的日线：不产出最终 OHLC（进不了 weeks），
    # 但必须列出周起点，避免「最新一周悄悄消失」被误读成没有这一周。
    pending_week_opens_ms: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.calendar_id, str) or not self.calendar_id.strip():
            raise ValueError("weekly aggregation calendar_id must not be blank")
        if self.closed_by_ms is not None:
            _require_int_ms("weekly aggregation closed_by_ms", self.closed_by_ms)
        previous: int | None = None
        for week in self.weeks:
            if not isinstance(week, WeeklyBar):
                raise TypeError(f"weeks must contain WeeklyBar, got {type(week).__name__}")
            if week.calendar_id != self.calendar_id:
                raise ValueError(
                    f"weekly bar calendar {week.calendar_id!r} != aggregation {self.calendar_id!r}"
                )
            if previous is not None and week.ts_open <= previous:
                raise ValueError("weekly bars must be strictly increasing and unique")
            previous = week.ts_open
        occupied = {week.ts_open for week in self.weeks}
        for missing in self.missing_weeks:
            if not isinstance(missing, MissingWeek):
                raise TypeError("missing_weeks must contain MissingWeek")
            if missing.calendar_id != self.calendar_id:
                raise ValueError("missing week calendar_id mismatch")
            if missing.ts_open in occupied:
                raise ValueError("missing week overlaps an emitted weekly bar")
            occupied.add(missing.ts_open)
        if tuple(sorted(self.pending_week_opens_ms)) != self.pending_week_opens_ms:
            raise ValueError("pending_week_opens_ms must be sorted and unique")
        for start in self.pending_week_opens_ms:
            _require_int_ms("pending week ts_open", start)
            if week_start_ms(start) != start:
                raise ValueError("pending week ts_open must be a Monday 00:00 UTC week start")
            if start in occupied:
                raise ValueError("pending week overlaps an emitted weekly bar")

    @property
    def boundary_supplied(self) -> bool:
        """是否提供「截至何时可知」的边界；缺边界时无法断言周已终结。"""
        return self.closed_by_ms is not None

    @property
    def status(self) -> WeeklyStatus:
        if not self.weeks:
            # 有输入但一根已终结日线都没有：是「未定稿」而不是「没有任何数据」，
            # 用 PARTIAL_EDGES 表达，避免把 pending 周报成空。
            return WeeklyStatus.PARTIAL_EDGES if self.pending_week_opens_ms else WeeklyStatus.EMPTY
        if self.missing_weeks:
            return WeeklyStatus.HISTORY_GAPPED
        severe = (IncompleteWeekReason.MISSING_DAYS, IncompleteWeekReason.UNCLOSED_DAILY_BAR)
        if any(week.incomplete_reason in severe for week in self.weeks):
            return WeeklyStatus.HISTORY_GAPPED
        # 未定稿周若夹在已发布周之间，等于序列中间断了一周——不能因为
        # 「没有历史缺口」就把它当成连续历史（会把中断的周序列当连续输入）。
        if self._interleaved_pending_weeks():
            return WeeklyStatus.HISTORY_GAPPED
        if any(not week.complete for week in self.weeks):
            return WeeklyStatus.PARTIAL_EDGES
        return WeeklyStatus.READY

    def _interleaved_pending_weeks(self) -> tuple[int, ...]:
        """夹在已发布周区间内部的未定稿周（序列中断，不是尾部未定稿）。"""
        if not self.weeks or not self.pending_week_opens_ms:
            return ()
        first, last = self.weeks[0].ts_open, self.weeks[-1].ts_open
        return tuple(start for start in self.pending_week_opens_ms if first < start < last)

    @property
    def pending_week_dates(self) -> tuple[str, ...]:
        """只有未定稿日线的周起点（周一 ISO 日期），逐周上报。"""
        return tuple(_utc_date(ts).isoformat() for ts in self.pending_week_opens_ms)

    @property
    def complete_weeks(self) -> tuple[WeeklyBar, ...]:
        """全部完整周（顺序保持）；调用方仍需自行判断连续性。"""
        return tuple(week for week in self.weeks if week.complete)

    @property
    def incomplete_weeks(self) -> tuple[WeeklyBar, ...]:
        return tuple(week for week in self.weeks if not week.complete)

    @property
    def gap_codes(self) -> tuple[str, ...]:
        """去重后的缺口原因码（供错误上报/前端文案），保持首次出现顺序。"""
        codes: list[str] = []
        if self.missing_weeks:
            codes.append("missing_week")
        if self._interleaved_pending_weeks():
            codes.append("pending_week_interleaved")
        for week in self.incomplete_weeks:
            if week.incomplete_reason is not None:
                codes.append(week.incomplete_reason.value)
        return tuple(dict.fromkeys(codes))

    def contiguous_complete_weeks(self) -> tuple[WeeklyBar, ...]:
        """末端连续完整周段（相邻周差必须正好 7 天）；缺口处截断。"""
        run: list[WeeklyBar] = []
        for week in reversed(self.weeks):
            if not week.complete:
                break
            if run and run[-1].ts_open - week.ts_open != WEEK_MS:
                break
            run.append(week)
        return tuple(reversed(run))

    def require_confirmation_input(self) -> tuple[WeeklyBar, ...]:
        """唯一「可作正式确认输入」的出口；不合格时 raise，不返回半套周K。"""
        if not self.boundary_supplied:
            raise WeeklyBoundaryMissing(
                "weekly confirmation requires closed_by_ms (known-time boundary); "
                "without it a week cannot be asserted final"
            )
        status = self.status
        if status is WeeklyStatus.EMPTY:
            raise IncompleteWeeklyInput(
                "no weekly bars are available for confirmation",
                code="weekly_input_empty",
                status=status,
                gaps=self.gap_codes,
            )
        if status is WeeklyStatus.HISTORY_GAPPED:
            raise IncompleteWeeklyInput(
                "weekly history contains internal gaps; incomplete weeks are not "
                f"confirmation inputs (gaps: {', '.join(self.gap_codes)})",
                code="weekly_history_gapped",
                status=status,
                gaps=self.gap_codes,
            )
        complete = self.complete_weeks
        if not complete:
            raise IncompleteWeeklyInput(
                "no complete week is available for confirmation",
                code="weekly_no_complete_week",
                status=status,
                gaps=self.gap_codes,
            )
        return complete

    @property
    def volume_publishable(self) -> bool:
        """周量能否出厂：必须带上已核实的量能口径（W0-A G-M1）。"""
        return self.volume_caliber is not None and self.volume_caliber.quantity_verified

    @property
    def volume_publish_reason(self) -> str | None:
        if self.volume_caliber is None:
            return "volume_caliber_not_supplied"
        return self.volume_caliber.quantity_reason


# ---------------------------------------------------------------------------
# 市场日历
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CalendarAvailability:
    """日历可用态（与市场方向无关；not_applicable 不得渲染成风险结论）。"""

    calendar_id: str
    state: AvailabilityState
    reason_code: str | None = None
    detail: str = ""
    evidence: str = ""

    @property
    def usable(self) -> bool:
        return self.state is AvailabilityState.READY


@runtime_checkable
class TradingCalendar(Protocol):
    """市场日历协议：交易日判定 + 周期期望根数 + 周聚合。

    ``is_trading_day`` 是日级真值，``expected_bar_count`` 是计数便捷入口，
    两者必须自洽；聚合按日判定，因此周内假日/提前休市天然不算缺口。
    """

    calendar_id: str
    availability: CalendarAvailability

    def is_trading_day(self, day: date) -> bool:
        """day 是 UTC 日历日期；返回该日是否为交易日。"""
        ...

    def expected_bar_count(self, period: str, *, start: date | None = None) -> int:
        """period='1d' 返回该日期望根数；'1w' 返回 start 所在周期望根数。"""
        ...

    def aggregate_weekly(
        self,
        daily_bars: Sequence[DailyBar],
        *,
        closed_by_ms: int | None = None,
        volume_caliber: VolumeCaliber | None = None,
    ) -> WeeklyAggregation:
        """按本日历聚合周K；不完整周如实标记，绝不伪造完整周。"""
        ...


@dataclass(frozen=True, slots=True)
class Crypto24x7Calendar:
    """crypto-24x7：连续交易，周一 00:00 UTC 起 7 个完整日线为一周。"""

    calendar_id: str = CALENDAR_CRYPTO_24X7

    @property
    def availability(self) -> CalendarAvailability:
        return CalendarAvailability(
            calendar_id=self.calendar_id,
            state=AvailabilityState.READY,
            reason_code=None,
            detail="crypto trades continuously; every UTC day is a trading day",
            evidence="algorithm spec 2026-11-11 §4 A01; W0-A §3 crypto-24x7",
        )

    def is_trading_day(self, day: date) -> bool:
        _date_ms(day)  # 类型校验：date（不是 datetime、不是字符串）
        return True

    def expected_bar_count(self, period: str, *, start: date | None = None) -> int:
        if period not in _SUPPORTED_PERIODS:
            raise ValueError(
                f"unsupported period {period!r}; expected one of {list(_SUPPORTED_PERIODS)}"
            )
        if start is None:
            raise ValueError(f"expected_bar_count({period!r}) requires start date")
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
        return aggregate_weekly(
            daily_bars,
            calendar=self,
            closed_by_ms=closed_by_ms,
            volume_caliber=volume_caliber,
        )


@dataclass(frozen=True, slots=True)
class TraditionalCalendar:
    """traditional-unverified：未接入的真实缺口，禁止用它猜交易日。

    W0-A §3 / G-X1：仓库内没有任何 NYSE/COMEX 假日、半日、夏令时或换月规则，
    唯一交易所日历是 SSE 2026（不同市场）。因此本对象**只声明不可用**：
    is_trading_day / expected_bar_count / aggregate_weekly 全部 raise，
    由上层显示「日历未接入」，而不是用 7×24 或周末规则冒充。
    """

    calendar_id: str = CALENDAR_TRADITIONAL_UNVERIFIED
    market_label: str = "NYSE/COMEX"

    @property
    def availability(self) -> CalendarAvailability:
        return CalendarAvailability(
            calendar_id=self.calendar_id,
            state=AvailabilityState.NOT_APPLICABLE,
            reason_code=REASON_TRADITIONAL_NOT_INTEGRATED,
            detail=(
                f"{self.market_label} trading calendar is not integrated: holidays, "
                "early closes, DST sessions and roll rules are absent"
            ),
            evidence="W0-A §3 / G-X1 (docs/execution/w0a-source-calendar-gaps-20261116.md)",
        )

    def _refuse(self, method: str) -> CalendarNotIntegratedError:
        availability = self.availability
        return CalendarNotIntegratedError(
            f"{self.calendar_id}.{method} refused: {availability.detail}; "
            "upper layer must render 'calendar not integrated' instead of guessing a calendar",
            calendar_id=self.calendar_id,
            reason_code=REASON_TRADITIONAL_NOT_INTEGRATED,
            availability=availability.state,
        )

    def is_trading_day(self, day: date) -> bool:
        raise self._refuse("is_trading_day")

    def expected_bar_count(self, period: str, *, start: date | None = None) -> int:
        raise self._refuse("expected_bar_count")

    def aggregate_weekly(
        self,
        daily_bars: Sequence[DailyBar],
        *,
        closed_by_ms: int | None = None,
        volume_caliber: VolumeCaliber | None = None,
    ) -> WeeklyAggregation:
        raise self._refuse("aggregate_weekly")


CRYPTO_24X7 = Crypto24x7Calendar()
TRADITIONAL = TraditionalCalendar()

_CALENDAR_REGISTRY_MUTABLE: dict[str, Any] = {
    CRYPTO_24X7.calendar_id: CRYPTO_24X7,
    TRADITIONAL.calendar_id: TRADITIONAL,
}
CALENDAR_REGISTRY: MappingProxyType[str, Any] = MappingProxyType(_CALENDAR_REGISTRY_MUTABLE)


def register_calendar(calendar: Any) -> None:
    """登记一个 ``TradingCalendar`` 实现（P08.1 的 NYSE 日历由此接入）。

    equity_calendar 依赖本模块的协议与错误类型，反向 import 会成环，因此改由
    调用方（或 equity_calendar 模块导入时）显式登记。重复 id 覆盖是允许的：
    登记表以「最新登记的实现」为准，便于测试替换。
    """
    calendar_id = getattr(calendar, "calendar_id", None)
    if not isinstance(calendar_id, str) or not calendar_id.strip():
        raise ValueError("calendar must expose a non-blank calendar_id")
    _CALENDAR_REGISTRY_MUTABLE[calendar_id] = calendar


def resolve_calendar(calendar_id: str) -> TradingCalendar:
    """按 id 取日历对象；未注册 id 明确拒绝（不返回默认日历顶替）。"""
    if not isinstance(calendar_id, str) or not calendar_id.strip():
        raise CalendarNotIntegratedError(
            "calendar_id must be a non-blank string",
            calendar_id=str(calendar_id),
            reason_code=REASON_CALENDAR_NOT_REGISTERED,
            availability=AvailabilityState.UNAVAILABLE,
        )
    calendar = CALENDAR_REGISTRY.get(calendar_id)
    if calendar is None:
        raise CalendarNotIntegratedError(
            f"calendar_id {calendar_id!r} is not registered; "
            f"known calendars: {sorted(CALENDAR_REGISTRY)}",
            calendar_id=calendar_id,
            reason_code=REASON_CALENDAR_NOT_REGISTERED,
            availability=AvailabilityState.UNAVAILABLE,
        )
    return calendar


def require_verified_calendar(calendar_id: str) -> TradingCalendar:
    """只返回可用的日历；traditional 等未接入日历在这里就被拦下。"""
    calendar = resolve_calendar(calendar_id)
    availability = calendar.availability
    if not availability.usable:
        raise CalendarNotIntegratedError(
            f"calendar_id {calendar_id!r} is not usable: {availability.detail}",
            calendar_id=calendar_id,
            reason_code=availability.reason_code or REASON_CALENDAR_NOT_REGISTERED,
            availability=availability.state,
        )
    return calendar


def calendar_availability(calendar_id: str) -> CalendarAvailability:
    """不抛异常的可用态查询（前端「日历未接入」提示用）。"""
    calendar = CALENDAR_REGISTRY.get(calendar_id)
    if calendar is None:
        return CalendarAvailability(
            calendar_id=str(calendar_id),
            state=AvailabilityState.UNAVAILABLE,
            reason_code=REASON_CALENDAR_NOT_REGISTERED,
            detail=f"calendar_id {calendar_id!r} is not registered",
            evidence="trading-workspace calendar registry",
        )
    return calendar.availability


# ---------------------------------------------------------------------------
# 单位 / 乘数口径（ViewModel 层校验，W0-A M1-M8）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class VolumeCaliber:
    """一条 Series × Instrument 的量能口径评估结果。

    语义约定：``multiplier`` = 「一个 volume 单位对应的标的数量」。因此
    - volume_unit='contracts'：contracts × multiplier = 标的数量，缺乘数不可算；
    - volume_unit='coins'/'shares'：量已是标的单位，multiplier 必须为 1；
    - volume_unit='currency'：量是报价币名义金额，不是标的数量，真实 VWAP 不可算
      （A01：无可核验成交量的指数/现货代理不强行计算真实 VWAP）。
    """

    series_id: str
    instrument_id: str
    volume_unit: str
    multiplier: Decimal
    rvol_reason: str | None
    avwap_reason: str | None
    avwap_approximate_reason: str | None
    quantity_reason: str | None
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.volume_unit not in VOLUME_UNITS:
            raise VolumeCaliberError(
                f"{REASON_VOLUME_UNIT_INVALID}: {self.volume_unit!r} must be one of "
                f"{list(VOLUME_UNITS)}"
            )
        _require_decimal("volume caliber multiplier", self.multiplier, minimum=Decimal(0))

    @property
    def rvol_available(self) -> bool:
        return self.rvol_reason is None

    @property
    def avwap_available(self) -> bool:
        return self.avwap_reason is None

    @property
    def avwap_approximate_available(self) -> bool:
        return self.avwap_approximate_reason is None

    @property
    def quantity_verified(self) -> bool:
        """量能口径是否已核实（周量发布的前提，W0-A §6.3）。"""
        return self.quantity_reason is None

    def availability(self, metric: str) -> AvailabilityState:
        if metric == "rvol20":
            return AvailabilityState.READY if self.rvol_available else AvailabilityState.UNAVAILABLE
        if metric == "avwap":
            return (
                AvailabilityState.READY if self.avwap_available else AvailabilityState.UNAVAILABLE
            )
        if metric == "avwap_approximate":
            return (
                AvailabilityState.READY
                if self.avwap_approximate_available
                else AvailabilityState.UNAVAILABLE
            )
        raise ValueError(f"unknown volume metric {metric!r}")

    def require_rvol(self) -> None:
        if not self.rvol_available:
            raise VolumeCaliberUnavailable(
                f"RVOL20 is unavailable for series {self.series_id!r}: {self.rvol_reason}",
                metric="rvol20",
                reason=str(self.rvol_reason),
                series_id=self.series_id,
            )

    def require_avwap(self, *, approximate: bool = False) -> None:
        reason = self.avwap_approximate_reason if approximate else self.avwap_reason
        if reason is not None:
            metric = "avwap_approximate" if approximate else "avwap"
            raise VolumeCaliberUnavailable(
                f"{metric} is unavailable for series {self.series_id!r}: {reason}",
                metric=metric,
                reason=reason,
                series_id=self.series_id,
            )


def assess_volume_caliber(series: Series, instrument: Instrument) -> VolumeCaliber:
    """ViewModel 层口径门禁：校验 Series.volume_unit 与 instrument.multiplier。

    返回带明确不可用原因的 ``VolumeCaliber``；任何跨身份引用（series 指向另一个
    instrument）直接抛 IdentityMismatchError（G-D01 跨身份混用 0 次）。
    """
    if not isinstance(series, Series):
        raise TypeError(f"series must be contract-v1 Series, got {type(series).__name__}")
    if not isinstance(instrument, Instrument):
        raise TypeError(
            f"instrument must be contract-v1 Instrument, got {type(instrument).__name__}"
        )
    if series.instrument_id != instrument.instrument_id:
        raise IdentityMismatchError(
            f"series {series.series_id!r} references instrument {series.instrument_id!r} "
            f"but was assessed against {instrument.instrument_id!r} (cross-identity refused)"
        )

    unit = series.volume_unit
    if unit not in VOLUME_UNITS:
        raise VolumeCaliberError(
            f"{REASON_VOLUME_UNIT_INVALID}: series {series.series_id!r} volume_unit "
            f"{unit!r} must be one of {list(VOLUME_UNITS)}"
        )
    multiplier = instrument.multiplier
    _require_decimal("instrument.multiplier", multiplier, minimum=Decimal(0))

    notes: list[str] = []
    if unit == "currency":
        # 报价币名义额：RVOL 仍是「名义成交额相对自身历史」的比率，可用；
        # 真实 VWAP 需要标的数量，不可得（A01 明令不强行计算）。
        rvol_reason: str | None = None
        avwap_reason: str | None = REASON_NOT_BASE_QUANTITY
        avwap_approximate_reason: str | None = None
        quantity_reason: str | None = REASON_NOT_BASE_QUANTITY
        notes.append(
            "volume is quote-currency notional: RVOL is notional-based, exact AVWAP needs "
            "base quantity; only the HLC3 approximate AVWAP may be labelled explicitly"
        )
    elif multiplier <= 0:
        # contract-v1 允许 multiplier=0 表示「未登记」；绝不按 1 处理（W0-A M1/M3）。
        reason = REASON_MULTIPLIER_MISSING
        rvol_reason = avwap_reason = avwap_approximate_reason = reason
        quantity_reason = reason
        notes.append(
            "instrument.multiplier is 0/unregistered: contract-specified volume cannot be "
            "converted; RVOL/AVWAP stay unavailable until the multiplier is registered"
        )
    elif unit in ("coins", "shares") and multiplier != 1:
        reason = REASON_VOLUME_UNIT_MULTIPLIER_MISMATCH
        rvol_reason = avwap_reason = avwap_approximate_reason = reason
        quantity_reason = reason
        notes.append(
            f"series declares {unit} volume but instrument.multiplier={multiplier} != 1: "
            "one of the two declarations is wrong; refusing to launder the ambiguity"
        )
    else:
        rvol_reason = avwap_reason = avwap_approximate_reason = None
        quantity_reason = None
        notes.append(f"volume caliber verified: {unit} x multiplier {multiplier} = base quantity")

    return VolumeCaliber(
        series_id=series.series_id,
        instrument_id=instrument.instrument_id,
        volume_unit=unit,
        multiplier=multiplier,
        rvol_reason=rvol_reason,
        avwap_reason=avwap_reason,
        avwap_approximate_reason=avwap_approximate_reason,
        quantity_reason=quantity_reason,
        notes=tuple(notes),
    )


# ---------------------------------------------------------------------------
# 周聚合实现
# ---------------------------------------------------------------------------


def _prepare_bars(daily_bars: Sequence[DailyBar]) -> list[DailyBar]:
    items = list(daily_bars)
    for index, bar in enumerate(items):
        if not isinstance(bar, DailyBar):
            raise TypeError(
                f"daily_bars[{index}] must be DailyBar, got {type(bar).__name__} "
                "(use daily_bar_from_research_candle for archive candles)"
            )
    stamps = [bar.ts_open for bar in items]
    if len(stamps) != len(set(stamps)):
        raise ValueError("duplicate_daily_bar: daily bars must have unique ts_open")
    items.sort(key=lambda bar: bar.ts_open)
    return items


def _expected_opens_ms(calendar: TradingCalendar, week_start: int) -> tuple[int, ...]:
    """按日历逐日判定该周的期望日线开盘时刻（假日自然缺席，不算缺口）。"""
    start_date = _utc_date(week_start)
    opens = tuple(
        week_start + offset * DAY_MS
        for offset in range(7)
        if calendar.is_trading_day(start_date + timedelta(days=offset))
    )
    counted = calendar.expected_bar_count(PERIOD_WEEK, start=start_date)
    if counted != len(opens):
        raise CalendarContractError(
            f"calendar {calendar.calendar_id!r} is self-inconsistent for week "
            f"{start_date.isoformat()}: expected_bar_count('1w')={counted} but "
            f"is_trading_day yields {len(opens)} trading days"
        )
    return opens


def _split_missing(
    missing: Sequence[int],
    cutoff: int | None,
    *,
    is_last_group: bool,
) -> tuple[list[int], list[int]]:
    """把缺失日拆成「已到可知窗口内的缺口」与「尚不可知的待定日」。

    无 known-time 边界时，最后一组的缺失一律按待定处理：没有 as-of 时钟就无法
    断言某日「该到未到」，此时确认门禁会因缺边界而拒绝（不靠猜测）。
    """
    if cutoff is None:
        if is_last_group:
            return [], list(missing)
        return list(missing), []
    in_window = [ts for ts in missing if ts + DAY_MS <= cutoff]
    pending = [ts for ts in missing if ts + DAY_MS > cutoff]
    return in_window, pending


def aggregate_weekly(
    daily_bars: Sequence[DailyBar],
    *,
    calendar: TradingCalendar,
    closed_by_ms: int | None = None,
    volume_caliber: VolumeCaliber | None = None,
) -> WeeklyAggregation:
    """把日线聚合成周K发布输入（周一 00:00 UTC 起 7 个完整日线）。

    - ``closed_by_ms`` 是已知时间边界（右开）：``ts_open + DAY <= closed_by_ms``
      的日线才算已终结；缺省时无法断言周终结，确认门禁会拒绝。
    - 缺任一日：该周 ``complete=False`` 且上报缺口日；整周缺失进 missing_weeks。
    - 不使用任何日线（也不补 0）填充缺口；不把未闭合/未来日线混进 OHLC。
    """
    if not isinstance(calendar, TradingCalendar):
        raise TypeError(
            "calendar must implement TradingCalendar (is_trading_day/expected_bar_count/"
            f"aggregate_weekly), got {type(calendar).__name__}"
        )
    cutoff: int | None = None
    if closed_by_ms is not None:
        cutoff = _require_int_ms("closed_by_ms", closed_by_ms)
    if volume_caliber is not None and not isinstance(volume_caliber, VolumeCaliber):
        raise TypeError(
            f"volume_caliber must be VolumeCaliber or None, got {type(volume_caliber).__name__}"
        )

    calendar_id = calendar.calendar_id
    bars = _prepare_bars(daily_bars)

    admitted: dict[int, list[DailyBar]] = defaultdict(list)
    unclosed: dict[int, list[DailyBar]] = defaultdict(list)
    beyond_cutoff: dict[int, list[DailyBar]] = defaultdict(list)
    for bar in bars:
        start = week_start_ms(bar.ts_open)
        if not bar.closed:
            unclosed[start].append(bar)
            continue
        if cutoff is not None and bar.ts_open + DAY_MS > cutoff:
            beyond_cutoff[start].append(bar)
            continue
        admitted[start].append(bar)

    starts = sorted(admitted)
    # 整周只有未闭合/超出可知边界的日线：不产出最终 OHLC（不能拿成型K冒充周K），
    # 但必须列出周起点——否则「最新一周」会悄悄消失，被误读成没有这一周。
    pending_week_opens = tuple(
        sorted(start for start in set(unclosed) | set(beyond_cutoff) if start not in set(admitted))
    )
    if not starts:
        return WeeklyAggregation(
            calendar_id=calendar_id,
            weeks=(),
            missing_weeks=(),
            closed_by_ms=cutoff,
            volume_caliber=volume_caliber,
            pending_week_opens_ms=pending_week_opens,
        )

    last_start = starts[-1]
    weeks: list[WeeklyBar] = []
    for start in starts:
        group = admitted[start]
        week_end = start + WEEK_MS
        expected = _expected_opens_ms(calendar, start)
        if not expected:
            raise CalendarContractError(
                f"calendar {calendar_id!r} declares zero trading days for week starting "
                f"{_utc_date(start).isoformat()} but input contains {len(group)} daily bar(s)"
            )
        present = {bar.ts_open for bar in group}
        off_calendar = present - set(expected)
        if off_calendar:
            raise ValueError(
                "daily_bar_outside_calendar: "
                f"calendar {calendar_id!r} declares "
                f"{sorted(_utc_date(ts).isoformat() for ts in off_calendar)} non-trading "
                f"but input carries daily bars there (week {_utc_date(start).isoformat()})"
            )
        missing_all = [ts for ts in expected if ts not in present]
        missing_in_window, pending = _split_missing(
            missing_all, cutoff, is_last_group=start == last_start
        )

        # 输入里已有但超出可知边界的日线：不是缺口，是「尚不可断言」→ 待定。
        unclosed_days = {bar.ts_open for bar in unclosed.get(start, ())}
        beyond_days = {bar.ts_open for bar in beyond_cutoff.get(start, ())}
        pending = sorted({*pending, *beyond_days})
        missing_in_window = [
            ts for ts in missing_in_window if ts not in unclosed_days and ts not in beyond_days
        ]

        # 数据起点之前的日子（仅首个周）：是覆盖边界，不是缺口；
        # 与 research_horizons 的 leading_partial 同义（那里直接剔除而不报警）。
        first_present = group[0].ts_open
        leading_missing = [
            ts for ts in missing_in_window if start == starts[0] and ts < first_present
        ]
        if leading_missing:
            leading_set = set(leading_missing)
            missing_in_window = [ts for ts in missing_in_window if ts not in leading_set]
            pending = [ts for ts in pending if ts not in leading_set]

        week_beyond_cutoff = cutoff is not None and week_end > cutoff

        reason: IncompleteWeekReason | None
        if missing_in_window:
            # 内部/闭合周内缺失：数据缺口，最高优先级（不因边缘截断而降级）。
            reason = IncompleteWeekReason.MISSING_DAYS
        elif unclosed_days:
            reason = IncompleteWeekReason.UNCLOSED_DAILY_BAR
        elif pending or week_beyond_cutoff:
            reason = IncompleteWeekReason.TRAILING_PARTIAL
        elif leading_missing:
            reason = IncompleteWeekReason.LEADING_PARTIAL
        else:
            reason = None

        with localcontext() as ctx:
            ctx.prec = AGGREGATION_PRECISION
            weeks.append(
                WeeklyBar(
                    ts_open=start,
                    ts_close=week_end,
                    open=group[0].open,
                    high=max(bar.high for bar in group),
                    low=min(bar.low for bar in group),
                    close=group[-1].close,
                    volume=sum((bar.volume for bar in group), Decimal(0)),
                    quote_volume=sum((bar.quote_volume for bar in group), Decimal(0)),
                    bar_count=len(group),
                    expected_bar_count=len(expected),
                    calendar_id=calendar_id,
                    missing_day_opens_ms=tuple(missing_in_window),
                    pending_day_opens_ms=tuple(pending),
                    incomplete_reason=reason,
                )
            )

    missing_weeks: list[MissingWeek] = []
    for previous_start, next_start in zip(starts, starts[1:], strict=False):
        cursor = previous_start + WEEK_MS
        while cursor < next_start:
            # 有输入但无一根已终结日线的周不能报「整周缺失」——它只是未定稿
            # （pending_week_opens_ms），把两者混为一谈会让缺口语义失真。
            if cursor in pending_week_opens:
                cursor += WEEK_MS
                continue
            expected = _expected_opens_ms(calendar, cursor)
            if expected:
                missing_weeks.append(
                    MissingWeek(
                        ts_open=cursor,
                        ts_close=cursor + WEEK_MS,
                        calendar_id=calendar_id,
                        trading_day_opens_ms=expected,
                    )
                )
            cursor += WEEK_MS

    return WeeklyAggregation(
        calendar_id=calendar_id,
        weeks=tuple(weeks),
        missing_weeks=tuple(missing_weeks),
        closed_by_ms=cutoff,
        volume_caliber=volume_caliber,
        pending_week_opens_ms=pending_week_opens,
    )
