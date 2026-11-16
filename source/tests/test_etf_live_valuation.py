"""Intraday quotes are temporary marks; cached bars are finalized after close."""

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from app.api.v1.endpoints import ashare_etf
from app.integrations.cn_etf_history import EtfHistoryFetchResult, EtfKlinePoint
from app.schemas.etf_simulation import EtfSimulationParams, EtfSimulationRequest
from app.services import ashare_etf_history
from app.services.ashare_etf_equity import PositionRequest, build_equity_curve
from app.services.ashare_etf_history import EtfHistoryService, EtfHistorySnapshot
from app.services.ashare_etf_live_valuation import validated_live_valuation
from app.services.ashare_etf_simulation import (
    ALL_HALO_CODES,
    CASHFLOW_CODE,
    NavSeries,
    run_simulation,
)

DAY = date(2026, 11, 4)
NOW = datetime(2026, 11, 4, 6, tzinfo=UTC)  # 14:00 China
CODES = (*ALL_HALO_CODES, CASHFLOW_CODE)


def point(day, close, observed=None):
    price = Decimal(close)
    return EtfKlinePoint(
        trade_date=day,
        open=price,
        close=price,
        high=price,
        low=price,
        volume=Decimal("1000"),
        amount=price * 1000,
        amplitude_pct=Decimal("0"),
        source="sina_kline",
        price_adjustment="unadjusted",
        observed_at=observed,
    )


def snapshot(code, points, updated):
    return EtfHistorySnapshot(
        code=code,
        market="SZ" if code.startswith("1") else "SH",
        secid="x." + code,
        name=code,
        source="sina_kline",
        coverage_start=points[0].trade_date,
        coverage_end=points[-1].trade_date,
        last_updated=updated,
        points=points,
        checked_from_date=date(2026, 10, 1),
    )


def quotes(price="1.200", observed="2026-11-04T05:59:00+00:00"):
    return {
        "source_status": "ok",
        "cache_status": "live",
        "groups": [
            {
                "items": [
                    {
                        "code": code,
                        "last_price": price,
                        "status": "ok",
                        "source": "eastmoney_direct",
                        "quote_time": observed,
                    }
                    for code in CODES
                ]
            }
        ],
    }


def nav():
    return {
        code: NavSeries(
            code=code,
            market="SZ" if code.startswith("1") else "SH",
            points=[
                (date(2026, 11, 2), Decimal("1")),
                (date(2026, 11, 3), Decimal("1")),
            ],
        )
        for code in CODES
    }


def test_quotes_must_be_complete_fresh_and_from_the_current_session():
    basket = validated_live_valuation(quotes(), set(CODES), NOW)
    assert basket is not None and basket.prices["561560"] == Decimal("1.200")
    incomplete = quotes()
    incomplete["groups"][0]["items"].pop()
    assert validated_live_valuation(incomplete, set(CODES), NOW) is None
    stale = quotes(observed="2026-11-04T05:45:00+00:00")
    assert validated_live_valuation(stale, set(CODES), NOW) is None
    future = quotes(observed="2026-11-04T06:01:00+00:00")
    assert validated_live_valuation(future, set(CODES), NOW) is None
    fallback = quotes()
    fallback["cache_status"] = "history_fallback"
    assert validated_live_valuation(fallback, set(CODES), NOW) is None
    # Last morning quote remains valid throughout the lunch break.
    lunch = datetime(2026, 11, 4, 4, 30, tzinfo=UTC)
    assert validated_live_valuation(quotes(observed="2026-11-04T03:29:00+00:00"), set(CODES), lunch)
    assert (
        validated_live_valuation(quotes(), set(CODES), datetime(2026, 11, 4, 8, tzinfo=UTC)) is None
    )


