from __future__ import annotations

from dataclasses import dataclass
from decimal import (
    ROUND_CEILING,
    ROUND_FLOOR,
    ROUND_HALF_EVEN,
    Decimal,
    InvalidOperation,
    localcontext,
)
from enum import Enum
from functools import wraps
from typing import Any, Literal

from app.schemas.etf_simulation import DEFAULT_TARGET_WEIGHTS
from app.services.ashare_etf_costs import estimate_order

EXECUTION_CALCULATION_VERSION = "etf-execution-decimal-cent-v2"


class PlanMode(str, Enum):
    MONTHLY_DCA = "monthly_dca"
    QUARTERLY_REBALANCE = "quarterly_rebalance"


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"


class EtfState(str, Enum):
    """组合管理状态,不是多空判断。

    - 状态色由 state 决定,不绑定涨跌正负。
    - after_deviation < 0 表示低配,after_deviation > 0 表示超配。
    """

    ON_TARGET = "ON_TARGET"
    UNDERWEIGHT = "UNDERWEIGHT"
    OVERWEIGHT = "OVERWEIGHT"
    BUY_PLANNED = "BUY_PLANNED"
    SELL_PLANNED = "SELL_PLANNED"
    NO_ADD = "NO_ADD"
    LOT_BLOCKED = "LOT_BLOCKED"
    CASH_LEFT = "CASH_LEFT"
    DATA_STALE = "DATA_STALE"
    INPUT_MISSING = "INPUT_MISSING"


def _decimal(value: Decimal | str | int | float) -> Decimal:
    """Preserve decimal input and reject non-finite values before money arithmetic."""
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("invalid_decimal_value") from exc
    if not result.is_finite():
        raise ValueError("nonfinite_decimal_value")
    return result


def _financial_precision(function):
    """Keep input precision while calculating gross, fees, and cash balances."""

    @wraps(function)
    def wrapped(*args, **kwargs):
        with localcontext() as context:
            context.prec = 64
            return function(*args, **kwargs)

    return wrapped


def classify_etf_state(
    *,
    current_weight: float | None,
    target_weight: float | None,
    after_weight: float | None,
    after_deviation: float | None,
    planned_side: str = "NONE",
    planned_shares: int = 0,
    tolerance_pct: float = 0.02,
    is_data_stale: bool = False,
) -> EtfState:
    """Return the single dominant portfolio-management state for one ETF row.

    优先级(高→低):INPUT_MISSING → DATA_STALE → SELL_PLANNED → BUY_PLANNED
    → LOT_BLOCKED → ON_TARGET → UNDERWEIGHT → OVERWEIGHT → NO_ADD
    """
    if any(
        value is None for value in (current_weight, target_weight, after_weight, after_deviation)
    ):
        return EtfState.INPUT_MISSING
    if is_data_stale:
        return EtfState.DATA_STALE

    side = str(planned_side or "NONE").upper()
    shares = int(planned_shares or 0)
    if side == "SELL" and shares > 0:
        return EtfState.SELL_PLANNED
    if side == "BUY" and shares > 0:
        return EtfState.BUY_PLANNED

    deviation = float(after_deviation)
    tolerance = abs(float(tolerance_pct))
    if abs(deviation) <= tolerance:
        return EtfState.ON_TARGET
    if deviation < -tolerance:
        return EtfState.UNDERWEIGHT
    if deviation > tolerance:
        return EtfState.OVERWEIGHT
    return EtfState.NO_ADD


@dataclass(frozen=True)
class ETFDefinition:
    symbol: str
    code: str
    name: str
    bucket: Literal["HALO", "CASHFLOW"]
    role: str
    # HALO-internal weight (Decimal config value — it scales into money
    # target values); cashflow is funded by contribution ratio instead.
    target_weight: Decimal | None


ETF_UNIVERSE: tuple[ETFDefinition, ...] = (
    ETFDefinition(
        "563010.SH",
        "563010",
        "电信ETF",
        "HALO",
        "防御红利 / 数字基础设施",
        DEFAULT_TARGET_WEIGHTS["563010"],
    ),
    ETFDefinition(
        "512660.SH",
        "512660",
        "军工ETF",
        "HALO",
        "事件驱动 / 高弹性进攻",
        DEFAULT_TARGET_WEIGHTS["512660"],
    ),
    ETFDefinition(
        "516950.SH",
        "516950",
        "基建ETF",
        "HALO",
        "稳增长 / 政策驱动",
        DEFAULT_TARGET_WEIGHTS["516950"],
    ),
    ETFDefinition(
        "512400.SH",
        "512400",
        "有色金属ETF",
        "HALO",
        "资源周期 / 高波动进攻",
        DEFAULT_TARGET_WEIGHTS["512400"],
    ),
    ETFDefinition(
        "159930.SZ",
        "159930",
        "能源ETF",
        "HALO",
        "资源周期 / 红利周期",
        DEFAULT_TARGET_WEIGHTS["159930"],
    ),
    ETFDefinition(
        "561560.SH",
        "561560",
        "电力ETF",
        "HALO",
        "公用事业 / 稳定现金流",
        DEFAULT_TARGET_WEIGHTS["561560"],
    ),
    ETFDefinition("159201.SZ", "159201", "现金流ETF", "CASHFLOW", "防御底仓 / 现金流因子", None),
)

