"""Pydantic schemas for the ETF equity-curve endpoint.

The equity-curve endpoint reconstructs the historical mark-to-market value
of a user's ETF position from a user-selected start date up to today. It
does not project forward — it is a faithful historical replay.

Money is always returned as ``Decimal`` (string-friendly) so we never
accumulate float drift across thousands of trading days.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.etf_simulation import EtfHistorySourceRead, Money


class EtfEquityCurvePosition(BaseModel):
    """One position in the user's portfolio (subset of rebalance plan row)."""

    symbol: str = Field(
        ..., description="Six-digit ETF code with optional market suffix, e.g. '563010.SH'"
    )
    code: str | None = Field(None, description="Six-digit code matching the symbol")
    shares: int = Field(..., ge=0)
    cost_price: Money | None = None


class EtfEquityCurveRequest(BaseModel):
    """Request body for ``POST /ashare-etf/equity-curve``."""

    from_date: date | None = Field(None, description="Window start; defaults to 5 years back")
    to_date: date | None = Field(None, description="Window end; defaults to today")
    positions: list[EtfEquityCurvePosition] = Field(default_factory=list)
    cash: Money = Field(Decimal("0"), ge=Decimal("0"))


class EtfEquityCurveSummary(BaseModel):
    """Aggregate stats over the requested window."""

    current_total_value: Money
    starting_total_value: Money
    peak_total_value: Money
    trough_total_value: Money
    max_drawdown_pct: Money  # peak → trough drawdown as negative pct
    drawdown_peak_value: Money | None = Field(None, description="最大回撤发生前的峰值")
    drawdown_trough_value: Money | None = Field(None, description="该峰值之后的回撤谷值")
    drawdown_peak_date: date | None = None
    drawdown_trough_date: date | None = None
    total_return_pct: Money  # (current - starting) / starting
    cumulative_cost: Money  # starting market value (cash + Σ shares × cost)
    days_observed: int


class EtfEquityCurveMeta(BaseModel):
    """Provenance + coverage metadata. Always returned, never empty."""

    calculation_version: str = Field(
        "etf-holdings-static-common-start-v1",
        description="固定当前份额的价格回放口径；从已覆盖持仓共同有行情的日期开始",
    )
    data_source: str = Field("unknown", description="actual provider id, mixed, or unknown")
    valuation_kind: Literal["daily_close", "intraday_quote"] = "daily_close"
    valuation_observed_at: datetime | None = None
    valuation_sources: list[str] = Field(default_factory=list)
    intraday_quote_unavailable: bool = False
    fetched_at: datetime | None = None
    price_basis: Literal[
        "unadjusted", "forward_adjusted", "backward_adjusted", "mixed", "unknown"
    ] = "unknown"
    history_sources: dict[str, EtfHistorySourceRead] = Field(default_factory=dict)
    coverage_start: date
    coverage_end: date
    valuation_start: date | None = Field(
        None, description="所有已覆盖持仓均有同日行情后的实际估值起点"
    )
    missing_dates: list[date] = Field(default_factory=list)
    symbols_with_data: list[str] = Field(default_factory=list)
    symbols_missing: list[str] = Field(default_factory=list)
    source_status: Literal["ok", "stale", "partial", "unavailable"] = "ok"


class EtfEquityCurveResponse(BaseModel):
    scope: Literal["ashare-etf"] = "ashare-etf"
    from_date: date
    to_date: date
    labels: list[date] = Field(default_factory=list)
    # Series values are money: list/dict members serialize through ``Money``
    # so every JSON value is fixed-point decimal text (``None`` stays null).
    total_value: list[Money] = Field(default_factory=list)
    per_symbol: dict[str, list[Money | None]] = Field(default_factory=dict)
    summary: EtfEquityCurveSummary
    meta: EtfEquityCurveMeta
    warnings: list[str] = Field(default_factory=list)


__all__ = [
    "EtfEquityCurveMeta",
    "EtfEquityCurvePosition",
    "EtfEquityCurveRequest",
    "EtfEquityCurveResponse",
    "EtfEquityCurveSummary",
]
