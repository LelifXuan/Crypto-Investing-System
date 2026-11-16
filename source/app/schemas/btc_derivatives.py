from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.schemas.btc_contract_oi import ContractOiComparison
from app.schemas.btc_option_quantity import OptionQuantity
from app.schemas.btc_price_oi import PerpPriceOiWindow


class ChartDataset(BaseModel):
    label: str
    display_label: str | None = Field(
        default=None, description="Presentation label; label remains the stable series identity"
    )
    data: list[float | None] = Field(default_factory=list)
    observed_at: list[str | None] = Field(
        default_factory=list,
        description="Per-point UTC clocks; absent for statistics and unknown times",
    )
    axis_profile: str = "generic"
    chart_type: str | None = None
    y_axis_id: str = "y"
    value_format: str | None = None
    unit: str | None = None
    style: dict[str, Any] = Field(default_factory=dict)


class ChartAxis(BaseModel):
    profile: str = "generic"
    position: Literal["left", "right"] = "left"
    unit: str | None = None
    display_ticks: bool = True
    grid: bool = True
    include_annotations: bool = True
    baseline: float | None = None
    padding_ratio: float | None = None


class ChartPayload(BaseModel):
    id: str
    type: Literal["line", "bar", "mixed"] = "line"
    title: str
    labels: list[str] = Field(default_factory=list)
    axes: dict[str, ChartAxis] = Field(default_factory=dict)
    datasets: list[ChartDataset] = Field(default_factory=list)
    annotations: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    status: str = "ok"
    empty_reason: str | None = None


class ChartLayoutCard(BaseModel):
    span: Literal[4, 6, 8, 12]
    density: Literal["hero", "surface", "standard", "compact"] = "standard"
    section: str


class ChartLayoutSection(BaseModel):
    id: str
    title: str
    charts: list[str] = Field(default_factory=list)


class ChartLayout(BaseModel):
    sections: list[ChartLayoutSection] = Field(default_factory=list)
    cards: dict[str, ChartLayoutCard] = Field(default_factory=dict)


class DashboardSelection(BaseModel):
    expiry_mode: Literal["fixed", "constant_maturity"] = "constant_maturity"
    maturity_bucket: Literal["30D", "60D", "90D"] = "60D"
    selected_expiry: str | None = None
    effective_expiry: str | None = None
    effective_dte: int | None = None
    selection_status: str = "ok"
    selection_reason: str = ""
    window: Literal["7D", "30D", "90D", "180D", "365D"] | None = None
    strike_range_pct: Literal["10", "20", "30", "50", "all"] = "30"


class DecisionCard(BaseModel):
    id: str
    label: str
    state: str = "neutral"
    score: float | None = None
    confidence: str = "low"
    summary: str = ""
    conclusion: str = ""
    basis: list[str] = Field(default_factory=list)
    implication: str = ""
    evidence: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class KeyLevelCard(BaseModel):
    id: Literal["call_wall", "put_wall", "max_pain", "constant_maturity"]
    label: str
    subtitle: str
    value: float | str | None = None
    distance_pct: float | None = None
    movement: str
    current_meaning: str
    knowledge_term: str


class KeyLevelAxisItem(BaseModel):
    id: Literal["call_wall", "put_wall", "max_pain"]
    label: str
    value: float | None = None
    previous_value: float | None = None
    shift_pct: float | None = None
    movement: str = "data_insufficient"
    distance_pct: float | None = None
    signal: str = "data_insufficient"
    bias: str = "neutral"
    confirmation: str = "unavailable"
    explanation: str = ""


class OptionsWallSignal(BaseModel):
    schema_version: str = "options_wall_signal.v1"
    status: str = "data_insufficient"
    overall_signal: str = "data_insufficient"
    bias: str = "neutral"
    confirmation: str = "unavailable"
    confidence: str = "low"
    status_label: str = ""
    spot_price: float | None = None
    previous_spot_price: float | None = None
    spot_change_pct: float | None = None
    spot_direction: str = "unknown"
    expiry_context: dict[str, Any] = Field(default_factory=dict)
    provider: str | None = None
    quality: str = "data_insufficient"
    comparison_basis: str = "previous_available_point"
    comparison_timestamp: str | None = None
    comparison_is_same_day: bool = False
    levels: dict[str, KeyLevelAxisItem] = Field(default_factory=dict)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    summary: str = ""
    risk_note: str = ""
    direct_command: bool = False


KeyLevelsAxis = OptionsWallSignal