# Scope separation: HALO sleeve drives the rotation optimizer; Cashflow ETF
# follows the strategy's investment frequency and must never enter it. The legacy
# ETF_UNIVERSE alias is kept for callers that still need the 7-symbol quote
# catalog.
HALO_ROTATION_UNIVERSE: tuple[ETFDefinition, ...] = tuple(
    item for item in ETF_UNIVERSE if item.bucket == "HALO"
)
CASHFLOW_ETF: ETFDefinition = next(item for item in ETF_UNIVERSE if item.bucket == "CASHFLOW")
QUOTE_UNIVERSE: tuple[ETFDefinition, ...] = ETF_UNIVERSE

ETF_BY_SYMBOL = {item.symbol: item for item in QUOTE_UNIVERSE}
ETF_BY_CODE = {item.code: item for item in QUOTE_UNIVERSE}
TARGET_WEIGHTS = {item.symbol: item.target_weight for item in HALO_ROTATION_UNIVERSE}

CASHFLOW_SYMBOL: str = CASHFLOW_ETF.symbol
HALO_SYMBOLS: frozenset[str] = frozenset(item.symbol for item in HALO_ROTATION_UNIVERSE)
HALO_DEFINITION_BY_SYMBOL: dict[str, ETFDefinition] = {
    item.symbol: item for item in HALO_ROTATION_UNIVERSE
}

# The simulator and execution planner share one HALO-internal target map.
# Weights are Decimal config values end-to-end: they scale into money target
# values (weight × portfolio value), so no float conversion happens on the
# way. Only dimensionless weight DISPLAY (``target_weight``/``before_weight``
# plan fields) is rounded to float via ``_round_pct`` at the JSON boundary.
HALO_TARGET_WEIGHTS: dict[str, Decimal] = {
    item.symbol: DEFAULT_TARGET_WEIGHTS[item.code] for item in HALO_ROTATION_UNIVERSE
}
HALO_TARGET_WEIGHTS_DEFAULT: dict[str, Decimal] = dict(HALO_TARGET_WEIGHTS)


@dataclass(frozen=True)
class ETFPosition:
    symbol: str
    shares: int
    cost_price: Decimal
    current_price: Decimal

    def __post_init__(self) -> None:
        object.__setattr__(self, "cost_price", _decimal(self.cost_price))
        object.__setattr__(self, "current_price", _decimal(self.current_price))

    @property
    def definition(self) -> ETFDefinition:
        return ETF_BY_SYMBOL[self.symbol]

    @property
    def market_value(self) -> Decimal:
        return self.shares * self.current_price

    @property
    def cost_value(self) -> Decimal:
        return self.shares * self.cost_price

    @property
    def pnl_amount(self) -> Decimal:
        return self.market_value - self.cost_value

    @property
    def pnl_pct(self) -> float | None:
        if self.cost_price <= 0:
            return None
        return float(self.current_price / self.cost_price - Decimal("1"))


@dataclass(frozen=True)
class RebalanceConfig:
    mode: PlanMode
    cash_to_invest: Decimal
    lot_size: int = 100
    tolerance_pct: float = 0.02
    hard_tolerance_pct: float = 0.05
    min_trade_amount: Decimal = Decimal("0")
    fee_rate: Decimal = Decimal("0")
    min_fee: Decimal = Decimal("0")
    slippage_rate: Decimal = Decimal("0")
    turnover_penalty: float = 0.01
    trade_count_penalty: float = 0.0002
    cash_deviation_penalty: float = 0.35
    max_iterations: int = 500
    max_target_window_lots: int = 3
    avoid_loss_sell_inside_hard_band: bool = True

    def __post_init__(self) -> None:
        for name in ("cash_to_invest", "min_trade_amount", "fee_rate", "min_fee", "slippage_rate"):
            object.__setattr__(self, name, _decimal(getattr(self, name)))


@dataclass(frozen=True)
class CandidateAction:
    side: Side
    position: ETFPosition
    shares: int
    cash_delta: Decimal
    fee: Decimal


def normalize_etf_symbol(value: str | None) -> str:
    raw = str(value or "").strip().upper()
    if not raw:
        raise ValueError("symbol_or_code_required")
    code = raw.split(".", 1)[0]
    if raw in ETF_BY_SYMBOL:
        return raw
    if code in ETF_BY_CODE:
        return ETF_BY_CODE[code].symbol
    raise ValueError(f"unsupported_etf:{raw}")


