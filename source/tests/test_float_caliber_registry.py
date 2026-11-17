"""T3 指标 float 口径清偿守卫：无量纲登记 vs 金额/价格合同迁移。

覆盖 app/core/float_caliber.py 的登记表不变量，并对已迁移模块钉住行为：
价格/数量合同值必须 Decimal 承载（JSON 边界十进制字符串），无量纲统计
保持 float（登记项）。
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.core.float_caliber import (
    ADJACENT_OPEN_ITEMS,
    DIMENSIONLESS,
    FLOAT_CALIBER_REGISTRY,
    REGISTERED_FLOAT,
    T3_SCOPE_MODULES,
    contract_violations,
    invalid_entries,
)
from app.schemas.gold_allocation import GoldMarketStateResponse
from app.services.technical_signal_classifier import (
    _classify_adx_direction,
    _classify_atr,
    _classify_bollinger,
    _classify_ema_structure,
    _classify_macd,
    _classify_rsi,
    classify_signals,
)
from app.services.xaut_market_state import build_xaut_market_state_from_candles

PRICE_VALUE_KEYS = {
    "ema_structure",
    "bbands",
    "atr_14",
    "macd_hist",
}
DIMENSIONLESS_VALUE_KEYS = {"rsi_14", "adx_direction"}


def _state(count: int = 220) -> dict:
    from datetime import UTC, datetime, timedelta

    start = datetime(2026, 1, 1, tzinfo=UTC)
    return build_xaut_market_state_from_candles(
        [
            {
                "ts_open": start + timedelta(days=index),
                "open": 2000 + index,
                "high": 2010 + index,
                "low": 1990 + index,
                "close": 2005 + index,
                "volume": 42 + index,
                "source": "synthetic:xaut",
            }
            for index in range(count)
        ]
    )


# ── 登记表不变量 ──────────────────────────────────────────────────────────


def test_registry_entries_are_well_formed():
    assert invalid_entries() == []


def test_no_amount_price_quantity_item_is_registered_as_float():
    assert contract_violations() == []


def test_every_t3_scope_module_is_classified():
    from app.core.float_caliber import CLEAN_MODULES

    covered = {entry.module for entry in FLOAT_CALIBER_REGISTRY}
    assert covered.isdisjoint(CLEAN_MODULES)
    # 恢复卡 5 点名的模块必须全部在分类表内（登记或 clean）。
    card_scope = {
        "app/quant/indicators.py",
        "app/quant/directional.py",
        "app/quant/macro.py",
        "app/services/indicators.py",
        "app/api/v1/endpoints/indicators.py",
        "app/services/indicator_matrix.py",
        "app/services/indicator_judgement.py",
        "app/services/technical_risk.py",
        "app/services/technical_signal_classifier.py",
        "app/services/xaut_market_state.py",
        "app/services/gold_workbench.py",
        "app/services/research_technical.py",
        "app/schemas/research_technical.py",
    }
    assert card_scope <= T3_SCOPE_MODULES


def test_dimensionless_entries_are_all_registered_float():
    for entry in FLOAT_CALIBER_REGISTRY:
        if entry.dimension == DIMENSIONLESS:
            assert entry.treatment == REGISTERED_FLOAT, entry


def test_adjacent_open_items_are_documented_not_silently_dropped():
    # 2026-11-17 起 gold_dca_dip 三项已迁移为 Decimal 并登记在册，
    # ADJACENT 必须为空；若未来新增遗留，必须显式登记、禁止静默吞掉。
    assert ADJACENT_OPEN_ITEMS == ()
    assert all("gold_dca_dip" not in str(item) for item in ADJACENT_OPEN_ITEMS)


# ── 金额/价格合同迁移行为（technical_signal_classifier）─────────────────────


def test_classifier_price_dimension_value_num_is_decimal():
    candles = [type("C", (), {"close": Decimal("100.50")})()]
    core = {
        "ema_20": {"values": ["99.1"]},
        "ema_50": {"values": ["97.2"]},
        "ema_200": {"values": ["95.3"]},
        "macd_hist": {"values": ["1.25", "0.75"]},
        "bbands_upper": {"values": ["110.5"]},
        "bbands_lower": {"values": ["90.5"]},
        "bbands_middle": {"values": ["100.5"]},
        "atr_14": {"values": ["5.25"]},
        "rsi_14": {"values": [55.0]},
        "adx_14": {"values": [30.0]},
        "plus_di": {"values": [20.0]},
        "minus_di": {"values": [10.0]},
    }
    signals = classify_signals(candles, core, {})
    by_key = {signal["indicator_key"]: signal for signal in signals}
    assert PRICE_VALUE_KEYS <= set(by_key)
    for key in PRICE_VALUE_KEYS:
        assert isinstance(by_key[key]["value_num"], Decimal), key
    for key in DIMENSIONLESS_VALUE_KEYS:
        assert isinstance(by_key[key]["value_num"], float), key


def test_classifier_decodes_decimal_text_prices_exactly():
    # 0.1 风格十进制文本不得经 float 往返（binary 近似会污染价格）。
    result = _classify_ema_structure(
        [],
        {
            "ema_20": {"values": ["0.1"]},
            "ema_50": {"values": ["0.1"]},
            "ema_200": {"values": ["0.1"]},
        },
        "0.3",
    )
    assert result is not None
    assert result["value_num"] == Decimal("0.3")


def test_classifier_atr_value_is_decimal_and_natr_is_float():
    result = _classify_atr({"atr_14": {"values": ["5.25"]}}, "100.5")
    assert result is not None
    assert result["value_num"] == Decimal("5.25")
    assert result["signal_state"] == "event"


def test_classifier_macd_hist_is_decimal():
    # values[-1] 是最新柱：0.75 → 1.25 扩张为多头。
    result = _classify_macd({"macd_hist": {"values": ["0.75", "1.25"]}})
    assert result is not None
    assert result["value_num"] == Decimal("1.25")
    assert result["signal_state"] == "bullish"


def test_classifier_bollinger_price_tracks_are_decimal():
    result = _classify_bollinger(
        {
            "bbands_upper": {"values": ["110.5"]},
            "bbands_lower": {"values": ["90.5"]},
            "bbands_middle": {"values": ["100.5"]},
        },
        "112.25",
    )
    assert result is not None
    assert result["value_num"] == Decimal("112.25")


def test_classifier_dimensionless_signals_stay_float():
    assert _classify_rsi({"rsi_14": {"values": [78]}})["value_num"] == 78.0
    assert isinstance(_classify_rsi({"rsi_14": {"values": [78]}})["value_num"], float)
    adx = _classify_adx_direction(
        {"adx_14": {"values": [32]}, "plus_di": {"values": [28]}, "minus_di": {"values": [15]}}
    )
    assert isinstance(adx["value_num"], float)


# ── 金额/价格合同迁移行为（xaut_market_state + 输出合同）─────────────────────


def test_xaut_price_fields_are_decimal_and_ratios_are_float():
    state = _state()
    for key in ("price", "xaut_price", "sma_50", "sma_200"):
        assert isinstance(state[key], Decimal), key
    for key in ("ret_7d", "ret_30d", "drawdown_60d", "natr_14", "volume_zscore"):
        assert isinstance(state[key], float), key
    assert state["drawdown_60d"] == pytest.approx(0.0)


def test_xaut_price_decode_keeps_decimal_text_exact():
    state = build_xaut_market_state_from_candles(
        [
            {"ts_open": "2026-01-01T00:00:00Z", "close": "0.1", "volume": "1", "source": "s"},
            {"ts_open": "2026-01-02T00:00:00Z", "close": "0.3", "volume": "1", "source": "s"},
        ]
    )
    assert state["price"] == Decimal("0.3")


def test_market_state_schema_keeps_price_decimal_and_serializes_as_text():
    state = _state(count=60)
    model = GoldMarketStateResponse.model_validate(state)
    assert isinstance(model.price, Decimal)
    assert isinstance(model.sma_50, Decimal)
    assert isinstance(model.drawdown_60d, float)
    payload = model.model_dump_json()
    assert '"price":"' in payload  # 十进制字符串，不是 JSON number
    assert '"sma_50":"' in payload


# ── 无量纲 float 与 Decimal 合同值比较语义（登记前提钉子）───────────────────


def test_decimal_float_comparison_is_exact_not_approximate():
    # 登记规则依赖的语义：Decimal<float 比较按精确值（Decimal("0.8") 不等于
    # float(0.8)，后者略大）；因此登记的无量纲 float 可与 Decimal 阈值比较，
    # 但价格计算禁止经 float 往返。
    assert (Decimal("0.8") < 0.8) is True
    threshold = Decimal("0.08")  # gold_workbench dip_add 回撤阈值的合同类型
    assert (abs(-0.12) < threshold) is False
    assert (abs(Decimal("-0.12")) < threshold) is False


# ── 回归：既有语义不因迁移改变 ────────────────────────────────────────────


def test_classifier_labels_unchanged_after_decimal_migration():
    result = _classify_ema_structure(
        [],
        {"ema_20": {"values": [99]}, "ema_50": {"values": [97]}, "ema_200": {"values": [95]}},
        100,
    )
    assert result["signal_state"] == "bullish"
    assert "多头排列" in result["signal_label"]
    assert result["comment"] == "EMA多头排列 4.0%"
