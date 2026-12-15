"""Offline controls for archived BTC target-cutoff diagnostics."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.schemas.trading_workspace import Direction, SetupType
from app.services.trading_workspace.setups import PlanGeometry, RRScreen, StructureLevel
from scripts.compare_workspace_target_cutoffs import compare, inspect_trigger, screen

AT = datetime(2026, 11, 23, 4, tzinfo=UTC)
STEP = timedelta(hours=4)


def candidate():
    return SimpleNamespace(
        direction=Direction.LONG,
        setup=SetupType.BREAKOUT_RETEST,
        anchor=StructureLevel.of("resistance", "99", 0, 1),
        atr_bar_index=2,
        trigger_bar_index=4,
        triggered_at=AT,
        confirmation_close=Decimal("101"),
        geometry=PlanGeometry(
            entry_zone_low=Decimal("98"),
            entry_zone_high=Decimal("100"),
            protective_stop=Decimal("96"),
            rr_screen=RRScreen.UNDEFINED_NO_TARGET,
        ),
        gaps=("no_verifiable_target",),
        trigger_review=None,
    )


def test_trigger_cutoff_ignores_later_confirmation_and_keeps_nearest_even_if_rr_fails():
    ev = candidate()
    levels = [
        StructureLevel.of("resistance", "103", 3, 5),
        StructureLevel.of("resistance", "108", 3, 4),
        StructureLevel.of("resistance", "120", 2, 3),
    ]
    result = compare(ev, levels)
    assert result["anchor"]["target"] is None
    assert result["production"]["target"] is None
    assert result["trigger"]["target"] == "108"
    # Gross 8/4 is exactly 2. Fees lower reward and increase risk.
    assert result["trigger"]["screen"] == "fail"
    assert result["trigger"]["geometry_pass"] is False
    assert ev.geometry.target is None


def test_breakout_freezes_before_breakout_while_pullback_uses_anchor():
    ev = candidate()
    levels = [StructureLevel.of("resistance", "120", 0, 2)]
    with pytest.raises(ValueError, match="frozen geometry"):
        compare(ev, levels)
    ev.setup = SetupType.TREND_PULLBACK
    result = compare(ev, levels)
    assert result["production"]["cutoff"] == 1
    assert result["trigger"]["geometry_pass"]


def test_short_target_reached_at_confirmation_is_not_available():
    ev = candidate()
    ev.direction = Direction.SHORT
    ev.geometry = PlanGeometry(
        entry_zone_low=Decimal("98"), entry_zone_high=Decimal("100"), protective_stop=Decimal("102")
    )
    ev.confirmation_close = Decimal("78")
    row = screen(ev, [StructureLevel.of("support", "78", 0, 4)], 4)
    assert row["screen"] == "pass"
    assert row["reached_at_trigger"]
    assert not row["geometry_pass"]


@pytest.mark.parametrize("late", [True, False])
def test_replay_removes_future_bars_and_does_not_backdate_confirmation(late):
    ev = candidate()
    raw = [
        {
            "ts_open": AT - STEP * i,
            "created_at": AT - STEP * i,
            "closed_confirmed_at": AT - STEP * (i - 1),
        }
        for i in range(5, -1, -1)
    ]
    if late:
        raw[4]["closed_confirmed_at"] = AT + timedelta(seconds=1)
    calls = []

    def build(rows, now):
        calls.append(now)
        assert len([r for r in rows if r["ts_open"] < AT]) == 5
        if now == AT:
            assert rows[-1]["closed_confirmed_at"] is None
        else:
            assert len(rows) == 5
        return SimpleNamespace(
            workspace=SimpleNamespace(evaluations=[ev]),
            history=SimpleNamespace(candles=tuple(range(5))),
            bridge=SimpleNamespace(levels=[]),
        )

    result = inspect_trigger(ev, raw, raw, build, AT + STEP, STEP)
    assert result["retrospective"]["trigger"]["target"] is None
    if late:
        assert calls == [AT + STEP]
        assert result["unknown"] == "trigger_candle_known_later"
        assert result["trigger_close_comparison"] is None
    else:
        assert calls == [AT + STEP, AT]
        assert result["trigger_close_comparison"] == result["retrospective"]
