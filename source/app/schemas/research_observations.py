"""Exact closed-window comparisons and structural episodes, without trade authority."""

from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import (
    CoinGlassEvidenceView,
    EvidenceRecord,
    ExactResearchDecimal,
    ResearchEvidenceView,
    ResearchHistory,
    ResearchModel,
    ResearchSeries,
)
from app.schemas.research_calendar import ResearchCalendarView
from app.schemas.research_classic import ResearchClassicInputs
from app.schemas.research_eth_staking import ETHStakingView
from app.schemas.research_eth_withdrawals import ETHWithdrawalView
from app.schemas.research_horizons import ResearchWeeklyContext
from app.schemas.research_indicator_context import ResearchIndicatorContextInputs
from app.schemas.research_liquidity import ResearchLiquidityView
from app.schemas.research_macro import ResearchMacroView
from app.schemas.research_momentum import ResearchMomentumInputs
from app.schemas.research_onchain import ResearchOnchainView
from app.schemas.research_price import ResearchLevel, ResearchPriceView
from app.schemas.research_technical import ResearchTechnical, ResearchTrendSystems


def _epoch_ms(value):
    return (value - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)


class ClosedPriceWindow(ResearchModel):
    status: Literal["paired", "insufficient_history", "noncontiguous"]
    from_close_ms: int | None = None
    to_close_ms: int
    before_close: ExactResearchDecimal | None = None
    after_close: ExactResearchDecimal
    delta: ExactResearchDecimal | None = None
    percent_change: ExactResearchDecimal | None = None


class MetricWindow(ResearchModel):
    slot: Literal["oi", "funding", "liquidation"]
    status: Literal[
        "paired", "missing_bucket", "scope_mismatch", "invalid_fact", "publication_unavailable"
    ]
    availability: Literal["ready", "stale", "source_unavailable", "not_observed"]
    before: EvidenceRecord | None = None
    after: EvidenceRecord | None = None
    delta: ExactResearchDecimal | None = None
    percent_change: ExactResearchDecimal | None = None
    change_unit: Literal["USD", "percentage_points"]
    error_code: str | None = None
    publication_attempt_id: str | None = None
    observed_at: datetime | None = None


class StructuralRetest(ResearchModel):
    side: Literal["long", "short"]
    status: Literal[
        "anchor_missing",
        "history_gapped",
        "waiting_break",
        "waiting_retest",
        "retest_latest",
        "retest_held",
        "invalidated",
    ]
    anchor: ResearchLevel | None = None
    breakout_close_ms: int | None = None
    retest_close_ms: int | None = None
    invalidated_close_ms: int | None = None
    bars_since_retest: int | None = Field(None, ge=0)
    formula_version: Literal["confirmed-anchor-close-retest-v1"] = (
        "confirmed-anchor-close-retest-v1"
    )
    decision_use: Literal["closed_structure_observation_not_execution_permission"] = (
        "closed_structure_observation_not_execution_permission"
    )


class FlowWindow(ResearchModel):
    status: Literal["ready", "stale", "unavailable"]
    from_close_ms: int
    to_close_ms: int
    record: EvidenceRecord | None = None
    publication_attempt_id: str | None = None
    observed_at: datetime | None = None
    spot_delta_usd: ExactResearchDecimal | None = None
    swap_delta_usd: ExactResearchDecimal | None = None
    oi_delta_coin: ExactResearchDecimal | None = None
    error_code: str | None = None


