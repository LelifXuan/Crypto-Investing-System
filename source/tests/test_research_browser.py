"""Deterministic UI cases; synthetic facts are fixtures, never production seeds."""

import hashlib
import os
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_research_price import candle
from test_workbench_browser_contract import BASE_URL

from app.schemas.research import ResearchHistory, ResearchSeries
from app.schemas.research_price import ResearchPriceSnapshot
from app.services.research_chart import build_research_chart
from app.services.research_observations import changes as window_changes
from app.services.research_observations import price_window
from app.services.research_price import FORMULA_VERSION, analyze_history
from app.services.research_structure_observations import structural_retests
from app.services.research_technical import trend_systems


def expect_partial_vegas_trend(page):
    """Known daily EMA remains useful even with only 200 bars for VEGAS."""
    expect(page.locator(".research-context-main h2")).to_have_text(
        "日线多头主线；4H 顺主线时机 · 偏多"
    )
    matrix = page.locator('[data-research-asset="BTC"]')
    expect(matrix).to_contain_text("日线 EMA 多头排列，VEGAS — · VEGAS周期不足")
    expect(matrix).to_contain_text("4H EMA 多头排列，VEGAS — · VEGAS周期不足")


def open_research_evidence(page):
    """Open the secondary evidence card before exercising its nested controls."""
    toggle = page.locator('[data-research-disclosure="evidencePanel"]')
    expect(toggle).to_be_visible()
    if toggle.get_attribute("aria-expanded") != "true":
        toggle.click()
    expect(page.locator("#research-evidencePanel-body")).to_be_visible()
    # Current UI keeps raw values in one data disclosure; legacy component
    # tests restore their original inline values and have no jump button.
    jump = page.locator('#research-evidencePanel-body [data-research-jump="coverage"]')
    if jump.count():
        jump.click()
        expect(page.locator("#research-coverage-body")).to_be_visible()


