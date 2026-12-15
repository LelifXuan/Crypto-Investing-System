"""Public read-only order-flow research contract. Numeric values travel as decimal text."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Signal = Literal["price_up_flow_down", "price_down_flow_up", "aligned", "neutral", "unknown"]


class FlowBar(BaseModel):
    open_at: datetime
    close_at: datetime
    open: str
    high: str
    low: str
    close: str
    quote_volume: str
    buy: str | None
    sell: str | None
    reported: str | None
    estimated: str | None
    normalized_pct: str | None
    change_pct: str
    efficiency: str | None
    position_pct: str | None
    reported_signal: Signal
    estimated_signal: Signal
    segment: int | None
    cvd: str | None
    quality: Literal["matched", "partial", "uncertain", "missing"]
    absorption: str | None
    context: str | None


class FlowHorizon(BaseModel):
    bars: int
    samples: int
    aligned: int
    opposed: int
    flat: int
    mean_pct: str | None
    mfe_pct: str | None
    mae_pct: str | None
    payoff: str | None
    excluded_boundary: int = 0
    pending: int = 0


class FlowStatistics(BaseModel):
    basis: Literal["reported", "estimated", "cvd"]
    eligible: int
    events: int
    horizons: list[FlowHorizon]


class FlowDivergence(BaseModel):
    kind: str
    first_at: datetime
    second_at: datetime
    known_at: datetime
    first_price: str
    second_price: str
    first_cvd: str
    second_cvd: str
    neckline: str


class FlowPattern(BaseModel):
    name: str
    stage: str
    neck_low: str
    neck_high: str
    inner_low: str | None
    inner_high: str | None
    note: str
    first: str
    second: str


class FlowEvent(BaseModel):
    known_at: datetime
    index: int
    kind: str
    direction: Literal["up", "down"]
    regime: str
    location: str
    pattern: str
    shape: str
    strength_pct: str | None
    strength: str
    quality: str
    moves: dict[int, str]
    break_side: Literal["up", "down", "none", "incomplete"]
    break_after: int | None


class FlowCohort(BaseModel):
    basis: Literal["reported", "estimated", "cvd"]
    phase: Literal["early", "holdout", "forward"]
    start_at: datetime | None
    end_at: datetime | None
    bars: int
    events: list[FlowEvent]
    horizons: list[FlowHorizon]


class FlowReview(BaseModel):
    version: Literal["flow-review-v1"] = "flow-review-v1"
    holdout_at: datetime | None
    forward_at: datetime
    cohorts: list[FlowCohort]


class OrderFlowRead(BaseModel):
    version: Literal["okx-order-flow-v1"] = "okx-order-flow-v1"
    instrument_id: str
    timeframe: str
    symbol: str
    status: Literal["ready", "stale", "unavailable", "unsupported"]
    message: str | None = None
    generated_at: datetime
    lower_timeframe: str = Field(description="仅用于估算 Delta 的子周期")
    band_timeframe: str | None = Field(default=None, description="颈线细化周期，1h 到底后为空")
    review: FlowReview | None = None
    preview: FlowBar | None = None
    preview_checked_at: datetime | None = Field(
        default=None, description="独立周内预览最近一次检查时间 UTC"
    )
    bars: list[FlowBar] = Field(default_factory=list)
    stats: list[FlowStatistics] = Field(default_factory=list)
    divergences: list[FlowDivergence] = Field(default_factory=list)
    patterns: list[FlowPattern] = Field(default_factory=list)


class OrderFlowFrame(BaseModel):
    """Intermediate frames never contain an unverified weekly preview."""

    complete: bool
    snapshot: OrderFlowRead
    primary_only: bool = Field(
        default=False, description="仅主周期完成。估算、合约形态和条件复盘仍在读取。"
    )