class ResearchConditionFrame(ResearchModel):
    """Closed price conditions; publication clocks are not a historical decision."""

    basis: Literal["truncated_current_history", "published_input"]
    source_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    source_input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_published_at: datetime
    source_available_at: datetime
    series: ResearchSeries
    event_time_ms: int = Field(ge=0, strict=True)
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    price_formula_version: Literal["crypto-price-v2", "crypto-price-v3"]
    closed_bars: int = Field(ge=1, le=5000, strict=True)
    close: ExactResearchDecimal = Field(gt=0)
    ema_6: ExactResearchDecimal | None = Field(default=None, gt=0)
    ema_30: ExactResearchDecimal | None = Field(default=None, gt=0)
    atr_14: ExactResearchDecimal | None = Field(default=None, ge=0)
    natr_14: ExactResearchDecimal | None = Field(default=None, ge=0)
    quote_volume_ratio_20: ExactResearchDecimal | None = Field(default=None, ge=0)
    trend_systems: ResearchTrendSystems
    key_levels: tuple[ResearchLevel, ...]
    retests: tuple[StructuralRetest, ...]

    @field_validator("source_published_at", "source_available_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def coherent(self):
        if (
            self.event_time_ms % self.series.duration_ms
            or self.source_published_at < self.source_available_at
            or _epoch_ms(self.source_published_at) < self.event_time_ms
            or len(self.key_levels) > 2
            or len({level.role for level in self.key_levels}) != len(self.key_levels)
            or any(level.confirmed_at_ms > self.event_time_ms for level in self.key_levels)
            or [item.side for item in self.retests] != ["long", "short"]
        ):
            raise ValueError("research_condition_frame_invalid")
        return self


class ResearchHistoricalConditions(ResearchModel):
    status: Literal[
        "ready",
        "missing_publication",
        "incomplete_daily",
        "invalid_publication",
        "archive_unavailable",
        "profile_mismatch",
        "not_evaluated",
        "source_unavailable",
        "publication_only",
    ]
    as_of: datetime
    four_hour: ResearchConditionFrame | None = None
    daily: ResearchConditionFrame | None = None
    four_hour_attempt_id: str | None = Field(
        default=None, pattern=r"^research-attempt:[0-9a-f]{32}$"
    )
    daily_attempt_id: str | None = Field(default=None, pattern=r"^research-attempt:[0-9a-f]{32}$")
    interpretation: Literal["known_published_inputs_not_a_saved_decision"] = (
        "known_published_inputs_not_a_saved_decision"
    )

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def known(self):
        for frame in (self.four_hour, self.daily):
            if frame and (
                frame.basis != "published_input"
                or max(frame.source_published_at, frame.source_available_at) > self.as_of
                or frame.event_time_ms > _epoch_ms(self.as_of)
            ):
                raise ValueError("research_historical_condition_not_known")
        if self.status == "ready" and (
            self.four_hour is None
            or self.daily is None
            or self.four_hour_attempt_id is None
            or self.daily_attempt_id is None
        ):
            raise ValueError("research_historical_condition_receipts_required")
        return self


class ResearchConditionContext(ResearchModel):
    formula_version: Literal["closed-condition-context-v1"] = "closed-condition-context-v1"
    status: Literal[
        "ready",
        "four_hour_only",
        "insufficient_history",
        "history_gapped",
        "unsupported_profile",
        "daily_archive_unavailable",
    ]
    snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    day_snapshot_id: str | None = Field(default=None, pattern=r"^research-price:[0-9a-f]{64}$")
    as_of: datetime
    from_close_ms: int | None = Field(default=None, ge=0, strict=True)
    to_close_ms: int = Field(ge=0, strict=True)
    previous_four_hour: ResearchConditionFrame | None = None
    previous_daily: ResearchConditionFrame | None = None
    previous_input_relation: Literal[
        "same_input", "equivalent_values", "window_changed", "overlap_revised", "unavailable"
    ] = "unavailable"
    comparable_bars: int = Field(default=0, ge=0, le=5000, strict=True)
    historical: ResearchHistoricalConditions
    decision_use: Literal["condition_comparisons_not_execution_or_historical_claims"] = (
        "condition_comparisons_not_execution_or_historical_claims"
    )

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def coherent(self):
        if (
            self.to_close_ms % 14_400_000
            or self.to_close_ms > _epoch_ms(self.as_of)
            or _epoch_ms(self.historical.as_of) != self.to_close_ms - 1
            or self.historical.as_of.microsecond % 1000
            or self.from_close_ms is not None
            and self.to_close_ms - self.from_close_ms != 14_400_000
        ):
            raise ValueError("research_condition_context_clock_invalid")
        for frame, timeframe in ((self.previous_four_hour, "4h"), (self.previous_daily, "1d")):
            if frame and (
                frame.basis != "truncated_current_history"
                or frame.series.timeframe != timeframe
                or self.from_close_ms is None
                or frame.event_time_ms > self.from_close_ms
                or max(frame.source_published_at, frame.source_available_at) > self.as_of
            ):
                raise ValueError("research_condition_context_frame_invalid")
        if self.previous_four_hour and self.previous_four_hour.event_time_ms != self.from_close_ms:
            raise ValueError("research_condition_context_nonadjacent")
        if self.previous_four_hour and (
            self.previous_four_hour.source_snapshot_id != self.snapshot_id
            or self.previous_four_hour.source_input_hash != self.input_hash
        ):
            raise ValueError("research_condition_context_origin_invalid")
        if self.status == "ready" and (
            self.previous_four_hour is None or self.previous_daily is None
        ):
            raise ValueError("research_condition_context_frames_required")
        if (
            self.historical.four_hour
            and self.historical.four_hour.event_time_ms != self.from_close_ms
        ):
            raise ValueError("research_historical_condition_nonadjacent")
        if (
            self.historical.four_hour
            and self.previous_four_hour
            and (self.historical.four_hour.series != self.previous_four_hour.series)
        ):
            raise ValueError("research_historical_condition_market_invalid")
        for daily in (self.previous_daily, self.historical.daily):
            if daily and (
                self.from_close_ms is None
                or daily.series.timeframe != "1d"
                or daily.event_time_ms != self.from_close_ms // 86_400_000 * 86_400_000
                or self.previous_four_hour is not None
                and (daily.series.asset, daily.series.product)
                != (self.previous_four_hour.series.asset, self.previous_four_hour.series.product)
            ):
                raise ValueError("research_condition_context_daily_clock_invalid")
        if self.previous_daily and self.previous_daily.source_snapshot_id != self.day_snapshot_id:
            raise ValueError("research_condition_context_daily_origin_invalid")
        if self.previous_input_relation != "unavailable" and (
            self.previous_four_hour is None
            or self.historical.four_hour is None
            or self.comparable_bars == 0
        ):
            raise ValueError("research_condition_context_comparison_missing")
        if self.previous_input_relation == "unavailable" and self.comparable_bars:
            raise ValueError("research_condition_context_comparison_unverified")
        return self


class ResearchPriceObservations(ResearchModel):
    schema_version: Literal["research-snapshot-observations-v1"] = (
        "research-snapshot-observations-v1"
    )
    snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    series: ResearchSeries
    as_of: datetime
    price: ClosedPriceWindow
    retests: tuple[StructuralRetest, ...]
    metrics: tuple[MetricWindow, ...]
    fact_ids: tuple[str, ...]
    flow: FlowWindow | None = None
    condition_context: ResearchConditionContext | None = None
    momentum: ResearchMomentumInputs | None = None
    classic: ResearchClassicInputs | None = None
    indicator_context: ResearchIndicatorContextInputs | None = None
    weekly_context: ResearchWeeklyContext | None = None
    decision_use: Literal["descriptive_comparisons_only"] = "descriptive_comparisons_only"

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def context_identity(self):
        context = self.condition_context
        if context and (
            context.snapshot_id != self.snapshot_id
            or context.input_hash != self.input_hash
            or context.as_of != self.as_of
            or context.to_close_ms != self.price.to_close_ms
            or self.price.status == "paired"
            and context.from_close_ms != self.price.from_close_ms
            or any(
                frame is not None and frame.series != self.series
                for frame in (context.previous_four_hour, context.historical.four_hour)
            )
        ):
            raise ValueError("research_observation_context_identity_invalid")
        momentum = self.momentum
        if momentum and (
            momentum.as_of != self.as_of
            or momentum.four_hour.snapshot_id != self.snapshot_id
            or momentum.four_hour.input_hash != self.input_hash
            or momentum.four_hour.series != self.series
            or momentum.four_hour.event_time_ms != self.price.to_close_ms
            or context is not None
            and momentum.daily_snapshot_id != context.day_snapshot_id
        ):
            raise ValueError("research_observation_momentum_identity_invalid")
        classic = self.classic
        if classic and (
            classic.as_of != self.as_of
            or classic.four_hour.snapshot_id != self.snapshot_id
            or classic.four_hour.input_hash != self.input_hash
            or classic.four_hour.series != self.series
            or classic.four_hour.event_time_ms != self.price.to_close_ms
            or context is not None
            and classic.daily_snapshot_id != context.day_snapshot_id
            or momentum is not None
            and classic.daily_snapshot_id != momentum.daily_snapshot_id
        ):
            raise ValueError("research_observation_classic_identity_invalid")
        extra = self.indicator_context
        if extra and (
            extra.as_of != self.as_of
            or extra.four_hour.snapshot_id != self.snapshot_id
            or extra.four_hour.input_hash != self.input_hash
            or extra.four_hour.series != self.series
            or extra.four_hour.event_time_ms != self.price.to_close_ms
            or any(
                other is not None and extra.daily_snapshot_id != other.daily_snapshot_id
                for other in (momentum, classic)
            )
            or context is not None
            and extra.daily_snapshot_id != context.day_snapshot_id
        ):
            raise ValueError("research_observation_indicator_context_identity_invalid")
        return self


class ResearchHistoricalResearch(ResearchModel):
    """Canonical historical inputs, never a claim of a saved old interpretation."""

    schema_version: Literal["research-historical-inputs-v1"] = "research-historical-inputs-v1"
    status: Literal["ready", "partial", "price_unavailable"]
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    product: Literal["SPOT", "SWAP"]
    as_of: datetime
    current_as_of: datetime
    current_snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    current_day_snapshot_id: str | None = Field(
        default=None, pattern=r"^research-price:[0-9a-f]{64}$"
    )
    current_technical: ResearchTechnical | None = None
    prices: tuple[ResearchPriceView, ...] = Field(default=(), max_length=2)
    observations: ResearchPriceObservations | None = None
    technical: ResearchTechnical | None = None
    volatility_baseline: ResearchConditionFrame | None = None
    coinglass: CoinGlassEvidenceView | None = None
    coinglass_attempt_ids: tuple[
        Annotated[str, Field(pattern=r"^research-attempt:[0-9a-f]{32}$")], ...
    ] = Field(default=(), max_length=45)
    source_attempt_ids: tuple[
        Annotated[str, Field(pattern=r"^research-attempt:[0-9a-f]{32}$")], ...
    ] = Field(default=(), max_length=45)
    evidence: ResearchEvidenceView | None = None
    liquidity: ResearchLiquidityView | None = None
    calendar: ResearchCalendarView | None = None
    onchain: ResearchOnchainView | None = None
    macro_context: ResearchMacroView | None = None
    eth_staking: ETHStakingView | None = None
    eth_withdrawals: ETHWithdrawalView | None = None
    source_errors: tuple[
        Literal[
            "observations",
            "technical",
            "current_technical",
            "volatility_baseline",
            "coinglass",
            "evidence",
            "liquidity",
            "calendar",
            "onchain",
            "macro_context",
            "eth_staking",
            "eth_withdrawals",
        ],
        ...,
    ] = Field(default=(), max_length=12)
    interpretation: Literal["current_rules_on_known_inputs_not_a_saved_decision"] = (
        "current_rules_on_known_inputs_not_a_saved_decision"
    )

    @field_validator("as_of", "current_as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def coherent(self):
        if self.current_as_of <= self.as_of:
            raise ValueError("research_historical_current_cutoff_invalid")
        if len(set(self.source_errors)) != len(self.source_errors):
            raise ValueError("research_historical_errors_duplicate")
        if self.status == "price_unavailable":
            if (
                self.prices
                or self.source_errors
                or self.coinglass_attempt_ids
                or self.source_attempt_ids
                or any(
                    getattr(self, name) is not None
                    for name in (
                        "observations",
                        "volatility_baseline",
                        "technical",
                        "current_technical",
                        "coinglass",
                        "evidence",
                        "liquidity",
                        "calendar",
                        "onchain",
                        "macro_context",
                        "eth_staking",
                        "eth_withdrawals",
                    )
                )
            ):
                raise ValueError("research_historical_missing_price_claimed")
            return self
        if len(self.prices) != 2 or {p.series.timeframe for p in self.prices} != {"1d", "4h"}:
            raise ValueError("research_historical_two_periods_required")
        for view in self.prices:
            snap = view.snapshot
            if (
                (view.series.asset, view.series.product) != (self.asset, self.product)
                or snap is None
                or view.status != "ready"
                or view.trend_systems is None
                or snap.analysis.series != view.series
                or max(snap.published_at, snap.analysis.available_at) > self.as_of
            ):
                raise ValueError("research_historical_price_not_known")
        four = next(p for p in self.prices if p.series.timeframe == "4h")
        if self.observations and (
            self.observations.snapshot_id != four.snapshot.snapshot_id
            or self.observations.input_hash != four.snapshot.analysis.input_hash
            or self.observations.series != four.series
            or self.observations.as_of != self.as_of
            or self.observations.condition_context is not None
        ):
            raise ValueError("research_historical_observation_identity_invalid")
        if (
            self.observations
            and self.observations.momentum
            and (
                self.observations.momentum.daily_snapshot_id
                != next(p.snapshot.snapshot_id for p in self.prices if p.series.timeframe == "1d")
            )
        ):
            raise ValueError("research_historical_momentum_daily_identity_invalid")
        if (
            self.observations
            and self.observations.classic
            and (
                self.observations.classic.daily_snapshot_id
                != next(p.snapshot.snapshot_id for p in self.prices if p.series.timeframe == "1d")
            )
        ):
            raise ValueError("research_historical_classic_daily_identity_invalid")
        baseline = self.volatility_baseline
        if baseline is not None and "volatility_baseline" in self.source_errors:
            raise ValueError("research_historical_baseline_error_invalid")
        if baseline and (
            baseline.basis != "truncated_current_history"
            or baseline.series != four.series
            or baseline.source_snapshot_id != four.snapshot.snapshot_id
            or baseline.source_input_hash != four.snapshot.analysis.input_hash
            or baseline.event_time_ms != four.snapshot.analysis.event_time_ms - 14_400_000
            or max(baseline.source_available_at, baseline.source_published_at) > self.as_of
        ):
            raise ValueError("research_historical_volatility_baseline_invalid")
        for name in (
            "liquidity",
            "calendar",
            "onchain",
            "macro_context",
            "eth_staking",
            "eth_withdrawals",
        ):
            view = getattr(self, name)
            if view is not None and view.as_of != self.as_of:
                raise ValueError("research_historical_source_clock_invalid")
        for name in (
            "coinglass",
            "evidence",
            "liquidity",
            "onchain",
            "eth_staking",
            "eth_withdrawals",
        ):
            view = getattr(self, name)
            if view is not None and view.asset != self.asset:
                raise ValueError("research_historical_source_asset_invalid")
        if self.liquidity and self.liquidity.product != self.product:
            raise ValueError("research_historical_source_product_invalid")
        if self.status == "ready" and (self.source_errors or self.observations is None):
            raise ValueError("research_historical_ready_has_errors")
        if self.status == "partial" and not self.source_errors:
            raise ValueError("research_historical_partial_requires_errors")
        for name in (
            "observations",
            "technical",
            "current_technical",
            "coinglass",
            "evidence",
            "liquidity",
            "calendar",
            "onchain",
            "macro_context",
            "eth_staking",
            "eth_withdrawals",
        ):
            if (getattr(self, name) is None) != (name in self.source_errors):
                raise ValueError("research_historical_source_error_contract_invalid")
        return self


class ResearchSnapshotObservations(ResearchPriceObservations):
    historical_research: ResearchHistoricalResearch | None = None

    @model_validator(mode="after")
    def historical_identity(self):
        historical, context = self.historical_research, self.condition_context
        if historical and (
            context is None
            or historical.current_snapshot_id != self.snapshot_id
            or historical.current_day_snapshot_id != context.day_snapshot_id
            or historical.as_of != context.historical.as_of
            or historical.current_as_of != self.as_of
            or historical.current_technical is not None
            and historical.current_technical.vegas_observation is not None
            and historical.current_technical.vegas_observation.event_time_ms
            != self.price.to_close_ms
            or historical.status != "price_unavailable"
            and context.historical.status != "ready"
            or (historical.asset, historical.product) != (self.series.asset, self.series.product)
            or any(
                p.snapshot.snapshot_id
                != (
                    context.historical.four_hour.source_snapshot_id
                    if p.series.timeframe == "4h"
                    else context.historical.daily.source_snapshot_id
                )
                or p.series.timeframe == "4h"
                and p.snapshot.analysis.event_time_ms != context.from_close_ms
                for p in historical.prices
            )
        ):
            raise ValueError("research_historical_context_identity_invalid")
        return self
