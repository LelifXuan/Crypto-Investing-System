"""Compact macro projections reuse source identities, not duplicated source bodies."""

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ExactResearchDecimal, ResearchHistory, ResearchModel
from app.schemas.research_macro_import import SPECS
from app.schemas.research_macro_release_context import (
    MacroForecastCandidate,
    MacroPairStatus,
    MacroPriceReaction,
    MacroReleaseHead,
    MacroSurprisePair,
)


class MacroMeasureComparison(ResearchModel):
    metric: str
    status: MacroPairStatus
    actual_fact_id: str | None
    forecast_id: str | None
    alternative_forecast_ids: tuple[str, ...] = Field(max_length=12)
    pre_release_basis: Literal["system_observed", "source_reported", "not_proven"]
    system_knowledge: Literal["before_release", "after_release", "unavailable"]
    difference_pp: ExactResearchDecimal | None
    classification: Literal["above", "in_line", "below", "unavailable"]
    vintage_disagreement: bool


class MacroReleaseAnalysis(ResearchModel):
    release: Literal["cpi", "ppi"]
    reference_month: str | None
    scheduled_at: datetime | None
    actual_head: MacroReleaseHead | None
    forecasts: tuple[MacroForecastCandidate, ...] = Field(max_length=48)
    comparisons: tuple[MacroMeasureComparison, ...] = Field(max_length=4)
    reactions: tuple[MacroPriceReaction, ...] = Field(max_length=2)
    classification: Literal[
        "unavailable",
        "actual_only",
        "forecast_only",
        "above_selected_forecasts",
        "below_selected_forecasts",
        "mixed_components",
        "in_line",
        "stale",
    ]
    price_response_is: Literal["independent_observation_not_macro_attribution"] = (
        "independent_observation_not_macro_attribution"
    )

    @field_validator("scheduled_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def identities(self):
        expected = {metric for metric, spec in SPECS.items() if spec[0] == self.release}
        if {p.metric for p in self.comparisons} != expected or len(self.comparisons) != 4:
            raise ValueError("macro_analysis_measure_set_invalid")
        manifest = {(c.forecast_id, c.metric): c for c in self.forecasts}
        if len(manifest) != len(self.forecasts):
            raise ValueError("macro_analysis_duplicate_forecast")
        if self.actual_head and (
            self.actual_head.release != self.release
            or self.actual_head.reference_month != self.reference_month
            or self.actual_head.event_time != self.scheduled_at
        ):
            raise ValueError("macro_analysis_actual_scope_invalid")
        actuals = (
            {m.record.fact.metric: m.record.fact_id for m in self.actual_head.measures}
            if self.actual_head
            else {}
        )
        for comparison in self.comparisons:
            if comparison.actual_fact_id != actuals.get(comparison.metric):
                raise ValueError("macro_analysis_actual_reference_invalid")
            refs = list(comparison.alternative_forecast_ids)
            if comparison.forecast_id:
                refs.append(comparison.forecast_id)
            if any((identity, comparison.metric) not in manifest for identity in refs):
                raise ValueError("macro_analysis_forecast_reference_invalid")
            actual = (
                next(
                    (
                        m
                        for m in self.actual_head.measures
                        if m.record.fact.metric == comparison.metric
                    ),
                    None,
                )
                if self.actual_head
                else None
            )
            MacroSurprisePair(
                metric=comparison.metric,
                status=comparison.status,
                actual=actual,
                selected=manifest.get((comparison.forecast_id, comparison.metric)),
                alternatives=tuple(
                    manifest[(identity, comparison.metric)]
                    for identity in comparison.alternative_forecast_ids
                ),
                pre_release_basis=comparison.pre_release_basis,
                system_knowledge=comparison.system_knowledge,
                difference_pp=comparison.difference_pp,
                classification=comparison.classification,
                vintage_disagreement=comparison.vintage_disagreement,
            )
        if (
            len({r.series.timeframe for r in self.reactions}) != len(self.reactions)
            or any(r.event_time != self.scheduled_at for r in self.reactions)
            or self.reactions
            and (self.actual_head is None or not self.actual_head.measures)
        ):
            raise ValueError("macro_analysis_reaction_scope_invalid")
        return self


class MacroAnalysisFrame(ResearchModel):
    as_of: datetime
    events: tuple[MacroReleaseAnalysis, ...] = Field(max_length=4)
    source_errors: tuple[str, ...] = Field(max_length=10)
    scan_limited: bool
    release_import_ids: tuple[str, ...] = Field(max_length=16)

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def known_inputs(self):
        for event in self.events:
            if event.actual_head:
                for actual in event.actual_head.measures:
                    if (
                        max(
                            actual.record.recorded_at,
                            actual.record.fact.available_at,
                            actual.record.fact.event_time,
                        )
                        > self.as_of
                    ):
                        raise ValueError("macro_analysis_actual_not_known")
            if any(c.known_at > self.as_of for c in event.forecasts):
                raise ValueError("macro_analysis_forecast_not_known")
            for reaction in event.reactions:
                if reaction.status == "observed" and (
                    max(
                        reaction.event_time,
                        reaction.source_available_at,
                        reaction.source_published_at,
                    )
                    > self.as_of
                    or datetime.fromtimestamp(reaction.after_close_ms // 1000, tz=self.as_of.tzinfo)
                    > self.as_of
                ):
                    raise ValueError("macro_analysis_reaction_not_known")
        identities = {
            m.import_id for e in self.events if e.actual_head for m in e.actual_head.measures
        }
        if set(self.release_import_ids) != identities or len(self.release_import_ids) != len(
            identities
        ):
            raise ValueError("macro_analysis_release_imports_invalid")
        return self


class ResearchMacroAnalysis(ResearchModel):
    schema_version: Literal["research-macro-analysis-v1"] = "research-macro-analysis-v1"
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    product: Literal["SPOT", "SWAP"]
    current: MacroAnalysisFrame
    previous: MacroAnalysisFrame | None
    change_kind: Literal[
        "not_compared",
        "same_cutoff",
        "coverage_changed",
        "same_evidence",
        "release_observation_changed",
        "release_input_revised",
        "expectation_observation_changed",
        "price_window_completed",
        "price_window_input_revised",
    ]
    source_scope: Literal["global_releases_plus_bound_market_prices"] = (
        "global_releases_plus_bound_market_prices"
    )

    @model_validator(mode="after")
    def scope(self):
        if self.previous and self.previous.as_of > self.current.as_of:
            raise ValueError("macro_analysis_previous_cutoff_invalid")
        for frame in (self.current, self.previous):
            if frame is not None and any(
                (r.series.asset, r.series.product) != (self.asset, self.product)
                for e in frame.events
                for r in e.reactions
            ):
                raise ValueError("macro_analysis_price_scope_invalid")
        return self
