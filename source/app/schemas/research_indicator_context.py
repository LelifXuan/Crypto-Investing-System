"""Publication-bound strength and volume-price context, never extra votes."""

from typing import Literal

from pydantic import Field, model_validator

from app.schemas.research import ResearchModel
from app.schemas.research_momentum import (
    MomentumDecimal,
    ResearchMomentumFrame,
    ResearchMomentumInputs,
)


class ResearchDirectionalMovement(ResearchModel):
    status: Literal["ready", "insufficient_history", "zero_range"]
    plus_di: MomentumDecimal | None = Field(default=None, ge=0, le=100)
    minus_di: MomentumDecimal | None = Field(default=None, ge=0, le=100)
    dx: MomentumDecimal | None = Field(default=None, ge=0, le=100)
    adx_status: Literal["ready", "insufficient_history", "unavailable_range"]
    adx: MomentumDecimal | None = Field(default=None, ge=0, le=100)

    @model_validator(mode="after")
    def defined(self):
        if any(
            (v is not None) != (self.status == "ready")
            for v in (self.plus_di, self.minus_di, self.dx)
        ):
            raise ValueError("research_dmi_value_status_invalid")
        if (self.adx is not None) != (self.adx_status == "ready") or (
            self.status != "ready" and self.adx_status == "ready"
        ):
            raise ValueError("research_adx_value_status_invalid")
        return self


class ResearchKDJ(ResearchModel):
    status: Literal["ready", "insufficient_history", "flat_range"]
    rsv: MomentumDecimal | None = Field(default=None, ge=0, le=100)
    k: MomentumDecimal | None = Field(default=None, ge=0, le=100)
    d: MomentumDecimal | None = Field(default=None, ge=0, le=100)
    j: MomentumDecimal | None = None  # J is intentionally unbounded.

    @model_validator(mode="after")
    def defined(self):
        if any(
            (v is not None) != (self.status == "ready") for v in (self.rsv, self.k, self.d, self.j)
        ):
            raise ValueError("research_kdj_value_status_invalid")
        return self


class ResearchCCI(ResearchModel):
    status: Literal["ready", "insufficient_history", "flat_typical_price"]
    value: MomentumDecimal | None = None

    @model_validator(mode="after")
    def defined(self):
        if (self.value is not None) != (self.status == "ready"):
            raise ValueError("research_cci_value_status_invalid")
        return self


class ResearchRollingVWAP(ResearchModel):
    window: Literal[50, 100]
    status: Literal["ready", "insufficient_history", "zero_volume"]
    value: MomentumDecimal | None = Field(default=None, gt=0)
    volume_sum: MomentumDecimal | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def defined(self):
        if self.status == "ready":
            valid = self.value is not None and self.volume_sum is not None and self.volume_sum > 0
        elif self.status == "zero_volume":
            valid = self.value is None and self.volume_sum == 0
        else:
            valid = self.value is None and self.volume_sum is None
        if not valid:
            raise ValueError("research_vwap_value_status_invalid")
        return self


class ResearchOBV(ResearchModel):
    status: Literal["ready", "insufficient_history", "zero_volume"]
    value: MomentumDecimal  # Cumulative origin is first archived close = 0.
    delta5: MomentumDecimal | None = None
    volume_sum5: MomentumDecimal | None = Field(default=None, ge=0)
    ratio5: MomentumDecimal | None = Field(default=None, ge=-1, le=1)
    price_change5: MomentumDecimal | None = None

    @model_validator(mode="after")
    def defined(self):
        if self.status == "insufficient_history":
            valid = all(
                v is None for v in (self.delta5, self.volume_sum5, self.ratio5, self.price_change5)
            )
        else:
            valid = all(v is not None for v in (self.delta5, self.volume_sum5, self.price_change5))
            if self.status == "ready":
                valid = valid and self.volume_sum5 > 0 and self.ratio5 is not None
            else:
                valid = valid and self.volume_sum5 == self.delta5 == 0 and self.ratio5 is None
        if not valid:
            raise ValueError("research_obv_value_status_invalid")
        return self


