"""Independent published taker/OI inputs and price-bound OBV/CVD projections."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import (
    ExactResearchDecimal,
    ResearchHistory,
    ResearchModel,
    ResearchSeries,
)
from app.schemas.research_momentum import MomentumDecimal, _epoch_ms

DURATION = 14_400_000
ParticipationKind = Literal["spot", "swap", "oi"]
ScopeBasis = Literal[
    "published_source_claim_not_archived_request", "archived_request_verified", "not_observed"
]
SOURCE_PATHS = {
    "spot": "/api/spot/taker-buy-sell-volume/history",
    "swap": "/api/futures/v2/taker-buy-sell-volume/history",
    "oi": "/api/futures/open-interest/history",
}


def _utc(value):
    return ResearchHistory.aware_utc(value) if value is not None else None


def _ordered(rows):
    stamps = [row.open_ms for row in rows]
    if stamps != sorted(set(stamps)):
        raise ValueError("participation_rows_ambiguous")


class ParticipationSource(ResearchModel):
    kind: ParticipationKind
    availability: Literal["ready", "stale", "source_unavailable", "not_observed"]
    source_key: str
    attempt_id: str | None = Field(None, pattern=r"^research-attempt:[0-9a-f]{32}$")
    published_at: datetime | None = None
    checked_at: datetime | None = None
    source_document: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    request_document: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    response_received_at: datetime | None = None
    closed_cutoff_ms: int | None = Field(None, ge=0, strict=True)
    close_clock_basis: Literal[
        "joint_fact_witness", "archived_response_received_at", "not_observed"
    ] = "not_observed"
    close_witness_fact_id: str | None = Field(None, pattern=r"^research:[0-9a-f]{64}$")
    scope_basis: ScopeBasis = "not_observed"
    latest_attempt_id: str | None = Field(None, pattern=r"^research-attempt:[0-9a-f]{32}$")
    latest_error_code: str | None = Field(None, max_length=250)
    error_code: str | None = Field(None, max_length=250)
    read_fallback: bool = False

    @field_validator("published_at", "checked_at", "response_received_at")
    @classmethod
    def utc(cls, value):
        return _utc(value)

    @model_validator(mode="after")
    def source_state(self):
        exists = self.availability in {"ready", "stale"}
        fields = (self.attempt_id, self.published_at, self.checked_at, self.source_document)
        if any((v is not None) != exists for v in fields):
            raise ValueError("participation_source_state_invalid")
        if exists:
            if self.checked_at > self.published_at or self.scope_basis == "not_observed":
                raise ValueError("participation_source_clock_invalid")
            if (self.request_document is not None) != (
                self.scope_basis == "archived_request_verified"
            ):
                raise ValueError("participation_source_scope_invalid")
            if (
                self.closed_cutoff_ms is None
                or self.closed_cutoff_ms % DURATION
                or self.closed_cutoff_ms > _epoch_ms(self.checked_at)
            ):
                raise ValueError("participation_source_closed_clock_invalid")
            if self.scope_basis == "archived_request_verified":
                if (
                    self.close_clock_basis != "archived_response_received_at"
                    or self.response_received_at is None
                    or self.response_received_at > self.checked_at
                    or self.closed_cutoff_ms > _epoch_ms(self.response_received_at)
                    or self.close_witness_fact_id is not None
                ):
                    raise ValueError("participation_source_received_clock_invalid")
            elif (
                self.close_clock_basis != "joint_fact_witness"
                or self.close_witness_fact_id is None
                or self.response_received_at is not None
            ):
                raise ValueError("participation_source_witness_invalid")
        elif self.scope_basis != "not_observed" or self.request_document is not None:
            raise ValueError("participation_missing_source_scope_invalid")
        elif (
            self.closed_cutoff_ms is not None
            or self.response_received_at is not None
            or self.close_witness_fact_id is not None
            or self.close_clock_basis != "not_observed"
        ):
            raise ValueError("participation_missing_source_clock_invalid")
        return self


class ParticipationRequestDocument(ResearchModel):
    version: Literal["coinglass-public-request-v1"] = "coinglass-public-request-v1"
    method: Literal["GET"] = "GET"
    source_url: str
    parameters: dict[str, str]
    received_at: datetime
    # Failed responses also need an auditable envelope; only 2xx can back ready data.
    status_code: int = Field(ge=100, le=599, strict=True)
    body_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("received_at")
    @classmethod
    def utc(cls, value):
        return _utc(value)

    @field_validator("source_url")
    @classmethod
    def url(cls, value):
        if value not in {"https://open-api-v4.coinglass.com" + p for p in SOURCE_PATHS.values()}:
            raise ValueError("participation_request_url_invalid")
        return value

    @field_validator("parameters")
    @classmethod
    def parameters_without_credentials(cls, value):
        allowed = {"exchange", "symbol", "interval", "limit", "unit", "start_time", "end_time"}
        if not value or set(value) - allowed or any(len(v) > 200 for v in value.values()):
            raise ValueError("participation_request_parameters_invalid")
        return value


class ParticipationPublication(ResearchModel):
    participation_version: Literal["reported-okx-participation-v1"] = (
        "reported-okx-participation-v1"
    )
    participation_asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    participation_kind: ParticipationKind
    status: Literal["ready", "source_unavailable"]
    checked_at: datetime
    error_code: str | None = Field(None, pattern=r"^[A-Za-z0-9_:.\-]{1,160}$")
    bucket_count: int | None = Field(None, ge=1, le=1000, strict=True)
    participation_body_sha256: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    participation_request_sha256: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    catalog_document_sha256: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    archive_document_hashes: tuple[str, ...] = Field(max_length=3)

    @field_validator("checked_at")
    @classmethod
    def utc(cls, value):
        return _utc(value)

    @model_validator(mode="after")
    def publication(self):
        documents = [
            v
            for v in (
                self.participation_body_sha256,
                self.participation_request_sha256,
                self.catalog_document_sha256,
            )
            if v is not None
        ]
        if len(set(self.archive_document_hashes)) != len(self.archive_document_hashes) or set(
            self.archive_document_hashes
        ) != set(documents):
            raise ValueError("participation_publication_references_invalid")
        if self.status == "ready":
            if len(documents) != 3 or self.bucket_count is None or self.error_code is not None:
                raise ValueError("participation_ready_publication_invalid")
        elif self.bucket_count is not None or not self.error_code:
            raise ValueError("participation_failed_publication_invalid")
        return self


class TakerBucket(ResearchModel):
    open_ms: int = Field(ge=0, strict=True)
    buy_usd: ExactResearchDecimal = Field(ge=0)
    sell_usd: ExactResearchDecimal = Field(ge=0)
    row_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def aligned(self):
        if self.open_ms % DURATION:
            raise ValueError("participation_bucket_unaligned")
        return self


class QuantityOIBucket(ResearchModel):
    open_ms: int = Field(ge=0, strict=True)
    open: ExactResearchDecimal = Field(ge=0)
    high: ExactResearchDecimal = Field(ge=0)
    low: ExactResearchDecimal = Field(ge=0)
    close: ExactResearchDecimal = Field(ge=0)
    row_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def aligned_range(self):
        if (
            self.open_ms % DURATION
            or self.high < max(self.open, self.close, self.low)
            or self.low > min(self.open, self.close, self.high)
        ):
            raise ValueError("participation_oi_bucket_invalid")
        return self


def _input_clock(source, buckets):
    _ordered(buckets)
    if buckets and (
        source.published_at is None
        or any(b.open_ms + DURATION > source.closed_cutoff_ms for b in buckets)
    ):
        raise ValueError("participation_input_clock_invalid")


class TakerInput(ResearchModel):
    version: Literal["published-taker-input-v1"] = "published-taker-input-v1"
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    product: Literal["SPOT", "SWAP"]
    source: ParticipationSource
    buckets: tuple[TakerBucket, ...] = Field(default=(), max_length=1000)
    unit: Literal["provider_USD_not_USDT"] = "provider_USD_not_USDT"
    knowledge_basis: Literal["publication_bound_derivation_not_first_observation"] = (
        "publication_bound_derivation_not_first_observation"
    )

    @model_validator(mode="after")
    def scope(self):
        if self.source.kind != ("spot" if self.product == "SPOT" else "swap"):
            raise ValueError("participation_taker_scope_invalid")
        if self.source.source_key not in {
            f"coinglass:{self.asset}:flow",
            f"coinglass:{self.asset}:participation:{self.source.kind}",
        }:
            raise ValueError("participation_taker_source_invalid")
        _input_clock(self.source, self.buckets)
        return self


class QuantityOIInput(ResearchModel):
    version: Literal["published-quantity-oi-input-v1"] = "published-quantity-oi-input-v1"
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    source: ParticipationSource
    buckets: tuple[QuantityOIBucket, ...] = Field(default=(), max_length=1000)
    knowledge_basis: Literal["publication_bound_derivation_not_first_observation"] = (
        "publication_bound_derivation_not_first_observation"
    )

    @model_validator(mode="after")
    def scope(self):
        if self.source.kind != "oi":
            raise ValueError("participation_oi_scope_invalid")
        if self.source.source_key not in {
            f"coinglass:{self.asset}:flow",
            f"coinglass:{self.asset}:participation:oi",
        }:
            raise ValueError("participation_oi_source_invalid")
        _input_clock(self.source, self.buckets)
        return self


class ParticipationPriceFrame(ResearchModel):
    snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    history_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    series: ResearchSeries
    source_published_at: datetime
    event_time_ms: int = Field(ge=0, strict=True)
    closed_bars: int = Field(ge=1, le=5000, strict=True)
    limit: int = Field(ge=1, le=480, strict=True)

    @field_validator("source_published_at")
    @classmethod
    def utc(cls, value):
        return _utc(value)


class OBVPoint(ResearchModel):
    close_ms: int = Field(ge=0, strict=True)
    value: MomentumDecimal
    delta: MomentumDecimal | None = None


class OBVTrace(ParticipationPriceFrame):
    version: Literal["obv-first-close-zero-decimal64-v1"] = "obv-first-close-zero-decimal64-v1"
    status: Literal["ready", "history_gapped", "unsupported_profile", "unsupported_precision"]
    unit: str
    origin_close_ms: int | None = Field(None, ge=0, strict=True)
    points: tuple[OBVPoint, ...] = Field(default=(), max_length=480)
    knowledge_basis: Literal["archive_prefix_not_historical_signal"] = (
        "archive_prefix_not_historical_signal"
    )
    decision_use: Literal["descriptive_participation_no_direction_or_permission"] = (
        "descriptive_participation_no_direction_or_permission"
    )

    @model_validator(mode="after")
    def trace(self):
        n, duration = min(self.limit, self.closed_bars), self.series.duration_ms
        if self.unit != (self.series.asset if self.series.product == "SPOT" else "contracts"):
            raise ValueError("participation_obv_unit_invalid")
        if self.status == "ready":
            if (
                len(self.points) != n
                or self.origin_close_ms != self.event_time_ms - (self.closed_bars - 1) * duration
                or any(
                    p.close_ms != self.event_time_ms - (n - i - 1) * duration
                    or (p.delta is None) != (p.close_ms == self.origin_close_ms)
                    for i, p in enumerate(self.points)
                )
            ):
                raise ValueError("participation_obv_trace_invalid")
        elif self.points or self.origin_close_ms is not None:
            raise ValueError("participation_obv_unavailable_trace")
        return self


class ParticipationCoverageFrame(ParticipationPriceFrame):
    as_of: datetime
    source: ParticipationSource
    participation_input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    requested_start_open_ms: int = Field(ge=0, strict=True)
    expected_buckets: int = Field(ge=1, le=480, strict=True)
    actual_buckets: int = Field(ge=0, le=480, strict=True)
    missing_buckets: int = Field(ge=0, le=480, strict=True)
    status: Literal["ready", "partial_coverage", "coverage_missing", "unsupported_precision"]
    knowledge_basis: Literal["publication_bound_derivation_not_first_observation"] = (
        "publication_bound_derivation_not_first_observation"
    )
    decision_use: Literal["descriptive_participation_no_direction_or_permission"] = (
        "descriptive_participation_no_direction_or_permission"
    )

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return _utc(value)

    @model_validator(mode="after")
    def coverage(self):
        if (
            self.series.timeframe != "4h"
            or self.source_published_at > self.as_of
            or self.event_time_ms % DURATION
            or self.event_time_ms > _epoch_ms(self.as_of)
            or self.expected_buckets != min(self.limit, self.closed_bars)
            or self.source.published_at is not None
            and self.source.published_at > self.as_of
            or self.requested_start_open_ms % DURATION
            or self.event_time_ms - self.requested_start_open_ms != self.expected_buckets * DURATION
            or self.missing_buckets != self.expected_buckets - self.actual_buckets
        ):
            raise ValueError("participation_coverage_invalid")
        expected = (
            "ready"
            if not self.missing_buckets
            else "partial_coverage"
            if self.actual_buckets
            else "coverage_missing"
        )
        if self.status != expected and self.status != "unsupported_precision":
            raise ValueError("participation_coverage_status_invalid")
        return self


class CVDPoint(ResearchModel):
    close_ms: int = Field(ge=0, strict=True)
    value: MomentumDecimal
    delta: MomentumDecimal
    segment_id: str = Field(pattern=r"^research-cvd-segment:[0-9a-f]{64}$")
    row_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class CVDSegment(ResearchModel):
    segment_id: str = Field(pattern=r"^research-cvd-segment:[0-9a-f]{64}$")
    origin_open_ms: int = Field(ge=0, strict=True)
    last_close_ms: int = Field(ge=0, strict=True)
    buckets: int = Field(ge=1, le=1000, strict=True)
    restart_reason: Literal["capture_start", "coverage_gap"]
    delta: MomentumDecimal

    @model_validator(mode="after")
    def contiguous(self):
        if (
            self.origin_open_ms % DURATION
            or self.last_close_ms - self.origin_open_ms != self.buckets * DURATION
        ):
            raise ValueError("participation_cvd_segment_invalid")
        return self


class CVDTrace(ParticipationCoverageFrame):
    version: Literal["reported-taker-cvd-segments-decimal64-v1"] = (
        "reported-taker-cvd-segments-decimal64-v1"
    )
    flow_product: Literal["SPOT", "SWAP"]
    relation_to_price: Literal["same_market", "cross_market_context"]
    unit: Literal["provider_USD_not_USDT"] = "provider_USD_not_USDT"
    origin_basis: Literal["first_available_bucket_not_market_origin"] = (
        "first_available_bucket_not_market_origin"
    )
    comparison_basis: Literal["intervening_raw_delta_sum_not_rounded_cumulative_levels"] = (
        "intervening_raw_delta_sum_not_rounded_cumulative_levels"
    )
    points: tuple[CVDPoint, ...] = Field(default=(), max_length=480)
    segments: tuple[CVDSegment, ...] = Field(default=(), max_length=480)

    @model_validator(mode="after")
    def trace(self):
        if (
            self.source.kind != ("spot" if self.flow_product == "SPOT" else "swap")
            or self.relation_to_price
            != (
                "same_market"
                if self.series.product == self.flow_product
                else "cross_market_context"
            )
            or self.actual_buckets != len(self.points)
        ):
            raise ValueError("participation_cvd_scope_invalid")
        segments = {s.segment_id: s for s in self.segments}
        if (
            len(segments) != len(self.segments)
            or set(segments) != {p.segment_id for p in self.points}
            or any(s.last_close_ms > self.event_time_ms for s in self.segments)
            or any(
                b.origin_open_ms <= a.last_close_ms
                for a, b in zip(self.segments, self.segments[1:], strict=False)
            )
        ):
            raise ValueError("participation_cvd_segment_reference_invalid")
        stamps = [p.close_ms for p in self.points]
        if (
            stamps != sorted(set(stamps))
            or any(
                p.close_ms % DURATION
                or not self.requested_start_open_ms < p.close_ms <= self.event_time_ms
                or not segments[p.segment_id].origin_open_ms
                < p.close_ms
                <= segments[p.segment_id].last_close_ms
                for p in self.points
            )
            or self.status == "unsupported_precision"
            and self.points
        ):
            raise ValueError("participation_cvd_point_invalid")
        return self


class QuantityOIPoint(ResearchModel):
    close_ms: int = Field(ge=0, strict=True)
    quantity: MomentumDecimal = Field(ge=0)
    previous_quantity: MomentumDecimal | None = Field(None, ge=0)
    change: MomentumDecimal | None = None
    percent_change: MomentumDecimal | None = None
    row_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def pair(self):
        if (self.change is not None) != (self.previous_quantity is not None) or (
            self.percent_change is not None
        ) != (self.previous_quantity is not None and self.previous_quantity != 0):
            raise ValueError("participation_oi_pair_invalid")
        return self


class QuantityOITrace(ParticipationCoverageFrame):
    version: Literal["reported-quantity-oi-4h-decimal64-v1"] = (
        "reported-quantity-oi-4h-decimal64-v1"
    )
    unit: str
    oi_product: Literal["SWAP"] = "SWAP"
    relation_to_price: Literal["same_market", "cross_market_context"]
    points: tuple[QuantityOIPoint, ...] = Field(default=(), max_length=480)

    @model_validator(mode="after")
    def trace(self):
        stamps = [p.close_ms for p in self.points]
        if (
            self.source.kind != "oi"
            or self.unit != self.series.asset
            or self.relation_to_price
            != ("same_market" if self.series.product == "SWAP" else "cross_market_context")
            or self.actual_buckets != len(self.points)
            or stamps != sorted(set(stamps))
            or any(
                t % DURATION or not self.requested_start_open_ms < t <= self.event_time_ms
                for t in stamps
            )
            or self.status == "unsupported_precision"
            and self.points
        ):
            raise ValueError("participation_oi_trace_invalid")
        return self


class ParticipationInterval(ResearchModel):
    first_open_ms: int = Field(ge=0, strict=True)
    second_open_ms: int = Field(ge=0, strict=True)
    required_buckets: int = Field(ge=2, le=1000, strict=True)
    actual_buckets: int = Field(ge=0, le=1000, strict=True)
    status: Literal["observed", "coverage_missing", "unsupported_precision"]
    delta: MomentumDecimal | None = None
    known_at: datetime | None = None
    comparison_basis: Literal["intervening_raw_delta_sum_not_rounded_cumulative_levels"] = (
        "intervening_raw_delta_sum_not_rounded_cumulative_levels"
    )

    @field_validator("known_at")
    @classmethod
    def utc(cls, value):
        return _utc(value)

    @model_validator(mode="after")
    def interval(self):
        observed = self.status == "observed"
        if (
            self.first_open_ms % DURATION
            or self.second_open_ms % DURATION
            or self.required_buckets != (self.second_open_ms - self.first_open_ms) // DURATION + 1
            or self.actual_buckets > self.required_buckets
            or (self.delta is not None) != observed
            or (self.known_at is not None) != observed
            or observed
            and self.actual_buckets != self.required_buckets
        ):
            raise ValueError("participation_interval_invalid")
        return self


class ResearchParticipationContext(ResearchModel):
    version: Literal["research-participation-v1"] = "research-participation-v1"
    as_of: datetime
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    product: Literal["SPOT", "SWAP"]
    four_hour: OBVTrace
    daily: OBVTrace | None = None
    daily_status: Literal[
        "not_requested", "not_known", "after_four_hour_close", "projected", "unreadable"
    ]
    spot_cvd: CVDTrace
    swap_cvd: CVDTrace
    quantity_oi: QuantityOITrace

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return _utc(value)

    @model_validator(mode="after")
    def scope(self):
        frames = [self.four_hour, self.spot_cvd, self.swap_cvd, self.quantity_oi]
        if any(
            (f.series.asset, f.series.product, f.series.timeframe)
            != (self.asset, self.product, "4h")
            for f in frames
        ):
            raise ValueError("participation_context_scope_invalid")
        if any(
            (f.snapshot_id, f.input_hash, f.history_document, f.event_time_ms)
            != (
                self.four_hour.snapshot_id,
                self.four_hour.input_hash,
                self.four_hour.history_document,
                self.four_hour.event_time_ms,
            )
            for f in frames
        ) or any(f.source_published_at > self.as_of for f in frames):
            raise ValueError("participation_context_price_binding_invalid")
        if (
            any(f.as_of != self.as_of for f in (self.spot_cvd, self.swap_cvd, self.quantity_oi))
            or self.spot_cvd.flow_product != "SPOT"
            or self.swap_cvd.flow_product != "SWAP"
        ):
            raise ValueError("participation_context_source_binding_invalid")
        if self.daily is not None and (
            self.daily.series.asset,
            self.daily.series.product,
            self.daily.series.timeframe,
        ) != (self.asset, self.product, "1d"):
            raise ValueError("participation_daily_scope_invalid")
        if (
            (self.daily is not None) != (self.daily_status == "projected")
            or self.daily is not None
            and (
                self.daily.event_time_ms > self.four_hour.event_time_ms
                or self.daily.source_published_at > self.as_of
            )
        ):
            raise ValueError("participation_daily_clock_invalid")
        return self
