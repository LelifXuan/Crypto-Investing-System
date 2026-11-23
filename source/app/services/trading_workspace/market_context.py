"""交易工作区三组环境摘要与事件时间线（W3-E / P06.2：A10 环境、事件与跨资产背景）。

依据
- ``docs/trading-workspace-implementation-roadmap-20261111.md`` §11（P06 三步）：
  P06.2「三组环境摘要＋时间线，市场/标的过滤；日历与宏观信息合并；工作区引用相关摘要」，
  检测标准 G-U03「默认每组≤3个核心值、工作区事件摘要≤3条」，并附
  「折叠保留原值和来源，不以删掉有效证据达成性能指标」。
- ``docs/trading-workspace-algorithm-spec-20261111.md`` §13（A10）：
  宏观观测与事件共用身份，时间线负责发布/预定时间，环境摘要负责最新状态；
  「宏观对不同资产的影响单列条件解释，不从一个全市场宏观总分直接决定所有方向」。
- 验收矩阵 G-U03（默认每组 ≤3 核心值 / 工作区事件摘要 ≤3 条 / 完整内容可展开）
  与 G-D03（as_of 之后可知的事实一律排除）。

本模块是**纯计算**：不读库、不写库、不抓源、不发请求、不渲染、不生成方向票。
上游只读复用：

- ``trading_workspace.events``：``EventRecord`` / ``merge_events`` / ``MergedEvent`` /
  ``AssetImpactRule`` / ``asset_impacts`` / ``normalize_asset``。事件身份、跨源去重、
  修订回放、逐资产条件解释**只有一份实现**，本模块不复制第二套。
- ``schemas.trading_workspace.AvailabilityState``：``ready`` / ``stale`` / ``missing`` /
  ``unavailable`` 四个可用态与合同同源，不新造词汇。
- 既有指标键取自 ``app/monitoring/configs/macro_data_sources.v2.json`` 的 ``id``
  （``effr`` / ``cpi_yoy`` / ``nfp`` / ``vix`` / ``hy_spread`` …），本模块只声明
  「哪个键是核心值」，不改写任何 provider 配置。

一、三组环境摘要与核心值（每组默认最多 :data:`CORE_VALUES_PER_GROUP` 个）
------------------------------------------------------------------------
每组三个默认核心值（rank 1—3），其余为折叠项（不下发默认视图，展开后原值+来源完整）：

- ``liquidity_rates`` 流动性与利率：``policy_rate``、``net_liquidity``(派生)、
  ``dollar_index``；折叠 ``sofr``、``bank_reserves``。
- ``inflation_labor`` 通胀与就业：``cpi_yoy``、``core_cpi_yoy``、``nfp``；
  折叠 ``unemployment_rate``、``initial_claims``。
- ``risk_appetite`` 风险偏好：``vix``、``credit_spread``、``risk_asset_momentum``(派生)；
  折叠 ``ig_spread``、``financial_conditions``、``move_index``。

组标签由 :data:`GROUP_LABELS` 给出（流动性与利率 / 通胀与就业 / 风险偏好）。

选值理由（每个 spec 的 ``rationale`` 字段，运行时由 :func:`core_value_table` 输出）：
宏观指标有几十个，默认视图只回答三个问题——**钱贵不贵**（政策利率 + 净流动性 + 美元）、
**通胀和就业往哪走**（CPI / 核心 CPI / 非农）、**市场敢不敢冒险**（VIX / 信用利差 /
风险资产动量）。其余指标不是被删除，而是折叠：``folded_values`` 里带完整原值、单位、
三元时钟与来源，测试断言「折叠项与核心项字段集合一致」——这正是不允许用"删证据"
换性能的结构性保证。``folded_keys`` 恒下发（只是键名，无值），UI 可显示「还有 N 项」。

二、派生值（公式版本化，输入不全即不计算）
------------------------------------------
- ``net_liquidity``（``net_liquidity_from_fed_balance_sheet_minus_tga_minus_rrp_v1``）::

      net_liquidity = fed_balance_sheet(USD) - tga(USD) - reverse_repo(USD)

  三条腿单位写作 ``million_usd`` / ``million_usd`` / ``billion_usd``，按
  :data:`USD_SCALE` **显式**换算到一个 USD 基数再相减，绝不按"数字看起来差不多"直接减。
  任何一条腿缺失 → ``missing``（``missing_legs=[...]``），**不做部分相减**（部分相减
  等于把缺失腿当 0）。三条腿 ``event_time`` 最大偏斜超过
  :data:`DERIVED_MAX_LEG_SKEW_SECONDS` → ``missing``（``derived_legs_time_skew``）：
  相隔数周的准备金与逆回购相减不是一个时点的状态。
- ``risk_asset_momentum``（``risk_asset_momentum_close_to_close_v1``）：同一序列、同一
  来源的两个收盘水平，间隔 ≥ :data:`MOMENTUM_MIN_LOOKBACK_DAYS` 天，
  值 = ``latest / lookback - 1``（单位 ``ratio``，不是百分数）。缺历史、跨来源拼接、
  前值非正 → 各自独立的缺失原因，不返回 0。

派生值的时钟按**保守合成**：``event_time`` 取最早腿（结论只和最新鲜的输入一样新），
``available_at`` 取最晚腿（全部腿都发布后才可知），``received_at`` 取最晚收到，
``sources`` 列出全部腿来源。``derivation`` 块保存公式、输入序列、每腿来源与原单位。

三、可用态（``availability``）与"缺失不填零"
--------------------------------------------
| availability | 含义 | ``value`` |
|---|---|---|
| ``ready`` | 在新鲜度预算内 | 原值 |
| ``stale`` | 超龄但仍有值 | 保留 last-known-good |
| ``missing`` | 应有但没有可用记录 | ``None`` |
| ``unavailable`` | 该来源**未接入**结构化通道 | ``None`` |

- ``stale`` 附 ``last_known_good=True``、``risk_action="tighten_only"``、
  ``trigger_eligible=False``：过期值可读但不得当新鲜输入。
- ``missing`` 附 ``missing_reason`` + ``missing_detail``（``no_reading_for_series`` /
  ``unit_mismatch`` / ``derived_legs_missing`` / ``insufficient_lookback_history`` …）；
  ``unavailable`` 的 ``missing_reason`` 恒为 ``source_not_integrated``。
- 无记录 → ``missing``，``value=None``；**绝不**返回 ``0``、空字符串或上一次的值冒充当前。
- 单位不匹配且无法显式换算 → ``missing``（``unit_mismatch``），不静默按同单位解读。
- ``stale`` 保留旧值是为了可解释性（AGENTS §九.1 的 last-known-good 方向），但同时
  必须收紧权限位（``risk_action="tighten_only"``）——不把过期当新鲜。
- 环境值恒为**背景**（``scope="global_background"``、``directional_conclusion=None``、
  ``trigger_eligible=False``）：宏观水平本身不构成任何标的的方向票。

四、事件时间线与工作区过滤（G-U03 ≤3 条）
----------------------------------------
输入 ``EventRecord`` 一律交给 ``events.merge_events`` 合并（同一事实只有一个身份、
修订追加版本、新闻只作引用），本模块**不自建第二条合并逻辑**。时间线按：

1. **可知时钟**：``MergedEvent.version_at(as_of)`` 取 ``as_of`` 当时已知的最新版本，
   晚于 ``as_of`` 收到的修订/发布值一律不出现（G-D03）。``event_time`` 已过但当时
   只有一个不含数值的版本（只有排期或新闻引用）→ ``pending_release=True``
   （「该发布了但还没收到」），**不填假数值**。
2. **时间窗**（按 horizon 决定，见 :data:`HORIZON_WINDOWS`）：``event_time`` 必须落在
   ``[as_of - lookback, as_of + forward]``。窗口外的历史事件进不了工作区摘要。
3. **资产相关性**（显式规则，不做"所有事件都相关"的假设）：
   - ``asset_subject``：事件 ``subject`` 规范化后等于该资产（本资产的解锁 / 财报）；
   - ``asset_impact_rule``：``AssetImpactRule`` 显式为该资产登记了
     ``(event_type, identity)`` → 时间线条目附 ``impact_channels`` 条件解释；
   - ``market_background``：``macro_release`` 且 ``subject == "GLOBAL"``（美国宏观
     统计规范化后的标的）→ 作为**所有资产共用**的背景进时间线，
     ``impact_channels=[]``，**不**产出该资产的方向结论；
   - 以上三条都不满足（如别的公司的财报 ``AAPL``）→ 该事件**不属于**本资产工作区，
     不进摘要也不进全量列表。
   因此 BTC 不会收到只在 ``assets=("SPY",)`` 规则里登记的股票专属结论。
4. **排序**（确定、可回放）：即将发生的排期（``timing="upcoming"``，最近者优先）→
   已发生且有实际值（``value_state="actual_values"``，最新者优先）→ 已发生但只有排期
   （``scheduled_only``）。同分按 ``event_uid`` 排序。
5. **摘要 ≤3**：``event_timeline.summary_events`` 恒不超过 :data:`EVENT_SUMMARY_LIMIT`；
   ``total_relevant_events`` 如实给出总数；``include_full_timeline=True`` 时
   ``all_events`` 返回窗口内全部相关事件（摘要仍是同一条 ≤3 列表，不因展开而变形）。

五、工作区引用相关摘要（不把全市场总分当该资产结论）
--------------------------------------------------
``asset_conditionals`` 直接复用 ``events.asset_impacts(asset, events, rules, as_of)``：
逐资产、逐通道的条件解释，**没有**跨资产总分字段（``AssetImpactBook`` 本身就没有）。
时间线条目通过 ``impact_channels`` 挂上与它相关的条件解释；``unmapped_event_keys``
透明列出"本资产没有登记规则"的事件键——缺口可见而不是继承别的资产结论。

六、本模块不做的事
------------------
不计算综合宏观分、不给方向、不排序标的、不发布快照、不写预算/仓位、不抓源、不渲染
文案。事件风险限额（P06.3 的事件风险限制）与预期差数值（``events.compare_surprise``）
不在本模块内重组。

七、恒为不可用的值（如实上报，不假装已接入）
--------------------------------------------
``move_index``（MOVE 债券波动率）在 ``macro_data_sources.v2.json`` 里唯一的通道是
``websearch_cache``（optional，无结构化授权），本模块把它标记为
``integration_status="not_integrated"``，因此**永远**返回
``availability="unavailable"`` / ``missing_reason="source_not_integrated"``，不进默认视图
（折叠项）。其余序列的 provider 映射存在，但能否取到取决于部署时的 Key 与授权：
缺 Key 时调用方不应补假记录，而是不传该序列，本模块如实返回 ``missing``。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from enum import Enum
from types import MappingProxyType
from typing import Any, Literal

from app.schemas.trading_workspace import AvailabilityState
from app.services.trading_workspace.events import (
    EVENT_SCHEMA_VERSION,
    AssetImpactRule,
    EventRecord,
    EventVersion,
    MergedEvent,
    asset_impacts,
    merge_events,
    normalize_asset,
)

__all__ = [
    "CORE_VALUES_PER_GROUP",
    "CORE_VALUE_SPECS",
    "DERIVED_MAX_LEG_SKEW_SECONDS",
    "DERIVATION_VERSION",
    "ENVIRONMENT_GROUPS",
    "EVENT_RELEVANCE_RULES",
    "EVENT_SUMMARY_LIMIT",
    "EVENT_SCHEMA_VERSION",
    "GROUP_LABELS",
    "HORIZON_WINDOWS",
    "MARKET_CONTEXT_VERSION",
    "MARKET_BACKGROUND_EVENT_TYPES",
    "MOMENTUM_MIN_LOOKBACK_DAYS",
    "NET_LIQUIDITY_DERIVATION_ID",
    "NON_CLAIMS",
    "RISK_ASSET_MOMENTUM_DERIVATION_ID",
    "UNIT_ALIASES",
    "USD_SCALE",
    "CoreValueSpec",
    "EnvironmentGroup",
    "MacroReading",
    "MarketContextError",
    "build_market_context",
    "core_value_table",
    "environment_groups",
    "event_relevance_rules",
    "source_gap_table",
]

# ---------------------------------------------------------------------------
# 版本与阈值
# ---------------------------------------------------------------------------

MARKET_CONTEXT_VERSION = "trading-workspace-market-context-v1"
"""环境摘要 + 事件时间线的整体口径版本（消费方须回传，便于回放对账）。"""

DERIVATION_VERSION = "market-context-derivations-v1"
"""派生值公式族版本：任一公式或换算表变化都必须升版号。"""

NET_LIQUIDITY_DERIVATION_ID = "net_liquidity_from_fed_balance_sheet_minus_tga_minus_rrp_v1"
"""净流动性派生身份：``WALCL - WTREGEN - RRPONTSYD``（同一 USD 基数）。"""

RISK_ASSET_MOMENTUM_DERIVATION_ID = "risk_asset_momentum_close_to_close_v1"
"""风险资产动量派生身份：同源两收盘水平 ``latest / lookback - 1``。"""

CORE_VALUES_PER_GROUP = 3
"""每组默认核心值上限（G-U03 硬约束：默认每组 ≤3 个核心值）。"""

EVENT_SUMMARY_LIMIT = 3
"""工作区事件摘要上限（G-U03 硬约束：工作区事件摘要 ≤3 条）。"""

DERIVED_MAX_LEG_SKEW_SECONDS = 7 * 24 * 3600.0
"""派生值各腿 ``event_time`` 允许的最大偏斜；超出即不计算（不跨时点相减）。"""

MOMENTUM_MIN_LOOKBACK_DAYS = 20
"""风险资产动量要求的最小回看间隔（自然日）。"""

WORKING_PRECISION = 50

_DAY_SECONDS = 24 * 3600.0

HORIZON_WINDOWS: Mapping[str, dict[str, Any]] = MappingProxyType(
    {
        "weekly": {
            "lookback_days": 14,
            "forward_days": 14,
            "basis": "two_week_event_window_around_as_of",
        },
        "daily": {
            "lookback_days": 7,
            "forward_days": 7,
            "basis": "one_week_event_window_around_as_of",
        },
        "h4": {
            "lookback_days": 2,
            "forward_days": 2,
            "basis": "two_day_event_window_around_as_of",
        },
    }
)
"""事件时间窗（按交易级别）：只影响哪些事件进工作区摘要，不影响任何数值。"""

USD_SCALE: Mapping[str, Decimal] = MappingProxyType(
    {
        "usd": Decimal(1),
        "thousand_usd": Decimal(1000),
        "million_usd": Decimal("1000000"),
        "billion_usd": Decimal("1000000000"),
    }
)
"""USD 计价单位到基数的**显式**换算因子（派生相减前必须换算到同一基数）。"""

NON_CLAIMS: tuple[str, ...] = (
    "global_macro_score",
    "per_asset_direction_from_macro_level",
    "trade_signal",
    "execution_permission",
    "realtime_macro_update",
    "forward_filled_missing_value",
    "cross_asset_conclusion_reuse",
)
"""本模块明确**不**产出的结论（前端与审计可据此拒绝误读）。"""

EVENT_RELEVANCE_RULES: tuple[dict[str, str], ...] = (
    {
        "rule": "asset_subject",
        "condition": "事件 subject 规范化后等于当前资产（本资产的解锁/财报）",
    },
    {
        "rule": "asset_impact_rule",
        "condition": "AssetImpactRule 显式为当前资产登记了该 (event_type, identity)",
    },
    {
        "rule": "market_background",
        "condition": (
            "event_type 属于 MARKET_BACKGROUND_EVENT_TYPES（市场级宏观发布）："
            "进时间线作背景，但**不**产出该资产的任何条件解释"
        ),
    },
    {
        "rule": "not_relevant",
        "condition": "以上三条都不满足（如别的公司的财报）；不进工作区摘要",
    },
)

MARKET_BACKGROUND_EVENT_TYPES: frozenset[str] = frozenset({"macro_release"})
"""市场级背景事件类型：``subject`` 为 ``GLOBAL``（美国宏观统计规范化后的标的）的
宏观发布是所有资产工作区共用的背景时间线。

