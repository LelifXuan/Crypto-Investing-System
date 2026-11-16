from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.btc_contract_oi import ContractOiComparison
from app.schemas.btc_option_quantity import OptionQuantity
from app.schemas.btc_price_oi import PerpPriceOiWindow


class ProviderStatus(BaseModel):
    provider: str
    status: Literal["ok", "partial", "failed", "circuit_open", "disabled", "unknown"] = "unknown"
    capabilities: list[str] = Field(default_factory=list)
    latency_ms: float | None = None
    last_attempt_at: datetime | None = None
    last_success_at: datetime | None = None
    last_error: str | None = None
    circuit_open_until: datetime | None = None
    retry_after_at: datetime | None = None
    backoff_reason: str | None = None
    endpoint_retry_after: dict[str, datetime] = Field(default_factory=dict)
    endpoint_success: int = 0
    endpoint_total: int = 0
    missing_fields: list[str] = Field(default_factory=list)
    cache_state: str | None = None


class EndpointProbeResult(BaseModel):
    provider: str
    endpoint: str
    capability: str
    ok: bool
    latency_ms: float | None = None
    status_code: int | None = None
    checked_at: datetime
    error: str | None = None
    cache_hit: bool = False


class NormalizedOptionQuote(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    provider: str
    instrument: str
    expiry: str
    strike: Decimal
    option_type: Literal["call", "put"]
    bid: Decimal | None = None
    ask: Decimal | None = None
    mid: Decimal | None = None
    mark_price: Decimal | None = None
    native_bid: Decimal | None = None
    native_ask: Decimal | None = None
    native_mark: Decimal | None = None
    premium_currency: str | None = None
    settlement_currency: str | None = None
    premium_currency_source: str | None = None
    premium_metadata_at: datetime | None = None
    underlying_price: Decimal | None = None
    underlying_index: str | None = None
    index_price: Decimal | None = None
    price_currency: str | None = None
    price_contract_version: str | None = None
    price_reference_source: str | None = None
    price_reference_at: datetime | None = None
    expires_at: datetime | None = None
    valuation_at: datetime | None = None
    native_quote_at: datetime | None = None
    iv: float | None = None
    native_iv: Decimal | None = None
    iv_source_field: str | None = None
    iv_source_unit: Literal["percent", "fraction"] | None = None
    iv_contract_version: str | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    open_interest: Decimal | None = None
    volume_24h: Decimal | None = None
    quantity: OptionQuantity | None = None
    provider_timestamp: datetime | None = None
    observed_at: datetime | None = None
    observation_clock_basis: Literal["source", "received"] | None = None
    collected_at: datetime
    conversion: str | None = None
    quality_notes: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    raw_units: dict[str, str] = Field(default_factory=dict)


class NormalizedPerpSnapshot(BaseModel):
    provider: str
    instrument: str
    instrument_type: Literal["perpetual", "future"] = "perpetual"
    expiry: str | None = None
    input_contract_version: str | None = None
    quote_currency: str | None = None
    oi_currency: str | None = None
    open_interest_quote: Decimal | None = None
    volume_24h_quote: Decimal | None = None
    mark_price: Decimal | None = None
    index_price: Decimal | None = None
    funding_rate: float | None = None
    funding_period_minutes: int | None = Field(
        default=None,
        ge=1,
        le=1440,
        description="Native rate period; not the payment cadence of continuous funding",
    )
    funding_rate_kind: Literal["unknown", "current_period", "next_period", "accumulated"] = (
        "unknown"
    )
    funding_settlement_at: datetime | None = None
    funding_contract_version: str | None = None
    open_interest_contracts: Decimal | None = None
    open_interest_usd: Decimal | None = None
    volume_24h_usd: Decimal | None = None
    normalization_version: str | None = None
    native_open_interest: Decimal | None = None
    native_oi_unit: Literal["USD", "BTC", "contracts"] | None = None
    oi_comparison: ContractOiComparison | None = None
    basis_pct: float | None = None
    annualized_basis_pct: float | None = None
    provider_timestamp: datetime | None = None
    collected_at: datetime
    conversion: str | None = None
    quality_notes: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    raw_units: dict[str, str] = Field(default_factory=dict)
    field_timestamps: dict[str, datetime] = Field(default_factory=dict)
    field_sources: dict[str, str] = Field(default_factory=dict)
    field_clock_basis: dict[str, Literal["source", "received"]] = Field(default_factory=dict)
    retained_fields: dict[str, datetime] = Field(default_factory=dict)


class SourceProbeResponse(BaseModel):
    generated_at: datetime
    providers: list[ProviderStatus] = Field(default_factory=list)
    endpoints: list[EndpointProbeResult] = Field(default_factory=list)


class LiveSnapshotEnvelope(BaseModel):
    snapshot_state: Literal["live", "stale", "data_insufficient"]
    data_timestamp: datetime | None = None
    data_clock_version: str | None = None
    options: list[NormalizedOptionQuote] = Field(default_factory=list)
    perps: list[NormalizedPerpSnapshot] = Field(default_factory=list)
    price_history: list[dict[str, Any]] = Field(default_factory=list)
    price_oi_windows: list[PerpPriceOiWindow] = Field(default_factory=list)
    key_level_history: list[dict[str, Any]] = Field(default_factory=list)
    source_status: list[ProviderStatus] = Field(default_factory=list)
    primary_option_provider: str | None = None
    missing_reasons: list[str] = Field(default_factory=list)
