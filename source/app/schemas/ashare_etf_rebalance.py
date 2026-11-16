from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.etf_simulation import Money

PlanMode = Literal["monthly_dca", "quarterly_rebalance"]
TradeSide = Literal["BUY", "SELL", "HOLD"]
EtfStateLiteral = Literal[
    "ON_TARGET",
    "UNDERWEIGHT",
    "OVERWEIGHT",
    "BUY_PLANNED",
    "SELL_PLANNED",
    "NO_ADD",
    "LOT_BLOCKED",
    "CASH_LEFT",
    "DATA_STALE",
    "INPUT_MISSING",
]


class AShareEtfRebalancePosition(BaseModel):
    symbol: str | None = None
    code: str | None = None
    shares: int = Field(ge=0)
    cost_price: Money = Field(ge=0)
    current_price: Money | None = Field(default=None, gt=0)

    @field_validator("symbol", "code")
    @classmethod
    def strip_symbolish(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class AShareEtfRebalancePlanRequest(BaseModel):
    mode: PlanMode = "monthly_dca"
    rebalance_offset_days: int = Field(default=0, ge=0, le=5)
    # New clients submit the complete period contribution. The legacy cash
    # fields below continue to mean HALO-only cash for compatibility.
    period_cash_to_invest: Money | None = Field(default=None, ge=0, multiple_of=Decimal("0.01"))
    cashflow_price: Money | None = Field(default=None, gt=0)
    # Legacy / convenience fields — kept for callers that still send the
    # old 7-ETF shape.  159201.SZ in ``positions`` is filtered out server-side
    # with a warning.  Prefer the new ``halo_*`` fields.
    cash_to_invest: Money = Field(default=Decimal("0"), ge=0, multiple_of=Decimal("0.01"))
    positions: list[AShareEtfRebalancePosition] = Field(default_factory=list)
    # New HALO-only fields
    halo_cash_to_invest: Money | None = Field(default=None, ge=0, multiple_of=Decimal("0.01"))
    halo_positions: list[AShareEtfRebalancePosition] | None = None
    # HALO-internal target weights as Decimal config values (they scale into
    # money target values). The request still accepts plain numeric literals
    # for backwards compatibility; only internal math is Decimal.
    halo_target_weights: dict[str, Decimal] | None = None
    # Optimizer knobs
    lot_size: int = Field(default=100, gt=0)
    # Dimensionless band/penalty knobs stay float (percent-display scale);
    # they never enter money arithmetic directly.
    tolerance_pct: float = Field(default=0.02, ge=0)
    hard_tolerance_pct: float = Field(default=0.05, ge=0)
    min_trade_amount: Money = Field(default=Decimal("0"), ge=0)
    fee_rate: Money = Field(
        default=Decimal("0.00025"), ge=0, le=1, description="假设佣金费率；不是券商实际费率"
    )
    min_fee: Money = Field(default=Decimal("5"), ge=0, description="假设每笔最低佣金（元）")
    slippage_rate: Money = Field(
        default=Decimal("0.001"), ge=0, le=Decimal("0.05"), description="假设单边滑点率"
    )
    trade_count_penalty: float = Field(default=0.0002, ge=0)
    cash_deviation_penalty: float = Field(default=0.35, ge=0)
    avoid_loss_sell_inside_hard_band: bool = True


class AShareEtfRebalanceOrder(BaseModel):
    symbol: str
    code: str
    name: str
    side: Literal["BUY", "SELL"]
    shares: int
    estimated_amount: Money
    price: Money
    fee_estimate: Money = Decimal("0")
    slippage_estimate: Money = Decimal("0")
    before_weight: float
    after_weight: float
    target_weight: float
    before_deviation: float
    after_deviation: float
    pnl_pct: float | None = None
    reason: str
    state: EtfStateLiteral | None = None


class AShareEtfRebalanceRow(BaseModel):
    symbol: str
    code: str
    name: str
    bucket: Literal["HALO", "CASHFLOW"]
    role: str
    current_shares: int
    final_shares: int
    current_price: Money
    cost_price: Money
    current_value: Money
    final_value: Money
    pnl_amount: Money
    pnl_pct: float | None = None
    target_weight: float
    before_weight: float
    after_weight: float
    before_deviation: float
    after_deviation: float
    action: TradeSide
    trade_shares: int
    estimated_trade_amount: Money
    fee_estimate: Money = Decimal("0")
    slippage_estimate: Money = Decimal("0")
    explanation: str
    state: EtfStateLiteral | None = None


class AShareEtfRebalanceCash(BaseModel):
    initial_cash_to_invest: Money
    cash_left: Money
    cash_weight_after: float
    target_cash_weight: float = 0


class AShareEtfRebalanceDeviationSummary(BaseModel):
    before_total_abs_deviation: float
    before_max_abs_deviation: float
    after_total_abs_deviation: float
    after_max_abs_deviation: float
    improvement_total_abs_deviation: float


class AShareEtfRebalanceExecutionConstraints(BaseModel):
    lot_size: int
    min_trade_amount: Money
    fee_rate: Money = Decimal("0")
    min_fee: Money = Decimal("0")
    slippage_rate: Money = Decimal("0")
    tolerance_pct: float
    hard_tolerance_pct: float
    exact_weight_required: bool
    rounding_policy: str


class AShareEtfRebalancePortfolio(BaseModel):
    before_total_value: Money
    after_total_value: Money
    turnover_amount: Money
    trade_count: int


class AShareEtfExcludedEtf(BaseModel):
    symbol: str
    name: str
    reason: str


class AShareEtfRebalanceWarning(BaseModel):
    code: str
    message: str


class AShareEtfContributionPlan(BaseModel):
    total: Money
    halo_cash: Money
    cashflow_cash: Money
    cashflow_price: Money | None = None
    cashflow_shares: int = 0
    cashflow_estimated_amount: Money = Decimal("0")
    cashflow_fee_estimate: Money = Decimal("0")
    cashflow_slippage_estimate: Money = Decimal("0")
    cashflow_estimated_total: Money = Decimal("0")
    cashflow_cash_left: Money


class AShareEtfRebalancePlanResponse(BaseModel):
    calculation_version: Literal["etf-execution-decimal-cent-v2"] = "etf-execution-decimal-cent-v2"
    scope: Literal["HALO_ONLY"] | None = None
    mode: PlanMode
    review_status: Literal["review", "outside_review", "calendar_unavailable", "not_requested"] = (
        "not_requested"
    )
    contribution: AShareEtfContributionPlan | None = None
    orders: list[AShareEtfRebalanceOrder]
    rows: list[AShareEtfRebalanceRow]
    cash: AShareEtfRebalanceCash
    deviation_summary: AShareEtfRebalanceDeviationSummary
    portfolio: AShareEtfRebalancePortfolio
    execution_constraints: AShareEtfRebalanceExecutionConstraints
    target_weights: dict[str, float]
    excluded_etfs: list[AShareEtfExcludedEtf] = Field(default_factory=list)
    warnings: list[AShareEtfRebalanceWarning] = Field(default_factory=list)
    notes: list[str]
