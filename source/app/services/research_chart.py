"""Display trajectories derived from a frozen full input, never a display slice."""

from decimal import Decimal, localcontext

from app.schemas.research import ResearchHistory
from app.schemas.research_price import ResearchChart, ResearchPriceAnalysis, ResearchPriceSnapshot
from app.services.research_price import EMA_PROFILES, analyze_history
from app.services.research_technical import technical
from app.services.research_vegas import vegas_observation


def build_research_chart(
    snapshot: ResearchPriceSnapshot, history: ResearchHistory, limit: int, fib_selection=None
):
    if not 20 <= limit <= 1000:
        raise ValueError("research_chart_limit_outside_20_1000")
    analysis = snapshot.analysis
    periods = EMA_PROFILES.get(analysis.formula_version)
    if periods is None:
        raise ValueError("research_chart_input_mismatch")
    if history.series != analysis.series:
        raise ValueError("research_chart_series_mismatch")
    bars = [
        row
        for row in history.candles
        if row.closed and analysis.first_open_ms <= row.ts_open <= analysis.last_open_ms
    ]
    if len(bars) != analysis.closed_bars:
        raise ValueError("research_chart_input_mismatch")
    points = []
    with localcontext() as ctx:
        ctx.prec = 34
        alpha = {period: Decimal(2) / (period + 1) for period in periods}
        current = {period: bars[0].close for period in periods}
        for index, row in enumerate(bars):
            if index:
                for period in periods:
                    current[period] += alpha[period] * (row.close - current[period])
            if index >= len(bars) - limit:
                points.append(
                    {
                        "candle": row,
                        "ema": {
                            str(period): current[period] if index + 1 >= period else None
                            for period in periods
                        },
                    }
                )
    # Catch archive/algorithm drift before presenting curves that disagree with
    # the immutable publication. Zero is never substituted for an immature EMA.
    for period in periods:
        if points[-1]["ema"][str(period)] != analysis.ema[str(period)].value:
            raise ValueError("research_chart_indicator_mismatch")
    # Fibonacci depends on highs/lows too: matching EMA closes alone cannot
    # validate those inputs. Verify every frozen output and the complete hash.
    if (
        ResearchPriceAnalysis.model_validate(
            analyze_history(
                history, now=analysis.calculated_at, formula_version=analysis.formula_version
            )
        )
        != analysis
    ):
        raise ValueError("research_chart_input_mismatch")
    projection = technical(analysis, bars, fib_selection)
    projection = projection.model_copy(
        update={"vegas_observation": vegas_observation(analysis, projection.systems, points)}
    )
    return ResearchChart(
        snapshot_id=snapshot.snapshot_id,
        input_hash=analysis.input_hash,
        series=history.series,
        points=points,
        technical=projection,
    )
