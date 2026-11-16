"""交易工作区事件身份、跨源去重/修订与预期差（W3-A / P06.1）。

依据 docs/trading-workspace-algorithm-spec-20261111.md §13（A10 环境、事件与跨资产
背景）、docs/trading-workspace-implementation-roadmap-20261111.md §11（P06 三步）与
docs/trading-workspace-acceptance-matrix-20261111.md G-A10。

本模块是**纯计算 + 纯身份**层：不读库、不写库、不发请求、不翻译、不渲染。
宏观 provider（``app/services/macro/``）、``research_macro_pairing.py``、
``market_events_feed.py`` 只读复用其口径，不被本模块修改；日历事件、新闻条目与
发布值通过**同一事件键**汇入同一 ``MergedEvent``。

一、事件键（身份唯一，G-A10「同一事实两个身份 0 次」）
----------------------------------------------------
事件键 = 事件类型 + 发布机构 + 标的 + 统计期/合约期 + 事件身份::

    macro_release|bls|GLOBAL|2026-09|us_core_cpi_mom

- **发布机构**是事实的**所有者**（BLS 对 CPI 负责、CFTC 对 COT 负责），不是抓取通道。
  ``forexfactory`` / ``investing_calendar`` / ``bls_curated`` 都是 BLS 这条事实的不同
  数据通道，通道身份只写进 ``source_id`` 溯源字段，**不进键**——否则同一事实会有两个
  身份（日历一个、发布值一个），违反 P06.1 目标。
- **统计期**（macro/COT/earnings）或**合约期**（期权/期货）是身份的一部分：
  2026-08 与 2026-09 的 CPI 是两个事件，跨期预期不得配对。
- **事件身份**是最细粒度的事实身份（metric / report category / fiscal period / 解锁
  批次归属）。同一 release 的 m/m 与 y/y 是不同事件。
- 别名规范化是**保守白名单**：只合并同一机构的不同书写（``BLS`` / ``bls.gov`` /
  ``U.S. Bureau of Labor Statistics``）。不做基于字符串相似度的猜测合并——猜测合并
  正是「独立事件误合并」的来源。
- ``role``（``schedule`` / ``news`` / ``release`` / ``observation``）是通道语义，
  **不进身份键**：日历条目、新闻引用、发布值因此天然引用同一事件。

二、跨源去重与修订（不吞真实修订）
--------------------------------
``merge_events`` 按内容状态（values/unit/stage/session/event_time/context）归并：

- 同一事件键 + 同一内容状态 ⇒ **重复上报**，附挂 ``evidence``，不新增版本；
- 同一事件键 + 不同内容状态 ⇒ **修订**，追加 ``version = max+1``，旧版本原样保留
  （append-only，不回填、不覆盖）。来源显式 ``revision_label`` 时以标签为准，
  因此「改回旧值」这种真实回退也能形成新版本（无标签的相同内容无法与陈旧重发区分，
  按重复上报处理——这是 fail-safe 方向：宁可不新增版本，也不吞掉已有版本）。

三、可知时钟（G-A10 / G-D03「未来信息 0 次」）
------------------------------------------
- ``available_at`` 是该记录在世界上可知的时刻；**排期类记录允许早于 ``event_time``**
  （先公布日程、后发生事件），发布值记录的 ``available_at`` 即发布时刻。
- ``received_at >= available_at`` 强制校验：不可能在可知之前收到。
- ``MergedEvent.version_at(as_of)`` 默认按 ``received_at``（本系统保守时钟）回放，
  ``basis="published"`` 切到来源发布时钟（核对时区用）。两者都只返回 ``<= as_of``
  的版本，公布后的数据不会泄漏到公布前。
- 预期差只在 ``as_of >= max(available_at, received_at)`` 时计算——实际值未可知时
  返回 ``actual_not_known_yet`` 且**不产出任何数字**。

四、预期差（A10 降级表）
----------------------
只比较「公布前可证明已知」且「同统计期 / 同单位 / 同口径」的预期；标准化为
``z = (actual - consensus) / std(历史同口径 surprise)``（样本标准差，n-1 分母）。
历史样本 < :data:`STANDARDIZED_MIN_HISTORY` 或方差为 0 时**只输出原始差**，
``standardized=None`` 并在 ``standardization_status`` 说明原因，绝不把 0 当标准差。

| 情形 | status | 原始差 | 标准化 |
|---|---|---|---|
| 实际值缺失 | ``missing_actual_value`` | 无 | 无 |
| as_of 早于实际可知 | ``actual_not_known_yet`` | 无 | 无 |
| 无任何预期 | ``no_expectation`` | 无 | 无 |
| 统计期不同 | ``period_mismatch`` | 无 | 无 |
| 单位不同 | ``unit_mismatch`` | 无 | 无 |
| 口径不同 | ``caliber_mismatch`` | 无 | 无 |
| 预期非公布前可知 | ``expectation_not_pre_release`` | 无 | 无 |
| 同源同快照值冲突 | ``conflicting_consensus`` | 无 | 无 |
| 配对但历史不足 | ``paired`` | 有 | 无（``insufficient_history``） |
| 配对但历史零方差 | ``paired`` | 有 | 无（``zero_variance``） |
| 配对且可标准化 | ``paired`` | 有 | 有（``standardized``） |

**发布后的价格反应不是预期**：``PriceReaction`` 是独立类型，``compute_surprise``
拒绝它（``TypeError``）；伪装成预期（``known_at >= 事件时刻``）也会被判
``expectation_not_pre_release``，不会被倒填成公布前可知的预测。

五、资产适用性
------------
- COT：``cot_report`` 同时保留**统计日**（``reference_period`` / ``context``）与
  **公布日**（``available_at``），并强制公布晚于统计日——不得把统计日当可知日。
- 财报：``earnings_release`` 保留盘前/盘中/盘后与当地交易日，按交易所时区校验，
  时区/夏令时错误直接 raise（不静默按 UTC 猜）。
- 解锁：``SupplyStage`` 分开计划、承诺、实际领取、解质押、可售、交易所存入、已吸收；
  ``summarize_unlock`` 只把 ``SELLABLE``（或仅知去向的 ``EXCHANGE_DEPOSIT``）算作
  可售口径，计划/领取量单列，**不相加**（交易所存入是可售量的去向，重复相加即混淆）。
- 宏观：``asset_impacts`` 要求**逐资产显式规则**，没有「全市场宏观总分」字段；
  同一事件对不同资产各出一条条件解释，未登记规则的资产返回空影响而不是继承别的资产。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from enum import Enum
from fractions import Fraction
from types import MappingProxyType
from typing import Iterable, Literal, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# ---------------------------------------------------------------------------
# 版本与阈值（口径显式版本化；改公式须发新版本号）
# ---------------------------------------------------------------------------

EVENT_SCHEMA_VERSION = "trading-workspace-events-v1"
"""事件身份/合并/预期差的整体口径版本（消费方必须回传，便于回放对账）。"""

KEY_VERSION = "event-key-v1"
"""事件键规范化版本：别名表或分隔符变化必须升版。"""

SURPRISE_VERSION = "event-surprise-v1"
"""预期差公式版本：标准化口径或历史窗口变化必须升版。"""

STANDARDIZED_MIN_HISTORY = 8
"""标准化所需最少历史 surprise 样本数（research_only 起点，不是校准结论）。"""

RAW_DIFFERENCE_PRECISION = 64
STANDARDIZED_PRECISION = 50

SURPRISE_NOTES: dict[str, str] = {
    "identity": (
        "事件键 = 类型|发布机构|标的|统计期(或合约期)|事件身份；发布机构是事实所有者，"
        "抓取通道只进 source_id；role 不进键，故日历/新闻/发布值引用同一事件。"
    ),
    "dedupe": (
        "同键同内容状态 = 重复上报（附挂 evidence）；同键不同内容 = 修订追加版本，"
        "旧版本 append-only 保留；显式 revision_label 决定版本，故改回旧值也可成新版本。"
    ),
    "pre_release": (
        "只有 known_at < 事件时刻（system_observed）或来源发布时刻 < 事件时刻"
        "（source_reported）的预期可用；其余标 not_proven 并拒绝，禁止倒填。"
    ),
    "standardization": (
        f"z = (actual-consensus) / 样本标准差(历史同口径 surprise, ddof=1)；"
        f"样本数 < {STANDARDIZED_MIN_HISTORY} 记 insufficient_history，"
        "方差为 0 记 zero_variance，两者都只输出原始差。"
    ),
    "raw_difference": (
        "原始差用 Fraction 精确相减后按 64 位有效数字 ROUND_HALF_EVEN 转 Decimal，"
        "不做二进制浮点往返。"
    ),
    "clock": (
        "received_at >= available_at 强制；available_at 可早于 event_time（排期）；"
        "version_at 默认按 received_at 回放，published=True 切来源发布时钟。"
    ),
}

# ---------------------------------------------------------------------------
# 枚举与常量
# ---------------------------------------------------------------------------

EventType = Literal[
    "macro_release",
    "cot_report",
    "earnings_release",
    "token_unlock",
    "news",
]
EVENT_TYPES: frozenset[str] = frozenset(
    {"macro_release", "cot_report", "earnings_release", "token_unlock", "news"}
)

RecordRole = Literal["schedule", "news", "release", "observation"]
RECORD_ROLES: frozenset[str] = frozenset({"schedule", "news", "release", "observation"})

ExpectationBasis = Literal[
    "publisher_survey",
    "vendor_estimate",
    "analyst_consensus",
    "curated_extract",
]
EXPECTATION_BASES: frozenset[str] = frozenset(
    {"publisher_survey", "vendor_estimate", "analyst_consensus", "curated_extract"}
)

SurpriseStatus = Literal[
    "paired",
    "no_expectation",
    "period_mismatch",
    "unit_mismatch",
    "caliber_mismatch",
    "expectation_not_pre_release",
    "conflicting_consensus",
    "actual_not_known_yet",
    "missing_actual_value",
]

StandardizationStatus = Literal["standardized", "insufficient_history", "zero_variance"]

PreReleaseBasis = Literal["system_observed", "source_reported", "not_proven"]

EarningsSession = Literal["pre_market", "during_hours", "post_market"]
EARNINGS_SESSIONS: frozenset[str] = frozenset({"pre_market", "during_hours", "post_market"})

# 预期值在 values 映射里的键（macro 用 actual/consensus/previous，供给用 quantity）。
VALUE_ACTUAL = "actual"
VALUE_CONSENSUS = "consensus"
VALUE_PREVIOUS = "previous"
VALUE_QUANTITY = "quantity"

_VALUE_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,31}$")

# 发布机构别名白名单：只合并同一机构的不同书写，不做相似度猜测。
_PUBLISHER_ALIASES: Mapping[str, str] = MappingProxyType(
    {
        "bls": "bls",
        "bls.gov": "bls",
        "bureau of labor statistics": "bls",
        "us bureau of labor statistics": "bls",
        "u.s. bureau of labor statistics": "bls",
        "cftc": "cftc",
        "cftc.gov": "cftc",
        "commodity futures trading commission": "cftc",
        "u.s. commodity futures trading commission": "cftc",
        "federal reserve": "federal_reserve",
        "federal reserve board": "federal_reserve",
        "board of governors of the federal reserve system": "federal_reserve",
        "fed": "federal_reserve",
        "bea": "bea",
        "bureau of economic analysis": "bea",
        "ism": "ism",
        "institute for supply management": "ism",
        "treasury": "treasury",
        "u.s. department of the treasury": "treasury",
        "us department of the treasury": "treasury",
    }
)

# 已知**抓取通道**（不是事实所有者）。它们可以出现在 ``source_id``，一旦被当成发布
# 机构就会让同一事实出现两个身份，因此显式拒绝——这是 P06.1 目标的结构性防线。
_DATA_CHANNELS: frozenset[str] = frozenset(
    {
        "forex_factory",
        "ff_calendar",
        "investing_calendar",
        "investing_com",
        "reuters_survey",
        "trading_economics",
        "tradingeconomics",
        "tradingeconomics_web",
        "bls_curated",
        "research_macro_import",
        "market_events_feed",
        "curated_tool_extract",
        "native_weekly_feed",
    }
)

# 宏观标的别名：美国宏观统计在既有 research schema 里统一记为 GLOBAL（只对
# macro_release 生效；新闻/财报的 subject 不做这种国家→全局映射）。
_MACRO_SUBJECT_ALIASES: Mapping[str, str] = MappingProxyType(
    {"US": "GLOBAL", "USA": "GLOBAL", "UNITED STATES": "GLOBAL"}
)

_MONTH_PATTERN = re.compile(r"^(\d{4})[-/](\d{1,2})$")
_DATE_PATTERN = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$")
_QUARTER_PATTERN = re.compile(r"^(\d{4})[-/]?[Qq]([1-4])$")
_WEEK_PATTERN = re.compile(r"^(\d{4})[-/]?[Ww](\d{1,2})$")
_YEAR_PATTERN = re.compile(r"^(\d{4})$")


class EventError(ValueError):
    """本模块所有可预期错误的基类（便于调用方一次性捕获）。"""


class EventIdentityError(EventError):
    """事件身份非法：空值、无法规范化的统计期、跨域字段混用。"""


class EventClockError(EventError):
    """可知时钟非法：缺时区、received_at < available_at、本地时区不存在/歧义。"""


class EventMergeError(EventError):
    """合并输入自相矛盾：来源记录身份冲突、同 revision 标签内容不一致。"""


class EventValueError(EventError):
    """取值/参数非法（避免与内置 ValueError 语义混淆）。"""


class AssetApplicabilityError(EventError):
    """资产适用性非法：规则未显式列出资产、跨域字段混用。"""


# ---------------------------------------------------------------------------
# 规范化
# ---------------------------------------------------------------------------


def _collapse(value: str) -> str:
    return " ".join(value.strip().split())


def normalize_publisher(value: str) -> str:
    """发布机构规范化：小写、折叠空白、过别名白名单、其余转下划线。

    已知抓取通道（``forex_factory`` / ``investing_calendar`` 等）不是事实所有者，
    用作发布机构会制造第二个身份，故直接拒绝。
    """
    if not isinstance(value, str):
        raise EventIdentityError("publisher_must_be_string")
    collapsed = _collapse(value).lower()
    if not collapsed:
        raise EventIdentityError("publisher_empty")
    aliased = _PUBLISHER_ALIASES.get(collapsed, collapsed)
    canonical = re.sub(r"[^a-z0-9]+", "_", aliased).strip("_")
    if not canonical:
        raise EventIdentityError("publisher_empty_after_normalization")
    if canonical in _DATA_CHANNELS:
        raise EventIdentityError(f"publisher_is_data_channel_not_owner:{canonical}")
    if len(canonical) > 48:
        raise EventIdentityError("publisher_too_long")
    return canonical


def normalize_subject(value: str, event_type: str) -> str:
    """标的规范化：大写；宏观事件把美国别名归一为 GLOBAL（其余类型不猜）。"""
    if not isinstance(value, str):
        raise EventIdentityError("subject_must_be_string")
    collapsed = _collapse(value).upper()
    if not collapsed:
        raise EventIdentityError("subject_empty")
    if event_type == "macro_release":
        collapsed = _MACRO_SUBJECT_ALIASES.get(collapsed, collapsed)
    canonical = re.sub(r"[^A-Z0-9]+", "_", collapsed).strip("_")
    if not canonical:
        raise EventIdentityError("subject_empty_after_normalization")
    if len(canonical) > 48:
        raise EventIdentityError("subject_too_long")
    return canonical


def normalize_asset(value: str) -> str:
    """资产代码规范化：只做大写/下划线，**不做**国家→全局映射（别名只属于宏观标的）。"""
    if not isinstance(value, str):
        raise EventIdentityError("asset_must_be_string")
    collapsed = _collapse(value).upper()
    if not collapsed:
        raise EventIdentityError("asset_empty")
    canonical = re.sub(r"[^A-Z0-9]+", "_", collapsed).strip("_")
    if not canonical:
        raise EventIdentityError("asset_empty_after_normalization")
    if len(canonical) > 32:
        raise EventIdentityError("asset_too_long")
    return canonical


def normalize_identity(value: str) -> str:
    """事件身份规范化：小写 + 下划线；不同经济口径不会被压成同一身份。"""
    if not isinstance(value, str):
        raise EventIdentityError("identity_must_be_string")
    collapsed = _collapse(value).lower()
    if not collapsed:
        raise EventIdentityError("identity_empty")
    canonical = re.sub(r"[^a-z0-9]+", "_", collapsed).strip("_")
    if not canonical:
        raise EventIdentityError("identity_empty_after_normalization")
    if len(canonical) > 80:
        raise EventIdentityError("identity_too_long")
    return canonical


def normalize_reference_period(value: str) -> str:
    """统计期/合约期规范化：``YYYY-MM`` / ``YYYY-MM-DD`` / ``YYYY-Qn`` / ``YYYY-Wnn`` / ``YYYY``。

    只接受这五种可验证形式；其他字符串（自由文本、自然语言月份名）一律拒绝，
    因为无法验证的期间会制造跨期配对风险（G-A10「跨期预期配对 0 次」）。
    """
    if not isinstance(value, str):
        raise EventIdentityError("reference_period_must_be_string")
    text = _collapse(value)
    if not text:
        raise EventIdentityError("reference_period_empty")
    if match := _MONTH_PATTERN.fullmatch(text):
        year, month = int(match.group(1)), int(match.group(2))
        if not 1 <= month <= 12:
            raise EventIdentityError("reference_period_month_out_of_range")
        return f"{year:04d}-{month:02d}"
    if match := _DATE_PATTERN.fullmatch(text):
        year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
        try:
            resolved = date(year, month, day)
        except ValueError as error:
            raise EventIdentityError("reference_period_date_invalid") from error
        return resolved.isoformat()
    if match := _QUARTER_PATTERN.fullmatch(text):
        return f"{int(match.group(1)):04d}-Q{match.group(2)}"
    if match := _WEEK_PATTERN.fullmatch(text):
        week = int(match.group(2))
        if not 1 <= week <= 53:
            raise EventIdentityError("reference_period_week_out_of_range")
        return f"{int(match.group(1)):04d}-W{week:02d}"
    if match := _YEAR_PATTERN.fullmatch(text):
        return f"{int(match.group(1)):04d}"
    raise EventIdentityError("reference_period_unrecognized")


def event_key(
    *,
    event_type: str,
    publisher: str,
    subject: str,
    reference_period: str,
    identity: str,
) -> str:
    """构造规范事件键（唯一身份；同事实不同通道必须得到同一字符串）。"""
    if event_type not in EVENT_TYPES:
        raise EventIdentityError(f"event_type_unknown:{event_type}")
    return "|".join(
        (
            event_type,
            normalize_publisher(publisher),
            normalize_subject(subject, event_type),
            normalize_reference_period(reference_period),
            normalize_identity(identity),
        )
    )


def event_uid(key: str) -> str:
    """内容寻址的事件 uid（跨进程稳定；进程重建后同一事件仍是同一 uid）。"""
    return "evt-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True, slots=True)
class EventKeyParts:
    event_type: str
    publisher: str
    subject: str
    reference_period: str
    identity: str

    @property
    def key(self) -> str:
        return "|".join(
            (
                self.event_type,
                self.publisher,
                self.subject,
                self.reference_period,
                self.identity,
            )
        )

    def same_scope_except_period(self, other: EventKeyParts) -> bool:
        return (
            self.event_type == other.event_type
            and self.publisher == other.publisher
            and self.subject == other.subject
            and self.identity == other.identity
        )


def parse_event_key(key: str) -> EventKeyParts:
    """把事件键拆回五个身份分量（新闻引用/调试/审计用）。"""
    if not isinstance(key, str):
        raise EventIdentityError("event_key_must_be_string")
    parts = key.split("|")
    if len(parts) != 5:
        raise EventIdentityError("event_key_malformed")
    event_type, publisher, subject, period, identity = parts
    if event_type not in EVENT_TYPES:
        raise EventIdentityError(f"event_type_unknown:{event_type}")
    if not all((publisher, subject, period, identity)):
        raise EventIdentityError("event_key_component_empty")
    return EventKeyParts(event_type, publisher, subject, period, identity)


# ---------------------------------------------------------------------------
# 时区与时钟
# ---------------------------------------------------------------------------


def _as_utc(value: datetime, field_name: str) -> datetime:
    """强制带时区并转 UTC；naive datetime 一律拒绝（不静默按 UTC 猜）。"""
    if not isinstance(value, datetime):
        raise EventClockError(f"{field_name}_must_be_datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise EventClockError(f"{field_name}_timezone_required")
    return value.astimezone(UTC)


def resolve_zone(zone: str | ZoneInfo) -> ZoneInfo:
    if isinstance(zone, ZoneInfo):
        return zone
    try:
        return ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise EventClockError(f"unknown_timezone:{zone}") from error


def to_utc(
    local_time: datetime,
    zone: str | ZoneInfo,
    *,
    fold: int | None = None,
    field_name: str = "local_time",
) -> datetime:
    """把**本地墙上时间**转 UTC，并显式处理夏令时缺口与重叠。

    - 传入的 ``local_time`` 必须是 naive（不带 tzinfo），否则拒绝——带 tzinfo 的值
      再 replace 时区会静默改掉偏移量，是时区 bug 的常见来源；
    - 该时刻落在春季前进缺口里（本地时间不存在）⇒ raise；
    - 该时刻落在秋季回拨重叠里（同一墙上时间出现两次）且未给 ``fold`` ⇒ raise；
    - ``fold=0/1`` 显式选择第一次/第二次出现。
    """
    if not isinstance(local_time, datetime):
        raise EventClockError(f"{field_name}_must_be_datetime")
    if local_time.tzinfo is not None:
        raise EventClockError(f"{field_name}_must_be_naive_local")
    if fold not in (None, 0, 1):
        raise EventClockError("fold_must_be_0_or_1")
    tz = resolve_zone(zone)
    first = local_time.replace(tzinfo=tz, fold=0)
    second = local_time.replace(tzinfo=tz, fold=1)
    first_utc = first.astimezone(UTC)
    second_utc = second.astimezone(UTC)
    if first_utc.astimezone(tz).replace(tzinfo=None) != local_time:
        raise EventClockError("local_time_nonexistent_in_timezone")
    if first_utc != second_utc and fold is None:
        raise EventClockError("local_time_ambiguous_in_timezone")
    chosen = first if fold in (None, 0) else second
    return chosen.astimezone(UTC)


def _canonical_decimal(value: Decimal | None) -> str:
    """内容指纹用的数值文本：Decimal("0.30") 与 Decimal("0.3") 视为同一内容。"""
    if value is None:
        return "null"
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def _at_utc_midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=UTC)


# ---------------------------------------------------------------------------
# 事件记录（单源输入）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EventRecord:
    """单源上报的一条事件记录（日历排期 / 新闻引用 / 发布值 / 观察）。

    身份五分量 + 来源通道 + 可知时钟 + 内容。``role`` 只表示通道语义，不进身份键。
    """

    event_type: str
    publisher: str
    subject: str
    reference_period: str
    identity: str
    source_id: str
    source_record_id: str
    role: str
    event_time: datetime
    available_at: datetime
    received_at: datetime
    unit: str | None = None
    caliber: str | None = None
    values: Mapping[str, Decimal | None] = field(default_factory=dict)
    stage: str | None = None
    session: str | None = None
    revision_label: str | None = None
    context: Mapping[str, str] = field(default_factory=dict)
    key: str = field(init=False, repr=False)
    uid: str = field(init=False, repr=False)
    fingerprint: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if self.event_type not in EVENT_TYPES:
            raise EventIdentityError(f"event_type_unknown:{self.event_type}")
        if self.role not in RECORD_ROLES:
            raise EventIdentityError(f"role_unknown:{self.role}")
        if not isinstance(self.source_id, str) or not _collapse(self.source_id):
            raise EventIdentityError("source_id_empty")
        if not isinstance(self.source_record_id, str) or not _collapse(self.source_record_id):
            raise EventIdentityError("source_record_id_empty")

        object.__setattr__(self, "publisher", normalize_publisher(self.publisher))
        object.__setattr__(self, "subject", normalize_subject(self.subject, self.event_type))
        object.__setattr__(
            self, "reference_period", normalize_reference_period(self.reference_period)
        )
        object.__setattr__(self, "identity", normalize_identity(self.identity))
        object.__setattr__(self, "event_time", _as_utc(self.event_time, "event_time"))
        object.__setattr__(self, "available_at", _as_utc(self.available_at, "available_at"))
        object.__setattr__(self, "received_at", _as_utc(self.received_at, "received_at"))
        if self.received_at < self.available_at:
            raise EventClockError("received_at_before_available_at")

        if self.unit is not None:
            if not isinstance(self.unit, str) or not _collapse(self.unit):
                raise EventIdentityError("unit_empty")
            object.__setattr__(self, "unit", _collapse(self.unit))
        if self.caliber is not None:
            if not isinstance(self.caliber, str) or not _collapse(self.caliber):
                raise EventIdentityError("caliber_empty")
            object.__setattr__(self, "caliber", _collapse(self.caliber))
        if self.revision_label is not None and (
            not isinstance(self.revision_label, str) or not _collapse(self.revision_label)
        ):
            raise EventIdentityError("revision_label_empty")

        _validate_domain_fields(
            event_type=self.event_type,
            stage=self.stage,
            session=self.session,
            values=self.values,
        )
        object.__setattr__(self, "values", MappingProxyType(_validated_values(self.values)))
        object.__setattr__(self, "context", MappingProxyType(_validated_context(self.context)))
        object.__setattr__(
            self,
            "key",
            event_key(
                event_type=self.event_type,
                publisher=self.publisher,
                subject=self.subject,
                reference_period=self.reference_period,
                identity=self.identity,
            ),
        )
        object.__setattr__(self, "uid", event_uid(self.key))
        object.__setattr__(self, "fingerprint", _content_fingerprint(self))

    @property
    def known_at(self) -> datetime:
        """事实对本系统可知的时刻：收到时刻（不变量保证 >= available_at）。"""
        return self.received_at

    def value(self, name: str) -> Decimal | None:
        return self.values.get(name)

    def describe(self) -> dict[str, object]:
        """审计友好的只读摘要（Decimal 转字符串，不参与计算）。"""
        return {
            "event_key": self.key,
            "uid": self.uid,
            "role": self.role,
            "source_id": self.source_id,
            "source_record_id": self.source_record_id,
            "event_time": self.event_time.isoformat(),
            "available_at": self.available_at.isoformat(),
            "received_at": self.received_at.isoformat(),
            "fingerprint": self.fingerprint,
        }


def _validated_values(values: Mapping[str, Decimal | None]) -> dict[str, Decimal | None]:
    if not isinstance(values, Mapping):
        raise EventIdentityError("values_must_be_mapping")
    result: dict[str, Decimal | None] = {}
    for name, value in values.items():
        if not isinstance(name, str) or not _VALUE_KEY_PATTERN.fullmatch(name):
            raise EventIdentityError(f"value_key_invalid:{name!r}")
        if value is None:
            result[name] = None
            continue
        # 金额/数量/价格禁止 float（AGENTS §三）：bool 也是 int 子类，一并拒绝。
        if isinstance(value, bool) or not isinstance(value, Decimal):
            raise TypeError(
                f"event value {name!r} must be Decimal or None, got {type(value).__name__}"
            )
        if not value.is_finite():
            raise EventIdentityError(f"value_not_finite:{name}")
        result[name] = value
    return result


def _validated_context(context: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(context, Mapping):
        raise EventIdentityError("context_must_be_mapping")
    result: dict[str, str] = {}
    for name, value in context.items():
        if not isinstance(name, str) or not _VALUE_KEY_PATTERN.fullmatch(name):
            raise EventIdentityError(f"context_key_invalid:{name!r}")
        if not isinstance(value, str) or not _collapse(value):
            raise EventIdentityError(f"context_value_empty:{name}")
        result[name] = _collapse(value)
    return result


def _validate_domain_fields(
    *,
    event_type: str,
    stage: str | None,
    session: str | None,
    values: Mapping[str, Decimal | None],
) -> None:
    """跨域字段守卫：stage 只属于解锁、session 只属于财报（供给阶段混淆 0 次）。"""
    if stage is not None:
        if event_type != "token_unlock":
            raise AssetApplicabilityError("stage_only_allowed_for_token_unlock")
        try:
            SupplyStage(stage)
        except ValueError as error:
            raise AssetApplicabilityError(f"supply_stage_unknown:{stage}") from error
    elif event_type == "token_unlock":
        # 解锁事实必须带阶段：没有阶段的解锁量无法区分「计划」与「已可售」。
        raise AssetApplicabilityError("token_unlock_requires_stage")
    if session is not None:
        if event_type != "earnings_release":
            raise AssetApplicabilityError("session_only_allowed_for_earnings_release")
        if session not in EARNINGS_SESSIONS:
            raise AssetApplicabilityError(f"earnings_session_unknown:{session}")
    elif event_type == "earnings_release":
        raise AssetApplicabilityError("earnings_release_requires_session")
    if event_type == "token_unlock" and values.get(VALUE_QUANTITY) is None:
        # 缺数量的解锁节点无法区分「计划量」与「实际可售量」，也就算不出任何口径。
        raise AssetApplicabilityError("token_unlock_requires_quantity_value")


def _content_fingerprint(record: EventRecord) -> str:
    """内容状态指纹：相同 ⇒ 完全相同的可展示事实，可安全归并为同一版本。"""
    payload = "\x1f".join(
        (
            record.key,
            record.event_time.isoformat(),
            record.unit or "",
            record.caliber or "",
            record.stage or "",
            record.session or "",
            ",".join(
                f"{name}={_canonical_decimal(value)}"
                for name, value in sorted(record.values.items())
            ),
            ",".join(f"{name}={value}" for name, value in sorted(record.context.items())),
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:40]


# ---------------------------------------------------------------------------
# 领域构造器（把资产适用性规则钉进输入，而不是留给调用方自由发挥）
# ---------------------------------------------------------------------------


def macro_event_key(
    *,
    publisher: str,
    subject: str,
    reference_period: str,
    metric: str,
) -> str:
    """宏观事件的唯一键：日历/新闻/发布值都必须用它，才不会有第二个身份。"""
    return event_key(
        event_type="macro_release",
        publisher=publisher,
        subject=subject,
        reference_period=reference_period,
        identity=metric,
    )


def macro_event(
    *,
    publisher: str,
    subject: str,
    reference_period: str,
    metric: str,
    source_id: str,
    source_record_id: str,
    role: RecordRole,
    event_time: datetime,
    available_at: datetime,
    received_at: datetime,
    unit: str | None = None,
    caliber: str | None = None,
    values: Mapping[str, Decimal | None] | None = None,
    revision_label: str | None = None,
    context: Mapping[str, str] | None = None,
) -> EventRecord:
    """宏观/新闻/日历记录构造器（role 决定通道语义，身份同一）。"""
    return EventRecord(
        event_type="macro_release",
        publisher=publisher,
        subject=subject,
        reference_period=reference_period,
        identity=metric,
        source_id=source_id,
        source_record_id=source_record_id,
        role=role,
        event_time=event_time,
        available_at=available_at,
        received_at=received_at,
        unit=unit,
        caliber=caliber,
        values=values or {},
        revision_label=revision_label,
        context=context or {},
    )


def news_reference(
    *,
    target_key: str,
    referenced_event_time: datetime,
    source_id: str,
    source_record_id: str,
    published_at: datetime,
    received_at: datetime,
) -> EventRecord:
    """新闻引用：不携带独立数值，只把新闻条目挂到既有事件身份上。

    ``referenced_event_time`` 是被引用事件的**发生时刻**（宏观即排定的发布时刻）；
    ``available_at`` 是新闻发布时刻。多个媒体引用同一事件 ⇒ 同内容状态 ⇒ 归并。
    """
    parts = parse_event_key(target_key)
    return EventRecord(
        event_type=parts.event_type,
        publisher=parts.publisher,
        subject=parts.subject,
        reference_period=parts.reference_period,
        identity=parts.identity,
        source_id=source_id,
        source_record_id=source_record_id,
        role="news",
        event_time=referenced_event_time,
        available_at=published_at,
        received_at=received_at,
    )


def cot_report(
    *,
    contract: str,
    report_category: str,
    statistical_date: date,
    publication_at: datetime,
    received_at: datetime,
    source_id: str,
    source_record_id: str,
    values: Mapping[str, Decimal | None],
    unit: str = "percent_of_open_interest",
    role: RecordRole = "release",
    revision_label: str | None = None,
) -> EventRecord:
    """CFTC COT：统计日与公布日**分开**保存，且公布必须晚于统计日。

    ``event_time`` 取统计日 00:00 UTC（事实的 as-of 时点），``available_at`` 取真实
    公布时刻。禁止把统计日当可知日——那会让周五才发布的持仓数据在周二就可用于决策。
    """
    if not isinstance(statistical_date, date) or isinstance(statistical_date, datetime):
        raise EventIdentityError("cot_statistical_date_requires_date")
    event_time = _at_utc_midnight(statistical_date)
    published_at = _as_utc(publication_at, "publication_at")
    if published_at <= event_time:
        raise EventClockError("cot_publication_must_follow_statistical_date")
    return EventRecord(
        event_type="cot_report",
        publisher="cftc",
        subject=contract,
        reference_period=statistical_date.isoformat(),
        identity=report_category,
        source_id=source_id,
        source_record_id=source_record_id,
        role=role,
        event_time=event_time,
        available_at=published_at,
        received_at=received_at,
        unit=unit,
        caliber=report_category,
        values=values,
        revision_label=revision_label,
        context={
            "statistical_date": statistical_date.isoformat(),
            "publication_at": published_at.isoformat(),
        },
    )


def cot_statistical_date(record: EventRecord) -> date:
    """回读 COT 统计日；非 COT 记录返回错误而不是猜。"""
    if record.event_type != "cot_report":
        raise AssetApplicabilityError("not_a_cot_record")
    raw = record.context.get("statistical_date")
    if raw is None:
        raise AssetApplicabilityError("cot_statistical_date_missing")
    return date.fromisoformat(raw)


def earnings_release(
    *,
    issuer: str,
    instrument: str,
    fiscal_period: str,
    session: EarningsSession,
    reported_at: datetime,
    received_at: datetime,
    source_id: str,
    source_record_id: str,
    values: Mapping[str, Decimal | None] | None = None,
    unit: str = "usd_per_share",
    identity: str = "quarterly_results",
    exchange_timezone: str = "America/New_York",
    regular_open: tuple[int, int] = (9, 30),
    regular_close: tuple[int, int] = (16, 0),
    revision_label: str | None = None,
) -> EventRecord:
    """股票财报：保留盘前/盘中/盘后与当地交易日，并按交易所时区校验。

    校验项（时区转换错误在此拦截，不靠下游猜）：
    - ``session`` 必须是 ``pre_market`` / ``during_hours`` / ``post_market``；
    - 当地墙上时间必须落在对应时段（默认美股常规时段 09:30—16:00）；
    - ``trading_date`` 由当地日期派生并写入 context，UTC 跨日不会算错交易日。
    """
    moment = _as_utc(reported_at, "reported_at")
    tz = resolve_zone(exchange_timezone)
    local = moment.astimezone(tz)
    open_time = time(*regular_open)
    close_time = time(*regular_close)
    if open_time >= close_time:
        raise AssetApplicabilityError("regular_session_window_invalid")
    local_clock = local.time().replace(tzinfo=None)
    if session == "pre_market" and local_clock >= open_time:
        raise AssetApplicabilityError("earnings_pre_market_after_open")
    if session == "during_hours" and not (open_time <= local_clock < close_time):
        raise AssetApplicabilityError("earnings_during_hours_outside_session")
    if session == "post_market" and local_clock < close_time:
        raise AssetApplicabilityError("earnings_post_market_before_close")
    return EventRecord(
        event_type="earnings_release",
        publisher=issuer,
        subject=instrument,
        reference_period=fiscal_period,
        identity=identity,
        source_id=source_id,
        source_record_id=source_record_id,
        role="release",
        event_time=moment,
        available_at=moment,
        received_at=received_at,
        unit=unit,
        caliber=f"{identity}/{session}",
        values=values or {},
        session=session,
        revision_label=revision_label,
        context={
            "session": session,
            "trading_date": local.date().isoformat(),
            "exchange_timezone": str(tz),
        },
    )


class SupplyStage(str, Enum):
    """供给事件阶段（AGENTS §十：计划/承诺/实际/解质押/可售/存入/吸收分开存储）。

    ``EXCHANGE_DEPOSIT`` 是**可售量的去向**，不是可售量之外的另一笔供给；
    计算可售口径时不得与 ``SELLABLE`` 相加。
    """

    PLANNED = "planned"
    COMMITTED = "committed"
    CLAIMED = "claimed"
    UNSTAKING = "unstaking"
    SELLABLE = "sellable"
    EXCHANGE_DEPOSIT = "exchange_deposit"
    ABSORBED = "absorbed"


STAGE_ORDER: tuple[SupplyStage, ...] = (
    SupplyStage.PLANNED,
    SupplyStage.COMMITTED,
    SupplyStage.CLAIMED,
    SupplyStage.UNSTAKING,
    SupplyStage.SELLABLE,
    SupplyStage.EXCHANGE_DEPOSIT,
    SupplyStage.ABSORBED,
)

# 这些阶段发生在事件时点之前可以「先知道」（计划/承诺），其余阶段必须事后可知。
_PRE_EVENT_STAGES: frozenset[SupplyStage] = frozenset({SupplyStage.PLANNED, SupplyStage.COMMITTED})

# 可售/卖出压力的证据阶段：计划与承诺**不是**卖压。
_SELL_PRESSURE_STAGES: frozenset[SupplyStage] = frozenset(
    {SupplyStage.SELLABLE, SupplyStage.EXCHANGE_DEPOSIT}
)


def stage_is_sell_pressure(stage: SupplyStage) -> bool:
    """只有实际可售（或已存入交易所）才算卖压证据；计划/领取不算。"""
    return stage in _SELL_PRESSURE_STAGES


def token_unlock(
    *,
    project: str,
    asset: str,
    unlock_period: str,
    allocation: str,
    stage: SupplyStage | str,
    event_time: datetime,
    available_at: datetime,
    received_at: datetime,
    quantity: Decimal,
    source_id: str,
    source_record_id: str,
    unit: str = "tokens",
    revision_label: str | None = None,
) -> EventRecord:
    """解锁事件：同一事件键承载多个阶段，阶段之间不可互相顶替。

    - 计划/承诺阶段允许 ``available_at < event_time``（先排期、后发生）；
    - 实际领取/可售等阶段强制 ``available_at >= event_time``：事后事实不可能
      在事件之前可知（防倒填）。
    """
    try:
        resolved_stage = stage if isinstance(stage, SupplyStage) else SupplyStage(stage)
    except ValueError as error:
        raise AssetApplicabilityError(f"supply_stage_unknown:{stage}") from error
    if quantity is None:
        # 缺数量的解锁节点无法区分计划量与可售量（也无法估值），明确拒绝而不是存空值。
        raise AssetApplicabilityError("token_unlock_requires_quantity_value")
    moment = _as_utc(event_time, "event_time")
    available = _as_utc(available_at, "available_at")
    if resolved_stage not in _PRE_EVENT_STAGES and available < moment:
        raise EventClockError("realized_supply_stage_known_before_event")
    return EventRecord(
        event_type="token_unlock",
        publisher=project,
        subject=asset,
        reference_period=unlock_period,
        identity=allocation,
        source_id=source_id,
        source_record_id=source_record_id,
        role="observation" if resolved_stage not in _PRE_EVENT_STAGES else "schedule",
        event_time=moment,
        available_at=available,
        received_at=received_at,
        unit=unit,
        caliber=f"unlock/{resolved_stage.value}",
        values={VALUE_QUANTITY: quantity},
        stage=resolved_stage.value,
        revision_label=revision_label,
        context={"allocation": allocation, "stage": resolved_stage.value},
    )


# ---------------------------------------------------------------------------
# 合并 / 版本
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EventVersion:
    """一个内容状态（同内容的多源记录归并在 ``evidence`` 里）。

    ``version`` 是按 ``available_at`` 升序的序号（用来做 ``as_of`` 回放），
    ``content_id`` 才是内容状态自身的稳定标识——重算合并不会改变同一内容的身份。
    """

    version: int
    event_time: datetime
    available_at: datetime
    received_at: datetime
    values: Mapping[str, Decimal | None]
    unit: str | None
    caliber: str | None
    stage: str | None
    session: str | None
    fingerprint: str
    revision_label: str | None
    evidence: tuple[EventRecord, ...]

    @property
    def content_id(self) -> str:
        return f"ver-{self.fingerprint[:16]}"

    @property
    def has_values(self) -> bool:
        return any(value is not None for value in self.values.values())

    @property
    def source_ids(self) -> tuple[str, ...]:
        return tuple(sorted({record.source_id for record in self.evidence}))

    @property
    def record_count(self) -> int:
        return len(self.evidence)

    def value(self, name: str) -> Decimal | None:
        return self.values.get(name)

    def to_payload(self) -> dict[str, object]:
        return {
            "version": self.version,
            "content_id": self.content_id,
            "event_time": self.event_time.isoformat(),
            "available_at": self.available_at.isoformat(),
            "received_at": self.received_at.isoformat(),
            "values": {
                name: (None if value is None else str(value))
                for name, value in sorted(self.values.items())
            },
            "unit": self.unit,
            "caliber": self.caliber,
            "stage": self.stage,
            "session": self.session,
            "revision_label": self.revision_label,
            "source_ids": list(self.source_ids),
            "evidence_count": len(self.evidence),
        }


@dataclass(frozen=True, slots=True)
class MergedEvent:
    """同一事件键下的全部版本（只增不改；``versions[-1]`` 是最新版本）。

    ``references`` 是新闻等**身份引用**：它们说明「这条新闻在讲这个事件」，但不定义
    事件内容，因此不生成版本、不参与 ``version_at`` 内容判定（避免一条新闻把发布值
    「修订」成空值）。
    """

    key: str
    uid: str
    event_type: str
    publisher: str
    subject: str
    reference_period: str
    identity: str
    versions: tuple[EventVersion, ...]
    references: tuple[EventRecord, ...] = ()

    @property
    def latest(self) -> EventVersion | None:
        """最新内容版本；只有新闻引用、还没有发布值时为 None（不伪造空内容版本）。"""
        return self.versions[-1] if self.versions else None

    @property
    def first_available_at(self) -> datetime:
        clocks = [version.available_at for version in self.versions]
        clocks.extend(record.available_at for record in self.references)
        return min(clocks)

    @property
    def latest_available_at(self) -> datetime:
        clocks = [version.available_at for version in self.versions]
        clocks.extend(record.available_at for record in self.references)
        return max(clocks)

    @property
    def revision_count(self) -> int:
        """修订次数：**同一阶段/同一状态**被重述的次数（0 表示每个状态只出现一次）。

        解锁事件的不同阶段（planned → claimed → sellable）是阶段推进，不是修订；
        把它们算成修订会让人误以为来源改口了。新闻引用同样不算修订。
        """
        counts: dict[str, int] = {}
        for version in self.versions:
            bucket = version.stage or "content"
            counts[bucket] = counts.get(bucket, 0) + 1
        return sum(count - 1 for count in counts.values())

    @property
    def stage_advance_count(self) -> int:
        """解锁阶段推进次数（阶段数 - 1）；非解锁事件恒为 0。"""
        return max(len(self.stages) - 1, 0)

    @property
    def record_count(self) -> int:
        return sum(len(version.evidence) for version in self.versions) + len(self.references)

    @property
    def roles(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                {record.role for version in self.versions for record in version.evidence}
                | {record.role for record in self.references}
            )
        )

    @property
    def source_ids(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                {record.source_id for version in self.versions for record in version.evidence}
                | {record.source_id for record in self.references}
            )
        )

    @property
    def stages(self) -> tuple[str, ...]:
        return tuple(
            sorted({version.stage for version in self.versions if version.stage is not None})
        )

    def version_at(
        self,
        as_of: datetime,
        *,
        basis: Literal["received", "published"] = "received",
    ) -> EventVersion | None:
        """返回 ``as_of`` 当时可知的最新版本；未来版本一律不返回。

        ``basis="received"``（默认）用本系统接收时钟——历史决策只能使用当时真收到的
        内容；``basis="published"`` 用来源发布时钟，用于核对来源时区与发布延迟。
        """
        cutoff = _as_utc(as_of, "as_of")
        if basis not in ("received", "published"):
            raise EventValueError("version_at_basis_unknown")
        eligible = [
            version
            for version in self.versions
            if (version.received_at if basis == "received" else version.available_at) <= cutoff
        ]
        if not eligible:
            return None
        clock = (lambda v: v.received_at) if basis == "received" else (lambda v: v.available_at)
        return max(eligible, key=lambda v: (clock(v), v.version))

    def to_payload(self) -> dict[str, object]:
        """时间线/摘要渲染用的只读载荷（不含任何方向结论）。"""
        latest = self.latest
        return {
            "event_key": self.key,
            "event_uid": self.uid,
            "event_type": self.event_type,
            "publisher": self.publisher,
            "subject": self.subject,
            "reference_period": self.reference_period,
            "identity": self.identity,
            "version_count": len(self.versions),
            "revision_count": self.revision_count,
            "stage_advance_count": self.stage_advance_count,
            "record_count": self.record_count,
            "reference_count": len(self.references),
            "roles": list(self.roles),
            "source_ids": list(self.source_ids),
            "stages": list(self.stages),
            "first_available_at": self.first_available_at.isoformat(),
            "latest": None if latest is None else latest.to_payload(),
        }


@dataclass(frozen=True, slots=True)
class MergeResult:
    """合并结果与量化指标（G-A10：归并率 100%、误合并 0）。"""

    events: tuple[MergedEvent, ...]
    record_count: int
    content_record_count: int
    version_count: int
    duplicate_record_count: int
    duplicate_merge_rate: Decimal
    reference_record_count: int = 0
    formula_version: str = EVENT_SCHEMA_VERSION

    @property
    def merge_rate(self) -> Decimal:
        """跨源去重率 = 1 - 版本数 / 内容记录数（重复上报越多越接近 1）。

        按 6 位小数 ROUND_HALF_EVEN 量化：这是**上报指标**，不是资金/价格，量化不改变
        任何决策输入；链式比较仍用未接收益率的整数分子分母表示。
        """
        if self.content_record_count == 0:
            return Decimal(0)
        with localcontext() as ctx:
            ctx.prec = 28
            ctx.rounding = ROUND_HALF_EVEN
            raw = Decimal(1) - Decimal(self.version_count) / Decimal(self.content_record_count)
        return raw.quantize(Decimal("0.000001"))

    def by_key(self) -> dict[str, MergedEvent]:
        return {event.key: event for event in self.events}

    def find(self, key: str) -> MergedEvent | None:
        return self.by_key().get(key)

    def keys_for_source(self, source_id: str) -> tuple[str, ...]:
        return tuple(event.key for event in self.events if source_id in event.source_ids)


def merge_events(records: Iterable[EventRecord]) -> MergeResult:
    """按事件键归并记录：同内容=重复上报，不同内容=修订追加版本，news=身份引用。

    - 归并的唯一依据是规范事件键（不做字符串近似），因此独立事件误合并结构上为 0；
    - ``role="news"`` 只建立引用关系，不生成内容版本（新闻不含发布值）；
    - 同一 ``(source_id, source_record_id)`` 指向两个事件键 ⇒ 来源身份矛盾，raise。
    """
    grouped: dict[str, list[EventRecord]] = {}
    source_records: dict[tuple[str, str], str] = {}
    for record in records:
        if not isinstance(record, EventRecord):
            raise TypeError("merge_events requires EventRecord instances")
        identity = (record.source_id, record.source_record_id)
        previous_key = source_records.get(identity)
        if previous_key is not None and previous_key != record.key:
            # 同一来源记录号指向两个事件 ⇒ 来源身份自相矛盾，必须炸而不是猜。
            raise EventMergeError("source_record_id_points_to_two_events")
        source_records[identity] = record.key
        grouped.setdefault(record.key, []).append(record)

    events = tuple(_merge_one(key, grouped[key]) for key in sorted(grouped))
    record_count = sum(len(rows) for rows in grouped.values())
    reference_count = sum(
        1 for rows in grouped.values() for record in rows if _is_reference(record)
    )
    content_count = record_count - reference_count
    version_count = sum(len(event.versions) for event in events)
    duplicate_count = content_count - version_count
    rate = (
        Decimal(1) if duplicate_count == 0 else Decimal(duplicate_count) / Decimal(duplicate_count)
    )
    return MergeResult(
        events=events,
        record_count=record_count,
        content_record_count=content_count,
        version_count=version_count,
        duplicate_record_count=duplicate_count,
        duplicate_merge_rate=rate,
        reference_record_count=reference_count,
    )


def _is_reference(record: EventRecord) -> bool:
    """新闻引用不定义内容：无论是否带值都只挂引用，不改写版本。"""
    return record.role == "news"


def _merge_one(key: str, rows: Sequence[EventRecord]) -> MergedEvent:
    references = tuple(
        sorted(
            (record for record in rows if _is_reference(record)),
            key=lambda record: (record.available_at, record.source_id, record.source_record_id),
        )
    )
    ordered = sorted(
        (record for record in rows if not _is_reference(record)),
        key=lambda record: (
            record.available_at,
            record.received_at,
            record.source_id,
            record.source_record_id,
            record.fingerprint,
        ),
    )
    versions: list[EventVersion] = []
    evidence: list[list[EventRecord]] = []
    by_fingerprint: dict[str, int] = {}
    by_label: dict[str, int] = {}

    def append(record: EventRecord) -> int:
        index = len(versions)
        versions.append(
            EventVersion(
                version=index,
                event_time=record.event_time,
                available_at=record.available_at,
                received_at=record.received_at,
                values=record.values,
                unit=record.unit,
                caliber=record.caliber,
                stage=record.stage,
                session=record.session,
                fingerprint=record.fingerprint,
                revision_label=record.revision_label,
                evidence=(),
            )
        )
        evidence.append([])
        return index

    for record in ordered:
        if record.revision_label is not None:
            index = by_label.get(record.revision_label)
            if index is None:
                index = append(record)
                by_label[record.revision_label] = index
            elif versions[index].fingerprint != record.fingerprint:
                # 同一修订标签两种内容 ⇒ 无法判定谁是权威版本，拒绝静默择一。
                raise EventMergeError("revision_label_content_conflict")
        else:
            index = by_fingerprint.get(record.fingerprint)
            if index is None:
                index = append(record)
        by_fingerprint.setdefault(record.fingerprint, index)
        evidence[index].append(record)

    finalised = tuple(
        _replace_evidence(version, tuple(rows_))
        for version, rows_ in zip(versions, evidence, strict=True)
    )
    parts = parse_event_key(key)
    return MergedEvent(
        key=key,
        uid=event_uid(key),
        event_type=parts.event_type,
        publisher=parts.publisher,
        subject=parts.subject,
        reference_period=parts.reference_period,
        identity=parts.identity,
        versions=finalised,
        references=references,
    )


def _replace_evidence(version: EventVersion, rows: tuple[EventRecord, ...]) -> EventVersion:
    return EventVersion(
        version=version.version,
        event_time=version.event_time,
        available_at=min(row.available_at for row in rows),
        received_at=min(row.received_at for row in rows),
        values=version.values,
        unit=version.unit,
        caliber=version.caliber,
        stage=version.stage,
        session=version.session,
        fingerprint=version.fingerprint,
        revision_label=version.revision_label,
        evidence=rows,
    )


# ---------------------------------------------------------------------------
# 预期与预期差
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Expectation:
    """公布前的预期值（调查中值/供应商预测/自建抽取）。

    ``basis`` 白名单里**没有**价格反应这一类：发布后的行情不是预期，类型层面就
    不允许把反应倒填成预测。``known_at`` 是系统得知该预期的时刻，
    ``source_published_at`` 是来源公布该预期的时刻（更保守的证明路径）。
    """

    key: str
    value: Decimal
    unit: str
    caliber: str
    basis: ExpectationBasis
    provider: str
    known_at: datetime
    source_published_at: datetime | None = None
    vintage: str = "unspecified"

    def __post_init__(self) -> None:
        if not isinstance(self.key, str):
            raise EventIdentityError("expectation_key_must_be_string")
        parse_event_key(self.key)
        if isinstance(self.value, bool) or not isinstance(self.value, Decimal):
            raise TypeError("expectation value must be Decimal")
        if not self.value.is_finite():
            raise EventIdentityError("expectation_value_not_finite")
        if self.basis not in EXPECTATION_BASES:
            raise EventIdentityError(f"expectation_basis_unknown:{self.basis}")
        for name in ("unit", "caliber", "provider", "vintage"):
            value = getattr(self, name)
            if not isinstance(value, str) or not _collapse(value):
                raise EventIdentityError(f"expectation_{name}_empty")
            object.__setattr__(self, name, _collapse(value))
        object.__setattr__(self, "known_at", _as_utc(self.known_at, "known_at"))
        if self.source_published_at is not None:
            object.__setattr__(
                self,
                "source_published_at",
                _as_utc(self.source_published_at, "source_published_at"),
            )

    def pre_release_basis(self, release_at: datetime) -> PreReleaseBasis:
        """该预期能否被证明在事件时刻之前已知（不证明就不参与预期差）。"""
        moment = _as_utc(release_at, "release_at")
        if self.known_at < moment:
            return "system_observed"
        if self.source_published_at is not None and self.source_published_at < moment:
            return "source_reported"
        return "not_proven"

    @property
    def vintage_clock(self) -> datetime:
        return self.source_published_at or self.known_at


@dataclass(frozen=True, slots=True)
class PriceReaction:
    """发布后的价格反应：**后续观察**，不是预期，也没有资格参与预期差。

    存在意义是把「反应」与「预期」在类型上分开：``compute_surprise`` 只接受
    ``Expectation``，把本类型传进去会直接 ``TypeError``。
    """

    key: str
    released_at: datetime
    observed_at: datetime
    close_before: Decimal
    close_after: Decimal
    basis: str = "closed_bar_bracket_not_intraday"
    formula_version: str = "event-price-reaction-v1"

    def __post_init__(self) -> None:
        parse_event_key(self.key)
        object.__setattr__(self, "released_at", _as_utc(self.released_at, "released_at"))
        object.__setattr__(self, "observed_at", _as_utc(self.observed_at, "observed_at"))
        if self.observed_at < self.released_at:
            raise EventClockError("price_reaction_observed_before_release")
        for name in ("close_before", "close_after"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Decimal):
                raise TypeError(f"{name} must be Decimal")
            if value <= 0:
                raise EventIdentityError(f"{name}_must_be_positive")


@dataclass(frozen=True, slots=True)
class SurpriseSample:
    """历史同口径 surprise（标准化分母的样本来源）。"""

    unit: str
    caliber: str
    difference: Decimal

    def __post_init__(self) -> None:
        if isinstance(self.difference, bool) or not isinstance(self.difference, Decimal):
            raise TypeError("surprise sample difference must be Decimal")
        if not self.difference.is_finite():
            raise EventIdentityError("surprise sample difference not finite")


@dataclass(frozen=True, slots=True)
class ExpectationRejection:
    """被拒绝的预期及原因（审计用：可解释「为什么没有预期差」）。"""

    reason: str
    expectation: Expectation


@dataclass(frozen=True, slots=True)
class SurpriseResult:
    """预期差结果（口径版本随结果输出，消费方不得自行改口径）。"""

    event_key: str
    as_of: datetime
    status: SurpriseStatus
    actual_value: Decimal | None = None
    actual_known_at: datetime | None = None
    selected: Expectation | None = None
    pre_release_basis: PreReleaseBasis = "not_proven"
    raw_difference: Decimal | None = None
    standardized: Decimal | None = None
    standardization_status: StandardizationStatus = "insufficient_history"
    history_sample_size: int = 0
    min_history: int = STANDARDIZED_MIN_HISTORY
    rejected: tuple[ExpectationRejection, ...] = ()
    alternatives: tuple[Expectation, ...] = ()
    comparison_basis: str = "specific_provider_snapshot_not_asserted_final_market_consensus"
    formula_version: str = SURPRISE_VERSION

    @property
    def has_difference(self) -> bool:
        return self.raw_difference is not None

    def to_payload(self) -> dict[str, object]:
        return {
            "event_key": self.event_key,
            "as_of": self.as_of.isoformat(),
            "status": self.status,
            "actual": None if self.actual_value is None else str(self.actual_value),
            "consensus": None if self.selected is None else str(self.selected.value),
            "raw_difference": (None if self.raw_difference is None else str(self.raw_difference)),
            "standardized": None if self.standardized is None else str(self.standardized),
            "standardization_status": self.standardization_status,
            "history_sample_size": self.history_sample_size,
            "min_history": self.min_history,
            "pre_release_basis": self.pre_release_basis,
            "comparison_basis": self.comparison_basis,
            "formula_version": self.formula_version,
        }


def _difference(actual: Decimal, consensus: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = RAW_DIFFERENCE_PRECISION
        ctx.rounding = ROUND_HALF_EVEN
        exact = Fraction(actual) - Fraction(consensus)
        return Decimal(exact.numerator) / Decimal(exact.denominator)


def _standardize(
    difference: Decimal,
    history: Sequence[SurpriseSample],
    *,
    unit: str,
    caliber: str,
    min_history: int,
) -> tuple[Decimal | None, StandardizationStatus, int]:
    matched = [sample for sample in history if sample.unit == unit and sample.caliber == caliber]
    size = len(matched)
    if size < min_history:
        return None, "insufficient_history", size
    values = [Fraction(sample.difference) for sample in matched]
    mean = sum(values, Fraction(0)) / size
    variance = sum(((value - mean) ** 2 for value in values), Fraction(0)) / (size - 1)
    if variance == 0:
        return None, "zero_variance", size
    with localcontext() as ctx:
        ctx.prec = STANDARDIZED_PRECISION
        ctx.rounding = ROUND_HALF_EVEN
        stddev = (Decimal(variance.numerator) / Decimal(variance.denominator)).sqrt()
        standardized = difference / stddev
    return standardized, "standardized", size


def compare_surprise(
    actual: EventRecord,
    expectations: Sequence[Expectation],
    *,
    as_of: datetime,
    history: Sequence[SurpriseSample] = (),
    min_history: int = STANDARDIZED_MIN_HISTORY,
) -> SurpriseResult:
    """计算预期差（A10）；任何无法证明的口径缺口都不产出数字。

    判定顺序（与 :data:`SURPRISE_NOTES` 一致）：
    实际值缺失 → 实际值未可知 → 同键预期（同单位 → 同口径 → 公布前可知）→
    同快照冲突 → 配对。跨期/跨单位/跨口径的预期只进 ``rejected``，不参与相减。
    """
    cutoff = _as_utc(as_of, "as_of")
    if not isinstance(actual, EventRecord):
        raise TypeError("actual must be an EventRecord")
    if not isinstance(min_history, int) or min_history < 2:
        raise EventValueError("min_history_must_be_at_least_two")
    for item in expectations:
        if isinstance(item, PriceReaction):
            raise TypeError("price_reaction_is_not_expectation")
        if not isinstance(item, Expectation):
            raise TypeError("expectations must be Expectation instances")

    actual_value = actual.values.get(VALUE_ACTUAL)
    if actual_value is None:
        return SurpriseResult(event_key=actual.key, as_of=cutoff, status="missing_actual_value")
    known_at = max(actual.available_at, actual.received_at)
    if known_at > cutoff:
        # 公布后才可知的数据不得进入公布前的判断：返回状态而不是部分结果。
        return SurpriseResult(
            event_key=actual.key,
            as_of=cutoff,
            status="actual_not_known_yet",
            actual_known_at=known_at,
        )

    actual_parts = parse_event_key(actual.key)
    rejected: list[ExpectationRejection] = []
    same_key: list[Expectation] = []
    period_mismatch = False
    for expectation in expectations:
        if expectation.key == actual.key:
            same_key.append(expectation)
            continue
        candidate = parse_event_key(expectation.key)
        if candidate.same_scope_except_period(actual_parts):
            period_mismatch = True
            rejected.append(ExpectationRejection("period_mismatch", expectation))
        else:
            rejected.append(ExpectationRejection("other_event", expectation))

    def terminal(status: SurpriseStatus, items: Sequence[Expectation] = ()) -> SurpriseResult:
        return SurpriseResult(
            event_key=actual.key,
            as_of=cutoff,
            status=status,
            actual_value=actual_value,
            actual_known_at=known_at,
            history_sample_size=len(history),
            min_history=min_history,
            rejected=tuple(rejected),
            alternatives=tuple(items[:12]),
        )

    if not same_key:
        return terminal("period_mismatch" if period_mismatch else "no_expectation")

    actual_unit = actual.unit
    unit_matched: list[Expectation] = []
    for expectation in same_key:
        if actual_unit is None or expectation.unit != actual_unit:
            rejected.append(ExpectationRejection("unit_mismatch", expectation))
        else:
            unit_matched.append(expectation)
    if not unit_matched:
        return terminal("unit_mismatch")

    caliber_matched: list[Expectation] = []
    for expectation in unit_matched:
        if actual.caliber is None or expectation.caliber != actual.caliber:
            rejected.append(ExpectationRejection("caliber_mismatch", expectation))
        else:
            caliber_matched.append(expectation)
    if not caliber_matched:
        return terminal("caliber_mismatch")

    usable: list[tuple[Expectation, PreReleaseBasis]] = []
    for expectation in caliber_matched:
        if expectation.known_at > cutoff:
            rejected.append(ExpectationRejection("known_after_as_of", expectation))
            continue
        basis = expectation.pre_release_basis(actual.event_time)
        if basis == "not_proven":
            rejected.append(ExpectationRejection("not_pre_release", expectation))
            continue
        usable.append((expectation, basis))
    if not usable:
        return terminal("expectation_not_pre_release")

    rank = {"system_observed": 2, "source_reported": 1, "not_proven": 0}
    # 同一 provider + 同一证明路径（同一 vintage 家族）只保留最新一版，避免把同一
    # 预期的多次重读当成多个投票；不同 provider 的差异保留为 alternatives。
    #
    # 冲突判定必须在「取最新」**之前**做：同一 provider、同一快照时刻（vintage 时钟与
    # 系统得知时刻都相同）却给出两个不同数值，是来源自相矛盾，不能被排序悄悄择一。
    # 若先按 provider 折叠，冲突的那一版会被直接丢掉，导致静默采纳任意一个值。
    snapshot_groups: dict[tuple[str, str, datetime, datetime], list[Expectation]] = {}
    for expectation, basis in usable:
        snapshot_key = (
            expectation.provider,
            basis,
            expectation.vintage_clock,
            expectation.known_at,
        )
        snapshot_groups.setdefault(snapshot_key, []).append(expectation)
    conflicts = [
        group
        for group in snapshot_groups.values()
        if len({expectation.value for expectation in group}) > 1
    ]

    latest_by_slot: dict[tuple[str, str], tuple[Expectation, PreReleaseBasis]] = {}
    for expectation, basis in usable:
        slot = (expectation.provider, basis)
        prior = latest_by_slot.get(slot)
        if prior is None or (
            expectation.vintage_clock,
            expectation.known_at,
            expectation.vintage,
        ) > (prior[0].vintage_clock, prior[0].known_at, prior[0].vintage):
            latest_by_slot[slot] = (expectation, basis)
    candidates = sorted(
        latest_by_slot.values(),
        key=lambda item: (
            rank[item[1]],
            item[0].vintage_clock,
            item[0].known_at,
            item[0].provider,
            item[0].vintage,
        ),
        reverse=True,
    )
    selected, selected_basis = candidates[0]
    if conflicts:
        # 冲突时保留全部涉事预期作为证据，但**不输出任何差值**。
        conflict_expectations = tuple(
            sorted(
                (expectation for group in conflicts for expectation in group),
                key=lambda item: (item.provider, item.vintage, str(item.value)),
            )[:12]
        )
        return SurpriseResult(
            event_key=actual.key,
            as_of=cutoff,
            status="conflicting_consensus",
            actual_value=actual_value,
            actual_known_at=known_at,
            selected=selected,
            pre_release_basis=selected_basis,
            history_sample_size=len(history),
            min_history=min_history,
            rejected=tuple(rejected),
            alternatives=conflict_expectations,
        )

    raw = _difference(actual_value, selected.value)
    standardized, status, size = _standardize(
        raw,
        history,
        unit=selected.unit,
        caliber=selected.caliber,
        min_history=min_history,
    )
    return SurpriseResult(
        event_key=actual.key,
        as_of=cutoff,
        status="paired",
        actual_value=actual_value,
        actual_known_at=known_at,
        selected=selected,
        pre_release_basis=selected_basis,
        raw_difference=raw,
        standardized=standardized,
        standardization_status=status,
        history_sample_size=size,
        min_history=min_history,
        rejected=tuple(rejected),
        alternatives=tuple(item[0] for item in candidates[1:13]),
    )


# ---------------------------------------------------------------------------
# 解锁阶段汇总（计划 vs 实际不混淆）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UnlockStageSummary:
    """单条解锁事件的各阶段快照（``as_of`` 时刻）。

    ``additive_supply_quantity`` 只有一个来源：优先 ``SELLABLE``，其次
    ``EXCHANGE_DEPOSIT``（仅知去向时）。绝不相加——交易所存入是可售量的去向。
    """

    event_key: str
    asset: str
    reference_period: str
    as_of: datetime
    planned_quantity: Decimal | None
    committed_quantity: Decimal | None
    claimed_quantity: Decimal | None
    unstaking_quantity: Decimal | None
    sellable_quantity: Decimal | None
    exchange_deposit_quantity: Decimal | None
    absorbed_quantity: Decimal | None
    additive_supply_quantity: Decimal | None
    sell_pressure_basis: Literal["none", "sellable", "exchange_deposit"]
    stage_versions: tuple[tuple[str, int], ...]
    formula_version: str = EVENT_SCHEMA_VERSION

    @property
    def planned_only(self) -> bool:
        """只有计划/承诺/领取量、尚无任何可售证据时为 True（不得当作卖压）。"""
        return self.sell_pressure_basis == "none"


def summarize_unlock(event: MergedEvent, *, as_of: datetime) -> UnlockStageSummary:
    """按阶段取 ``as_of`` 之前最新的该阶段版本；阶段之间绝不互相顶替。"""
    if event.event_type != "token_unlock":
        raise AssetApplicabilityError("not_a_token_unlock_event")
    cutoff = _as_utc(as_of, "as_of")
    latest_by_stage: dict[SupplyStage, EventVersion] = {}
    for version in event.versions:
        if version.stage is None:
            continue
        # 默认按接收时钟回放（与 version_at 一致）：刚收到但 published 时钟过去的记录
        # 在 received 基准下仍不算已知，避免用未到手的事实构造卖压。
        if version.received_at > cutoff:
            continue
        stage = SupplyStage(version.stage)
        prior = latest_by_stage.get(stage)
        if prior is None or (version.received_at, version.version) > (
            prior.received_at,
            prior.version,
        ):
            latest_by_stage[stage] = version

    def quantity(stage: SupplyStage) -> Decimal | None:
        version = latest_by_stage.get(stage)
        return None if version is None else version.values.get(VALUE_QUANTITY)

    sellable = quantity(SupplyStage.SELLABLE)
    deposit = quantity(SupplyStage.EXCHANGE_DEPOSIT)
    if sellable is not None:
        additive, basis = sellable, "sellable"
    elif deposit is not None:
        additive, basis = deposit, "exchange_deposit"
    else:
        additive, basis = None, "none"
    return UnlockStageSummary(
        event_key=event.key,
        asset=event.subject,
        reference_period=event.reference_period,
        as_of=cutoff,
        planned_quantity=quantity(SupplyStage.PLANNED),
        committed_quantity=quantity(SupplyStage.COMMITTED),
        claimed_quantity=quantity(SupplyStage.CLAIMED),
        unstaking_quantity=quantity(SupplyStage.UNSTAKING),
        sellable_quantity=sellable,
        exchange_deposit_quantity=deposit,
        absorbed_quantity=quantity(SupplyStage.ABSORBED),
        additive_supply_quantity=additive,
        sell_pressure_basis=basis,
        stage_versions=tuple(
            sorted((stage.value, version.version) for stage, version in latest_by_stage.items())
        ),
    )


# ---------------------------------------------------------------------------
# 跨资产：逐资产条件解释，没有全市场总分
# ---------------------------------------------------------------------------

ImpactDirection = Literal["supports", "suppresses", "neutral"]


@dataclass(frozen=True, slots=True)
class AssetImpactRule:
    """一条**显式**的资产影响规则（调用方提供，模块不发明经济学结论）。

    ``assets`` 必须显式列出；空集合视为非法——「不写资产」不等于「适用于所有资产」，
    后者正是把全市场宏观总分套到每个方向上的来源。
    """

    event_type: str
    identity: str
    channel: str
    direction: ImpactDirection
    condition: str
    assets: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.event_type not in EVENT_TYPES:
            raise AssetApplicabilityError(f"event_type_unknown:{self.event_type}")
        object.__setattr__(self, "identity", normalize_identity(self.identity))
        object.__setattr__(self, "channel", normalize_identity(self.channel))
        if self.direction not in ("supports", "suppresses", "neutral"):
            raise AssetApplicabilityError(f"impact_direction_unknown:{self.direction}")
        if not isinstance(self.condition, str) or not _collapse(self.condition):
            raise AssetApplicabilityError("impact_condition_empty")
        object.__setattr__(self, "condition", _collapse(self.condition))
        # 资产代码用 normalize_asset：绝不能过宏观标的的 US→GLOBAL 别名，否则
        # 「US 国债」这类资产会和事件标的作用域混在一处（跨身份混用）。
        resolved = {normalize_asset(asset) for asset in self.assets}
        if not resolved:
            raise AssetApplicabilityError("impact_rule_requires_explicit_assets")
        object.__setattr__(self, "assets", tuple(sorted(resolved)))

    def applies_to(self, asset: str) -> bool:
        return normalize_asset(asset) in self.assets


@dataclass(frozen=True, slots=True)
class AssetImpact:
    """某个资产在某条通道上的条件解释（单列，不汇总成总分）。"""

    asset: str
    channel: str
    direction: ImpactDirection
    condition: str
    event_key: str
    reference_period: str
    event_time: datetime
    available_at: datetime
    version: int
    value: Decimal | None


@dataclass(frozen=True, slots=True)
class AssetImpactBook:
    """单资产影响书：只有逐条影响与未映射事件，**没有**跨资产总分字段。"""

    asset: str
    as_of: datetime
    impacts: tuple[AssetImpact, ...]
    unmapped_event_keys: tuple[str, ...]
    formula_version: str = EVENT_SCHEMA_VERSION

    def channels(self) -> tuple[str, ...]:
        return tuple(sorted({impact.channel for impact in self.impacts}))


def _single_impact_value(version: EventVersion) -> Decimal | None:
    values = [value for value in version.values.values() if value is not None]
    if len(values) == 1:
        return values[0]
    return version.values.get(VALUE_ACTUAL)


def asset_impacts(
    asset: str,
    events: Sequence[MergedEvent],
    rules: Sequence[AssetImpactRule],
    *,
    as_of: datetime,
) -> AssetImpactBook:
    """逐资产、逐通道输出条件解释；不产出、也不接受「全市场宏观总分」。

    未在本资产规则里登记的事件会进 ``unmapped_event_keys``（透明缺口），
    而不是借用别的资产的结论——跨资产泄漏 0 次由此保证。
    """
    cutoff = _as_utc(as_of, "as_of")
    resolved_asset = normalize_asset(asset)
    impacts: list[AssetImpact] = []
    covered: set[str] = set()
    for rule in rules:
        if not isinstance(rule, AssetImpactRule):
            raise TypeError("rules must be AssetImpactRule instances")
        if not rule.applies_to(resolved_asset):
            continue
        for event in events:
            if event.event_type != rule.event_type or event.identity != rule.identity:
                continue
            version = event.version_at(cutoff)
            if version is None:
                continue
            covered.add(event.key)
            impacts.append(
                AssetImpact(
                    asset=resolved_asset,
                    channel=rule.channel,
                    direction=rule.direction,
                    condition=rule.condition,
                    event_key=event.key,
                    reference_period=event.reference_period,
                    event_time=version.event_time,
                    available_at=version.available_at,
                    version=version.version,
                    value=_single_impact_value(version),
                )
            )
    impacts.sort(key=lambda item: (item.event_key, item.channel, item.version))
    unmapped = tuple(sorted(event.key for event in events if event.key not in covered))
    return AssetImpactBook(
        asset=resolved_asset,
        as_of=cutoff,
        impacts=tuple(impacts),
        unmapped_event_keys=unmapped,
    )


__all__ = [
    "EVENT_SCHEMA_VERSION",
    "KEY_VERSION",
    "STANDARDIZED_MIN_HISTORY",
    "SURPRISE_NOTES",
    "SURPRISE_VERSION",
    "EARNINGS_SESSIONS",
    "EVENT_TYPES",
    "EXPECTATION_BASES",
    "RECORD_ROLES",
    "STAGE_ORDER",
    "VALUE_ACTUAL",
    "VALUE_CONSENSUS",
    "VALUE_PREVIOUS",
    "VALUE_QUANTITY",
    "AssetApplicabilityError",
    "AssetImpact",
    "AssetImpactBook",
    "AssetImpactRule",
    "EarningsSession",
    "EventClockError",
    "EventError",
    "EventIdentityError",
    "EventKeyParts",
    "EventMergeError",
    "EventRecord",
    "EventValueError",
    "EventVersion",
    "Expectation",
    "ExpectationBasis",
    "ExpectationRejection",
    "ImpactDirection",
    "MergeResult",
    "MergedEvent",
    "PriceReaction",
    "PreReleaseBasis",
    "RecordRole",
    "StandardizationStatus",
    "SupplyStage",
    "SurpriseResult",
    "SurpriseSample",
    "SurpriseStatus",
    "UnlockStageSummary",
    "asset_impacts",
    "compare_surprise",
    "cot_report",
    "cot_statistical_date",
    "earnings_release",
    "event_key",
    "event_uid",
    "macro_event",
    "macro_event_key",
    "merge_events",
    "news_reference",
    "normalize_identity",
    "normalize_publisher",
    "normalize_reference_period",
    "normalize_subject",
    "parse_event_key",
    "resolve_zone",
    "stage_is_sell_pressure",
    "summarize_unlock",
    "to_utc",
    "token_unlock",
]