def install_research(page, state):
    snapshots, charts, markets, histories = {}, {}, {}, {}
    now = datetime.now(timezone.utc)
    for product in ("SPOT", "SWAP"):
        views = []
        for asset in ("BTC", "ETH", "HYPE", "OKB"):
            for tf in ("1d", "4h"):
                series = ResearchSeries(asset=asset, product=product, timeframe=tf)
                stamp = int(now.timestamp() * 1000) // series.duration_ms * series.duration_ms
                count = state.get("history_count", 200)
                source = ResearchHistory(
                    series=series,
                    received_at=now,
                    source_url="https://www.okx.com/api/v5/market/history-candles",
                    candles=tuple(
                        candle(
                            i,
                            price=str(6000 - i)
                            if state.get("arrangement_reverse")
                            else str(100 + count - i)
                            if state.get("descending_four") and tf == "4h"
                            else str(Decimal("80") + Decimal(i) / 500)
                            if state.get("with_retest") and tf == "4h"
                            else None,
                        ).model_copy(update={"ts_open": stamp - (count - i) * series.duration_ms})
                        for i in range(count)
                    ),
                )
                if state.get("arrangement_pullback") and tf == "4h":
                    rows = list(source.candles)
                    value = rows[-1].close + Decimal(
                        60 if state.get("arrangement_reverse") else -60
                    )
                    rows[-1] = candle(count - 1, price=str(value)).model_copy(
                        update={"ts_open": rows[-1].ts_open}
                    )
                    source = source.model_copy(update={"candles": tuple(rows)})
                if state.get("with_retest") and tf == "4h":
                    from test_research_observations import episode

                    _, waves = episode(((111, 114, 109),))
                    rows = list(source.candles)
                    for i, bar in enumerate(waves):
                        index = count - len(waves) + i
                        rows[index] = bar.model_copy(update={"ts_open": rows[index].ts_open})
                    source = source.model_copy(update={"candles": tuple(rows)})
                if state.get("with_fib"):
                    from test_research_technical import swing_bars

                    waves = swing_bars()
                    rows = list(source.candles)
                    for i, bar in enumerate(waves):
                        rows[187 + i] = bar.model_copy(update={"ts_open": rows[187 + i].ts_open})
                    source = source.model_copy(update={"candles": tuple(rows)})
                sid = "research-price:" + hashlib.sha256(series.key.encode()).hexdigest()
                snap = ResearchPriceSnapshot(
                    snapshot_id=sid,
                    published_at=now,
                    history_document="a" * 64,
                    analysis=analyze_history(
                        source, now=now, formula_version=state.get("price_formula", FORMULA_VERSION)
                    ),
                )
                histories[sid] = source
                snapshots[sid] = snap.model_dump(mode="json")
                charts[sid] = build_research_chart(snap, source, 120).model_dump(mode="json")
                views.append(
                    {
                        "series": series.model_dump(mode="json"),
                        "snapshot": snapshots[sid],
                        "trend_systems": trend_systems(snap.analysis).model_dump(mode="json"),
                        "status": "ready",
                        "refresh": None,
                        **(
                            {"change_attempt_id": f"change:{product}:{asset}:{tf}"}
                            if state.get("with_changes")
                            else {}
                        ),
                    }
                )
        markets[product] = {"product": product, "generated_at": now.isoformat(), "prices": views}

    state["price_snapshots"] = snapshots
    state["price_markets"] = markets
    state["price_charts"] = charts
    state["price_histories"] = histories

    def route_api(route):
        url = urlsplit(route.request.url)
        path = unquote(url.path)
        if "/research/" not in path and "/refresh-jobs/" not in path:
            return fixture_api(route)
        state.setdefault("requests", []).append(path)
        if path.endswith("/research/plans"):
            route.fulfill(json={"items": [], "next_cursor": None})
        elif path.endswith("/workbench"):
            if state.get("price_failure"):
                route.abort("failed")
                return
            product = parse_qs(url.query).get("product", ["SPOT"])[0]
            payload = (
                {"product": product, "prices": []}
                if state.get("missing_prices")
                else markets[product]
            )
            if state.get("stale"):
                payload = {
                    **payload,
                    "prices": [
                        {
                            **v,
                            "status": "stale_revalidating",
                            "refresh": {
                                "job_id": "research-fixture-job",
                                "status": "running",
                                "phase": "fetching",
                                "progress": 30,
                            },
                        }
                        for v in payload["prices"]
                    ],
                }
            route.fulfill(json=payload)
        elif "/observations/" in path:
            if state.get("observations_failure"):
                route.abort("failed")
                return
            params = parse_qs(url.query)
            sid = params["snapshot_id"][0]
            snap = ResearchPriceSnapshot.model_validate(snapshots[sid])
            bars = list(histories[sid].candles)
            payload = {
                "schema_version": "research-snapshot-observations-v1",
                "snapshot_id": sid,
                "input_hash": snap.analysis.input_hash,
                "series": snap.analysis.series.model_dump(mode="json"),
                "as_of": params["as_of"][0],
                "price": price_window(snap.analysis, bars).model_dump(mode="json"),
                "retests": [
                    r.model_dump(mode="json") for r in structural_retests(snap.analysis, bars)
                ],
                "metrics": [],
                "fact_ids": [],
            }
            if state.get("window_oi") and snap.analysis.series.asset == "BTC":
                before, after = state["window_oi"]
                records = []
                end = snap.analysis.event_time_ms
                for index, value in enumerate((before, after)):
                    stamp = end - (0 if index else 14400000)
                    records.append(
                        {
                            "fact_id": f"fixture-window-oi:{index}",
                            "recorded_at": now.isoformat(),
                            "fact": {
                                "asset": "BTC",
                                "source": "coinglass",
                                "metric": "aggregate_oi_usd_4h",
                                "unit": "USD",
                                "formula_version": "coinglass-v4-reported-v1",
                                "event_time": datetime.fromtimestamp(
                                    stamp / 1000, timezone.utc
                                ).isoformat(),
                                "available_at": now.isoformat(),
                                "values": {"close": str(value)},
                                "metadata": {"scope": "provider_aggregate", "interval": "4h"},
                            },
                        }
                    )
                delta, percent = window_changes(Decimal(str(before)), Decimal(str(after)))
                payload["metrics"] = [
                    {
                        "slot": "oi",
                        "status": "paired",
                        "availability": "ready",
                        "before": records[0],
                        "after": records[1],
                        "delta": str(delta),
                        "percent_change": str(percent) if percent is not None else None,
                        "change_unit": "USD",
                        "publication_attempt_id": "research-attempt:fixture-window",
                        "observed_at": now.isoformat(),
                    }
                ]
            if params.get("include_horizons") == ["true"] and params.get("day_snapshot_id"):
                from app.services.research_horizons import weekly_context

                daily_id = params["day_snapshot_id"][0]
                daily = ResearchPriceSnapshot.model_validate(snapshots[daily_id])
                payload["weekly_context"] = weekly_context(
                    daily, histories[daily_id], closed_by_ms=snap.analysis.event_time_ms
                ).model_dump(mode="json")
            if state.get("wrong_observation_market"):
                payload["series"] = {**payload["series"], "asset": "WRONG"}
            if state.get("observation_transform"):
                payload = state["observation_transform"](payload)
            route.fulfill(json=payload)
        elif "/refresh-jobs/" in path:
            state["polls"] = state.get("polls", 0) + 1
            route.fulfill(
                json={
                    "job_id": "research-fixture-job",
                    "status": state.get("job", "running"),
                    "phase": "fetching",
                    "progress": 30,
                }
            )
        elif "/price-changes/" in path:
            if state.get("changes_failure"):
                route.abort("failed")
                return
            identifier = path.rsplit("/", 1)[-1]
            _, product, asset, tf = identifier.split(":")
            snap = next(
                v["snapshot"]
                for v in markets[product]["prices"]
                if v["series"]["asset"] == asset and v["series"]["timeframe"] == tf
            )
            route.fulfill(
                json={
                    "attempt_id": identifier,
                    "series": snap["analysis"]["series"],
                    "to_snapshot_id": snap["snapshot_id"],
                    "from_snapshot_id": "fixture-old",
                    "observed_at": now.isoformat(),
                    "kind": "new_closed_bars" if tf == "4h" else "history_revision",
                    "new_closed_bars": 1 if tf == "4h" else 0,
                    "revised_overlap_bars": 0 if tf == "4h" else 1,
                    "before_close": "298",
                    "after_close": "299",
                    "percent_change": "0.33557",
                    "trend_before": "mixed",
                    "trend_after": snap["analysis"]["trend"],
                    "levels": [],
                    "notes": [],
                    "overlap_bars": 199,
                    "added_older_bars": 0,
                    "removed_bars": 0,
                    "from_close_ms": snap["analysis"]["event_time_ms"] - 14400000,
                    "to_close_ms": snap["analysis"]["event_time_ms"],
                }
            )
        elif "/source-attempts/" in path:
            identifier = path.split("/source-attempts/")[1].split("/")[0]
            asset = identifier.split(":")[-1]
            if "/documents/" in path:
                route.fulfill(
                    json={
                        "attempt_id": identifier,
                        "body_sha256": path.rsplit("/", 1)[-1],
                        "byte_length": 500,
                        "character_offset": 0,
                        "next_offset": None,
                        "text": "<script>window.untrustedSourceExecuted=true</script>"
                        " raw fixture body",
                    }
                )
            elif path.endswith("/verify"):
                if state.get("audit_verify_failure"):
                    route.abort("failed")
                    return
                route.fulfill(
                    json={
                        "attempt_id": identifier,
                        "network_used": False,
                        "matched": True,
                        "parsed_facts": 1,
                        "referenced_documents": 1,
                    }
                )
            else:
                route.fulfill(
                    json={
                        "attempt_id": identifier,
                        "source": "validatorqueue" if asset == "ETH" else "hyperliquid",
                        "checked_at": now.isoformat(),
                        "recorded_at": now.isoformat(),
                        "status": "ready",
                        "fact_ids": ["fixture-public-fact"],
                        "input_document": "a" * 64,
                        "documents": [
                            {
                                "request_body": {},
                                "received_at": now.isoformat(),
                                "status_code": 200,
                                "source_url": "https://www.validatorqueue.com/",
                                "body_sha256": "b" * 64,
                            }
                        ],
                    }
                )
        elif "/classic-models/" in path or "/macro-release-context/" in path:
            route.fulfill(body="null", content_type="application/json")
        elif path.endswith("/chart"):
            sid = path.split("/")[-2]
            params = parse_qs(url.query)
            selection = (
                tuple(params[key][0] for key in ("fib_a", "fib_b", "fib_c") if key in params)
                or None
            )
            try:
                result = build_research_chart(
                    ResearchPriceSnapshot.model_validate(snapshots[sid]),
                    histories[sid],
                    int(params.get("limit", [120])[0]),
                    selection,
                )
                route.fulfill(json=result.model_dump(mode="json"))
            except ValueError:
                route.fulfill(
                    status=422, json={"detail": "fibonacci_anchor_order_or_geometry_invalid"}
                )
        elif "/liquidity/" in path:
            asset = path.split("/liquidity/")[1].split("/")[0]
            product = parse_qs(url.query).get("product", ["SPOT"])[0]
            cutoff = parse_qs(url.query).get("as_of", [now.isoformat()])[0]
            route.fulfill(
                json={
                    "asset": asset,
                    "product": product,
                    "instrument_id": f"{asset}-USDT" + ("-SWAP" if product == "SWAP" else ""),
                    "as_of": cutoff,
                    "sources": [
                        {
                            "kind": kind,
                            "status": "source_unavailable",
                            "record": None,
                            "checked_at": None,
                            "error_code": None,
                            "attempt_id": None,
                        }
                        for kind in ["book", "trades"]
                    ],
                    "persistence": {
                        "formula_version": "sampled_book_visibility_v1",
                        "status": "insufficient_samples",
                        "calculated_at": cutoff,
                        "sample_fact_ids": [],
                        "observations": [],
                        "sample_count": 0,
                        "first_event_at": None,
                        "last_event_at": None,
                        "levels": [],
                        "interpretation": (
                            "sampled_visibility_not_same_order_lifetime_or_support_confirmation"
                        ),
                    },
                    "refresh_job_id": None,
                    "decision_use": "descriptive_only_not_entry_permission",
                }
            )
        elif "/coinglass/" in path:
            asset = path.rsplit("/", 1)[-1]
            if state.get("wrong_asset"):
                asset = "WRONG"
            route.fulfill(
                json={
                    "asset": asset,
                    "configured": False,
                    "sources": [
                        {
                            "metric": k,
                            "status": "source_unavailable",
                            "error_code": "coinglass_api_key_missing",
                        }
                        for k in ("oi", "funding", "liquidation", "etf", "vesting")
                    ],
                }
            )
        elif "/evidence/" in path:
            route.fulfill(
                json={
                    "asset": path.rsplit("/", 1)[-1],
                    "status": "source_unavailable",
                    "records": [],
                    **(
                        {"source_attempt_id": f"public:{path.rsplit('/', 1)[-1]}"}
                        if state.get("with_audit")
                        else {}
                    ),
                }
            )
        else:
            route.fulfill(json={"jobs": []})

    page.route("**/api/v1/**", route_api)


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_research_layout_chart_and_asset_scoping(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        state, errors = {}, []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_research(page, state)
        page.goto(f"{BASE_URL}/research-page")
        chart = page.locator("#research-candle-chart")
        expect(chart).to_have_attribute("data-snapshot-id", re.compile(r"research-price:.*"))
        first = chart.get_attribute("data-snapshot-id")
        expect(page.locator("#research-coverage-body")).to_be_hidden()
        expect(page.locator("#research-coverage")).to_contain_text("暂无可展示的资金与供需观测")
        expect_partial_vegas_trend(page)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator('.research-segment [aria-pressed="true"]').first.evaluate(
            "e=>getComputedStyle(e).backgroundColor"
        ) != page.locator('.research-segment [aria-pressed="false"]').first.evaluate(
            "e=>getComputedStyle(e).backgroundColor"
        )
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 4H")
        expect(chart).not_to_have_attribute("data-snapshot-id", first)
        expect(page.locator("#research-evidence")).to_contain_text("ETH 相关证据")
        expect(page.locator("#research-evidence")).not_to_contain_text("BTC 相关证据")
        page.locator('[data-timeframe="1d"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 日线")
        for name in ("vegas", "structureDetails", "provenance"):
            expect(page.locator(f'[data-research-disclosure="{name}"]')).to_have_count(0)
        expect(page.locator("#research-fibonacci")).to_be_attached()
        expect(page.locator("#research-plans")).to_have_count(0)
        if width == 2560:
            assert (
                page.locator(".research-hypothesis .research-fact-row").first.evaluate(
                    "e=>e.getBoundingClientRect().height"
                )
                < 100
            )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        output = Path(
            os.getenv("RESEARCH_SCREENSHOT_DIR", "../reports/crypto-upgrade-20261019/u4-browser")
        )
        output.mkdir(parents=True, exist_ok=True)
        page.evaluate("window.scrollTo(0,0)")
        page.screenshot(path=str(output / f"research-{width}x{height}.png"), full_page=True)
        assert errors == []
        browser.close()


def test_research_asset_entry_coverage_commands_and_reference_navigation():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1600})
        state, errors = {}, []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_research(page, state)
        page.goto(BASE_URL + "/research-page")
        page.wait_for_url("**/research-page")
        expect_partial_vegas_trend(page)
        expect(page.locator("#reference-tools-body")).to_be_hidden()
        page.get_by_role("button", name="查看证据覆盖", exact=True).click()
        page.wait_for_url("**/research-page#coverage")
        expect(page.locator("#research-coverage-body")).to_be_visible()
        expect(page.locator('[data-coverage="liquidity_book"]')).to_contain_text("缺少观测")
        expect(page.locator('[data-coverage="liquidity_trades"]')).to_contain_text("缺少观测")
        assert page.locator("#research-coverage-title").evaluate("e=>e===document.activeElement")
        page.keyboard.press("Control+k")
        dialog = page.get_by_role("dialog", name="工作台命令")
        expect(dialog).to_be_visible()
        # Automatic reading retired the maintenance command. Evidence
        # navigation remains available in the mounted page's command scope.
        expect(dialog.get_by_role("option")).to_have_count(1)
        expect(dialog.get_by_role("option")).to_contain_text("查看研究证据覆盖")
        assert page.locator('[data-research-jump="readings"]').count() == 0
        page.keyboard.press("Escape")
        page.get_by_role("button", name="展开配置与参考", exact=True).click()
        page.get_by_role("link", name="知识百科", exact=True).click()
        page.wait_for_url("**/knowledge-page")
        expect(page.locator(".knowledge-hero")).to_be_visible()
        page.keyboard.press("Control+k")
        expect(dialog).to_be_hidden()
        page.get_by_role("link", name="研究工作台", exact=True).click()
        expect_partial_vegas_trend(page)
        page.keyboard.press("Control+k")
        expect(dialog.get_by_role("option")).to_have_count(1)
        expect(dialog.get_by_role("option")).to_contain_text("查看研究证据覆盖")
        page.keyboard.press("Escape")
        assert not errors
        browser.close()