def _round_money(value: Decimal | str | int | float) -> Decimal:
    # Rounding rule (舍入规则): money display is quantized to currency cents
    # with ROUND_HALF_EVEN (banker's rounding) — the exact rule
    # ``estimate_order`` settles with — so displayed amounts and settled
    # cash agree to the cent with no reconciliation gap.
    return _decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)


def _round_pct(value: float) -> float:
    # Display-only rounding of dimensionless ratios (weights, deviations,
    # pnl_pct) to 6 decimal places; the +1e-12 absorbs binary-float noise
    # (0.02 would otherwise print as 0.019999...). Never used in money math.
    return round(float(value) + 1e-12, 6)


def _fmt_pct(value: float) -> str:
    return f"{value * 100:.2f}%"


@_financial_precision
def _buy_cash_cost(shares: int, price: Decimal, config: RebalanceConfig) -> tuple[Decimal, Decimal]:
    _, fee, _, total = estimate_order(
        shares, price, config.fee_rate, config.min_fee, config.slippage_rate, side="BUY"
    )
    return total, fee


@_financial_precision
def _sell_cash_proceeds(
    shares: int,
    price: Decimal,
    config: RebalanceConfig,
) -> tuple[Decimal, Decimal]:
    _, fee, _, total = estimate_order(
        shares, price, config.fee_rate, config.min_fee, config.slippage_rate, side="SELL"
    )
    return total, fee


def _portfolio_value(
    positions: list[ETFPosition],
    shares_by_symbol: dict[str, int],
    cash: Decimal,
) -> Decimal:
    return _decimal(cash) + sum(
        (shares_by_symbol[p.symbol] * p.current_price for p in positions), Decimal("0")
    )


def _weight_float(target_weights: dict[str, Decimal], symbol: str) -> float:
    """Float view of one target weight for dimensionless deviation display.

    Weights stay ``Decimal`` where they scale into money (target value =
    weight x portfolio value); only the ratio statistics shown in
    rows/orders are computed in float.
    """
    return float(target_weights.get(symbol, Decimal("0")))


def _target_cash_weight(target_weights: dict[str, Decimal]) -> float:
    # Dimensionless residual weight; computed in Decimal, displayed as float.
    residual = Decimal("1") - sum(target_weights.values(), Decimal("0"))
    return float(max(Decimal("0"), residual))


def _weights(
    positions: list[ETFPosition],
    shares_by_symbol: dict[str, int],
    cash: Decimal,
) -> dict[str, float]:
    total = _portfolio_value(positions, shares_by_symbol, cash)
    if total <= 0:
        return {p.symbol: 0.0 for p in positions}
    return {
        p.symbol: float(shares_by_symbol[p.symbol] * p.current_price / total) for p in positions
    }


def _deviation_summary(
    positions: list[ETFPosition],
    shares_by_symbol: dict[str, int],
    cash: Decimal,
    target_weights: dict[str, Decimal],
) -> dict[str, float]:
    weights = _weights(positions, shares_by_symbol, cash)
    deviations = [
        weights[position.symbol] - _weight_float(target_weights, position.symbol)
        for position in positions
    ]
    total = _portfolio_value(positions, shares_by_symbol, cash)
    cash_weight = float(_decimal(cash) / total) if total > 0 else 0.0
    return {
        "total_abs_deviation": sum(abs(item) for item in deviations),
        "max_abs_deviation": max((abs(item) for item in deviations), default=0.0),
        "cash_weight": cash_weight,
        "cash_deviation": cash_weight - _target_cash_weight(target_weights),
    }


def _objective(
    positions: list[ETFPosition],
    shares_by_symbol: dict[str, int],
    cash: Decimal,
    turnover_amount: Decimal,
    trade_count: int,
    config: RebalanceConfig,
    target_weights: dict[str, Decimal],
) -> float:
    summary = _deviation_summary(positions, shares_by_symbol, cash, target_weights)
    total = _portfolio_value(positions, shares_by_symbol, cash)
    turnover_weight = float(turnover_amount / total) if total > 0 else 0.0
    return (
        summary["total_abs_deviation"]
        + 0.55 * summary["max_abs_deviation"]
        + config.cash_deviation_penalty * abs(summary["cash_deviation"])
        + config.turnover_penalty * turnover_weight
        + config.trade_count_penalty * trade_count
    )


