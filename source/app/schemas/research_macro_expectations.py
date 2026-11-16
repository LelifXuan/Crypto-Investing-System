"""Independent provider forecasts with original and first-system knowledge clocks."""

import calendar
import re
from datetime import date, datetime, timedelta
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator, model_validator

from app.schemas.research import ExactResearchDecimal, ResearchHistory, ResearchModel
from app.schemas.research_macro import METRICS
from app.schemas.research_macro_import import SPECS, reference_month


class MacroExpectedMeasure(ResearchModel):
    metric: str
    source_label: str
    series: str
    change: Literal["mom", "yoy"]
    adjustment: Literal["SA", "NSA"]
    value: ExactResearchDecimal | None = Field(ge=-100, le=1000000)
    unit: Literal["percentage_points"] = "percentage_points"
    source_excerpt: str = Field(min_length=3, max_length=2000)
    locator: str = Field(min_length=3, max_length=500)

    @model_validator(mode="after")
    def supported_measure(self):
        spec = SPECS.get(self.metric)
        if (
            spec is None
            or spec[1:] != (self.series, self.change, self.adjustment)
            or METRICS.get(self.source_label) != (self.metric, self.unit)
        ):
            raise ValueError("macro_expectation_measure_scope_invalid")
        if self.value is not None:
            from decimal import Decimal

            values = re.findall(r"(?<![\w.])[+-]?\d+(?:\.\d+)?(?![\w.])", self.source_excerpt)
            if not any(Decimal(v) == self.value for v in values):
                raise ValueError("macro_expectation_value_absent_from_excerpt")
        return self


class MacroExpectationDefinition(ResearchModel):
    provider: Literal["investing_calendar", "forex_factory", "reuters_survey"]
    release: Literal["cpi", "ppi"]
    reference_month: str
    scheduled_at: datetime
    observed_at: datetime
    source_url: str = Field(max_length=2000)
    source_published_at: datetime | None = None
    source_published_on: date | None = None
    source_snapshot_at: datetime | None = None
    period_basis: Literal["explicit_source_period", "linked_official_release"]
    release_source_url: str | None = Field(default=None, max_length=2000)
    survey_method: Literal["not_exposed", "publisher_reports_economist_survey"] = "not_exposed"
    retrieval_method: Literal["codex_web_extract"] = "codex_web_extract"
    evidence_kind: Literal["tool_extracted_text"] = "tool_extracted_text"
    measures: tuple[MacroExpectedMeasure, ...] = Field(min_length=1, max_length=4)

    _month = field_validator("reference_month")(reference_month)

    @field_validator("scheduled_at", "observed_at", "source_published_at", "source_snapshot_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def source_and_clocks(self):
        url = urlsplit(self.source_url)
        allowed = (
            self.provider == "investing_calendar"
            and url.hostname in {"www.investing.com", "ng.investing.com"}
            and re.fullmatch(
                r"/news/(?:stock-market-news|economy-news)/[A-Za-z0-9-]{8,500}", url.path
            )
            and not url.query
            or self.provider == "forex_factory"
            and url.hostname == "www.forexfactory.com"
            and url.path == "/calendar"
            and re.fullmatch(r"day=[a-z]{3}\d{1,2}\.\d{4}", url.query)
            or self.provider == "reuters_survey"
            and url.hostname in {"www.reuters.com", "reuters.com"}
            and url.path.startswith(("/markets/", "/world/us/"))
            and not url.query
        )
        if (
            not allowed
            or url.scheme != "https"
            or url.username
            or url.password
            or url.port
            or url.fragment
        ):
            raise ValueError("macro_expectation_provider_url_invalid")
        if (
            self.source_published_at is not None
            and self.source_published_on is not None
            or any(
                v is not None and v > self.observed_at
                for v in (self.source_published_at, self.source_snapshot_at)
            )
            or self.source_published_on is not None
            and self.source_published_on > (self.observed_at + timedelta(hours=14)).date()
        ):
            raise ValueError("macro_expectation_source_clock_invalid")
        local = self.scheduled_at.astimezone(ZoneInfo("America/New_York"))
        if tuple(map(int, self.reference_month.split("-"))) >= (local.year, local.month):
            raise ValueError("macro_expectation_reference_period_invalid")
        expected = f"https://www.bls.gov/news.release/archives/{self.release}_{local:%m%d%Y}.htm"
        if self.period_basis == "linked_official_release" and self.release_source_url != expected:
            raise ValueError("macro_expectation_official_link_invalid")
        if self.period_basis == "explicit_source_period" and self.release_source_url not in {
            None,
            expected,
        }:
            raise ValueError("macro_expectation_official_link_invalid")
        if (self.provider == "reuters_survey") != (
            self.survey_method == "publisher_reports_economist_survey"
        ):
            raise ValueError("macro_expectation_survey_basis_invalid")
        if len({m.metric for m in self.measures}) != len(self.measures) or any(
            SPECS[m.metric][0] != self.release for m in self.measures
        ):
            raise ValueError("macro_expectation_release_or_duplicate_invalid")
        return self


class MacroExpectationImport(MacroExpectationDefinition):
    schema_version: Literal["research-macro-expectation-input-v1"] = (
        "research-macro-expectation-input-v1"
    )
    source_text: str = Field(min_length=30, max_length=200000)

    @model_validator(mode="after")
    def excerpts(self):
        if any(m.source_excerpt not in self.source_text for m in self.measures):
            raise ValueError("macro_expectation_excerpt_absent_from_text")
        year, month = map(int, self.reference_month.split("-"))
        if self.period_basis == "explicit_source_period" and not re.search(
            rf"\b{calendar.month_name[month]}\s+{year}\b", self.source_text, flags=re.I
        ):
            raise ValueError("macro_expectation_period_absent_from_text")
        if self.provider == "reuters_survey" and not re.search(
            r"(?:economists?\s+(?:polled|surveyed)|poll\s+of\s+economists?)",
            self.source_text,
            flags=re.I,
        ):
            raise ValueError("macro_expectation_survey_claim_absent")
        return self


class CuratedMacroExpectation(MacroExpectationDefinition):
    schema_version: Literal["research-macro-expectation-v1"] = "research-macro-expectation-v1"
    input_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_document_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    authenticity_check: Literal["not_independently_verified"] = "not_independently_verified"


class MacroExpectationRecord(ResearchModel):
    forecast_id: str = Field(pattern=r"^research-forecast:[0-9a-f]{64}$")
    recorded_at: datetime
    forecast: CuratedMacroExpectation

    @field_validator("recorded_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def first_known(self):
        if self.forecast.observed_at > self.recorded_at:
            raise ValueError("macro_expectation_observed_after_recorded")
        return self


class MacroExpectationPage(ResearchModel):
    schema_version: Literal["research-macro-expectation-page-v1"] = (
        "research-macro-expectation-page-v1"
    )
    as_of: datetime
    release: Literal["cpi", "ppi"]
    records: tuple[MacroExpectationRecord, ...] = Field(max_length=32)
    unreadable_records: int = Field(ge=0, le=32)
    scan_limited: bool


class MacroExpectationVerification(ResearchModel):
    forecast_id: str = Field(pattern=r"^research-forecast:[0-9a-f]{64}$")
    matched: Literal[True] = True
    referenced_documents: Literal[2] = 2
    network_used: Literal[False] = False
    authenticity_check: Literal["not_independently_verified"] = "not_independently_verified"