这是**显式声明**而不是"默认全部相关"：只有登记在这里的事件类型 + ``GLOBAL`` 标的
才作为背景进时间线，且**不**附带任何逐资产条件解释（``impact_channels=[]``）。
公司财报、解锁、非 GLOBAL 标的的宏观事件必须走 ``asset_subject`` 或
``AssetImpactRule``，否则不进该资产工作区——这正是"BTC 不收到股票专属结论"的
结构性保证。"""


class MarketContextError(ValueError):
    """契约违反（级别未知 / 时间缺时区 / 数值类型非法）；数据缺口走状态字段。"""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


# ---------------------------------------------------------------------------
# 分组
# ---------------------------------------------------------------------------


class EnvironmentGroup(str, Enum):
    """三组环境摘要（路线图 §11 / A10 的固定三组）。"""

    LIQUIDITY_RATES = "liquidity_rates"
    INFLATION_LABOR = "inflation_labor"
    RISK_APPETITE = "risk_appetite"


GROUP_LABELS: Mapping[EnvironmentGroup, str] = MappingProxyType(
    {
        EnvironmentGroup.LIQUIDITY_RATES: "流动性与利率",
        EnvironmentGroup.INFLATION_LABOR: "通胀与就业",
        EnvironmentGroup.RISK_APPETITE: "风险偏好",
    }
)

ENVIRONMENT_GROUPS: tuple[EnvironmentGroup, ...] = (
    EnvironmentGroup.LIQUIDITY_RATES,
    EnvironmentGroup.INFLATION_LABOR,
    EnvironmentGroup.RISK_APPETITE,
)
"""固定顺序；UI 一级分组不得自行增删（G-U03 证据一级分组 ≤3）。"""


# ---------------------------------------------------------------------------
# 输入记录
# ---------------------------------------------------------------------------


def _collapse(value: str) -> str:
    return " ".join(value.strip().split())


def _as_utc(field_name: str, value: Any) -> datetime:
    """强制带时区并转 UTC；naive datetime 一律拒绝（不静默按 UTC 猜）。"""
    if not isinstance(value, datetime):
        raise MarketContextError("market_context_datetime_required", field_name)
    if value.tzinfo is None or value.utcoffset() is None:
        raise MarketContextError("market_context_timezone_required", field_name)
    return value.astimezone(UTC)


def _decimal(field_name: str, value: Any) -> Decimal:
    """金额/数量/价格/比率一律 Decimal；bool 是 int 子类也一并拒绝。"""
    if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
        raise MarketContextError(
            "market_context_decimal_required",
            f"{field_name} must be Decimal, got {type(value).__name__}",
        )
    result = value if isinstance(value, Decimal) else Decimal(value)
    if not result.is_finite():
        raise MarketContextError("market_context_decimal_not_finite", field_name)
    return result


def _text(field_name: str, value: Any) -> str:
    if not isinstance(value, str) or not _collapse(value):
        raise MarketContextError("market_context_text_required", field_name)
    return _collapse(value)


@dataclass(frozen=True, slots=True)
class MacroReading:
    """一条已取到的宏观观测（调用方负责取数；本模块只做口径与时钟校验）。

    ``series`` 是 ``macro_data_sources.v2.json`` 的指标 ``id``；``unit`` 是**来源声明**
    的单位（本模块不猜、不改写）；三元时钟与 ``trading_workspace.events`` 同口径：
    ``event_time`` 事实所属时刻、``available_at`` 世界上可知时刻、``received_at``
    本系统收到时刻，且强制 ``received_at >= available_at``。
    """

    series: str
    value: Decimal
    unit: str
    event_time: datetime
    available_at: datetime
    received_at: datetime
    source: str
    source_revision: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "series", _text("series", self.series))
        object.__setattr__(self, "value", _decimal("value", self.value))
        object.__setattr__(self, "unit", _text("unit", self.unit))
        object.__setattr__(self, "source", _text("source", self.source))
        object.__setattr__(self, "event_time", _as_utc("event_time", self.event_time))
        object.__setattr__(self, "available_at", _as_utc("available_at", self.available_at))
        object.__setattr__(self, "received_at", _as_utc("received_at", self.received_at))
        if self.received_at < self.available_at:
            raise MarketContextError(
                "market_context_received_before_available",
                f"{self.series}: {self.received_at} < {self.available_at}",
            )
        if self.source_revision is not None:
            object.__setattr__(
                self, "source_revision", _text("source_revision", self.source_revision)
            )

    def sort_key(self) -> tuple[Any, ...]:
        return (
            self.event_time,
            self.available_at,
            self.received_at,
            self.source,
            self.source_revision or "",
        )

    def clocks(self) -> dict[str, str]:
        return {
            "event_time": self.event_time.isoformat(),
            "available_at": self.available_at.isoformat(),
            "received_at": self.received_at.isoformat(),
        }


# ---------------------------------------------------------------------------
# 核心值规格
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CoreValueSpec:
    """一个环境摘要值的**冻结规格**（身份 + 单位 + 新鲜度预算 + 是否默认视图）。

    ``default_rank`` 为 ``1..CORE_VALUES_PER_GROUP`` 表示进默认视图；``None`` 表示折叠
    （仍可展开，原值与来源完整）。``series`` 是该值依赖的指标键：level 型恰好一个，
    derived 型列出全部腿。``accepted_units`` 只允许**同一数量的不同写法**（标签归一，
    因子 1）；跨量纲换算只发生在派生公式内，且必须走 :data:`USD_SCALE`。
    """

    key: str
    group: EnvironmentGroup
    label: str
    role: Literal["level", "derived"]
    unit: str
    series: tuple[str, ...]
    rationale: str
    max_age_seconds: float
    default_rank: int | None = None
    accepted_units: tuple[str, ...] = ()
    derivation: str | None = None
    formula: str | None = None
    unit_note: str = ""
    integration_status: Literal["integrated", "not_integrated"] = "integrated"
    integration_note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "key", _text("key", self.key))
        object.__setattr__(self, "label", _text("label", self.label))
        object.__setattr__(self, "unit", _text("unit", self.unit))
        if self.role not in ("level", "derived"):
            raise MarketContextError("market_context_role_unknown", self.key)
        if not self.series or any(not _collapse(item) for item in self.series):
            raise MarketContextError("market_context_series_required", self.key)
        if self.role == "level":
            if len(self.series) != 1:
                raise MarketContextError("market_context_level_requires_one_series", self.key)
            if self.derivation is not None or self.formula is not None:
                raise MarketContextError("market_context_level_has_derivation", self.key)
            if not self.accepted_units:
                raise MarketContextError("market_context_level_units_required", self.key)
        else:
            if self.derivation is None or self.formula is None:
                raise MarketContextError("market_context_derived_requires_formula", self.key)
        if self.default_rank is not None and not 1 <= self.default_rank <= CORE_VALUES_PER_GROUP:
            raise MarketContextError("market_context_rank_out_of_range", self.key)
        if not float(self.max_age_seconds) > 0:
            raise MarketContextError("market_context_max_age_invalid", self.key)
        object.__setattr__(
            self, "accepted_units", tuple(_collapse(item) for item in self.accepted_units)
        )
        object.__setattr__(self, "series", tuple(_collapse(item) for item in self.series))

    @property
    def is_core(self) -> bool:
        return self.default_rank is not None


_LIQUIDITY = EnvironmentGroup.LIQUIDITY_RATES
_INFLATION = EnvironmentGroup.INFLATION_LABOR
_RISK = EnvironmentGroup.RISK_APPETITE
_PERCENT_UNITS = ("percent", "%", "pct")

CORE_VALUE_SPECS: tuple[CoreValueSpec, ...] = (
    # --- 流动性与利率 -------------------------------------------------------
    CoreValueSpec(
        key="policy_rate",
        group=_LIQUIDITY,
        label="政策利率（EFFR）",
        role="level",
        unit="percent",
        accepted_units=_PERCENT_UNITS,
        series=("effr",),
        rationale=(
            "EFFR 是政策利率的**实际成交**水平（不是目标区间上下限的行政值），"
            "是全部美元资产贴现率的第一锚点。"
        ),
        default_rank=1,
        max_age_seconds=7 * _DAY_SECONDS,
    ),
    CoreValueSpec(
        key="net_liquidity",
        group=_LIQUIDITY,
        label="净流动性（Fed 资产负债表 − TGA − 隔夜逆回购）",
        role="derived",
        unit="billion_usd",
        series=("fed_balance_sheet", "tga", "reverse_repo"),
        rationale=(
            "单一指标看不出准备金是被财政部抽走还是被逆回购吸收；"
            "净流动性把三条腿放在同一 USD 基数上，才是「银行体系可用准备金」的可读近似。"
        ),
        default_rank=2,
        max_age_seconds=14 * _DAY_SECONDS,
        derivation=NET_LIQUIDITY_DERIVATION_ID,
        formula="fed_balance_sheet(USD) - tga(USD) - reverse_repo(USD)",
        unit_note=(
            "三腿分别以 million_usd / million_usd / billion_usd 声明，"
            "按 USD_SCALE 换算到同一基数后相减。"
        ),
    ),
    CoreValueSpec(
        key="dollar_index",
        group=_LIQUIDITY,
        label="美元指数（广义贸易加权，FRED DTWEXBGS）",
        role="level",
        unit="index",
        accepted_units=("index",),
        series=("dxy",),
        rationale=(
            "美元是加密与大宗共同的**计价分母**；用广义贸易加权指数而不是 DXY 期货"
            "指数，避免只反映欧元/日元对。"
        ),
        default_rank=3,
        max_age_seconds=7 * _DAY_SECONDS,
    ),
    CoreValueSpec(
        key="sofr",
        group=_LIQUIDITY,
        label="SOFR 隔夜融资利率",
        role="level",
        unit="percent",
        accepted_units=_PERCENT_UNITS,
        series=("sofr",),
        rationale="回购市场资金成本；EFFR 之外的短端压力读数，折叠备用。",
        max_age_seconds=7 * _DAY_SECONDS,
    ),
    CoreValueSpec(
        key="bank_reserves",
        group=_LIQUIDITY,
        label="银行准备金余额",
        role="level",
        unit="billion_usd",
        # 只接受来源声明的那一个量级（FRED WRESBAL 以十亿美元计）。换成 million_usd
        # 就是另一个量级，必须由来源显式换算后上报，这里不做静默缩放。
        accepted_units=("billion_usd",),
        series=("bank_reserves",),
        rationale="净流动性的原始腿之一；折叠，避免与派生值重复抢占默认视图。",
        max_age_seconds=14 * _DAY_SECONDS,
        unit_note="来源声明 billion_usd；其他量级按 unit_mismatch 拒绝，不静默缩放。",
    ),
    # --- 通胀与就业 ---------------------------------------------------------
    CoreValueSpec(
        key="cpi_yoy",
        group=_INFLATION,
        label="CPI 同比",
        role="level",
        unit="percent",
        accepted_units=_PERCENT_UNITS,
        series=("cpi_yoy",),
        rationale="通胀的名义口径，是市场与央行的共同参照；同比而非环比，避免单月噪声。",
        default_rank=1,
        max_age_seconds=60 * _DAY_SECONDS,
    ),
    CoreValueSpec(
        key="core_cpi_yoy",
        group=_INFLATION,
        label="核心 CPI 同比",
        role="level",
        unit="percent",
        accepted_units=_PERCENT_UNITS,
        series=("core_cpi_yoy",),
        rationale=(
            "剔除食品能源后的粘性通胀，是政策路径定价的主变量；"
            "与 CPI 同比并列而不是替代，两者之差本身是能源冲击的信息。"
        ),
        default_rank=2,
        max_age_seconds=60 * _DAY_SECONDS,
    ),
    CoreValueSpec(
        key="nfp",
        group=_INFLATION,
        label="非农新增就业（千人）",
        role="level",
        unit="thousand_persons",
        accepted_units=("thousand_persons",),
        series=("nfp",),
        rationale="就业是最快的增长侧证据；单位是千人（流量），不可与失业率（比例）混用或相加。",
        default_rank=3,
        max_age_seconds=45 * _DAY_SECONDS,
        unit_note="月度流量，单位 thousand_persons；不要与 unemployment_rate 的百分比换算。",
    ),
    CoreValueSpec(
        key="unemployment_rate",
        group=_INFLATION,
        label="失业率",
        role="level",
        unit="percent",
        accepted_units=_PERCENT_UNITS,
        series=("unemployment_rate",),
        rationale="与非农互为存量/流量对照，折叠备用（首屏不堆两张就业卡）。",
        max_age_seconds=45 * _DAY_SECONDS,
    ),
    CoreValueSpec(
        key="initial_claims",
        group=_INFLATION,
        label="初请失业金人数",
        role="level",
        unit="persons",
        accepted_units=("persons",),
        series=("initial_claims",),
        rationale="周频就业高频读数；折叠，因为周噪声大且非政策主变量。",
        max_age_seconds=10 * _DAY_SECONDS,
    ),
    # --- 风险偏好 -----------------------------------------------------------
    CoreValueSpec(
        key="vix",
        group=_RISK,
        label="VIX 波动率指数",
        role="level",
        unit="index",
        accepted_units=("index",),
        series=("vix",),
        rationale="美股隐含波动率，风险厌恶的即时温度计；指数单位，不做百分比解读。",
        default_rank=1,
        max_age_seconds=4 * _DAY_SECONDS,
    ),
    CoreValueSpec(
        key="credit_spread",
        group=_RISK,
        label="高收益债利差（HY OAS）",
        role="level",
        unit="percentage_point",
        accepted_units=("percentage_point", "%", "pp"),
        series=("hy_spread",),
        rationale=(
            "信用利差是风险偏好的**融资侧**证据；VIX 只说股票波动，利差才说明再融资窗口是否在关。"
        ),
        default_rank=2,
        max_age_seconds=7 * _DAY_SECONDS,
        unit_note="来源配置以 % 记录（实为百分点），归一标签为 percentage_point，数值不动。",
    ),
    CoreValueSpec(
        key="risk_asset_momentum",
        group=_RISK,
        label="风险资产动量（SPY 收盘对收盘）",
        role="derived",
        unit="ratio",
        accepted_units=("index", "usd"),
        series=("spy",),
        rationale=(
            "VIX/利差是「恐惧程度」，动量是「实际走向」；"
            "两者同向才是风险偏好成立，单看其一容易把低波动当上涨。"
        ),
        default_rank=3,
        max_age_seconds=7 * _DAY_SECONDS,
        derivation=RISK_ASSET_MOMENTUM_DERIVATION_ID,
        formula="latest_close / lookback_close - 1（同源、间隔 >= 20 自然日）",
        unit_note="ratio（非百分数）：0.05 表示 +5%。",
    ),
    CoreValueSpec(
        key="ig_spread",
        group=_RISK,
        label="投资级债利差",
        role="level",
        unit="percentage_point",
        accepted_units=("percentage_point", "%", "pp"),
        series=("ig_spread",),
        rationale="投资级利差变化慢，作为高收益利差的口径对照折叠保留。",
        max_age_seconds=7 * _DAY_SECONDS,
        unit_note="同 credit_spread：标签归一，数值不动。",
    ),
    CoreValueSpec(
        key="financial_conditions",
        group=_RISK,
        label="金融条件指数（NFCI）",
        role="level",
        unit="index",
        accepted_units=("index",),
        series=("financial_conditions",),
        rationale="综合金融条件的周频背景；只作背景，不参与默认三值以免与利差重复。",
        max_age_seconds=14 * _DAY_SECONDS,
    ),
    CoreValueSpec(
        key="move_index",
        group=_RISK,
        label="MOVE 债券波动率",
        role="level",
        unit="index",
        accepted_units=("index",),
        series=("move_index",),
        rationale="利率波动率背景；当前无可核验的结构化通道，仅作折叠位补充。",
        max_age_seconds=7 * _DAY_SECONDS,
        integration_status="not_integrated",
        integration_note="唯一登记通道为 websearch_cache（optional，无结构化授权）；不冒充已接入。",
    ),
)

_SPEC_BY_KEY: Mapping[str, CoreValueSpec] = MappingProxyType(
    {spec.key: spec for spec in CORE_VALUE_SPECS}
)


def _validate_spec_table(specs: Sequence[CoreValueSpec]) -> None:
    """规格表自检：键唯一、每组默认值 ≤3、组内 rank 唯一且连续。"""
    seen: set[str] = set()
    for spec in specs:
        if spec.key in seen:
            raise MarketContextError("market_context_duplicate_core_key", spec.key)
        seen.add(spec.key)
    for group in ENVIRONMENT_GROUPS:
        ranked = sorted(
            (spec for spec in specs if spec.group is group and spec.is_core),
            key=lambda item: item.default_rank or 0,
        )
        if len(ranked) > CORE_VALUES_PER_GROUP:
            raise MarketContextError(
                "market_context_too_many_core_values",
                f"{group.value}={len(ranked)} > {CORE_VALUES_PER_GROUP}",
            )
        ranks = [spec.default_rank for spec in ranked]
        if ranks != list(range(1, len(ranked) + 1)):
            raise MarketContextError("market_context_core_ranks_not_contiguous", group.value)


_validate_spec_table(CORE_VALUE_SPECS)


def core_value_table() -> list[dict[str, Any]]:
    """规格表只读投影（UI/文档/审计共用同一份声明）。"""
    return [
        {
            "key": spec.key,
            "group": spec.group.value,
            "group_label": GROUP_LABELS[spec.group],
            "label": spec.label,
            "role": spec.role,
            "unit": spec.unit,
            "unit_note": spec.unit_note,
            "accepted_units": list(spec.accepted_units),
            "series": list(spec.series),
            "rationale": spec.rationale,
            "default_rank": spec.default_rank,
            "in_default_view": spec.is_core,
            "max_age_seconds": spec.max_age_seconds,
            "derivation": spec.derivation,
            "formula": spec.formula,
            "integration_status": spec.integration_status,
            "integration_note": spec.integration_note,
        }
        for spec in CORE_VALUE_SPECS
    ]


def source_gap_table() -> list[dict[str, Any]]:
    """恒为不可用的值清单（明确说"没接"而不是"暂时没有"）。"""
    return [
        {
            "key": spec.key,
            "group": spec.group.value,
            "series": list(spec.series),
            "integration_status": spec.integration_status,
            "reason": (
                "source_not_integrated" if spec.integration_status == "not_integrated" else None
            ),
            "note": spec.integration_note or None,
        }
        for spec in CORE_VALUE_SPECS
        if spec.integration_status != "integrated"
    ]


def environment_groups() -> list[dict[str, Any]]:
    """三组的只读声明（label/顺序/默认与折叠键）。"""
    groups: list[dict[str, Any]] = []
    for group in ENVIRONMENT_GROUPS:
        specs = [spec for spec in CORE_VALUE_SPECS if spec.group is group]
        core = sorted(
            (spec for spec in specs if spec.is_core), key=lambda item: item.default_rank or 0
        )
        folded = [spec for spec in specs if not spec.is_core]
        groups.append(
            {
                "group_id": group.value,
                "label": GROUP_LABELS[group],
                "core_value_keys": [spec.key for spec in core],
                "folded_value_keys": [spec.key for spec in folded],
                "core_value_limit": CORE_VALUES_PER_GROUP,
            }
        )
    return groups


def event_relevance_rules() -> list[dict[str, str]]:
    """资产相关性规则（供文档/UI 说明"为什么这条事件没进工作区"）。"""
    return [dict(item) for item in EVENT_RELEVANCE_RULES]


# ---------------------------------------------------------------------------
# 单位
# ---------------------------------------------------------------------------

UNIT_ALIASES: Mapping[str, str] = MappingProxyType(
    {
        "%": "percent",
        "pct": "percent",
        "percent": "percent",
        "pp": "percentage_point",
        "percentage_point": "percentage_point",
        "index": "index",
        "thousand_persons": "thousand_persons",
        "persons": "persons",
        "usd": "usd",
        "thousand_usd": "thousand_usd",
        "million_usd": "million_usd",
        "billion_usd": "billion_usd",
        "ratio": "ratio",
    }
)
"""单位写法归一：只折叠同一数量的不同写法，不做量纲换算。"""


def _canonical_unit(unit: str) -> str:
    collapsed = _collapse(unit).lower()
    return UNIT_ALIASES.get(collapsed, collapsed)


def _accepts_unit(spec: CoreValueSpec, unit: str) -> bool:
    return _canonical_unit(unit) in {_canonical_unit(item) for item in spec.accepted_units}


# ---------------------------------------------------------------------------
# 数值文本 / 摘要
# ---------------------------------------------------------------------------


def _work() -> Context:
    return Context(prec=WORKING_PRECISION, rounding=ROUND_HALF_EVEN)


def _decimal_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _digest(payload: Mapping[str, Any]) -> str:
    blob = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=_json_default,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _json_default(value: Any) -> str:
    if isinstance(value, Decimal):
        return _decimal_text(value) or "0"
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"unserializable payload value: {type(value).__name__}")


# ---------------------------------------------------------------------------
# 读数筛选（G-D03：as_of 之后可知的一律排除）
# ---------------------------------------------------------------------------


def _prepare_readings(
    readings: Sequence[MacroReading], *, as_of: datetime
) -> tuple[dict[str, list[MacroReading]], list[dict[str, Any]], list[dict[str, Any]]]:
    """按序列分组，只保留 ``received_at <= as_of`` 且 ``event_time <= as_of`` 的读数。

    返回 ``(accepted_by_series, rejected, series_present)``：``series_present`` 记录
    "有记录但全被拒"的序列，用于把 ``missing`` 的原因写成
    ``reading_received_after_as_of`` 而不是含糊的"没有数据"。
    """
    accepted: dict[str, list[MacroReading]] = {}
    rejected: list[dict[str, Any]] = []
    present: list[dict[str, Any]] = []
    for reading in readings:
        if reading.received_at > as_of:
            rejected.append(
                {
                    "series": reading.series,
                    "source": reading.source,
                    **reading.clocks(),
                    "reason": "reading_received_after_as_of",
                }
            )
            present.append({"series": reading.series, "reason": "reading_received_after_as_of"})
            continue
        if reading.event_time > as_of:
            rejected.append(
                {
                    "series": reading.series,
                    "source": reading.source,
                    **reading.clocks(),
                    "reason": "reading_event_time_after_as_of",
                }
            )
            present.append({"series": reading.series, "reason": "reading_event_time_after_as_of"})
            continue
        accepted.setdefault(reading.series, []).append(reading)
    for rows in accepted.values():
        rows.sort(key=MacroReading.sort_key)
    return accepted, rejected, present


def _rejected_reason_for(series: str, present: Sequence[Mapping[str, Any]]) -> str | None:
    reasons = {row["reason"] for row in present if row["series"] == series}
    if not reasons:
        return None
    return sorted(reasons)[0]


# ---------------------------------------------------------------------------
# 环境值解析
# ---------------------------------------------------------------------------


def _group_availability(counts: Mapping[str, int]) -> str:
    """一组核心值的**组级**可用态（最坏态；只用合同既有词汇）。

    - 任一 ``missing`` / ``unavailable`` → ``missing``
    - 否则任一 ``stale`` → ``stale``
    - 否则（全部 ready）→ ``ready``
    - 全为 ``not_applicable`` → ``not_applicable``
    """
    if counts.get("missing", 0) or counts.get("unavailable", 0):
        return AvailabilityState.MISSING.value
    if counts.get("stale", 0):
        return AvailabilityState.STALE.value
    if counts.get("ready", 0):
        return AvailabilityState.READY.value
    if counts.get("not_applicable", 0):
        return AvailabilityState.NOT_APPLICABLE.value
    return AvailabilityState.MISSING.value


def _empty_value(spec: CoreValueSpec) -> dict[str, Any]:
    """所有环境值的**共同字段集**：核心项与折叠项结构完全一致（折叠不删证据）。"""
    return {
        "key": spec.key,
        "group_id": spec.group.value,
        "label": spec.label,
        "role": spec.role,
        "unit": spec.unit,
        "unit_note": spec.unit_note or None,
        "value": None,
        "display_value": None,
        "source_unit": None,
        "unit_conversion": None,
        "event_time": None,
        "available_at": None,
        "received_at": None,
        "source": None,
        "sources": [],
        "source_revision": None,
        "availability": AvailabilityState.MISSING.value,
        "missing_reason": None,
        "missing_detail": None,
        "freshness": "unknown",
        "source_age_seconds": None,
        "publication_age_seconds": None,
        "max_age_seconds": spec.max_age_seconds,
        "last_known_good": False,
        "risk_action": "none",
        "trigger_eligible": False,
        "blocked_reasons": [],
        "derivation": None,
        "folded": not spec.is_core,
        "default_rank": spec.default_rank,
        "asset_scope": "global_background",
        "directional_conclusion": None,
    }


def _mark_missing(
    payload: dict[str, Any],
    *,
    availability: AvailabilityState,
    reason: str,
    detail: str | None = None,
) -> dict[str, Any]:
    payload.update(
        value=None,
        display_value=None,
        availability=availability.value,
        missing_reason=reason,
        missing_detail=detail,
        freshness="unknown",
        last_known_good=False,
        risk_action="tighten_only",
        trigger_eligible=False,
        blocked_reasons=[f"environment_{reason}"],
    )
    return payload


def _resolve_level(
    spec: CoreValueSpec,
    accepted: Mapping[str, Sequence[MacroReading]],
    present: Sequence[Mapping[str, Any]],
    *,
    as_of: datetime,
) -> dict[str, Any]:
    """单一序列的水平值：最新可知读数 → 单位门禁 → 新鲜度 → 可用态。"""
    payload = _empty_value(spec)
    if spec.integration_status != "integrated":
        return _mark_missing(
            payload,
            availability=AvailabilityState.UNAVAILABLE,
            reason="source_not_integrated",
            detail=spec.integration_note or None,
        )

    series = spec.series[0]
    rows = accepted.get(series, ())
    if not rows:
        reason = _rejected_reason_for(series, present)
        return _mark_missing(
            payload,
            availability=AvailabilityState.MISSING,
            reason=reason or "no_reading_for_series",
            detail=f"series={series}",
        )

    latest = rows[-1]
    if not _accepts_unit(spec, latest.unit):
        return _mark_missing(
            payload,
            availability=AvailabilityState.MISSING,
            reason="unit_mismatch",
            detail=f"{series}: source_unit={latest.unit}, expected={spec.unit}",
        )

    source_age = (as_of - latest.event_time).total_seconds()
    publication_age = (as_of - latest.available_at).total_seconds()
    fresh = source_age <= spec.max_age_seconds
    payload.update(
        value=latest.value,
        display_value=_decimal_text(latest.value),
        source_unit=latest.unit,
        unit_conversion=(
            None
            if _canonical_unit(latest.unit) == _canonical_unit(spec.unit)
            else {
                "from": latest.unit,
                "to": spec.unit,
                "factor": "1",
                "kind": "label_normalization",
            }
        ),
        event_time=latest.event_time.isoformat(),
        available_at=latest.available_at.isoformat(),
        received_at=latest.received_at.isoformat(),
        source=latest.source,
        sources=[latest.source],
        source_revision=latest.source_revision,
        availability=(AvailabilityState.READY.value if fresh else AvailabilityState.STALE.value),
        missing_reason=None,
        missing_detail=None,
        freshness="fresh" if fresh else "stale",
        source_age_seconds=source_age,
        publication_age_seconds=publication_age,
        last_known_good=not fresh,
        risk_action="none" if fresh else "tighten_only",
        trigger_eligible=False,
        blocked_reasons=[] if fresh else ["environment_value_stale"],
    )
    return payload


def _derive_net_liquidity(
    spec: CoreValueSpec,
    accepted: Mapping[str, Sequence[MacroReading]],
    present: Sequence[Mapping[str, Any]],
    *,
    as_of: datetime,
) -> dict[str, Any]:
    """净流动性：三腿齐全 + 同基数 + 时点接近才相减；缺一腿即 missing（不当 0）。"""
    payload = _empty_value(spec)
    legs: dict[str, MacroReading] = {}
    missing_legs: list[str] = []
    bad_unit_legs: list[str] = []
    for series in spec.series:
        rows = accepted.get(series, ())
        if not rows:
            missing_legs.append(series)
            continue
        candidate = rows[-1]
        if _canonical_unit(candidate.unit) not in USD_SCALE:
            bad_unit_legs.append(f"{series}:{candidate.unit}")
            continue
        legs[series] = candidate

    if missing_legs or bad_unit_legs:
        if len(missing_legs) == len(spec.series) and not bad_unit_legs:
            # 三条腿一条都没有：不是"派生缺腿"，而是根本没有读数。
            return _mark_missing(
                payload,
                availability=AvailabilityState.MISSING,
                reason="no_reading_for_series",
                detail=f"series={list(spec.series)}; no legs supplied",
            )
        reasons = []
        if missing_legs:
            reasons.append("derived_legs_missing")
        if bad_unit_legs:
            reasons.append("derived_leg_non_usd_unit")
        return _mark_missing(
            payload,
            availability=AvailabilityState.MISSING,
            reason=reasons[0],
            detail=(
                f"missing_legs={missing_legs}; non_usd_legs={bad_unit_legs}; "
                f"partial_subtraction_refused=True"
            ),
        )

    clocks = [leg.event_time for leg in legs.values()]
    skew = (max(clocks) - min(clocks)).total_seconds()
    if skew > DERIVED_MAX_LEG_SKEW_SECONDS:
        return _mark_missing(
            payload,
            availability=AvailabilityState.MISSING,
            reason="derived_legs_time_skew",
            detail=(
                f"skew_hours={skew / 3600.0:.1f} > {DERIVED_MAX_LEG_SKEW_SECONDS / 3600.0:.1f}"
            ),
        )

    with localcontext(_work()):
        total_usd = Decimal(0)
        leg_rows: list[dict[str, Any]] = []
        for series in spec.series:
            leg = legs[series]
            scale = USD_SCALE[_canonical_unit(leg.unit)]
            leg_usd = leg.value * scale
            # 符号由公式决定：准备金为正，TGA 与逆回购为负（被抽走的流动性）。
            signed = leg_usd if series == spec.series[0] else -leg_usd
            total_usd += signed
            leg_rows.append(
                {
                    "series": series,
                    "value": leg.value,
                    "source_unit": leg.unit,
                    "usd_scale": scale,
                    "sign": 1 if series == spec.series[0] else -1,
                    "source": leg.source,
                    "event_time": leg.event_time.isoformat(),
                    "available_at": leg.available_at.isoformat(),
                }
            )
        value = total_usd / USD_SCALE[spec.unit]

    # 保守时钟：event_time 取**最早**腿（结论只和最新鲜的输入一样新），
    # available_at 取**最晚**腿（全部腿都发布后才可知）。
    ordered_legs = sorted(legs.values(), key=MacroReading.sort_key)
    oldest = ordered_legs[0]
    source_age = (as_of - oldest.event_time).total_seconds()
    publication_age = (as_of - max(leg.available_at for leg in legs.values())).total_seconds()
    fresh = source_age <= spec.max_age_seconds
    payload.update(
        value=value,
        display_value=_decimal_text(value),
        source_unit=spec.unit,
        unit_conversion=None,
        event_time=oldest.event_time.isoformat(),
        available_at=max(leg.available_at for leg in legs.values()).isoformat(),
        received_at=max(leg.received_at for leg in legs.values()).isoformat(),
        source="|".join(sorted(leg.source for leg in legs.values())),
        sources=sorted(leg.source for leg in legs.values()),
        source_revision=None,
        availability=(AvailabilityState.READY.value if fresh else AvailabilityState.STALE.value),
        freshness="fresh" if fresh else "stale",
        source_age_seconds=source_age,
        publication_age_seconds=publication_age,
        last_known_good=not fresh,
        risk_action="none" if fresh else "tighten_only",
        trigger_eligible=False,
        blocked_reasons=[] if fresh else ["environment_value_stale"],
        derivation={
            "derivation_id": spec.derivation,
            "formula": spec.formula,
            "version": DERIVATION_VERSION,
            "legs": leg_rows,
            "leg_skew_seconds": skew,
            "max_leg_skew_seconds": DERIVED_MAX_LEG_SKEW_SECONDS,
            "event_time_basis": "oldest_leg",
            "available_at_basis": "latest_leg",
        },
    )
    return payload


def _derive_momentum(
    spec: CoreValueSpec,
    accepted: Mapping[str, Sequence[MacroReading]],
    present: Sequence[Mapping[str, Any]],
    *,
    as_of: datetime,
) -> dict[str, Any]:
    """风险资产动量：同源两点收盘，缺历史/跨源/前值非正各自独立原因，不返回 0。"""
    payload = _empty_value(spec)
    series = spec.series[0]
    rows = accepted.get(series, ())
    if not rows:
        return _mark_missing(
            payload,
            availability=AvailabilityState.MISSING,
            reason=_rejected_reason_for(series, present) or "no_reading_for_series",
            detail=f"series={series}",
        )
    if len(rows) < 2:
        return _mark_missing(
            payload,
            availability=AvailabilityState.MISSING,
            reason="insufficient_lookback_history",
            detail=f"series={series}; known_readings={len(rows)}; need>=2",
        )

    latest = rows[-1]
    if not _accepts_unit(spec, latest.unit):
        return _mark_missing(
            payload,
            availability=AvailabilityState.MISSING,
            reason="unit_mismatch",
            detail=f"{series}: source_unit={latest.unit}, expected={list(spec.accepted_units)}",
        )
    threshold = latest.event_time - timedelta(days=MOMENTUM_MIN_LOOKBACK_DAYS)
    prior_candidates = [row for row in rows[:-1] if row.event_time <= threshold]
    if not prior_candidates:
        return _mark_missing(
            payload,
            availability=AvailabilityState.MISSING,
            reason="insufficient_lookback_history",
            detail=(
                f"series={series}; lookback_days={MOMENTUM_MIN_LOOKBACK_DAYS}; "
                f"no reading at or before {threshold.isoformat()}"
            ),
        )
    prior = prior_candidates[-1]
    if prior.source != latest.source:
        return _mark_missing(
            payload,
            availability=AvailabilityState.MISSING,
            reason="mixed_source_series",
            detail=f"series={series}; prior={prior.source}; latest={latest.source}",
        )
    if not _accepts_unit(spec, prior.unit) or not _accepts_unit(spec, latest.unit):
        return _mark_missing(
            payload,
            availability=AvailabilityState.MISSING,
            reason="unit_mismatch",
            detail=f"series={series}; prior_unit={prior.unit}; latest_unit={latest.unit}",
        )
    if _canonical_unit(prior.unit) != _canonical_unit(latest.unit):
        return _mark_missing(
            payload,
            availability=AvailabilityState.MISSING,
            reason="unit_mismatch",
            detail=f"series={series}; prior_unit={prior.unit}; latest_unit={latest.unit}",
        )
    if prior.value <= 0:
        return _mark_missing(
            payload,
            availability=AvailabilityState.MISSING,
            reason="non_positive_base_value",
            detail=f"series={series}; lookback_value={_decimal_text(prior.value)}",
        )

    with localcontext(_work()):
        value = latest.value / prior.value - Decimal(1)

    source_age = (as_of - latest.event_time).total_seconds()
    publication_age = (as_of - latest.available_at).total_seconds()
    fresh = source_age <= spec.max_age_seconds
    payload.update(
        value=value,
        display_value=_decimal_text(value),
        source_unit=latest.unit,
        unit_conversion=None,
        event_time=latest.event_time.isoformat(),
        available_at=max(latest.available_at, prior.available_at).isoformat(),
        received_at=max(latest.received_at, prior.received_at).isoformat(),
        source=latest.source,
        sources=[latest.source],
        source_revision=latest.source_revision,
        availability=(AvailabilityState.READY.value if fresh else AvailabilityState.STALE.value),
        freshness="fresh" if fresh else "stale",
        source_age_seconds=source_age,
        publication_age_seconds=publication_age,
        last_known_good=not fresh,
        risk_action="none" if fresh else "tighten_only",
        trigger_eligible=False,
        blocked_reasons=[] if fresh else ["environment_value_stale"],
        derivation={
            "derivation_id": spec.derivation,
            "formula": spec.formula,
            "version": DERIVATION_VERSION,
            "series": series,
            "lookback_min_days": MOMENTUM_MIN_LOOKBACK_DAYS,
            "latest": {
                "value": latest.value,
                "event_time": latest.event_time.isoformat(),
                "source": latest.source,
            },
            "lookback": {
                "value": prior.value,
                "event_time": prior.event_time.isoformat(),
                "source": prior.source,
            },
        },
    )
    return payload


_DERIVED_BUILDERS = {
    NET_LIQUIDITY_DERIVATION_ID: _derive_net_liquidity,
    RISK_ASSET_MOMENTUM_DERIVATION_ID: _derive_momentum,
}


def _resolve_value(
    spec: CoreValueSpec,
    accepted: Mapping[str, Sequence[MacroReading]],
    present: Sequence[Mapping[str, Any]],
    *,
    as_of: datetime,
) -> dict[str, Any]:
    if spec.role == "derived":
        if spec.integration_status != "integrated":
            return _mark_missing(
                _empty_value(spec),
                availability=AvailabilityState.UNAVAILABLE,
                reason="source_not_integrated",
                detail=spec.integration_note or None,
            )
        builder = _DERIVED_BUILDERS.get(spec.derivation or "")
        if builder is None:
            raise MarketContextError("market_context_derivation_unknown", spec.key)
        return builder(spec, accepted, present, as_of=as_of)
    return _resolve_level(spec, accepted, present, as_of=as_of)


def _build_environment(
    accepted: Mapping[str, Sequence[MacroReading]],
    present: Sequence[Mapping[str, Any]],
    *,
    as_of: datetime,
    include_folded_values: bool,
) -> dict[str, Any]:
    values = {
        spec.key: _resolve_value(spec, accepted, present, as_of=as_of) for spec in CORE_VALUE_SPECS
    }
    groups: list[dict[str, Any]] = []
    for group in ENVIRONMENT_GROUPS:
        specs = [spec for spec in CORE_VALUE_SPECS if spec.group is group]
        core_specs = sorted(
            (spec for spec in specs if spec.is_core), key=lambda item: item.default_rank or 0
        )
        folded_specs = [spec for spec in specs if not spec.is_core]
        core_values = [values[spec.key] for spec in core_specs]
        counts = {state.value: 0 for state in AvailabilityState}
        for item in core_values:
            counts[item["availability"]] = counts.get(item["availability"], 0) + 1
        groups.append(
            {
                "group_id": group.value,
                "label": GROUP_LABELS[group],
                # 组级可用态（2026-11-19）：此前只有 counts，没有单一的 availability，
                # 前端按 ``group.availability`` 读 → 恒为 undefined → 三组全渲染成
                # 「暂无数据」，与块级 availability 不一致。这里显式给出最坏态：
                # 全 ready 才 ready；有 stale 且无缺失为 stale；否则 missing。
                "availability": _group_availability(counts),
                "core_values": core_values,
                "core_value_count": len(core_values),
                "core_value_limit": CORE_VALUES_PER_GROUP,
                "folded_count": len(folded_specs),
                "folded_keys": [spec.key for spec in folded_specs],
                "folded_values": (
                    [values[spec.key] for spec in folded_specs] if include_folded_values else None
                ),
                "expanded": bool(include_folded_values),
                "availability_counts": counts,
                "evidence_preserved_when_folded": True,
                "directional_conclusion": None,
            }
        )
    all_default = [item for group in groups for item in group["core_values"]]
    ready = [item["key"] for item in all_default if item["availability"] == "ready"]
    stale = [item["key"] for item in all_default if item["availability"] == "stale"]
    missing = [
        item["key"] for item in all_default if item["availability"] in {"missing", "unavailable"}
    ]
    if ready and not stale and not missing:
        status = "ok"
    elif ready or stale:
        status = "partial"
    else:
        status = "source_unavailable"
    return {
        "groups": groups,
        "group_order": [group.value for group in ENVIRONMENT_GROUPS],
        "core_value_limit": CORE_VALUES_PER_GROUP,
        "core_value_count": len(all_default),
        "folded_value_count": sum(group["folded_count"] for group in groups),
        "expanded": bool(include_folded_values),
        "status": status,
        "ready_keys": ready,
        "stale_keys": stale,
        "missing_or_unavailable_keys": missing,
        "spec_table": core_value_table(),
        "source_gaps": source_gap_table(),
        "directional_conclusion": None,
        "note": (
            "环境值是背景水平，不构成任何标的的方向结论；缺失不填零，"
            "过期保留 last-known-good 但同时收紧（risk_action=tighten_only）。"
        ),
    }


# ---------------------------------------------------------------------------
# 事件时间线
# ---------------------------------------------------------------------------


def _event_window(horizon: str, as_of: datetime) -> dict[str, Any]:
    rule = HORIZON_WINDOWS[horizon]
    lookback = int(rule["lookback_days"])
    forward = int(rule["forward_days"])
    return {
        "horizon": horizon,
        "lookback_days": lookback,
        "forward_days": forward,
        "basis": rule["basis"],
        "window_start": (as_of - timedelta(days=lookback)).isoformat(),
        "window_end": (as_of + timedelta(days=forward)).isoformat(),
    }


def _relevance_of(
    event: MergedEvent,
    *,
    asset: str,
    impact_identities: Mapping[tuple[str, str], tuple[AssetImpactRule, ...]],
) -> str | None:
    """返回 ``relevance`` 规则名；不相关返回 None（不默认相关）。

    优先级：本资产标的（``asset_subject``）> 显式影响规则（``asset_impact_rule``）>
    市场级背景（``market_background``）。市场级背景只给时间线位置，不给条件解释。
    """
    if normalize_asset(event.subject) == asset:
        return "asset_subject"
    if impact_identities.get((event.event_type, event.identity)):
        return "asset_impact_rule"
    if event.event_type in MARKET_BACKGROUND_EVENT_TYPES and event.subject == "GLOBAL":
        return "market_background"
    return None


def _impact_identities(
    rules: Iterable[AssetImpactRule], *, asset: str
) -> dict[tuple[str, str], tuple[AssetImpactRule, ...]]:
    grouped: dict[tuple[str, str], list[AssetImpactRule]] = {}
    for rule in rules:
        if not rule.applies_to(asset):
            continue
        grouped.setdefault((rule.event_type, rule.identity), []).append(rule)
    return {key: tuple(items) for key, items in grouped.items()}


def _value_state(version: EventVersion | None) -> str:
    if version is None:
        return "no_version"
    if version.has_values:
        return "actual_values"
    return "scheduled_only"


def _timeline_entry(
    event: MergedEvent,
    version: EventVersion,
    *,
    asset: str,
    relevance: str,
    impacts: Sequence[Mapping[str, Any]],
    as_of: datetime,
) -> dict[str, Any]:
    timing = "upcoming" if version.event_time > as_of else "realized"
    value_state = _value_state(version)
    # "该发布了但还没收到发布值"：事件时刻已过，而 as_of 当时只有一个不含数值的版本
    # （只有排期或新闻引用）。此时**不填**任何假数值，只标记待发布。
    pending_release = timing == "realized" and value_state != "actual_values"
    # 展示名：来源目录声明的 title 优先（适配器写入 ``EventRecord.context``），
    # 缺省回退到事件身份键。机器的 event_key/event_uid 仍照常下发供审计与稳定
    # 引用；前台只拿 display_title 作可读标签，不再显示裸键。
    # MergedEvent 本身不带 context（它只保存版本与引用），因此从该版本的
    # evidence 记录里取第一条带 display_title 的声明。
    display_title = ""
    for record in version.evidence:
        candidate = str(record.context.get("display_title", "") or "").strip()
        if candidate:
            display_title = candidate
            break
    if not display_title:
        for record in event.references:
            candidate = str(record.context.get("display_title", "") or "").strip()
            if candidate:
                display_title = candidate
                break
    if not display_title:
        display_title = event.key
    return {
        "event_uid": event.uid,
        "event_key": event.key,
        "display_title": display_title,
        "event_type": event.event_type,
        "publisher": event.publisher,
        "subject": event.subject,
        "reference_period": event.reference_period,
        "identity": event.identity,
        "timing": timing,
        "pending_release": pending_release,
        "event_time": version.event_time.isoformat(),
        "available_at": version.available_at.isoformat(),
        "received_at": version.received_at.isoformat(),
        "version": version.version,
        "content_id": version.content_id,
        "revision_count": event.revision_count,
        "stage_advance_count": event.stage_advance_count,
        "stage": version.stage,
        "session": version.session,
        "values": {name: _decimal_text(value) for name, value in sorted(version.values.items())},
        "unit": version.unit,
        "caliber": version.caliber,
        "value_state": value_state,
        # 2026-11-21（Codex 复核）：来源给了值、但我们不知道它何时可知时的**现期
        # 参考读数**。它与 ``values`` 是不同身份：``values`` 只装"某时点已可知"
        # 的发布值（参与 PIT 回放），``reference`` 只用于当前展示并标明时间待核。
        # 历史回放不消费它，因此不存在"把后来拿到的值倒填到过去决策"。
        "reference_value": version.evidence[0].context.get("reference_value")
        if version.evidence and version.evidence[0].context.get("reference_value")
        else None,
        "reference_unit": version.evidence[0].context.get("reference_unit")
        if version.evidence
        else None,
        "reference_clock": version.evidence[0].context.get("reference_clock")
        if version.evidence
        else None,
        "source_ids": list(version.source_ids),
        "relevance": relevance,
        "impact_channels": [dict(item) for item in impacts],
        "is_asset_specific": relevance == "asset_subject",
        "asset": asset,
        "directional_conclusion": None,
    }


def _timeline_sort_key(entry: Mapping[str, Any], *, as_of: datetime) -> tuple[Any, ...]:
    """确定排序：即将发生 → 已发生有值 → 只有排期/引用；同分按 event_uid。"""
    event_time = datetime.fromisoformat(str(entry["event_time"]))
    if entry["timing"] == "upcoming":
        bucket = 0
        distance = (event_time - as_of).total_seconds()
    elif entry["value_state"] == "actual_values":
        bucket = 1
        distance = (as_of - event_time).total_seconds()
    else:
        bucket = 2
        distance = (as_of - event_time).total_seconds()
    return (bucket, distance, entry["event_uid"])


def _impacts_by_key(book: Any) -> dict[str, list[dict[str, Any]]]:
    """把 ``AssetImpactBook`` 按事件键分组（时间线条目挂载用）。"""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for impact in book.impacts:
        grouped.setdefault(impact.event_key, []).append(
            {
                "channel": impact.channel,
                "direction": impact.direction,
                "condition": impact.condition,
                "reference_period": impact.reference_period,
                "value": _decimal_text(impact.value),
                "version": impact.version,
            }
        )
    return grouped


def _build_timeline(
    events: Sequence[EventRecord],
    *,
    asset: str,
    horizon: str,
    as_of: datetime,
    impact_rules: Sequence[AssetImpactRule],
    include_full_timeline: bool,
) -> tuple[dict[str, Any], Any]:
    """时间线载荷 + 单资产影响书（两者共用同一次 ``merge_events`` / ``asset_impacts``）。

    返回 ``(payload, book)``：``book`` 是 ``events.asset_impacts`` 的原样结果，供
    ``asset_conditionals`` 使用；**不**再合并一次事件，避免同一输入两套回放。
    """
    window = _event_window(horizon, as_of)
    window_start = datetime.fromisoformat(window["window_start"])
    window_end = datetime.fromisoformat(window["window_end"])
    merged = merge_events(events)
    identities = _impact_identities(impact_rules, asset=asset)

    window_entries: list[tuple[MergedEvent, EventVersion]] = []
    for event in merged.events:
        version = event.version_at(as_of)
        if version is None:
            continue
        if not (window_start <= version.event_time <= window_end):
            continue
        window_entries.append((event, version))

    entries: list[dict[str, Any]] = []
    relevant_events: list[MergedEvent] = []
    for event, version in window_entries:
        relevance = _relevance_of(event, asset=asset, impact_identities=identities)
        if relevance is None:
            continue
        relevant_events.append(event)
        entries.append(
            _timeline_entry(
                event,
                version,
                asset=asset,
                relevance=relevance,
                impacts=(),
                as_of=as_of,
            )
        )
    # 影响书只覆盖**本资产相关**的事件：``unmapped_event_keys`` 因此是"相关但没登记
    # 规则"的真实缺口，而不是把别的资产/无关事件也算成未映射。
    book = asset_impacts(asset, relevant_events, impact_rules, as_of=as_of)
    impacts_by_key = _impacts_by_key(book)
    for entry in entries:
        entry["impact_channels"] = [
            dict(item) for item in impacts_by_key.get(entry["event_key"], ())
        ]
    entries.sort(key=lambda entry: _timeline_sort_key(entry, as_of=as_of))
    summary = entries[:EVENT_SUMMARY_LIMIT]

    payload: dict[str, Any] = {
        "summary_events": summary,
        "summary_limit": EVENT_SUMMARY_LIMIT,
        "summary_count": len(summary),
        "total_relevant_events": len(entries),
        "total_window_events": len(window_entries),
        "excluded_not_relevant_count": len(window_entries) - len(entries),
        "all_events": entries if include_full_timeline else None,
        "expanded": bool(include_full_timeline),
        "window": window,
        "relevance_rules": event_relevance_rules(),
        "asset": asset,
        "directional_conclusion": None,
        "note": (
            "时间线只列事件身份、发布/预定时刻与逐资产条件解释；"
            "排期类事件允许 available_at 早于 event_time，发布值不泄漏到公布前。"
        ),
    }
    return payload, book


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------


def build_market_context(
    readings: Sequence[MacroReading] = (),
    events: Sequence[EventRecord] = (),
    *,
    asset: str,
    horizon: str,
    as_of: datetime,
    instrument_id: str | None = None,
    impact_rules: Sequence[AssetImpactRule] = (),
    include_folded_values: bool = False,
    include_full_timeline: bool = False,
) -> dict[str, Any]:
    """构建三组环境摘要 + 事件时间线（P06.2 / A10）。纯函数：无 IO、无执行时刻。

    - ``readings``：调用方已取到的宏观观测（自带三元时钟与来源）；
    - ``events``：日历 / 新闻 / 发布值 / 解锁 / 财报记录，交给 ``events.merge_events``
      合并后按 ``version_at(as_of)`` 回放；
    - ``asset`` / ``horizon``：决定资产相关性过滤与事件时间窗；
    - ``impact_rules``：逐资产条件解释的**唯一**来源（没有规则即无结论）；
    - ``include_folded_values``：展开每组折叠项（原值+来源完整，不是"删证据"）；
    - ``include_full_timeline``：返回窗口内全部相关事件（摘要恒为 ≤3 条）。

    同一输入（含顺序无关）产生同一 ``context_digest``，可用于回放比对。
    """
    if horizon not in HORIZON_WINDOWS:
        raise MarketContextError(
            "market_context_horizon_unknown",
            f"horizon={horizon!r}, allowed={sorted(HORIZON_WINDOWS)}",
        )
    resolved_asset = normalize_asset(asset)
    at = _as_utc("as_of", as_of)
    for reading in readings:
        if not isinstance(reading, MacroReading):
            raise TypeError(
                f"readings must be MacroReading instances, got {type(reading).__name__}"
            )
    for rule in impact_rules:
        if not isinstance(rule, AssetImpactRule):
            raise TypeError(
                f"impact_rules must be AssetImpactRule instances, got {type(rule).__name__}"
            )

    accepted, rejected, present = _prepare_readings(readings, as_of=at)
    environment = _build_environment(
        accepted,
        present,
        as_of=at,
        include_folded_values=include_folded_values,
    )
    timeline, book = _build_timeline(
        events,
        asset=resolved_asset,
        horizon=horizon,
        as_of=at,
        impact_rules=impact_rules,
        include_full_timeline=include_full_timeline,
    )

    warnings: list[str] = []
    if environment["missing_or_unavailable_keys"]:
        warnings.append("部分核心环境值缺失或来源未接入：按缺失显示，不用 0 或旧值冒称当前。")
    if environment["stale_keys"]:
        warnings.append("存在过期环境值：保留 last-known-good，风险只收紧不放宽。")
    if environment["source_gaps"]:
        warnings.append("存在未接入来源的环境值（见 source_gaps），不冒充已接入。")
    pending = [entry for entry in timeline["summary_events"] if entry.get("pending_release")]
    if pending:
        warnings.append("有事件已到预定发布时刻但尚未收到发布值：不填假数值。")
    if timeline["excluded_not_relevant_count"]:
        warnings.append("窗口内存在与本资产无关的事件：不进工作区摘要（跨资产结论 0 泄漏）。")

    payload: dict[str, Any] = {
        "context_version": MARKET_CONTEXT_VERSION,
        "derivation_version": DERIVATION_VERSION,
        "event_schema_version": EVENT_SCHEMA_VERSION,
        "asset": resolved_asset,
        "instrument_id": instrument_id,
        "horizon": horizon,
        "horizon_rules": dict(HORIZON_WINDOWS[horizon]),
        "as_of": at.isoformat(),
        "environment": environment,
        "event_timeline": timeline,
        "asset_conditionals": {
            "asset": resolved_asset,
            "impacts": [
                {
                    "channel": impact.channel,
                    "direction": impact.direction,
                    "condition": impact.condition,
                    "event_key": impact.event_key,
                    "reference_period": impact.reference_period,
                    "event_time": impact.event_time.isoformat(),
                    "available_at": impact.available_at.isoformat(),
                    "version": impact.version,
                    "value": _decimal_text(impact.value),
                }
                for impact in book.impacts
            ],
            "channel_count": len(book.channels()),
            "unmapped_event_keys": list(book.unmapped_event_keys),
            "aggregate_score": None,
            "formula_version": book.formula_version,
            "note": (
                "逐资产、逐通道的条件解释；没有跨资产总分，"
                "未登记规则的事件只进 unmapped_event_keys，不继承别的资产结论。"
            ),
        },
        "clocks": {
            "as_of": at.isoformat(),
            "environment_values_carry": ["event_time", "available_at", "received_at"],
            "timeline_carries": ["event_time", "available_at", "received_at", "version"],
            "future_versions_excluded": True,
            "piv_basis": "received",
        },
        "coverage": {
            "status": environment["status"],
            "ready_keys": environment["ready_keys"],
            "stale_keys": environment["stale_keys"],
            "missing_or_unavailable_keys": environment["missing_or_unavailable_keys"],
            "source_gaps": environment["source_gaps"],
            "relevant_event_count": timeline["total_relevant_events"],
            "window_event_count": timeline["total_window_events"],
            "rejected_readings": sorted(
                rejected,
                key=lambda row: (row["series"], row["event_time"], row["reason"]),
            ),
        },
        "directional_conclusion": None,
        "trade_permission": None,
        "non_claims": list(NON_CLAIMS),
        "warnings": warnings,
        "inputs": {
            "reading_count": len(readings),
            "accepted_reading_count": sum(len(rows) for rows in accepted.values()),
            "rejected_reading_count": len(rejected),
            "series_present": sorted({row["series"] for row in present}),
            "event_record_count": len(events),
            "impact_rule_count": len(impact_rules),
            "include_folded_values": bool(include_folded_values),
            "include_full_timeline": bool(include_full_timeline),
            "instrument_id": instrument_id,
        },
    }
    payload["context_digest"] = _digest(payload)
    return payload
