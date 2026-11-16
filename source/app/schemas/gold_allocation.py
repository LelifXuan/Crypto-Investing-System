from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any

from pydantic import (
    AwareDatetime,
    BaseModel,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

_gold_price_adapter = TypeAdapter(
    Annotated[Decimal, Field(gt=0, allow_inf_nan=False, max_digits=38, decimal_places=18)]
)


class GoldPortfolioInput(BaseModel):
    total_portfolio_value: Decimal | None = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        max_digits=38,
        decimal_places=8,
        description="建议以十进制字符串提交。",
    )
    total_value: Decimal | None = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        max_digits=38,
        decimal_places=8,
        description="建议以十进制字符串提交。",
    )
    current_gold_value: Decimal = Field(
        ge=0,
        allow_inf_nan=False,
        max_digits=38,
        decimal_places=8,
        description="建议以十进制字符串提交。",
    )
    monthly_new_cash: Decimal = Field(
        default=Decimal(0),
        ge=0,
        allow_inf_nan=False,
        max_digits=38,
        decimal_places=8,
        description="建议以十进制字符串提交。",
    )
    current_gold_cost: Decimal | None = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
        max_digits=38,
        decimal_places=8,
        description="建议以十进制字符串提交。",
    )
    is_quarterly_rebalance_month: bool = False
    crypto_weight: float | None = Field(default=None, ge=0)
    us_equity_weight: float | None = Field(default=None, ge=0)
    us_stock_weight: float | None = Field(default=None, ge=0)
    a_share_weight: float | None = Field(default=None, ge=0)
    ashare_weight: float | None = Field(default=None, ge=0)
    halo_etf_weight: float | None = Field(default=None, ge=0)
    cashflow_etf_weight: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def require_total_value(self) -> "GoldPortfolioInput":
        if self.total_portfolio_value is None and self.total_value is None:
            raise ValueError("total_portfolio_value or total_value is required")
        return self


class GoldAllocationOptions(BaseModel):
    base_currency: str = "元"
    allow_quarterly_sell: bool = True
    max_monthly_gold_cash_fraction: float = Field(default=0.6, ge=0, le=1)
    prefer_staged_execution: bool = True


class GoldAllocationPlanRequest(BaseModel):
    portfolio: GoldPortfolioInput
    options: GoldAllocationOptions = Field(default_factory=GoldAllocationOptions)
    market: dict[str, Any] | None = None
    macro: dict[str, Any] | None = None
    goldhub: dict[str, Any] | None = None


class TargetRange(BaseModel):
    min: float
    max: float


class GoldAllocationPlanResponse(BaseModel):
    allocation_state: str
    allocation_score: float
    target_range: TargetRange
    current_weight: float
    gap_to_target_min: Decimal
    gap_above_target_max: Decimal
    suggested_this_month: Decimal
    execution_style: str
    primary_instruction: str
    decision_summary: str
    reasoning_steps: list[str]
    module_cards: list[dict[str, Any]]
    data_quality: dict[str, Any]
    warnings: list[str]

    target_weight_min: float
    target_weight_max: float
    gap_to_min_amount: Decimal
    overweight_above_max_amount: Decimal
    action: str
    suggested_this_month_amount: Decimal
    drivers: dict[str, Any]
    summary: str
    risk_notes: list[str]
    asset_impact_summary: dict[str, str]
    gold_macro_snapshot: dict[str, Any] = Field(default_factory=dict)


class GoldQuoteInput(BaseModel):
    price: Decimal = Field(
        gt=0,
        allow_inf_nan=False,
        max_digits=38,
        decimal_places=18,
        description="价格建议以十进制字符串提交，避免 JSON 浮点精度损失。",
    )
    updated_at: AwareDatetime = Field(description="报价时间须带时区；响应统一转换为 UTC。")


class GoldExecutionSettingsInput(BaseModel):
    rsi_candidate: float | None = None
    rsi_strong: float | None = None
    cci_candidate: float | None = None
    cci_strong: float | None = None
    percent_b_candidate: float | None = None
    percent_b_strong: float | None = None
    return_7d_trigger: float | None = None
    return_14d_trigger: float | None = None
    drawdown_30d_trigger: float | None = None
    drawdown_60d_trigger: float | None = None
    ema20_deviation_trigger: float | None = None
    ema50_deviation_trigger: float | None = None
    candidate_min_signals: int | None = Field(default=None, ge=1)
    trigger_min_signals: int | None = Field(default=None, ge=1)


