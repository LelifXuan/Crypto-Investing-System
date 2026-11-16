"""A named perpetual contract's paired observations, never an all-venue OI sum."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator


class PerpPriceOiWindow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    formula_version: Literal["perp-price-oi-24h.v1"] = "perp-price-oi-24h.v1"
    provider: Literal["bybit", "binance_futures"]
    instrument: Literal["BTCUSDT"] = "BTCUSDT"
    product: Literal["USDT_PERPETUAL"] = "USDT_PERPETUAL"
    price_currency: Literal["USDT"] = "USDT"
    oi_unit: Literal["BTC"] = "BTC"
    price_basis: Literal["preceding_closed_hour_mark"] = "preceding_closed_hour_mark"
    decision_use: Literal["descriptive_named_contract_only"] = "descriptive_named_contract_only"
    oi_field: Literal["singleOpenInterest", "openInterest", "sumOpenInterest"]
    start_at: datetime
    end_at: datetime
    price_start: Decimal
    price_end: Decimal
    oi_start: Decimal
    oi_end: Decimal
    price_change_pct: Decimal | None = None
    oi_change_pct: Decimal | None = None
    availability: Literal["ready", "stale"] = "ready"
    source_urls: tuple[str, str]

    @field_validator("price_start", "price_end", "oi_start", "oi_end", mode="before")
    @classmethod
    def exact_amount(cls, value):
        if isinstance(value, (bool, float)) or not isinstance(value, (Decimal, str, int)):
            raise ValueError("price_oi_exact_decimal_required")
        try:
            parsed = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("price_oi_exact_decimal_required") from exc
        if (
            not parsed.is_finite()
            or len(parsed.as_tuple().digits) > 64
            or abs(parsed.as_tuple().exponent) > 64
        ):
            raise ValueError("price_oi_amount_outside_precision")
        return parsed

    @field_validator("start_at", "end_at")
    @classmethod
    def utc_hour(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("price_oi_utc_required")
        value = value.astimezone(timezone.utc)
        if value.minute or value.second or value.microsecond:
            raise ValueError("price_oi_hour_required")
        return value

    @model_validator(mode="after")
    def paired(self):
        if self.end_at - self.start_at != timedelta(hours=24):
            raise ValueError("price_oi_24h_required")
        if min(self.price_start, self.price_end, self.oi_start) <= 0 or self.oi_end < 0:
            raise ValueError("price_oi_positive_baseline_required")
        if (self.provider == "binance_futures") != (self.oi_field == "sumOpenInterest"):
            raise ValueError("price_oi_provider_unit_mismatch")
        with localcontext() as context:
            context.prec = 256
            for field, first, last in [
                ("price_change_pct", self.price_start, self.price_end),
                ("oi_change_pct", self.oi_start, self.oi_end),
            ]:
                computed = (last - first) / first
                supplied = getattr(self, field)
                if supplied is not None and supplied != computed:
                    raise ValueError("price_oi_ratio_mismatch")
                object.__setattr__(self, field, computed)
        return self
