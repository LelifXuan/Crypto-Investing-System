"""Real background jobs, exact history and immutable source boundaries."""

import asyncio
import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.api.v1.endpoints import ashare_etf
from app.core.config import settings
from app.integrations.cn_etf_history import EtfHistoryFetchResult, EtfKlinePoint
from app.schemas.etf_simulation import EtfSimulationRequest
from app.services import ashare_etf_history as history
from app.services.ashare_etf_history import EtfHistoryService
from app.services.etf_history_refresh import EtfHistoryAutoRefresh
from app.services.refresh_jobs import RefreshJobService


def point(day, price="1.234567890123456789"):
    price = Decimal(price)
    return EtfKlinePoint(day, price, price, price, price, Decimal("100"), None, None)


class Provider:
    provider_id = "eastmoney_kline"
    last_success_source = "eastmoney_kline"

    def __init__(self, *, started=None, release=None):
        self.started = started
        self.release = release
        self.calls = []

    async def fetch_history(self, code, *, beg, end):
        self.calls.append(code)
        if self.started:
            self.started.set()
        if self.release:
            await self.release.wait()
        dates = [beg + timedelta(days=i) for i in range((end - beg).days + 1)]
        return EtfHistoryFetchResult(
            code=code,
            market="SH" if code.startswith("5") else "SZ",
            secid="test:" + code,
            name=code,
            total_bars=len(dates),
            points=[point(day) for day in dates],
            fetched_at=datetime.now(UTC),
            price_adjustment="unadjusted",
        )


@pytest.fixture
def isolated_history(tmp_path, monkeypatch):
    def directory():
        path = tmp_path / "fund_history"
        path.mkdir(exist_ok=True)
        return path

    monkeypatch.setattr(history, "cache_dir", directory)
    ashare_etf._SIM_CACHE.clear()
    yield directory()
    ashare_etf._SIM_CACHE.clear()


@pytest.mark.asyncio
async def test_cold_simulation_tracks_one_job_and_rereads_new_exact_history(
    isolated_history, monkeypatch
):
    started, release = asyncio.Event(), asyncio.Event()
    provider = Provider(started=started, release=release)
    jobs = RefreshJobService()
    refresh = EtfHistoryAutoRefresh(jobs)
    monkeypatch.setattr(ashare_etf, "etf_history_auto_refresh", refresh)
    monkeypatch.setattr(
        ashare_etf, "_build_history_service", lambda: EtfHistoryService(client=provider)
    )
    monkeypatch.setattr(settings, "worker_profile", "desktop_light")
    request = EtfSimulationRequest(from_month=date(2026, 1, 1), to_date=date(2026, 3, 31))
    try:
        first = await ashare_etf._simulation(request)
        assert first.meta.history_snapshot_id.startswith("missing:")
        assert first.meta.history_refresh_job is not None
        await asyncio.wait_for(started.wait(), timeout=5)
        again = await ashare_etf._simulation(request)
        assert again.meta.history_refresh_job.job_id == first.meta.history_refresh_job.job_id
        assert again.meta.history_refresh_job.status in {"queued", "running"}
        release.set()
        finished = await jobs.wait(first.meta.history_refresh_job.job_id, timeout_seconds=30)
        assert finished.status == "success"
        assert finished.result_snapshot_id.startswith("etf-history:")
        after = await ashare_etf._simulation(request)
        assert after.meta.history_snapshot_id == finished.result_snapshot_id
        assert after.meta.history_snapshot_id != first.meta.history_snapshot_id
        assert after.meta.source_status == "ok"
        assert after.meta.calculation_version == "etf-simulation-decimal-input-v6"
        assert len(after.meta.history_sources) == 7
        source = after.meta.history_sources["561560"]
        assert source.observed_sources == ["eastmoney_kline"]
        assert source.price_adjustments == ["unadjusted"] and source.unattributed_bars == 0
        raw = json.loads((isolated_history / "561560.json").read_text(encoding="utf8"))
        assert raw["points"][0]["close"] == "1.234567890123456789"
        assert raw["points"][0]["source"] == "eastmoney_kline"
        assert len(provider.calls) == 7
    finally:
        release.set()
        await jobs.shutdown()


