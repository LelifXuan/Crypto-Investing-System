"""Known release heads and independent closed-bar reactions, never causal claims."""

from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.quant.macro import macro_decimal, price_returns, reaction_sample_hash
from app.schemas.research import (
    EvidenceRecord,
    ExactResearchDecimal,
    ResearchHistory,
    ResearchModel,
    ResearchSeries,
)
from app.schemas.research_macro_import import SPECS


class SelectedMacroActual(ResearchModel):
    import_id: str = Field(pattern=r"^research-macro-import:[0-9a-f]{64}$")
    record: EvidenceRecord


class MacroReleaseHead(ResearchModel):
    release: Literal["cpi", "ppi"]
    status: Literal["ready", "partial", "stale", "source_unavailable"]
    reference_month: str | None = None
    newest_observed_month: str | None = None
    measures: tuple[SelectedMacroActual, ...] = Field(max_length=4)
    event_time: datetime | None = None
    issues: tuple[
        Literal["archive_unreadable", "scan_limit_reached", "release_time_conflict"], ...
    ] = Field(default=(), max_length=3)
    head_policy: Literal["latest_period_then_latest_known_per_measure-v1"] = (
        "latest_period_then_latest_known_per_measure-v1"
    )
    report_basis: Literal["observed_report_versions_not_asserted_first_print"] = (
        "observed_report_versions_not_asserted_first_print"
    )

    @field_validator("event_time")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def scope(self):
        metrics = []
        for selected in self.measures:
            fact = selected.record.fact
            spec = SPECS.get(fact.metric)
            if (
                not spec
                or spec[0] != self.release
                or fact.asset != "GLOBAL"
                or fact.family != "macro"
                or fact.source != "bls_curated"
                or fact.unit != "percentage_points"
                or fact.metadata.get("reference_month") != self.reference_month
                or (
                    fact.metadata.get("series"),
                    fact.metadata.get("change"),
                    fact.metadata.get("adjustment"),
                )
                != spec[1:]
                or set(fact.values) != {"actual"}
            ):
                raise ValueError("macro_release_head_measure_invalid")
            metrics.append(fact.metric)
        if (
            len(metrics) != len(set(metrics))
            or not self.measures
            and self.status != "source_unavailable"
        ):
            raise ValueError("macro_release_head_status_invalid")
        times = {m.record.fact.event_time for m in self.measures}
        if self.event_time is not None and times != {self.event_time}:
            raise ValueError("macro_release_head_time_invalid")
        if self.status == "ready" and (len(metrics) != 4 or self.issues or self.event_time is None):
            raise ValueError("macro_release_head_incomplete")
        return self


