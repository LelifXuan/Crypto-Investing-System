from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from app.schemas.btc_contract_oi import ContractOiComparison
from app.schemas.btc_option_quantity import OptionQuantity
from app.services.btc_derivatives.futures_oi import amount, price
from app.services.btc_derivatives.option_money import amount as option_amount

OptionType = Literal["call", "put"]


@dataclass(frozen=True)
class FuturesSnapshot:
    exchange: str
    instrument: str
    timestamp: str
    mark_price: Decimal | None = None
    index_price: Decimal | None = None
    funding_rate: float | None = None
    funding_period_minutes: int | None = None
    funding_rate_kind: str = "unknown"
    funding_settlement_at: datetime | None = None
    funding_contract_version: str | None = None
    funding_rate_7d_avg: float | None = None
    open_interest_usd: Decimal | None = None
    open_interest_usd_prev: Decimal | None = None
    oi_comparison: ContractOiComparison | None = None
    volume_24h_usd: Decimal | None = None
    expiry: str | None = None
    basis_pct: float | None = None
    annualized_basis_pct: float | None = None
    normalization_version: str | None = None
    field_timestamps: dict[str, datetime] = field(default_factory=dict)
    field_sources: dict[str, str] = field(default_factory=dict)
    retained_fields: dict[str, datetime] = field(default_factory=dict)
    input_contract_version: str | None = None
    quote_currency: str | None = None
    oi_currency: str | None = None
    open_interest_quote: Decimal | None = None
    volume_24h_quote: Decimal | None = None
    native_open_interest: Decimal | None = None
    native_oi_unit: str | None = None
    field_clock_basis: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in (
            "open_interest_quote",
            "volume_24h_quote",
            "native_open_interest",
            "mark_price",
            "index_price",
            "open_interest_usd",
            "open_interest_usd_prev",
            "volume_24h_usd",
        ):
            parser = price if name in {"mark_price", "index_price"} else amount
            object.__setattr__(self, name, parser(getattr(self, name)))


@dataclass(frozen=True)
class OptionQuote:
    expiry: str
    strike: Decimal
    option_type: OptionType
    bid: Decimal | None = None
    ask: Decimal | None = None
    mark: Decimal | None = None
    iv: float | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    open_interest: Decimal | None = None
    volume_24h: Decimal | None = None
    timestamp: str | None = None
    provider: str | None = None
    native_bid: Decimal | None = None
    native_ask: Decimal | None = None
    native_mark: Decimal | None = None
    premium_currency: str | None = None
    price_currency: str | None = None
    price_contract_version: str | None = None
    index_price: Decimal | None = None
    price_reference_at: datetime | None = None
    model_reference_price: Decimal | None = None
    expires_at: datetime | None = None
    observed_at: datetime | None = None
    quote_at: datetime | None = None
    quantity: OptionQuantity | None = None

    def __post_init__(self):
        for key in (
            "strike",
            "bid",
            "ask",
            "mark",
            "native_bid",
            "native_ask",
            "native_mark",
            "index_price",
            "model_reference_price",
            "open_interest",
            "volume_24h",
        ):
            object.__setattr__(self, key, option_amount(getattr(self, key)))


@dataclass(frozen=True)
class OptionChainRow:
    expiry: str
    strike: Decimal
    call: OptionQuote | None = None
    put: OptionQuote | None = None

    def __post_init__(self):
        object.__setattr__(self, "strike", option_amount(self.strike))


@dataclass(frozen=True)
class DerivativesSnapshot:
    timestamp: str
    spot_price: float
    option_quotes: tuple[OptionQuote, ...] = field(default_factory=tuple)
    futures_rows: tuple[FuturesSnapshot, ...] = field(default_factory=tuple)
    metrics: dict[str, Any] = field(default_factory=dict)
