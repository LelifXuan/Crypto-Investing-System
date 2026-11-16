"""A passed close with missing data must not be described as a market wait."""

from datetime import timedelta

import pytest
from test_research_macro_analysis import CPI, add_actual, add_forecast, add_prices
from test_research_macro_capture import macro_output
from test_research_publication import publisher as publisher

from app.services.research_macro_analysis import ResearchMacroAnalysisService
from app.services.research_macro_reading import context_text, macro_reading
from app.services.research_technical import trend_systems


@pytest.mark.parametrize(
    "hour,last_close,expected",
    [(13, 12, "not_yet_closed"), (17, 12, "unavailable"), (17, 16, "observed")],
)
async def test_real_closed_window_clock_is_distinct_from_archive_coverage(
    publisher, hour, last_close, expected
):
    known = CPI.replace(hour=13, minute=0)
    cutoff = CPI.replace(hour=hour, minute=0)
    await add_actual(publisher, at=known)
    await add_forecast(publisher, at=known)
    snapshot, _ = await add_prices(
        publisher,
        at=cutoff,
        close=CPI.replace(hour=last_close, minute=0),
    )
    day, _ = await add_prices(
        publisher, at=cutoff, timeframe="1d", close=CPI.replace(hour=0, minute=0)
    )
    views = [
        dict(
            series=s.analysis.series.model_dump(mode="json"),
            snapshot=s.model_dump(mode="json"),
            status="ready",
            trend_systems=trend_systems(s.analysis).model_dump(mode="json"),
        )
        for s in (snapshot, day)
    ]
    read = await ResearchMacroAnalysisService(publisher, clock=lambda: cutoff).read(
        asset="BTC",
        product="SPOT",
        as_of=cutoff,
        four_hour_snapshot_id=snapshot.snapshot_id,
        day_snapshot_id=day.snapshot_id,
    )
    state = dict(
        asset="BTC",
        product="SPOT",
        data=dict(generated_at=cutoff.isoformat(), prices=views),
        macroReleases=read.model_dump(mode="json"),
        macroReleasesError=False,
    )
    output = macro_output(state)
    projection = macro_reading(state, read)
    assert output["macroReleases"] == projection.model_dump(mode="json")
    assert output["macroTakeaway"] == context_text(state, projection)["summary"]
    actual = next(e for e in projection.events if e.release == "cpi")
    assert actual.fourHourWindow == expected
    assert ("等待CPI公告后首个4H收盘" in output["next"]) == (expected == "not_yet_closed")
    assert (actual.fourHour == "up") == (expected == "observed")
    assert projection.status == "observed" and actual.pairedMetrics == ("us_core_cpi_mom",)
    assert read.current.as_of == cutoff and snapshot.published_at == cutoff
    # Data was recorded after the announcement. The source's reported preview
    # can be compared now; it does not become earlier system knowledge.
    previous = await ResearchMacroAnalysisService(publisher, clock=lambda: cutoff).read(
        asset="BTC", product="SPOT", as_of=known - timedelta(seconds=2)
    )
    assert not any(e.actual_head.measures for e in previous.current.events if e.actual_head)
