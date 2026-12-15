"""Separate US stock research, with USD amounts and fractional shares as decimal text."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

Amount = Annotated[Decimal, Field(ge=0, max_digits=38, decimal_places=12)]
Price = Annotated[Decimal, Field(gt=0, max_digits=32, decimal_places=12)]
Signed = Annotated[Decimal, Field(max_digits=38, decimal_places=12)]


class DirectionalAmount(BaseModel):
    buy: Amount
    sell: Amount
    net: Signed

    @model_validator(mode="after")
    def reconcile(self):
        if self.buy - self.sell != self.net:
            raise ValueError("inconsistent directional amount")
        return self


class StockFlowDay(BaseModel):
    day: date
    close: Price
    total: DirectionalAmount
    large: DirectionalAmount
    medium: DirectionalAmount
    small: DirectionalAmount
    turnover: Amount
    unclassified: Amount
    # These fields are joined by trading date only after the separate reads.
    change_pct: Decimal | None = None
    coverage_warning: bool = False
    price_mismatch: bool = False

    @model_validator(mode="after")
    def check_splits(self):
        # API rounds amounts independently to 4 decimal places. Flat-priced
        # prints can be in turnover without being classified as buys or sells.
        tol = Decimal("0.001")
        if self.turnover <= 0 or self.total.buy + self.total.sell > self.turnover + tol:
            raise ValueError("unreconciled turnover")
        gaps = [
            getattr(self.total, key)
            - sum(getattr(b, key) for b in (self.large, self.medium, self.small))
            for key in ("buy", "sell")
        ]
        if (
            min(gaps) < -tol
            or sum(gaps) > self.unclassified + tol
            or self.unclassified > self.turnover
        ):
            raise ValueError("unreconciled trade sizes")
        return self


class EquityPriceDay(BaseModel):
    day: date
    open: Price
    high: Price
    low: Price
    close: Price
    volume: int = Field(gt=0)

    @model_validator(mode="after")
    def range_check(self):
        if not self.low <= min(self.close, self.open) <= max(self.close, self.open) <= self.high:
            raise ValueError("equity price outside range")
        return self


class EastmoneyDay(BaseModel):
    day: date
    close: Price
    main: Signed
    extra_large: Signed
    large: Signed
    medium: Signed
    small: Signed


class ShortVolumeDay(BaseModel):
    day: date
    short: Amount
    total: Price
    exempt: Amount | None = None

    @model_validator(mode="after")
    def check(self):
        if not (self.exempt or 0) <= self.short <= self.total:
            raise ValueError("invalid short-sale breakdown")
        return self


class ShortPositionDay(BaseModel):
    day: date
    short: Amount
    average_daily: Amount | None = None
    days_to_cover: Amount | None = None


class SourceState(BaseModel):
    source: str
    status: Literal["ready", "stale", "unavailable"]
    fetched_at: datetime | None = None
    archived: bool = False
    through: date | None = None
    count: int = 0
    message: str | None = None


class FlowWindow(BaseModel):
    count: int
    start: date
    end: date
    negative: int
    net: Decimal
    large: Decimal
    medium: Decimal
    small: Decimal
    flagged: int
    missing_sessions: int | None
    up_out: int
    down_in: int
    comparable: int


class EquityFlowRead(BaseModel):
    version: Literal["equity-flow-v1"] = "equity-flow-v1"
    as_of: datetime | None = None
    instrument_id: str
    symbol: str
    status: Literal["ready", "partial", "unavailable", "unsupported"]
    sources: list[SourceState] = Field(default_factory=list)
    flows: list[StockFlowDay] = Field(default_factory=list)
    windows: list[FlowWindow] = Field(default_factory=list)
    prices: list[EquityPriceDay] = Field(default_factory=list)
    eastmoney: list[EastmoneyDay] = Field(default_factory=list)
    short_volume: list[ShortVolumeDay] = Field(default_factory=list)
    short_interest: list[ShortPositionDay] = Field(default_factory=list)


class EquityFlowFrame(BaseModel):
    """每行含本轮已完成来源的累计读数。末行 complete 为 true，来源仍可能缺失。"""

    complete: bool
    snapshot: EquityFlowRead


class MarketFlowRow(BaseModel):
    symbol: str
    kind: Literal["equity", "etf"]
    source: SourceState
    day: date | None = None
    net: Decimal | None = None
    large: Decimal | None = None
    change_pct: Decimal | None = None
    net_pct: Decimal | None = None
    negative: int | None = None
    window_start: date | None = None
    window_net: Decimal | None = None
    window_net_pct: Decimal | None = None
    large_negative: int | None = None
    missing_sessions: int | None = None
    count: int = 0


class RelativeFlowDay(BaseModel):
    day: date
    stock_pct: Decimal | None
    benchmark_pct: Decimal | None
    spread_pp: Decimal | None


class RelativeFlowWindow(BaseModel):
    sessions: Literal[5, 10, 20]
    start: date
    count: int
    stock_pct: Decimal | None
    benchmark_pct: Decimal | None
    spread_pp: Decimal | None
    weaker_days: int
    stock_only_outflow: int
    both_outflow: int


class RelativeFlowRead(BaseModel):
    benchmark: str
    status: Literal["ready", "incomplete", "not_current", "calendar_unavailable"]
    days: list[RelativeFlowDay] = Field(default_factory=list)
    windows: list[RelativeFlowWindow] = Field(default_factory=list)


class MarketFlowDay(BaseModel):
    day: date
    net_pct: dict[str, Decimal | None]
    stocks_available: int
    stocks_negative: int | None


class MarketFlowRead(BaseModel):
    days: list[MarketFlowDay] = Field(default_factory=list)
    as_of: datetime | None = None
    instrument_id: str | None = None
    comparisons: list[RelativeFlowRead] = Field(default_factory=list)
    day: date | None
    rows: list[MarketFlowRow]


class SessionGap(BaseModel):
    day: date
    next_day: date
    close_at: datetime
    next_open_at: datetime
    through: datetime
    weekend: bool
    early_close: bool
    token_start: Decimal | None
    token_end: Decimal | None
    token_pct: Decimal | None
    weekend_pct: Decimal | None
    weekend_start_at: datetime | None = Field(
        default=None, description="纽约周六零时对应的 UTC 时刻"
    )
    weekend_end_at: datetime | None = Field(default=None, description="纽约周一零时对应的 UTC 时刻")
    traded_hours: int
    # One position per complete hour after the close, in chronological order.
    hourly_pct: list[Decimal | None]
    stock_close: Price | None
    stock_open: Price | None
    stock_gap_pct: Decimal | None


class SessionGapRead(BaseModel):
    version: Literal["equity-session-gaps-v1"] = "equity-session-gaps-v1"
    instrument_id: str
    symbol: str
    status: Literal["ready", "warming", "unavailable"]
    refresh_task_key: str | None = None
    as_of: datetime
    token_through: datetime | None = None
    prices_through: date | None = None
    rows: list[SessionGap] = Field(default_factory=list)


class SessionGapFrame(BaseModel):
    """首行可先给出代币区间，末行给出本次读取最终可核验的字段。"""

    complete: bool
    snapshot: SessionGapRead