class FuturesRow(BaseModel):
    exchange: str
    instrument: str
    timestamp: str
    normalization_version: str | None = None
    input_contract_version: str | None = None
    oi_currency: str | None = Field(
        default=None, description="OI notional currency; independent of price quote currency"
    )
    quote_currency: str | None = Field(
        default=None, description="Native quote currency; no FX conversion"
    )
    open_interest_quote: Decimal | None = Field(
        default=None, description="Paired quote notional; decimal string, separate from USD"
    )
    volume_24h_quote: Decimal | None = Field(
        default=None, description="Native quote turnover; decimal string, separate from USD"
    )
    native_open_interest: Decimal | None = None
    native_oi_unit: Literal["USD", "BTC", "contracts"] | None = None
    mark_price: Decimal | None = Field(
        default=None, description="Native quote price; legacy default USD; decimal string"
    )
    index_price: Decimal | None = Field(
        default=None, description="Verified same-product index reference; decimal string"
    )
    funding_rate: float | None = None
    funding_period_minutes: int | None = Field(
        default=None,
        ge=1,
        le=1440,
        description="Native rate period; not the payment cadence of continuous funding",
    )
    funding_rate_kind: Literal["unknown", "current_period", "next_period", "accumulated"] = (
        "unknown"
    )
    funding_settlement_at: datetime | None = None
    funding_contract_version: str | None = None
    open_interest_usd: Decimal | None = Field(
        default=None, description="USD notional; decimal string in JSON"
    )
    oi_change_pct: float | None = None
    oi_comparison: ContractOiComparison | None = None
    volume_24h_usd: Decimal | None = None
    expiry: str | None = None
    basis_pct: float | None = None
    annualized_basis_pct: float | None = None
    field_timestamps: dict[str, datetime] = Field(default_factory=dict)
    field_sources: dict[str, str] = Field(default_factory=dict)
    field_clock_basis: dict[str, Literal["source", "received"]] = Field(default_factory=dict)
    retained_fields: dict[str, datetime] = Field(default_factory=dict)


class OptionSide(BaseModel):
    quantity: OptionQuantity | None = None
    bid: Decimal | None = None
    ask: Decimal | None = None
    mark: Decimal | None = None
    mid: Decimal | None = None
    native_bid: Decimal | None = None
    native_ask: Decimal | None = None
    native_mark: Decimal | None = None
    premium_currency: str | None = None
    price_currency: str | None = None
    observed_at: datetime | None = None
    index_price: Decimal | None = None
    price_reference_at: datetime | None = None
    spread_pct: float | None = None
    iv: float | None = None
    delta: float | None = None
    open_interest: Decimal | None = None
    volume_24h: Decimal | None = None
    liquidity: str = "poor"


class OptionChainRow(BaseModel):
    expiry: str
    strike: Decimal
    call: OptionSide | None = None
    put: OptionSide | None = None


class FuturesSection(BaseModel):
    rows: list[FuturesRow] = Field(default_factory=list)
    price_oi: PerpPriceOiWindow | None = Field(
        default=None,
        description="Named USDT perpetual's exact 24h price/native-OI pair, not aggregate USD OI",
    )
    metrics: dict[str, Any] = Field(default_factory=dict)
    charts: dict[str, ChartPayload] = Field(default_factory=dict)


class OptionsSection(BaseModel):
    quantity_currency: str | None = None
    price_currency: str | None = None
    selected_expiry: str | None = None
    expiries: list[str] = Field(default_factory=list)
    standard_expiries: list[str] = Field(default_factory=list)
    maturity_ladder: list[dict[str, Any]] = Field(default_factory=list)
    chain: list[OptionChainRow] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "skew_25d uses same-expiry-25d.v1: one expiry/provider, bounded signed "
            "delta anchors and their provenance; put_call_skew=put-call, risk_reversal=call-put. "
            "protection_cost uses bounded-option-protection.v1 with listed leg/Delta/premium "
            "provenance and per-metric maturity interpolation. put_call_ratios uses "
            "received-option-aggregates.v1: per-side, metric-specific complete received "
            "chain totals; absent/missing/conflicting inputs never form a ratio"
        ),
    )
    walls: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "received-option-aggregates.v1: per-side OI peak/concentration only with "
            "complete received-chain OI for that side; independent quote rows retained"
        ),
    )
    max_pain: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "observed-option-oi-payout.v1: exact payout on a single provider/expiry's "
            "received option chain; any missing/conflicting OI prevents a price. "
            "Coverage describes received contracts, not a verified full listing catalogue"
        ),
    )
    key_level_cards: list[KeyLevelCard] = Field(default_factory=list)
    charts: dict[str, ChartPayload] = Field(default_factory=dict)