def test_live_mark_changes_equity_without_funding_or_trading():
    basket = validated_live_valuation(quotes(), set(CODES), NOW)
    args = dict(
        nav_by_code=nav(),
        from_month=date(2026, 11, 1),
        to_date=DAY,
        now=NOW,
        params=EtfSimulationParams(
            initial_capital=Decimal("10000"), period_amount=Decimal("700"), frequency="week"
        ),
    )
    closed = run_simulation(**args)
    live = run_simulation(**args, live_valuation=basket)
    assert closed["series"][-1]["date"] == "2026-11-03"
    assert live["series"][-1]["date"] == "2026-11-04"
    assert live["events"] == closed["events"]
    assert live["summary"]["final_cost_value"] == closed["summary"]["final_cost_value"]
    assert Decimal(live["summary"]["final_total_value"]) > Decimal(
        closed["summary"]["final_total_value"]
    )
    assert live["meta"]["valuation_kind"] == "intraday_quote"
    assert live["weekly_series"][-1]["date"] == "2026-11-04"


@pytest.mark.asyncio
async def test_intraday_quote_does_not_write_daily_history_and_close_revises_once(
    tmp_path, monkeypatch
):
    root = tmp_path / "history"
    root.mkdir()
    monkeypatch.setattr(ashare_etf_history, "cache_dir", lambda: root)
    clock = [NOW]
    monkeypatch.setattr(ashare_etf_history, "utc_now", lambda: clock[0])
    prior = point(date(2026, 11, 3), "1.000", "2026-11-03T08:00:00+00:00")
    provisional = point(DAY, "1.100", "2026-11-04T05:00:00+00:00")
    original = snapshot("561560", [prior, provisional], NOW)

    class Provider:
        provider_id = "sina_kline"

        async def fetch_history(self, code, *, beg, end):
            return EtfHistoryFetchResult(
                code=code,
                market="SH",
                secid="x." + code,
                name=code,
                total_bars=2,
                points=[prior, point(DAY, "1.300")],
                fetched_at=datetime(2026, 11, 4, 7, 20, tzinfo=UTC),
                price_adjustment="unadjusted",
            )

    service = EtfHistoryService(client=Provider())
    seed = EtfHistoryFetchResult(
        code="561560",
        market="SH",
        secid="x.561560",
        name="x",
        total_bars=2,
        points=[prior, provisional],
        fetched_at=NOW,
    )
    service._write_cache("561560", original, seed)
    cache = root / "561560.json"
    saved = cache.read_bytes()
    during = await service.get_snapshot(
        "561560", from_date=date(2026, 11, 1), to_date=DAY, fetch=False
    )
    assert [p.trade_date for p in during.points] == [date(2026, 11, 3)]
    assert cache.read_bytes() == saved
    clock[0] = datetime(2026, 11, 4, 7, 30, tzinfo=UTC)
    assert service.needs_refresh(during, date(2026, 11, 1), DAY)
    final = await service.get_snapshot("561560", from_date=date(2026, 11, 1), to_date=DAY)
    assert final.points[-1].close == Decimal("1.300")
    assert final.previous_history_archive_sha256
    archive = (
        root
        / "source"
        / "history_archive"
        / "561560"
        / (final.previous_history_archive_sha256 + ".json")
    )
    assert archive.read_bytes() == saved


@pytest.mark.asyncio
async def test_unchanged_close_confirms_previous_intraday_observation_without_archive(
    tmp_path, monkeypatch
):
    root = tmp_path / "history"
    root.mkdir()
    monkeypatch.setattr(ashare_etf_history, "cache_dir", lambda: root)
    monkeypatch.setattr(
        ashare_etf_history, "utc_now", lambda: datetime(2026, 11, 4, 7, 30, tzinfo=UTC)
    )
    prior = point(date(2026, 11, 3), "1.000", "2026-11-03T08:00:00+00:00")
    provisional = point(DAY, "1.100", "2026-11-04T05:00:00+00:00")

    class Provider:
        provider_id = "sina_kline"

        async def fetch_history(self, code, *, beg, end):
            return EtfHistoryFetchResult(
                code=code,
                market="SH",
                secid="x." + code,
                name=code,
                total_bars=2,
                points=[prior, replace(provisional, observed_at=None)],
                fetched_at=datetime(2026, 11, 4, 7, 20, tzinfo=UTC),
                price_adjustment="unadjusted",
            )

    service = EtfHistoryService(client=Provider())
    original = snapshot("561560", [prior, provisional], NOW)
    seed = EtfHistoryFetchResult(
        code="561560",
        market="SH",
        secid="x.561560",
        name="x",
        total_bars=2,
        points=[prior, provisional],
        fetched_at=NOW,
    )
    service._write_cache("561560", original, seed)
    final = await service.get_snapshot("561560", from_date=date(2026, 11, 1), to_date=DAY)
    assert final.points[-1].close == Decimal("1.100")
    assert final.points[-1].observed_at == "2026-11-04T07:20:00+00:00"
    assert final.previous_history_archive_sha256 is None
    assert not service.needs_refresh(final, date(2026, 11, 1), DAY)


