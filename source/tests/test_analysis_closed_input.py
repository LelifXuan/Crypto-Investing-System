"""One verified closed window for reference caches, reads and publication."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_analysis_evidence_read import evidence_db as evidence_db

from app.quant.indicators import ema_series
from app.repositories.market_repository import MarketRepository
from app.schemas.market import CandleRead
from app.services import analysis_bundle, computed_dataset_cache
from app.services.analysis_bundle import AnalysisBundleService
from app.services.analysis_reference_contract import AnalysisInputUnavailable
from app.services.closed_candles import (
    CORE_EMA_PROFILE_VERSION,
    LEGACY_CORE_EMA_PROFILE,
    REFERENCE_INPUT_CONTRACT,
    candle_close_at,
    decimal_text,
    input_hash,
    output_hash,
    select_closed_window,
    series_hash,
)
from app.services.market_data_bundle import MarketDataBundleService

AS_OF = datetime(2026, 10, 21, 12, 30, tzinfo=UTC)
IID = "eth-usdt-perp"


@pytest.fixture(autouse=True)
def clock_and_cache(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return AS_OF if tz is None else AS_OF.astimezone(tz)

    monkeypatch.setattr(analysis_bundle, "datetime", Clock)
    monkeypatch.setattr(
        analysis_bundle, "cache_status", lambda cache: "fresh" if cache else "missing"
    )
    computed_dataset_cache._INDICATOR_SERIES_CACHE.clear()
    yield
    computed_dataset_cache._INDICATOR_SERIES_CACHE.clear()


def bars(n=100, tf="4h", forming=False):
    duration = timedelta(hours=4 if tf == "4h" else 24)
    end = datetime(2026, 10, 21, 12 if tf == "4h" else 0, tzinfo=UTC)
    result = []
    for i in range(n + int(forming)):
        close = Decimal("10000.123456789012345678901") + i
        result.append(
            CandleRead(
                candle_id=i,
                instrument_id=IID,
                timeframe=tf,
                ts_open=end - (n - i) * duration,
                open=close,
                high=close + 2,
                low=close - 2,
                close=close,
                volume=Decimal("1.000000000000000000123"),
                source="closed-test",
            )
        )
    return result


def repo_for_window(repository, rows):
    repository.list_candles = AsyncMock(
        side_effect=lambda *args, **kwargs: rows[
            -(kwargs.get("limit") or (args[2] if len(args) > 2 else len(rows))) :
        ]
    )
    return repository


@pytest.mark.parametrize("tf", ["4h", "1d"])
@pytest.mark.parametrize("boundary", [-1, 0, 1])
def test_closed_cutoff_has_no_lookahead(tf, boundary):
    rows = bars(tf=tf, forming=True)
    close = candle_close_at(rows[-1].ts_open, tf)
    window = select_closed_window(rows, tf, as_of=close + timedelta(microseconds=boundary))
    assert len(window.candles) == len(rows) - (boundary < 0)


@pytest.mark.parametrize(("tf", "minutes"), [("1m", 1), ("5m", 5), ("15m", 15)])
def test_short_periods_exclude_the_forming_bar_without_bridging(tf, minutes):
    start = datetime(2026, 10, 30, 12, tzinfo=UTC)
    interval = timedelta(minutes=minutes)
    rows = [
        row.model_copy(update={"timeframe": tf, "ts_open": start + i * interval})
        for i, row in enumerate(bars(n=4))
    ]
    just_before = start + 3 * interval - timedelta(microseconds=1)
    window = select_closed_window(rows, tf, as_of=just_before)
    assert window.candles == rows[:2] and window.excluded_unclosed == 2
    at_close = select_closed_window(rows, tf, as_of=start + 3 * interval)
    assert at_close.candles == rows[:3] and at_close.excluded_unclosed == 1
    assert at_close.quality == "continuous"


def test_discontinuities_never_get_bridged_into_indicators():
    rows = bars()
    window = select_closed_window(rows[:20] + rows[25:], "4h", as_of=AS_OF)
    assert window.candles == rows[25:] and window.quality == "partial"
    rows[-1] = rows[-1].model_copy(update={"close": Decimal("NaN")})
    window = select_closed_window(rows, "4h", as_of=AS_OF)
    assert not window.candles and window.reason == "invalid_closed_candle"


@pytest.mark.parametrize("kind", ["order", "source", "bad_price", "gap"])
def test_source_problems_are_explicit_and_do_not_create_synthetic_bars(kind):
    rows = bars()
    if kind == "order":
        rows[-2], rows[-1] = rows[-1], rows[-2]
    elif kind == "source":
        rows[-2] = rows[-2].model_copy(update={"source": "other"})
    elif kind == "bad_price":
        rows[-2] = rows[-2].model_copy(update={"close": Decimal(0)})
    else:
        rows = rows[:-3] + rows[-1:]
    result = select_closed_window(rows, "4h", as_of=AS_OF)
    assert result.quality in {"partial", "unavailable"}
    assert len(result.candles) < len(rows)


async def publish(manager, monkeypatch, rows):
    acquisition = AsyncMock(return_value={"candles": rows})
    monkeypatch.setattr(MarketDataBundleService, "get_bundle", acquisition)
    async with manager.writer_session() as session:
        repository = repo_for_window(MarketRepository(session), rows)
        service = AnalysisBundleService(repository)
        result = await service.refresh_bundle(IID, "4h", sync_inputs=False)
    return result, acquisition


async def test_single_acquisition_same_closed_window_exact_series_and_current_freshness(
    evidence_db, monkeypatch
):
    rows = bars(forming=True)
    result, acquire = await publish(evidence_db, monkeypatch, rows)
    acquire.assert_awaited_once()
    assert acquire.call_args.kwargs["refresh"] is False
    assert result.candles == rows[:-1]
    assert result.last_closed_at == datetime(2026, 10, 21, 12, tzinfo=UTC)
    assert result.source_age_seconds == 1800 and result.freshness_state == "fresh"
    assert result.candle_contract_version == REFERENCE_INPUT_CONTRACT and result.publication_id
    assert (
        result.core_indicator_series["_input_hash"]
        == result.secondary_indicator_series["_input_hash"]
        == result.input_metadata["input_hash"]
    )
    for group in (result.core_indicator_series, result.secondary_indicator_series):
        assert all(
            v is None or isinstance(v, str)
            for key, values in group.items()
            if not key.startswith("_")
            for v in values
        )
    with localcontext() as context:
        context.prec = 28
        expected = ema_series([c.close for c in rows[:-1]], 52).series[-1]
    assert Decimal(result.core_indicator_series["ema_52"][-1]) == expected
    assert Decimal(str(float(result.core_indicator_series["ema_52"][-1]))) != expected
    assert result.final_decision == result.contract_snapshot == {} and result.mark is None


async def test_forming_extremes_do_not_rewrite_or_expire_closed_publication(
    evidence_db, monkeypatch
):
    rows = bars(forming=True)
    first, _ = await publish(evidence_db, monkeypatch, rows)
    extreme = rows[-1].model_copy(update={"high": Decimal("1e20"), "close": Decimal("1e20")})
    async with evidence_db.session() as session:
        service = AnalysisBundleService(
            repo_for_window(MarketRepository(session), [*rows[:-1], extreme])
        )
        actual = await service.get_bundle(IID, "4h")
    assert actual.publication_id == first.publication_id and actual.cache_state == "fresh"
    assert (
        actual.candles == first.candles
        and actual.core_indicator_series == first.core_indicator_series
    )


@pytest.mark.parametrize("change", ["new_closed", "revision", "shorter_local", "empty_local"])
async def test_complete_lkg_is_retained_without_mixing_new_prices(evidence_db, monkeypatch, change):
    rows = bars()
    first, _ = await publish(evidence_db, monkeypatch, rows)
    newer = deepcopy(rows)
    if change == "new_closed":
        # Move every existing observation back one bar and append a now-closed one.
        older = [c.model_copy(update={"ts_open": c.ts_open - timedelta(hours=4)}) for c in rows]
        first, _ = await publish(evidence_db, monkeypatch, older)
        newer = rows
    elif change == "revision":
        newer[10] = newer[10].model_copy(update={"volume": Decimal(2)})
    elif change == "shorter_local":
        newer = newer[-5:]
    else:
        newer = []
    async with evidence_db.session() as session:
        result = await AnalysisBundleService(
            repo_for_window(MarketRepository(session), newer)
        ).get_bundle(IID, "4h")
    assert (
        result.candles == first.candles
        and result.core_indicator_series == first.core_indicator_series
    )
    assert result.publication_id == first.publication_id
    assert result.cache_state == ("stale" if change in {"new_closed", "revision"} else "fresh")


@pytest.mark.parametrize("kind", ["empty", "forming_only", "bad_latest"])
async def test_unavailable_refresh_cannot_overwrite_lkg(evidence_db, monkeypatch, kind):
    first, _ = await publish(evidence_db, monkeypatch, bars())
    source = (
        []
        if kind == "empty"
        else [bars(forming=True)[-1]]
        if kind == "forming_only"
        else [bars()[-1].model_copy(update={"low": Decimal(-1)})]
    )
    monkeypatch.setattr(
        MarketDataBundleService, "get_bundle", AsyncMock(return_value={"candles": source})
    )
    async with evidence_db.writer_session() as session:
        service = AnalysisBundleService(repo_for_window(MarketRepository(session), source))
        with pytest.raises(AnalysisInputUnavailable):
            await service.refresh_bundle(IID, "4h", sync_inputs=False)
    async with evidence_db.session() as session:
        result = await AnalysisBundleService(
            repo_for_window(MarketRepository(session), bars())
        ).get_bundle(IID, "4h")
    assert (
        result.publication_id == first.publication_id
        and result.core_indicator_series == first.core_indicator_series
    )


async def test_failed_provider_refresh_does_not_republish_old_data_as_fresh(
    evidence_db, monkeypatch
):
    rows = bars()
    first, _ = await publish(evidence_db, monkeypatch, rows)
    monkeypatch.setattr(
        MarketDataBundleService,
        "get_bundle",
        AsyncMock(
            return_value={
                "candles": rows,
                "cache_state": "stale",
                "refresh_error": "provider_refresh_unavailable",
            }
        ),
    )
    async with evidence_db.writer_session() as session:
        service = AnalysisBundleService(repo_for_window(MarketRepository(session), rows))
        with pytest.raises(AnalysisInputUnavailable, match="provider_refresh_unavailable"):
            await service.refresh_bundle(IID, "4h", sync_inputs=True)
    async with evidence_db.session() as session:
        result = await AnalysisBundleService(
            repo_for_window(MarketRepository(session), rows)
        ).get_bundle(IID, "4h")
    assert result.publication_id == first.publication_id


def test_numeric_spelling_and_utc_offsets_do_not_change_input_identity():
    source = bars()
    altered = [
        row.model_copy(
            update={
                key: getattr(row, key).quantize(Decimal("0.000000000000000000000"))
                for key in ("open", "high", "low", "close", "volume")
            }
        )
        for row in source
    ]
    assert input_hash(IID, "4h", altered) == input_hash(IID, "4h", source)


@pytest.mark.parametrize(
    "corruption",
    [
        "price",
        "length",
        "hash",
        "future",
        "mixed_groups",
        "publication",
        "nan",
        "float",
        "missing_metadata",
        "empty_metadata",
    ],
)
async def test_corrupt_current_snapshot_is_not_reinterpreted_as_legacy_lkg(
    evidence_db, monkeypatch, corruption
):
    from app.services.analysis_bundle import limit_for_view_window
    from app.services.page_snapshot_cache import analysis_cache_key

    rows = bars()
    await publish(evidence_db, monkeypatch, rows)
    key = analysis_cache_key(IID, "4h", limit_for_view_window("4h"))
    async with evidence_db.writer_session() as session:
        repo = MarketRepository(session)
        cached = await repo.get_page_snapshot_cache(key)
        payload = deepcopy(cached.payload_json)
        if corruption == "price":
            payload["core_indicator_series"]["ema_52"][-1] = "0"
        elif corruption == "length":
            payload["secondary_indicator_series"]["adx_14"].pop()
        elif corruption == "hash":
            payload["_closed_input"]["input_hash"] = "0" * 64
        elif corruption == "future":
            payload["_closed_input"]["as_of"] = (AS_OF + timedelta(days=1)).isoformat()
        elif corruption == "mixed_groups":
            payload["secondary_indicator_series"]["_input_hash"] = "0" * 64
        elif corruption == "publication":
            payload["publication_id"] = "missing:analysis"
        elif corruption == "nan":
            payload["core_indicator_series"]["ema_52"][-1] = "NaN"
        elif corruption == "missing_metadata":
            payload.pop("_closed_input")
        elif corruption == "empty_metadata":
            payload["_closed_input"] = {}
        else:
            payload["core_indicator_series"]["ema_52"][-1] = float(
                payload["core_indicator_series"]["ema_52"][-1]
            )
        cached.payload_json = payload
    async with evidence_db.session() as session:
        service = AnalysisBundleService(repo_for_window(MarketRepository(session), rows))
        result = await service.get_bundle(IID, "4h")
        assert result.data_origin == "stored_candles" and result.publication_id is None
        assert (
            result.core_indicator_series
            == result.secondary_indicator_series
            == result.final_decision
            == {}
        )
        assert result.decision_state == "pending" and result.mode is None
        assert not session.new and not session.dirty


async def test_prior_ema_profile_stays_identifiable_until_same_window_republished(
    evidence_db, monkeypatch
):
    from app.services.analysis_bundle import limit_for_view_window
    from app.services.page_snapshot_cache import analysis_cache_key

    rows = bars()
    first, _ = await publish(evidence_db, monkeypatch, rows)
    key = analysis_cache_key(IID, "4h", limit_for_view_window("4h"))
    async with evidence_db.writer_session() as session:
        cached = await MarketRepository(session).get_page_snapshot_cache(key)
        payload = deepcopy(cached.payload_json)
        core = payload["core_indicator_series"]
        core.pop("_ema_profile_version")
        for period in (6, 24, 52):
            core.pop(f"ema_{period}")
        for period in (30, 60, 90):
            values = ema_series([row.close for row in rows], period).series
            core[f"ema_{period}"] = [decimal_text(v) if v is not None else None for v in values]
        core["_values_hash"] = series_hash(core)
        payload["_series_hash"] = output_hash(core, payload["secondary_indicator_series"])
        cached.payload_json = payload

    async with evidence_db.session() as session:
        service = AnalysisBundleService(repo_for_window(MarketRepository(session), rows))
        old = await service.get_bundle(IID, "4h")
        assert old.ema_profile_version == LEGACY_CORE_EMA_PROFILE
        assert old.publication_id == first.publication_id and old.candles == rows
        assert old.cache_state == "stale" and old.decision_state == "pending"
        assert old.core_indicator_series == core and "ema_6" not in old.core_indicator_series
        assert not session.new and not session.dirty

    fresh, _ = await publish(evidence_db, monkeypatch, rows)
    assert fresh.ema_profile_version == CORE_EMA_PROFILE_VERSION
    assert fresh.publication_id != old.publication_id
    assert fresh.cache_state == "fresh" and fresh.decision_state == "ready"
    assert fresh.input_metadata["input_hash"] == old.input_metadata["input_hash"]
    assert "ema_6" in fresh.core_indicator_series and "ema_30" not in fresh.core_indicator_series


async def test_empty_refresh_endpoint_has_explicit_503_without_erasing_the_snapshot(
    evidence_db, monkeypatch
):
    from app.api.v1.endpoints.analysis import refresh_analysis_bundle

    first, _ = await publish(evidence_db, monkeypatch, bars())
    monkeypatch.setattr(
        AnalysisBundleService,
        "prepare_inputs",
        AsyncMock(side_effect=AnalysisInputUnavailable("provider_refresh_unavailable")),
    )
    async with evidence_db.session() as session:
        response = await refresh_analysis_bundle(IID, "4h", "default", session, None)
    assert response.status_code == 503 and b"provider_refresh_unavailable" in response.body
    async with evidence_db.session() as session:
        result = await AnalysisBundleService(
            repo_for_window(MarketRepository(session), bars())
        ).get_bundle(IID, "4h")
    assert result.publication_id == first.publication_id


async def test_manual_same_window_republish_changes_publication_but_not_input_identity(
    evidence_db, monkeypatch
):
    first, _ = await publish(evidence_db, monkeypatch, bars())
    second, _ = await publish(evidence_db, monkeypatch, bars())
    assert first.publication_id != second.publication_id
    assert first.input_metadata["input_hash"] == second.input_metadata["input_hash"]
    assert first.core_indicator_series == second.core_indicator_series


async def test_mutated_dataset_checksum_forces_rebuild_with_exact_text():
    from app.services.closed_candles import REFERENCE_INPUT_CONTRACT

    rows = bars()
    digest = input_hash(IID, "4h", rows)
    repo = SimpleNamespace(
        get_computed_dataset_cache=AsyncMock(return_value=None),
        upsert_computed_dataset_cache=AsyncMock(),
    )
    service = computed_dataset_cache.ComputedDatasetCacheService(repo)
    kwargs = {
        "instrument_id": IID,
        "timeframe": "4h",
        "candles": rows,
        "indicator_group": "core",
        "input_contract": REFERENCE_INPUT_CONTRACT,
        "closed_input_hash": digest,
    }
    expected = await service.get_or_build_indicator_series(**kwargs)
    cached = deepcopy(repo.upsert_computed_dataset_cache.call_args.kwargs["payload_json"])
    cached["ema_52"][-1] = 0.0
    repo.get_computed_dataset_cache.return_value = SimpleNamespace(
        payload_json=cached, cache_state="fresh"
    )
    computed_dataset_cache._INDICATOR_SERIES_CACHE.clear()
    rebuilt = await service.get_or_build_indicator_series(**kwargs)
    assert repo.upsert_computed_dataset_cache.await_count == 2
    assert rebuilt["ema_52"] == expected["ema_52"] and isinstance(rebuilt["ema_52"][-1], str)


async def test_independent_context_retains_original_clock_without_recomputing(
    evidence_db, monkeypatch
):
    from app.db.models.market import MarkPrice, PageSnapshotCache
    from app.services.contract_snapshot import ContractSnapshotService
    from app.services.final_decision import FinalDecisionService
    from app.services.page_snapshot_cache import alerts_bundle_cache_key

    decision = {
        "instrument_id": IID,
        "timeframe": "4h",
        "direction_score": 30,
        "chip_regime": "balance",
    }
    original = AS_OF - timedelta(minutes=5)
    key = alerts_bundle_cache_key(IID, "4h")
    async with evidence_db.writer_session() as session:
        session.add(
            PageSnapshotCache(
                cache_key=key,
                page_type="alerts",
                instrument_id=IID,
                timeframe="4h",
                payload_json={
                    "final_decision": decision,
                    "contract_snapshot": {"instrument_id": IID, "funding_rate": "0.0001"},
                },
                status="ready",
                cache_state="stale",
                snapshot_at=original,
                data_ts=original,
                expires_at=original + timedelta(hours=1),
            )
        )
        session.add(
            MarkPrice(
                instrument_id=IID, mark_price=Decimal(123), source="stored", ts_event=original
            )
        )
    heavyweight = AsyncMock(side_effect=AssertionError("chart must not rebuild other domains"))
    monkeypatch.setattr(FinalDecisionService, "build", heavyweight)
    monkeypatch.setattr(ContractSnapshotService, "get_snapshot", heavyweight)
    first, acquisition = await publish(evidence_db, monkeypatch, bars())
    assert first.final_decision == decision and first.mark.mark_price == 123
    meta = first.compatibility_context["final_decision"]
    assert meta["published_at"] == original.isoformat()
    assert meta["status"] == "retained" and meta["independent"] is True
    assert meta["source_cache_key"] == key
    assert first.mode != "range"  # An independent legacy regime cannot classify new indicators.
    assert acquisition.await_count == 1
    heavyweight.assert_not_awaited()
    # Removing its source cannot silently re-date the retained legacy context.
    async with evidence_db.writer_session() as session:
        cached = await MarketRepository(session).get_page_snapshot_cache(key)
        await session.delete(cached)
    second, _ = await publish(evidence_db, monkeypatch, bars())
    assert (
        second.final_decision == decision
        and second.compatibility_context == first.compatibility_context
    )


@pytest.mark.parametrize("field", ["final_decision", "contract_snapshot"])
async def test_future_context_is_not_imported_as_current(evidence_db, monkeypatch, field):
    from app.db.models.market import PageSnapshotCache
    from app.services.page_snapshot_cache import alerts_bundle_cache_key

    async with evidence_db.writer_session() as session:
        session.add(
            PageSnapshotCache(
                cache_key=alerts_bundle_cache_key(IID, "4h"),
                page_type="alerts",
                instrument_id=IID,
                timeframe="4h",
                payload_json={field: {"direction_score": 100}},
                status="ready",
                cache_state="fresh",
                snapshot_at=AS_OF + timedelta(days=1),
            )
        )
    result, _ = await publish(evidence_db, monkeypatch, bars())
    assert getattr(result, field) == {}
    assert result.compatibility_context[field]["status"] == "missing"


@pytest.mark.parametrize("endpoint_name", ["calculate_indicators", "refresh_indicators"])
async def test_raw_indicator_endpoint_has_explicit_no_closed_analysis_outcome(
    monkeypatch, endpoint_name
):
    from app.api.v1.endpoints import indicators
    from app.schemas.market import IndicatorCalculateRequest

    monkeypatch.setattr(indicators.IndicatorService, "calculate_all", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        AnalysisBundleService,
        "refresh_bundle",
        AsyncMock(side_effect=AnalysisInputUnavailable("no_closed_candles")),
    )
    queued = AsyncMock()
    monkeypatch.setattr(indicators.precompute_service, "enqueue_hint", queued)
    result = await getattr(indicators, endpoint_name)(
        IndicatorCalculateRequest(instrument_id=IID, timeframe="4h"), object(), None
    )
    assert result.status_code == 503 and b"no_closed_candles" in result.body
    queued.assert_not_awaited()


async def test_wrong_scope_refresh_does_not_publish_other_instruments(evidence_db, monkeypatch):
    first, _ = await publish(evidence_db, monkeypatch, bars())
    wrong = [c.model_copy(update={"instrument_id": "wrong-usdt-perp"}) for c in bars()]
    with pytest.raises(AnalysisInputUnavailable, match="wrong_candle_scope"):
        await publish(evidence_db, monkeypatch, wrong)
    async with evidence_db.session() as session:
        result = await AnalysisBundleService(
            repo_for_window(MarketRepository(session), bars())
        ).get_bundle(IID, "4h")
    assert result.publication_id == first.publication_id


async def test_independent_context_expiry_is_not_extended_by_indicator_publication(
    evidence_db, monkeypatch
):
    from app.db.models.market import PageSnapshotCache
    from app.services.page_snapshot_cache import alerts_bundle_cache_key

    expiry = AS_OF + timedelta(minutes=5)
    async with evidence_db.writer_session() as session:
        session.add(
            PageSnapshotCache(
                cache_key=alerts_bundle_cache_key(IID, "4h"),
                page_type="alerts",
                instrument_id=IID,
                timeframe="4h",
                payload_json={"final_decision": {"direction_score": 80}},
                snapshot_at=AS_OF - timedelta(minutes=5),
                expires_at=expiry,
                status="ready",
                cache_state="fresh",
            )
        )
    first, _ = await publish(evidence_db, monkeypatch, bars())
    assert first.final_decision == {"direction_score": 80}
    later = AS_OF + timedelta(minutes=10)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return later

    monkeypatch.setattr(analysis_bundle, "datetime", Clock)
    async with evidence_db.session() as session:
        result = await AnalysisBundleService(
            repo_for_window(MarketRepository(session), bars())
        ).get_bundle(IID, "4h")
    assert (
        result.final_decision == {}
        and result.compatibility_context["final_decision"]["status"] == "expired"
    )
    assert (
        result.publication_id == first.publication_id
        and result.core_indicator_series == first.core_indicator_series
    )
    second, _ = await publish(evidence_db, monkeypatch, bars())
    assert second.final_decision == {} and second.publication_id != first.publication_id


@pytest.mark.parametrize("exact", [False, True])
@pytest.mark.parametrize("group", ["core", "secondary"])
async def test_reference_computation_leaves_event_loop_but_database_write_stays_on_it(
    monkeypatch, exact, group
):
    import threading

    main = threading.get_ident()
    computed = []

    async def store(**kwargs):
        assert threading.get_ident() == main
        return None

    repo = SimpleNamespace(
        get_computed_dataset_cache=AsyncMock(return_value=None),
        upsert_computed_dataset_cache=AsyncMock(side_effect=store),
    )
    service = computed_dataset_cache.ComputedDatasetCacheService(repo)
    original = service._build_indicator_series

    def compute(*args, **kwargs):
        computed.append(threading.get_ident())
        assert threading.get_ident() != main
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "_build_indicator_series", compute)
    rows = bars()
    result = await service.get_or_build_indicator_series(
        instrument_id=IID,
        timeframe="4h",
        candles=rows,
        indicator_group=group,
        input_contract=REFERENCE_INPUT_CONTRACT if exact else None,
        closed_input_hash=input_hash(IID, "4h", rows) if exact else None,
    )
    assert computed and repo.upsert_computed_dataset_cache.await_count == 1
    assert isinstance(
        result["ema_52" if group == "core" else "bbands_width"][-1],
        str if exact or group == "core" else float,
    )


@pytest.mark.parametrize(
    "tf,other,lengths", [("1h", "long", (720, 1000)), ("4h", "short", (480, 300))]
)
async def test_overlapping_provider_buckets_keep_distinct_chart_publications(
    evidence_db, monkeypatch, tf, other, lengths
):
    from app.services.analysis_bundle import analysis_publication_key
    from app.services.page_snapshot_cache import analysis_cache_key

    rows = bars(max(lengths))
    if tf == "1h":
        rows = [
            c.model_copy(
                update={
                    "timeframe": tf,
                    "ts_open": AS_OF.replace(minute=0) - timedelta(hours=len(rows) - i),
                }
            )
            for i, c in enumerate(rows)
        ]
    default_key = analysis_cache_key(IID, tf, lengths[0])
    other_key = analysis_publication_key(IID, tf, lengths[1])
    assert default_key == analysis_cache_key(IID, tf, lengths[1])
    assert default_key != other_key
    monkeypatch.setattr(
        MarketDataBundleService, "get_bundle", AsyncMock(return_value={"candles": rows})
    )
    async with evidence_db.writer_session() as session:
        repo = repo_for_window(MarketRepository(session), rows)
        service = AnalysisBundleService(repo)
        first = await service.refresh_bundle(IID, tf, other, sync_inputs=False)
        assert not await repo.get_page_snapshot_cache(default_key)
        # Simulate the old single-key archive. The labelled publication
        # remains readable only for its own window and is not rewritten.
        cached = await repo.get_page_snapshot_cache(other_key)
        cached.cache_key = default_key
        await session.flush()
        legacy = await service.get_bundle(IID, tf, other)
        assert legacy.publication_id == first.publication_id
        cold = await service.get_bundle(IID, tf)
        assert not cold.publication_id and cold.cache_state == "missing"
        assert cold.candles == rows[-lengths[0] :]
        restored = await service.refresh_bundle(IID, tf, other, sync_inputs=False)
        default = await service.refresh_bundle(IID, tf, sync_inputs=False)
        assert restored.publication_id != default.publication_id
    async with evidence_db.session() as session:
        service = AnalysisBundleService(repo_for_window(MarketRepository(session), rows))
        for view, size, expected in (
            ("default", lengths[0], default),
            (other, lengths[1], restored),
        ):
            bundle = await service.get_bundle(IID, tf, view)
            assert bundle.publication_id == expected.publication_id
            assert bundle.input_metadata["requested_bars"] == size
            assert bundle.candles == rows[-size:]
            assert len(bundle.core_indicator_series["ema_52"]) == size
            assert bundle.core_indicator_series == expected.core_indicator_series
