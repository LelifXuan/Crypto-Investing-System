"""Curated BLS release observations; extracted text is never an HTTP original."""

import calendar
import re
from datetime import datetime
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator, model_validator

from app.schemas.research import (
    EvidenceRecord,
    ExactResearchDecimal,
    ResearchHistory,
    ResearchModel,
)

Release = Literal["cpi", "ppi"]
SPECS = {
    "us_cpi_mom": ("cpi", "all_items", "mom", "SA"),
    "us_cpi_yoy": ("cpi", "all_items", "yoy", "NSA"),
    "us_core_cpi_mom": ("cpi", "less_food_energy", "mom", "SA"),
    "us_core_cpi_yoy": ("cpi", "less_food_energy", "yoy", "NSA"),
    "us_ppi_mom": ("ppi", "final_demand", "mom", "SA"),
    "us_ppi_yoy": ("ppi", "final_demand", "yoy", "NSA"),
    "us_core_ppi_mom": ("ppi", "final_demand_less_food_energy", "mom", "SA"),
    "us_core_ppi_yoy": ("ppi", "final_demand_less_food_energy", "yoy", "NSA"),
}


def reference_month(value):
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value) or value[:4] == "0000":
        raise ValueError("macro_reference_month_invalid")
    return value


class MacroReleaseMeasure(ResearchModel):
    metric: str
    series: str
    change: Literal["mom", "yoy"]
    adjustment: Literal["SA", "NSA"]
    value: ExactResearchDecimal = Field(ge=-100, le=1000000)
    source_excerpt: str = Field(min_length=3, max_length=4000)
    locator: str = Field(min_length=3, max_length=500)
    provisional: bool = Field(strict=True)

    @model_validator(mode="after")
    def supported_measure(self):
        spec = SPECS.get(self.metric)
        if spec is None or spec[1:] != (self.series, self.change, self.adjustment):
            raise ValueError("macro_release_measure_scope_invalid")
        # This checks transcription only, not economic semantics or source authenticity.
        numbers = re.findall(r"(?<![\w.])[+-]?\d+(?:\.\d+)?(?![\w.])", self.source_excerpt)
        if not any(Decimal(number) == self.value for number in numbers):
            raise ValueError("macro_release_value_absent_from_excerpt")
        return self


class MacroReleaseImport(ResearchModel):
    schema_version: Literal["research-macro-release-input-v1"] = "research-macro-release-input-v1"
    release: Release
    reference_month: str
    published_at: datetime
    observed_at: datetime
    source_url: str = Field(max_length=2000)
    retrieval_method: Literal["codex_web_extract"] = "codex_web_extract"
    evidence_kind: Literal["tool_extracted_text"] = "tool_extracted_text"
    report_version: Literal["observed_report_version"] = "observed_report_version"
    source_text: str = Field(min_length=30, max_length=500000)
    measures: tuple[MacroReleaseMeasure, ...] = Field(min_length=1, max_length=4)

    _month = field_validator("reference_month")(reference_month)

    @field_validator("published_at", "observed_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def coherent_source(self):
        local = self.published_at.astimezone(ZoneInfo("America/New_York"))
        expected = f"https://www.bls.gov/news.release/archives/{self.release}_{local:%m%d%Y}.htm"
        if self.source_url != expected or self.published_at > self.observed_at:
            raise ValueError("macro_release_source_or_clock_invalid")
        year, month = map(int, self.reference_month.split("-"))
        if (year, month) >= (local.year, local.month):
            raise ValueError("macro_release_reference_period_invalid")
        label = rf"\b{calendar.month_name[month]}\s+{year}\b"
        if not re.search(label, self.source_text, flags=re.IGNORECASE):
            raise ValueError("macro_release_period_absent_from_text")
        if len({measure.metric for measure in self.measures}) != len(self.measures):
            raise ValueError("macro_release_duplicate_measure")
        for measure in self.measures:
            if SPECS[measure.metric][0] != self.release:
                raise ValueError("macro_release_measure_kind_mismatch")
            if measure.source_excerpt not in self.source_text:
                raise ValueError("macro_release_excerpt_absent_from_text")
        return self


class MacroReleaseReceipt(ResearchModel):
    schema_version: Literal["research-macro-release-import-v1"] = "research-macro-release-import-v1"
    import_id: str = Field(pattern=r"^research-macro-import:[0-9a-f]{64}$")
    release: Release
    reference_month: str
    recorded_at: datetime
    input_document: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_document_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    fact_ids: tuple[str, ...] = Field(min_length=1, max_length=4)

    _month = field_validator("reference_month")(reference_month)

    @field_validator("recorded_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class MacroReleaseResult(ResearchModel):
    receipt: MacroReleaseReceipt
    facts: tuple[EvidenceRecord, ...] = Field(min_length=1, max_length=4)
    provenance: Literal["curated_official_text_not_native_http"] = (
        "curated_official_text_not_native_http"
    )
    decision_use: Literal["release_observation_no_consensus_or_direction"] = (
        "release_observation_no_consensus_or_direction"
    )


class MacroReleaseView(ResearchModel):
    as_of: datetime
    release: Release
    reference_month: str | None = None
    status: Literal["ready", "stale", "source_unavailable"]
    publications: tuple[MacroReleaseResult, ...] = Field(max_length=8)
    error_code: str | None = None
    auto_refresh: Literal[False] = False
    ordering: Literal["first_import_desc_not_current_publication_head"] = (
        "first_import_desc_not_current_publication_head"
    )


class MacroReleaseVerification(ResearchModel):
    import_id: str
    matched: Literal[True] = True
    facts: int = Field(ge=1, le=4)
    referenced_documents: Literal[2] = 2
    network_used: Literal[False] = False
    authenticity_check: Literal["not_independently_verified"] = "not_independently_verified"