class MacroPriceReaction(ResearchModel):
    formula_version: Literal["macro-closed-bar-reaction-v1"] = "macro-closed-bar-reaction-v1"
    series: ResearchSeries
    event_time: datetime
    status: Literal[
        "observed",
        "source_unavailable",
        "outside_history",
        "not_yet_closed",
        "history_gap",
        "invalid_prices",
        "not_known_at_cutoff",
    ]
    snapshot_id: str | None = Field(default=None, pattern=r"^research-price:[0-9a-f]{64}$")
    input_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    history_document: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    source_available_at: datetime | None = None
    source_published_at: datetime | None = None
    sample_input_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    before_close_ms: int | None = Field(default=None, ge=0, strict=True)
    after_close_ms: int | None = Field(default=None, ge=0, strict=True)
    before_close: ExactResearchDecimal | None = Field(default=None, gt=0)
    after_close: ExactResearchDecimal | None = Field(default=None, gt=0)
    price_change: ExactResearchDecimal | None = None
    percent_change: ExactResearchDecimal | None = None
    before_event_gap_ms: int | None = Field(default=None, ge=0, strict=True)
    after_event_gap_ms: int | None = Field(default=None, ge=0, strict=True)
    basis: Literal["closed_bar_bracket_not_intraday_event_return"] = (
        "closed_bar_bracket_not_intraday_event_return"
    )
    numeric_method: Literal["exact_price_fraction_half_even_64_significant"] = (
        "exact_price_fraction_half_even_64_significant"
    )
    attribution: Literal["not_isolated"] = "not_isolated"

    @field_validator("event_time", "source_available_at", "source_published_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def complete_observation(self):
        fields = [
            self.before_close_ms,
            self.after_close_ms,
            self.before_close,
            self.after_close,
            self.price_change,
            self.percent_change,
            self.before_event_gap_ms,
            self.after_event_gap_ms,
            self.sample_input_hash,
        ]
        if self.status == "observed":
            if (
                any(v is None for v in fields)
                or self.snapshot_id is None
                or self.history_document is None
                or self.input_hash is None
                or self.source_available_at is None
                or self.source_published_at is None
            ):
                raise ValueError("macro_reaction_observation_incomplete")
            if self.after_close_ms - self.before_close_ms != self.series.duration_ms:
                raise ValueError("macro_reaction_not_adjacent")
            event_ms = (self.event_time - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(
                milliseconds=1
            )
            if (
                self.before_close_ms % self.series.duration_ms
                or self.before_event_gap_ms != event_ms - self.before_close_ms
                or self.after_event_gap_ms != self.after_close_ms - event_ms
                or self.after_event_gap_ms <= 0
            ):
                raise ValueError("macro_reaction_bracket_invalid")
            if (self.price_change, self.percent_change) != price_returns(
                self.before_close, self.after_close
            ):
                raise ValueError("macro_reaction_return_invalid")
            if self.sample_input_hash != reaction_sample_hash(
                self.series,
                self.before_close_ms,
                self.before_close,
                self.after_close_ms,
                self.after_close,
            ):
                raise ValueError("macro_reaction_sample_hash_invalid")
        elif any(v is not None for v in fields):
            raise ValueError("macro_reaction_missing_has_values")
        return self


class MacroForecastCandidate(ResearchModel):
    forecast_id: str = Field(pattern=r"^research-forecast:[0-9a-f]{64}$")
    source_attempt_id: str | None = Field(default=None, pattern=r"^research-attempt:[0-9a-f]{32}$")
    provider: Literal["investing_calendar", "forex_factory", "reuters_survey"]
    metric: str
    reference_month: str | None
    period_basis: Literal[
        "explicit_source_period", "linked_official_release", "scheduled_event_link"
    ]
    series: str
    change: Literal["mom", "yoy"]
    adjustment: Literal["SA", "NSA"]
    unit: Literal["percentage_points"] = "percentage_points"
    value: ExactResearchDecimal | None
    scheduled_at: datetime
    known_at: datetime
    source_published_at: datetime | None = None
    source_published_on: date | None = None
    source_snapshot_at: datetime | None = None
    source_url: str
    source_kind: Literal["curated_tool_extract", "native_weekly_feed"]
    survey_method: Literal["not_exposed", "publisher_reports_economist_survey"]
    input_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_document_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("scheduled_at", "known_at", "source_published_at", "source_snapshot_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def scope(self):
        spec = SPECS.get(self.metric)
        if spec is None or (self.series, self.change, self.adjustment) != spec[1:]:
            raise ValueError("macro_forecast_candidate_scope_invalid")
        return self


MacroPairStatus = Literal[
    "paired",
    "unavailable",
    "actual_only",
    "forecast_only",
    "scope_mismatch",
    "ambiguous_event",
    "unproven_pre_release",
    "conflicting_vintage",
    "stale_actual",
    "missing_forecast_value",
]


class MacroSurprisePair(ResearchModel):
    metric: str
    status: MacroPairStatus
    actual: SelectedMacroActual | None
    selected: MacroForecastCandidate | None
    alternatives: tuple[MacroForecastCandidate, ...] = Field(max_length=12)
    pre_release_basis: Literal["system_observed", "source_reported", "not_proven"]
    system_knowledge: Literal["before_release", "after_release", "unavailable"]
    difference_pp: ExactResearchDecimal | None = None
    classification: Literal["above", "in_line", "below", "unavailable"] = "unavailable"
    vintage_disagreement: bool = False
    comparison_basis: Literal["specific_provider_snapshot_not_asserted_final_market_consensus"] = (
        "specific_provider_snapshot_not_asserted_final_market_consensus"
    )

    @model_validator(mode="after")
    def values(self):
        if self.status == "paired":
            if (
                self.actual is None
                or self.selected is None
                or self.selected.value is None
                or self.difference_pp is None
                or self.pre_release_basis == "not_proven"
            ):
                raise ValueError("macro_pair_incomplete")
            fact = self.actual.record.fact
            if (
                fact.metric != self.metric
                or self.selected.metric != self.metric
                or self.selected.scheduled_at != fact.event_time
                or self.selected.reference_month not in {None, fact.metadata.get("reference_month")}
                or self.difference_pp
                != macro_decimal(Fraction(fact.values["actual"]) - Fraction(self.selected.value))
            ):
                raise ValueError("macro_pair_measure_or_difference_invalid")
            sign = (
                "above"
                if self.difference_pp > 0
                else "below"
                if self.difference_pp < 0
                else "in_line"
            )
            if self.classification != sign:
                raise ValueError("macro_pair_classification_invalid")
        elif self.difference_pp is not None or self.classification != "unavailable":
            raise ValueError("macro_unpaired_has_surprise")
        return self