class GoldExecutionPlanRequest(BaseModel):
    symbol: str = "XAUT_USDT"
    daily_dca_amount: Decimal = Field(
        default=Decimal(0),
        ge=0,
        allow_inf_nan=False,
        max_digits=38,
        decimal_places=8,
        description="金额最多 8 位小数；建议使用十进制字符串。",
    )
    dip_add_amount: Decimal = Field(
        default=Decimal(0),
        ge=0,
        allow_inf_nan=False,
        max_digits=38,
        decimal_places=8,
        description="金额最多 8 位小数；建议使用十进制字符串。",
    )
    cooldown_days: int = Field(default=7, ge=0, le=60)
    quote_max_age_seconds: int = Field(default=172800, ge=60)
    available_cash: Decimal | None = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
        max_digits=38,
        decimal_places=8,
        description="可用金额最多 8 位小数；建议使用十进制字符串。",
    )
    executed_today: bool = False
    last_dip_add_date: date | None = None
    last_dip_cycle_id: str | None = None
    settings: GoldExecutionSettingsInput | None = None
    quote: GoldQuoteInput | None = None
    indicators: dict[str, Any] | None = None
    candles: list[dict[str, Any]] | None = Field(
        default=None, description="请求中的K线时间须带时区；数据库中的无时区时间按UTC读取。"
    )
    now: AwareDatetime | None = Field(default=None, description="评估时间须带时区；缺省为当前UTC。")

    @field_validator("candles")
    @classmethod
    def candle_timestamps_require_timezone(cls, candles):
        for candle in candles or []:
            if candle.get("close") is not None:
                try:
                    _gold_price_adapter.validate_python(candle["close"])
                except ValidationError as error:
                    raise ValueError(
                        "candle close must be a positive finite decimal price"
                    ) from error
            value = candle.get("ts") or candle.get("ts_open") or candle.get("timestamp")
            if value is None:
                continue
            try:
                parsed = (
                    datetime.fromisoformat(value.replace("Z", "+00:00"))
                    if isinstance(value, str)
                    else value
                )
                if (
                    not isinstance(parsed, datetime)
                    or parsed.tzinfo is None
                    or parsed.utcoffset() is None
                ):
                    raise ValueError("candle timestamp requires a timezone")
            except (TypeError, ValueError) as error:
                raise ValueError("candle timestamp requires a timezone") from error
        return candles


class GoldExecutionPlanResponse(BaseModel):
    symbol: str
    as_of: str
    quote: dict[str, Any] = Field(description="price 为十进制字符串；时间统一为 UTC。")
    daily_dca: dict[str, Any] = Field(description="amount 和 estimated_xaut_qty 为十进制字符串。")
    dip_add: dict[str, Any] = Field(description="amount 和 estimated_xaut_qty 为十进制字符串。")
    execution: dict[str, Any] = Field(
        description="金额和预计数量为十进制字符串，最多保留 8 位小数。"
    )
    indicators: dict[str, Any] | None = None
    diagnostics: dict[str, Any]


class GoldMarketStateResponse(BaseModel):
    """XAUT 市场状态合同（xaut_market_state 输出）。

    float 口径（app/core/float_caliber.py）：价格字段（price/xaut_price/
    sma_50/sma_200）为 Decimal 合同值，JSON 序列化输出十进制字符串；无量纲
    比率字段（ret/drawdown/natr/zscore/*_pct）保持 float 登记口径。
    """

    instrument_id: str
    xaut_symbol: str
    source: str
    role: str
    timeframes: list[str]

    price: Decimal | None = None
    ret_1d: float | None = None
    ret_7d: float | None = None
    ret_30d: float | None = None
    drawdown_60d: float | None = None
    natr_14: float | None = None
    volume_zscore: float | None = None
    above_ma50: bool | None = None
    above_ma200: bool | None = None
    daily_window: dict[str, Any] | None = None
    weekly_window: dict[str, Any] | None = None
    updated_at: str | None = None

    xaut_price: Decimal | None = None
    xaut_change_7d_pct: float | None = None
    sma_50: Decimal | None = None
    sma_200: Decimal | None = None
    natr_pct: float | None = None
    distance_to_ma50_pct: float | None = None
    drawdown_pct: float | None = None
    evidence_level: str
    data_quality_note: str
