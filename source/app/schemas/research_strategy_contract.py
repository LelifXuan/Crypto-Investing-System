"""Frozen research strategy terms; these DTOs never grant order authority."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import (
    ExactResearchDecimal,
    ResearchHistory,
    ResearchModel,
    ResearchSeries,
)
from app.schemas.research_momentum import MomentumDecimal


class StrategyParameters(ResearchModel):
    version: Literal["research-strategy-parameters-v1"] = "research-strategy-parameters-v1"
    family: Literal["price_breakout", "compression_breakout", "left_trial"]
    buffer_atr: MomentumDecimal = Field(ge=0)
    stop_atr: MomentumDecimal = Field(gt=0)
    max_chase_atr: MomentumDecimal = Field(ge=0)
    zone_fraction: MomentumDecimal = Field(gt=0, le="0.5")
    confirmation_closes: int = Field(ge=1, le=12, strict=True)
    wait_bars: int = Field(ge=1, le=120, strict=True)
    holding_bars: int = Field(ge=1, le=120, strict=True)
    first_target_r: MomentumDecimal = Field(gt=0)
    final_target_r: MomentumDecimal = Field(gt=0)
    first_exit_fraction: MomentumDecimal = Field(gt=0, lt=1)
    trail_atr: MomentumDecimal = Field(gt=0)
    cooldown_bars: int = Field(ge=0, le=120, strict=True)
    max_attempts: int = Field(ge=1, le=10, strict=True)
    entry_model: Literal["next_complete_bar_open"] = "next_complete_bar_open"
    target_model: Literal["fixed_levels_from_worst_entry"] = "fixed_levels_from_worst_entry"
    trail_model: Literal["prior_close_frozen_atr_after_partial"] = (
        "prior_close_frozen_atr_after_partial"
    )
    small_partial_policy: Literal["retain_until_final"] = "retain_until_final"

    @model_validator(mode="after")
    def coherent(self):
        if self.first_target_r >= self.final_target_r:
            raise ValueError("strategy_target_order_invalid")
        if self.family in {"price_breakout", "left_trial"} and self.confirmation_closes != 1:
            raise ValueError("strategy_baseline_or_trial_needs_one_close")
        return self


class StrategyFormation(ResearchModel):
    series: ResearchSeries
    price_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    price_input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    history_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    lower: MomentumDecimal = Field(gt=0)
    upper: MomentumDecimal = Field(gt=0)
    atr: MomentumDecimal = Field(gt=0)
    formation_close_ms: int = Field(ge=0, strict=True)
    price_published_at: datetime
    source_known_at: datetime
    compression_eligibility: Literal["eligible", "ineligible", "unknown"]
    cohort: Literal["published_inputs", "archive_prefix_diagnostic"]

    @field_validator("price_published_at", "source_known_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def coherent(self):
        from app.schemas.research_momentum import _epoch_ms

        if self.lower >= self.upper or self.formation_close_ms % self.series.duration_ms:
            raise ValueError("strategy_formation_geometry_invalid")
        if self.formation_close_ms > _epoch_ms(self.price_published_at):
            raise ValueError("strategy_price_not_known_at_publication")
        if self.source_known_at < self.price_published_at:
            raise ValueError("strategy_source_floor_precedes_price")
        return self


class StrategyInstrument(ResearchModel):
    instrument_id: str = Field(min_length=1, max_length=80)
    product: Literal["SPOT", "SWAP"]
    base_currency: str = Field(pattern=r"^[A-Z0-9]{2,12}$")
    quote_currency: Literal["USDT"] = "USDT"
    settle_currency: Literal["USDT"] = "USDT"
    contract_type: Literal["spot", "linear", "inverse"]
    tick_size: MomentumDecimal = Field(gt=0)
    lot_size: MomentumDecimal = Field(gt=0)
    minimum_quantity: MomentumDecimal = Field(gt=0)
    minimum_notional: MomentumDecimal = Field(ge=0)
    maximum_market_quantity: MomentumDecimal | None = Field(default=None, gt=0)
    maximum_market_notional: MomentumDecimal | None = Field(default=None, gt=0)
    base_units_per_quantity: MomentumDecimal = Field(gt=0)
    max_leverage: MomentumDecimal = Field(ge=1)
    published_at: datetime
    valid_until: datetime
    source_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    specification_basis: Literal[
        "explicit_research_specification", "verified_okx_public_catalog"
    ] = "explicit_research_specification"
    validity_basis: Literal["explicit_research_window_not_live_approval"] = (
        "explicit_research_window_not_live_approval"
    )

    @field_validator("published_at", "valid_until")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def coherent(self):
        if self.valid_until <= self.published_at:
            raise ValueError("strategy_instrument_validity_invalid")
        if self.product == "SPOT" and (
            self.contract_type != "spot"
            or self.base_units_per_quantity != 1
            or self.max_leverage != 1
        ):
            raise ValueError("strategy_spot_instrument_units_invalid")
        if self.product == "SWAP" and self.contract_type == "spot":
            raise ValueError("strategy_swap_instrument_type_invalid")
        return self


class StrategyCostScenario(ResearchModel):
    version: str = Field(min_length=1, max_length=100)
    basis: Literal["explicit_research_scenario"] = "explicit_research_scenario"
    entry_fee_rate: MomentumDecimal = Field(ge=0, lt=1)
    exit_fee_rate: MomentumDecimal = Field(ge=0, lt=1)
    entry_slippage_rate: MomentumDecimal = Field(ge=0, lt=1)
    stop_slippage_rate: MomentumDecimal = Field(ge=0, lt=1)
    holding_cost_rate_reserve: MomentumDecimal = Field(ge=0, lt=1)
    currency: Literal["USDT"] = "USDT"
    actual_funding_evaluation: Literal["not_evaluated"] = "not_evaluated"


class StrategyRiskBudget(ResearchModel):
    version: str = Field(min_length=1, max_length=100)
    basis: Literal["user_supplied_research_scenario"] = "user_supplied_research_scenario"
    equity: MomentumDecimal = Field(gt=0)
    available_capital: MomentumDecimal = Field(ge=0)
    risk_fraction: MomentumDecimal = Field(gt=0, le=1)
    loss_limit: MomentumDecimal = Field(gt=0)
    remaining_portfolio_risk: MomentumDecimal = Field(ge=0)
    remaining_asset_risk: MomentumDecimal = Field(ge=0)
    remaining_notional: MomentumDecimal = Field(ge=0)
    leverage: MomentumDecimal = Field(ge=1)
    observed_at: datetime
    max_age_seconds: int = Field(ge=1, le=86400, strict=True)
    currency: Literal["USDT"] = "USDT"
    short_inventory_verified: bool = Field(strict=True)

    @field_validator("observed_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class StrategyLevels(ResearchModel):
    formula_version: Literal["frozen-strategy-levels-v1"] = "frozen-strategy-levels-v1"
    series: ResearchSeries
    price_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    formation_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    parameters_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    instrument_source_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    frozen_atr: MomentumDecimal = Field(gt=0)
    direction: Literal["long", "short"]
    entry_low: MomentumDecimal = Field(gt=0)
    entry_high: MomentumDecimal = Field(gt=0)
    trigger_price: MomentumDecimal | None = Field(default=None, gt=0)
    worst_entry: MomentumDecimal = Field(gt=0)
    stop_price: MomentumDecimal = Field(gt=0)
    first_target: MomentumDecimal = Field(gt=0)
    final_target: MomentumDecimal = Field(gt=0)
    activation_open_ms: int = Field(ge=0, strict=True)
    expires_close_ms: int = Field(ge=0, strict=True)

    @model_validator(mode="after")
    def geometry(self):
        if self.entry_low > self.entry_high or self.activation_open_ms >= self.expires_close_ms:
            raise ValueError("strategy_entry_or_time_interval_invalid")
        if self.direction == "long":
            valid = self.stop_price < self.entry_low <= self.entry_high == self.worst_entry
            valid = valid and self.worst_entry < self.first_target < self.final_target
        else:
            valid = self.entry_low == self.worst_entry <= self.entry_high < self.stop_price
            valid = valid and self.final_target < self.first_target < self.worst_entry
        if not valid:
            raise ValueError("strategy_exit_geometry_invalid")
        return self


class StrategySizing(ResearchModel):
    formula_version: Literal[
        "linear-strategy-risk-reserve-v1", "linear-aggregate-cost-risk-reserve-v1"
    ] = "linear-strategy-risk-reserve-v1"
    status: Literal["sized", "blocked", "unavailable"]
    blockers: tuple[str, ...] = Field(max_length=12)
    quantity: MomentumDecimal | None = Field(default=None, gt=0)
    base_quantity: ExactResearchDecimal | None = Field(default=None, gt=0)
    risk_budget: ExactResearchDecimal | None = Field(default=None, gt=0)
    reserved_loss: ExactResearchDecimal | None = Field(default=None, gt=0)
    notional: ExactResearchDecimal | None = Field(default=None, gt=0)
    capital_required: ExactResearchDecimal | None = Field(default=None, ge=0)
    arithmetic: Literal["decimal416_reserve_ceiling_qty_exact_lot"] = (
        "decimal416_reserve_ceiling_qty_exact_lot"
    )
    notional_basis: Literal["worst_entry_including_adverse_entry_slippage"] = (
        "worst_entry_including_adverse_entry_slippage"
    )
    currency: Literal["USDT"] = "USDT"
    execution_authority: Literal["none"] = "none"
    liquidation_evaluation: Literal["not_evaluated"] = "not_evaluated"
    stop_fill_guaranteed: Literal[False] = False

    @model_validator(mode="after")
    def values_match_status(self):
        values = (
            self.quantity,
            self.base_quantity,
            self.risk_budget,
            self.reserved_loss,
            self.notional,
            self.capital_required,
        )
        if self.status == "sized":
            if (
                self.blockers
                or any(v is None for v in values)
                or self.reserved_loss > self.risk_budget
            ):
                raise ValueError("strategy_sizing_inconsistent")
        elif not self.blockers or any(v is not None for v in values):
            raise ValueError("strategy_unsized_values_must_remain_unknown")
        return self
