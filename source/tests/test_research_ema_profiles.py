"""Parameter upgrades must not reinterpret frozen research or close/EMA12 evidence."""

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from test_research_chart import snapshot
from test_research_price import NOW, candle, history
from test_research_publication import Client
from test_research_publication import publisher as publisher
from test_research_workbench_api import api as api
from test_research_workbench_api import current_history

from app.schemas.research import ResearchSeries
from app.schemas.research_price import ResearchPriceAnalysis
from app.services.research_changes import compare_publications
from app.services.research_chart import build_research_chart
from app.services.research_price import analyze_history
from app.services.research_technical import trend_systems


def test_versioned_parameters_keep_legacy_hash_and_curves_without_changing_fibonacci():
    source = history([candle(i) for i in range(200)])
    old = ResearchPriceAnalysis.model_validate(
        analyze_history(source, now=NOW, formula_version="crypto-price-v1")
    )
    new = ResearchPriceAnalysis.model_validate(analyze_history(source, now=NOW))
    assert old.input_hash == "36b1e1563b6680ae71cbfb3d8017688d52aa45cb16b3cd13ac639786e09b556a"
    assert old.input_hash != new.input_hash
    assert set(old.ema) == {"30", "60", "120", "144", "169", "576", "676"}
    assert set(new.ema) == {"6", "12", "24", "52", "144", "169", "576", "676"}
    for period in old.ema.keys() & new.ema.keys():
        assert old.ema[period] == new.ema[period]
    base = snapshot(source)
    legacy = base.model_copy(update={"analysis": old})
    current = base.model_copy(update={"analysis": new})
    old_chart = build_research_chart(legacy, source, 20)
    small = build_research_chart(current, source, 20)
    large = build_research_chart(current, source, 120)
    assert small.points == large.points[-20:]
    assert old_chart.technical.fibonacci == small.technical.fibonacci
    assert old_chart.technical.systems.formula_version == "ema-vegas-confirmation-v1"
    assert old_chart.technical.systems.ema_periods == (30, 60, 120)
    assert small.technical.systems.vegas_reference_period == 12
    assert small.points[-1].ema["52"] == new.ema["52"].value
    result = compare_publications("upgrade", NOW, current, legacy)
    assert result.kind == "formula_change" and result.close_change is None
    # v1-to-v1 comparisons continue to use the original verifier after upgrade.
    assert compare_publications("old", NOW, legacy, legacy, source, source).kind == "unchanged"
    with pytest.raises(ValueError, match="unsupported_price_formula"):
        analyze_history(source, now=NOW, formula_version="future")


@pytest.mark.parametrize("reverse", [False, True])
def test_faster_arrangement_changes_direction_on_the_same_closed_reversal(reverse):
    prices = [*range(500, 300, -1), *(300 + 4 * i for i in range(1, 17))]
    source = history(
        [candle(i, price=str(900 - value if reverse else value)) for i, value in enumerate(prices)]
    )
    legacy = snapshot(source, formula_version="crypto-price-v2")
    current = snapshot(source)
    old, new = trend_systems(legacy.analysis), trend_systems(current.analysis)
    assert old.ema_periods == (30, 60, 90) and new.ema_periods == (6, 24, 52)
    assert new.formula_version == "ema-vegas-arrangement-v4"
    assert new.price_vs_ema6 == ("below" if reverse else "above")
    assert old.ema_direction == ("bullish_alignment" if reverse else "bearish_alignment")
    assert new.ema_direction == ("bearish_alignment" if reverse else "bullish_alignment")
    assert new.ema_direction == current.analysis.trend
    assert legacy.analysis.trend == "mixed"
    for snap in (legacy, current):
        chart = build_research_chart(snap, source, 20)
        for period in chart.technical.systems.ema_periods:
            assert chart.points[-1].ema[str(period)] == snap.analysis.ema[str(period)].value


@pytest.mark.parametrize("bearish", [False, True])
def test_vegas_uses_ema12_instead_of_close_and_equality_is_transition(bearish):
    analysis = snapshot(history([candle(i) for i in range(5000)])).analysis
    values = {6: 130, 24: 125, 52: 120, 12: 109, 144: 110, 169: 105, 576: 100, 676: 95}
    if bearish:
        values = {period: 300 - value for period, value in values.items()}
    ema = {
        str(period): analysis.ema[str(period)].model_copy(update={"value": Decimal(value)})
        for period, value in values.items()
    }
    analysis = analysis.model_copy(update={"ema": ema, "close": Decimal(160 if bearish else 140)})
    transition = trend_systems(analysis)
    assert transition.ema_direction == ("bearish_alignment" if bearish else "bullish_alignment")
    assert transition.vegas_direction == "mixed" and not transition.confirmed
    for reference, expected in [
        (110, "mixed"),
        (111, "bearish_alignment" if bearish else "bullish_alignment"),
    ]:
        ema["12"] = ema["12"].model_copy(
            update={"value": Decimal(300 - reference if bearish else reference)}
        )
        result = trend_systems(analysis.model_copy(update={"ema": ema}))
        assert result.vegas_direction == expected
        assert result.confirmed == (expected != "mixed")
    ema["12"] = ema["12"].model_copy(update={"value": None, "status": "immature"})
    missing = trend_systems(analysis.model_copy(update={"ema": ema}))
    assert missing.vegas_direction == "unavailable" and not missing.confirmed


@pytest.mark.parametrize("profile,period", [("crypto-price-v1", None), ("crypto-price-v2", 12)])
async def test_old_profile_is_lkg_with_deduped_refresh_even_with_unexpired_ttl(
    api, monkeypatch, profile, period
):
    _, service, _ = api
    series = ResearchSeries(asset="BTC", timeframe="4h")
    source = current_history(series)
    old = snapshot(source).model_copy(
        update={
            "analysis": ResearchPriceAnalysis.model_validate(
                analyze_history(source, formula_version=profile)
            )
        }
    )

    async def read(_):
        return old, {"expires_at": (old.published_at + timedelta(hours=1)).isoformat()}

    async def refresh(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(service.publications, "read", read)
    monkeypatch.setattr(service.publications, "refresh", refresh)
    a = await service.price(series)
    b = await service.price(series)
    assert a.snapshot == b.snapshot == old
    assert a.status == b.status == "stale_revalidating"
    assert a.refresh.job_id == b.refresh.job_id
    assert a.trend_systems.vegas_reference_period == period


async def test_same_candles_publish_new_formula_once_and_keep_legacy_replay(publisher, monkeypatch):
    series = ResearchSeries(asset="BTC", timeframe="4h")
    source = history([candle(i) for i in range(200)])
    client = Client(publisher, source)
    with monkeypatch.context() as legacy:
        legacy.setattr(
            "app.services.research_publication.analyze_history",
            lambda history: analyze_history(history, formula_version="crypto-price-v2"),
        )
        await publisher.refresh(series, client=client)
    old, _ = await publisher.read(series)
    await publisher.refresh(series, client=client)
    new, _ = await publisher.read(series)
    assert old.analysis.formula_version == "crypto-price-v2"
    assert new.analysis.formula_version == "crypto-price-v3"
    assert new.parent_snapshot_id == old.snapshot_id and new.snapshot_id != old.snapshot_id
    assert new.analysis.input_hash != old.analysis.input_hash
    assert new.history_document == old.history_document
    await publisher.refresh(series, client=client)
    assert (await publisher.read(series))[0] == new
    assert await publisher.snapshot(old.snapshot_id) == old
