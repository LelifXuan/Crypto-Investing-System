from app.services.gold_macro_adapter import _gold_macro_snapshot


def _make_macro(indicators: list[dict]) -> dict:
    return {
        "layer_map": {
            "rates_policy": {"indicators": indicators},
            "cross_asset_confirmation": {"indicators": indicators},
            "inflation": {"indicators": indicators},
        },
        "layers": [
            {"layer_key": "rates_policy", "indicators": indicators},
            {"layer_key": "cross_asset_confirmation", "indicators": indicators},
            {"layer_key": "inflation", "indicators": indicators},
        ],
    }


def test_gold_macro_snapshot_missing_returns_missing():
    snapshot = _gold_macro_snapshot({})
    assert snapshot["real_yield_10y"]["bias"] == "missing"
    assert snapshot["dxy"]["bias"] == "missing"
    assert snapshot["cpi_yoy"]["bias"] == "missing"
    assert snapshot["vix"]["bias"] == "missing"


def test_gold_macro_snapshot_real_yield_high_is_bearish():
    # real_yield_5y=2.5 (在 2.0-2.8 之间 → bearish)
    macro = _make_macro(
        [
            {
                "indicator_key": "real_yield_5y",
                "value_num": 2.5,
                "unit": "%",
                "display_label": "5Y Real Yield",
                "source_provider": "fred",
                "status": "ok",
            }
        ]
    )
    snapshot = _gold_macro_snapshot(macro)
    assert snapshot["real_yield_10y"]["bias"] == "bearish"
    assert "实际利率偏高" in snapshot["real_yield_10y"]["bias_reason"]


def test_gold_macro_snapshot_dxy_strong_bearish():
    macro = _make_macro(
        [
            {
                "indicator_key": "dxy",
                "value_num": 110.0,
                "unit": "index",
                "display_label": "DXY",
                "source_provider": "fred",
                "status": "ok",
            }
        ]
    )
    snapshot = _gold_macro_snapshot(macro)
    assert snapshot["dxy"]["bias"] == "strong_bearish"


def test_gold_macro_snapshot_cpi_2d_table_bullish():
    # CPI=2.7 + RealYield=1.0 + DXY=100 → bullish
    macro = _make_macro(
        [
            {
                "indicator_key": "cpi_yoy",
                "value_num": 2.7,
                "unit": "%",
                "display_label": "CPI",
                "source_provider": "fred",
                "status": "ok",
            },
            {
                "indicator_key": "real_yield_5y",
                "value_num": 1.0,
                "unit": "%",
                "display_label": "5Y",
                "source_provider": "fred",
                "status": "ok",
            },
            {
                "indicator_key": "dxy",
                "value_num": 100.0,
                "unit": "index",
                "display_label": "DXY",
                "source_provider": "fred",
                "status": "ok",
            },
        ]
    )
    snapshot = _gold_macro_snapshot(macro)
    assert snapshot["cpi_yoy"]["bias"] == "bullish"
    assert "抗通胀需求" in snapshot["cpi_yoy"]["bias_reason"]


def test_gold_macro_snapshot_cpi_high_with_tight_yields_bearish():
    # CPI=3.2 + RealYield=2.1 + DXY=106 → bearish
    macro = _make_macro(
        [
            {
                "indicator_key": "cpi_yoy",
                "value_num": 3.2,
                "unit": "%",
                "display_label": "CPI",
                "source_provider": "fred",
                "status": "ok",
            },
            {
                "indicator_key": "real_yield_5y",
                "value_num": 2.1,
                "unit": "%",
                "display_label": "5Y",
                "source_provider": "fred",
                "status": "ok",
            },
            {
                "indicator_key": "dxy",
                "value_num": 106.0,
                "unit": "index",
                "display_label": "DXY",
                "source_provider": "fred",
                "status": "ok",
            },
        ]
    )
    snapshot = _gold_macro_snapshot(macro)
    assert snapshot["cpi_yoy"]["bias"] == "bearish"


def test_gold_macro_snapshot_liquidity_shock_detection():
    # VIX=30 + DXY=106 + RealYield=2.1 → liquidity_shock
    macro = _make_macro(
        [
            {
                "indicator_key": "vix",
                "value_num": 30.0,
                "unit": "index",
                "display_label": "VIX",
                "source_provider": "fred",
                "status": "ok",
            },
            {
                "indicator_key": "dxy",
                "value_num": 106.0,
                "unit": "index",
                "display_label": "DXY",
                "source_provider": "fred",
                "status": "ok",
            },
            {
                "indicator_key": "real_yield_5y",
                "value_num": 2.1,
                "unit": "%",
                "display_label": "5Y",
                "source_provider": "fred",
                "status": "ok",
            },
        ]
    )
    snapshot = _gold_macro_snapshot(macro)
    assert snapshot["_diagnostics"]["liquidity_shock_detected"] is True
    assert snapshot["vix"]["bias"] == "bearish"  # 流动性冲击下 VIX 急升 ≠ 避险
    assert snapshot["dxy"]["bias"] == "bearish"
    assert "流动性冲击" in snapshot["vix"]["bias_reason"]


