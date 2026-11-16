"""Venue/product-scoped public liquidity observations; no trading authority."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, field_validator, model_validator

from app.schemas.research import (
    EvidenceRecord,
    ResearchHistory,
    ResearchModel,
    exact_research_decimal,
)
from app.schemas.research_price import ResearchSourceDocument


def bounded_liquidity_decimal(value):
    number = exact_research_decimal(value)
    if len(number.as_tuple().digits) > 40 or abs(number.as_tuple().exponent) > 24:
        raise ValueError("liquidity_decimal_outside_supported_precision")
    return number


LiquidityDecimal = Annotated[Decimal, BeforeValidator(bounded_liquidity_decimal)]
LiquidityKind = Literal["book", "trades"]


class LiquidityMarket(ResearchModel):
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    product: Literal["SPOT", "SWAP"] = "SPOT"

    @property
    def instrument(self):
        return f"{self.asset}-USDT" + ("-SWAP" if self.product == "SWAP" else "")

    def source_key(self, kind: LiquidityKind):
        return f"okx-liquidity:{self.instrument}:{kind}"

    def metric(self, kind: LiquidityKind):
        return f"{self.product.lower()}_" + (
            "orderbook_snapshot" if kind == "book" else "recent_public_trades"
        )


class LiquidityInstrument(ResearchModel):
    market: LiquidityMarket
    native_unit: Literal["base_currency", "contracts"]
    tick_size: LiquidityDecimal = Field(gt=0)
    contract_value: LiquidityDecimal = Field(gt=0)
    contract_multiplier: LiquidityDecimal = Field(gt=0)

    @model_validator(mode="after")
    def correct_units(self):
        if (
            self.market.product == "SPOT"
            and (
                self.native_unit != "base_currency"
                or self.contract_value != 1
                or self.contract_multiplier != 1
            )
            or self.market.product == "SWAP"
            and self.native_unit != "contracts"
        ):
            raise ValueError("liquidity_instrument_unit_mismatch")
        return self


class LiquidityLevel(ResearchModel):
    price: LiquidityDecimal = Field(gt=0)
    native_quantity: LiquidityDecimal = Field(gt=0)
    order_count: int = Field(ge=0, strict=True)


class LiquidityTrade(ResearchModel):
    trade_id: str = Field(pattern=r"^\d{1,30}$")
    ts_ms: int = Field(ge=0, strict=True)
    price: LiquidityDecimal = Field(gt=0)
    native_quantity: LiquidityDecimal = Field(gt=0)
    side: Literal["buy", "sell"]
    source_flag: str = Field(max_length=20)


class LiquidityInput(ResearchModel):
    schema_version: Literal["okx-liquidity-input-v1"] = "okx-liquidity-input-v1"
    kind: LiquidityKind
    instrument: LiquidityInstrument
    book_ts_ms: int | None = Field(None, ge=0, strict=True)
    sequence_id: int | None = Field(None, ge=0, strict=True)
    bids: tuple[LiquidityLevel, ...] = Field(default=(), max_length=400)
    asks: tuple[LiquidityLevel, ...] = Field(default=(), max_length=400)
    trades: tuple[LiquidityTrade, ...] = Field(default=(), max_length=500)

    @model_validator(mode="after")
    def coherent_snapshot(self):
        if self.kind == "book":
            if self.book_ts_ms is None or not self.bids or not self.asks or self.trades:
                raise ValueError("liquidity_book_input_missing")
            for levels, descending in ((self.bids, True), (self.asks, False)):
                prices = [level.price for level in levels]
                if prices != sorted(set(prices), reverse=descending):
                    raise ValueError("liquidity_book_order_or_duplicate_invalid")
            if self.bids[0].price >= self.asks[0].price:
                raise ValueError("liquidity_book_crossed")
        elif (
            not self.trades
            or self.bids
            or self.asks
            or self.book_ts_ms is not None
            or self.sequence_id is not None
            or len({trade.trade_id for trade in self.trades}) != len(self.trades)
            or list(self.trades)
            != sorted(self.trades, key=lambda item: (item.ts_ms, int(item.trade_id)))
        ):
            raise ValueError("liquidity_trade_input_invalid")
        return self


class LiquiditySourceView(ResearchModel):
    kind: LiquidityKind
    status: Literal["building", "ready", "stale", "stale_revalidating", "source_unavailable"]
    record: EvidenceRecord | None = None
    checked_at: datetime | None = None
    error_code: str | None = None
    attempt_id: str | None = None

    @field_validator("checked_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None


class LiquidityLevelObservation(ResearchModel):
    side: Literal["bid", "ask"]
    price: Decimal
    quote_amount_usdt: Decimal
    comparable_samples: int | None = Field(ge=0, le=8)
    visible_samples: int | None = Field(ge=0, le=8)

    @field_validator("price", "quote_amount_usdt", mode="before")
    @classmethod
    def exact_values(cls, value):
        return exact_research_decimal(value)

    @model_validator(mode="after")
    def coherent_counts(self):
        if (self.visible_samples is None) != (self.comparable_samples is None) or (
            self.visible_samples is not None and self.visible_samples > self.comparable_samples
        ):
            raise ValueError("liquidity_visibility_count_invalid")
        return self


class LiquidityPersistence(ResearchModel):
    formula_version: Literal["sampled_book_visibility_v1"] = "sampled_book_visibility_v1"
    status: Literal["insufficient_samples", "observed_samples", "gapped", "history_unavailable"]
    calculated_at: datetime
    sample_fact_ids: tuple[str, ...] = Field(default=(), max_length=8)
    observations: tuple[EvidenceRecord, ...] = Field(default=(), max_length=8)
    sample_count: int = Field(ge=0, le=8)
    first_event_at: datetime | None = None
    last_event_at: datetime | None = None
    levels: tuple[LiquidityLevelObservation, ...] = ()
    interpretation: Literal[
        "sampled_visibility_not_same_order_lifetime_or_support_confirmation"
    ] = "sampled_visibility_not_same_order_lifetime_or_support_confirmation"

    @field_validator("calculated_at", "first_event_at", "last_event_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def coherent_samples(self):
        if self.sample_count != len(self.observations) or self.sample_fact_ids != tuple(
            record.fact_id for record in self.observations
        ):
            raise ValueError("liquidity_persistence_sample_identity_invalid")
        return self


class ResearchLiquidityView(ResearchModel):
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    product: Literal["SPOT", "SWAP"]
    instrument_id: str
    as_of: datetime
    sources: tuple[LiquiditySourceView, ...]
    persistence: LiquidityPersistence
    refresh_job_id: str | None = None
    decision_use: Literal["descriptive_only_not_entry_permission"] = (
        "descriptive_only_not_entry_permission"
    )

    @field_validator("as_of")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def coherent_market(self):
        market = LiquidityMarket(asset=self.asset, product=self.product)
        if (
            self.instrument_id != market.instrument
            or [s.kind for s in self.sources] != ["book", "trades"]
            or self.persistence.calculated_at != self.as_of
        ):
            raise ValueError("liquidity_view_scope_invalid")
        for source in self.sources:
            if source.record and (
                source.record.fact.asset != self.asset
                or source.record.fact.metric != market.metric(source.kind)
                or source.record.fact.metadata.get("market") != market.model_dump()
            ):
                raise ValueError("liquidity_view_record_scope_invalid")
        return self


class LiquidityVerification(ResearchModel):
    attempt_id: str
    matched: bool
    input_document: str
    referenced_documents: int
    network_used: Literal[False] = False


class LiquidityCapture(ResearchModel):
    data: LiquidityInput
    received_at: datetime
    available_at: datetime
    documents: tuple[ResearchSourceDocument, ...]

    @field_validator("received_at", "available_at")
    @classmethod
    def utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @model_validator(mode="after")
    def accepted_after_receipt(self):
        if self.available_at < self.received_at:
            raise ValueError("liquidity_acceptance_precedes_receipt")
        return self
