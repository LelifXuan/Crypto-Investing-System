"""CPI observations come from monthly NSA indices, independently of calendars."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.db import db_manager
from app.db.models.market import IndicatorDefinition, IndicatorObservation, IndicatorRun
from app.repositories.market_repository import MarketRepository
from app.services.indicator_monitoring import IndicatorMonitoringService
from app.services.macro.cpi import CONTRACT, yearly_cpi
from app.services.macro.providers.base import MacroFetchPoint
from app.services.macro.providers.bls import BlsMacroProvider
from app.services.macro_overview import MacroOverviewService

NOW = datetime(2026, 10, 29, tzinfo=UTC)


def history(current="103", base="100", month=9):
    return [
        MacroFetchPoint(datetime(2025, month, 1, tzinfo=UTC), Decimal(base)),
        MacroFetchPoint(datetime(2026, month, 1, tzinfo=UTC), Decimal(current)),
    ]


@pytest.mark.parametrize("symbol", ["CPIAUCNS", "CPILFENS"])
def test_exact_calendar_year_change_and_replay_inputs(symbol):
    result = yearly_cpi(history(), provider="fred", symbol=symbol, now=NOW)
    assert result.value == Decimal("3")
    assert result.observation_ts == datetime(2026, 9, 1, tzinfo=UTC)
    assert result.metadata["base_month"] == "2025-09-01T00:00:00+00:00"
    assert result.metadata["seasonal_adjustment"] == "NSA"
    assert result.metadata["is_release_print"] is False
    with localcontext() as context:
        context.prec = 50
        replayed = (
            Decimal(result.metadata["index"]) / Decimal(result.metadata["base_index"]) - 1
        ) * 100
        assert replayed.quantize(Decimal("1e-18")) == result.value


def test_missing_year_ago_month_cannot_use_nearby_month_or_thirteenth_row():
    rows = [MacroFetchPoint(datetime(2025, 8, 1, tzinfo=UTC), Decimal("100"))]
    rows += [MacroFetchPoint(datetime(2025, 10, 1, tzinfo=UTC), Decimal("101"))] * 13
    rows += [MacroFetchPoint(datetime(2026, 9, 1, tzinfo=UTC), Decimal("103"))]
    with pytest.raises(ValueError, match="year_ago_month_missing"):
        yearly_cpi(rows, provider="fred", symbol="CPIAUCNS", now=NOW)


@pytest.mark.parametrize("value", ["0", "-1", "NaN", "Infinity"])
def test_bad_index_is_a_source_gap(value):
    with pytest.raises(ValueError, match="invalid_index"):
        yearly_cpi(history(current=value), provider="fred", symbol="CPIAUCNS", now=NOW)


def test_reject_sa_series_conflicting_month_and_ignore_future():
    with pytest.raises(ValueError, match="nsa_series_required"):
        yearly_cpi(history(), provider="fred", symbol="CPIAUCSL", now=NOW)
    rows = history() + [MacroFetchPoint(history()[-1].observation_ts, Decimal("104"))]
    with pytest.raises(ValueError, match="conflicting_month"):
        yearly_cpi(rows, provider="fred", symbol="CPIAUCNS", now=NOW)
    future = MacroFetchPoint(datetime(2027, 1, 1, tzinfo=UTC), Decimal("200"))
    assert yearly_cpi(history() + [future], provider="fred", symbol="CPIAUCNS", now=NOW).value == 3


@pytest.mark.asyncio
async def test_bls_monthly_history_excludes_annual_average_and_uses_three_year_window(monkeypatch):
    provider = BlsMacroProvider()
    calls = []

    async def data(symbol, start, end):
        calls.append((start, end))
        return (
            {
                "Results": {
                    "series": [
                        {
                            "data": [
                                {"year": "2026", "period": "M13", "value": "999"},
                                {"year": "2026", "period": "M09", "value": "103"},
                                {"year": "2025", "period": "M09", "value": "100"},
                            ]
                        }
                    ]
                }
            },
            0,
            False,
        )

    monkeypatch.setattr(provider, "_fetch_series_json", data)
    points = await provider.fetch_history("CUUR0000SA0", lookback_points=24)
    assert len(points) == 2
    assert int(calls[0][1]) - int(calls[0][0]) == 2
    assert yearly_cpi(points, provider="bls", symbol="CUUR0000SA0", now=NOW).value == 3


@pytest.fixture
async def cpi_db(tmp_path, monkeypatch):
    class CaptureClock(datetime):
        count = 0

        @classmethod
        def now(cls, tz=None):
            cls.count += 1
            return NOW + timedelta(microseconds=cls.count)

    monkeypatch.setattr("app.services.indicator_monitoring.datetime", CaptureClock)
    monkeypatch.setattr(
        settings, "database_url", f"sqlite+aiosqlite:///{(tmp_path / 'cpi.db').as_posix()}"
    )
    await db_manager.disconnect()
    await db_manager.connect()
    await db_manager.create_schema()
    async with db_manager.session() as session:
        for key in ("us_cpi_yoy", "us_core_cpi_yoy"):
            session.add(
                IndicatorDefinition(
                    indicator_key=key,
                    display_name=key,
                    category="macro",
                    family="inflation",
                    source_provider="fred",
                    source_kind="raw_series",
                    calc_engine="raw",
                    calc_params_json={},
                    supported_assets_json=["global"],
                    supported_timeframes_json=["1mo"],
                    output_fields_json=["value"],
                    signal_states_json=[],
                    default_thresholds_json={},
                    use_cases_json=[],
                    is_enabled=True,
                )
            )
        await session.flush()
        for run in ("fixture-run", "first", "retry", "revision", "failure", "fallback", "empty"):
            session.add(
                IndicatorRun(
                    run_id=run,
                    indicator_key="us_cpi_yoy",
                    scope_type="global",
                    status="running",
                    trigger_type="test",
                    started_at=NOW,
                    rows_written=0,
                    stats_json={},
                )
            )
        await session.commit()
    try:
        yield
    finally:
        await db_manager.disconnect()


def service(repo):
    svc = IndicatorMonitoringService(repo)
    fred = SimpleNamespace(fetch_history=AsyncMock(return_value=history()))
    bls = SimpleNamespace(fetch_history=AsyncMock(return_value=history(current="104")))
    svc.macro_provider_registry = SimpleNamespace(
        resolve=lambda **kw: {"fred": fred, "bls": bls}[kw["source_provider"]]
    )
    svc.ensure_macro_calendar = AsyncMock(side_effect=AssertionError("calendar cannot supply YoY"))
    return svc, fred, bls


@pytest.mark.asyncio
async def test_calendar_mode_populates_both_independent_metrics_and_overview(cpi_db):
    async with db_manager.session() as session:
        repo = MarketRepository(session)
        svc, fred, bls = service(repo)

        async def source(symbol, **kwargs):
            return history(current="103" if symbol == "CPIAUCNS" else "102")

        fred.fetch_history.side_effect = source
        for key in ("us_cpi_yoy", "us_core_cpi_yoy"):
            rows = await svc._sync_macro_definition(
                SimpleNamespace(indicator_key=key),
                SimpleNamespace(mode="calendar_release"),
                "fixture-run",
            )
            assert len(rows) == 1 and rows[0].value_json["observation_contract"] == CONTRACT
        await session.commit()
        overview = await MacroOverviewService(repo).build_overview(now=NOW)
        items = {i.indicator_key: i for layer in overview.layers for i in layer.indicators}
        assert items["cpi_yoy"].value_num == 3
        assert items["core_cpi_yoy"].value_num == 2
        assert items["cpi_yoy"].transform_source == "CPIAUCNS_yoy_pct"
        assert items["core_cpi_yoy"].transform_source == "CPILFENS_yoy_pct"
        assert items["cpi_mom"].value_num is None
        assert await repo.list_macro_events() == []
        svc.ensure_macro_calendar.assert_not_called()
        bls.fetch_history.assert_not_called()


@pytest.mark.asyncio
async def test_revision_appends_identical_retries_preserve_original_and_failure_keeps_lkg(cpi_db):
    async with db_manager.session() as session:
        repo = MarketRepository(session)
        svc, fred, bls = service(repo)
        definition = SimpleNamespace(indicator_key="us_cpi_yoy")
        original = (await svc._sync_cpi_yearly_definition(definition, "first"))[0]
        before = (
            original.value_num,
            dict(original.value_json),
            original.run_id,
            original.inserted_at,
        )
        retry = (await svc._sync_cpi_yearly_definition(definition, "retry"))[0]
        assert retry.observation_id == original.observation_id and retry.run_id == "first"
        fred.fetch_history.return_value = history(current="104")
        revision = (await svc._sync_cpi_yearly_definition(definition, "revision"))[0]
        assert revision.observation_id != original.observation_id
        assert before == (
            original.value_num,
            original.value_json,
            original.run_id,
            original.inserted_at,
        )
        fred.fetch_history.side_effect = ValueError("year-ago month missing")
        bls.fetch_history.side_effect = OSError("source offline")
        last = await svc._sync_cpi_yearly_definition(definition, "failure")
        assert last[0].observation_id == revision.observation_id
        assert len(list((await session.scalars(select(IndicatorObservation))).all())) == 2
        with pytest.raises(ValueError, match="immutable_cpi_observation_conflict"):
            await repo.append_cpi_observation(
                SimpleNamespace(
                    dedupe_key=original.dedupe_key,
                    value_num=Decimal("999"),
                    value_json=original.value_json,
                )
            )


@pytest.mark.asyncio
async def test_fallback_and_no_history_do_not_invent_a_release_or_zero(cpi_db):
    async with db_manager.session() as session:
        repo = MarketRepository(session)
        svc, fred, bls = service(repo)
        fred.fetch_history.side_effect = OSError("primary offline")
        rows = await svc._sync_cpi_yearly_definition(
            SimpleNamespace(indicator_key="us_cpi_yoy"), "fallback"
        )
        assert rows[0].value_num == 4 and rows[0].source_provider == "bls"
        assert rows[0].value_json["source_symbol"] == "CUUR0000SA0"
        bls.fetch_history.side_effect = ValueError("insufficient history")
        assert (
            await svc._sync_cpi_yearly_definition(
                SimpleNamespace(indicator_key="us_core_cpi_yoy"), "empty"
            )
            == []
        )
        assert await repo.latest_observation("us_core_cpi_yoy") is None
        assert await repo.list_macro_events() == []


@pytest.mark.asyncio
async def test_old_reference_month_is_not_published_as_new_data(cpi_db):
    async with db_manager.session() as session:
        repo = MarketRepository(session)
        svc, fred, bls = service(repo)
        fred.fetch_history.return_value = history(month=1)
        bls.fetch_history.return_value = history(month=1)
        assert (
            await svc._sync_cpi_yearly_definition(
                SimpleNamespace(indicator_key="us_cpi_yoy"), "empty"
            )
            == []
        )
        assert await repo.latest_observation("us_cpi_yoy") is None
