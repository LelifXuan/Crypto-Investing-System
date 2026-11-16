"""A same-contract native OI comparison with explicit sampled endpoints."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator


class ContractOiComparison(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    formula_version: Literal["native-oi-sampled-24h.v1"] = "native-oi-sampled-24h.v1"
    decision_use: Literal["descriptive_contract_only"] = "descriptive_contract_only"
    provider: str
    instrument: str
    unit: Literal["BTC", "USD", "contracts"]
    measure: Literal["base_quantity", "inverse_face_value", "contract_count"]
    source_field: str
    clock_basis: Literal["source", "received"]
    start_at: datetime
    end_at: datetime
    start_value: Decimal
    end_value: Decimal
    change_pct: Decimal | None = None
    start_archive_hash: str

    @field_validator("start_value", "end_value", mode="before")
    @classmethod
    def exact_quantity(cls, value):
        if isinstance(value, (bool, float)) or not isinstance(value, (Decimal, str, int)):
            raise ValueError("native_oi_exact_quantity_required")
        try:
            parsed = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("native_oi_exact_quantity_required") from exc
        if (
            not parsed.is_finite()
            or len(parsed.as_tuple().digits) > 64
            or abs(parsed.as_tuple().exponent) > 64
        ):
            raise ValueError("native_oi_quantity_outside_precision")
        return parsed

    @field_validator("start_at", "end_at")
    @classmethod
    def aware_clock(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("native_oi_utc_required")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def verify_pair(self):
        span = self.end_at - self.start_at
        if abs(span - timedelta(hours=24)) > timedelta(minutes=15):
            raise ValueError("native_oi_outside_sample_window")
        if self.start_value <= 0 or self.end_value < 0:
            raise ValueError("native_oi_positive_baseline_required")
        if {"BTC": "base_quantity", "USD": "inverse_face_value", "contracts": "contract_count"}[
            self.unit
        ] != self.measure:
            raise ValueError("native_oi_measure_mismatch")
        if len(self.start_archive_hash) != 64 or any(
            c not in "0123456789abcdef" for c in self.start_archive_hash
        ):
            raise ValueError("native_oi_archive_identity_required")
        with localcontext() as context:
            context.prec = 256
            computed = (self.end_value - self.start_value) / self.start_value
        if self.change_pct is not None and self.change_pct != computed:
            raise ValueError("native_oi_ratio_mismatch")
        object.__setattr__(self, "change_pct", computed)
        return self