def test_research_price_read_failure_preserves_last_known_without_current_claim():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {}
        install_research(page, state)
        page.goto(f"{BASE_URL}/research-page")
        expect_partial_vegas_trend(page)
        state["price_failure"] = True
        # Visibility resume re-reads, exercising the same lifecycle as returning to a tab.
        page.evaluate(
            "Object.defineProperty(document,'hidden',{configurable:true,value:true});"
            "document.dispatchEvent(new Event('visibilitychange'))"
        )
        page.evaluate(
            "Object.defineProperty(document,'hidden',{configurable:true,value:false});"
            "document.dispatchEvent(new Event('visibilitychange'))"
        )
        expect(page.locator("#research-context")).to_contain_text("当前保留上次研究证据")
        expect(page.locator(".research-source-line")).to_contain_text("最新收盘")
        expect(page.locator("#research-matrix")).to_contain_text("使用上次证据")
        expect(page.locator("[data-research-horizon]")).to_have_count(3)
        assert page.locator("[data-research-horizon] header b").all_text_contents() == ["—"] * 3
        state["price_failure"] = False
        page.evaluate(
            "Object.defineProperty(document,'hidden',{configurable:true,value:true});"
            "document.dispatchEvent(new Event('visibilitychange'))"
        )
        page.evaluate(
            "Object.defineProperty(document,'hidden',{configurable:true,value:false});"
            "document.dispatchEvent(new Event('visibilitychange'))"
        )
        expect_partial_vegas_trend(page)
        browser.close()


