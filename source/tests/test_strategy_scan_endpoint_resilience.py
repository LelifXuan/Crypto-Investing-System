"""The scan read path must stay fast and independent of browser navigation."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.main import create_app
from app.services.cache_registry import strategy_scan_cache_key
from app.services.strategy_signal.rule_version import SCAN_RULE_VERSION


def _app(
    monkeypatch, *, cache=None, instruments=None, scan_all=None, scan_published=None, upsert=None
):
    @asynccontextmanager
    async def session():
        yield object()

    async def get_cache(self, cache_key):  # noqa: ARG001
        return cache

    async def list_instruments(self):
        return instruments or []

    async def save(self, **kwargs):  # noqa: ARG001
        return None

    monkeypatch.setattr("app.api.v1.endpoints.strategy.db_manager.session", session)
    monkeypatch.setattr("app.api.v1.endpoints.strategy.db_manager.writer_session", session)
    monkeypatch.setattr(
        "app.repositories.market_repository.MarketRepository.get_page_snapshot_cache", get_cache
    )
    monkeypatch.setattr(
        "app.repositories.market_repository.MarketRepository.list_instruments", list_instruments
    )
    monkeypatch.setattr(
        "app.repositories.market_repository.MarketRepository.upsert_page_snapshot_cache",
        upsert or save,
    )
    if scan_all:
        monkeypatch.setattr(
            "app.services.strategy_unified.opportunity_scanner.OpportunityScanner.scan_all",
            scan_all,
        )
    if scan_published:
        monkeypatch.setattr(
            "app.services.strategy_unified.opportunity_scanner.OpportunityScanner.scan_published",
            scan_published,
        )
    return create_app(enable_lifespan=False)


def _cached_row(*, stale=False):
    now = datetime.now(UTC)
    return SimpleNamespace(
        payload_json={
            "scanned_at": now.isoformat(),
            "instruments": ["btc-usdt-perp"],
            "timeframes": ["1d"],
            "matrix": [
                {
                    "instrument_id": "btc-usdt-perp",
                    "timeframe": "1d",
                    "direction": "LONG",
                    "cache_state": "fresh",
                    "qualified": True,
                    "source_snapshot_key": "btc-usdt-perp:published",
                    "entry_zone": [100, 101],
                    "stop_loss": 95,
                    "take_profit_1": 110,
                    "horizon_target": 120,
                }
            ],
            "ranked": [{"instrument_id": "btc-usdt-perp"}],
            "cache_meta": {"input_snapshot_at": now.isoformat(), "rule_version": SCAN_RULE_VERSION},
        },
        cache_state="fresh",
        status="ready",
        snapshot_at=now,
        data_ts=now,
        expires_at=now - timedelta(seconds=1) if stale else now + timedelta(hours=1),
    )


def test_cold_read_returns_warming_without_computing_or_enqueuing(monkeypatch):
    async def forbidden_scan(self, *args, **kwargs):  # noqa: ARG001
        raise AssertionError("GET started a scan")

    async def forbidden_enqueue(*args, **kwargs):  # noqa: ARG001
        raise AssertionError("GET enqueued work")

    monkeypatch.setattr(
        "app.api.v1.endpoints.strategy.precompute_service.enqueue_hint", forbidden_enqueue
    )
    app = _app(monkeypatch, scan_all=forbidden_scan)
    with TestClient(app) as client:
        response = client.get("/api/v1/strategy/scan")
    assert response.status_code == 200
    assert response.json()["cache_meta"]["source"] == "warming"


def test_cached_read_is_read_only(monkeypatch):
    async def forbidden_scan(self, *args, **kwargs):  # noqa: ARG001
        raise AssertionError("GET started a scan")

    async def forbidden_write(self, **kwargs):  # noqa: ARG001
        raise AssertionError("GET wrote a scan")

    app = _app(monkeypatch, cache=_cached_row(), scan_all=forbidden_scan, upsert=forbidden_write)
    with TestClient(app) as client:
        response = client.get("/api/v1/strategy/scan")
    assert response.status_code == 200
    assert response.json()["cache_meta"]["source"] == "cache"


def test_legacy_qualified_scan_without_snapshot_identity_is_not_tradeable(monkeypatch):
    cache = _cached_row()
    del cache.payload_json["matrix"][0]["source_snapshot_key"]
    app = _app(monkeypatch, cache=cache)
    with TestClient(app) as client:
        response = client.get("/api/v1/strategy/scan")
    body = response.json()
    assert body["cache_meta"]["source"] == "stale_revalidating"
    assert body["matrix"][0]["qualified"] is False
    assert body["ranked"] == []


def test_scan_error_fallback_cannot_restore_retired_cells(monkeypatch):
    cache = _cached_row()
    # Legacy cache can have already updated headers but still contain old rows.
    for key in ("matrix", "ranked"):
        cache.payload_json[key].append({"instrument_id": "bnb-usdt-perp"})
    app = _app(monkeypatch, cache=cache)

    def fail_status(row):
        raise RuntimeError("status unavailable")

    monkeypatch.setattr("app.api.v1.endpoints.strategy.cache_status", fail_status)
    with TestClient(app) as client:
        response = client.get("/api/v1/strategy/scan")
    assert response.status_code == 200
    body = response.json()
    assert body["cache_meta"]["source"] == "stale_revalidating"
    assert [row["instrument_id"] for row in body["matrix"]] == ["btc-usdt-perp"]
    assert body["ranked"] == []
    assert len(cache.payload_json["matrix"]) == 2


def test_stale_read_keeps_last_known_good_but_disables_signal(monkeypatch):
    app = _app(monkeypatch, cache=_cached_row(stale=True))
    with TestClient(app) as client:
        response = client.get("/api/v1/strategy/scan")
    body = response.json()
    assert body["cache_meta"]["source"] == "stale_revalidating"
    assert body["matrix"][0]["cache_state"] == "stale"
    assert body["matrix"][0]["qualified"] is False
    assert body["ranked"] == []


def test_newer_unified_snapshot_does_not_recompute_on_get(monkeypatch):
    scan = _cached_row()
    scan.payload_json["cache_meta"]["input_snapshot_at"] = (
        datetime.now(UTC) - timedelta(hours=1)
    ).isoformat()
    app = _app(
        monkeypatch,
        cache=scan,
        instruments=[SimpleNamespace(instrument_id="btc-usdt-perp")],
    )

    async def cache_by_key(self, cache_key):  # noqa: ARG001
        if cache_key == strategy_scan_cache_key():
            return scan
        return SimpleNamespace(snapshot_at=datetime.now(UTC))

    monkeypatch.setattr(
        "app.repositories.market_repository.MarketRepository.get_page_snapshot_cache",
        cache_by_key,
    )
    with TestClient(app) as client:
        response = client.get("/api/v1/strategy/scan")
    assert response.json()["cache_meta"]["source"] == "stale_revalidating"


def test_forced_scan_returns_published_snapshot_and_enqueues_refresh(monkeypatch):
    called = []

    async def forbidden_scan(self, *args, **kwargs):  # noqa: ARG001
        raise AssertionError("GET synchronously projected or rebuilt a scan")

    async def forbidden_write(self, **kwargs):  # noqa: ARG001
        raise AssertionError("GET wrote a scan")

    def ensure(payload, *, force=False):
        called.append(force)
        return {**payload, "cache_meta": {**payload["cache_meta"], "refresh_job": {"job_id": "j"}}}

    app = _app(
        monkeypatch,
        cache=_cached_row(),
        scan_all=forbidden_scan,
        scan_published=forbidden_scan,
        upsert=forbidden_write,
    )
    monkeypatch.setattr("app.api.v1.endpoints.strategy.ensure_scan_refresh", ensure)
    with TestClient(app) as client:
        response = client.get("/api/v1/strategy/scan?force=true")
    body = response.json()
    assert response.status_code == 200
    assert body["cache_meta"]["source"] == "cache"
    assert body["cache_meta"]["refresh_job"]["job_id"] == "j"
    assert body["matrix"][0]["direction"] == "LONG"
    assert called == [True]


def test_forced_cold_scan_enqueues_without_projection_or_write(monkeypatch):
    async def forbidden(self, *args, **kwargs):  # noqa: ARG001
        raise AssertionError("GET attempted a write or projection")

    called = []

    def ensure(payload, *, force=False):
        called.append((payload["instruments"], force))
        return {**payload, "cache_meta": {**payload["cache_meta"], "refresh_job": {"job_id": "j"}}}

    app = _app(
        monkeypatch,
        instruments=[SimpleNamespace(instrument_id="btc-usdt-perp")],
        scan_published=forbidden,
        upsert=forbidden,
    )
    monkeypatch.setattr("app.api.v1.endpoints.strategy.ensure_scan_refresh", ensure)
    with TestClient(app) as client:
        response = client.get("/api/v1/strategy/scan?force=true")
    assert response.status_code == 200
    assert response.json()["cache_meta"]["source"] == "warming"
    assert response.json()["cache_meta"]["refresh_job"]["job_id"] == "j"
    assert called == [(["btc-usdt-perp"], True)]