class DataQuality(BaseModel):
    option_quantity: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "okx-btc-option-quantity.v1 native contracts, BTC units "
            "and independent original UTC clocks"
        ),
    )
    option_price: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "option-price-reference.v1 exact cash inputs, index conversion "
            "and independent valuation forward"
        ),
    )
    primary_option_provider: str | None = None
    option_currency: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "bybit-native-currency.v1 native quote currency coverage; "
            "no USD parity or FX conversion"
        ),
    )
    option_iv: dict[str, Any] = Field(
        default_factory=dict,
        description="option-iv-unit.v1 source-unit verification and IV coverage, not confidence",
    )
    futures_oi: dict[str, Any] = Field(default_factory=dict)
    status: str = "data_insufficient"
    mode: str = "data_insufficient"
    providers: list[dict[str, Any]] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    stale_snapshots: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    history_available: bool = False
    greeks_coverage: dict[str, Any] = Field(default_factory=dict)
    expiry_coverage: dict[str, Any] = Field(default_factory=dict)


class BtcDerivativesDashboardResponse(BaseModel):
    generated_at: str
    underlying: str = "BTC"
    snapshot_state: Literal["live", "stale", "data_insufficient"] = "data_insufficient"
    data_timestamp: str | None = None
    data_clock_version: str | None = None
    source_status: list[dict[str, Any]] = Field(default_factory=list)
    cards: list[DecisionCard] = Field(default_factory=list)
    futures: FuturesSection = Field(default_factory=FuturesSection)
    options: OptionsSection = Field(default_factory=OptionsSection)
    chart_layout: ChartLayout = Field(default_factory=ChartLayout)
    selection: DashboardSelection = Field(default_factory=DashboardSelection)
    maturity_selection: dict[str, Any] = Field(default_factory=dict)
    joint_analysis: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Existing evidence axes plus overview (btc_derivatives_overview.v1): "
            "direction, label, headline, coverage, missing, cautions, "
            "futures_available, options_available, option_direction, axes and conditions. "
            "hedge_cost evidence includes cost_state (unrated or data_insufficient), "
            "independent of IV and unrelated source availability. "
            "context_inputs (btc-derivatives-context-inputs.v1) publishes named "
            "price_oi_state, funding_state, iv_state, skew_state, basis_state, "
            "hedge_cost_state and data_quality_status for downstream research. "
            "Missing legacy packets are not inferred from display labels or prose. "
            "A directional evidence summary, not an execution command or probability."
        ),
    )
    hedge_context: dict[str, Any] = Field(default_factory=dict)
    data_quality: DataQuality = Field(default_factory=DataQuality)
    indicator_judgements: list[dict[str, Any]] = Field(default_factory=list)
    # 2026-10-11（解耦批）：命中已发布快照时由读路径标注 "fresh" | "stale"；
    # 请求内现算（missing → build）时为 None。stale 表示展示的是 LKG，
    # 后台任务正在重建，下一次自动刷新会拿到新发布版本。
    cache_state: str | None = Field(default=None)


class HedgePlanRequest(BaseModel):
    portfolio_type: Literal["spot_only", "long_grid", "short_grid", "neutral_grid"]
    underlying: str = "BTC"
    spot_price: float = Field(gt=0)
    grid_lower: float | None = Field(default=None, gt=0)
    grid_upper: float | None = Field(default=None, gt=0)
    net_notional_usd: float = Field(default=0, ge=0)
    hedge_budget_usd: float = Field(default=0, ge=0)
    preferred_expiry_bucket: Literal["30D", "60D", "90D"] = "60D"
    allow_debit_spread: bool = True
    iv_state: str | None = None
    liquidity_state: str | None = None

    @model_validator(mode="after")
    def validate_grid_bounds(self) -> "HedgePlanRequest":
        if self.grid_lower and self.grid_upper and self.grid_lower >= self.grid_upper:
            raise ValueError("grid_lower must be lower than grid_upper")
        return self


class HedgePlanResponse(BaseModel):
    action: str
    label: str
    candidate_legs: list[dict[str, Any]] = Field(default_factory=list)
    protection_zone: str | None = None
    estimated_premium_usd: float | None = None
    budget_ok: bool | None = None
    liquidity_status: str | None = None
    warnings: list[str] = Field(default_factory=list)
    explanation: str