def test_research_quick_switch_stale_and_spa_exit_stop_polling():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        state, errors = {"stale": True}, []
        install_research(page, state)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{BASE_URL}/research-page")
        expect(page.locator(".research-availability-note")).to_be_visible()
        expect(page.locator("[data-research-horizon]")).to_have_count(3)
        assert page.locator("[data-research-horizon] header b").all_text_contents() == ["—"] * 3
        for asset in ("ETH", "HYPE", "BTC", "OKB", "ETH", "HYPE"):
            page.locator(f'[data-research-asset="{asset}"]').click()
        expect(page.locator(".research-chart-head h2")).to_have_text("HYPE · 4H")
        expect(page.locator("#research-evidence")).to_contain_text("HYPE 相关证据")
        page.locator('[data-product="SWAP"]').click()
        expect(page.locator(".research-source-line")).to_contain_text("SWAP")
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-snapshot-id", re.compile(r"research-price:.*")
        )
        page.locator('[data-shell-action="toggle-tools"]').click()
        page.locator('.app-sidebar [data-page-link="knowledge-base"]').click()
        expect(page.locator(".knowledge-workspace")).to_be_visible()
        before = len(state["requests"])
        page.clock.fast_forward(120000)
        page.wait_for_timeout(100)
        assert len(state["requests"]) == before
        assert errors == []
        browser.close()