class ResearchIndicatorContextPoint(ResearchModel):
    event_time_ms: int = Field(ge=0, strict=True)
    closed_bars: int = Field(ge=1, le=5000, strict=True)
    dmi: ResearchDirectionalMovement
    kdj: ResearchKDJ
    cci: ResearchCCI
    vwap50: ResearchRollingVWAP
    vwap100: ResearchRollingVWAP
    obv: ResearchOBV

    @model_validator(mode="after")
    def maturity(self):
        for result, minimum in (
            (self.dmi, 15),
            (self.kdj, 9),
            (self.cci, 20),
            (self.vwap50, 50),
            (self.vwap100, 100),
            (self.obv, 6),
        ):
            if (result.status == "insufficient_history") != (self.closed_bars < minimum):
                raise ValueError("research_indicator_context_period_count_invalid")
        if self.dmi.adx_status == "ready" and self.closed_bars < 28:
            raise ValueError("research_adx_period_count_invalid")
        if self.vwap50.window != 50 or self.vwap100.window != 100:
            raise ValueError("research_vwap_window_invalid")
        return self


class ResearchIndicatorContextFrame(ResearchMomentumFrame):
    # Reuse the exact same publication/UTC/contiguity guards; parent validation
    # depends only on point identity, not on RSI/MACD/BOLL content.
    current: ResearchIndicatorContextPoint | None = None
    previous: ResearchIndicatorContextPoint | None = None


class ResearchIndicatorContextInputs(ResearchMomentumInputs):
    schema_version: Literal["research-indicator-context-v1"] = "research-indicator-context-v1"
    formula_version: Literal["crypto-indicator-context-v1"] = "crypto-indicator-context-v1"
    initialization: Literal["dmi14_pairs_adx14_valid_kdj50_partial_rsv50_obv_zero"] = (
        "dmi14_pairs_adx14_valid_kdj50_partial_rsv50_obv_zero"
    )
    four_hour: ResearchIndicatorContextFrame
    daily: ResearchIndicatorContextFrame | None = None
    volume_unit: Literal["base_asset", "contracts"]
    vwap_basis: Literal["rolling_hlc3_raw_volume"] = "rolling_hlc3_raw_volume"
    working_precision_digits: Literal[416] = 416

    @model_validator(mode="after")
    def volume_scope(self):
        if self.volume_unit != (
            "contracts" if self.four_hour.series.product == "SWAP" else "base_asset"
        ):
            raise ValueError("research_indicator_volume_unit_invalid")
        return self


CONTEXT_STATES = {
    "adxZone": {"weak", "developing", "strong"},
    "adxChange": {"rising", "falling", "unchanged"},
    "diSide": {"up", "down", "equal"},
    "diMotion": {"crossed_up", "crossed_down", "equalized", "held"},
    "vwap50Position": {"above", "at", "below", "zero_volume"},
    "vwap100Position": {"above", "at", "below", "zero_volume"},
    "vwap50Motion": {"rising", "falling", "unchanged"},
    "vwap100Motion": {"rising", "falling", "unchanged"},
    "obvBalance": {"up_volume", "down_volume", "balanced", "zero_volume"},
    "obvPrice5": {"rising", "falling", "unchanged"},
    "kdjBand": {"low", "high", "middle", "flat_range"},
    "kdRelation": {"above", "below", "equal"},
    "jRange": {"below_zero", "inside", "above_hundred"},
    "cciZone": {"low", "lower", "zero", "upper", "high", "flat_typical_price"},
}


class ResearchIndicatorContextClassification(ResearchModel):
    version: Literal["research-indicator-context-classification-v1"]
    state: Literal["observed", "unknown"]
    fourHour: dict[str, str]
    daily: dict[str, str]
    summary: str = Field(max_length=3000)

    @model_validator(mode="after")
    def finite(self):
        for sample in (self.fourHour, self.daily):
            if set(sample) != set(CONTEXT_STATES) or any(
                value not in CONTEXT_STATES[key] | {"unknown"} for key, value in sample.items()
            ):
                raise ValueError("research_indicator_context_states_invalid")
        observed = any(
            value != "unknown"
            for sample in (self.fourHour, self.daily)
            for value in sample.values()
        )
        if (self.state == "observed") != observed or (not observed and self.summary):
            raise ValueError("research_indicator_context_observed_state_invalid")
        return self
