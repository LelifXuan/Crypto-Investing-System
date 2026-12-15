from datetime import datetime, timezone

import pytest
from test_research_price import candle, history

from app.schemas.research_price import ResearchPriceSnapshot
from app.services.research_chart import build_research_chart
from app.services.research_price import FORMULA_VERSION, analyze_history


def snapshot(source, *, formula_version=FORMULA_VERSION):
    return ResearchPriceSnapshot(
        snapshot_id="research-price:" + "a" * 64,
        published_at=datetime.now(timezone.utc),
        history_document="b" * 64,
        analysis=analyze_history(source, formula_version=formula_version),
    )


def test_chart_uses_last_continuous_segment_and_never_draws_immature_or_forming_values():
    source = history(
        [candle(i) for i in range(100)]
        + [candle(i) for i in range(110, 250)]
        + [candle(250, closed=False)]
    )
    published = snapshot(source)
    chart = build_research_chart(published, source, 1000)
    assert len(chart.points) == 140
    assert chart.points[0].candle.ts_open == candle(110).ts_open
    assert chart.points[0].ema["6"] is None
    assert chart.points[-1].ema["144"] is None
    assert chart.points[-1].ema["52"] == published.analysis.ema["52"].value


def test_chart_rejects_mismatched_inputs_instead_of_showing_different_curves():
    source = history([candle(i) for i in range(200)])
    published = snapshot(source)
    changed = history([candle(i) for i in range(199)] + [candle(199, price="500")])
    with pytest.raises(ValueError, match="indicator_mismatch"):
        build_research_chart(published, changed, 120)
    with pytest.raises(ValueError, match="input_mismatch"):
        build_research_chart(published, history(source.candles[:-1]), 120)
    # High/volume corrections can change structure/Fibonacci without changing EMA.
    rows = list(source.candles)
    rows[50] = rows[50].model_copy(update={"high": rows[50].high + 1})
    with pytest.raises(ValueError, match="input_mismatch"):
        build_research_chart(published, history(rows), 120)
