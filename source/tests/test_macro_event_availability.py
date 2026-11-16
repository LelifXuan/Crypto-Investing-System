"""Unavailable event evidence stays diagnostic, never a fabricated neutral score."""

from datetime import UTC, datetime

import pytest

from app.schemas.market import MacroOverviewIndicatorRead
from app.services.macro.scoring_engine import DEFAULT_MACRO_SCORING_ENGINE
from app.services.macro_overview import (
    MacroIndicatorSpec,
    MacroLayerSpec,
    MacroOverviewService,
    _apply_macro_scoring_metadata,
    _is_scored_indicator,
    _normalize_status,
)


def event(state):
    return MacroOverviewIndicatorRead(
        indicator_key="fomc_event_window",
        label="FOMC事件窗口",
        tooltip="fixture",
        insight="fixture",
        value_text=state,
        signal_state=state,
        status="ok",
        is_scored=True,
    )


@pytest.mark.parametrize(
    "state", ["source_unavailable", "source_error", "unknown", "", "new_state"]
)
def test_unknown_event_is_not_neutral_fifty(state):
    item = event(state)
    result = DEFAULT_MACRO_SCORING_ENGINE.score(item)
    assert result.score is None and result.is_scored is False
    assert result.reason == "event_state_unavailable"
    _apply_macro_scoring_metadata([item])
    assert item.score is None and item.is_scored is False
    assert item.status == "source_unavailable"
    assert "可用" not in item.status_reason or "不可用" in item.status_reason
    assert "有数据" not in item.insight


@pytest.mark.parametrize("state,score", list(DEFAULT_MACRO_SCORING_ENGINE.EVENT_SCORES.items()))
def test_verified_known_event_states_keep_their_original_scores(state, score):
    item = event(state)
    assert _is_scored_indicator(item.indicator_key, "ok", state, None, state, True)
    result = DEFAULT_MACRO_SCORING_ENGINE.score(item)
    assert result.score == score and result.is_scored is True


@pytest.mark.parametrize("signal", ["neutral", "source_unavailable", None])
def test_error_text_never_becomes_ok_status(signal):
    assert _normalize_status(signal, "ok", None, "source_unavailable") == "source_unavailable"


@pytest.mark.asyncio
async def test_gap_is_logged_in_background_without_inventing_a_market_score(caplog):
    from types import SimpleNamespace

    observation = SimpleNamespace(
        indicator_key="fomc_event_window",
        observation_ts=datetime.now(UTC),
        value_num=None,
        value_text="source_unavailable",
        value_json={},
        signal_state="source_unavailable",
        source_provider="federal_reserve",
    )

    class Repository:
        async def list_latest_observations_by_key(self, **kwargs):
            return [observation]

        async def list_indicator_definitions(self, **kwargs):
            return []

        async def list_macro_events(self, **kwargs):
            return []

    service = MacroOverviewService(Repository())
    spec = MacroIndicatorSpec(
        indicator_key="fomc_event_window",
        label="FOMC事件窗口",
        tooltip="fixture",
        source_provider="federal_reserve",
        series_symbol="fomc_calendar",
        frequency="event",
        unit="",
        layer_key="event_window",
    )
    service._load_layers = lambda: (MacroLayerSpec("event_window", "事件窗口", (spec,)),)
    overview = await service.build_overview()
    assert overview.status == "unavailable" and overview.total_score is None
    assert overview.layers[0].indicators[0].status == "source_unavailable"
    assert "macro_input_gaps: fomc_event_window" in caplog.text
