"""交易工作区期权背景（W3-B / P07.3，算法合同 §12 A09）。

本模块**从既有衍生品快照派生**工作区需要的期权背景，不抓源、不重算整页、不写库。
已核验的期限/报价/来源合同全部只读复用 ``app/services/btc_derivatives/``：

- ``expiry_policy``：真实到期日的 DTE / 周期分类（标准月度/季度）；
- ``option_price_contract.inverse_expiry``：到期时点（公开合约 08:00 UTC）；
- ``options_metrics.atm_iv_for_expiry`` / ``chain_rows_for_expiry``：最近价 ATM IV；
- ``skew_contract.compute_skew``：同一到期日同一来源的 25D 偏斜（含 Delta 来源与冲突拒绝）；
- ``option_aggregates.option_aggregates``：逐侧 OI 完整度、峰值、集中度、Put/Call 比；
- ``max_pain.max_pain``：到期日链上的精确 payout 最小点（仅辅助统计）；
- ``option_iv.fraction``：IV 单位显式换算（percent → 比例）；
- ``snapshot_clock.latest``：观测时钟（不构造 ``now()``，输出可复现）。

七条硬约束（逐条对应验收矩阵 G-A09）：

1. **基础输出**：按**实际到期日**给出 ATM IV、25D 偏斜、OI 分布、最近到期时间与独立
   数据时钟。不把"30D/90D"当身份：任何固定期限值都必须能指回夹住它的真实期限。
2. **视图适配**：周线候选观察 30/90 日附近期限，日线候选 7/30 日附近，4h **不选**
   固定期限，只继承事件/波动背景（最近到期日、真实期限 IV 斜率、到期事件窗口）。
3. **固定期限 IV 插值**：只有**两侧真实期限齐备**、**同币种**、**同来源**、
   （25D 类指标）**同 Delta 口径**时按总方差 ``IV²·T`` 插值；无法夹住目标期限时
   ``value=None`` 并显示真实期限，**绝不外推**成 30D/90D。T 取 ``dte/365``
   （日历日年化），与 DTE 夹逼口径一致；插值权重作用在总方差上，目标 T 由同一
   年化基准给出。
4. **``RR25 = IV(call,+0.25) - IV(put,-0.25)``**，符号约定固定并随输出透传；
   Delta 定义未知（调用方声明 unknown、put 侧带正 Delta、Delta 越界、或缺 Delta 又
   不允许模型估计）时 RR25 缺失，**不给方向结论**。本模块恒不产出方向票。
5. **OI 聚合**：先按合约元数据换算到**币本位**（contracts × contract_value ×
   contract_multiplier；缺乘数即不可换算，不默认 1），再按同到期日逐侧求和；逐侧
   缺项**分别**标明（数量与原因）。OI 峰值是**持仓集中**，不是已确认支撑阻力。
6. **Max Pain 只作辅助统计**：无可核验做市商净持仓时，不宣称知道 dealer Gamma 符号或
   对冲方向；本模块不把 Max Pain 当目标、止损或方向依据。
7. **时钟分离**：OI 时钟独立于即时 ticker。Deribit 公开文档把 OI 标为 8 小时延迟，
   在无独立 OI 观测时间时只能标 ``documented_delay_only``；延迟源的 OI 永不获得
   "实时"资格，OI 也永不用于伪实时的 4h 增仓判断（``intraday_change`` 恒为
   ``unavailable``/``not_computed``）。

金额/数量一律 Decimal（换算走 ``option_money``），IV/比率是统计量用 float。
输出不含执行时间，同输入同输出（可回放）。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from math import isfinite, sqrt
from typing import Any, Iterable, Mapping, Sequence

from app.services.btc_derivatives.expiry_policy import classify_expiry, parse_expiry
from app.services.btc_derivatives.max_pain import max_pain
from app.services.btc_derivatives.models import OptionChainRow, OptionQuote
from app.services.btc_derivatives.option_aggregates import (
    complete_total,
    option_aggregates,
    ratio,
)
from app.services.btc_derivatives.option_iv import fraction as iv_fraction
from app.services.btc_derivatives.option_money import amount, multiply, price
from app.services.btc_derivatives.option_price_contract import inverse_expiry
from app.services.btc_derivatives.options_metrics import (
    atm_iv_for_expiry,
    chain_rows_for_expiry,
    model_delta,
)
from app.services.btc_derivatives.skew_contract import compute_skew
from app.services.btc_derivatives.snapshot_clock import clock as parse_clock
from app.services.btc_derivatives.snapshot_clock import latest as latest_clock

OPTIONS_CONTEXT_VERSION = "trading-workspace-options-context-v1"
INTERPOLATION_VERSION = "trading-workspace-total-variance-v1"
OI_AGGREGATE_VERSION = "trading-workspace-option-oi-coin.v1"

# 视图 → 固定期限候选（算法合同 §12）。4h 没有固定期限候选，只继承背景。
VIEW_TERM_FOCUS: dict[str, tuple[int, ...]] = {
    "weekly": (30, 90),
    "daily": (7, 30),
    "h4": (),
}

RR25_CONVENTION = "RR25 = IV(call,+0.25) - IV(put,-0.25)"
DELTA_CONVENTION = "call ∈ [0,+1]，put ∈ [-1,0]；put 侧为正即视为 Delta 定义未知"
DEFAULT_DELTA_TOLERANCE = 0.15

# Deribit 公开文档：book summary 的 open_interest 为 8 小时延迟。
# 这不是"观测时间"，只是文档化的发布滞后；没有独立 OI 时间戳时不得假装知道它。
OI_PUBLICATION_DELAY_SECONDS: dict[str, int] = {"deribit": 8 * 3600}
# OI 被视为"可实时消费"的最大年龄；延迟源永远不满足（见 intraday_change 恒不计算）。
REALTIME_OI_MAX_AGE_SECONDS = 4 * 3600
# 同一批观测里报价时钟与 OI 时钟允许的偏差（超过即标 delayed）。
OI_CLOCK_TOLERANCE_SECONDS = 900
# IV 换算后的合理上限（500% 年化波动）。超过视为单位声明错误，不做任何自动折算。
IV_FRACTION_MAX = 5.0

# 逐侧 OI 缺失原因（逐条透传，便于消费方解释"为什么这一侧没有值"）。
OI_REASON_TEXT = {
    "missing_oi": "该侧未提供 OI 数值（缺值不是 0）",
    "contract_size_unverified": "合约面值/乘数不可核验，无法从合约张数换算币本位",
    "quantity_evidence_conflict": "合约张数换算结果与来源币本位证据冲突",
    "oi_unit_unverified": "OI 单位未知（无法确认是币还是合约张数）",
    "conversion_failed": "合约 → 币本位换算失败",
    "non_btc_currency": "合约非 BTC 计价/结算，不能进入本币本位聚合",
    "conflicting_duplicate": "同一行权价同一侧存在互相矛盾的重复观测",
    "absent_side": "该到期日完全没有这一侧的合约",
}

DEFAULT_WARNINGS = (
    "OI 峰值只表示持仓集中，不是已确认的支撑或阻力。",
    "Max Pain 只是辅助统计，不是价格目标，也不构成交易计划。",
    "无可核验的做市商净持仓，无法断定 dealer Gamma 符号或真实对冲方向。",
    "期权背景只用于风险与波动解释，不生成方向结论。",
)


class OptionsContextError(ValueError):
    """期权背景输入不满足合同（时间不 UTC、级别未知、IV 单位非法等）。"""


# ---------------------------------------------------------------------------
# 输入模型
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OptionLeg:
    """一个期权合约的**单侧**观测（调用方已解包 chain 的 call/put）。

    ``open_interest`` 的单位由 ``oi_unit`` 显式声明，不做启发式猜测：

    - ``"coin"``：已是币本位（BTC），直接参与聚合；
    - ``"contracts"``：合约张数，必须同时给出 ``contract_value`` 与
      ``contract_multiplier`` 才能换算（缺乘数 ⇒ 该侧缺失，不默认 1）；
    - ``"unknown"``：单位未知；仅当提供 ``oi_coin_evidence`` 时才使用该证据。

    ``iv`` 的单位属于**快照**（见 :class:`OptionsSnapshot.iv_unit`），本结构只存原值。
    ``quote_at``（ticker/IV 观测）与 ``oi_at``（OI 观测）是**两个独立时钟**。
    """

    expiry: str
    strike: Decimal
    option_type: str
    iv: float | None = None
    delta: float | None = None
    open_interest: Decimal | None = None
    oi_unit: str = "unknown"
    contract_value: Decimal | None = None
    contract_multiplier: Decimal | None = None
    oi_coin_evidence: Decimal | None = None
    quote_at: datetime | None = None
    oi_at: datetime | None = None
    expires_at: datetime | None = None
    provider: str | None = None
    price_currency: str | None = None

    def __post_init__(self) -> None:
        expiry_date = parse_expiry(self.expiry)
        if expiry_date is None:
            raise OptionsContextError(f"expiry must be YYYY-MM-DD, got {self.expiry!r}")
        kind = str(self.option_type or "").strip().lower()
        if kind not in {"call", "put"}:
            raise OptionsContextError(f"option_type must be call/put, got {self.option_type!r}")
        strike = price(self.strike)
        if strike is None:
            raise OptionsContextError(f"strike must be > 0, got {self.strike!r}")
        if self.oi_unit not in {"coin", "contracts", "unknown"}:
            raise OptionsContextError(
                f"oi_unit must be coin/contracts/unknown, got {self.oi_unit!r}"
            )
        object.__setattr__(self, "expiry", expiry_date.isoformat())
        object.__setattr__(self, "option_type", kind)
        object.__setattr__(self, "strike", strike)
        object.__setattr__(self, "open_interest", amount(self.open_interest))
        object.__setattr__(self, "contract_value", price(self.contract_value))
        object.__setattr__(self, "contract_multiplier", price(self.contract_multiplier))
        object.__setattr__(self, "oi_coin_evidence", amount(self.oi_coin_evidence))
        object.__setattr__(self, "provider", _text(self.provider))
        object.__setattr__(self, "price_currency", _text(self.price_currency))
        object.__setattr__(self, "iv", _finite(self.iv))
        object.__setattr__(self, "delta", _finite(self.delta))
        object.__setattr__(self, "quote_at", parse_clock(self.quote_at))
        object.__setattr__(self, "oi_at", parse_clock(self.oi_at))
        object.__setattr__(self, "expires_at", parse_clock(self.expires_at))


@dataclass(frozen=True, slots=True)
class OptionsSnapshot:
    """派生期权背景的唯一输入（只读：不抓源、不写库、不补历史）。

    ``iv_unit`` 是**来源声明**，不做量级推断：``"fraction"`` 表示快照已是比例
    （``0.62`` = 62%），``"percent"`` 表示原生百分数（``62`` = 62%）。换算后统一
    按比例参与 ATM/25D/插值；换算结果超出 ``(0, 500%]`` 一律视为单位声明错误
    （不会悄悄除以 100 试图救回来）。

    ``delta_basis``：``"provider_signed"``（默认，只接受来源带符号 Delta）、
    ``"model"``（允许用本快照 spot 做模型估计，Delta 来源标注 ``model_estimate``）、
    ``"unknown"``（Delta 定义未知 ⇒ RR25 一律缺失）。
    """

    legs: tuple[OptionLeg, ...]
    spot_price: Decimal | None = None
    iv_unit: str = "fraction"
    price_currency: str | None = None
    provider: str | None = None
    delta_basis: str = "provider_signed"
    underlying: str = "BTC"

    def __post_init__(self) -> None:
        legs = tuple(self.legs)
        if not legs:
            raise OptionsContextError("at least one option leg is required")
        for position, leg in enumerate(legs):
            if not isinstance(leg, OptionLeg):
                raise OptionsContextError(f"legs[{position}] must be OptionLeg")
        if self.iv_unit not in {"fraction", "percent"}:
            raise OptionsContextError(f"iv_unit must be fraction/percent, got {self.iv_unit!r}")
        if self.delta_basis not in {"provider_signed", "model", "unknown"}:
            raise OptionsContextError(
                f"delta_basis must be provider_signed/model/unknown, got {self.delta_basis!r}"
            )
        object.__setattr__(self, "legs", legs)
        object.__setattr__(self, "spot_price", price(self.spot_price))
        object.__setattr__(self, "price_currency", _text(self.price_currency))
        object.__setattr__(self, "provider", _text(self.provider))
        object.__setattr__(self, "underlying", str(self.underlying or "BTC").upper())


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def _get(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, Mapping):
        return row.get(name, default)
    return getattr(row, name, default)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def _rounded(value: float, places: int = 10) -> float:
    """定点舍入并把 ``-0.0`` 归一成 ``0.0``（避免对外发布负零）。"""
    return round(value, places) + 0.0


def _signed_zero_fixed(value: Any) -> float | None:
    """来源算出的对称偏斜可能是 ``-0.0``；对外统一成 ``0.0``（零偏斜不是方向）。"""
    number = _finite(value)
    if number is None:
        return None
    return 0.0 if number == 0 else number


def _bump(counts: dict[str, int], reason: str) -> dict[str, int]:
    counts[reason] = counts.get(reason, 0) + 1
    return counts


# ---------------------------------------------------------------------------
# OI 单位换算（合约张数 → 币本位）
# ---------------------------------------------------------------------------


def _oi_coin(leg: OptionLeg) -> tuple[Decimal | None, str | None]:
    """返回 ``(币本位 OI, 缺失原因)``；无法核验时返回 ``(None, reason)``。

    规则（验收 G-A09「单位换算」）：

    - ``contracts``：``张数 × contract_value × contract_multiplier``；二者任一缺失或
      非正即不可换算（**绝不默认乘数 = 1**）；
    - ``coin``：原值即币本位；
    - ``unknown``：只有来源给出 ``oi_coin_evidence`` 时才采用该证据；
    - 证据与换算结果不一致 ⇒ 冲突，置缺（不选边、不静默取一个）。

    零 OI 是**真实值**（``Decimal(0)`` 原样返回），不是缺失。
    """
    observation = leg.open_interest
    evidence = leg.oi_coin_evidence
    if leg.oi_unit == "contracts":
        if observation is None:
            return None, "missing_oi"
        size = multiply(leg.contract_value, leg.contract_multiplier)
        if size is None or size <= 0:
            return None, "contract_size_unverified"
        coin = multiply(observation, size)
        if coin is None:
            return None, "conversion_failed"
        if evidence is not None and evidence != coin:
            return None, "quantity_evidence_conflict"
        return coin, None
    if leg.oi_unit == "coin":
        if observation is None:
            return None, "missing_oi"
        if evidence is not None and evidence != observation:
            return None, "quantity_evidence_conflict"
        return observation, None
    if evidence is not None:
        if observation is not None and observation != evidence:
            return None, "quantity_evidence_conflict"
        return evidence, None
    return None, "oi_unit_unverified"


def _provider_default_oi_unit(provider: str | None) -> str:
    """无 quantity 证据时的来源合同默认：Deribit BTC 反向期权 1 张 = 1 BTC。

    其它来源（OKX/Bybit 等）的单位必须由合约元数据显式给出；本模块不替它们猜。
    """
    return "coin" if provider == "deribit" else "unknown"


# ---------------------------------------------------------------------------
# 输入适配（dashboard 快照 / OptionChainRow / mapping）
# ---------------------------------------------------------------------------


def legs_from_chain(
    chain: Iterable[Any],
    *,
    provider: str | None = None,
    price_currency: str | None = None,
) -> tuple[list[OptionLeg], list[dict[str, Any]]]:
    """把 chain 行（``OptionChainRow`` 或同形 mapping）解成单侧 leg。

    返回 ``(legs, rejected)``：身份不完整/非法单位的合约进入 ``rejected``（带原因），
    坏值不静默丢弃成 0。
    """
    legs: list[OptionLeg] = []
    rejected: list[dict[str, Any]] = []
    for position, row in enumerate(chain):
        expiry = _text(_get(row, "expiry"))
        strike = _get(row, "strike")
        for side_name in ("call", "put"):
            side = _get(row, side_name)
            if side is None:
                continue
            try:
                leg = _leg_from_side(
                    expiry=expiry,
                    strike=strike,
                    side=side,
                    option_type=side_name,
                    provider=provider,
                    price_currency=price_currency,
                )
            except OptionsContextError as exc:
                rejected.append({"index": position, "side": side_name, "reason": str(exc)})
                continue
            if leg is None:
                rejected.append(
                    {"index": position, "side": side_name, "reason": "missing_identity"}
                )
                continue
            legs.append(leg)
    return legs, rejected


def _leg_from_side(
    *,
    expiry: str | None,
    strike: Any,
    side: Any,
    option_type: str,
    provider: str | None,
    price_currency: str | None,
) -> OptionLeg | None:
    if not expiry:
        return None
    quantity = _get(side, "quantity")
    quantity_currency = _text(_get(quantity, "currency")) if quantity is not None else None
    contract_currency = (
        _text(_get(quantity, "contract_value_currency")) if quantity is not None else None
    )
    observation = amount(_get(side, "open_interest"))
    resolved_provider = _text(_get(side, "provider")) or provider
    # 非 BTC 计价/结算的合约不能进入 BTC 币本位聚合；显式标成"单位未知"而不是猜。
    non_btc = quantity_currency not in {None, "BTC"} or contract_currency not in {None, "BTC"}
    evidence = amount(_get(quantity, "open_interest_coin")) if quantity is not None else None
    contracts = amount(_get(quantity, "open_interest_contracts")) if quantity is not None else None
    contract_value = price(_get(quantity, "contract_value")) if quantity is not None else None
    contract_multiplier = (
        price(_get(quantity, "contract_multiplier")) if quantity is not None else None
    )
    unit = _provider_default_oi_unit(resolved_provider)
    if non_btc:
        unit, evidence, contracts = "unknown", None, None
    elif evidence is not None and observation is not None and evidence == observation:
        # 来源已声明币本位且与观测一致：直接采用，避免二次换算。
        unit = "coin"
    elif contracts is not None and observation is not None and contracts == observation:
        # 观测是合约张数（与 quantity 的 contracts 字段一致）：必须经面值×乘数换算。
        unit = "contracts"
    elif observation is not None and evidence is None and contracts is None:
        unit = unit if unit == "coin" else "unknown"
    return OptionLeg(
        expiry=expiry,
        strike=strike,
        option_type=option_type,
        iv=_get(side, "iv"),
        delta=_get(side, "delta"),
        open_interest=observation,
        oi_unit=unit,
        contract_value=contract_value,
        contract_multiplier=contract_multiplier,
        oi_coin_evidence=evidence,
        quote_at=_get(side, "observed_at") or _get(side, "quote_at"),
        oi_at=_get(quantity, "open_interest_at") if quantity is not None else None,
        expires_at=_get(side, "expires_at"),
        provider=resolved_provider,
        price_currency=_text(_get(side, "price_currency")) or price_currency,
    )


def snapshot_from_dashboard(
    payload: Any,
    *,
    iv_unit: str = "fraction",
    delta_basis: str = "provider_signed",
    provider: str | None = None,
    price_currency: str | None = None,
) -> tuple[OptionsSnapshot, dict[str, Any]]:
    """从已发布衍生品快照（dashboard 响应或其 options 段）派生输入。

    只做字段搬运：不重算 ATM/偏斜/OI，不读库、不抓源。``provider`` 省略时取
    ``data_quality.primary_option_provider``（与既有发布口径一致）。

    **已知输入边界**：已发布的 ``options.chain`` 只含**所选那一个到期日**的完整链
    （逐合约 IV/Delta/OI + quantity 证据齐全）。因此从 dashboard 派生的视图通常
    只有一个真实期限，固定期限插值会如实报 ``not_bracketed`` 并显示该真实期限——
    这正是 A09 要求的"无法夹住就不外推"。要拿到多期限夹逼，调用方应传入
    :class:`OptionsSnapshot`（多到期日 legs），而不是把 ladder 的已聚合结论
    反推成逐合约值：``maturity_ladder`` 只发布各期限的 ATM/偏斜结论与墙位，
    没有逐合约 OI，用它合成 legs 会伪造数量并丢失 Delta 来源口径。
    """
    section = _get(payload, "options")
    if section is None:
        section = payload
    chain = _get(section, "chain") or ()
    data_quality = _get(payload, "data_quality") or _get(section, "data_quality")
    resolved_provider = (
        _text(provider)
        or _text(_get(data_quality, "primary_option_provider"))
        or _text(_get(section, "primary_option_provider"))
    )
    resolved_currency = _text(price_currency) or _text(_get(section, "price_currency"))
    legs, rejected = legs_from_chain(
        chain, provider=resolved_provider, price_currency=resolved_currency
    )
    spot, spot_basis = _snapshot_spot(payload, section, chain, resolved_currency)
    snapshot = OptionsSnapshot(
        legs=tuple(legs),
        spot_price=spot,
        iv_unit=iv_unit,
        price_currency=resolved_currency,
        provider=resolved_provider,
        delta_basis=delta_basis,
    )
    return snapshot, {
        "rejected": rejected,
        "spot_basis": spot_basis,
        "expiries": sorted(
            {
                expiry
                for expiry in (_text(_get(row, "expiry")) for row in chain)
                if expiry is not None
            }
        ),
    }


def _snapshot_spot(
    payload: Any,
    section: Any,
    chain: Iterable[Any],
    price_currency: str | None,
) -> tuple[Decimal | None, str | None]:
    """快照自带现货参考：优先期权 ``index_price`` 中位数，再退回同币种期货价格中位数。

    两条规则都**复用既有发布口径**（``service.build_dashboard`` 的同一顺序），
    不是本模块新造：期权侧只接受与快照报价币种一致的参考价；期货侧只接受
    ``quote_currency ∈ {None, USD}`` 且不是 USDT 计价的 ``binance_futures`` 行。
    找不到就返回 ``(None, None)`` —— ATM 随之标 ``spot_unavailable``，不填 0。
    """
    values: list[Decimal] = []
    for row in chain:
        for side_name in ("call", "put"):
            side = _get(row, side_name)
            if side is None:
                continue
            currency = _text(_get(side, "price_currency"))
            if price_currency is not None and currency is not None and currency != price_currency:
                continue
            reference = price(_get(side, "index_price"))
            if reference is not None:
                values.append(reference)
    if values:
        values.sort()
        return values[len(values) // 2], "median_option_index"
    futures = _get(section, "futures") or _get(payload, "futures")
    for row in _get(futures, "rows") or ():
        if _text(_get(row, "exchange")) == "binance_futures":
            continue
        if _text(_get(row, "quote_currency")) not in {None, "USD"}:
            continue
        reference = price(_get(row, "index_price")) or price(_get(row, "mark_price"))
        if reference is not None:
            values.append(reference)
    if values:
        values.sort()
        return values[len(values) // 2], "median_futures_quote"
    return None, None


# ---------------------------------------------------------------------------
# 单到期日派生（ATM / 25D / OI / Max Pain）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Term:
    expiry: str
    dte: int
    cycle: str
    expires_at: datetime | None
    expires_at_basis: str
    years: float
    provider: str | None
    price_currency: str | None
    atm_iv: float | None
    atm_strike: Decimal | None
    atm_legs: int
    atm_status: str
    atm_reason: str | None
    rr25: float | None
    put_call_skew: float | None
    call_25d_iv: float | None
    put_25d_iv: float | None
    delta_source: str
    delta_band: str | None
    skew_status: str
    skew_reason: str | None
    oi_block: dict[str, Any]
    max_pain_block: dict[str, Any]
    quote_clock: datetime | None
    oi_clock: datetime | None
    oi_clock_basis: str


def _iv_fraction(value: Any, unit: str) -> tuple[float | None, str | None]:
    """显式单位换算；换算后必须落在 ``(0, 500%]``，否则视为单位声明错误。"""
    if value is None:
        return None, "missing_iv"
    converted = iv_fraction(value, unit)
    if converted is None:
        return None, "invalid_iv_input"
    if converted > IV_FRACTION_MAX:
        return None, "iv_out_of_range"
    return converted, None


def _conflict_strikes(legs: Sequence[OptionLeg]) -> set[Decimal]:
    """同一 (行权价, 侧) 的重复观测若互相矛盾，该行权价不可用于 ATM 定价。

    只把**冲突所在行权价**标脏：远处错价不应顺带抹掉近月 ATM 值。
    """
    seen: dict[tuple[Decimal, str], tuple[Any, ...]] = {}
    conflicts: set[Decimal] = set()
    for leg in legs:
        key = (leg.strike, leg.option_type)
        fingerprint = (
            leg.iv,
            leg.delta,
            leg.open_interest,
            leg.oi_unit,
            leg.contract_value,
            leg.contract_multiplier,
            leg.oi_coin_evidence,
        )
        if key in seen and seen[key] != fingerprint:
            conflicts.add(leg.strike)
        seen[key] = fingerprint
    return conflicts


def _delta_sign_problem(legs: Sequence[OptionLeg]) -> str | None:
    """Delta 符号约定不可核验时返回原因，否则 None。

    G-A09「Delta 未知」：只按**固定符号约定**判读（call 0..+1、put -1..0）。
    put 侧带正 Delta 说明来源用的是 |Δ| 或另一种约定——此时 RR25 一律缺失，
    不尝试取反去凑一个方向结论。
    """
    for leg in legs:
        delta = leg.delta
        if delta is None:
            continue
        if leg.option_type == "call" and not 0.0 <= delta <= 1.0:
            return "call_delta_out_of_range"
        if leg.option_type == "put":
            if delta > 0:
                return "put_delta_sign_unverified"
            if delta < -1.0:
                return "put_delta_out_of_range"
    return None


def _build_term(
    expiry: str,
    legs: Sequence[OptionLeg],
    *,
    as_of: datetime,
    snapshot: OptionsSnapshot,
    delta_tolerance: float,
) -> _Term:
    context = classify_expiry(expiry, as_of=as_of.date())
    dte = context.dte or 0
    observed_expiry = next((leg.expires_at for leg in legs if leg.expires_at is not None), None)
    if observed_expiry is not None:
        expires_at, basis = observed_expiry, "observed"
    else:
        # 展示用到期时点：公开合约 08:00 UTC。年化 T 仍用 dte/365（与 DTE 夹逼同源）。
        expires_at, basis = inverse_expiry(expiry), "documented_08_00_utc"
    years = dte / 365 if dte > 0 else 0.0

    provider = next((leg.provider for leg in legs if leg.provider), snapshot.provider)
    currency = next((leg.price_currency for leg in legs if leg.price_currency), None)
    if currency is None:
        currency = snapshot.price_currency

    conflicts = _conflict_strikes(legs)
    quotes: list[OptionQuote] = []
    oi_rejected: dict[str, dict[str, int]] = {"call": {}, "put": {}}
    iv_rejected: dict[str, int] = {}
    reference = price(snapshot.spot_price) if snapshot.spot_price is not None else None
    for leg in legs:
        iv, iv_reason = _iv_fraction(leg.iv, snapshot.iv_unit)
        if iv_reason is not None:
            _bump(iv_rejected, iv_reason)
        coin, reason = _oi_coin(leg)
        if reason is not None:
            _bump(oi_rejected[leg.option_type], reason)
        quotes.append(
            OptionQuote(
                expiry=expiry,
                strike=leg.strike,
                option_type=leg.option_type,
                iv=iv,
                delta=leg.delta,
                open_interest=coin,
                provider=leg.provider or snapshot.provider,
                price_currency=leg.price_currency or currency,
                index_price=reference,
                expires_at=observed_expiry or expires_at,
                observed_at=leg.quote_at,
            )
        )
    for side in ("call", "put"):
        if any(leg.strike in conflicts for leg in legs if leg.option_type == side):
            _bump(oi_rejected[side], "conflicting_duplicate")
    rows = chain_rows_for_expiry(quotes, expiry)

    return _Term(
        expiry=expiry,
        dte=dte,
        cycle=context.cycle,
        expires_at=expires_at,
        expires_at_basis=basis,
        years=years,
        provider=provider,
        price_currency=currency,
        **_term_metrics(
            quotes=quotes,
            rows=rows,
            conflict_strikes=conflicts,
            as_of=as_of,
            snapshot=snapshot,
            legs=legs,
            delta_tolerance=delta_tolerance,
            iv_rejected=iv_rejected,
        ),
        **_term_blocks(
            expiry=expiry,
            quotes=quotes,
            rows=rows,
            legs=legs,
            provider=provider,
            as_of=as_of,
            oi_rejected=oi_rejected,
        ),
        quote_clock=latest_clock([leg.quote_at for leg in legs], as_of=as_of),
        oi_clock=latest_clock([leg.oi_at for leg in legs], as_of=as_of),
        oi_clock_basis="observed"
        if any(leg.oi_at is not None for leg in legs)
        else "documented_delay_only"
        if provider in OI_PUBLICATION_DELAY_SECONDS
        else "unknown",
    )


def _term_metrics(
    *,
    quotes: Sequence[OptionQuote],
    rows: Sequence[OptionChainRow],
    conflict_strikes: set[Decimal],
    as_of: datetime,
    snapshot: OptionsSnapshot,
    legs: Sequence[OptionLeg],
    delta_tolerance: float,
    iv_rejected: Mapping[str, int],
) -> dict[str, Any]:
    """ATM IV 与 25D 偏斜（两者都是**单到期日**口径，不跨期限拼接）。"""
    atm = atm_iv_for_expiry(rows, snapshot.spot_price)
    atm_value = _finite(atm.get("atm_iv"))
    if atm_value is not None and not 0 < atm_value <= IV_FRACTION_MAX:
        atm_value = None
    atm_strike = atm.get("strike")
    atm_status = str(atm.get("status") or "data_insufficient")
    atm_reason: str | None = None
    if atm_value is None and atm_status == "ok":
        atm_status, atm_reason = "data_insufficient", "iv_out_of_range"
    elif atm_status != "ok":
        # 按"为什么没有可用 IV"给原因：单位/量级错误优先于笼统的 no_usable_iv。
        atm_reason = (
            "spot_unavailable"
            if snapshot.spot_price is None
            else next(iter(sorted(iv_rejected)), None) or "no_usable_iv"
        )
    if atm_strike is not None and atm_strike in conflict_strikes:
        atm_value, atm_status, atm_reason = None, "conflicting_duplicates", "conflicting_duplicates"
    atm_legs = sum(
        1
        for row in rows
        if atm_strike is not None and row.strike == atm_strike
        for side in (row.call, row.put)
        if side is not None and _finite(side.iv) is not None
    )

    skew = _term_skew(
        quotes=quotes,
        snapshot=snapshot,
        as_of=as_of,
        legs=legs,
        delta_tolerance=delta_tolerance,
    )
    ok = skew.get("status") == "ok"
    return {
        "atm_iv": atm_value,
        "atm_strike": atm_strike,
        "atm_legs": atm_legs,
        "atm_status": atm_status,
        "atm_reason": atm_reason,
        "rr25": _signed_zero_fixed(skew.get("risk_reversal")) if ok else None,
        "put_call_skew": _signed_zero_fixed(skew.get("put_call_skew")) if ok else None,
        "call_25d_iv": _finite(skew.get("call_iv")) if ok else None,
        "put_25d_iv": _finite(skew.get("put_iv")) if ok else None,
        "delta_source": str(skew.get("delta_source") or "unavailable"),
        "delta_band": skew.get("delta_band") if ok else None,
        "skew_status": str(skew.get("status") or "data_insufficient"),
        "skew_reason": skew.get("reason"),
    }


def _term_skew(
    *,
    quotes: Sequence[OptionQuote],
    snapshot: OptionsSnapshot,
    as_of: datetime,
    legs: Sequence[OptionLeg],
    delta_tolerance: float,
) -> dict[str, Any]:
    """复用已核验的 25D 合同；Delta 定义未知时**不**估计、不输出方向。"""
    if snapshot.delta_basis == "unknown":
        return {
            "status": "data_insufficient",
            "reason": "delta_definition_unknown",
            "delta_source": "unavailable",
            "risk_reversal": None,
            "put_call_skew": None,
        }
    problem = _delta_sign_problem(legs)
    if problem is not None:
        return {
            "status": "data_insufficient",
            "reason": problem,
            "delta_source": "unavailable",
            "risk_reversal": None,
            "put_call_skew": None,
        }
    if snapshot.delta_basis == "model":
        model = model_delta
    else:

        def model(*_args: Any, **_kwargs: Any) -> None:
            """默认不允许模型 Delta：缺 Delta 就是缺，不用其他地方的值补。"""
            return None

    return compute_skew(
        quotes,
        snapshot.spot_price,
        as_of=as_of.date(),
        delta_tolerance=delta_tolerance,
        model=model,
    )


def _max_pain_block(
    *, expiry: str, quotes: Sequence[OptionQuote], rows: Sequence[OptionChainRow]
) -> dict[str, Any]:
    """到期日链上的精确 payout 最小点；只作辅助统计，绝不当作目标价。

    无可核验 OI（缺值/冲突/零）时如实返回 ``data_insufficient``，不补零、不插值。
    """
    pain = max_pain(rows, source_quotes=quotes)
    return {
        "expiry": expiry,
        "strike": pain.get("strike"),
        "total_payout": pain.get("total_payout"),
        "status": pain.get("status"),
        "reason": pain.get("reason"),
        "contract_version": pain.get("contract_version"),
        "role": "auxiliary_statistic",
        "used_as_target": False,
        "warning": "最大痛点只是持仓分布参考，不是价格目标，也不构成交易计划。",
    }


def _term_blocks(
    *,
    expiry: str,
    quotes: Sequence[OptionQuote],
    rows: Sequence[OptionChainRow],
    legs: Sequence[OptionLeg],
    provider: str | None,
    as_of: datetime,
    oi_rejected: Mapping[str, Mapping[str, int]],
) -> dict[str, Any]:
    aggregate = option_aggregates(rows, source_quotes=quotes)
    walls, ratios = aggregate["walls"], aggregate["ratios"]
    # 逐侧 OI 完整度只在 ratios.coverage 里（walls 复用同一份 coverage 对象）。
    coverage = ratios["coverage"]
    side_blocks: dict[str, Any] = {}
    for side in ("call", "put"):
        side_coverage = coverage["open_interest"][side]
        peak_strike = walls.get(f"{side}_wall_strike")
        side_blocks[side] = {
            "total": ratios[f"{side}_oi"],
            "status": side_coverage["status"],
            "reason": side_coverage["reason"],
            "option_count": side_coverage["option_count"],
            "available_count": side_coverage["available_count"],
            "missing_count": side_coverage["option_count"] - side_coverage["available_count"],
            "missing_reasons": dict(oi_rejected.get(side) or {}),
            "peak": {
                "strike": peak_strike,
                "oi": walls.get(f"{side}_wall_oi"),
                "concentration": walls.get(f"{side}_wall_concentration"),
                "role": "position_concentration",
                "is_confirmed_support_resistance": False,
            }
            if peak_strike is not None
            else None,
        }
    oi_clock = latest_clock([leg.oi_at for leg in legs], as_of=as_of)
    delay = OI_PUBLICATION_DELAY_SECONDS.get(provider or "")
    realtime_eligible = _oi_realtime_eligible(provider, oi_clock, as_of)
    change, change_reason = _oi_change_state(provider, oi_clock, realtime_eligible, as_of)
    statuses = {coverage["open_interest"][side]["status"] for side in ("call", "put")}
    return {
        "max_pain_block": _max_pain_block(expiry=expiry, quotes=quotes, rows=rows),
        "oi_block": {
            "version": OI_AGGREGATE_VERSION,
            "unit": "BTC",
            "basis": "coin_after_contract_conversion",
            "call": side_blocks["call"],
            "put": side_blocks["put"],
            "total": complete_total([ratios["call_oi"], ratios["put_oi"]]),
            "put_call_ratio": ratios["put_call_oi_ratio"],
            "coverage_status": "complete"
            if statuses == {"complete"}
            else "partial"
            if statuses - {"unavailable"}
            else "unavailable",
            "missing_sides": [
                side for side in ("call", "put") if side_blocks[side]["status"] != "complete"
            ],
            "peaks": [
                {**side_blocks[side]["peak"], "side": side}
                for side in ("call", "put")
                if side_blocks[side]["peak"] is not None
            ],
            "peak_role": "position_concentration",
            "peak_is_confirmed_support_resistance": False,
            "clock": _iso(oi_clock),
            "clock_basis": "observed"
            if oi_clock is not None
            else "documented_delay_only"
            if delay
            else "unknown",
            "documented_delay_seconds": delay,
            "realtime_eligible": realtime_eligible,
            "intraday_change": change,
            "intraday_change_reason": change_reason,
            "note": "OI 峰值是持仓集中，不是已确认支撑或阻力。",
        },
    }


def _oi_realtime_eligible(provider: str | None, oi_clock: datetime | None, as_of: datetime) -> bool:
    if provider in OI_PUBLICATION_DELAY_SECONDS:
        # 文档化延迟源永不具备"实时"资格，即使带了观测时间。
        return False
    if oi_clock is None:
        return False
    age = (as_of - oi_clock).total_seconds()
    return 0 <= age <= REALTIME_OI_MAX_AGE_SECONDS


def _oi_change_state(
    provider: str | None,
    oi_clock: datetime | None,
    realtime_eligible: bool,
    as_of: datetime,
) -> tuple[str, str]:
    """OI 变化恒不由本模块计算：单快照没有前值，延迟源没有 4h 时间分辨力。"""
    if provider in OI_PUBLICATION_DELAY_SECONDS:
        return "unavailable", "oi_delayed"
    if oi_clock is None:
        return "unavailable", "oi_clock_unknown"
    if oi_clock > as_of:
        return "unavailable", "oi_clock_after_as_of"
    if not realtime_eligible:
        return "unavailable", "oi_stale"
    return "not_computed", "single_snapshot_no_prior_oi"


# ---------------------------------------------------------------------------
# 固定期限插值（总方差 IV²·T）
# ---------------------------------------------------------------------------


def _term_points(terms: Sequence[_Term], attr: str) -> list[dict[str, Any]]:
    points: list[dict[str, Any]] = []
    for term in terms:
        value = getattr(term, attr)
        if value is None or not isfinite(value) or value <= 0 or term.years <= 0:
            continue
        points.append(
            {
                "expiry": term.expiry,
                "dte": term.dte,
                "years": term.years,
                "value": float(value),
                "provider": term.provider,
                "price_currency": term.price_currency,
                "delta_source": term.delta_source if attr != "atm_iv" else None,
            }
        )
    points.sort(key=lambda item: (item["years"], item["expiry"]))
    return points


def _bracket(
    points: Sequence[dict[str, Any]], target_years: float
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    lower = max(
        (item for item in points if item["years"] <= target_years),
        key=lambda item: (item["years"], item["expiry"]),
        default=None,
    )
    upper = min(
        (item for item in points if item["years"] >= target_years),
        key=lambda item: (item["years"], item["expiry"]),
        default=None,
    )
    return lower, upper


def _same_scope(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    *,
    require_delta_basis: bool,
) -> str | None:
    """插值前的口径守卫：同来源、同币种、（25D 类）同 Delta 口径。"""
    if not left.get("provider") or left.get("provider") != right.get("provider"):
        return "provider_mismatch"
    if not left.get("price_currency") or left.get("price_currency") != right.get("price_currency"):
        return "currency_mismatch"
    if require_delta_basis and (
        not left.get("delta_source")
        or left.get("delta_source") == "unavailable"
        or left.get("delta_source") != right.get("delta_source")
    ):
        return "delta_basis_mismatch"
    return None


def _variance_interpolate(
    lower: Mapping[str, Any], upper: Mapping[str, Any], target_years: float
) -> float:
    """总方差 ``IV²·T`` 线性插值；返回目标期限的 IV（比例，未量化）。"""
    t1, t2 = float(lower["years"]), float(upper["years"])
    weight = (target_years - t1) / (t2 - t1)
    total_variance = (1 - weight) * float(lower["value"]) ** 2 * t1 + (
        weight * float(upper["value"]) ** 2 * t2
    )
    return sqrt(total_variance / target_years)


def _fixed_maturity_metric(
    terms: Sequence[_Term],
    target_dte: int,
    attr: str,
    *,
    require_delta_basis: bool = False,
) -> dict[str, Any]:
    """单个指标在目标 DTE 的固定期限值；不能夹住就显示真实期限，绝不外推。"""
    result: dict[str, Any] = {
        "target_dte": target_dte,
        "status": "no_terms",
        "value": None,
        "method": None,
        "year_fraction_basis": "dte/365",
        "extrapolated": False,
        "bracket": [],
        "display": {"mode": "none", "expiry": None, "dte": None, "value": None},
        "reason": "no_usable_real_terms",
        "version": INTERPOLATION_VERSION,
    }
    points = _term_points(terms, attr)
    if not points:
        return result
    target_years = target_dte / 365
    lower, upper = _bracket(points, target_years)
    nearest = min(points, key=lambda item: (abs(item["dte"] - target_dte), item["dte"]))

    def _real(candidate: Mapping[str, Any], reason: str, status: str) -> dict[str, Any]:
        return {
            **result,
            "status": status,
            "bracket": [dict(candidate)],
            "display": {
                "mode": "real_term",
                "expiry": candidate["expiry"],
                "dte": candidate["dte"],
                "value": float(candidate["value"]),
            },
            "reason": reason,
        }

    if lower is not None and upper is not None and lower["expiry"] == upper["expiry"]:
        return {
            **result,
            "status": "exact_real_term",
            "value": float(lower["value"]),
            "method": "real_term",
            "bracket": [dict(lower)],
            "display": {
                "mode": "real_term",
                "expiry": lower["expiry"],
                "dte": lower["dte"],
                "value": float(lower["value"]),
            },
            "reason": None,
        }
    if lower is None:
        # 目标比最近期限还短：不向前外推（短端外推会把波动率结构编出来）。
        return _real(nearest, "target_below_first_real_term", "not_bracketed")
    if upper is None:
        return _real(nearest, "target_beyond_last_real_term", "not_bracketed")
    scope_reason = _same_scope(lower, upper, require_delta_basis=require_delta_basis)
    if scope_reason is not None:
        return _real(nearest, scope_reason, "incomparable_terms")
    value = _variance_interpolate(lower, upper, target_years)
    return {
        **result,
        "status": "interpolated",
        "value": _rounded(value),
        "method": "total_variance",
        "bracket": [dict(lower), dict(upper)],
        "display": {
            "mode": "fixed_maturity",
            "expiry": None,
            "dte": target_dte,
            "value": _rounded(value),
        },
        "reason": None,
    }


def _fixed_maturity_rr25(terms: Sequence[_Term], target_dte: int) -> dict[str, Any]:
    """RR25 的固定期限值：**两条腿各自的 25D IV 先按总方差插值再相减**。

    不直接插值 ``RR`` 本身：RR 是两个不同 Delta 点子波动的价差，方差不可加。
    要求两腿的夹逼期限完全相同、四个锚点 Delta 来源一致，否则缺失（不外推、
    不借另一个期限的偏斜凑数）。
    """
    call = _fixed_maturity_metric(terms, target_dte, "call_25d_iv", require_delta_basis=True)
    put = _fixed_maturity_metric(terms, target_dte, "put_25d_iv", require_delta_basis=True)
    result: dict[str, Any] = {
        "target_dte": target_dte,
        "status": "unavailable",
        "value": None,
        "method": "legwise_total_variance",
        "sign_convention": RR25_CONVENTION,
        "extrapolated": False,
        "legs": {"call": call, "put": put},
        "display": {"mode": "none", "expiry": None, "dte": None, "value": None},
        "reason": "25d_leg_unavailable",
        "version": INTERPOLATION_VERSION,
    }

    call_display, put_display = call["display"], put["display"]
    statuses = {call["status"], put["status"]}
    if "no_terms" in statuses or "incomparable_terms" in statuses:
        # 口径不一致（来源/币种/Delta 基准）时不给任何数：显示真实期限也不做 RR 减法，
        # 否则 "两条不同基准的腿相减" 会被读成一个方向的偏斜。
        reason = next(
            (
                leg["reason"]
                for leg in (call, put)
                if leg["status"] in {"no_terms", "incomparable_terms"} and leg["reason"]
            ),
            "25d_leg_unavailable",
        )
        return {**result, "status": "incomparable_terms", "reason": reason}
    if statuses == {"interpolated"}:
        if [item["expiry"] for item in call["bracket"]] != [
            item["expiry"] for item in put["bracket"]
        ]:
            return {**result, "reason": "leg_bracket_mismatch"}
        sources = {item["delta_source"] for item in (*call["bracket"], *put["bracket"])}
        if len(sources) != 1 or "unavailable" in sources:
            return {**result, "reason": "delta_basis_mismatch"}
        value = _rounded(float(call["value"]) - float(put["value"]))
        return {
            **result,
            "status": "interpolated",
            "value": value,
            "reason": None,
            "bracket": [*call["bracket"], *put["bracket"]],
            "display": {
                "mode": "fixed_maturity",
                "expiry": None,
                "dte": target_dte,
                "value": value,
            },
        }
    if call_display["expiry"] is None or call_display["expiry"] != put_display["expiry"]:
        return {**result, "reason": "leg_bracket_mismatch"}
    real_value = None
    if call_display["value"] is not None and put_display["value"] is not None:
        real_value = _rounded(float(call_display["value"]) - float(put_display["value"]))
    if statuses == {"exact_real_term"} and real_value is not None:
        return {
            **result,
            "status": "exact_real_term",
            "value": real_value,
            "reason": None,
            "display": {
                "mode": "real_term",
                "expiry": call_display["expiry"],
                "dte": call_display["dte"],
                "value": real_value,
            },
        }
    if statuses == {"not_bracketed"}:
        # 无法夹住：显示真实期限的 RR，但固定期限值为 None（不外推）。
        return {
            **result,
            "status": "real_term",
            "value": None,
            "reason": "target_not_bracketed_by_two_terms",
            "display": {
                "mode": "real_term",
                "expiry": call_display["expiry"],
                "dte": call_display["dte"],
                "value": real_value,
            },
        }
    return result


# ---------------------------------------------------------------------------
# 组装
# ---------------------------------------------------------------------------


def _term_payload(term: _Term) -> dict[str, Any]:
    return {
        "expiry": term.expiry,
        "dte": term.dte,
        "cycle": term.cycle,
        "expires_at": _iso(term.expires_at),
        "expires_at_basis": term.expires_at_basis,
        "years": round(term.years, 10),
        "provider": term.provider,
        "price_currency": term.price_currency,
        "atm_iv": {
            "value": term.atm_iv,
            "status": term.atm_status,
            "reason": term.atm_reason,
            "strike": term.atm_strike,
            "legs_used": term.atm_legs,
            "unit": "fraction",
            "definition": "最近行权价 call/put IV 的平均（同一到期日）",
        },
        "skew_25d": {
            "status": term.skew_status,
            "reason": term.skew_reason,
            "rr25": term.rr25,
            "put_call_skew": term.put_call_skew,
            "call_iv": term.call_25d_iv,
            "put_iv": term.put_25d_iv,
            "delta_source": term.delta_source,
            "delta_band": term.delta_band,
            "delta_convention": DELTA_CONVENTION,
            "sign_convention": RR25_CONVENTION,
            "directional_conclusion": None,
        },
        "oi": term.oi_block,
        "max_pain": term.max_pain_block,
        "clocks": {
            "quote": _iso(term.quote_clock),
            "oi": _iso(term.oi_clock),
            "oi_clock_basis": term.oi_clock_basis,
        },
    }


def _clocks_payload(
    terms: Sequence[_Term], *, as_of: datetime, providers: Sequence[str | None]
) -> dict[str, Any]:
    quote_clock = latest_clock([term.quote_clock for term in terms], as_of=as_of)
    oi_clock = latest_clock([term.oi_clock for term in terms], as_of=as_of)
    delays = {
        provider: OI_PUBLICATION_DELAY_SECONDS[provider]
        for provider in providers
        if provider in OI_PUBLICATION_DELAY_SECONDS
    }
    delay = max(delays.values()) if delays else None
    delayed_provider = next(iter(delays), None)
    eligible = _oi_realtime_eligible(delayed_provider, oi_clock, as_of)
    change, change_reason = _oi_change_state(delayed_provider, oi_clock, eligible, as_of)
    if oi_clock is None:
        alignment = "documented_delay" if delay else "unknown"
    elif quote_clock is None:
        alignment = "oi_only"
    else:
        gap = (quote_clock - oi_clock).total_seconds()
        alignment = "aligned" if abs(gap) <= OI_CLOCK_TOLERANCE_SECONDS else "delayed"
    return {
        "as_of": _iso(as_of),
        "quote_clock": _iso(quote_clock),
        "oi_clock": _iso(oi_clock),
        "oi_clock_basis": "observed"
        if oi_clock is not None
        else "documented_delay_only"
        if delay
        else "unknown",
        "oi_alignment": alignment,
        "oi_delay_seconds": delay,
        "oi_delay_providers": delays,
        "oi_realtime_eligible": eligible,
        "intraday_oi_change": change,
        "intraday_oi_change_reason": change_reason,
        "note": (
            "OI 时钟独立于即时 ticker；Deribit 公开文档标 OI 为 8 小时延迟，不得用于 4h 增仓判断。"
        ),
    }


def _term_slope(terms: Sequence[_Term]) -> float | None:
    values = [term.atm_iv for term in terms if term.atm_iv is not None]
    if len(values) < 2:
        return None
    return _rounded(values[-1] - values[0])


def _term_focus(
    *,
    horizon: str,
    terms: Sequence[_Term],
    nearest: Mapping[str, Any] | None,
    clocks: Mapping[str, Any],
) -> dict[str, Any]:
    """视图适配：周线看 30/90D、日线看 7/30D、4h 只继承背景（§12）。"""
    real_terms = [
        {
            "expiry": term.expiry,
            "dte": term.dte,
            "atm_iv": term.atm_iv,
            "rr25": term.rr25,
            "oi_total": term.oi_block["total"],
        }
        for term in terms
    ]
    targets = VIEW_TERM_FOCUS[horizon]
    if not targets:
        hours = (nearest or {}).get("hours_to_expiry")
        return {
            "mode": "inherit_background",
            "horizon": horizon,
            "target_dtes": [],
            "fixed_maturity": [],
            "background": {
                "nearest_expiry": dict(nearest) if nearest else None,
                "real_terms": real_terms,
                "term_slope": _term_slope(terms),
                "expiry_event_within_48h": bool(hours is not None and hours <= 48),
                "intraday_oi_change": clocks.get("intraday_oi_change"),
                "intraday_oi_change_reason": clocks.get("intraday_oi_change_reason"),
                "note": "4h 视图继承事件/波动背景，不选固定期限，也不做实时 OI 增仓判断。",
            },
        }
    return {
        "mode": "fixed_maturity",
        "horizon": horizon,
        "target_dtes": list(targets),
        "fixed_maturity": [
            {
                "target_dte": target,
                "atm_iv": _fixed_maturity_metric(terms, target, "atm_iv"),
                "rr25": _fixed_maturity_rr25(terms, target),
            }
            for target in targets
        ],
        "real_terms": real_terms,
    }


def _nearest_expiry_payload(terms: Sequence[_Term], as_of: datetime) -> dict[str, Any] | None:
    live = [term for term in terms if term.dte > 0]
    if not live:
        return None
    term = min(live, key=lambda item: (item.dte, item.expiry))
    hours = None
    if term.expires_at is not None and term.expires_at.tzinfo is not None:
        hours = max(0.0, (term.expires_at - as_of).total_seconds() / 3600)
    return {
        "expiry": term.expiry,
        "dte": term.dte,
        "expires_at": _iso(term.expires_at),
        "expires_at_basis": term.expires_at_basis,
        "hours_to_expiry": round(hours, 3) if hours is not None else None,
        "atm_iv": term.atm_iv,
    }


def _resolve_input(
    snapshot: OptionsSnapshot | Mapping[str, Any] | Any,
    *,
    as_of: datetime | str | None,
    delta_basis: str | None,
) -> tuple[OptionsSnapshot, datetime, dict[str, Any]]:
    if isinstance(snapshot, OptionsSnapshot):
        if delta_basis is not None and delta_basis != snapshot.delta_basis:
            # 调用方显式覆盖 Delta 口径：重建快照（derive 层仍只读，不改调用方对象）。
            snapshot = replace(snapshot, delta_basis=delta_basis)
        return snapshot, _require_as_of(as_of), {"source": "options_snapshot", "rejected": []}
    adapted, meta = snapshot_from_dashboard(snapshot, delta_basis=delta_basis or "provider_signed")
    resolved_as_of = as_of or _get(snapshot, "data_timestamp") or _get(snapshot, "generated_at")
    return adapted, _require_as_of(resolved_as_of), {"source": "derivatives_dashboard", **meta}


def _require_as_of(value: Any) -> datetime:
    at = parse_clock(value)
    if at is None:
        raise OptionsContextError(
            "as_of must be a timezone-aware UTC datetime (naive/local time is rejected)"
        )
    return at


def build_options_context(
    snapshot: OptionsSnapshot | Mapping[str, Any] | Any,
    *,
    horizon: str,
    as_of: datetime | str | None = None,
    delta_tolerance: float = DEFAULT_DELTA_TOLERANCE,
    delta_basis: str | None = None,
) -> dict[str, Any]:
    """派生工作区期权背景（A09）。纯函数：不抓源、不写库、不含执行时间。

    ``snapshot`` 可以是 :class:`OptionsSnapshot`，也可以是已发布衍生品 dashboard
    响应（或其 ``options`` 段）——后者只做字段搬运并复用同一套派生。``horizon``
    只接受 ``weekly`` / ``daily`` / ``h4``（与 profiles 的交易级别一致）。
    """
    if horizon not in VIEW_TERM_FOCUS:
        raise OptionsContextError(
            f"horizon must be one of {sorted(VIEW_TERM_FOCUS)}, got {horizon!r}"
        )
    resolved, at, meta = _resolve_input(snapshot, as_of=as_of, delta_basis=delta_basis)
    grouped: dict[str, list[OptionLeg]] = {}
    for leg in resolved.legs:
        grouped.setdefault(leg.expiry, []).append(leg)
    terms = [
        _build_term(expiry, legs, as_of=at, snapshot=resolved, delta_tolerance=delta_tolerance)
        for expiry, legs in sorted(grouped.items())
    ]
    live_terms = [term for term in terms if term.dte > 0]
    expired_terms = [
        {"expiry": term.expiry, "dte": term.dte, "reason": "expired"}
        for term in terms
        if term.dte <= 0
    ]

    payload_terms = [_term_payload(term) for term in live_terms]
    # 到期日 OI 份额：只在所有期限总额都可核验时给出（缺一侧不得分母造假）。
    grand_total = complete_total(term.oi_block["total"] for term in live_terms)
    for payload, term in zip(payload_terms, live_terms, strict=True):
        payload["oi"]["term_share"] = ratio(term.oi_block["total"], grand_total)

    currencies = {term.price_currency for term in live_terms if term.price_currency}
    providers = sorted({term.provider for term in live_terms if term.provider}, key=str)
    nearest = _nearest_expiry_payload(live_terms, at)
    clocks = _clocks_payload(live_terms, as_of=at, providers=[term.provider for term in live_terms])
    term_focus = _term_focus(horizon=horizon, terms=live_terms, nearest=nearest, clocks=clocks)
    coverage = _coverage(live_terms, meta, expired_terms, currencies, term_focus=term_focus)
    return {
        "context_version": OPTIONS_CONTEXT_VERSION,
        "interpolation_version": INTERPOLATION_VERSION,
        "oi_aggregate_version": OI_AGGREGATE_VERSION,
        "underlying": resolved.underlying,
        "horizon": horizon,
        "as_of": _iso(at),
        "snapshot_state": coverage["status"],
        "spot_price": resolved.spot_price,
        "spot_basis": (meta.get("spot_basis") or "input") if resolved.spot_price else "unavailable",
        "price_currency": _single(currencies),
        "currency_mixed": len(currencies) > 1,
        "providers": providers,
        "iv_unit": {
            "input": resolved.iv_unit,
            "normalized": "fraction",
            "conversion": "explicit_declaration_only",
        },
        "delta_basis": resolved.delta_basis,
        "delta_tolerance": delta_tolerance,
        "terms": payload_terms,
        "nearest_expiry": nearest,
        "term_focus": term_focus,
        "oi_summary": _oi_summary(live_terms, clocks, as_of=at, currency=_single(currencies)),
        "clocks": clocks,
        "auxiliary": {
            "max_pain": {
                "role": "auxiliary_statistic",
                "used_as_target": False,
                "by_expiry": [
                    {
                        "expiry": payload["expiry"],
                        "strike": payload["max_pain"]["strike"],
                        "status": payload["max_pain"]["status"],
                        "reason": payload["max_pain"]["reason"],
                    }
                    for payload in payload_terms
                ],
                "note": "Max Pain 只是持仓分布参考，不是价格目标。",
            },
            "dealer_positioning": {
                "status": "unknown",
                "gamma_sign": None,
                "hedge_direction": None,
                "reason": "no_verified_dealer_net_position",
                "note": "无可核验做市商净持仓，不能断定 Gamma 符号或对冲方向。",
            },
        },
        "directional_conclusion": None,
        "coverage": coverage,
        "warnings": _warnings(live_terms, currencies, clocks),
        "inputs": {
            "leg_count": len(resolved.legs),
            "expiry_count": len(terms),
            "term_expiries": [term.expiry for term in terms],
            "rejected_legs": meta.get("rejected") or [],
            "source": meta.get("source"),
        },
    }


def _single(values: Iterable[str]) -> str | None:
    items = sorted({value for value in values if value})
    return items[0] if len(items) == 1 else None


def _oi_summary(
    terms: Sequence[_Term],
    clocks: Mapping[str, Any],
    *,
    as_of: datetime,
    currency: str | None,
) -> dict[str, Any]:
    call_total = complete_total(term.oi_block["call"]["total"] for term in terms)
    put_total = complete_total(term.oi_block["put"]["total"] for term in terms)
    missing_sides = [
        f"{term.expiry}:{side}"
        for term in terms
        for side in ("call", "put")
        if term.oi_block[side]["status"] != "complete"
    ]
    return {
        "unit": "BTC",
        "basis": "coin_after_contract_conversion",
        "option_currency": currency,
        "call_total": call_total,
        "put_total": put_total,
        "total": complete_total([call_total, put_total]),
        "put_call_ratio": ratio(put_total, call_total),
        "expiry_count": len(terms),
        "by_expiry": [
            {
                "expiry": term.expiry,
                "dte": term.dte,
                "call": term.oi_block["call"]["total"],
                "put": term.oi_block["put"]["total"],
                "total": term.oi_block["total"],
                "share": term.oi_block.get("term_share"),
            }
            for term in terms
        ],
        "missing_sides": missing_sides,
        "coverage_status": "complete"
        if terms and not missing_sides
        else "partial"
        if terms
        else "unavailable",
        "missing_reasons": {
            f"{term.expiry}:{side}": term.oi_block[side]["missing_reasons"]
            for term in terms
            for side in ("call", "put")
            if term.oi_block[side]["missing_reasons"]
        },
        "clock": clocks.get("oi_clock"),
        "clock_basis": clocks.get("oi_clock_basis"),
        "intraday_change": clocks.get("intraday_oi_change"),
        "intraday_change_reason": clocks.get("intraday_oi_change_reason"),
        "as_of": _iso(as_of),
        "is_confirmed_support_resistance": False,
        "note": "逐侧缺项分别标明；OI 峰值是持仓集中，不是已确认支撑或阻力。",
    }


def _coverage(
    terms: Sequence[_Term],
    meta: Mapping[str, Any],
    expired: Sequence[Mapping[str, Any]],
    currencies: set[str],
    *,
    term_focus: Mapping[str, Any],
) -> dict[str, Any]:
    # 固定期限可用性是独立缺口：基础链完整 ≠ 目标期限能被夹住。
    fixed_blocks = list(term_focus.get("fixed_maturity") or ())
    fixed_missing = [
        f"fixed_maturity:{block['target_dte']}d:"
        f"{metric}:{block[metric]['reason'] or block[metric]['status']}"
        for block in fixed_blocks
        for metric in ("atm_iv", "rr25")
        if block[metric]["value"] is None
    ]
    missing: list[str] = []
    for term in terms:
        if term.atm_iv is None:
            missing.append(f"atm_iv:{term.expiry}:{term.atm_reason or term.atm_status}")
        if term.rr25 is None:
            missing.append(f"rr25:{term.expiry}:{term.skew_reason or term.skew_status}")
        for side in ("call", "put"):
            block = term.oi_block[side]
            if block["status"] != "complete":
                missing.append(f"oi:{term.expiry}:{side}:{block['reason'] or 'partial'}")
    if not terms:
        status = "data_insufficient"
    elif missing:
        status = "partial"
    else:
        status = "ok"
    return {
        "status": status,
        "term_count": len(terms),
        "missing": missing,
        "fixed_maturity_missing": fixed_missing,
        "fixed_maturity_available": bool(fixed_blocks) and bool(fixed_blocks) and not fixed_missing,
        "expired_terms": list(expired),
        "rejected_legs": meta.get("rejected") or [],
        "currency_mixed": len(currencies) > 1,
        "has_atm_iv": any(term.atm_iv is not None for term in terms),
        "has_rr25": any(term.rr25 is not None for term in terms),
        "has_oi": any(term.oi_block["total"] is not None for term in terms),
    }


def _warnings(terms: Sequence[_Term], currencies: set[str], clocks: Mapping[str, Any]) -> list[str]:
    warnings = list(DEFAULT_WARNINGS)
    if len(currencies) > 1:
        warnings.append("快照内出现多种报价币种，固定期限插值被禁用（不可比）。")
    if terms and all(term.atm_iv is None for term in terms):
        warnings.append("没有任何到期日的 ATM IV 可核验，固定期限 IV 全部缺失。")
    if clocks.get("oi_delay_seconds"):
        warnings.append(
            f"OI 来源文档标注 {int(clocks['oi_delay_seconds']) // 3600} 小时延迟，"
            "OI 不得用于 4h 增仓判断。"
        )
    if clocks.get("oi_clock") is None and clocks.get("oi_clock_basis") == "documented_delay_only":
        warnings.append("OI 无独立观测时钟，只能按来源文档推断滞后，不能当作实时。")
    return warnings


__all__ = [
    "DEFAULT_DELTA_TOLERANCE",
    "DELTA_CONVENTION",
    "INTERPOLATION_VERSION",
    "OI_AGGREGATE_VERSION",
    "OI_PUBLICATION_DELAY_SECONDS",
    "OI_REASON_TEXT",
    "OPTIONS_CONTEXT_VERSION",
    "RR25_CONVENTION",
    "VIEW_TERM_FOCUS",
    "OptionLeg",
    "OptionsContextError",
    "OptionsSnapshot",
    "build_options_context",
    "legs_from_chain",
    "snapshot_from_dashboard",
]