@pytest.mark.asyncio
async def test_worker_disabled_never_acquires_history(isolated_history, monkeypatch):
    provider = Provider()
    monkeypatch.setattr(
        ashare_etf, "_build_history_service", lambda: EtfHistoryService(client=provider)
    )
    monkeypatch.setattr(settings, "worker_profile", "none")
    response = await ashare_etf._simulation(
        EtfSimulationRequest(from_month=date(2026, 1, 1), to_date=date(2026, 3, 31))
    )
    assert response.meta.history_refresh_job is None
    assert response.meta.data_source == "unknown" and response.meta.fetched_at is None
    assert provider.calls == [] and not list(isolated_history.glob("*.json"))


@pytest.mark.asyncio
async def test_simulation_memo_expires_on_china_date_boundary(isolated_history, monkeypatch):
    class Clock(datetime):
        current = datetime(2026, 11, 8, 15, 59, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    calls = []
    original = ashare_etf.run_simulation

    def counted(**kwargs):
        calls.append(kwargs["now"])
        return original(**kwargs)

    monkeypatch.setattr(ashare_etf, "datetime", Clock)
    monkeypatch.setattr(ashare_etf, "run_simulation", counted)
    monkeypatch.setattr(
        ashare_etf, "_build_history_service", lambda: EtfHistoryService(client=Provider())
    )
    monkeypatch.setattr(settings, "worker_profile", "none")
    request = EtfSimulationRequest(from_month=date(2026, 10, 1), to_date=date(2026, 11, 8))
    await ashare_etf._simulation(request)
    await ashare_etf._simulation(request)
    assert len(calls) == 1
    Clock.current = datetime(2026, 11, 8, 16, 0, tzinfo=UTC)
    await ashare_etf._simulation(request)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_missing_cashflow_history_is_reported_without_erasing_halo_data(
    isolated_history, monkeypatch
):
    provider = Provider()
    service = EtfHistoryService(client=provider)
    monkeypatch.setattr(ashare_etf, "_build_history_service", lambda: service)
    monkeypatch.setattr(settings, "worker_profile", "none")
    for code in ashare_etf.ALL_HALO_CODES:
        await service.get_snapshot(code, from_date=date(2026, 1, 1), to_date=date(2026, 1, 3))
    response = await ashare_etf._simulation(
        EtfSimulationRequest(from_month=date(2026, 1, 1), to_date=date(2026, 1, 3))
    )
    assert response.meta.source_status == "partial"
    assert response.meta.symbols_missing == ["159201"]
    assert len(response.meta.symbols_with_data) == 6
    assert "cashflow_etf_history_missing:159201" in response.warnings
    # Both comparison curves start only when all seven ETFs have history.
    assert response.series == []
    assert all((isolated_history / f"{code}.json").is_file() for code in ashare_etf.ALL_HALO_CODES)


@pytest.mark.asyncio
async def test_legacy_json_numeric_text_is_read_without_new_float_rounding(isolated_history):
    (isolated_history / "561560.json").write_text(
        '{"code":"561560","market":"SH","secid":"1.561560",'
        '"source":"unknown","coverage_start":"2026-01-01",'
        '"coverage_end":"2026-01-01","last_updated":"2026-01-02T00:00:00+00:00",'
        '"points":[{"date":"2026-01-01","close":1.234567890123456789}]}',
        encoding="utf8",
    )
    snapshot = await EtfHistoryService(client=Provider()).get_snapshot(
        "561560", from_date=date(2026, 1, 1), to_date=date(2026, 1, 1), fetch=False
    )
    assert snapshot.points[0].close == Decimal("1.234567890123456789")


@pytest.mark.asyncio
async def test_mixed_price_bases_do_not_create_a_simulated_portfolio(isolated_history, monkeypatch):
    service = EtfHistoryService(client=Provider())
    monkeypatch.setattr(ashare_etf, "_build_history_service", lambda: service)
    monkeypatch.setattr(settings, "worker_profile", "none")
    for code in [*ashare_etf.ALL_HALO_CODES, ashare_etf.CASHFLOW_CODE]:
        await service.get_snapshot(code, from_date=date(2026, 1, 1), to_date=date(2026, 1, 3))
    path = isolated_history / "561560.json"
    saved = json.loads(path.read_text(encoding="utf8"))
    for bar in saved["points"]:
        bar["price_adjustment"] = "forward_adjusted"
    path.write_text(json.dumps(saved), encoding="utf8")
    response = await ashare_etf._simulation(
        EtfSimulationRequest(from_month=date(2026, 1, 1), to_date=date(2026, 1, 3))
    )
    assert response.meta.price_basis == "mixed" and response.meta.source_status == "unavailable"
    assert response.series == [] and "etf_history_mixed_price_basis" in response.warnings
    assert response.meta.history_sources["561560"].price_adjustments == ["forward_adjusted"]


@pytest.mark.asyncio
async def test_wider_request_shares_active_job_then_gets_its_own_followup(
    isolated_history, monkeypatch
):
    started, release = asyncio.Event(), asyncio.Event()
    provider = Provider(started=started, release=release)
    jobs = RefreshJobService()
    monkeypatch.setattr(ashare_etf, "etf_history_auto_refresh", EtfHistoryAutoRefresh(jobs))
    monkeypatch.setattr(
        ashare_etf, "_build_history_service", lambda: EtfHistoryService(client=provider)
    )
    monkeypatch.setattr(settings, "worker_profile", "desktop_light")
    narrow = EtfSimulationRequest(from_month=date(2026, 2, 1), to_date=date(2026, 3, 31))
    wide = EtfSimulationRequest(from_month=date(2026, 1, 1), to_date=date(2026, 3, 31))
    try:
        first = await ashare_etf._simulation(narrow)
        await asyncio.wait_for(started.wait(), timeout=5)
        joined = await ashare_etf._simulation(wide)
        assert joined.meta.history_refresh_job.job_id == first.meta.history_refresh_job.job_id
        release.set()
        assert (
            await jobs.wait(first.meta.history_refresh_job.job_id, timeout_seconds=30)
        ).status == "success"
        followup = await ashare_etf._simulation(wide)
        assert followup.meta.history_refresh_job.job_id != first.meta.history_refresh_job.job_id
        assert (
            await jobs.wait(followup.meta.history_refresh_job.job_id, timeout_seconds=30)
        ).status == "success"
        updated = await ashare_etf._simulation(wide)
        assert updated.meta.history_sources["561560"].checked_from_date == date(2026, 1, 1)
        assert updated.meta.history_refresh_job is None
    finally:
        release.set()
        await jobs.shutdown()


@pytest.mark.asyncio
async def test_mismatched_source_replaces_whole_series_and_archives_previous_input(
    isolated_history,
):
    path = isolated_history / "561560.json"
    old = {
        "code": "561560",
        "market": "SH",
        "secid": "1.561560",
        "name": "ETF",
        "source": "eastmoney_kline",
        "coverage_start": "2026-01-01",
        "coverage_end": "2026-01-01",
        "last_updated": "2026-01-01T00:00:00+00:00",
        "points": [point(date(2026, 1, 1)).to_dict()],
    }
    path.write_text(json.dumps(old), encoding="utf8")
    original = path.read_bytes()
    provider = Provider()
    provider.last_success_source = "sina_kline"
    service = EtfHistoryService(client=provider)
    updated = await service.get_snapshot(
        "561560", from_date=date(2026, 1, 1), to_date=date(2026, 1, 2), strict_fetch=True
    )
    digest = hashlib.sha256(original).hexdigest()
    archive = isolated_history / "source" / "history_archive" / "561560" / f"{digest}.json"
    assert archive.read_bytes() == original
    assert updated.previous_history_archive_sha256 == digest
    assert {p.source for p in updated.points} == {"sina_kline"}
    assert {p.price_adjustment for p in updated.points} == {"unadjusted"}


@pytest.mark.asyncio
async def test_incomplete_replacement_preserves_original_history(isolated_history):
    service = EtfHistoryService(client=Provider())
    await service.get_snapshot("561560", from_date=date(2026, 1, 1), to_date=date(2026, 1, 2))
    path = isolated_history / "561560.json"
    original = path.read_bytes()

    class IncompleteProvider(Provider):
        async def fetch_history(self, code, *, beg, end):
            result = await super().fetch_history(code, beg=beg, end=end)
            result.points = result.points[1:]
            return result

    provider = IncompleteProvider()
    provider.last_success_source = "sina_kline"
    replacement = EtfHistoryService(client=provider)
    with pytest.raises(ValueError, match="etf_history_replacement_incomplete"):
        await replacement.get_snapshot(
            "561560", from_date=date(2026, 1, 1), to_date=date(2026, 1, 3), strict_fetch=True
        )
    assert path.read_bytes() == original
    fallback = await replacement.get_snapshot(
        "561560", from_date=date(2026, 1, 1), to_date=date(2026, 1, 3)
    )
    assert len(fallback.points) == 2 and path.read_bytes() == original


@pytest.mark.asyncio
async def test_price_revision_replaces_full_series(isolated_history):
    service = EtfHistoryService(client=Provider())
    await service.get_snapshot("561560", from_date=date(2026, 1, 1), to_date=date(2026, 1, 2))
    path = isolated_history / "561560.json"
    original = path.read_bytes()

    class RevisedProvider(Provider):
        async def fetch_history(self, code, *, beg, end):
            result = await super().fetch_history(code, beg=beg, end=end)
            result.points[0] = point(beg, "0.9")
            return result

    updated = await EtfHistoryService(client=RevisedProvider()).get_snapshot(
        "561560", from_date=date(2026, 1, 1), to_date=date(2026, 1, 3), strict_fetch=True
    )
    digest = hashlib.sha256(original).hexdigest()
    assert updated.points[0].close == Decimal("0.9")
    assert updated.previous_history_archive_sha256 == digest
    assert (
        isolated_history / "source" / "history_archive" / "561560" / f"{digest}.json"
    ).read_bytes() == original
    assert {p.price_adjustment for p in updated.points} == {"unadjusted"}


@pytest.mark.asyncio
async def test_old_forward_adjusted_history_is_replaced_only_by_complete_raw_series(
    isolated_history,
):
    path = isolated_history / "561560.json"
    old_point = point(date(2026, 1, 1))
    old_point.source = "eastmoney_kline"
    old_point.price_adjustment = "forward_adjusted"
    path.write_text(
        json.dumps(
            {
                "code": "561560",
                "market": "SH",
                "secid": "1.561560",
                "name": "ETF",
                "source": "eastmoney_kline",
                "coverage_start": "2026-01-01",
                "coverage_end": "2026-01-01",
                "last_updated": "2026-01-01T00:00:00+00:00",
                "checked_from_date": "2026-01-01",
                "points": [old_point.to_dict()],
            }
        ),
        encoding="utf8",
    )
    original = path.read_bytes()
    updated = await EtfHistoryService(client=Provider()).get_snapshot(
        "561560", from_date=date(2026, 1, 1), to_date=date(2026, 1, 1), strict_fetch=True
    )
    assert updated.points[0].price_adjustment == "unadjusted"
    digest = hashlib.sha256(original).hexdigest()
    assert updated.previous_history_archive_sha256 == digest
    assert (
        isolated_history / "source" / "history_archive" / "561560" / f"{digest}.json"
    ).read_bytes() == original


@pytest.mark.asyncio
async def test_same_symbol_refreshes_are_deduplicated(isolated_history):
    started, release = asyncio.Event(), asyncio.Event()
    provider = Provider(started=started, release=release)
    first = EtfHistoryService(client=provider)
    second = EtfHistoryService(client=provider)
    kwargs = {"from_date": date(2026, 1, 1), "to_date": date(2026, 1, 2)}
    a = asyncio.create_task(first.get_snapshot("561560", **kwargs))
    await asyncio.wait_for(started.wait(), timeout=5)
    b = asyncio.create_task(second.get_snapshot("561560", **kwargs))
    release.set()
    one, two = await asyncio.gather(a, b)
    assert len(provider.calls) == 1
    assert one.nav_by_date == two.nav_by_date


@pytest.mark.asyncio
async def test_history_changed_during_network_fetch_is_preserved(isolated_history):
    service = EtfHistoryService(client=Provider())
    await service.get_snapshot("561560", from_date=date(2026, 1, 1), to_date=date(2026, 1, 2))
    path = isolated_history / "561560.json"
    started, release = asyncio.Event(), asyncio.Event()
    next_service = EtfHistoryService(client=Provider(started=started, release=release))
    task = asyncio.create_task(
        next_service.get_snapshot(
            "561560", from_date=date(2026, 1, 1), to_date=date(2026, 1, 3), strict_fetch=True
        )
    )
    await asyncio.wait_for(started.wait(), timeout=5)
    external = json.loads(path.read_text(encoding="utf8"))
    external["name"] = "concurrent change"
    path.write_text(json.dumps(external), encoding="utf8")
    expected = path.read_bytes()
    release.set()
    with pytest.raises(ValueError, match="etf_history_changed_during_refresh"):
        await task
    assert path.read_bytes() == expected


@pytest.mark.asyncio
async def test_prelisting_window_is_not_fetched_repeatedly(isolated_history):
    class ListedProvider(Provider):
        async def fetch_history(self, code, *, beg, end):
            result = await super().fetch_history(code, beg=beg, end=end)
            result.points = [p for p in result.points if p.trade_date >= date(2026, 1, 2)]
            return result

    provider = ListedProvider()
    service = EtfHistoryService(client=provider)
    args = {"from_date": date(2026, 1, 1), "to_date": date(2026, 1, 3)}
    first = await service.get_snapshot("561560", **args)
    second = await service.get_snapshot("561560", **args)
    assert first.coverage_start == date(2026, 1, 2)
    assert second.checked_from_date == date(2026, 1, 1)
    assert len(provider.calls) == 1


@pytest.mark.asyncio
async def test_truncated_provider_window_is_partial_and_never_claimed_as_prelisting(
    isolated_history, monkeypatch
):
    class LimitedProvider(Provider):
        last_success_source = "sina_kline"

        async def fetch_history(self, code, *, beg, end):
            result = await super().fetch_history(code, beg=beg, end=end)
            result.points = [p for p in result.points if p.trade_date >= date(2026, 1, 2)]
            result.window_start_limited = True
            return result

    provider = LimitedProvider()
    jobs = RefreshJobService()
    monkeypatch.setattr(ashare_etf, "etf_history_auto_refresh", EtfHistoryAutoRefresh(jobs))
    monkeypatch.setattr(
        ashare_etf, "_build_history_service", lambda: EtfHistoryService(client=provider)
    )
    monkeypatch.setattr(settings, "worker_profile", "desktop_light")
    request = EtfSimulationRequest(from_month=date(2026, 1, 1), to_date=date(2026, 3, 31))
    try:
        before = await ashare_etf._simulation(request)
        finished = await jobs.wait(before.meta.history_refresh_job.job_id, timeout_seconds=30)
        assert finished.status == "failed" and "source_history_truncated" in finished.error
        after = await ashare_etf._simulation(request)
        assert after.meta.source_status == "partial"
        assert after.meta.history_sources["561560"].checked_from_date == date(2026, 1, 2)
        assert after.meta.history_snapshot_id.startswith("etf-history:")
    finally:
        await jobs.shutdown()


@pytest.mark.asyncio
async def test_capped_source_with_bars_before_request_covers_the_requested_start(isolated_history):
    class LimitedProvider(Provider):
        async def fetch_history(self, code, *, beg, end):
            result = await super().fetch_history(code, beg=beg, end=end)
            result.points.insert(0, point(beg - timedelta(days=1)))
            result.window_start_limited = True
            return result

    snapshot = await EtfHistoryService(client=LimitedProvider()).get_snapshot(
        "561560", from_date=date(2026, 1, 2), to_date=date(2026, 1, 3)
    )
    assert snapshot.checked_from_date == date(2026, 1, 2)


@pytest.mark.asyncio
async def test_partial_background_failure_is_not_success(isolated_history, monkeypatch):
    class PartialProvider(Provider):
        async def fetch_history(self, code, *, beg, end):
            if code == "561560":
                self.calls.append(code)
                raise RuntimeError("upstream_unavailable")
            return await super().fetch_history(code, beg=beg, end=end)

    provider = PartialProvider()
    jobs = RefreshJobService()
    monkeypatch.setattr(ashare_etf, "etf_history_auto_refresh", EtfHistoryAutoRefresh(jobs))
    monkeypatch.setattr(
        ashare_etf, "_build_history_service", lambda: EtfHistoryService(client=provider)
    )
    monkeypatch.setattr(settings, "worker_profile", "desktop_light")
    request = EtfSimulationRequest(from_month=date(2026, 1, 1), to_date=date(2026, 3, 31))
    try:
        before = await ashare_etf._simulation(request)
        finished = await jobs.wait(before.meta.history_refresh_job.job_id, timeout_seconds=30)
        assert finished.status == "failed" and "561560:source_unavailable" in finished.error
        after = await ashare_etf._simulation(request)
        assert after.meta.source_status == "partial"
        assert after.meta.history_refresh_job.job_id == finished.job_id
        assert after.meta.history_refresh_job.status == "failed"
        assert len(list(isolated_history.glob("*.json"))) == 6 and len(provider.calls) == 7
    finally:
        await jobs.shutdown()
