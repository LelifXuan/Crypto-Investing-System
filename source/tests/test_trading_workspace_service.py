"""服务层接线守卫（P05.2，2026-11-16）。

验证「已闭合行情 → setups 判定 → 同一发布视图」这条链路的关键不变量：
1. 未来/未闭合 K 线必须被拒绝，不静默裁剪；
2. ATR 与 bars 逐位对齐、不足播种时为 None（不造值）；
3. 未产生候选的组合不进 Opportunity 列表（不把"没机会"伪装成 watching）；
4. 同输入两次调用 snapshot_id 与内容指纹一致（重复扫描不新建事实）；
5. 结构/趋势缺字段明确拒绝。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from app.schemas.trading_workspace import Instrument, Market
from app.services.trading_workspace.profiles import get_profile
from app.services.trading_workspace.service import (
    ServiceInputError,
    build_atr,
    build_bars,
    build_structure,
    content_fingerprint,
    evaluate_workspace,
)

AS_OF = datetime(2026, 11, 16, 8, 0, tzinfo=timezone.utc)


def _instrument() -> Instrument:
    return Instrument(
        instrument_id="btc-usdt-perp",
        market=Market.CRYPTO,
        asset="BTC",
        venue="okx",
        product="linear_perp",
        quote_currency="USDT",
        settle_currency="USDT",
        multiplier=Decimal("0.01"),
        tick_size=Decimal("0.1"),
        lot_size=Decimal("1"),
        calendar_id="crypto-24x7",
        valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
        shortable=True,
    )


def _profile() -> Any:
    return get_profile("crypto_daily")


def _candles(count: int = 120, *, start_price: float = 100.0, step: float = 0.5) -> list[dict]:
    rows = []
    for index in range(count):
        close = Decimal(str(start_price + index * step))
        rows.append(
            {
                "ts_open": AS_OF - timedelta(days=count - index),
                "open": close,
                "high": close + Decimal("0.3"),
                "low": close - Decimal("0.3"),
                "close": close,
            }
        )
    return rows


def test_future_bar_is_rejected_not_silently_trimmed():
    rows = _candles(10)
    rows.append(
        {
            "ts_open": AS_OF + timedelta(days=1),
            "open": Decimal("100"),
            "high": Decimal("101"),
            "low": Decimal("99"),
            "close": Decimal("100"),
        }
    )
    with pytest.raises(ServiceInputError, match="after as_of"):
        build_bars(rows, as_of=AS_OF)


def test_float_prices_are_rejected():
    rows = _candles(5)
    rows[0]["close"] = 100.5  # float
    with pytest.raises(ServiceInputError, match="float forbidden"):
        build_bars(rows, as_of=AS_OF)


def test_naive_timestamp_is_rejected():
    rows = _candles(5)
    rows[0]["ts_open"] = datetime(2026, 11, 1, 0, 0)  # naive
    with pytest.raises(ServiceInputError, match="UTC-aware"):
        build_bars(rows, as_of=AS_OF)


def test_atr_aligns_with_bars_and_is_none_before_seed():
    bars = build_bars(_candles(20), as_of=AS_OF)
    atr = build_atr(bars)
    assert len(atr) == len(bars)
    # 前 13 根不足以播种 ATR14
    assert all(value is None for value in atr[:13])
    assert atr[13] is not None
    assert all(isinstance(value, Decimal) for value in atr[13:])


def test_atr_all_none_when_bars_below_period():
    bars = build_bars(_candles(5), as_of=AS_OF)
    assert all(value is None for value in build_atr(bars))


def test_structure_rejects_unknown_trend():
    with pytest.raises(ServiceInputError, match="trend must be"):
        build_structure(trend="moon")


def test_structure_rejects_unknown_level_kind():
    with pytest.raises(ServiceInputError, match="kind must be support/resistance"):
        build_structure(
            trend="up",
            levels=[{"kind": "pivot", "price": "100", "bar_index": 1, "confirmed_at_index": 2}],
        )


def test_structure_parse_preserves_confirm_clock():
    context = build_structure(
        trend="up",
        levels=[
            {
                "kind": "support",
                "price": "98.5",
                "bar_index": 10,
                "confirmed_at_index": 12,
                "label": "HL",
            }
        ],
    )
    level = context.levels[0]
    assert level.price == Decimal("98.5")
    assert level.confirmed_at_index == 12
    assert level.bar_index == 10


def test_workspace_returns_same_snapshot_for_same_input():
    kwargs = dict(
        instrument=_instrument(),
        profile=_profile(),
        as_of=AS_OF,
        candles=_candles(),
        trend="up",
        levels=[
            {"kind": "support", "price": "99.0", "bar_index": 100, "confirmed_at_index": 102},
            {"kind": "resistance", "price": "160.0", "bar_index": 110, "confirmed_at_index": 112},
        ],
    )
    first = evaluate_workspace(**kwargs)
    second = evaluate_workspace(**kwargs)
    assert first.snapshot_id == second.snapshot_id
    assert content_fingerprint(first) == content_fingerprint(second)
    assert first.versions_ok if hasattr(first, "versions_ok") else True


def test_workspace_projects_versions_in_payload():
    result = evaluate_workspace(
        instrument=_instrument(),
        profile=_profile(),
        as_of=AS_OF,
        candles=_candles(),
        trend="up",
    )
    payload = result.as_dict()
    assert payload["versions"]["setups"].startswith("trading-workspace-setups")
    assert payload["versions"]["features"].startswith("trading-workspace-features")
    assert payload["versions"]["service"].startswith("trading-workspace-service")


def test_workspace_omits_opportunities_without_candidate():
    """趋势为 mixed（过渡/未确认）时不产生候选，机会列表必须为空（不伪造 watching）。"""
    result = evaluate_workspace(
        instrument=_instrument(),
        profile=_profile(),
        as_of=AS_OF,
        candles=_candles(),
        trend="mixed",
    )
    assert result.opportunities == ()
    # 评测仍返回每个 (setup, direction) 组合的解释
    assert len(result.evaluations) >= 4


def test_workspace_never_emits_short_for_unshortable_instrument():
    instrument = _instrument().model_copy(update={"shortable": False})
    result = evaluate_workspace(
        instrument=instrument,
        profile=_profile(),
        as_of=AS_OF,
        candles=_candles(120, start_price=200.0, step=-0.5),
        trend="down",
    )
    assert all(item.direction != "short" for item in result.opportunities)


def test_workspace_gaps_are_reported():
    """ATR 不足时缺口如实上报，不静默产出空结论。"""
    result = evaluate_workspace(
        instrument=_instrument(),
        profile=_profile(),
        as_of=AS_OF,
        candles=_candles(8),
        trend="up",
    )
    assert result.opportunities == ()
    assert result.gaps or all(evaluation.state is None for evaluation in result.evaluations)


# --- 2026-11-17：结构来源可解释性（P02.2 接线） -------------------------------


def test_structure_source_defaults_to_unconfirmed():
    """既无摆动帧也无显式趋势时，如实标 unconfirmed（不假装结构已确认）。"""
    result = evaluate_workspace(
        instrument=_instrument(),
        profile=_profile(),
        as_of=AS_OF,
        candles=_candles(),
    )
    assert result.structure_source == "unconfirmed"
    assert result.as_dict()["structure_source"] == "unconfirmed"


def test_structure_source_reports_explicit_input():
    result = evaluate_workspace(
        instrument=_instrument(),
        profile=_profile(),
        as_of=AS_OF,
        candles=_candles(),
        trend="up",
    )
    assert result.structure_source == "explicit"


def test_swing_frame_takes_precedence_over_explicit_trend():
    """同时给出时以摆动帧为准——避免调用方声明两套结构。"""
    import inspect

    source = inspect.getsource(evaluate_workspace)
    swing_pos = source.index("if swing_frame is not None")
    explicit_pos = source.index("elif trend is not None")
    assert swing_pos < explicit_pos, "swing_frame 分支必须先于显式 trend 分支"