def test_gold_macro_snapshot_handles_string_value_num():
    """回归测试：value_num 为字符串时不应抛 TypeError（生产 MacroOverviewService 可能传字符串）。"""
    macro = _make_macro(
        [
            {
                "indicator_key": "vix",
                "value_num": "30.5",
                "unit": "index",
                "display_label": "VIX",
                "source_provider": "fred",
                "status": "ok",
            },
            {
                "indicator_key": "dxy",
                "value_num": "106.2",
                "unit": "index",
                "display_label": "DXY",
                "source_provider": "fred",
                "status": "ok",
            },
            {
                "indicator_key": "real_yield_5y",
                "value_num": "2.3",
                "unit": "%",
                "display_label": "5Y",
                "source_provider": "fred",
                "status": "ok",
            },
        ]
    )
    snapshot = _gold_macro_snapshot(macro)
    assert snapshot["vix"]["value"] == 30.5
    assert snapshot["dxy"]["value"] == 106.2
    assert snapshot["real_yield_10y"]["value"] == 2.3
    # 流动性冲击仍能触发（用数字比较）
    assert snapshot["_diagnostics"]["liquidity_shock_detected"] is True


def test_gold_macro_snapshot_handles_invalid_value_num():
    """回归测试：value_num 完全无效（非数字字符串）应被识别为 missing 而非崩溃。"""
    macro = _make_macro(
        [
            {
                "indicator_key": "vix",
                "value_num": "N/A",
                "unit": "index",
                "display_label": "VIX",
                "source_provider": "fred",
                "status": "ok",
            },
        ]
    )
    snapshot = _gold_macro_snapshot(macro)
    assert snapshot["vix"]["value"] is None
    assert snapshot["vix"]["bias"] == "missing"


def test_gold_macro_snapshot_dxy_resolves_via_dollar_index_alias():
    """DXY should be found when stored as 'dollar_index' in layers."""
    from app.services.gold_macro_adapter import _gold_macro_snapshot

    macro = {
        "layers": [
            {
                "layer_key": "cross_asset_confirmation",
                "indicators": [
                    {
                        "indicator_key": "dollar_index",
                        "value_num": 120.4,
                        "unit": "index",
                        "display_label": "美元指数 DXY",
                        "source_provider": "fred_public_csv",
                        "observation_ts": "2026-06-18T00:00:00",
                    }
                ],
            }
        ],
        "layer_map": {},
    }
    result = _gold_macro_snapshot(macro)
    assert result["dxy"]["value"] == 120.4
    assert result["dxy"]["bias"] != "missing"
    assert result["dxy"]["source"] == "fred_public_csv"


def test_gold_macro_snapshot_dxy_found_when_keyed_as_dxy():
    """DXY should also work when stored directly as 'dxy'."""
    from app.services.gold_macro_adapter import _gold_macro_snapshot

    macro = {
        "layers": [
            {
                "layer_key": "cross_asset_confirmation",
                "indicators": [
                    {
                        "indicator_key": "dxy",
                        "value_num": 97.0,
                        "unit": "index",
                        "display_label": "DXY",
                        "source_provider": "fred_public_csv",
                        "observation_ts": "2026-06-18T00:00:00",
                    }
                ],
            }
        ],
        "layer_map": {},
    }
    result = _gold_macro_snapshot(macro)
    assert result["dxy"]["value"] == 97.0
    assert result["dxy"]["bias"] == "strong_bullish"  # 97.0 <= 98


def test_gold_macro_snapshot_dxy_found_in_layer_map_only():
    """DXY should be found when only present in layer_map (not layers)."""
    from app.services.gold_macro_adapter import _gold_macro_snapshot

    macro = {
        "layers": [],
        "layer_map": {
            "cross_asset_confirmation": {
                "indicators": [
                    {
                        "indicator_key": "dollar_index",
                        "value_num": 120.4,
                        "unit": "index",
                        "display_label": "美元指数 DXY",
                        "source_provider": "fred_public_csv",
                        "observation_ts": "2026-06-18T00:00:00",
                    }
                ]
            }
        },
    }
    result = _gold_macro_snapshot(macro)
    assert result["dxy"]["value"] == 120.4
    assert result["dxy"]["bias"] != "missing"
    assert result["dxy"]["source"] == "fred_public_csv"


def test_gold_macro_snapshot_cpi_resolves_via_us_cpi_yoy_alias():
    """CPI should be found when stored as 'us_cpi_yoy' in layers."""
    from app.services.gold_macro_adapter import _gold_macro_snapshot

    macro = {
        "layers": [
            {
                "layer_key": "inflation",
                "indicators": [
                    {
                        "indicator_key": "us_cpi_yoy",
                        "value_num": 2.7,
                        "unit": "%",
                        "display_label": "美国CPI同比",
                        "source_provider": "fred_public_csv",
                        "observation_ts": "2026-06-18T00:00:00",
                    },
                    {
                        "indicator_key": "real_yield_5y",
                        "value_num": 1.0,
                        "unit": "%",
                        "display_label": "5Y Real Yield",
                        "source_provider": "fred",
                        "observation_ts": "2026-06-18T00:00:00",
                    },
                    {
                        "indicator_key": "dxy",
                        "value_num": 100.0,
                        "unit": "index",
                        "display_label": "DXY",
                        "source_provider": "fred",
                        "observation_ts": "2026-06-18T00:00:00",
                    },
                ],
            }
        ],
        "layer_map": {},
    }
    result = _gold_macro_snapshot(macro)
    assert result["cpi_yoy"]["value"] == 2.7
    assert result["cpi_yoy"]["bias"] == "bullish"
    assert result["cpi_yoy"]["source"] == "fred_public_csv"