@pytest.mark.asyncio
async def test_cold_fetch_does_not_persist_today_before_close(tmp_path, monkeypatch):
    root = tmp_path / "history"
    root.mkdir()
    monkeypatch.setattr(ashare_etf_history, "cache_dir", lambda: root)
    monkeypatch.setattr(ashare_etf_history, "utc_now", lambda: NOW)

    class Provider:
        provider_id = "sina_kline"

        async def fetch_history(self, code, *, beg, end):
            return EtfHistoryFetchResult(
                code=code,
                market="SH",
                secid="x." + code,
                name=code,
                total_bars=2,
                points=[point(date(2026, 11, 3), "1.000"), point(DAY, "1.100")],
                fetched_at=NOW,
                price_adjustment="unadjusted",
            )

    result = await EtfHistoryService(client=Provider()).get_snapshot(
        "561560", from_date=date(2026, 11, 1), to_date=DAY
    )
    assert [p.trade_date for p in result.points] == [date(2026, 11, 3)]
    assert '"date": "2026-11-04"' not in (root / "561560.json").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_holdings_curve_uses_live_mark_only_for_a_complete_basket():
    previous = snapshot(
        "561560", [point(date(2026, 11, 3), "1.000")], datetime(2026, 11, 3, 8, tzinfo=UTC)
    )

    class History:
        async def get_snapshot(self, *args, **kwargs):
            return previous

    positions = [
        PositionRequest(symbol="561560.SH", code="561560", shares=100, cost_price=Decimal("1"))
    ]
    basket = validated_live_valuation(quotes(), {"561560"}, NOW)
    result = await build_equity_curve(
        history_service=History(),
        positions=positions,
        cash=Decimal("50"),
        from_date=date(2026, 11, 1),
        to_date=DAY,
        now=NOW,
        live_valuation=basket,
    )
    assert result["labels"][-1] == DAY
    assert result["summary"]["current_total_value"] == Decimal("170.000")
    assert result["meta"]["valuation_kind"] == "intraday_quote"


@pytest.mark.asyncio
async def test_simulation_memo_changes_with_quote_basket(monkeypatch):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    class History:
        async def get_snapshot(self, code, **kwargs):
            points = [point(date(2026, 11, 2), "1"), point(date(2026, 11, 3), "1")]
            return snapshot(code, points, datetime(2026, 11, 3, 8, tzinfo=UTC))

        def needs_refresh(self, *args):
            return False

    class QuoteCache:
        payload = quotes("1.100")

        def cached_quotes(self, **kwargs):
            return self.payload

    cache = QuoteCache()
    monkeypatch.setattr(ashare_etf, "datetime", FixedDateTime)
    monkeypatch.setattr(ashare_etf, "quote_service", cache)
    monkeypatch.setattr(ashare_etf, "_build_history_service", History)
    monkeypatch.setattr(ashare_etf.settings, "worker_profile", "none")
    ashare_etf._SIM_CACHE.clear()
    request = EtfSimulationRequest(
        from_month=date(2026, 11, 1),
        to_date=DAY,
        params=EtfSimulationParams(initial_capital=10000, period_amount=0),
    )
    first = await ashare_etf._simulation(request)
    cache.payload = quotes("1.300")
    second = await ashare_etf._simulation(request)
    assert first.meta.valuation_kind == second.meta.valuation_kind == "intraday_quote"
    assert second.summary.final_total_value > first.summary.final_total_value
    assert first.events == second.events
