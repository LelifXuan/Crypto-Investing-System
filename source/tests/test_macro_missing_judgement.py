from datetime import datetime, timezone

from app.services.final_decision import FinalDecisionService
from app.services.macro_overview import MacroOverviewService
from app.services.terminal_summary_engine import MacroSummaryAdapter


class EmptyRepository:
    async def list_latest_observations_by_key(self, **kwargs):
        return []

    async def list_indicator_definitions(self, **kwargs):
        return []

    async def list_macro_events(self, **kwargs):
        return []

    async def get_latest_macro_indicator_cache(self, *args, **kwargs):
        return None

    async def list_macro_indicator_cache(self, *args, **kwargs):
        return []


async def test_empty_macro_has_no_neutral_score_or_direction():
    result = await MacroOverviewService(EmptyRepository()).build_overview(
        now=datetime(2026, 10, 19, tzinfo=timezone.utc)
    )
    assert result.data_completeness["effective_count"] == 0
    assert result.status == "unavailable"
    assert result.total_score is None
    assert result.operation_bias == "unavailable"
    assert result.regime_key == "unavailable"
    assert all(layer.score is None and layer.bias == "unavailable" for layer in result.layers)
    summary = MacroSummaryAdapter().summarize(result.model_dump(mode="json")).to_dict()
    assert summary["score"] is None and summary["impact"] == "unknown"
    assert summary["confidence"] == 0
    decision = FinalDecisionService(EmptyRepository())
    assert decision._macro_bias(result.model_dump(mode="json")) == "unavailable"
    assert (
        decision._macro_bias({"status": "unavailable", "event_window_state": "pre_event"})
        == "event_wait"
    )
