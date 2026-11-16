"""Common price-pair participation geometry, explicitly separate from trading authority."""

from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ResearchHistory, ResearchModel, ResearchSeries
from app.schemas.research_divergence import DivergenceAnchor, DivergenceKind, divergence_kind
from app.schemas.research_momentum import MomentumDecimal, _epoch_ms
from app.schemas.research_participation import ParticipationSource


class ParticipationPairMetric(ResearchModel):
    name: Literal["obv", "spot_cvd", "swap_cvd"]
    unit: Literal["BTC", "ETH", "HYPE", "OKB", "contracts", "provider_USD_not_USDT"]
    relation_to_price: Literal["same_market", "cross_market_context"]
    status: Literal["observed", "coverage_missing", "unsupported_precision", "not_native_timeframe"]
    required_buckets: int | None = Field(default=None, ge=2, le=5000, strict=True)
    actual_buckets: int = Field(ge=0, le=5000, strict=True)
    raw_change: MomentumDecimal | None = None
    relation: Literal["higher", "lower", "equal", "unavailable"] = "unavailable"
    kind: DivergenceKind = "none"
    range_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    knowledge_floor_at: datetime | None = None
    comparison_basis: Literal[
        "intervening_raw_signed_volume_sum", "intervening_raw_taker_delta_sum"
    ]

    @field_validator("knowledge_floor_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def bounds(self):
        if (self.required_buckets is None) != (self.status == "not_native_timeframe"):
            raise ValueError("participation_pair_metric_coverage_invalid")
        if self.required_buckets is not None and self.actual_buckets > self.required_buckets:
            raise ValueError("participation_pair_metric_coverage_invalid")
        if self.name == "obv":
            if (
                self.comparison_basis != "intervening_raw_signed_volume_sum"
                or self.relation_to_price != "same_market"
                or self.unit == "provider_USD_not_USDT"
            ):
                raise ValueError("participation_pair_obv_scope_invalid")
        elif (
            self.comparison_basis != "intervening_raw_taker_delta_sum"
            or self.unit != "provider_USD_not_USDT"
        ):
            raise ValueError("participation_pair_cvd_scope_invalid")
        if self.status == "observed":
            if (
                self.raw_change is None
                or self.range_hash is None
                or self.knowledge_floor_at is None
                or self.actual_buckets != self.required_buckets
            ):
                raise ValueError("participation_pair_observation_incomplete")
            expected = (
                "higher" if self.raw_change > 0 else "lower" if self.raw_change < 0 else "equal"
            )
            if self.relation != expected:
                raise ValueError("participation_pair_relation_changed")
        elif (
            any(
                value is not None
                for value in (self.raw_change, self.range_hash, self.knowledge_floor_at)
            )
            or self.relation != "unavailable"
            or self.kind != "none"
        ):
            raise ValueError("participation_pair_unavailable_numeric_claim")
        if self.status == "coverage_missing" and self.actual_buckets == self.required_buckets:
            raise ValueError("participation_pair_missing_coverage_changed")
        if self.status == "not_native_timeframe" and (self.actual_buckets or self.name == "obv"):
            raise ValueError("participation_pair_timeframe_changed")
        return self


class ParticipationPairOI(ResearchModel):
    status: Literal[
        "endpoints_observed", "coverage_missing", "unsupported_precision", "not_native_timeframe"
    ]
    unit: Literal["BTC", "ETH", "HYPE", "OKB"]
    relation_to_price: Literal["same_market", "cross_market_context"]
    required_buckets: int | None = Field(default=None, ge=2, le=5000, strict=True)
    actual_buckets: int = Field(ge=0, le=1000, strict=True)
    first_quantity: MomentumDecimal | None = Field(default=None, ge=0)
    second_quantity: MomentumDecimal | None = Field(default=None, ge=0)
    change: MomentumDecimal | None = None
    percent_change: MomentumDecimal | None = None
    knowledge_floor_at: datetime | None = None
    comparison_basis: Literal["endpoint_quantity_difference_not_continuous_flow"] = (
        "endpoint_quantity_difference_not_continuous_flow"
    )
    decision_use: Literal["no_long_short_inference_from_oi_change"] = (
        "no_long_short_inference_from_oi_change"
    )

    @field_validator("knowledge_floor_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def bounds(self):
        if (self.required_buckets is None) != (self.status == "not_native_timeframe") or (
            self.required_buckets is not None and self.actual_buckets > self.required_buckets
        ):
            raise ValueError("participation_pair_oi_coverage_invalid")
        values = self.first_quantity, self.second_quantity, self.change, self.knowledge_floor_at
        if self.status == "endpoints_observed":
            if (
                any(value is None for value in values)
                or self.actual_buckets < 2
                or (self.percent_change is None) != (self.first_quantity == 0)
            ):
                raise ValueError("participation_pair_oi_endpoints_missing")
            with localcontext() as context:
                context.prec, context.rounding = 416, ROUND_HALF_EVEN
                change = self.second_quantity - self.first_quantity
                percent = (
                    change * Decimal(100) / self.first_quantity if self.first_quantity else None
                )
                context.prec = 64
                if self.change != +change or self.percent_change != (
                    +percent if percent is not None else None
                ):
                    raise ValueError("participation_pair_oi_delta_changed")
        elif any(value is not None for value in (*values, self.percent_change)):
            raise ValueError("participation_pair_oi_unavailable_claim")
        if self.status == "not_native_timeframe" and self.actual_buckets:
            raise ValueError("participation_pair_oi_timeframe_changed")
        return self


class ParticipationPricePair(ResearchModel):
    pair_id: str = Field(pattern=r"^research-participation-pair:[0-9a-f]{64}$")
    first: DivergenceAnchor
    second: DivergenceAnchor
    neckline: DivergenceAnchor
    metrics: tuple[ParticipationPairMetric, ...]
    quantity_oi: ParticipationPairOI
    lifecycle: Literal["candidate", "watching", "price_confirmed", "invalidated", "expired"]
    formed_close_ms: int | None = Field(default=None, ge=0, strict=True)
    pending_right_bars: int = Field(default=0, ge=0, le=2, strict=True)
    confirmation_close_ms: int | None = Field(default=None, ge=0, strict=True)
    invalidation_close_ms: int | None = Field(default=None, ge=0, strict=True)
    expiry_close_ms: int | None = Field(default=None, ge=0, strict=True)

    @model_validator(mode="after")
    def geometry(self):
        a, b, neck = self.first, self.second, self.neckline
        if (
            a.role != b.role
            or a.role == neck.role
            or not a.index < neck.index < b.index
            or not a.open_ms < neck.open_ms < b.open_ms
            or a.confirmed_at_ms is None
            or neck.confirmed_at_ms is None
        ):
            raise ValueError("participation_pair_geometry_invalid")
        if tuple(m.name for m in self.metrics) != ("obv", "spot_cvd", "swap_cvd"):
            raise ValueError("participation_pair_metric_set_invalid")
        for metric in self.metrics:
            expected = divergence_kind(a.role, a.price, b.price, Decimal(0), metric.raw_change)
            if metric.kind != expected:
                raise ValueError("participation_pair_divergence_changed")
        if self.lifecycle == "candidate":
            if (
                b.confirmed_at_ms is not None
                or not self.pending_right_bars
                or any(
                    value is not None
                    for value in (
                        self.formed_close_ms,
                        self.confirmation_close_ms,
                        self.invalidation_close_ms,
                        self.expiry_close_ms,
                    )
                )
            ):
                raise ValueError("participation_pair_candidate_promoted")
        elif (
            self.pending_right_bars
            or self.formed_close_ms != b.confirmed_at_ms
            or self.formed_close_ms is None
            or self.expiry_close_ms is None
        ):
            raise ValueError("participation_pair_formation_changed")
        if self.lifecycle == "price_confirmed" and self.confirmation_close_ms is None:
            raise ValueError("participation_pair_confirmation_missing")
        if (self.invalidation_close_ms is not None) != (self.lifecycle == "invalidated"):
            raise ValueError("participation_pair_invalidation_missing")
        return self


class ParticipationComparisonFrame(ResearchModel):
    formula_version: Literal["participation-common-price-pairs-v1"] = (
        "participation-common-price-pairs-v1"
    )
    sampling: Literal["same_price_anchor_bar_close"] = "same_price_anchor_bar_close"
    inequality_policy: Literal["strict_no_statistical_materiality_claim"] = (
        "strict_no_statistical_materiality_claim"
    )
    selection: Literal["all_recent_price_pairs_including_no_divergence"] = (
        "all_recent_price_pairs_including_no_divergence"
    )
    snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    history_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    series: ResearchSeries
    source_available_at: datetime
    source_published_at: datetime
    first_open_ms: int = Field(ge=0, strict=True)
    event_time_ms: int = Field(ge=0, strict=True)
    closed_bars: int = Field(ge=1, le=5000, strict=True)
    limit: int = Field(ge=1, le=64, strict=True)
    expiry_bars: int = Field(ge=1, le=120, strict=True)
    status: Literal["ready", "history_gapped", "unsupported_profile", "unsupported_precision"]
    checked_pairs: int = Field(default=0, ge=0, strict=True)
    omitted_older_pairs: int = Field(default=0, ge=0, strict=True)
    ambiguous_anchor_count: int = Field(default=0, ge=0, strict=True)
    pairs: tuple[ParticipationPricePair, ...] = ()

    @field_validator("source_available_at", "source_published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def bounds(self):
        duration = self.series.duration_ms
        if (
            self.source_published_at < self.source_available_at
            or self.event_time_ms > _epoch_ms(self.source_available_at)
            or self.checked_pairs != self.omitted_older_pairs + len(self.pairs)
            or len(self.pairs) > self.limit
            or len({p.pair_id for p in self.pairs}) != len(self.pairs)
        ):
            raise ValueError("participation_pair_frame_invalid")
        if self.status != "ready":
            if self.pairs or self.checked_pairs:
                raise ValueError("participation_pair_unavailable_frame")
            return self
        if self.event_time_ms != self.first_open_ms + self.closed_bars * duration:
            raise ValueError("participation_pair_frame_clock_invalid")
        for pair in self.pairs:
            for anchor in (pair.first, pair.second, pair.neckline):
                if (
                    anchor.open_ms != self.first_open_ms + anchor.index * duration
                    or anchor.index >= self.closed_bars
                    or anchor.confirmed_at_ms is not None
                    and anchor.confirmed_at_ms != anchor.open_ms + 3 * duration
                    or anchor.confirmed_at_ms is not None
                    and anchor.confirmed_at_ms > self.event_time_ms
                ):
                    raise ValueError("participation_pair_anchor_clock_changed")
            if (
                pair.pending_right_bars
                and pair.pending_right_bars != pair.second.index + 3 - self.closed_bars
            ):
                raise ValueError("participation_pair_pending_changed")
            if (
                pair.expiry_close_ms is not None
                and pair.expiry_close_ms != pair.formed_close_ms + self.expiry_bars * duration
            ):
                raise ValueError("participation_pair_expiry_changed")
            for metric in pair.metrics:
                if (
                    metric.required_buckets is not None
                    and metric.required_buckets != pair.second.index - pair.first.index + 1
                ):
                    raise ValueError("participation_pair_interval_changed")
                if metric.name == "obv":
                    unit = self.series.asset if self.series.product == "SPOT" else "contracts"
                    if metric.unit != unit or metric.status == "not_native_timeframe":
                        raise ValueError("participation_pair_native_volume_unit_changed")
                else:
                    expected_relation = (
                        "same_market"
                        if (metric.name == "spot_cvd") == (self.series.product == "SPOT")
                        else "cross_market_context"
                    )
                    if metric.relation_to_price != expected_relation or (
                        metric.status == "not_native_timeframe"
                    ) != (self.series.timeframe != "4h"):
                        raise ValueError("participation_pair_source_timeframe_changed")
            quantity = pair.quantity_oi
            if (
                quantity.unit != self.series.asset
                or quantity.relation_to_price
                != ("same_market" if self.series.product == "SWAP" else "cross_market_context")
                or (quantity.status == "not_native_timeframe") != (self.series.timeframe != "4h")
                or quantity.required_buckets is not None
                and quantity.required_buckets != pair.second.index - pair.first.index + 1
            ):
                raise ValueError("participation_pair_oi_scope_changed")
            if (
                pair.lifecycle == "watching"
                and pair.confirmation_close_ms is not None
                or pair.lifecycle == "expired"
                and self.event_time_ms < pair.expiry_close_ms
            ):
                raise ValueError("participation_pair_price_lifecycle_changed")
            for clock in (pair.confirmation_close_ms, pair.invalidation_close_ms):
                if clock is not None and (
                    clock < pair.formed_close_ms
                    or clock > min(self.event_time_ms, pair.expiry_close_ms)
                ):
                    raise ValueError("participation_pair_price_lifecycle_clock_changed")
        return self


class ParticipationInputReference(ResearchModel):
    source: ParticipationSource
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ParticipationComparisonContext(ResearchModel):
    schema_version: Literal["research-participation-comparison-context-v1"] = (
        "research-participation-comparison-context-v1"
    )
    as_of: datetime
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    product: Literal["SPOT", "SWAP"]
    four_hour: ParticipationComparisonFrame
    daily: ParticipationComparisonFrame | None = None
    daily_status: Literal[
        "not_requested", "not_known", "after_four_hour_close", "unreadable", "projected"
    ]
    spot: ParticipationInputReference
    swap: ParticipationInputReference
    oi: ParticipationInputReference
    knowledge_basis: Literal["publication_bound_derivation_not_first_observation"] = (
        "publication_bound_derivation_not_first_observation"
    )
    decision_use: Literal["descriptive_participation_no_direction_or_permission"] = (
        "descriptive_participation_no_direction_or_permission"
    )

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def scope(self):
        if self.four_hour.series.timeframe != "4h" or (self.daily is not None) != (
            self.daily_status == "projected"
        ):
            raise ValueError("participation_comparison_context_invalid")
        for kind in ("spot", "swap", "oi"):
            source = getattr(self, kind).source
            if (
                source.kind != kind
                or source.source_key
                not in {
                    f"coinglass:{self.asset}:flow",
                    f"coinglass:{self.asset}:participation:{kind}",
                }
                or source.published_at is not None
                and source.published_at > self.as_of
            ):
                raise ValueError("participation_comparison_source_changed")
        for frame in (self.four_hour, self.daily):
            if frame is None:
                continue
            if (
                frame.series.asset != self.asset
                or frame.series.product != self.product
                or frame.source_published_at > self.as_of
                or frame.event_time_ms > _epoch_ms(self.as_of)
            ):
                raise ValueError("participation_comparison_price_changed")
            for pair in frame.pairs:
                for metric in pair.metrics:
                    source = (
                        getattr(self, "spot" if metric.name == "spot_cvd" else "swap").source
                        if metric.name != "obv"
                        else None
                    )
                    expected = (
                        max(frame.source_published_at, source.published_at)
                        if source is not None and source.published_at is not None
                        else frame.source_published_at
                    )
                    if (
                        metric.knowledge_floor_at is not None
                        and metric.knowledge_floor_at != expected
                    ):
                        raise ValueError("participation_comparison_knowledge_changed")
                    if (
                        metric.status == "observed"
                        and source is not None
                        and source.published_at is None
                    ):
                        raise ValueError("participation_comparison_unpublished_source")
                quantity = pair.quantity_oi
                if quantity.knowledge_floor_at is not None and (
                    self.oi.source.published_at is None
                    or quantity.knowledge_floor_at
                    != max(frame.source_published_at, self.oi.source.published_at)
                ):
                    raise ValueError("participation_comparison_oi_knowledge_changed")
        if self.daily is not None and (
            self.daily.series.timeframe != "1d"
            or self.daily.event_time_ms > self.four_hour.event_time_ms
        ):
            raise ValueError("participation_comparison_daily_changed")
        if self.daily is not None and (
            self.daily.limit != self.four_hour.limit
            or self.daily.expiry_bars != self.four_hour.expiry_bars
        ):
            raise ValueError("participation_comparison_daily_parameters_changed")
        return self
