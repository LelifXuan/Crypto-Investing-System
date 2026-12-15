"""The selected interval owns its recovery path, even when daily data is absent."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_crypto_cold_start import fresh_gate_catalog as fresh_gate_catalog
from test_precompute import precompute_db as precompute_db

from app.api.v1.endpoints import trading_workspace as ws
from app.core.config import settings
from app.core.db import db_manager
from app.db.models.market import MarketCandle

BTC = "btc-usdt-perp"


def observation(interval, *, age=0, provisional=False):
    now = datetime.now(UTC)
    step = timedelta(hours={"1w": 168, "1d": 24, "4h": 4}[interval])
    midnight = now.replace(minute=0, second=0, microsecond=0, hour=0)
    end = {
        "1w": midnight - timedelta(days=midnight.weekday()),
        "1d": midnight,
        "4h": midnight + timedelta(hours=4 * (now.hour // 4)),
    }[interval] - age * step
    return MarketCandle(
        instrument_id=BTC,
        timeframe=interval,
        ts_open=end - step,
        created_at=end - step if provisional else end,
        open=Decimal("99"),
        high=Decimal("101"),
        low=Decimal("98"),
        close=Decimal("100"),
        volume=Decimal("3"),
        source="gateio:futures.candlesticks",
    )


async def capabilities():
    async with db_manager.session() as session:
        body = await ws.read_workspace_versions(market="crypto", instrument_id=BTC, session=session)
    return body["capabilities"]["crypto"]


@pytest.mark.asyncio
async def test_offline_empty_and_4h_only_do_not_depend_on_daily(fresh_gate_catalog, monkeypatch):
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)
    empty = await capabilities()
    assert not any(empty[h] for h in ("weekly", "daily", "h4"))
    assert empty["reason"] == "no_closed_candles"
    async with db_manager.writer_session() as session:
        fresh = observation("4h")
        forming = observation("4h", age=-1, provisional=True)
        session.add_all(
            [fresh, forming, observation("1w", age=4), observation("1d", provisional=True)]
        )
    result = await capabilities()
    assert (result["weekly"], result["daily"], result["h4"]) == (False, False, True)
    details = result["local_periods"]
    assert details["weekly"]["reason"] == "candle_stale"
    assert details["daily"]["reason"] == "candle_provisional_only"
    assert details["h4"]["path"] == "archive"
    assert details["h4"]["structure_source"] == "swing_bridge"
    assert result["structure_source"] == "unconfirmed"
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    enabled = await capabilities()
    assert all(enabled[h] for h in ("weekly", "daily", "h4"))


@pytest.mark.asyncio
async def test_published_only_allows_just_that_view_and_no_impossible_refresh(
    fresh_gate_catalog, monkeypatch
):
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)
    key = BTC + "|weekly|crypto_weekly"
    monkeypatch.setattr(ws, "_published_head_exists", AsyncMock(side_effect=lambda k: k == key))
    result = await capabilities()
    assert result["weekly"] and not result["h4"] and not result["daily"]
    assert result["local_periods"]["weekly"]["path"] == "published"
    served = SimpleNamespace(
        market={"snapshot_id": "old", "opportunities": []},
        input_version="archived",
        snapshot_id="old",
        served_from="published",
        published_at=None,
    )
    refresh = SimpleNamespace(served_view=AsyncMock(return_value=served), request=AsyncMock())
    monkeypatch.setattr(ws, "_refresh_service", lambda *args: refresh)
    async with db_manager.session() as session:
        payload = await ws.read_workspace_opportunities(
            request=None,
            market="crypto",
            instrument_id=BTC,
            horizon="weekly",
            limit=240,
            session=session,
        )
    assert payload["snapshot_id"] == "old" and not payload.get("refresh_job")
    assert payload["freshness"]["state"] == "unknown" and "no_closed_candles" in payload["gaps"]
    assert not payload.get("observations") and not payload["price_reference"]["levels"]
    refresh.request.assert_not_awaited()
    assert "freshness" not in served.market


@pytest.mark.asyncio
async def test_stale_offline_keeps_old_view_but_corrected_current_rows_request_publish(monkeypatch):
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)
    served = SimpleNamespace(market={"as_of": "2026-01-01T00:00:00Z"}, input_version="before")
    refresh = SimpleNamespace(
        served_view=AsyncMock(return_value=served), request=AsyncMock(return_value="job")
    )
    monkeypatch.setattr(
        ws,
        "_load_candles",
        AsyncMock(side_effect=[[observation("1d", age=4)], [observation("1d")]]),
    )
    args = (
        refresh,
        None,
        BTC,
        "crypto",
        "daily",
        "1d",
        240,
        SimpleNamespace(profile_id="crypto_daily"),
    )
    assert (await ws._workspace_refresh_if_due(*args))[-1] is None
    assert (await ws._workspace_refresh_if_due(*args))[-1] == "job"
    refresh.request.assert_awaited_once()


def test_browser_missing_period_switch_published_only_and_retry():
    from urllib.parse import parse_qs, urlsplit

    from playwright.sync_api import expect, sync_playwright
    from test_workspace_chart_zoom_browser import BASE_URL, install_payloads, published_payloads

    requests = []
    errors = []
    branch = {
        "daily": False,
        "weekly": True,
        "h4": False,
        "reason": "no_closed_candles",
        "local_periods": {
            "daily": {"path": "unavailable", "reason": "candle_stale"},
            "weekly": {"path": "published", "reason": "no_closed_candles"},
            "h4": {"path": "unavailable", "reason": "candle_provisional_only"},
        },
    }

    def capabilities(route):
        route.fulfill(
            json={
                "instrument_id": BTC,
                "instruments": {"crypto": [BTC]},
                "capabilities": {"crypto": branch},
            }
        )

    def read(route):
        horizon = parse_qs(urlsplit(route.request.url).query)["horizon"][0]
        requests.append(horizon)
        body, *_ = published_payloads()
        body["horizon"] = horizon
        if horizon == "weekly":
            body.update(observations=[], freshness={"state": "unknown"}, gaps=["no_closed_candles"])
        route.fulfill(json=body)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("response", lambda r: errors.append(r.url) if r.status >= 400 else None)
        install_payloads(page)
        page.route("**/trading-workspace/versions?**", capabilities)
        page.route("**/trading-workspace/opportunities?**", read)
        assert page.goto(BASE_URL + "/crypto?horizon=daily").status == 200
        root = page.locator(".tws-root")
        expect(root).to_contain_text("恢复后将自动显示")
        expect(page.locator("[data-ws-horizon=daily]")).to_have_text("日线")
        weekly = page.locator("[data-ws-horizon=weekly]")
        expect(weekly).to_have_text("周线")
        weekly.click()
        expect(root).to_have_attribute("data-ws-phase", "error")
        expect(root.locator("canvas, svg[data-chart], [data-ws-reference]")).to_have_count(0)
        expect(page.locator("body")).not_to_contain_text("收盘行情待核验")
        page.locator("[data-ws-horizon=h4]").click()
        expect(root).to_have_attribute("data-ws-phase", "error")
        expect(page.locator("[data-ws-horizon=h4]")).not_to_have_attribute("aria-busy", "true")
        expect(weekly).to_have_attribute("aria-pressed", "false")
        assert not requests
        branch["h4"] = True
        branch["local_periods"]["h4"] = {"path": "archive"}
        # Automatic recovery must not depend on a retry button.
        expect(root).to_have_attribute("data-ws-phase", "ready", timeout=15000)
        expect(page.locator("[data-ws-horizon=h4]")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("[data-ws-horizon=h4]")).not_to_contain_text("待核验")
        assert requests == ["h4"] and not errors
        browser.close()


@pytest.mark.parametrize("motion", ["reduce", "no-preference"])
def test_refresh_with_old_head_waits_for_matching_publication(motion):
    from playwright.sync_api import expect, sync_playwright
    from test_workspace_chart_zoom_browser import (
        BASE_URL,
        install_payloads,
        published_payloads,
        screenshot,
    )

    main, *_ = published_payloads()
    key = f"{BTC}|weekly|crypto_weekly"
    jobs, reads, errors = [], [], []

    def workspace(route):
        reads.append(route.request.url)
        if len(reads) == 1:
            route.fulfill(
                json={
                    **main,
                    "refreshing": True,
                    "refresh_view_key": key,
                    "refresh_job": {"job_id": "new-head", "status": "running", "progress": 42},
                }
            )
        else:
            # The published id is checked against both the receipt and the old head.
            main["snapshot_id"] = "new-version"
            main["published_views"][0]["snapshot_id"] = "new-version"
            route.fulfill(json=main)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion=motion)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("response", lambda r: errors.append(r.url) if r.status >= 400 else None)
        install_payloads(page)
        page.route("**/trading-workspace/opportunities?**", workspace)
        page.route("**/opportunities/refresh/new-head?**", lambda route: jobs.append(route))
        page.goto(BASE_URL + "/crypto?horizon=weekly", wait_until="domcontentloaded")
        root = page.locator(".tws-root")
        expect(root).to_have_attribute("data-ws-phase", "loading")
        expect(root).to_contain_text("42%")
        page.locator("[data-ws-chart-fold] > summary").click()
        expect(
            root.locator(
                "canvas, [data-ws-chart-model], [data-ws-reference], [data-ws-plan-action]"
            )
        ).to_have_count(0)
        expect(root).not_to_contain_text("旧版")
        assert len(jobs) == 1
        row = root.locator('[data-region="readings"] .tws-skeleton-row').first
        assert (row.evaluate("el=>getComputedStyle(el).animationName") == "none") == (
            motion == "reduce"
        )
        screenshot(page, f"updating-{motion}.png")
        jobs.pop().fulfill(
            json={
                "job_id": "new-head",
                "view_key": key,
                "status": "success",
                "snapshot_id": "new-version",
            }
        )
        expect(root).to_have_attribute("data-ws-phase", "ready")
        expect(root.locator("[data-ws-chart-canvas]")).to_be_visible()
        expect(root.locator(".tws-skeleton")).to_have_count(0)
        assert len(reads) == 2 and "&t=" in reads[1]
        assert not errors
        screenshot(page, f"updated-{motion}.png")
        browser.close()
