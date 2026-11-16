"""Full-origin render projection, UTC/scope gates and causal histogram peak clocks."""

from datetime import timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError
from test_research_divergence import history_case
from test_research_divergence_reader import archived_case
from test_research_momentum import projection
from test_research_publication import publisher as publisher
from test_research_temporal import counts
from test_research_workbench_api import api as api

from app.schemas.research_divergence import ResearchDivergenceTrace
from app.services.research_divergence import divergence_series, divergence_trace, histogram_context


@pytest.mark.parametrize("limit", [1, 15, 60, 120, 480])
def test_tail_projection_never_restarts_momentum_seed(limit):
    snapshot, history = history_case()
    result = divergence_trace(snapshot, history, limit=limit)
    full = divergence_series([b.close for b in history.candles])
    assert len(result.points) == min(limit, len(history.candles))
    offset = len(history.candles) - len(result.points)
    for index, point in enumerate(result.points, offset):
        assert point.dif == full["macd_dif"][index]
        assert point.histogram == full["macd_histogram"][index]
        assert point.rsi == full["rsi14"][index]
    assert ResearchDivergenceTrace.model_validate_json(result.model_dump_json()) == result
    raw = result.model_dump(mode="json")
    raw["points"][-1]["open_ms"] += 1
    with pytest.raises(ValidationError, match="trace_clock_invalid"):
        ResearchDivergenceTrace.model_validate(raw)


def test_wave_peak_clock_is_frozen_before_future_taller_columns():
    _, history = projection([100] * 12)
    values = [Decimal(v) for v in [0, -4, -3, 0, 1, 0, -2, -1, -5, 0, 1, 0]]
    early = histogram_context(values, history.candles, 1, 6, 7, history.series.duration_ms)
    later = histogram_context(values, history.candles, 1, 6, 9, history.series.duration_ms)
    assert (
        early.second_wave.peak_abs == 2
        and early.second_wave.peak_open_ms == history.candles[6].ts_open
    )
    assert (
        later.second_wave.peak_abs == 5
        and later.second_wave.peak_open_ms == history.candles[8].ts_open
    )
    assert early.second_wave.complete_at_ms is None and early.area_relation == "partial_wave"


async def test_series_route_is_readonly_and_rejects_future_wrong_market_and_bad_limits(api):
    client, workbench, app = api
    snapshot, history = await archived_case(workbench.publications)
    params = dict(
        product="SPOT",
        timeframe="4h",
        snapshot_id=snapshot.snapshot_id,
        as_of=(snapshot.published_at + timedelta(seconds=1)).isoformat(),
        limit=120,
    )
    before = await counts(workbench.publications)
    url = "/api/v1/research/divergence-series/BTC"
    response = await client.get(url, params=params)
    assert response.status_code == 200, response.text
    assert ResearchDivergenceTrace.model_validate(response.json()) == divergence_trace(
        snapshot, history
    )
    for changes, status in [
        ({"product": "SWAP"}, 422),
        ({"timeframe": "1d"}, 422),
        ({"limit": 481}, 422),
        ({"as_of": snapshot.published_at.replace(tzinfo=None).isoformat()}, 422),
        ({"as_of": (snapshot.published_at - timedelta(microseconds=1)).isoformat()}, 404),
    ]:
        assert (await client.get(url, params={**params, **changes})).status_code == status
    assert await counts(workbench.publications) == before
    assert "/api/v1/research/divergence-series/{asset}" in app.openapi()["paths"]
