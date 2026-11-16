"""交易工作区资金与参与度上下文（W3-C / P07.1：A06 参与度 + A07 OI/费率/基差）。

依据 docs/trading-workspace-algorithm-spec-20261111.md §9（A06）与 §10（A07），
验收矩阵 docs/trading-workspace-acceptance-matrix-20261111.md 的 G-A06 / G-A07。

本模块是**纯计算**：不读库、不写库、不取数、不调用网络、不生成方向票、不产生
任何交易许可。输入是已发布的 taker 窗口 / 数量 OI / 费率 / 基差报价，输出是带
单位、聚合规则与缺口处理口径的**描述性派生值**。上游复用（只读）：

- ``research_participation_parser.response_buckets`` 产出的 ``TakerBucket`` /
  ``QuantityOIBucket`` 可直接传入本模块（鸭子类型，见 ``_coerce_window``）；
- ``research_participation.cvd_trace`` 已确立"缺窗重开分段"的存储模型，本模块
  在其语义上补齐**同窗横截面**（现货 vs 永续、流量 vs 存量、费率 vs 基差）；
- ``microstructure.aggregate_cvd_delta`` 用于"逐笔成交 → 单窗 delta"的路径；
- ``microstructure.summarize_open_interest`` 用于数量的 USD 估值（不改变原生数量）。

一、派生口径表（``DERIVED_METRICS``，运行时由 ``derived_metadata()`` 输出）
------------------------------------------------------------------------
| 指标 | 单位 | 聚合规则 | 缺口处理 |
|---|---|---|---|
| ``taker_delta`` | provider USD 名义额 | 每窗 ``buy - sell`` 精确相减 | 缺窗不补零 |
| ``spot_cvd`` | provider USD 名义额 | 同一 segment 内**累加** | 缺窗重开段，段值不可比 |
| ``perpetual_cvd`` | provider USD 名义额 | 同上，**独立存储** | 同上 |
| ``daily_flow_delta`` | provider USD 名义额 | 6 个完整连续 4h delta 求和 | 缺窗/跨段即不聚合 |
| ``open_interest_quantity`` | 标的币数量（存量） | **边界**：首 open/末 close | 缺窗不求和 |
| ``open_interest_usd`` | USD 估值（派生） | 数量 × 标记价 × 乘数 | 缺参考价 → 不估值 |
| ``funding_rate`` | 无量纲比例（原生值另存） | 百分比 ÷ 100 转比例 | 不聚合、不跨期外推 |
| ``basis_ratio`` | 无量纲 | ``(futures - spot) / spot`` | 缺现货参考 → 不可算 |
| ``annualized_basis`` | 无量纲（线性年化） | ``basis × 365d / 剩余期限`` | 永续/缺期限不年化 |
| ``crowding_percentile`` | 无量纲 [0,1] | 仅用**此前**样本经验分布 | 样本不足 → 不给分位 |

二、A06 现货与合约成交参与度
----------------------------
1. 每窗 ``delta = taker_buy - taker_sell``（同币种同来源，精确 Decimal 相减）。
2. 连续同源窗口内**累加**得到 CVD；一旦缺窗必须重开 ``segment_id``，且
   ``compare_cvd`` 拒绝对跨段两个点做差——跨段数值不可直接比较（不同起点）。
3. 现货 CVD 与永续 CVD 是**两个对象**，携带各自 ``product`` / ``unit``；
   ``FlowQuantity`` 加法在 (asset, product, unit) 任一不同时直接抛错，
   USD 名义额与币数量**不可能被加到一起**。
4. 日线聚合只接受"当日 6 个完整连续 4h 窗口且同段"的 delta；OI 走边界状态；
   费率不参与该聚合（见 ``FLOW_AGGREGATION_RULES``）。
5. 价格上涨 + 现货主动买入增强 → 只"支持现货参与解释"；合约参与与 OI 变化
   作为并列独立事实（``SwapParticipation`` / ``open_interest_change``）。
6. 主动卖出而支撑未破 → 只提示"**可能**有被动承接"；``ParticipationReading``
   的三个布尔位 ``identifies_large_fund`` / ``confirms_accumulation`` /
   ``asserts_certain_capital_flow`` 恒为 False，且语句文本过
   ``IDENTITY_TERMS`` 运行时门禁。

三、A07 OI、资金费率与基差
--------------------------
1. OI 是存量：数量 OI 与 USD 估值 OI 分开；``decompose_usd_open_interest_change``
   把 USD 变化精确拆成"数量效应 + 价格效应"，因此"只看到价格和 USD OI"不能
   反推新增合约；``attribute_usd_open_interest_change`` 是显式拒绝入口。
2. 费率保留原生数值 + 原生单位（ratio / percent）+ 结算周期 + 标签
   （settled / predicted / sampled / unknown）。``funding_rate_fraction`` 做
   唯一允许的单位换算；``funding_from_candle_row`` 显式拒绝把历史 OHLC 当已
   支付资金费。
3. 不同周期费率只有**存在合约结算周期定义**且为**已结算**时才线性归一到目标
   周期；采样/预测费率永不缩放，不可比来源并列展示。
4. 基差要求同标的、同观测时刻、显式现货参考；年化还需要期限。永续溢价
   （``PERPETUAL``）返回 ``perpetual_premium_not_dated``，绝不冒充定期合约年化。
5. 拥挤度用此前样本的滚动经验分位（``rolling_percentile``）；样本不足返回
   None，不套固定阈值、不外推到其他币。``apply_crowding_constraint`` 只能
   收紧 ``risk_scale``（<=1），方向恒等于结构方向，``flips_direction`` 恒 False。

四、身份与单位门禁（任何一条被触发即抛 ``FlowContextError``）
----------------------------------------------------------
- 金额/数量/价格/费率一律 ``Decimal``；``float`` / ``int`` / ``str`` 拒绝
  （``flow_decimal_required``），NaN/Inf 拒绝（``flow_decimal_not_finite``）。
- 时间一律 UTC epoch 毫秒 ``int``；窗口必须对齐 4h 栅格。
- 现货产物与永续产物不得混入同一 ``TakerCVD``（``flow_product_scope_invalid``）；
  同一输入声明了两个 ``source_key`` 时报 ``flow_source_mixed``。
- 数量 OI 的 OHLC 必须自洽（high >= max(open, close, low) 等），坏值不静默归零。

五、本模块不做的事
------------------
不计算资金流指标（MFI/CMF）、不做多空比、不做持仓成本、不判断吸筹/派发归属、
不生成方向票、不写预算或数量、不发布快照、不做 UI 文案渲染。A08 链上成本、
A09 期权背景、A11 机会状态机均不在本模块职责内。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from enum import Enum
from hashlib import sha256
from typing import Any, Literal

from app.services.microstructure import aggregate_cvd_delta, summarize_open_interest

__all__ = [
    "DAILY_AGGREGATE_STATUS",
    "DERIVED_METRICS",
    "FLOW_AGGREGATION_RULES",
    "FLOW_CONTEXT_VERSION",
    "IDENTITY_TERMS",
    "WINDOW_MS_4H",
    "WORKING_PRECISION",
    "BasisProduct",
    "BasisReading",
    "BasisStatus",
    "CVDPoint",
    "CVDSegment",
    "CrowdingAssessment",
    "CrowdingConstraint",
    "CrowdingStatus",
    "DailyFlowAggregate",
    "DerivedMetric",
    "FlowContext",
    "FlowContextError",
    "FlowProduct",
    "FlowQuantity",
    "FlowSide",
    "FlowStrength",
    "FlowUnit",
    "FlowWindow",
    "FundingLabel",
    "FundingNormalization",
    "FundingNormalizationStatus",
    "FundingObservation",
    "FundingRateUnit",
    "FundingSummary",
    "OICandle",
    "OpenInterestBoundary",
    "ParticipationClaim",
    "ParticipationReading",
    "RestartReason",
    "SupportState",
    "SwapParticipation",
    "TakerCVD",
    "add_flow_quantities",
    "apply_crowding_constraint",
    "assess_crowding",
    "attribute_usd_open_interest_change",
    "classify_flow_side",
    "compute_basis",
    "daily_flow_aggregate",
    "daily_open_interest_boundary",
    "decompose_usd_open_interest_change",
    "derived_metadata",
    "flow_strength_change",
    "funding_from_candle_row",
    "funding_rate_fraction",
    "funding_summary",
    "normalize_funding",
    "participation_reading",
    "rolling_percentile",
    "taker_cvd",
    "usd_open_interest",
    "window_delta",
    "window_from_trades",
]

# ---------------------------------------------------------------------------
# 版本、精度与聚合规则表
# ---------------------------------------------------------------------------

#: 口径版本：改变"哪个派生值用哪种单位/聚合/缺口规则"必须发新版本号。
FLOW_CONTEXT_VERSION = "trading-workspace-flow-context-v1"

#: 与 features.py / setups.py / structure_bridge.py 同口径：50 位有效数字 + HALF_EVEN。
WORKING_PRECISION = 50

#: 4h 窗口与自然日栅格（UTC，无夏令时）。
WINDOW_MS_4H = 14_400_000
DAY_MS = 86_400_000
#: 线性年化使用的年长度（365 天），不是交易日历。
YEAR_MS = 365 * DAY_MS

ZERO = Decimal(0)
ONE = Decimal(1)
HUNDRED = Decimal(100)

#: 语句文本运行时门禁：派生解释不得出现交易者身份名词（G-A06「不输出机构身份事实」）。
IDENTITY_TERMS: tuple[str, ...] = ("大资金", "机构", "主力", "庄家", "聪明钱")

#: A06/A07 三类量的聚合规则：**流量求和、存量取边界、费率不聚合**。
FLOW_AGGREGATION_RULES: dict[str, str] = {
    "taker_delta": "sum_of_window_buy_minus_sell",
    "cvd": "cumulative_sum_within_segment_only",
    "daily_flow": "sum_of_complete_contiguous_same_segment_windows",
    "open_interest": "boundary_state_last_close_minus_first_open_no_sum",
    "funding_rate": "never_aggregated_across_intervals_or_labels",
    "basis": "point_in_time_requires_same_asset_time_and_spot_reference",
}

DAILY_AGGREGATE_STATUS = (
    "complete",
    "incomplete_coverage",
    "cross_segment_boundary",
    "empty",
)


class FlowContextError(ValueError):
    """契约违反（身份/单位/精度/时间栅格）；数据不足走状态字段而不是异常。"""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


# ---------------------------------------------------------------------------
# 枚举：产品 / 单位 / 方向 / 状态
# ---------------------------------------------------------------------------


class FlowProduct(str, Enum):
    """交易产品身份：现货与永续是**两个**参与度市场，不共享 CVD。"""

    SPOT = "SPOT"
    PERPETUAL = "PERPETUAL"


class FlowUnit(str, Enum):
    """参与度数量单位；三者互不可加（USD 名义额 / 现货币数量 / 合约张数）。"""

    USD_NOTIONAL = "provider_usd_notional"
    BASE_QUANTITY = "base_quantity"
    CONTRACT_COUNT = "contract_count"


class FlowSide(str, Enum):
    NET_TAKER_BUY = "net_taker_buy"
    NET_TAKER_SELL = "net_taker_sell"
    BALANCED = "balanced"


class FlowStrength(str, Enum):
    """同侧强度变化：只在同号且两边都有值时可说"增强/减弱"。"""

    STRENGTHENING = "strengthening"
    WEAKENING = "weakening"
    FLAT = "flat"
    SIDE_FLIP = "side_flip"
    UNKNOWN = "unknown"


class SupportState(str, Enum):
    INTACT = "intact"
    BROKEN = "broken"
    UNKNOWN = "unknown"


class RestartReason(str, Enum):
    CAPTURE_START = "capture_start"
    COVERAGE_GAP = "coverage_gap"


class FundingRateUnit(str, Enum):
    """原生费率单位；percent 表示"每百"，ratio 表示已经是小数比例。"""

    RATIO = "ratio"
    PERCENT = "percent"


class FundingLabel(str, Enum):
    SETTLED = "settled"
    PREDICTED = "predicted"
    SAMPLED = "sampled"
    UNKNOWN = "unknown"


class FundingNormalizationStatus(str, Enum):
    NATIVE = "native"
    SCALED = "scaled"
    NOT_COMPARABLE = "not_comparable"


class BasisProduct(str, Enum):
    PERPETUAL = "PERPETUAL"
    DATED = "DATED"


class BasisStatus(str, Enum):
    READY = "ready"
    UNDEFINED_REFERENCE = "undefined_reference"
    TIME_MISMATCH = "time_mismatch"
    MISSING_TERM = "missing_term"
    PERPETUAL_PREMIUM_NOT_DATED = "perpetual_premium_not_dated"
    EXPIRED_CONTRACT = "expired_contract"


class CrowdingStatus(str, Enum):
    READY = "ready"
    INSUFFICIENT_SAMPLE = "insufficient_sample"
    NO_EVIDENCE = "no_evidence_does_not_tighten"


class ParticipationClaim(str, Enum):
    """允许输出的参与度解释码；每一条都是描述性事实，不是资金流向断言。"""

    SPOT_ACTIVE_BUYING_STRENGTHENING_PRICE_UP = "spot_active_buying_strengthening_price_up"
    SPOT_ACTIVE_BUYING_PRICE_UP = "spot_active_buying_price_up"
    SPOT_ACTIVE_BUYING_PRICE_DOWN_MULTI_READING = "spot_active_buying_price_down_multi_reading"
    SPOT_ACTIVE_BUYING_PRICE_UNKNOWN = "spot_active_buying_price_unknown"
    SPOT_ACTIVE_SELLING_SUPPORT_INTACT_POSSIBLE_ABSORPTION = (
        "spot_active_selling_support_intact_possible_passive_absorption"
    )
    SPOT_ACTIVE_SELLING_PRICE_UP_POSSIBLE_ABSORPTION = (
        "spot_active_selling_price_up_possible_passive_absorption"
    )
    SPOT_ACTIVE_SELLING_PRICE_DOWN_SUPPORT_BROKEN = "spot_active_selling_price_down_support_broken"
    SPOT_ACTIVE_SELLING_SUPPORT_UNKNOWN_MULTI_READING = (
        "spot_active_selling_support_unknown_multi_reading"
    )
    SPOT_BALANCED_NO_ACTIVE_SIDE = "spot_balanced_no_active_side"


CLAIM_TEXT: dict[ParticipationClaim, str] = {
    ParticipationClaim.SPOT_ACTIVE_BUYING_STRENGTHENING_PRICE_UP: (
        "现货主动买入较上一窗口增强，且同窗价格上涨：支持现货参与度解释。"
    ),
    ParticipationClaim.SPOT_ACTIVE_BUYING_PRICE_UP: (
        "现货主动买入与同窗价格上涨并存：仅支持现货参与度解释，强度变化未确认。"
    ),
    ParticipationClaim.SPOT_ACTIVE_BUYING_PRICE_DOWN_MULTI_READING: (
        "现货主动买入而价格下跌：主动买与价格方向不一致，存在多种解释，不能定为资金流向。"
    ),
    ParticipationClaim.SPOT_ACTIVE_BUYING_PRICE_UNKNOWN: (
        "现货主动买入已观察到，但同窗价格变化未知：不解释为资金流向。"
    ),
    ParticipationClaim.SPOT_ACTIVE_SELLING_SUPPORT_INTACT_POSSIBLE_ABSORPTION: (
        "现货主动卖出而支撑未破：可能存在被动承接，但承接方身份、意图与结果均不可判定。"
    ),
    ParticipationClaim.SPOT_ACTIVE_SELLING_PRICE_UP_POSSIBLE_ABSORPTION: (
        "现货主动卖出而同窗价格上涨：可能存在被动承接，但属多解情形，不能定为派发或吸筹。"
    ),
    ParticipationClaim.SPOT_ACTIVE_SELLING_PRICE_DOWN_SUPPORT_BROKEN: (
        "现货主动卖出且支撑已破：描述参与度与结构同时转弱，不推断交易者身份。"
    ),
    ParticipationClaim.SPOT_ACTIVE_SELLING_SUPPORT_UNKNOWN_MULTI_READING: (
        "现货主动卖出，价格未涨且支撑状态未知：只描述主动卖出事实，不推断承接或派发。"
    ),
    ParticipationClaim.SPOT_BALANCED_NO_ACTIVE_SIDE: (
        "本窗主动买卖基本均衡：没有可解释的主动方向。"
    ),
}

#: 每条参与度结论都显式放弃的断言（测试逐条核验为 False）。
NON_CLAIMS: tuple[str, ...] = (
    "trader_identity",
    "large_fund_presence",
    "accumulation_or_distribution_confirmation",
    "new_long_or_short_attribution",
    "certain_capital_flow_direction",
)


@dataclass(frozen=True, slots=True)
class DerivedMetric:
    """派生口径登记行（指标 / 单位 / 聚合 / 缺口 / 作用域）。"""

    metric: str
    unit: str
    aggregation: str
    gap_policy: str
    product_scope: str
    stock_or_flow: Literal["flow", "stock", "rate", "ratio"]


DERIVED_METRICS: tuple[DerivedMetric, ...] = (
    DerivedMetric(
        "taker_delta",
        FlowUnit.USD_NOTIONAL.value,
        "window_buy_minus_sell_exact_decimal",
        "missing_window_not_zero_filled",
        "SPOT|PERPETUAL",
        "flow",
    ),
    DerivedMetric(
        "spot_cvd",
        FlowUnit.USD_NOTIONAL.value,
        "cumulative_sum_within_segment",
        "gap_restarts_segment_and_segment_id_kept",
        "SPOT",
        "flow",
    ),
    DerivedMetric(
        "perpetual_cvd",
        FlowUnit.USD_NOTIONAL.value,
        "cumulative_sum_within_segment",
        "gap_restarts_segment_and_segment_id_kept",
        "PERPETUAL",
        "flow",
    ),
    DerivedMetric(
        "daily_flow_delta",
        FlowUnit.USD_NOTIONAL.value,
        "sum_of_six_complete_contiguous_4h_windows",
        "any_missing_or_cross_segment_whole_day_not_aggregated",
        "SPOT|PERPETUAL",
        "flow",
    ),
    DerivedMetric(
        "open_interest_quantity",
        FlowUnit.BASE_QUANTITY.value,
        "boundary_state_first_open_last_close_change_is_difference",
        "no_sum_no_interpolation_no_zero_fill",
        "PERPETUAL",
        "stock",
    ),
    DerivedMetric(
        "open_interest_usd",
        FlowUnit.USD_NOTIONAL.value,
        "quantity_times_mark_price_times_contract_multiplier",
        "undefined_without_reference_price",
        "PERPETUAL",
        "stock",
    ),
    DerivedMetric(
        "funding_rate",
        "dimensionless_fraction_with_native_unit_retained",
        "never_aggregated_across_intervals_or_labels",
        "predicted_or_sampled_never_counted_as_paid",
        "PERPETUAL|DATED",
        "rate",
    ),
    DerivedMetric(
        "basis_ratio",
        "dimensionless",
        "(futures_price_minus_spot_price)_divided_by_spot_price",
        "requires_same_asset_same_time_explicit_spot_reference",
        "PERPETUAL|DATED",
        "ratio",
    ),
    DerivedMetric(
        "annualized_basis",
        "dimensionless_linear_annualization",
        "basis_times_365_days_divided_by_time_to_expiry",
        "perpetual_or_missing_expiry_not_annualized",
        "DATED",
        "ratio",
    ),
    DerivedMetric(
        "crowding_percentile",
        "dimensionless_unit_interval",
        "empirical_cdf_of_strictly_prior_samples",
        "insufficient_sample_returns_undefined_not_fixed_threshold",
        "PERPETUAL",
        "ratio",
    ),
)


def derived_metadata() -> dict[str, Any]:
    """口径表 + 版本：任何下游发布 PnL/合成结论前必须带上这个 metadata。"""
    return {
        "version": FLOW_CONTEXT_VERSION,
        "precision": str(WORKING_PRECISION),
        "rounding": "ROUND_HALF_EVEN",
        "aggregation_rules": dict(FLOW_AGGREGATION_RULES),
        "metrics": [
            {
                "metric": item.metric,
                "unit": item.unit,
                "aggregation": item.aggregation,
                "gap_policy": item.gap_policy,
                "product_scope": item.product_scope,
                "kind": item.stock_or_flow,
            }
            for item in DERIVED_METRICS
        ],
        "non_claims": list(NON_CLAIMS),
    }


# ---------------------------------------------------------------------------
# 精确数值工具（禁 float、禁隐式上下文）
# ---------------------------------------------------------------------------


def _decimal(name: str, value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, Decimal):
        raise FlowContextError(
            "flow_decimal_required", f"{name} must be Decimal, got {type(value).__name__}"
        )
    if not value.is_finite():
        raise FlowContextError("flow_decimal_not_finite", f"{name}={value!r}")
    return value


def _non_negative_decimal(name: str, value: Any) -> Decimal:
    result = _decimal(name, value)
    if result < ZERO:
        raise FlowContextError("flow_decimal_negative", f"{name}={value}")
    return result


def _epoch_ms(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise FlowContextError(
            "flow_epoch_ms_required", f"{name} must be int epoch ms, got {type(value).__name__}"
        )
    if value < 0:
        raise FlowContextError("flow_epoch_ms_negative", f"{name}={value}")
    return value


def _positive_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise FlowContextError(
            "flow_int_required", f"{name} must be int, got {type(value).__name__}"
        )
    if value < 1:
        raise FlowContextError("flow_int_invalid", f"{name}={value}")
    return value


def _working() -> Context:
    """固定工作精度上下文对象（不读取调用方的全局 decimal context）。"""
    return Context(prec=WORKING_PRECISION, rounding=ROUND_HALF_EVEN)


def _divide(numerator: Decimal, denominator: Decimal) -> Decimal:
    with localcontext(_working()):
        return numerator / denominator


def _digest(payload: object) -> str:
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def _decimal_text(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _field(raw: Any, *names: str) -> Any:
    for name in names:
        if isinstance(raw, Mapping):
            if name in raw:
                return raw[name]
        elif hasattr(raw, name):
            return getattr(raw, name)
    raise FlowContextError("flow_window_field_missing", "/".join(names))


def _optional_field(raw: Any, *names: str) -> Any:
    for name in names:
        if isinstance(raw, Mapping):
            if name in raw:
                return raw[name]
        elif hasattr(raw, name):
            return getattr(raw, name)
    return None


def _reject_identity_language(text: str) -> str:
    for term in IDENTITY_TERMS:
        if term in text:
            raise FlowContextError("flow_identity_language_rejected", f"{term} in {text!r}")
    return text


# ---------------------------------------------------------------------------
# A06 · 单窗 delta 与逐笔成交 → 窗口
# ---------------------------------------------------------------------------


def window_delta(buy: Any, sell: Any) -> Decimal:
    """``delta = taker_buy - taker_sell``（同一单位内精确相减，不取绝对值）。

    负值就是净主动卖出；零值就是均衡；两者都不填零、不折叠成"无数据"。
    """
    return _non_negative_decimal("taker_buy", buy) - _non_negative_decimal("taker_sell", sell)


@dataclass(frozen=True, slots=True)
class FlowWindow:
    """一个已关闭 taker 窗口（现货或永续，单位由调用方在同一输入内固定）。

    ``row_digest`` 保留上游逐窗哈希，使 segment 身份与"原始行被改写"绑定；
    ``source_key`` 用于拒绝同一输入混入两个来源（``flow_source_mixed``）。
    """

    open_ms: int
    buy: Decimal
    sell: Decimal
    row_digest: str | None = None
    source_key: str | None = None
    trade_count: int | None = None

    def __post_init__(self) -> None:
        _epoch_ms("open_ms", self.open_ms)
        buy = _non_negative_decimal("buy", self.buy)
        sell = _non_negative_decimal("sell", self.sell)
        object.__setattr__(self, "buy", buy)
        object.__setattr__(self, "sell", sell)
        if self.trade_count is not None and (
            isinstance(self.trade_count, bool)
            or not isinstance(self.trade_count, int)
            or self.trade_count < 0
        ):
            raise FlowContextError("flow_trade_count_invalid", str(self.trade_count))
        if self.row_digest is not None and not isinstance(self.row_digest, str):
            raise FlowContextError("flow_row_digest_invalid", type(self.row_digest).__name__)
        if self.source_key is not None and not isinstance(self.source_key, str):
            raise FlowContextError("flow_source_key_invalid", type(self.source_key).__name__)

    @property
    def delta(self) -> Decimal:
        return self.buy - self.sell


def _coerce_window(raw: Any) -> FlowWindow:
    """接受本模块 ``FlowWindow`` 或 ``TakerBucket`` 等属性/映射对象。

    字段别名：``buy`` ← ``buy_usd``；``sell`` ← ``sell_usd``；``row_digest`` ←
    ``row_sha256``。这是与 ``research_participation_parser`` 的只读对接点。
    """
    if isinstance(raw, FlowWindow):
        return raw
    return FlowWindow(
        open_ms=_field(raw, "open_ms"),
        buy=_field(raw, "buy", "buy_usd"),
        sell=_field(raw, "sell", "sell_usd"),
        row_digest=_optional_field(raw, "row_digest", "row_sha256"),
        source_key=_optional_field(raw, "source_key"),
        trade_count=_optional_field(raw, "trade_count"),
    )


def window_from_trades(
    open_ms: Any,
    trades: Sequence[Any],
    *,
    asset: str,
    product: FlowProduct,
    unit: FlowUnit,
) -> tuple[FlowWindow, FlowQuantity]:
    """逐笔成交 → 单窗 ``FlowWindow`` + 带身份的单窗净额。

    复用 ``microstructure.aggregate_cvd_delta``：side/size 归类与买卖累加口径
    完全沿用既有实现，不在此重写第二套。返回的 ``FlowQuantity`` 携带
    (asset, product, unit) 身份，跨产品相加会在 ``add_flow_quantities`` 抛错。
    """
    summary = aggregate_cvd_delta(trades)
    window = FlowWindow(
        open_ms=_epoch_ms("open_ms", open_ms),
        buy=summary.buy_volume,
        sell=summary.sell_volume,
        trade_count=summary.trade_count,
    )
    return window, FlowQuantity(asset=asset, product=product, unit=unit, value=summary.delta)


@dataclass(frozen=True, slots=True)
class FlowQuantity:
    """带 (asset, product, unit) 身份的净额；身份不同即不可相加。"""

    asset: str
    product: FlowProduct
    unit: FlowUnit
    value: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.asset, str) or not self.asset:
            raise FlowContextError("flow_asset_invalid", repr(self.asset))
        if not isinstance(self.product, FlowProduct):
            raise FlowContextError("flow_product_scope_invalid", repr(self.product))
        if not isinstance(self.unit, FlowUnit):
            raise FlowContextError("flow_unit_invalid", repr(self.unit))
        object.__setattr__(self, "value", _decimal("value", self.value))

    @property
    def scope(self) -> tuple[str, str, str]:
        return (self.asset, self.product.value, self.unit.value)


def add_flow_quantities(left: FlowQuantity, right: FlowQuantity) -> FlowQuantity:
    """同 (asset, product, unit) 才能相加；USD 名义额与币数量**不可能**被加总。"""
    if left.scope != right.scope:
        raise FlowContextError("flow_quantity_scope_mismatch", f"{left.scope} + {right.scope}")
    return FlowQuantity(
        asset=left.asset, product=left.product, unit=left.unit, value=left.value + right.value
    )


# ---------------------------------------------------------------------------
# A06 · CVD 分段（缺窗必须重开 segment）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CVDPoint:
    """一个已关闭窗口的 delta 与**段内**累计值（段外累计不存在）。"""

    open_ms: int
    close_ms: int
    delta: Decimal
    segment_cvd: Decimal
    segment_id: str
    segment_index: int
    segment_bucket_index: int
    row_digest: str | None = None

    @property
    def is_origin(self) -> bool:
        return self.segment_bucket_index == 0


@dataclass(frozen=True, slots=True)
class CVDSegment:
    """连续同源窗口段；``origin_open_ms`` 是段内累计的唯一起点。"""

    segment_id: str
    origin_open_ms: int
    last_close_ms: int
    bucket_count: int
    delta: Decimal
    restart_reason: RestartReason

    @property
    def span_ms(self) -> int:
        return self.last_close_ms - self.origin_open_ms


@dataclass(frozen=True, slots=True)
class TakerCVD:
    """**单一**产品（现货或永续）的 CVD 序列；不提供任何跨产品合并字段。"""

    asset: str
    product: FlowProduct
    unit: FlowUnit
    window_ms: int
    source_key: str
    points: tuple[CVDPoint, ...]
    segments: tuple[CVDSegment, ...]
    gap_count: int
    input_digest: str
    version: str = FLOW_CONTEXT_VERSION

    def point(self, close_ms: int) -> CVDPoint:
        for item in self.points:
            if item.close_ms == close_ms:
                return item
        raise FlowContextError("flow_cvd_point_missing", str(close_ms))

    def compare(self, first_close_ms: int, second_close_ms: int) -> Decimal:
        """同段两点差值；跨段直接拒绝——不同起点累加值不可比较。"""
        first = self.point(first_close_ms)
        second = self.point(second_close_ms)
        if first.segment_id != second.segment_id:
            raise FlowContextError(
                "flow_cvd_cross_segment_comparison",
                f"{first.segment_id} != {second.segment_id}",
            )
        if first.segment_bucket_index >= second.segment_bucket_index:
            raise FlowContextError("flow_cvd_interval_order_invalid", str(first_close_ms))
        return second.segment_cvd - first.segment_cvd

    def as_metadata(self) -> dict[str, Any]:
        return {
            "asset": self.asset,
            "product": self.product.value,
            "unit": self.unit.value,
            "window_ms": str(self.window_ms),
            "source_key": self.source_key,
            "segments": len(self.segments),
            "gap_count": str(self.gap_count),
            "input_digest": self.input_digest,
            "version": self.version,
        }


def taker_cvd(
    windows: Sequence[Any],
    *,
    asset: str,
    product: FlowProduct,
    unit: FlowUnit,
    source_key: str,
    window_ms: int = WINDOW_MS_4H,
) -> TakerCVD:
    """把连续同源窗口累加成 CVD，缺窗即重开 segment。

    - 输入必须按 ``open_ms`` 严格升序且不重复（``flow_windows_unordered`` /
      ``flow_windows_ambiguous``），必须对齐 ``window_ms`` 栅格；
    - 相邻窗口要求 ``prev.open_ms + window_ms == next.open_ms``，否则新段，
      ``restart_reason="coverage_gap"``；首窗为 ``"capture_start"``；
    - 累计值**只在段内**累加，段首从该窗 delta 起算；跨段不续接、不插值；
    - ``window_ms`` 不整除输入栅格时无法判断缺口，直接抛错。
    """
    grid = _positive_int("window_ms", window_ms)
    if not isinstance(asset, str) or not asset:
        raise FlowContextError("flow_asset_invalid", repr(asset))
    if not isinstance(product, FlowProduct):
        raise FlowContextError("flow_product_scope_invalid", repr(product))
    if not isinstance(unit, FlowUnit):
        raise FlowContextError("flow_unit_invalid", repr(unit))
    if not isinstance(source_key, str) or not source_key:
        raise FlowContextError("flow_source_key_invalid", repr(source_key))

    coerced = [_coerce_window(item) for item in windows]
    previous: int | None = None
    for index, window in enumerate(coerced):
        if window.open_ms % grid:
            raise FlowContextError("flow_window_unaligned", f"[{index}]={window.open_ms}")
        if window.source_key is not None and window.source_key != source_key:
            raise FlowContextError(
                "flow_source_mixed", f"[{index}]={window.source_key} != {source_key}"
            )
        if previous is not None:
            if window.open_ms == previous:
                raise FlowContextError("flow_windows_ambiguous", f"duplicate {window.open_ms}")
            if window.open_ms < previous:
                raise FlowContextError("flow_windows_unordered", f"[{index}]={window.open_ms}")
        previous = window.open_ms

    points: list[CVDPoint] = []
    segments: list[CVDSegment] = []
    gap_count = 0
    current_id: str | None = None
    current_origin: int | None = None
    current_last_close: int | None = None
    current_delta = ZERO
    current_buckets = 0
    for window in coerced:
        if current_last_close is None or window.open_ms != current_last_close:
            if current_origin is not None and current_last_close is not None:
                segments.append(
                    CVDSegment(
                        segment_id=current_id or "",
                        origin_open_ms=current_origin,
                        last_close_ms=current_last_close,
                        bucket_count=current_buckets,
                        delta=current_delta,
                        restart_reason=(
                            RestartReason.CAPTURE_START
                            if len(segments) == 0
                            else RestartReason.COVERAGE_GAP
                        ),
                    )
                )
            if current_origin is not None:
                gap_count += 1
            current_id = "flow-cvd-segment:" + _digest(
                [
                    asset,
                    product.value,
                    unit.value,
                    source_key,
                    str(grid),
                    str(window.open_ms),
                    window.row_digest or "-",
                ]
            )
            current_origin = window.open_ms
            current_delta = ZERO
            current_buckets = 0
        current_delta += window.delta
        current_buckets += 1
        current_last_close = window.open_ms + grid
        points.append(
            CVDPoint(
                open_ms=window.open_ms,
                close_ms=current_last_close,
                delta=window.delta,
                segment_cvd=current_delta,
                segment_id=current_id or "",
                segment_index=len(segments),
                segment_bucket_index=current_buckets - 1,
                row_digest=window.row_digest,
            )
        )
    if current_origin is not None and current_last_close is not None and current_id is not None:
        segments.append(
            CVDSegment(
                segment_id=current_id,
                origin_open_ms=current_origin,
                last_close_ms=current_last_close,
                bucket_count=current_buckets,
                delta=current_delta,
                restart_reason=(
                    RestartReason.CAPTURE_START
                    if len(segments) == 0
                    else RestartReason.COVERAGE_GAP
                ),
            )
        )
    input_digest = _digest(
        [
            asset,
            product.value,
            unit.value,
            source_key,
            [
                [
                    str(item.open_ms),
                    _decimal_text(item.buy),
                    _decimal_text(item.sell),
                    item.row_digest or "-",
                ]
                for item in coerced
            ],
        ]
    )
    return TakerCVD(
        asset=asset,
        product=product,
        unit=unit,
        window_ms=grid,
        source_key=source_key,
        points=tuple(points),
        segments=tuple(segments),
        gap_count=gap_count,
        input_digest=input_digest,
    )


# ---------------------------------------------------------------------------
# A06 · 日线聚合（flow 求和，OI 边界，费率不聚合）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DailyFlowAggregate:
    """一个自然日的 4h delta 聚合；不完整/跨段一律不给数（delta=None）。"""

    day_open_ms: int
    status: str
    delta: Decimal | None
    covered_windows: int
    required_windows: int
    segment_id: str | None
    missing_open_ms: tuple[int, ...]
    version: str = FLOW_CONTEXT_VERSION

    @property
    def complete(self) -> bool:
        return self.status == "complete"


def daily_flow_aggregate(
    trace: TakerCVD,
    *,
    day_open_ms: Sequence[int] | None = None,
    day_window_ms: int = DAY_MS,
) -> tuple[DailyFlowAggregate, ...]:
    """日线只能聚合"完整 + 连续 + 同段"的 4h 窗口 delta。

    ``day_open_ms`` 可显式给出空日（当天完全没有窗口），用于如实输出
    ``status="empty"``，而不是让缺失日从结果里消失。

    状态优先级（越靠前越先报告）：
    ``empty`` > ``cross_segment_boundary`` > ``incomplete_coverage`` > ``complete``。
    缺窗同时也是 visual 的段边界，所以有缺口的日子优先报 ``cross_segment_boundary``
    （它额外表示"段值不可比"）；只在**没有**段分裂、但也缺窗时（例如采集从当日
    中段开始）才报 ``incomplete_coverage``。两种状态都恒为 ``delta=None``。
    """
    day_ms = _positive_int("day_window_ms", day_window_ms)
    if day_ms % trace.window_ms:
        raise FlowContextError("flow_day_window_not_multiple", f"{day_ms} % {trace.window_ms}")
    required = day_ms // trace.window_ms
    by_day: dict[int, list[CVDPoint]] = {}
    for point in trace.points:
        by_day.setdefault(point.open_ms // day_ms * day_ms, []).append(point)
    for day in day_open_ms or ():
        by_day.setdefault(_epoch_ms("day_open_ms", day), [])

    result: list[DailyFlowAggregate] = []
    for day in sorted(by_day):
        points = by_day[day]
        present = {point.open_ms for point in points}
        expected = [day + index * trace.window_ms for index in range(required)]
        missing = tuple(item for item in expected if item not in present)
        segment_ids = {point.segment_id for point in points}
        if not points:
            status, delta, segment = "empty", None, None
        elif len(segment_ids) > 1:
            status, delta, segment = "cross_segment_boundary", None, None
        elif missing or len(points) != required:
            status, delta, segment = "incomplete_coverage", None, None
        else:
            status = "complete"
            delta = ZERO
            for point in points:
                delta += point.delta
            segment = points[0].segment_id
        result.append(
            DailyFlowAggregate(
                day_open_ms=day,
                status=status,
                delta=delta,
                covered_windows=len(points),
                required_windows=required,
                segment_id=segment,
                missing_open_ms=missing,
            )
        )
    return tuple(result)


@dataclass(frozen=True, slots=True)
class OICandle:
    """数量 OI 的 OHLC 窗口（存量在窗口内的边界，四个值都不是流量）。"""

    open_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    row_digest: str | None = None

    def __post_init__(self) -> None:
        _epoch_ms("open_ms", self.open_ms)
        for name in ("open", "high", "low", "close"):
            object.__setattr__(self, name, _non_negative_decimal(name, getattr(self, name)))
        if self.high < max(self.open, self.close, self.low):
            raise FlowContextError("flow_oi_bucket_invalid", "high below max")
        if self.low > min(self.open, self.close, self.high):
            raise FlowContextError("flow_oi_bucket_invalid", "low above min")


def _coerce_oi(raw: Any) -> OICandle:
    if isinstance(raw, OICandle):
        return raw
    return OICandle(
        open_ms=_field(raw, "open_ms"),
        open=_field(raw, "open"),
        high=_field(raw, "high"),
        low=_field(raw, "low"),
        close=_field(raw, "close"),
        row_digest=_optional_field(raw, "row_digest", "row_sha256"),
    )


@dataclass(frozen=True, slots=True)
class OpenInterestBoundary:
    """一个自然日的 OI 边界状态：``change = close - open``，**不是求和**。"""

    day_open_ms: int
    status: str
    open_quantity: Decimal | None
    close_quantity: Decimal | None
    change_quantity: Decimal | None
    first_open_ms: int | None
    last_close_ms: int | None
    covered_windows: int
    required_windows: int
    contiguous: bool
    version: str = FLOW_CONTEXT_VERSION

    def as_dict(self) -> dict[str, str]:
        return {
            "day_open_ms": str(self.day_open_ms),
            "status": self.status,
            "open_quantity": (
                None if self.open_quantity is None else _decimal_text(self.open_quantity)
            ),
            "close_quantity": (
                None if self.close_quantity is None else _decimal_text(self.close_quantity)
            ),
            "change_quantity": (
                None if self.change_quantity is None else _decimal_text(self.change_quantity)
            ),
            "first_open_ms": "" if self.first_open_ms is None else str(self.first_open_ms),
            "last_close_ms": "" if self.last_close_ms is None else str(self.last_close_ms),
            "covered_windows": str(self.covered_windows),
            "required_windows": str(self.required_windows),
            "contiguous": "true" if self.contiguous else "false",
            "version": self.version,
        }


def daily_open_interest_boundary(
    windows: Sequence[Any],
    *,
    day_open_ms: Sequence[int] | None = None,
    day_window_ms: int = DAY_MS,
    window_ms: int = WINDOW_MS_4H,
) -> tuple[OpenInterestBoundary, ...]:
    """按日取 OI **边界**（首窗 open → 末窗 close）。

    即使中间缺窗也仍然给出两个边界状态的差，但 ``contiguous=False`` 明示
    "这不是连续的存量累积"，下游不得把它当作流量求和或插值补齐。
    """
    grid = _positive_int("window_ms", window_ms)
    day_ms = _positive_int("day_window_ms", day_window_ms)
    if day_ms % grid:
        raise FlowContextError("flow_day_window_not_multiple", f"{day_ms} % {grid}")
    required = day_ms // grid
    coerced = [_coerce_oi(item) for item in windows]
    previous: int | None = None
    for index, item in enumerate(coerced):
        if item.open_ms % grid:
            raise FlowContextError("flow_window_unaligned", f"[{index}]={item.open_ms}")
        if previous is not None:
            if item.open_ms == previous:
                raise FlowContextError("flow_windows_ambiguous", f"duplicate {item.open_ms}")
            if item.open_ms < previous:
                raise FlowContextError("flow_windows_unordered", f"[{index}]={item.open_ms}")
        previous = item.open_ms

    by_day: dict[int, list[OICandle]] = {}
    for item in coerced:
        by_day.setdefault(item.open_ms // day_ms * day_ms, []).append(item)
    for day in day_open_ms or ():
        by_day.setdefault(_epoch_ms("day_open_ms", day), [])

    result: list[OpenInterestBoundary] = []
    for day in sorted(by_day):
        items = sorted(by_day[day], key=lambda candle: candle.open_ms)
        if not items:
            result.append(
                OpenInterestBoundary(
                    day_open_ms=day,
                    status="empty",
                    open_quantity=None,
                    close_quantity=None,
                    change_quantity=None,
                    first_open_ms=None,
                    last_close_ms=None,
                    covered_windows=0,
                    required_windows=required,
                    contiguous=False,
                )
            )
            continue
        present = {item.open_ms for item in items}
        contiguous = all(day + index * grid in present for index in range(required))
        open_quantity = items[0].open
        close_quantity = items[-1].close
        result.append(
            OpenInterestBoundary(
                day_open_ms=day,
                status="complete" if contiguous and len(items) == required else "partial",
                open_quantity=open_quantity,
                close_quantity=close_quantity,
                change_quantity=close_quantity - open_quantity,
                first_open_ms=items[0].open_ms,
                last_close_ms=items[-1].open_ms + grid,
                covered_windows=len(items),
                required_windows=required,
                contiguous=contiguous,
            )
        )
    return tuple(result)


def usd_open_interest(quantity: Any, mark_price: Any, *, contract_multiplier: Any = ONE) -> Decimal:
    """数量 OI → USD 估值（派生值，不覆盖原生数量）。"""
    summary = summarize_open_interest(
        _non_negative_decimal("quantity", quantity),
        _positive_decimal("mark_price", mark_price),
        contract_multiplier=_positive_decimal("contract_multiplier", contract_multiplier),
    )
    return summary.open_interest_notional


def _positive_decimal(name: str, value: Any) -> Decimal:
    result = _decimal(name, value)
    if result <= ZERO:
        raise FlowContextError("flow_decimal_not_positive", f"{name}={value}")
    return result


@dataclass(frozen=True, slots=True)
class UsdOpenInterestChange:
    """USD OI 变化的精确分解：``总变化 = 数量效应 + 价格效应``。"""

    usd_open: Decimal | None
    usd_close: Decimal | None
    usd_change: Decimal | None
    quantity_effect: Decimal | None
    price_effect: Decimal | None
    quantity_change: Decimal | None
    status: str
    note: str


def decompose_usd_open_interest_change(
    *,
    open_quantity: Any,
    close_quantity: Any,
    open_mark_price: Any,
    close_mark_price: Any,
    contract_multiplier: Any = ONE,
) -> UsdOpenInterestChange:
    """USD OI 变化 = 数量效应 ``(q1-q0)*p1*m`` + 价格效应 ``q0*(p1-p0)*m``。

    这一步就是"价格 + USD OI 不能反推新增合约"的可执行证明：价格效应项
    与数量效应项被分开，USD OI 上涨可能完全来自标记价。
    """
    q0 = _non_negative_decimal("open_quantity", open_quantity)
    q1 = _non_negative_decimal("close_quantity", close_quantity)
    multiplier = _positive_decimal("contract_multiplier", contract_multiplier)
    try:
        p0 = _positive_decimal("open_mark_price", open_mark_price)
        p1 = _positive_decimal("close_mark_price", close_mark_price)
    except FlowContextError as error:
        return UsdOpenInterestChange(
            usd_open=None,
            usd_close=None,
            usd_change=None,
            quantity_effect=None,
            price_effect=None,
            quantity_change=q1 - q0,
            status="undefined_reference_price",
            note=f"USD valuation requires positive mark prices ({error.code})",
        )
    with localcontext(_working()):
        usd_open = q0 * p0 * multiplier
        usd_close = q1 * p1 * multiplier
        quantity_effect = (q1 - q0) * p1 * multiplier
        price_effect = q0 * (p1 - p0) * multiplier
    return UsdOpenInterestChange(
        usd_open=usd_open,
        usd_close=usd_close,
        usd_change=usd_close - usd_open,
        quantity_effect=quantity_effect,
        price_effect=price_effect,
        quantity_change=q1 - q0,
        status="ready",
        note="usd_change = quantity_effect + price_effect (price effect is not new contracts)",
    )


def attribute_usd_open_interest_change(*, usd_open: Any, usd_close: Any) -> None:
    """显式拒绝：只有 USD OI 两个读数时不得反推新增合约或多空归属。"""
    _decimal("usd_open", usd_open)
    _decimal("usd_close", usd_close)
    raise FlowContextError(
        "oi_usd_only_attribution_forbidden",
        "quantity OI is required; USD OI change cannot identify new contracts or side",
    )


# ---------------------------------------------------------------------------
# A07 · 资金费率（原生单位 / 结算周期 / 预测 vs 已结算）
# ---------------------------------------------------------------------------


def funding_rate_fraction(value: Any, unit: FundingRateUnit | str) -> Decimal:
    """费率原生值 → 无量纲比例；唯一允许的换算就是 ``percent / 100``。

    ``0.01%``（percent）与 ``0.0001``（ratio）必须得到同一个比例 0.0001。
    返回的是比例，不是百分比；调用方要展示百分比需自行乘 100 并标注单位。
    """
    rate = _decimal("funding_rate", value)
    if isinstance(unit, str):
        try:
            unit = FundingRateUnit(unit)
        except ValueError as error:
            raise FlowContextError("funding_unit_invalid", unit) from error
    if unit is FundingRateUnit.PERCENT:
        return _divide(rate, HUNDRED)
    return rate


@dataclass(frozen=True, slots=True)
class FundingObservation:
    """一个费率读数：原生值 + 原生单位 + 结算周期 + 标签（不可推断）。"""

    asset: str
    product: FlowProduct
    rate_native: Decimal
    unit: FundingRateUnit
    interval_minutes: int
    label: FundingLabel
    settlement_at_ms: int | None = None
    source_key: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.asset, str) or not self.asset:
            raise FlowContextError("flow_asset_invalid", repr(self.asset))
        if not isinstance(self.product, FlowProduct):
            raise FlowContextError("flow_product_scope_invalid", repr(self.product))
        object.__setattr__(self, "rate_native", _decimal("rate_native", self.rate_native))
        if not isinstance(self.unit, FundingRateUnit):
            raise FlowContextError("funding_unit_invalid", repr(self.unit))
        if not isinstance(self.label, FundingLabel):
            raise FlowContextError("funding_label_invalid", repr(self.label))
        interval = _positive_int("interval_minutes", self.interval_minutes)
        if interval > 1440:
            raise FlowContextError("funding_interval_invalid", str(interval))
        object.__setattr__(self, "interval_minutes", interval)
        if self.label is FundingLabel.SETTLED:
            if self.settlement_at_ms is None:
                raise FlowContextError(
                    "funding_settlement_clock_missing", "settled rate requires settlement_at_ms"
                )
            _epoch_ms("settlement_at_ms", self.settlement_at_ms)
        elif self.settlement_at_ms is not None:
            _epoch_ms("settlement_at_ms", self.settlement_at_ms)

    @property
    def fraction(self) -> Decimal:
        return funding_rate_fraction(self.rate_native, self.unit)

    @property
    def is_paid(self) -> bool:
        return self.label is FundingLabel.SETTLED


@dataclass(frozen=True, slots=True)
class FundingNormalization:
    """把一个费率读数归一到目标结算周期的结果（或拒绝归一的原因）。"""

    status: FundingNormalizationStatus
    fraction: Decimal | None
    interval_minutes: int
    target_interval_minutes: int
    label: FundingLabel
    scaling_factor: Decimal | None
    reason: str


def normalize_funding(
    observation: FundingObservation,
    *,
    target_interval_minutes: int,
    contract_interval_minutes: int | None = None,
) -> FundingNormalization:
    """不同结算周期只有在"有合约定义 + 已结算"时才线性归一。

    规则（G-A07）：
    - 没有合约结算周期定义 → ``not_comparable``（并列展示，不外推）；
    - 观测周期与合约定义不一致 → ``not_comparable``（该读数不是合约周期费率）；
    - 预测/采样标签 → ``not_comparable``（**永不缩放**：1h 采样估算不是 1h 费率）；
    - 周期相同 → ``native``；周期不同且已结算 → ``scaled``（比例线性缩放）。
    """
    target = _positive_int("target_interval_minutes", target_interval_minutes)
    native_fraction = observation.fraction
    if contract_interval_minutes is None:
        return FundingNormalization(
            status=FundingNormalizationStatus.NOT_COMPARABLE,
            fraction=None,
            interval_minutes=observation.interval_minutes,
            target_interval_minutes=target,
            label=observation.label,
            scaling_factor=None,
            reason="missing_contract_interval_definition",
        )
    defined = _positive_int("contract_interval_minutes", contract_interval_minutes)
    if defined != observation.interval_minutes:
        return FundingNormalization(
            status=FundingNormalizationStatus.NOT_COMPARABLE,
            fraction=None,
            interval_minutes=observation.interval_minutes,
            target_interval_minutes=target,
            label=observation.label,
            scaling_factor=None,
            reason="rate_period_does_not_match_contract_definition",
        )
    if observation.label is not FundingLabel.SETTLED:
        return FundingNormalization(
            status=FundingNormalizationStatus.NOT_COMPARABLE,
            fraction=None,
            interval_minutes=observation.interval_minutes,
            target_interval_minutes=target,
            label=observation.label,
            scaling_factor=None,
            reason="unsettled_rate_not_normalizable",
        )
    if defined == target:
        return FundingNormalization(
            status=FundingNormalizationStatus.NATIVE,
            fraction=native_fraction,
            interval_minutes=observation.interval_minutes,
            target_interval_minutes=target,
            label=observation.label,
            scaling_factor=ONE,
            reason="settled_rate_already_at_target_interval",
        )
    factor = _divide(Decimal(target), Decimal(defined))
    return FundingNormalization(
        status=FundingNormalizationStatus.SCALED,
        fraction=native_fraction * factor,
        interval_minutes=observation.interval_minutes,
        target_interval_minutes=target,
        label=observation.label,
        scaling_factor=factor,
        reason="settled_rate_linear_interval_scaling_research_only",
    )


def funding_from_candle_row(row: Any, **kwargs: Any) -> FundingObservation:
    """显式拒绝：历史 OHLC 不是已支付资金费。

    只有明确携带费率字段（``funding_rate`` / ``rate_native``）的原始行才能构造
    ``FundingObservation``；只有 OHLC 的行抛 ``funding_from_ohlc_rejected``。
    原始行里的费率必须是 ``Decimal``（解析层已完成 JSON → Decimal 归一），
    float/int/str 一律拒绝——这条路径不允许"顺手"把字符串偷偷转成金额。
    """
    keys = set(row) if isinstance(row, Mapping) else set()
    has_rate = bool(keys & {"funding_rate", "rate_native"})
    has_ohlc = {"open", "high", "low", "close"} <= keys
    if not has_rate:
        raise FlowContextError(
            "funding_from_ohlc_rejected",
            "history_ohlc_is_not_a_paid_funding_rate" if has_ohlc else "funding_rate_missing",
        )
    rate = row.get("funding_rate", row.get("rate_native"))
    payload = dict(kwargs)
    payload.setdefault("rate_native", rate)
    return FundingObservation(**payload)


@dataclass(frozen=True, slots=True)
class FundingSummary:
    """已结算与未结算严格分账；``paid_total`` 只含 settled 比例之和。

    ``unsettled_mixed_intervals`` 记录"预测/采样窗口与已支付周期不一致"这一事实：
    它不污染 ``paid_total``（未结算值本来就不进合计），但下游必须知道这两组读数
    不能并排比较。
    """

    settled_total: Decimal | None
    settled_count: int
    predicted_fractions: tuple[Decimal, ...]
    sampled_count: int
    unknown_count: int
    interval_minutes: int | None
    status: str
    reason: str
    unsettled_intervals: tuple[int, ...] = ()
    version: str = FLOW_CONTEXT_VERSION

    @property
    def paid_total(self) -> Decimal | None:
        return self.settled_total

    @property
    def unsettled_mixed_intervals(self) -> bool:
        return bool(self.unsettled_intervals)


def funding_summary(observations: Sequence[FundingObservation]) -> FundingSummary:
    """汇总一个 (asset, product) 的费率读数；预测值永不进入已支付合计。

    - 同一 (asset, product) 才能合并，否则 ``funding_scope_mixed``；
    - ``settled_total`` 只累加 settled 读数，且只在这些读数**结算周期一致**时给出；
      已结算读数周期不一致 → ``settled_total=None`` +
      ``status="not_comparable_mixed_intervals"``（不缩放到"统一周期"假装可比）；
    - 预测/采样/未知读数只按数量与占比呈现，它们的周期差异记在
      ``unsettled_intervals``，不阻断已支付合计（二者本来就不可合并）。
    """
    items = list(observations)
    if not items:
        return FundingSummary(
            settled_total=None,
            settled_count=0,
            predicted_fractions=(),
            sampled_count=0,
            unknown_count=0,
            interval_minutes=None,
            status="empty",
            reason="no_funding_observation",
        )
    scopes = {(item.asset, item.product.value) for item in items}
    if len(scopes) > 1:
        raise FlowContextError("funding_scope_mixed", str(sorted(scopes)))
    settled = [item for item in items if item.label is FundingLabel.SETTLED]
    unsettled = [item for item in items if item.label is not FundingLabel.SETTLED]
    predicted = tuple(item.fraction for item in items if item.label is FundingLabel.PREDICTED)
    sampled = sum(1 for item in items if item.label is FundingLabel.SAMPLED)
    unknown = sum(1 for item in items if item.label is FundingLabel.UNKNOWN)
    settled_intervals = {item.interval_minutes for item in settled}
    unsettled_intervals = tuple(sorted({item.interval_minutes for item in unsettled}))
    if len(settled_intervals) > 1:
        return FundingSummary(
            settled_total=None,
            settled_count=len(settled),
            predicted_fractions=predicted,
            sampled_count=sampled,
            unknown_count=unknown,
            interval_minutes=None,
            status="not_comparable_mixed_intervals",
            reason="settled_funding_intervals_differ_requires_contract_definition",
            unsettled_intervals=unsettled_intervals,
        )
    total = None
    if settled:
        total = ZERO
        for item in settled:
            total += item.fraction
    return FundingSummary(
        settled_total=total,
        settled_count=len(settled),
        predicted_fractions=predicted,
        sampled_count=sampled,
        unknown_count=unknown,
        interval_minutes=settled_intervals.pop() if settled_intervals else None,
        status="ready",
        reason="settled_and_unsettled_reported_separately",
        unsettled_intervals=unsettled_intervals,
    )


def rolling_percentile(
    prior_values: Sequence[Any],
    value: Any,
    *,
    min_samples: int = 20,
) -> Decimal | None:
    """只用**此前**样本的经验分位；样本不足返回 None（不给固定阈值兜底）。

    分位定义：``count(sample <= value) / n``。调用方必须保证 ``prior_values``
    严格早于 ``value`` 的观测时刻——把当前值混进来会给自己一票，本模块不接受
    任何"包含当前样本"的形态。
    """
    threshold = _positive_int("min_samples", min_samples)
    target = _decimal("value", value)
    samples = [_decimal(f"prior_values[{index}]", item) for index, item in enumerate(prior_values)]
    if len(samples) < threshold:
        return None
    hits = sum(1 for item in samples if item <= target)
    return _divide(Decimal(hits), Decimal(len(samples)))


@dataclass(frozen=True, slots=True)
class CrowdingAssessment:
    """拥挤度读数：分位 + 样本量 + 方法；不含任何固定费率阈值。"""

    metric: str
    value: Decimal
    percentile: Decimal | None
    sample_size: int
    min_samples: int
    status: CrowdingStatus
    method: str = "empirical_cdf_of_strictly_prior_samples"
    fixed_threshold_applied: bool = False
    cross_asset_threshold_applied: bool = False
    research_only: bool = True


def assess_crowding(
    prior_values: Sequence[Any],
    value: Any,
    *,
    metric: str = "funding_rate",
    min_samples: int = 20,
) -> CrowdingAssessment:
    """给一个费率/OI 读数打上"相对本币自身历史"的拥挤分位。"""
    if not isinstance(metric, str) or not metric:
        raise FlowContextError("crowding_metric_invalid", repr(metric))
    target = _decimal("value", value)
    items = list(prior_values)
    percentile = rolling_percentile(items, target, min_samples=min_samples)
    return CrowdingAssessment(
        metric=metric,
        value=target,
        percentile=percentile,
        sample_size=len(items),
        min_samples=_positive_int("min_samples", min_samples),
        status=(
            CrowdingStatus.READY if percentile is not None else CrowdingStatus.INSUFFICIENT_SAMPLE
        ),
    )


@dataclass(frozen=True, slots=True)
class CrowdingConstraint:
    """拥挤度对计划的作用：只能收紧风险预算，永不改变方向。"""

    structure_direction: str
    direction: str
    risk_scale: Decimal
    status: str
    percentile: Decimal | None
    flips_direction: bool
    reason: str
    version: str = FLOW_CONTEXT_VERSION

    @property
    def tightened(self) -> bool:
        return self.risk_scale < ONE


def apply_crowding_constraint(
    structure_direction: str,
    crowding: CrowdingAssessment | None,
    *,
    tightening_per_percentile: Any = Decimal("0.5"),
    min_risk_scale: Any = Decimal("0.25"),
) -> CrowdingConstraint:
    """拥挤度只收紧 ``risk_scale``；``direction`` 恒等于结构方向。

    - 无拥挤证据 / 样本不足 → ``risk_scale=1``，不收紧（缺数据不是市场风险）；
    - 分位越高收紧越多，但不低于 ``min_risk_scale``；
    - 永不返回相反方向——拥挤不能单独推翻结构产生反向交易。
    """
    if not isinstance(structure_direction, str) or not structure_direction:
        raise FlowContextError("flow_direction_invalid", repr(structure_direction))
    strength = _non_negative_decimal("tightening_per_percentile", tightening_per_percentile)
    floor = _non_negative_decimal("min_risk_scale", min_risk_scale)
    if floor > ONE:
        raise FlowContextError("crowding_min_risk_scale_invalid", str(floor))
    if crowding is None:
        return CrowdingConstraint(
            structure_direction=structure_direction,
            direction=structure_direction,
            risk_scale=ONE,
            status="no_evidence",
            percentile=None,
            flips_direction=False,
            reason="crowding_evidence_missing_does_not_tighten",
        )
    if crowding.percentile is None:
        return CrowdingConstraint(
            structure_direction=structure_direction,
            direction=structure_direction,
            risk_scale=ONE,
            status=CrowdingStatus.INSUFFICIENT_SAMPLE.value,
            percentile=None,
            flips_direction=False,
            reason="insufficient_sample_does_not_tighten",
        )
    with localcontext(_working()):
        scale = ONE - crowding.percentile * min(strength, ONE)
    if scale < floor:
        scale = floor
    return CrowdingConstraint(
        structure_direction=structure_direction,
        direction=structure_direction,
        risk_scale=scale,
        status="tightened" if scale < ONE else "no_change",
        percentile=crowding.percentile,
        flips_direction=False,
        reason="crowding_percentile_caps_risk_only",
    )


# ---------------------------------------------------------------------------
# A07 · 基差（同标的 / 同时间 / 明确现货参考 / 期限）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BasisReading:
    """一次基差读数；不可计算时 ``basis_ratio=None`` 而不是 0。"""

    asset: str
    product: BasisProduct
    spot_reference: str
    spot_price: Decimal | None
    futures_price: Decimal | None
    basis_ratio: Decimal | None
    basis_bps: Decimal | None
    annualized_basis: Decimal | None
    observed_ms: int
    expiry_ms: int | None
    days_to_expiry: Decimal | None
    status: BasisStatus
    reason: str
    version: str = FLOW_CONTEXT_VERSION

    @property
    def usable(self) -> bool:
        return self.basis_ratio is not None


def compute_basis(
    *,
    asset: str,
    spot_asset: str,
    futures_asset: str,
    spot_reference: str,
    spot_price: Any,
    futures_price: Any,
    spot_observed_ms: int,
    futures_observed_ms: int,
    product: BasisProduct,
    expiry_ms: int | None = None,
) -> BasisReading:
    """基差 = (期货 - 现货) / 现货；要求同标的、同观测时刻、显式现货参考。

    身份类错误（标的串用、缺现货参考、单位非 Decimal）抛 ``FlowContextError``；
    数据不足类（时间不一致、缺期限、合约已到期、现货参考非正）走 ``status``。
    """
    if not isinstance(asset, str) or not asset:
        raise FlowContextError("flow_asset_invalid", repr(asset))
    if spot_asset != asset or futures_asset != asset:
        raise FlowContextError(
            "basis_asset_mismatch", f"{asset} spot={spot_asset} futures={futures_asset}"
        )
    if not isinstance(spot_reference, str) or not spot_reference:
        raise FlowContextError("basis_spot_reference_missing", repr(spot_reference))
    if not isinstance(product, BasisProduct):
        raise FlowContextError("basis_product_invalid", repr(product))
    spot = _decimal("spot_price", spot_price)
    futures = _decimal("futures_price", futures_price)
    spot_clock = _epoch_ms("spot_observed_ms", spot_observed_ms)
    futures_clock = _epoch_ms("futures_observed_ms", futures_observed_ms)
    expiry = None if expiry_ms is None else _epoch_ms("expiry_ms", expiry_ms)

    observed = spot_clock
    if spot_clock != futures_clock:
        return BasisReading(
            asset=asset,
            product=product,
            spot_reference=spot_reference,
            spot_price=spot,
            futures_price=futures,
            basis_ratio=None,
            basis_bps=None,
            annualized_basis=None,
            observed_ms=observed,
            expiry_ms=expiry,
            days_to_expiry=None,
            status=BasisStatus.TIME_MISMATCH,
            reason="basis_requires_same_observation_time",
        )
    if spot <= ZERO:
        return BasisReading(
            asset=asset,
            product=product,
            spot_reference=spot_reference,
            spot_price=spot,
            futures_price=futures,
            basis_ratio=None,
            basis_bps=None,
            annualized_basis=None,
            observed_ms=observed,
            expiry_ms=expiry,
            days_to_expiry=None,
            status=BasisStatus.UNDEFINED_REFERENCE,
            reason="spot_reference_must_be_positive",
        )
    ratio = _divide(futures - spot, spot)
    bps = ratio * Decimal(10000)
    if product is BasisProduct.PERPETUAL:
        return BasisReading(
            asset=asset,
            product=product,
            spot_reference=spot_reference,
            spot_price=spot,
            futures_price=futures,
            basis_ratio=ratio,
            basis_bps=bps,
            annualized_basis=None,
            observed_ms=observed,
            expiry_ms=None,
            days_to_expiry=None,
            status=BasisStatus.PERPETUAL_PREMIUM_NOT_DATED,
            reason="perpetual_premium_is_not_dated_annualized_basis",
        )
    if expiry is None:
        return BasisReading(
            asset=asset,
            product=product,
            spot_reference=spot_reference,
            spot_price=spot,
            futures_price=futures,
            basis_ratio=ratio,
            basis_bps=bps,
            annualized_basis=None,
            observed_ms=observed,
            expiry_ms=None,
            days_to_expiry=None,
            status=BasisStatus.MISSING_TERM,
            reason="annualized_basis_requires_expiry",
        )
    if expiry <= observed:
        return BasisReading(
            asset=asset,
            product=product,
            spot_reference=spot_reference,
            spot_price=spot,
            futures_price=futures,
            basis_ratio=ratio,
            basis_bps=bps,
            annualized_basis=None,
            observed_ms=observed,
            expiry_ms=expiry,
            days_to_expiry=ZERO,
            status=BasisStatus.EXPIRED_CONTRACT,
            reason="expiry_not_after_observation",
        )
    remaining = expiry - observed
    days = _divide(Decimal(remaining), Decimal(DAY_MS))
    annualized = _divide(ratio * Decimal(YEAR_MS), Decimal(remaining))
    return BasisReading(
        asset=asset,
        product=product,
        spot_reference=spot_reference,
        spot_price=spot,
        futures_price=futures,
        basis_ratio=ratio,
        basis_bps=bps,
        annualized_basis=annualized,
        observed_ms=observed,
        expiry_ms=expiry,
        days_to_expiry=days,
        status=BasisStatus.READY,
        reason="linear_annualization_research_only",
    )


# ---------------------------------------------------------------------------
# A06 · 参与度解释（描述性，不是资金流向断言）
# ---------------------------------------------------------------------------


def classify_flow_side(delta: Any) -> FlowSide:
    value = _decimal("delta", delta)
    if value > ZERO:
        return FlowSide.NET_TAKER_BUY
    if value < ZERO:
        return FlowSide.NET_TAKER_SELL
    return FlowSide.BALANCED


def flow_strength_change(current: Any, prior: Any) -> FlowStrength:
    """同侧强度的变化；缺失/异号都如实标注，不强行说"增强"。"""
    if prior is None:
        return FlowStrength.UNKNOWN
    now = _decimal("current", current)
    before = _decimal("prior", prior)
    if now == ZERO and before == ZERO:
        return FlowStrength.FLAT
    if now == ZERO or before == ZERO:
        return FlowStrength.UNKNOWN
    if (now > ZERO) != (before > ZERO):
        return FlowStrength.SIDE_FLIP
    if abs(now) > abs(before):
        return FlowStrength.STRENGTHENING
    if abs(now) < abs(before):
        return FlowStrength.WEAKENING
    return FlowStrength.FLAT


@dataclass(frozen=True, slots=True)
class SwapParticipation:
    """合约参与：与现货并列，独立解释；OI 变化另列，不并入本结论。"""

    delta: Decimal | None
    side: FlowSide | None
    strength: FlowStrength
    open_interest_change: Decimal | None
    note: str
    asserts_new_long_short: bool = False
    identifies_large_fund: bool = False


@dataclass(frozen=True, slots=True)
class ParticipationReading:
    """现货参与度结论 + 合约参与/OI 并列事实 + 显式放弃的断言。"""

    asset: str
    price_change: Decimal | None
    price_direction: Literal["up", "down", "flat", "unknown"]
    spot_delta: Decimal
    spot_side: FlowSide
    spot_strength: FlowStrength
    support_state: SupportState
    claims: tuple[ParticipationClaim, ...]
    statements: tuple[str, ...]
    swap: SwapParticipation
    open_interest_change: Decimal | None
    caveats: tuple[str, ...]
    identifies_large_fund: bool = False
    confirms_accumulation: bool = False
    asserts_certain_capital_flow: bool = False
    version: str = FLOW_CONTEXT_VERSION

    @property
    def supports_spot_participation(self) -> bool:
        return ParticipationClaim.SPOT_ACTIVE_BUYING_STRENGTHENING_PRICE_UP in self.claims or (
            ParticipationClaim.SPOT_ACTIVE_BUYING_PRICE_UP in self.claims
        )

    @property
    def hints_possible_passive_absorption(self) -> bool:
        return (
            ParticipationClaim.SPOT_ACTIVE_SELLING_SUPPORT_INTACT_POSSIBLE_ABSORPTION in self.claims
            or ParticipationClaim.SPOT_ACTIVE_SELLING_PRICE_UP_POSSIBLE_ABSORPTION in self.claims
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "asset": self.asset,
            "price_direction": self.price_direction,
            "spot_delta": _decimal_text(self.spot_delta),
            "spot_side": self.spot_side.value,
            "spot_strength": self.spot_strength.value,
            "support_state": self.support_state.value,
            "claims": [claim.value for claim in self.claims],
            "swap_side": None if self.swap.side is None else self.swap.side.value,
            "open_interest_change": (
                None
                if self.open_interest_change is None
                else _decimal_text(self.open_interest_change)
            ),
            "identifies_large_fund": self.identifies_large_fund,
            "confirms_accumulation": self.confirms_accumulation,
            "asserts_certain_capital_flow": self.asserts_certain_capital_flow,
        }


def _price_direction(price_change: Decimal | None) -> Literal["up", "down", "flat", "unknown"]:
    if price_change is None:
        return "unknown"
    if price_change > ZERO:
        return "up"
    if price_change < ZERO:
        return "down"
    return "flat"


def participation_reading(
    *,
    asset: str,
    price_change: Any,
    spot_delta: Any,
    spot_prior_delta: Any = None,
    swap_delta: Any = None,
    swap_prior_delta: Any = None,
    open_interest_change: Any = None,
    support_state: SupportState = SupportState.UNKNOWN,
) -> ParticipationReading:
    """把"价格方向 × 主动方向 × 支撑状态"翻译成描述性结论。

    硬约束（G-A06 四类反例）：
    - 价格涨/跌 × 主动买/卖 四种组合都不允许写成"确定资金流向"；
    - 主动卖出 + 支撑未破只说"可能有被动承接"，不说身份、不说吸筹；
    - 合约参与与 OI 变化是并列字段，不参与现货结论，也不合成方向票。
    """
    if not isinstance(asset, str) or not asset:
        raise FlowContextError("flow_asset_invalid", repr(asset))
    if not isinstance(support_state, SupportState):
        raise FlowContextError("flow_support_state_invalid", repr(support_state))
    change = None if price_change is None else _decimal("price_change", price_change)
    delta = _decimal("spot_delta", spot_delta)
    prior = None if spot_prior_delta is None else _decimal("spot_prior_delta", spot_prior_delta)
    swap = None if swap_delta is None else _decimal("swap_delta", swap_delta)
    swap_prior = (
        None if swap_prior_delta is None else _decimal("swap_prior_delta", swap_prior_delta)
    )
    oi_change = (
        None
        if open_interest_change is None
        else _decimal("open_interest_change", open_interest_change)
    )
    direction = _price_direction(change)
    side = classify_flow_side(delta)
    strength = flow_strength_change(delta, prior)

    claims: list[ParticipationClaim] = []
    if side is FlowSide.BALANCED:
        claims.append(ParticipationClaim.SPOT_BALANCED_NO_ACTIVE_SIDE)
    elif side is FlowSide.NET_TAKER_BUY:
        if direction == "up":
            claims.append(
                ParticipationClaim.SPOT_ACTIVE_BUYING_STRENGTHENING_PRICE_UP
                if strength is FlowStrength.STRENGTHENING
                else ParticipationClaim.SPOT_ACTIVE_BUYING_PRICE_UP
            )
        elif direction == "down":
            claims.append(ParticipationClaim.SPOT_ACTIVE_BUYING_PRICE_DOWN_MULTI_READING)
        else:
            claims.append(ParticipationClaim.SPOT_ACTIVE_BUYING_PRICE_UNKNOWN)
    elif support_state is SupportState.INTACT:
        claims.append(ParticipationClaim.SPOT_ACTIVE_SELLING_SUPPORT_INTACT_POSSIBLE_ABSORPTION)
    elif direction == "up":
        claims.append(ParticipationClaim.SPOT_ACTIVE_SELLING_PRICE_UP_POSSIBLE_ABSORPTION)
    elif support_state is SupportState.BROKEN:
        claims.append(ParticipationClaim.SPOT_ACTIVE_SELLING_PRICE_DOWN_SUPPORT_BROKEN)
    else:
        # 支撑状态未知时只说"主动卖出"这一条事实：既不说破位，也不说承接。
        claims.append(ParticipationClaim.SPOT_ACTIVE_SELLING_SUPPORT_UNKNOWN_MULTI_READING)

    statements = tuple(_reject_identity_language(CLAIM_TEXT[claim]) for claim in claims)
    caveats = [
        _reject_identity_language("主动买卖只是成交方向事实，不推断交易者身份"),
        _reject_identity_language("OI 变化只描述合约存量，不说明多空归属"),
    ]
    if side is FlowSide.NET_TAKER_SELL and support_state is SupportState.INTACT:
        caveats.append(
            _reject_identity_language(
                "支撑未破可能是被动承接，也可能是流动性暂时充足，不能确认吸筹"
            )
        )
    swap_side = None if swap is None else classify_flow_side(swap)
    swap_note = (
        "合约参与单独列出；其 OI 变化是独立事实，不并入现货参与结论。"
        if swap is not None
        else "本窗无合约参与数据（不视为零参与）。"
    )
    swap_participation = SwapParticipation(
        delta=swap,
        side=swap_side,
        strength=flow_strength_change(swap, swap_prior)
        if swap is not None
        else FlowStrength.UNKNOWN,
        open_interest_change=oi_change,
        note=swap_note,
    )
    return ParticipationReading(
        asset=asset,
        price_change=change,
        price_direction=direction,
        spot_delta=delta,
        spot_side=side,
        spot_strength=strength,
        support_state=support_state,
        claims=tuple(claims),
        statements=statements,
        swap=swap_participation,
        open_interest_change=oi_change,
        caveats=tuple(caveats),
    )


# ---------------------------------------------------------------------------
# 同窗容器：现货/永续/存量/费率/基差各自带单位，不提供合并字段
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FlowContext:
    """同一 as_of / 同一窗口族下的参与度、存量、费率与基差并列视图。

    刻意**没有** ``combined_cvd`` / ``net_flow`` 之类的合并字段：现货 USD CVD
    与永续 USD CVD 是同一单位但不同市场，币数量 CVD 与 USD CVD 更是不同单位。
    """

    asset: str
    spot_cvd: TakerCVD
    perpetual_cvd: TakerCVD | None = None
    open_interest: tuple[OpenInterestBoundary, ...] = ()
    funding: FundingSummary | None = None
    basis: BasisReading | None = None
    version: str = FLOW_CONTEXT_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.asset, str) or not self.asset:
            raise FlowContextError("flow_asset_invalid", repr(self.asset))
        if not isinstance(self.spot_cvd, TakerCVD):
            raise FlowContextError("flow_spot_cvd_required", type(self.spot_cvd).__name__)
        if self.spot_cvd.product is not FlowProduct.SPOT:
            raise FlowContextError(
                "flow_product_scope_invalid", f"spot_cvd={self.spot_cvd.product.value}"
            )
        if self.spot_cvd.asset != self.asset:
            raise FlowContextError("flow_asset_mismatch", self.spot_cvd.asset)
        if self.perpetual_cvd is not None:
            if self.perpetual_cvd.product is not FlowProduct.PERPETUAL:
                raise FlowContextError(
                    "flow_product_scope_invalid",
                    f"perpetual_cvd={self.perpetual_cvd.product.value}",
                )
            if self.perpetual_cvd.asset != self.asset:
                raise FlowContextError("flow_asset_mismatch", self.perpetual_cvd.asset)
        if self.basis is not None and self.basis.asset != self.asset:
            raise FlowContextError("flow_asset_mismatch", self.basis.asset)

    @property
    def metric_units(self) -> dict[str, str]:
        """每个指标的显式单位表（UI/发布层不得自行猜测或合并）。"""
        units = {
            "spot_cvd": self.spot_cvd.unit.value,
            "spot_cvd_product": self.spot_cvd.product.value,
            "open_interest_quantity": FlowUnit.BASE_QUANTITY.value,
            "funding_rate": "dimensionless_fraction",
            "basis_ratio": "dimensionless",
        }
        if self.perpetual_cvd is not None:
            units["perpetual_cvd"] = self.perpetual_cvd.unit.value
            units["perpetual_cvd_product"] = self.perpetual_cvd.product.value
        return units

    def as_metadata(self) -> dict[str, Any]:
        metadata = derived_metadata()
        metadata["asset"] = self.asset
        metadata["spot_cvd"] = self.spot_cvd.as_metadata()
        metadata["perpetual_cvd"] = (
            None if self.perpetual_cvd is None else self.perpetual_cvd.as_metadata()
        )
        metadata["open_interest_days"] = [item.as_dict() for item in self.open_interest]
        metadata["funding_status"] = None if self.funding is None else self.funding.status
        metadata["basis_status"] = None if self.basis is None else self.basis.status.value
        return metadata
