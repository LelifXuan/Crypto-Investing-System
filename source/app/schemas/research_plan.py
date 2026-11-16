"""User-authored research plans. These records grant no execution authority."""

from datetime import datetime
from decimal import Decimal, localcontext
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.schemas.research import EvidenceRecord, ResearchHistory, ResearchModel
from app.schemas.research_price import ResearchPriceSnapshot
from app.schemas.research_reading import ReadingReceipt
from app.schemas.research_technical import FibonacciAnchor

ResearchPlanRuleVersion = Literal["research-plan-conditions-v1", "research-plan-conditions-v2"]


class PriceCondition(ResearchModel):
    kind: Literal["close_above", "close_below", "touch_above", "touch_below"]
    price: Decimal = Field(gt=0, max_digits=38, decimal_places=18)

    @field_validator("price", mode="before")
    @classmethod
    def exact_price(cls, value):
        if isinstance(value, (float, bool)):
            raise ValueError("exact_decimal_string_required")
        return value


class ResearchPlanTerms(ResearchModel):
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    product: Literal["SPOT", "SWAP"]
    hypothesis: Literal["trend_follow", "reversal"]
    direction: Literal["long", "short"]
    thesis: str = Field(min_length=1, max_length=2000)
    execution_context: str = Field(min_length=1, max_length=300)
    trigger: PriceCondition
    invalidation: PriceCondition
    initial_capital: Decimal = Field(gt=0, max_digits=38, decimal_places=18)
    additional_capital_limit: Decimal = Field(ge=0, max_digits=38, decimal_places=18)
    loss_limit: Decimal = Field(gt=0, max_digits=38, decimal_places=18)
    budget_currency: Literal["USDT", "USD", "BTC", "ETH", "HYPE", "OKB"]
    expires_at: datetime
    rule_version: ResearchPlanRuleVersion = Field(
        default="research-plan-conditions-v1",
        description=(
            "v1 excludes the initial partial bar; v2 evaluates its post-recording close "
            "and reports touch timing uncertainty. Omission preserves legacy v1 requests."
        ),
    )

    @field_validator("initial_capital", "additional_capital_limit", "loss_limit", mode="before")
    @classmethod
    def exact_budgets(cls, value):
        return PriceCondition.exact_price(value)

    @field_validator("expires_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @field_validator("thesis", "execution_context")
    @classmethod
    def meaningful_text(cls, value):
        if not value.strip():
            raise ValueError("nonempty_plan_text_required")
        return value.strip()

    @model_validator(mode="after")
    def coherent_boundaries(self):
        below = self.invalidation.kind.endswith("below")
        if (self.direction == "long") != below:
            raise ValueError("invalidation_side_disagrees_with_direction")
        if self.direction == "long" and self.invalidation.price >= self.trigger.price:
            raise ValueError("long_invalidation_must_be_below_trigger")
        if self.direction == "short" and self.invalidation.price <= self.trigger.price:
            raise ValueError("short_invalidation_must_be_above_trigger")
        with localcontext() as ctx:
            ctx.prec = 50
            if self.loss_limit > self.initial_capital + self.additional_capital_limit:
                raise ValueError("loss_limit_exceeds_total_capital_limit")
        return self


class PlanLevelReference(ResearchModel):
    target: Literal["trigger", "invalidation"]
    snapshot_id: str = Field(pattern=r"^research-price:[0-9a-f]{64}$")
    formula_version: Literal["confirmed-swing-fibonacci-v1"] = "confirmed-swing-fibonacci-v1"
    selection: Literal["automatic", "manual"]
    anchor_keys: tuple[str, ...] = Field(min_length=2, max_length=3)
    kind: Literal["retracement", "extension"]
    ratio: Decimal = Field(ge=0, le=3, max_digits=8, decimal_places=6)

    @field_validator("ratio", mode="before")
    @classmethod
    def exact_ratio(cls, value):
        return PriceCondition.exact_price(value)

    @field_validator("anchor_keys")
    @classmethod
    def bounded_anchor_keys(cls, values):
        import re

        if len(set(values)) != len(values) or any(
            re.fullmatch(r"(?:support|resistance):[0-9]{1,16}", v) is None for v in values
        ):
            raise ValueError("invalid_fibonacci_anchor_keys")
        return values


class FrozenPlanLevelReference(ResearchModel):
    reference: PlanLevelReference
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_timeframe: Literal["1d", "4h"]
    price: Decimal
    anchors: tuple[FibonacciAnchor, ...]
    verified_at: datetime

    @field_validator("verified_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)


class PlanEvidenceSelection(ResearchModel):
    price_snapshot_ids: tuple[str, ...] = Field(min_length=2, max_length=2)
    fact_ids: tuple[str, ...] = Field(default=(), max_length=48)
    level_references: tuple[PlanLevelReference, ...] = Field(default=(), max_length=2)
    reading_id: str | None = Field(None, pattern=r"^research-reading:[0-9a-f]{64}$")

    @model_validator(mode="after")
    def unique_ids(self):
        if len(set(self.price_snapshot_ids)) != 2 or len(set(self.fact_ids)) != len(self.fact_ids):
            raise ValueError("duplicate_plan_evidence")
        if len({r.target for r in self.level_references}) != len(self.level_references):
            raise ValueError("duplicate_plan_reference_target")
        return self


class ResearchPlanWrite(ResearchModel):
    request_id: UUID
    expected_revision_id: str | None = None
    terms: ResearchPlanTerms
    evidence: PlanEvidenceSelection
    status: Literal["active", "closed"] = "active"
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("reason")
    @classmethod
    def meaningful_reason(cls, value):
        return ResearchPlanTerms.meaningful_text(value)


class FrozenSourceAvailability(ResearchModel):
    source_key: str
    attempt_id: str | None = None
    status: Literal["ready", "source_unavailable", "not_observed"]
    checked_at: datetime | None = None
    error_code: str | None = None

    @field_validator("checked_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None


class FrozenPlanEvidence(ResearchModel):
    prices: tuple[ResearchPriceSnapshot, ...]
    facts: tuple[EvidenceRecord, ...]
    warnings: tuple[str, ...] = ()
    captured_at: datetime | None = None
    sources: tuple[FrozenSourceAvailability, ...] = ()
    level_references: tuple[FrozenPlanLevelReference, ...] = ()
    reading: ReadingReceipt | None = None

    @field_validator("captured_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None


class ResearchPlanRevision(ResearchModel):
    schema_version: Literal["research-plan-revision-v1"] = "research-plan-revision-v1"
    plan_id: str
    revision_id: str
    revision_number: int = Field(ge=1)
    previous_revision_id: str | None
    tenant_id: str
    actor_id: str
    recorded_at: datetime
    request_hash: str
    request: ResearchPlanWrite
    frozen: FrozenPlanEvidence
    execution_authority: Literal["none"] = "none"

    @field_validator("recorded_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def coherent_reading_link(self):
        reading = self.frozen.reading
        if self.request.evidence.reading_id != (reading.reading_id if reading else None):
            raise ValueError("plan_reading_receipt_mismatch")
        if reading and (
            reading.tenant_id != self.tenant_id
            or (reading.asset, reading.product)
            != (self.request.terms.asset, self.request.terms.product)
            or reading.as_of > reading.recorded_at
            or reading.recorded_at > self.recorded_at
            or set(reading.price_snapshot_ids) != set(self.request.evidence.price_snapshot_ids)
            or not set(self.request.evidence.fact_ids) <= set(reading.fact_ids)
        ):
            raise ValueError("plan_reading_scope_or_clock_invalid")
        return self


class ResearchPlanPage(ResearchModel):
    items: tuple[ResearchPlanRevision, ...]
    next_cursor: str | None = None


class ResearchReplayRequest(ResearchModel):
    price_snapshot_id: str | None = None
    as_of: datetime | None = None

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None


class ResearchReplayEvent(ResearchModel):
    kind: Literal[
        "trigger",
        "invalidation",
        "ambiguous_trigger_and_invalidation",
        "initial_partial_bar_uncertain",
    ]
    bar_open_ms: int
    observed_at_ms: int
    execution_time_known: Literal[False] = False


class ResearchPlanReplay(ResearchModel):
    revision_id: str
    evaluation_snapshot_id: str
    as_of: datetime
    condition_cutoff: datetime
    superseded_at: datetime | None = None
    expiry_reached: bool
    rule_version: ResearchPlanRuleVersion = "research-plan-conditions-v1"
    state: Literal[
        "awaiting_trigger",
        "trigger_observed",
        "invalidation_before_trigger",
        "invalidation_after_trigger",
        "expiry_observed",
        "ambiguous",
        "insufficient_data",
        "version_ended",
    ]
    data_status: Literal["complete_closed_intervals", "no_complete_bar", "history_gap"]
    evaluated_bars: int
    expected_bars: int
    events: tuple[ResearchReplayEvent, ...]
    notes: tuple[str, ...]
    execution_evaluation: Literal["not_evaluated_no_fills_or_fee_model"] = (
        "not_evaluated_no_fills_or_fee_model"
    )
