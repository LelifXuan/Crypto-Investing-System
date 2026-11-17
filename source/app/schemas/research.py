"""Point-in-time contracts for the focused crypto research pipeline."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator


def exact_research_decimal(value):
    """Keep imported financial values exact and bounded before Decimal coercion."""
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError("research measurements require exact decimal strings")
    if isinstance(value, str) and len(value) > 1100:
        raise ValueError("research decimal outside supported range")
    try:
        number = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("invalid research decimal") from exc
    if not number.is_finite():
        raise ValueError("non-finite research decimal")
    parts = number.as_tuple()
    if len(parts.digits) > 1000 or abs(parts.exponent) > 1000:
        raise ValueError("research decimal outside supported range")
    return number


ExactResearchDecimal = Annotated[Decimal, BeforeValidator(exact_research_decimal)]


class ResearchModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ResearchSeries(ResearchModel):
    # C71/D1 受约束方案A：provider 为显式登记的真实来源，默认 okx 保持旧调用兼容。
    # 新增来源必须同步：assembly 显式传参 + 缓存/发布身份隔离 + 历史装配版本隔离。
    provider: Literal["okx", "gateio"] = "okx"
    # C71/P08 传统首批：XQQQ（QQQ 代币现货）/XAUT（黄金代币现货），OKX 现货 SPOT。
    asset: Literal["BTC", "ETH", "HYPE", "OKB", "XQQQ", "XAUT"]
    quote: Literal["USDT"] = "USDT"
    product: Literal["SPOT", "SWAP"] = "SPOT"
    timeframe: Literal["4h", "1d"]
    bar_timezone: Literal["UTC"] = "UTC"

    @property
    def instrument(self) -> str:
        suffix = "-SWAP" if self.product == "SWAP" else ""
        return f"{self.asset}-{self.quote}{suffix}"

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.product}:{self.instrument}:{self.timeframe}:UTC"

    @property
    def duration_ms(self) -> int:
        return (14400 if self.timeframe == "4h" else 86400) * 1000

    @property
    def okx_bar(self) -> str:
        # OKX 原生 bar 参数（仅 provider == "okx" 时有效；Gate 序列禁止调用，
        # 由 OKXResearchClient.history 入口拒绝）。
        return "4H" if self.timeframe == "4h" else "1Dutc"


class ResearchCandle(ResearchModel):
    ts_open: int = Field(ge=0, strict=True, description="UTC epoch milliseconds")
    open: Decimal = Field(gt=0)
    high: Decimal = Field(gt=0)
    low: Decimal = Field(gt=0)
    close: Decimal = Field(gt=0)
    volume: Decimal = Field(ge=0, description="Base currency for SPOT; contracts for SWAP")
    quote_volume: Decimal = Field(ge=0, description="Quote currency volume")
    closed: bool

    @field_validator("open", "high", "low", "close", "volume", "quote_volume", mode="before")
    @classmethod
    def exact_values(cls, value):
        return exact_research_decimal(value)

    @model_validator(mode="after")
    def valid_range(self):
        if self.high < max(self.open, self.close, self.low):
            raise ValueError("OHLC high is inconsistent")
        if self.low > min(self.open, self.close, self.high):
            raise ValueError("OHLC low is inconsistent")
        return self


class ResearchHistory(ResearchModel):
    series: ResearchSeries
    candles: tuple[ResearchCandle, ...]
    received_at: datetime
    source_url: str
    exhausted: bool = False
    # C71/D1：okx-history-v1 只标识 OKX 装配；Gate 新历史必须用
    # gateio-history-v1，禁止原样复用 okx 版本。
    formula_version: Literal["okx-history-v1", "gateio-history-v1"] = "okx-history-v1"

    @field_validator("received_at")
    @classmethod
    def aware_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("received_at must have a timezone")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def ordered_unique(self):
        stamps = [row.ts_open for row in self.candles]
        if stamps != sorted(set(stamps)):
            raise ValueError("candles must have unique increasing open times")
        if any(stamp % self.series.duration_ms for stamp in stamps):
            raise ValueError("candles do not align with the UTC series")
        return self


class EvidenceFact(ResearchModel):
    family: Literal[
        "price", "etf", "leverage", "onchain", "staking", "supply", "macro", "orderbook"
    ]
    asset: Literal["BTC", "ETH", "HYPE", "OKB", "GLOBAL"]
    metric: str = Field(min_length=1, max_length=120, pattern=r"^[a-z0-9_.-]+$")
    source: str = Field(min_length=1, max_length=100, pattern=r"^[a-z0-9_.-]+$")
    source_url: str = Field(max_length=2000)
    source_event_id: str = Field(min_length=1, max_length=200)
    revision: str = Field(min_length=1, max_length=120)
    event_time: datetime
    available_at: datetime
    availability_basis: Literal["publisher", "first_observed"] = "publisher"
    values: dict[str, Decimal | None]
    unit: str = Field(min_length=1, max_length=80)
    quality: Literal["verified", "reported", "manual", "unverified"]
    formula_version: str = Field(min_length=1, max_length=120)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("source_url")
    @classmethod
    def document_url(cls, value):
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("source_url requires HTTPS and must not contain credentials")
        if parsed.query or parsed.fragment:
            raise ValueError("source_url must be a public document without query credentials")
        return value

    @field_validator("event_time", "available_at")
    @classmethod
    def fact_utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @field_validator("values", mode="before")
    @classmethod
    def exact_measurements(cls, values):
        if not isinstance(values, dict):
            raise ValueError("values must be a measurement mapping")
        output = {}
        for key, value in values.items():
            if value is None:
                output[key] = None
                continue
            output[key] = exact_research_decimal(value)
        return output

    @field_validator("metadata")
    @classmethod
    def json_without_floats(cls, value):
        def check(item):
            if item is None or isinstance(item, (str, bool, int)):
                return
            if isinstance(item, list):
                for child in item:
                    check(child)
                return
            if isinstance(item, dict) and all(isinstance(key, str) for key in item):
                for child in item.values():
                    check(child)
                return
            raise ValueError("metadata must be JSON with decimal values encoded as strings")

        check(value)
        return value


class EvidenceRecord(ResearchModel):
    fact_id: str
    recorded_at: datetime
    fact: EvidenceFact


class PlannedSupplyNode(ResearchModel):
    scheduled_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    quantity: Decimal = Field(gt=0)
    quantity_precision: Literal["rounded_0.01_million"] = "rounded_0.01_million"
    allocation: Literal["core_contributors"] = "core_contributors"
    stage: Literal["SCHEDULED"] = "SCHEDULED"

    @field_validator("scheduled_date")
    @classmethod
    def valid_date(cls, value):
        from datetime import date

        date.fromisoformat(value)
        return value

    @field_validator("quantity", mode="before")
    @classmethod
    def exact_quantity(cls, value):
        if isinstance(value, (float, bool)):
            raise ValueError("scheduled quantity requires exact decimal string")
        return value


class ResearchSupplySchedule(ResearchModel):
    schema_version: Literal["reported-supply-schedule-v1"] = "reported-supply-schedule-v1"
    asset: Literal["HYPE"] = "HYPE"
    source_url: Literal["https://tokenomist.ai/hyperliquid/supply-analytics"]
    source_document_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    observed_at: datetime
    nodes: tuple[PlannedSupplyNode, ...] = Field(min_length=1, max_length=120)
    source_basis: Literal["user_provided_tokenomist_capture"] = "user_provided_tokenomist_capture"
    quality: Literal["reported"] = "reported"
    decision_use: Literal["planned_supply_only_neutral_not_claimed_or_sold"] = (
        "planned_supply_only_neutral_not_claimed_or_sold"
    )

    @field_validator("observed_at")
    @classmethod
    def observation_utc(cls, value):
        return ResearchHistory.aware_utc(value)

    @field_validator("nodes")
    @classmethod
    def ordered_dates(cls, nodes):
        dates = [node.scheduled_date for node in nodes]
        if dates != sorted(set(dates)):
            raise ValueError("schedule dates must be unique and ordered")
        return nodes


class ResearchEvidenceView(ResearchModel):
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    family: Literal["staking", "supply", "onchain"]
    source: str | None
    status: Literal["ready", "stale", "source_unavailable", "building", "stale_revalidating"]
    records: tuple[EvidenceRecord, ...] = ()
    checked_at: datetime | None = None
    source_error_code: str | None = None
    refresh_job_id: str | None = None
    source_attempt_id: str | None = None
    supply_schedule: ResearchSupplySchedule | None = None


class CoinGlassSourceView(ResearchModel):
    metric: str
    status: Literal["ready", "stale", "source_unavailable", "building", "stale_revalidating"]
    record: EvidenceRecord | None = None
    checked_at: datetime | None = None
    error_code: str | None = None


class CoinGlassEvidenceView(ResearchModel):
    asset: Literal["BTC", "ETH", "HYPE", "OKB"]
    configured: bool
    sources: tuple[CoinGlassSourceView, ...]
    refresh_job_id: str | None = None
