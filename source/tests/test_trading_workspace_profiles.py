"""W1-A / P01.1 测试：五视图 Profile 冻结、版本不覆盖、G-D01 身份正反例。

覆盖任务卡验收项：
- 每 profile 冻结字段完整性（结构与趋势/辅助证据/容差/primary_horizon/
  bar_interval/profile_version，视图 × 字段全量锚定）；
- 版本不覆盖（调参注册新版本，旧版本保留可回放）；
- G-D01 缺字段拒绝反例（缺 venue/product/单位/日历明确拒绝）；
- XAUT 代理与黄金现货身份隔离（登记为不同 instrument 并注明代理属性）；
- 跨身份混用拒绝（同名不同产品、未登记 instrument 绑定、角色混用）。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.db.models.instrument import Instrument as CatalogInstrument
from app.services.trading_workspace import (
    PROFILE_REGISTRY,
    ROLE_ANALYSIS,
    ROLE_EXECUTION,
    CatalogMapping,
    IdentityConflictError,
    IdentityMismatchError,
    IdentityRegistry,
    IdentityValidationError,
    ProfileContractError,
    ProfileRegistry,
    ProfileVersionConflict,
    UnknownInstrumentError,
    ViewProfile,
    get_profile,
    map_catalog_instrument,
    validate_instrument_payload,
    validate_profile,
    validate_series_payload,
)
from app.services.trading_workspace.profiles import (
    BUILTIN_PROFILES,
    CRYPTO_DAILY_V1,
)

UTC = timezone.utc

# 容差 ATR spec 的 key 按交易级别锚定（周/日/4h 各自独立，不能互相冒充）。
ATR_KEY_BY_HORIZON = {"weekly": "atr14_weekly", "daily": "atr14_daily", "h4": "atr14_4h"}

# 期望冻结表：视图 × 分组 × {spec key: research_only}。
# 任何未声明的字段增删或 research_only 变化都会打破本表——这是特性：
# 调参必须注册新 profile_version（G-A02「调参不覆盖旧规则」）。
EXPECTED_FROZEN: dict[str, dict] = {
    "crypto_weekly": {
        "profile_version": "crypto-weekly-v1",
        "markets": ("crypto",),
        "primary_horizon": "weekly",
        "bar_interval": "1w",
        "structure_trend": {
            "weekly_structure": False,
            "sma50_daily": False,
            "sma200_daily": False,
        },
        "auxiliary_evidence": {
            "rsi14_weekly": True,
            "macd_weekly": True,
            "btc_cost_basis": False,
            "options_background_midlong": False,
        },
        "tolerance": {
            "atr14_weekly": True,
            "full_week_boundary": False,
        },
    },
    "crypto_daily": {
        "profile_version": "crypto-daily-v1",
        "markets": ("crypto",),
        "primary_horizon": "daily",
        "bar_interval": "1d",
        "structure_trend": {
            "daily_structure": False,
            "sma50_daily": False,
            "sma200_daily": False,
        },
        "auxiliary_evidence": {
            "rvol20_daily": True,
            "avwap_daily": True,
            "momentum_selected_daily": True,
            "funding_same_window": False,
            "recent_events_daily": False,
        },
        "tolerance": {
            "atr14_daily": True,
            "full_day_boundary": False,
        },
    },
    "crypto_h4": {
        "profile_version": "crypto-h4-v1",
        "markets": ("crypto",),
        "primary_horizon": "h4",
        "bar_interval": "4h",
        "structure_trend": {
            "h4_structure": False,
            "ema20_4h": True,
            "ema50_4h": True,
        },
        "auxiliary_evidence": {
            "rvol20_4h": True,
            "spot_futures_cvd": False,
            "oi_quantity_4h": False,
            "funding_rate_4h": False,
            "higher_tf_background": False,
        },
        "tolerance": {
            "atr14_4h": True,
            "full_h4_boundary": False,
        },
    },
    "traditional_weekly": {
        "profile_version": "traditional-weekly-v1",
        "markets": ("commodity", "equity"),
        "primary_horizon": "weekly",
        "bar_interval": "1w",
        "structure_trend": {
            "market_weekly_structure": False,
            "sma50_daily": False,
            "sma200_daily": False,
        },
        "auxiliary_evidence": {
            "relative_strength": False,
            "cot_supply_demand": False,
            "sector_fundamentals": False,
            "options_by_coverage": False,
        },
        "tolerance": {
            "atr14_weekly": True,
            "trading_calendar_week": False,
        },
    },
    "traditional_daily": {
        "profile_version": "traditional-daily-v1",
        "markets": ("commodity", "equity"),
        "primary_horizon": "daily",
        "bar_interval": "1d",
        "structure_trend": {
            "daily_structure": False,
            "daily_trend": False,
            "daily_volatility": False,
            "sma50_daily": False,
            "sma200_daily": False,
        },
        "auxiliary_evidence": {
            "participation": False,
            "earnings_inventory_events": False,
            "derivatives_by_applicability": False,
        },
        "tolerance": {
            "atr14_daily": True,
            "valid_trading_day": False,
            "gap_and_instrument_rules": False,
        },
    },
}


def _flags(profile: ViewProfile, group: str) -> dict[str, bool]:
    return {spec.key: spec.research_only for spec in getattr(profile, group)}


# ---------------------------------------------------------------------------
# 1. 每 profile 冻结字段完整性
# ---------------------------------------------------------------------------


def test_builtin_registry_has_exactly_five_views():
    assert all(PROFILE_REGISTRY.versions(pid) for pid in EXPECTED_FROZEN)
    assert sorted(EXPECTED_FROZEN) == [
        "crypto_daily",
        "crypto_h4",
        "crypto_weekly",
        "traditional_daily",
        "traditional_weekly",
    ]
    assert len(BUILTIN_PROFILES) == 5
    assert all(
        PROFILE_REGISTRY.versions(p.profile_id) == (p.profile_version,) for p in BUILTIN_PROFILES
    )


@pytest.mark.parametrize("profile_id", sorted(EXPECTED_FROZEN))
def test_profile_frozen_fields_complete(profile_id: str):
    profile = get_profile(profile_id)
    expected = EXPECTED_FROZEN[profile_id]
    assert profile.profile_version == expected["profile_version"]
    assert tuple(m.value for m in profile.markets) == expected["markets"]
    assert profile.primary_horizon == expected["primary_horizon"]
    assert profile.bar_interval == expected["bar_interval"]
    for group in ("structure_trend", "auxiliary_evidence", "tolerance"):
        assert _flags(profile, group) == expected[group], f"{profile_id}/{group}"
    assert profile.structure_trend_summary.strip()
    assert profile.auxiliary_evidence_summary.strip()
    assert profile.tolerance_summary.strip()
    assert profile.deadline_basis.strip()
    for spec in profile.all_specs():
        assert spec.key and spec.kind and spec.role
        if spec.kind in ("SMA", "EMA", "ATR", "RSI", "MACD", "RVOL", "AVWAP"):
            assert spec.input_bar_interval, spec.key


@pytest.mark.parametrize("profile_id", sorted(EXPECTED_FROZEN))
def test_primary_horizon_is_not_bar_interval(profile_id: str):
    """交易级别 ≠ K 线计算周期（算法合同 §2）；两者不得混为一谈。"""
    profile = get_profile(profile_id)
    assert profile.primary_horizon != profile.bar_interval
    validate_profile(profile)  # horizon/interval 对应关系自洽


@pytest.mark.parametrize("profile_id", ["crypto_weekly", "traditional_weekly"])
def test_weekly_profiles_reference_daily_ma(profile_id: str):
    """G-A02 锚点「周机会仍标日MA」：周线视图的 SMA50/200 输入是日线。"""
    profile = get_profile(profile_id)
    for key in ("sma50_daily", "sma200_daily"):
        spec = profile.spec(key)
        assert spec is not None
        assert spec.input_bar_interval == "1d"
        assert spec.input_bar_interval != profile.bar_interval


def test_candidate_params_are_research_only():
    """候选参数标 research_only：除已确认的 SMA50/200 身份外，指标参数一律 True。"""
    for profile in BUILTIN_PROFILES:
        for spec in profile.all_specs():
            if spec.key in ("sma50_daily", "sma200_daily"):
                assert spec.research_only is False
                assert spec.param("period") in ("50", "200")
                continue
            if spec.params:  # 带数值参数的都是候选基线（待定 #7/#10）
                assert spec.research_only is True, f"{profile.profile_id}/{spec.key}"
        # 容差 ATR14 是候选风险尺度（算法合同 §3 末段）
        atr_key = ATR_KEY_BY_HORIZON[profile.primary_horizon]
        atr = profile.spec(atr_key)
        assert atr is not None and atr.research_only is True
        assert atr.param("period") == "14"


# ---------------------------------------------------------------------------
# 2. 版本不覆盖
# ---------------------------------------------------------------------------


def test_profile_version_not_overwritten():
    """调参不覆盖旧版本：同版本号不同内容拒绝，新版本号追加且旧版本保留。"""
    registry = ProfileRegistry()
    registry.register(CRYPTO_DAILY_V1)

    def _tuned() -> ViewProfile:
        atr = replace(
            CRYPTO_DAILY_V1.spec("atr14_daily"),
            params=(("period", "7"),),  # 模拟调参
        )
        tolerance = tuple(atr if s.key == "atr14_daily" else s for s in CRYPTO_DAILY_V1.tolerance)
        return replace(CRYPTO_DAILY_V1, profile_version="crypto-daily-v2", tolerance=tolerance)

    tuned = _tuned()
    registry.register(tuned)

    # 旧版本保留、内容未被改写、可按版本号回放
    assert registry.get("crypto-daily-v1") == CRYPTO_DAILY_V1
    assert registry.get("crypto-daily-v2") is tuned
    assert registry.versions("crypto_daily") == ("crypto-daily-v1", "crypto-daily-v2")
    assert registry.latest("crypto_daily") is tuned
    assert registry.get("crypto-daily-v1").spec("atr14_daily").param("period") == "14"

    # 同版本号不同内容 → 拒绝
    with pytest.raises(ProfileVersionConflict):
        registry.register(replace(tuned, deadline_basis="tampered"))
    # 相同内容重复注册 → 幂等，不产生新版本
    registry.register(tuned)
    assert registry.versions("crypto_daily") == ("crypto-daily-v1", "crypto-daily-v2")


def test_get_profile_rejects_cross_view_version():
    with pytest.raises(ProfileVersionConflict):
        get_profile("crypto_daily", version="crypto-weekly-v1")
    assert get_profile("crypto_daily", version="crypto-daily-v1") is CRYPTO_DAILY_V1


def test_incomplete_profile_rejected():
    """冻结字段完整性反例：缺分组/版本号错/级别周期不匹配/角色串组均拒绝。"""
    with pytest.raises(ProfileContractError):
        validate_profile(replace(CRYPTO_DAILY_V1, tolerance=()))
    with pytest.raises(ProfileContractError):
        validate_profile(replace(CRYPTO_DAILY_V1, profile_version="crypto-daily-v1.1"))
    with pytest.raises(ProfileContractError):
        validate_profile(replace(CRYPTO_DAILY_V1, bar_interval="1w"))
    misplaced = replace(
        CRYPTO_DAILY_V1,
        structure_trend=CRYPTO_DAILY_V1.structure_trend + (CRYPTO_DAILY_V1.spec("atr14_daily"),),
    )
    with pytest.raises(ProfileContractError):
        validate_profile(misplaced)
    duplicate = replace(
        CRYPTO_DAILY_V1,
        structure_trend=CRYPTO_DAILY_V1.structure_trend + (CRYPTO_DAILY_V1.spec("sma50_daily"),),
    )
    with pytest.raises(ProfileContractError):
        validate_profile(duplicate)
    # 全局注册表也拒绝不完整 profile
    with pytest.raises(ProfileContractError):
        ProfileRegistry().register(replace(CRYPTO_DAILY_V1, tolerance=()))


# ---------------------------------------------------------------------------
# 3. G-D01 缺字段拒绝反例（+ 正例）
# ---------------------------------------------------------------------------


def _instrument_payload(**overrides) -> dict:
    payload = {
        "instrument_id": "btc-usdt-perp",
        "market": "crypto",
        "asset": "BTC",
        "venue": "okx",
        "product": "linear_perp",
        "quote_currency": "USDT",
        "settle_currency": "USDT",
        "multiplier": "0.01",
        "tick_size": "0.1",
        "lot_size": "1",
        "calendar_id": "crypto-24x7",
        "valid_from": "2026-01-01T00:00:00+00:00",
    }
    payload.update(overrides)
    for key in [k for k, v in overrides.items() if v is None]:
        payload.pop(key, None)
    return payload


def test_instrument_positive_example_validates():
    instrument = validate_instrument_payload(_instrument_payload())
    assert instrument.instrument_id == "btc-usdt-perp"
    assert instrument.market.value == "crypto"
    assert isinstance(instrument.multiplier, Decimal)
    assert isinstance(instrument.tick_size, Decimal)
    assert instrument.valid_from == datetime(2026, 1, 1, tzinfo=UTC)
    assert instrument.valid_from.tzinfo is not None


@pytest.mark.parametrize(
    "missing_field",
    ["venue", "product", "quote_currency", "settle_currency", "calendar_id", "multiplier"],
)
def test_instrument_missing_field_rejected(missing_field: str):
    """G-D01 反例：缺交易场所/产品/单位/日历时明确拒绝，缺失字段名列在错误里。"""
    with pytest.raises(IdentityValidationError) as exc:
        validate_instrument_payload(_instrument_payload(**{missing_field: None}))
    assert missing_field in exc.value.missing_fields
    assert missing_field in str(exc.value)


@pytest.mark.parametrize("blank_field", ["venue", "product", "calendar_id"])
def test_instrument_blank_field_rejected(blank_field: str):
    with pytest.raises(IdentityValidationError):
        validate_instrument_payload(_instrument_payload(**{blank_field: "  "}))


def test_instrument_float_price_rejected():
    """金额/价格禁 float：float tick_size 明确拒绝，不静默转 Decimal。"""
    with pytest.raises(IdentityValidationError):
        validate_instrument_payload(_instrument_payload(tick_size=0.1))


def test_instrument_naive_datetime_rejected():
    with pytest.raises(IdentityValidationError):
        validate_instrument_payload(_instrument_payload(valid_from="2026-01-01T00:00:00"))


def test_instrument_invalid_market_rejected():
    with pytest.raises(IdentityValidationError):
        validate_instrument_payload(_instrument_payload(market="forex"))


def test_series_positive_example_validates():
    series = validate_series_payload(
        {
            "series_id": "btc-usdt-perp:1d:trade:okx",
            "instrument_id": "btc-usdt-perp",
            "bar_interval": "1d",
            "price_basis": "trade",
            "volume_unit": "coins",
            "provider": "okx",
        }
    )
    assert series.session == "regular"


@pytest.mark.parametrize("bad_unit", ["USD", "usd", "coin", ""])
def test_series_unit_counterexample_rejected(bad_unit: str):
    """G-D01「币/张/USD单位反例」：USD 是货币不是成交量单位，单位维度不许混。"""
    with pytest.raises(IdentityValidationError):
        validate_series_payload(
            {
                "series_id": "btc-usdt-perp:1d:trade:okx",
                "instrument_id": "btc-usdt-perp",
                "bar_interval": "1d",
                "price_basis": "trade",
                "volume_unit": bad_unit,
                "provider": "okx",
            }
        )


def test_series_missing_fields_rejected():
    with pytest.raises(IdentityValidationError) as exc:
        validate_series_payload({"series_id": "s1"})
    assert "instrument_id" in exc.value.missing_fields
    assert "volume_unit" in exc.value.missing_fields


# ---------------------------------------------------------------------------
# 4. XAUT / 黄金身份隔离
# ---------------------------------------------------------------------------


def _gold_spot_payload() -> dict:
    return {
        "instrument_id": "gold-spot-xau",
        "market": "commodity",
        "asset": "XAU",
        "venue": "lbma-otc",
        "product": "spot",
        "quote_currency": "USD",
        "settle_currency": "USD",
        "multiplier": "1",
        "tick_size": "0.01",
        "lot_size": "0.001",
        "calendar_id": "commodity-london",
        "valid_from": "2026-01-01T00:00:00+00:00",
    }


def test_xaut_proxy_and_gold_spot_are_distinct_identities():
    """XAUT 代理 ≠ 黄金现货：登记为不同 instrument，代理属性显式注明。"""
    registry = IdentityRegistry()
    xaut = registry.register_instrument(
        _instrument_payload(instrument_id="xaut-usdt-synth", asset="XAUT"),
        role=ROLE_ANALYSIS,
        is_proxy=True,
        proxy_for="gold_spot(XAU)",
        identity_notes=("Tether Gold 代币化黄金代理；不是黄金现货/黄金期货",),
    )
    gold = registry.register_instrument(_gold_spot_payload(), role=ROLE_EXECUTION)

    assert xaut.instrument.instrument_id == "xaut-usdt-synth"
    assert gold.instrument.instrument_id == "gold-spot-xau"
    assert xaut.instrument.asset == "XAUT"
    assert gold.instrument.asset == "XAU"
    assert xaut.instrument.market.value == "crypto"
    assert gold.instrument.market.value == "commodity"
    assert xaut.is_proxy is True and xaut.proxy_for == "gold_spot(XAU)"
    assert gold.is_proxy is False and gold.proxy_for is None
    assert xaut.identity_notes != gold.identity_notes

    # 互相当对方用 → 跨身份混用拒绝
    with pytest.raises(IdentityMismatchError):
        registry.ensure_identity("xaut-usdt-synth", asset="XAU")
    with pytest.raises(IdentityMismatchError):
        registry.ensure_identity("gold-spot-xau", asset="XAUT")
    with pytest.raises(IdentityMismatchError):
        registry.ensure_identity("xaut-usdt-synth", market="commodity")


def test_proxy_registration_requires_proxy_for():
    registry = IdentityRegistry()
    with pytest.raises(IdentityValidationError):
        registry.register_instrument(
            _instrument_payload(instrument_id="xaut-usdt-synth", asset="XAUT"),
            role=ROLE_ANALYSIS,
            is_proxy=True,
        )


# ---------------------------------------------------------------------------
# 5. 跨身份混用拒绝
# ---------------------------------------------------------------------------


def test_same_instrument_id_different_identity_rejected():
    """同名不同产品反例：同 instrument_id 不同产品/单位必须拒绝。"""
    registry = IdentityRegistry()
    registry.register_instrument(_instrument_payload(), role=ROLE_ANALYSIS)
    with pytest.raises(IdentityConflictError):
        registry.register_instrument(
            _instrument_payload(product="spot", multiplier="1"), role=ROLE_ANALYSIS
        )
    with pytest.raises(IdentityConflictError):
        registry.register_instrument(
            _instrument_payload(), role=ROLE_EXECUTION
        )  # 同 id 不同角色也是不同身份条目


def test_series_binding_to_unregistered_instrument_rejected():
    registry = IdentityRegistry()
    with pytest.raises(UnknownInstrumentError):
        registry.register_series(
            {
                "series_id": "ghost:1d:trade:x",
                "instrument_id": "ghost-instrument",
                "bar_interval": "1d",
                "price_basis": "trade",
                "volume_unit": "coins",
                "provider": "x",
            }
        )


def test_series_same_id_different_unit_rejected():
    registry = IdentityRegistry()
    registry.register_instrument(_instrument_payload(), role=ROLE_ANALYSIS)
    registry.register_series(
        {
            "series_id": "btc-usdt-perp:1d:trade:okx",
            "instrument_id": "btc-usdt-perp",
            "bar_interval": "1d",
            "price_basis": "trade",
            "volume_unit": "coins",
            "provider": "okx",
        }
    )
    with pytest.raises(IdentityConflictError):
        registry.register_series(
            {
                "series_id": "btc-usdt-perp:1d:trade:okx",
                "instrument_id": "btc-usdt-perp",
                "bar_interval": "1d",
                "price_basis": "trade",
                "volume_unit": "contracts",
                "provider": "okx",
            }
        )


def test_analysis_instrument_cannot_be_used_as_execution():
    """分析标的与执行产品分开登记：analysis-only 身份不能当执行产品。"""
    registry = IdentityRegistry()
    registry.register_instrument(
        _instrument_payload(instrument_id="xaut-usdt-synth", asset="XAUT"),
        role=ROLE_ANALYSIS,
        is_proxy=True,
        proxy_for="gold_spot(XAU)",
    )
    registry.register_instrument(_gold_spot_payload(), role=ROLE_EXECUTION)

    with pytest.raises(IdentityMismatchError):
        registry.ensure_role("xaut-usdt-synth", ROLE_EXECUTION)
    registry.ensure_role("xaut-usdt-synth", ROLE_ANALYSIS)  # 正例：同角色可用
    with pytest.raises(IdentityMismatchError):
        registry.ensure_role("gold-spot-xau", ROLE_ANALYSIS)
    registry.ensure_role("gold-spot-xau", ROLE_EXECUTION)


# ---------------------------------------------------------------------------
# 6. 既有目录只读适配（不写库、不造值）
# ---------------------------------------------------------------------------


def _catalog_row(**metadata) -> CatalogInstrument:
    return CatalogInstrument(
        instrument_id="btc-usdt-perp",
        venue="GATEIO",
        symbol="BTC_USDT",
        asset_class="PERP",
        base_ccy="BTC",
        quote_ccy="USDT",
        settle_ccy="USDT",
        tick_size=Decimal("0.1"),
        lot_size=Decimal("0.001"),
        contract_multiplier=Decimal("1"),
        margin_model="ISOLATED",
        metadata_json=dict(metadata),
    )


def test_catalog_mapping_reports_missing_without_fabrication():
    """目录缺 calendar_id/valid_from 时如实报缺失，不用 created_at 冒充 valid_from。"""
    mapping = map_catalog_instrument(_catalog_row())
    assert isinstance(mapping, CatalogMapping)
    assert mapping.instrument is None
    assert "calendar_id" in mapping.missing_fields
    assert "valid_from" in mapping.missing_fields
    assert any("valid_from" in note for note in mapping.notes)


def test_catalog_mapping_completes_from_metadata():
    mapping = map_catalog_instrument(
        _catalog_row(
            trading_workspace={
                "market": "crypto",
                "product": "linear_perp",
                "calendar_id": "crypto-24x7",
                "valid_from": "2026-01-01T00:00:00+00:00",
                "shortable": True,
            }
        )
    )
    assert mapping.missing_fields == ()
    instrument = mapping.instrument
    assert instrument is not None
    assert instrument.instrument_id == "btc-usdt-perp"
    assert instrument.market.value == "crypto"
    assert instrument.product == "linear_perp"
    assert instrument.calendar_id == "crypto-24x7"
    assert instrument.multiplier == Decimal("1")
    assert instrument.valid_from == datetime(2026, 1, 1, tzinfo=UTC)
    assert instrument.shortable is True


def test_catalog_mapping_rejects_non_catalog_rows():
    with pytest.raises(TypeError):
        map_catalog_instrument({"instrument_id": "btc-usdt-perp"})


def test_catalog_mapping_ambiguous_asset_class_not_guessed():
    """asset_class=SPOT 可能是黄金现货或加密现货：不猜 market，如实报缺失。"""
    row = CatalogInstrument(
        instrument_id="xau-otc",
        venue="OTC",
        symbol="XAU",
        asset_class="SPOT",
        base_ccy="XAU",
        quote_ccy="USD",
        settle_ccy="USD",
        tick_size=Decimal("0.01"),
        lot_size=Decimal("0.001"),
        contract_multiplier=Decimal("1"),
        metadata_json={},
    )
    mapping = map_catalog_instrument(row)
    assert mapping.instrument is None
    assert "market" in mapping.missing_fields