def test_scope_url_tracks_controls_and_survives_reload_and_back():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_research(page, {})
        page.goto(
            f"{BASE_URL}/research-page?asset=BTC&product=SPOT&timeframe=1d&keep=scope#coverage"
        )
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-snapshot-id", re.compile(r"research-price:.*")
        )
        length = page.evaluate("history.length")
        page.evaluate(
            "history.replaceState({...history.state,scopeMarker:'retained'},'',location.href)"
        )
        page.locator('[data-timeframe="4h"]').click()
        assert parse_qs(urlsplit(page.url).query)["timeframe"] == ["4h"]
        page.locator('[data-research-asset="ETH"]').click()
        page.locator('[data-product="SWAP"]').click()
        expected = {"asset": ["ETH"], "product": ["SWAP"], "timeframe": ["4h"], "keep": ["scope"]}
        assert parse_qs(urlsplit(page.url).query) == expected
        assert urlsplit(page.url).fragment == "coverage"
        assert page.evaluate("history.length") == length
        assert page.evaluate("history.state.scopeMarker") == "retained"
        page.reload()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 4H")
        expect(page.locator('[data-product="SWAP"]')).to_have_attribute("aria-pressed", "true")
        page.locator('.research-workbench [data-page-link="monitoring-overview"]').click()
        expect(page.locator(".macro-home-groups")).to_be_visible()
        page.go_back()
        expect(page.locator(".research-chart-head h2")).to_have_text("ETH · 4H")
        expect(page.locator('[data-product="SWAP"]')).to_have_attribute("aria-pressed", "true")
        assert parse_qs(urlsplit(page.url).query) == expected
        browser.close()


def test_wrong_asset_response_is_rejected_without_infinite_reading_state():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_research(page, {"wrong_asset": True})
        page.goto(f"{BASE_URL}/research-page")
        expect(page.locator("#research-evidence")).to_contain_text("来源暂不可读")
        expect(page.locator("#research-evidence")).not_to_contain_text("正在读取来源状态")
        browser.close()


def test_simultaneous_source_failures_settle_without_hiding_price_evidence():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_research(page, {})
        page.route("**/api/v1/research/coinglass/**", lambda route: route.abort("failed"))
        page.route("**/api/v1/research/evidence/**", lambda route: route.abort("failed"))
        page.goto(f"{BASE_URL}/research-page")
        expect(page.locator("#research-evidence")).to_contain_text("来源暂不可读")
        expect(page.locator("#research-evidence")).not_to_contain_text("正在读取来源状态")
        expect_partial_vegas_trend(page)
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-snapshot-id", re.compile(r"research-price:.*")
        )
        page.get_by_role("button", name="查看证据覆盖", exact=True).click()
        expect(page.locator('[data-coverage="oi"]')).to_contain_text("读取状态失败")
        expect(page.locator('[data-coverage="price_4h"]')).to_contain_text("已有发布 / 事实")
        browser.close()