def _lot_candidates_around_gap(gap_lots: int, max_lots: int, window: int) -> list[int]:
    if max_lots <= 0:
        return []
    candidates: set[int] = {1, max_lots}
    if gap_lots > 0:
        for delta in range(-window, window + 1):
            candidates.add(gap_lots + delta)
        candidates.add(max(1, gap_lots // 2))
        candidates.add(min(max_lots, gap_lots * 2))
    power = 1
    while power <= max_lots:
        candidates.add(power)
        power *= 2
    return sorted(item for item in candidates if 1 <= item <= max_lots)


@_financial_precision
def _max_affordable_buy_lots(
    cash: Decimal,
    price: Decimal,
    config: RebalanceConfig,
    *,
    prior_order_shares: int = 0,
) -> int:
    cash = _decimal(cash)
    previous_cost, _ = _buy_cash_cost(prior_order_shares, price, config)
    budget = cash + previous_cost
    gross_per_lot = config.lot_size * price
    # One visible order pays its minimum commission once. Find the largest
    # aggregate order affordable with the existing order cost and remaining cash.
    # Every probe settles in cents through _buy_cash_cost, so the affordability
    # boundary is exact Decimal comparison — no float slop at the last lot.
    low = prior_order_shares // config.lot_size
    high = max(
        low,
        int(((budget + Decimal("0.01")) / gross_per_lot).to_integral_value(rounding=ROUND_FLOOR))
        + 2,
    )
    while low < high:
        middle = (low + high + 1) // 2
        amount, _ = _buy_cash_cost(middle * config.lot_size, price, config)
        if amount <= budget:
            low = middle
        else:
            high = middle - 1
    return low - prior_order_shares // config.lot_size


def _candidate_buy_sizes(
    position: ETFPosition,
    shares: dict[str, int],
    cash: Decimal,
    positions: list[ETFPosition],
    config: RebalanceConfig,
    target_weights: dict[str, Decimal],
    *,
    prior_order_shares: int = 0,
) -> list[int]:
    cash = _decimal(cash)
    previous_cost, _ = _buy_cash_cost(prior_order_shares, position.current_price, config)
    gross_per_lot = config.lot_size * position.current_price
    max_lots = _max_affordable_buy_lots(
        cash, position.current_price, config, prior_order_shares=prior_order_shares
    )
    if max_lots <= 0:
        return []
    total = _portfolio_value(positions, shares, cash)
    current_value = shares[position.symbol] * position.current_price
    # Money target value: Decimal weight x Decimal portfolio value.
    target_value = _decimal(target_weights.get(position.symbol, Decimal("0"))) * total
    gap_value = max(Decimal("0"), target_value - current_value)
    if gap_value <= 0:
        gap_lots = 1
    else:
        gap_lots = int((gap_value / gross_per_lot).to_integral_value(rounding=ROUND_CEILING))
    minimum_lots = int(
        (config.min_trade_amount / gross_per_lot).to_integral_value(rounding=ROUND_CEILING)
    )
    lots = set(_lot_candidates_around_gap(gap_lots, max_lots, config.max_target_window_lots))
    lots.update(
        _lot_candidates_around_gap(
            max(1, minimum_lots - prior_order_shares // config.lot_size),
            max_lots,
            config.max_target_window_lots,
        )
    )
    valid = []
    for item in sorted(lots):
        amount, _ = _buy_cash_cost(
            prior_order_shares + item * config.lot_size, position.current_price, config
        )
        extra_cost = amount - previous_cost
        if amount >= config.min_trade_amount and Decimal("0") < extra_cost <= cash:
            valid.append(item * config.lot_size)
    return valid


def _candidate_sell_sizes(
    position: ETFPosition,
    shares: dict[str, int],
    cash: Decimal,
    positions: list[ETFPosition],
    config: RebalanceConfig,
    target_weights: dict[str, Decimal],
    *,
    prior_order_shares: int = 0,
) -> list[int]:
    held = shares[position.symbol]
    max_lots = held // config.lot_size
    if max_lots <= 0:
        return []
    total = _portfolio_value(positions, shares, cash)
    current_value = held * position.current_price
    # Money target value: Decimal weight x Decimal portfolio value.
    target_value = _decimal(target_weights.get(position.symbol, Decimal("0"))) * total
    excess_value = max(Decimal("0"), current_value - target_value)
    if excess_value <= 0:
        gap_lots = 1
    else:
        gap_lots = int(
            (excess_value / (config.lot_size * position.current_price)).to_integral_value(
                rounding=ROUND_FLOOR
            )
        )
    valid: list[int] = []
    for lots in _lot_candidates_around_gap(gap_lots, max_lots, config.max_target_window_lots):
        size = lots * config.lot_size
        proceeds, _ = _sell_cash_proceeds(prior_order_shares + size, position.current_price, config)
        if proceeds > 0 and proceeds >= config.min_trade_amount:
            valid.append(size)
    return sorted(set(valid))


def _candidate_actions(
    positions: list[ETFPosition],
    shares: dict[str, int],
    initial_shares: dict[str, int],
    cash: Decimal,
    config: RebalanceConfig,
    target_weights: dict[str, Decimal],
) -> list[CandidateAction]:
    current_weights = _weights(positions, shares, cash)
    candidates: list[CandidateAction] = []
    for position in positions:
        before_dev = current_weights[position.symbol] - _weight_float(
            target_weights, position.symbol
        )
        net_order = shares[position.symbol] - initial_shares[position.symbol]

        if before_dev <= config.tolerance_pct and net_order >= 0:
            for buy_shares in _candidate_buy_sizes(
                position,
                shares,
                cash,
                positions,
                config,
                target_weights,
                prior_order_shares=net_order,
            ):
                previous_cost, previous_fee = _buy_cash_cost(
                    net_order, position.current_price, config
                )
                total_cost, total_fee = _buy_cash_cost(
                    net_order + buy_shares, position.current_price, config
                )
                cost, fee = total_cost - previous_cost, total_fee - previous_fee
                if Decimal("0") < cost <= cash:
                    candidates.append(CandidateAction(Side.BUY, position, buy_shares, -cost, fee))

        if config.mode != PlanMode.QUARTERLY_REBALANCE or net_order > 0:
            continue
        if before_dev <= config.tolerance_pct:
            continue
        pnl = position.pnl_pct
        if (
            config.avoid_loss_sell_inside_hard_band
            and pnl is not None
            and pnl < 0
            and before_dev < config.hard_tolerance_pct
        ):
            continue
        for sell_shares in _candidate_sell_sizes(
            position,
            shares,
            cash,
            positions,
            config,
            target_weights,
            prior_order_shares=-net_order,
        ):
            previous_proceeds, previous_fee = _sell_cash_proceeds(
                -net_order, position.current_price, config
            )
            total_proceeds, total_fee = _sell_cash_proceeds(
                -net_order + sell_shares, position.current_price, config
            )
            proceeds, fee = total_proceeds - previous_proceeds, total_fee - previous_fee
            if proceeds > 0:
                candidates.append(CandidateAction(Side.SELL, position, sell_shares, proceeds, fee))
    return candidates


def _validate_config(config: RebalanceConfig) -> None:
    if config.cash_to_invest < 0:
        raise ValueError("cash_to_invest_negative")
    if _round_money(config.cash_to_invest) != config.cash_to_invest:
        raise ValueError("cash_to_invest_must_be_currency_cents")
    if config.lot_size <= 0:
        raise ValueError("lot_size_must_be_positive")
    if config.hard_tolerance_pct < config.tolerance_pct:
        raise ValueError("hard_tolerance_must_be_gte_tolerance")
    if (
        config.min_trade_amount < 0
        or config.fee_rate < 0
        or config.min_fee < 0
        or config.slippage_rate < 0
    ):
        raise ValueError("trade_costs_negative")
    if config.fee_rate > 1 or config.slippage_rate > Decimal("0.05"):
        raise ValueError("fee_rate_above_one")


def _validate_halo_position_fields(positions: list[ETFPosition]) -> None:
    if len(positions) != len(set(item.symbol for item in positions)):
        raise ValueError("duplicate_etf_position")
    for position in positions:
        if position.shares < 0:
            raise ValueError(f"{position.symbol}:shares_negative")
        if position.cost_price < 0:
            raise ValueError(f"{position.symbol}:cost_price_negative")
        if position.current_price <= 0:
            raise ValueError(f"{position.symbol}:current_price_required")


def _validate_legacy_positions(positions: list[ETFPosition]) -> None:
    """Legacy 7-ETF validator kept only for callers that still pass 7 positions.

    The optimizer itself no longer accepts this input; the API layer filters
    159201.SZ before reaching the optimizer.
    """
    if len(positions) != len(ETF_UNIVERSE):
        raise ValueError("positions_must_include_fixed_7_etfs")
    symbols = [item.symbol for item in positions]
    if set(symbols) != set(ETF_BY_SYMBOL):
        raise ValueError("positions_must_match_fixed_universe")
    _validate_halo_position_fields(positions)


def validate_halo_positions(positions: list[ETFPosition]) -> list[ETFPosition]:
    """Strict HALO validator.

    Accepts exactly the six HALO symbols (in any order), rejects 159201.SZ
    Cashflow ETF and any other non-HALO symbol.
    """
    symbols = [normalize_etf_symbol(p.symbol) for p in positions]
    if CASHFLOW_SYMBOL in symbols:
        raise ValueError(f"{CASHFLOW_SYMBOL}:cashflow_etf_is_monthly_dca_only_not_rebalance_input")
    if set(symbols) != HALO_SYMBOLS:
        missing = HALO_SYMBOLS - set(symbols)
        extra = set(symbols) - HALO_SYMBOLS
        raise ValueError(
            "halo_positions_must_include_exactly_6_etfs"
            f"; missing={','.join(sorted(missing)) or '-'}"
            f"; extra={','.join(sorted(extra)) or '-'}"
        )
    _validate_halo_position_fields(positions)
    index_by_symbol = {item.symbol: idx for idx, item in enumerate(HALO_ROTATION_UNIVERSE)}
    return sorted(
        (
            ETFPosition(
                symbol=normalize_etf_symbol(p.symbol),
                shares=int(p.shares),
                cost_price=p.cost_price,
                current_price=p.current_price,
            )
            for p in positions
        ),
        key=lambda item: index_by_symbol[item.symbol],
    )


@_financial_precision
def normalize_halo_target_weights(
    weights: dict[str, Decimal | float | int | str] | None,
) -> dict[str, Decimal]:
    """Normalize HALO-internal target weights to sum to 1.0 as ``Decimal``.

    Weights scale into money target values (weight x portfolio value), so
    they are kept as ``Decimal`` end-to-end; JSON numeric literals are
    coerced through ``_decimal`` and the rescale divides in a 64-digit
    context. Rejects 159201.SZ and any non-HALO symbol. Returns a copy of
    HALO_TARGET_WEIGHTS_DEFAULT when input is None.
    """
    if weights is None:
        return dict(HALO_TARGET_WEIGHTS_DEFAULT)
    out: dict[str, Decimal] = {}
    for sym, weight in weights.items():
        symbol = normalize_etf_symbol(sym)
        if symbol == CASHFLOW_SYMBOL:
            raise ValueError("cashflow_etf_not_allowed_in_halo_target_weights")
        if symbol not in HALO_SYMBOLS:
            raise ValueError(f"not_halo_etf:{symbol}")
        value = _decimal(weight)
        if value < 0:
            raise ValueError(f"negative_target_weight:{symbol}")
        out[symbol] = value
    missing = HALO_SYMBOLS - set(out)
    if missing:
        raise ValueError(f"missing_halo_target_weights:{','.join(sorted(missing))}")
    total = sum(out.values(), Decimal("0"))
    if total <= 0:
        raise ValueError("target_weight_sum_must_be_positive")
    return {symbol: value / total for symbol, value in out.items()}


def _buy_reason(before_dev: float, after_dev: float, _config: RebalanceConfig) -> str:
    return f"执行前偏离 {_fmt_pct(before_dev)}，预计执行后偏离 {_fmt_pct(after_dev)}。"


def _sell_reason(position: ETFPosition, before_dev: float, after_dev: float) -> str:
    pnl = position.pnl_pct
    if pnl is None:
        pnl_text = "成本价缺失，仅按市值权重降低超配风险"
    elif pnl >= 0:
        pnl_text = f"当前浮盈 {_fmt_pct(pnl)}，卖出用于降低超配风险"
    else:
        pnl_text = f"当前浮亏 {_fmt_pct(pnl)}，但超配已超过硬阈值，需要控制组合偏离"
    return (
        "季度再平衡：当前权重高于目标且超过容忍带，"
        f"执行前偏离 {_fmt_pct(before_dev)}，预计执行后偏离 {_fmt_pct(after_dev)}，"
        f"{pnl_text}。"
    )


def _hold_reason(position: ETFPosition, after_dev: float, config: RebalanceConfig) -> str:
    if abs(after_dev) <= config.tolerance_pct:
        return f"执行后偏离 {_fmt_pct(after_dev)} 在容忍带内，不需要操作。"
    if after_dev > config.tolerance_pct:
        pnl = position.pnl_pct
        if config.mode == PlanMode.MONTHLY_DCA:
            return f"当前仍超配 {_fmt_pct(after_dev)}，定投阶段不新增、不卖出。"
        if pnl is not None and pnl < 0 and after_dev < config.hard_tolerance_pct:
            return f"当前超配 {_fmt_pct(after_dev)} 但仍在硬阈值内且浮亏，本次不强制卖出。"
        return f"当前仍超配 {_fmt_pct(after_dev)}，但继续交易不能有效改善偏离或会造成过度换手。"
    return f"当前低配 {_fmt_pct(after_dev)}，但剩余现金不足一手或买入后不能有效改善偏离。"


@_financial_precision
def optimize_etf_rebalance(
    positions: list[ETFPosition],
    config: RebalanceConfig,
    target_weights: dict[str, Decimal | float | int | str] | None = None,
) -> dict[str, Any]:
    """Optimize the HALO-sleeve rebalance.

    The optimizer accepts exactly the six HALO ETF positions.  Cashflow ETF
    (159201.SZ) must be filtered out by the API layer before reaching here.
    The ``target_weights`` argument is normalized to sum 1.0 within the HALO
    sleeve; when omitted, ``HALO_TARGET_WEIGHTS_DEFAULT`` is used.

    Money conservation (金额守恒): every candidate action settles through
    ``estimate_order`` at cent precision and cash only moves by that
    settlement, so at all times
    ``cash_to_invest + Σ sell settlements = Σ buy settlements + cash_left``
    and ``after_total_value = before_total_value − Σ(fee + slippage)``.
    Shares only move in whole lots (``lot_size``); displayed amounts are the
    settled amounts (``_round_money`` is a no-op on already-cent values).
    """
    _validate_config(config)
    halo_positions = validate_halo_positions(positions)
    halo_targets = normalize_halo_target_weights(target_weights)

    items = halo_positions
    initial_shares = {position.symbol: int(position.shares) for position in items}
    shares = dict(initial_shares)
    cash = config.cash_to_invest
    initial_cash = cash
    turnover = Decimal("0")
    trade_count = 0
    before_weights = _weights(items, initial_shares, initial_cash)
    before_summary = _deviation_summary(items, initial_shares, initial_cash, halo_targets)
    current_obj = _objective(items, shares, cash, turnover, trade_count, config, halo_targets)

    for _ in range(config.max_iterations):
        best: tuple[float, CandidateAction, dict[str, int], Decimal, Decimal, int] | None = None
        for action in _candidate_actions(items, shares, initial_shares, cash, config, halo_targets):
            new_shares = dict(shares)
            new_cash = cash + action.cash_delta
            if new_cash < 0:
                continue
            if action.side == Side.BUY:
                new_shares[action.position.symbol] += action.shares
            elif action.side == Side.SELL:
                if new_shares[action.position.symbol] < action.shares:
                    continue
                new_shares[action.position.symbol] -= action.shares
            else:
                continue

            # Report one net order per symbol; its commission and turnover must
            # match the amounts used while optimizing cash.
            new_turnover = sum(
                (
                    _round_money(
                        abs(new_shares[position.symbol] - initial_shares[position.symbol])
                        * position.current_price
                    )
                    for position in items
                ),
                Decimal("0"),
            )
            new_trade_count = sum(
                new_shares[position.symbol] != initial_shares[position.symbol] for position in items
            )
            new_obj = _objective(
                items,
                new_shares,
                new_cash,
                new_turnover,
                new_trade_count,
                config,
                halo_targets,
            )
            improvement = current_obj - new_obj
            if improvement <= 1e-10:
                continue
            if best is None or improvement > best[0]:
                best = (improvement, action, new_shares, new_cash, new_turnover, new_trade_count)
        if best is None:
            break
        _, _, shares, cash, turnover, trade_count = best
        current_obj = _objective(items, shares, cash, turnover, trade_count, config, halo_targets)

    after_weights = _weights(items, shares, cash)
    after_summary = _deviation_summary(items, shares, cash, halo_targets)
    orders: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    for position in items:
        definition = position.definition
        # Dimensionless display weights: float view of the Decimal target.
        target_w = _weight_float(halo_targets, position.symbol)
        before_w = before_weights[position.symbol]
        after_w = after_weights[position.symbol]
        before_dev = before_w - target_w
        after_dev = after_w - target_w
        share_diff = shares[position.symbol] - initial_shares[position.symbol]
        fee_estimate = Decimal("0")
        slippage_estimate = Decimal("0")
        if share_diff > 0:
            side = Side.BUY
            trade_shares = share_diff
            estimated_amount, fee_estimate = _buy_cash_cost(
                trade_shares,
                position.current_price,
                config,
            )
            reason = _buy_reason(before_dev, after_dev, config)
        elif share_diff < 0:
            side = Side.SELL
            trade_shares = abs(share_diff)
            estimated_amount, fee_estimate = _sell_cash_proceeds(
                trade_shares,
                position.current_price,
                config,
            )
            reason = _sell_reason(position, before_dev, after_dev)
        else:
            side = Side.HOLD
            trade_shares = 0
            estimated_amount = Decimal("0")
            reason = _hold_reason(position, after_dev, config)

        if side != Side.HOLD:
            _, _, slippage_estimate, _ = estimate_order(
                trade_shares,
                position.current_price,
                config.fee_rate,
                config.min_fee,
                config.slippage_rate,
                side=side.value,
            )

        row = {
            "symbol": definition.symbol,
            "code": definition.code,
            "name": definition.name,
            "bucket": definition.bucket,
            "role": definition.role,
            "current_shares": initial_shares[position.symbol],
            "final_shares": shares[position.symbol],
            "current_price": position.current_price,
            "cost_price": position.cost_price,
            "current_value": _round_money(initial_shares[position.symbol] * position.current_price),
            "final_value": _round_money(shares[position.symbol] * position.current_price),
            "pnl_amount": _round_money(position.pnl_amount),
            "pnl_pct": (_round_pct(position.pnl_pct) if position.pnl_pct is not None else None),
            "target_weight": _round_pct(target_w),
            "before_weight": _round_pct(before_w),
            "after_weight": _round_pct(after_w),
            "before_deviation": _round_pct(before_dev),
            "after_deviation": _round_pct(after_dev),
            "action": side.value,
            "trade_shares": trade_shares,
            "estimated_trade_amount": _round_money(estimated_amount),
            "fee_estimate": _round_money(fee_estimate),
            "slippage_estimate": slippage_estimate,
            "explanation": reason,
            "state": classify_etf_state(
                current_weight=before_w,
                target_weight=target_w,
                after_weight=after_w,
                after_deviation=after_dev,
                planned_side=side.value,
                planned_shares=trade_shares,
                tolerance_pct=config.tolerance_pct,
            ).value,
        }
        rows.append(row)
        if side != Side.HOLD:
            orders.append(
                {
                    "symbol": definition.symbol,
                    "code": definition.code,
                    "name": definition.name,
                    "side": side.value,
                    "shares": trade_shares,
                    "estimated_amount": _round_money(estimated_amount),
                    "price": position.current_price,
                    "fee_estimate": _round_money(fee_estimate),
                    "slippage_estimate": slippage_estimate,
                    "before_weight": _round_pct(before_w),
                    "after_weight": _round_pct(after_w),
                    "target_weight": _round_pct(target_w),
                    "before_deviation": _round_pct(before_dev),
                    "after_deviation": _round_pct(after_dev),
                    "pnl_pct": (
                        _round_pct(position.pnl_pct) if position.pnl_pct is not None else None
                    ),
                    "reason": reason,
                    "state": classify_etf_state(
                        current_weight=before_w,
                        target_weight=target_w,
                        after_weight=after_w,
                        after_deviation=after_dev,
                        planned_side=side.value,
                        planned_shares=trade_shares,
                        tolerance_pct=config.tolerance_pct,
                    ).value,
                }
            )

    return {
        "calculation_version": EXECUTION_CALCULATION_VERSION,
        "scope": "HALO_ONLY",
        "mode": config.mode.value,
        "orders": orders,
        "rows": rows,
        "cash": {
            "initial_cash_to_invest": _round_money(initial_cash),
            "cash_left": _round_money(cash),
            "cash_weight_after": _round_pct(after_summary["cash_weight"]),
            "target_cash_weight": _round_pct(_target_cash_weight(halo_targets)),
        },
        "deviation_summary": {
            "before_total_abs_deviation": _round_pct(before_summary["total_abs_deviation"]),
            "before_max_abs_deviation": _round_pct(before_summary["max_abs_deviation"]),
            "after_total_abs_deviation": _round_pct(after_summary["total_abs_deviation"]),
            "after_max_abs_deviation": _round_pct(after_summary["max_abs_deviation"]),
            "improvement_total_abs_deviation": _round_pct(
                before_summary["total_abs_deviation"] - after_summary["total_abs_deviation"]
            ),
        },
        "portfolio": {
            "before_total_value": _round_money(
                _portfolio_value(items, initial_shares, initial_cash)
            ),
            "after_total_value": _round_money(_portfolio_value(items, shares, cash)),
            "turnover_amount": _round_money(turnover),
            "trade_count": trade_count,
        },
        "execution_constraints": {
            "lot_size": config.lot_size,
            "min_trade_amount": config.min_trade_amount,
            "fee_rate": config.fee_rate,
            "min_fee": config.min_fee,
            "slippage_rate": config.slippage_rate,
            "tolerance_pct": config.tolerance_pct,
            "hard_tolerance_pct": config.hard_tolerance_pct,
            "exact_weight_required": False,
            "rounding_policy": (
                "买入/卖出按可执行份额取整，订单金额和费用按分计；允许保留剩余现金。"
            ),
        },
        "target_weights": {symbol: _round_pct(weight) for symbol, weight in halo_targets.items()},
        "excluded_etfs": [
            {
                "symbol": CASHFLOW_SYMBOL,
                "name": CASHFLOW_ETF.name,
                "reason": ("现金流ETF定投频率由策略决定，不参与HALO轮动/再平衡优化器。"),
            }
        ],
        "warnings": [],
        "notes": _plan_notes(items, config, cash, after_summary),
    }


def _plan_notes(
    positions: list[ETFPosition],
    config: RebalanceConfig,
    cash_left: Decimal,
    after_summary: dict[str, float],
) -> list[str]:
    notes = [
        "目标权重按策略配置锁定；成本价只用于浮盈亏展示和卖出解释。",
        "A股ETF按一手份额生成可执行指令，不追求精确到每一分钱的目标权重。",
    ]
    cheapest_lot = min(
        _buy_cash_cost(config.lot_size, position.current_price, config)[0] for position in positions
    )
    if 0 < cash_left < cheapest_lot:
        notes.append("剩余现金低于当前最便宜 ETF 一手金额，保留到下次执行。")
    if after_summary["max_abs_deviation"] > config.hard_tolerance_pct:
        notes.append("执行后仍有单项偏离超过硬阈值，请检查可投现金规模或季度卖出约束。")
    return notes
