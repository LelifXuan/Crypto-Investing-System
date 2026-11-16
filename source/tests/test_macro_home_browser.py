"""Macro-first user flows through Playwright; synthetic data, owned backend."""

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL, capture_workbench


def macro():
    return dict(
        snapshot_at="2026-10-25T12:00:00Z",
        freshness_state="fresh",
        layers=[
            dict(
                layer_key="rates_policy",
                summary="利率与政策当前为中性。",
                indicators=[
                    dict(
                        indicator_key="effr",
                        value_num="4.25",
                        unit="%",
                        status="ok",
                        observation_ts="2026-10-25T10:00:00Z",
                        source_provider="FRED",
                    ),
                ],
            ),
            dict(
                layer_key="cross_asset_confirmation",
                indicators=[
                    dict(
                        indicator_key="dxy",
                        value_num="103.25",
                        status="ok",
                        unit="指数",
                        observation_ts="2026-10-25T10:00:00Z",
                        source_provider="fixture",
                    ),
                ],
            ),
        ],
    )


def test_published_market_quotes_replace_missing_or_wrong_basket_without_direction():
    state = {"macro": macro()}
    state["macro"]["layers"][1]["indicators"][0].update(
        value_num="121.3202",
        source_provider="fred",
        direction="bearish",
        is_scored=True,
    )
    state["macro"]["market_observations"] = [
        dict(
            indicator_key="dxy",
            value_num="102.2136",
            unit="index",
            source_provider="sina_forex",
            source_ref="sina_forex:DINIW",
            source_product="DINIW",
            status="ok",
            is_scored=False,
            time_basis="报价时间",
            observation_ts="2026-10-29T05:59:50Z",
        ),
        dict(
            indicator_key="gold",
            value_num="4036.123456789123456789",
            unit="USDT",
            source_provider="gateio",
            source_ref="gateio:XAUT_USDT:1d",
            source_product="XAUT/USDT · 日线",
            status="ok",
            is_scored=False,
            time_basis="日K起点",
            observation_ts="2026-10-29T00:00:00Z",
        ),
    ]
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        install_home(page, state)
        page.goto(BASE_URL + "/monitoring-page", wait_until="domcontentloaded")
        market = page.locator("#macro-home-market")
        expect(market.locator('[data-macro-key="dxy"] .reading-number')).to_have_text("102.21")
        expect(market.locator('[data-macro-key="gold"] .reading-number')).to_have_text("4,036.12")
        expect(market).to_contain_text("新浪财经 · DINIW")
        expect(market).to_contain_text("Gate.io · XAUT/USDT")
        expect(market).to_contain_text("日K起点 2026-10-29 00:00 UTC")
        assert "121.32" not in market.inner_text()
        assert set(
            market.locator('[data-macro-key="dxy"], [data-macro-key="gold"]').evaluate_all(
                "els=>els.map(e=>e.dataset.tone)"
            )
        ) == {"unknown"}
        expect(market.locator("details, summary")).to_have_count(0)
        expect(market).not_to_contain_text("与黄金配置页共用")
        state["macro"]["market_observations"][1].update(value_num=None, status="missing")
        wake_reader(page)
        expect(market.locator('[data-macro-key="gold"]')).to_contain_text("上次证据")
        expect(market.locator('[data-macro-key="gold"] .reading-number')).to_have_text("4,036.12")
        assert not errors
        assert not any("/gold/" in url for url in state["requests"])
        capture_workbench(page, "macro-market-published-quotes")
        browser.close()


def install_home(page, state):
    def route_api(route):
        url = route.request.url
        state.setdefault("requests", []).append(url)
        if "/monitoring/macro-overview" in url:
            state["macro_reads"] = state.get("macro_reads", 0) + 1
            if state.get("fail"):
                route.fulfill(status=503, json={"detail": "owned-source-unavailable"})
            else:
                versions = state.get("macro_versions")
                value = (
                    versions[min(state["macro_reads"] - 1, len(versions) - 1)]
                    if versions
                    else state.get("macro", macro())
                )
                route.fulfill(json=value)
        elif "/research/market-overview" in url:
            if state.get("asset_fail"):
                route.fulfill(status=503, json={"detail": "owned daily unavailable"})
            elif state.get("hold_assets"):
                state["assets_route"] = route
            else:
                route.fulfill(
                    json=state.get(
                        "assets",
                        {
                            "observations": [
                                dict(
                                    asset="BTC",
                                    close="90000.12345678",
                                    change_percent="-1.25",
                                    bar_close_ms=1792886400000,
                                    status="stale",
                                )
                            ]
                        },
                    )
                )
        elif "/precompute/hint" in url:
            state["hint_payload"] = route.request.post_data_json
            if state.get("hold_hint"):
                state["hint_route"] = route
            else:
                route.fulfill(json={"status": "disabled", "queued_keys": []})
        elif "/precompute/tasks/" in url:
            state["polls"] = state.get("polls", 0) + 1
            route.fulfill(json={"status": state.get("task_status", "queued")})
        else:
            fixture_api(route)

    page.route("**/api/v1/**", route_api)


def test_home_colors_preserve_published_macro_meaning_without_inventing_direction():
    payload = macro()
    rates, cross = payload["layers"]
    rates["bias"] = "偏空"
    rates["indicators"][0].update(direction="bearish", is_scored=True)
    rates["indicators"].append(
        dict(indicator_key="us02y_yield", value_num="4.65", direction="bullish", is_scored=False)
    )
    rates["indicators"].append(
        dict(
            indicator_key="us10y_yield",
            value_num="4.96",
            unit="%",
            source_provider="fred",
            observation_ts="2026-10-22T00:00:00Z",
            tooltip="US 10Y Treasury Yield",
            insight="美国10年期国债收益率是长期利率的重要参考。",
        )
    )
    cross["bias"] = "偏空"
    cross["indicators"][0].update(direction="bearish", is_scored=True)
    cross["indicators"].extend(
        [
            dict(indicator_key="vix", value_num="19.03", tooltip="VIX", source_provider="fred"),
            dict(
                indicator_key="qqq",
                value_num="29021.55",
                tooltip="QQQ",
                source_provider="gateio_rwa",
            ),
            dict(
                indicator_key="spy", value_num="7610", tooltip="SPY", source_provider="gateio_rwa"
            ),
        ]
    )
    payload["layers"].extend(
        [
            dict(
                layer_key="inflation",
                bias="偏多",
                indicators=[dict(indicator_key="cpi_yoy", value_num=None, direction="bullish")],
            ),
            dict(
                layer_key="liquidity_credit",
                bias="偏多",
                indicators=[dict(indicator_key="fed_balance_sheet", value_num="100")],
            ),
            dict(
                layer_key="fed_operations",
                bias="偏空",
                indicators=[dict(indicator_key="tga", value_num="200")],
            ),
            dict(
                layer_key="growth_labor",
                bias="constructor",
                indicators=[
                    dict(indicator_key="nfp", value_num="29", direction="__proto__", is_scored=True)
                ],
            ),
        ]
    )
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_home(page, {"macro": payload})
        page.goto(BASE_URL + "/monitoring-page")
        rates_card = page.locator('[data-home-group="rates_policy"]')
        expect(rates_card).to_have_attribute("data-tone", "bearish")
        expect(rates_card.locator('[data-macro-key="effr"]').first).to_have_attribute(
            "data-tone", "bearish"
        )
        # A readable, unscored value must not borrow its parent or stale metadata.
        expect(rates_card.locator('[data-macro-key="us02y_yield"]').first).to_have_attribute(
            "data-tone", "unknown"
        )
        expect(page.locator('[data-home-group="inflation"]')).to_have_attribute(
            "data-tone", "unknown"
        )
        expect(page.locator('[data-home-group="growth_labor"]')).to_have_attribute(
            "data-tone", "unknown"
        )
        expect(
            page.locator('[data-home-group="growth_labor"] [data-macro-key="nfp"]').first
        ).to_have_attribute("data-tone", "unknown")
        expect(page.locator('[data-home-group="liquidity_credit"]')).to_have_attribute(
            "data-tone", "mixed"
        )
        expect(page.locator('[data-home-group="liquidity_credit"]')).to_have_attribute(
            "aria-label", "流动性与信用，宏观背景：分化"
        )
        expect(
            page.locator(".macro-home-bias, .macro-home-impact, .macro-home-explanation")
        ).to_have_count(0)
        # DXY's macro impact says nothing about whether the index price rose.
        macro_dxy = page.locator('[data-home-group] [data-macro-key="dxy"]').first
        market_dxy = page.locator('#macro-home-market [data-macro-key="dxy"]')
        expect(macro_dxy).to_have_attribute("data-tone", "bearish")
        expect(market_dxy).to_have_attribute("data-tone", "unknown")
        market = page.locator("#macro-home-market")
        expect(market.locator("details, summary, p")).to_have_count(0)
        for text in ("来源与解释", "US 10Y Treasury Yield", "长期利率的重要参考", "QQQ", "SPY"):
            expect(market).not_to_contain_text(text)
        treasury = market.locator('[data-macro-key="us10y_yield"]')
        expect(treasury).to_contain_text("4.96%")
        expect(treasury).to_contain_text("2026-10-22 00:00 UTC")
        expect(treasury).to_contain_text("FRED")
        expect(market).to_contain_text("Gate.io 指数代理")
        for details in page.locator("[data-home-group] details").all():
            details.evaluate("el=>el.open=true")
        expect(page.locator(".macro-home-observation details")).to_have_count(0)
        capture_workbench(page, "macro-home-professional-readings")
        assert macro_dxy.locator(".reading-number").evaluate("e=>getComputedStyle(e).color") != (
            market_dxy.locator(".reading-number").evaluate("e=>getComputedStyle(e).color")
        )
        browser.close()


def test_home_expansion_stays_inside_equal_cards_and_update_keeps_reading_position():
    payload = macro()
    payload["layers"].append(
        dict(
            layer_key="inflation",
            bias="偏多",
            indicators=[
                dict(
                    indicator_key=key,
                    value_num="3.25",
                    status="ok",
                    unit="%",
                    direction="bullish",
                    source_provider="fixture",
                    tooltip="同一来源的实际指标解释。",
                    observation_ts="2026-09-01T00:00:00Z",
                )
                for key in ["cpi_yoy", "core_cpi_yoy"] + [f"inflation-extra-{i}" for i in range(20)]
            ],
        )
    )
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        state = {"macro": payload}
        install_home(page, state)
        page.goto(BASE_URL + "/monitoring-page")
        expect(
            page.locator('[data-home-group="inflation"] [data-macro-key="cpi_yoy"]').first
        ).to_contain_text("3.25")
        page.wait_for_function("!document.body.classList.contains('is-page-loading')")

        def geometry():
            return page.locator("[data-home-group]").evaluate_all(
                "els=>els.map(e=>({top:e.getBoundingClientRect().top,"
                "height:e.getBoundingClientRect().height}))"
            )

        before = geometry()
        assert len({row["height"] for row in before}) == 1 and before[0]["height"] <= 600
        below = page.locator("#macro-home-market").bounding_box()["y"]
        page.locator('[data-home-group="inflation"] [data-macro-details="group"] > summary').click()
        assert geometry() == before
        assert page.locator("#macro-home-market").bounding_box()["y"] == below
        body = page.get_by_role("region", name="通胀与价格指标", exact=True)
        body.focus()
        page.keyboard.press("End")
        page.wait_for_function(
            "(() => { const e=document.querySelector('[data-home-group=inflation] "
            ".macro-home-card-body'); return e.scrollTop>0 && "
            "Math.abs(e.scrollTop+e.clientHeight-e.scrollHeight)<1; })()"
        )
        position = body.evaluate("e=>e.scrollTop")
        assert body.evaluate("e=>e.scrollHeight>e.clientHeight")
        state["macro"] = {
            **payload,
            "layers": [
                {
                    **layer,
                    "indicators": [{**item, "value_num": "3.50"} for item in layer["indicators"]],
                }
                for layer in payload["layers"]
            ],
        }
        wake_reader(page)
        expect(
            page.locator('[data-home-group="inflation"] [data-macro-key="cpi_yoy"]').first
        ).to_contain_text("3.5")
        expect(body).to_be_focused()
        expect(
            page.locator('[data-home-group="inflation"] [data-macro-details="group"]')
        ).to_have_attribute("open", "")
        assert abs(body.evaluate("e=>e.scrollTop") - position) < 1
        assert geometry() == before
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        browser.close()


def test_home_daily_change_colors_distinguish_gains_losses_zero_and_missing():
    rows = [
        dict(asset=asset, close=price, change_percent=change, status="ready")
        for asset, price, change in [
            ("BTC", "90000", "1.25"),
            ("ETH", "3000", "-2.35"),
            ("HYPE", "40", "0"),
            ("OKB", None, None),
        ]
    ]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"assets": {"observations": rows}}
        install_home(page, state)
        page.goto(BASE_URL + "/monitoring-page")
        for asset, tone, value in [
            ("BTC", "bullish", "+1.25%"),
            ("ETH", "bearish", "-2.35%"),
            ("HYPE", "neutral", "0%"),
        ]:
            change = page.locator(f'.macro-home-asset[href*="asset={asset}"] .macro-home-change')
            expect(change).to_have_attribute("data-tone", tone)
            expect(change).to_have_text(value)
        missing = page.locator('.macro-home-asset[href*="asset=OKB"]')
        expect(missing).to_contain_text("日线观测待更新")
        expect(missing.locator(".macro-home-change")).to_have_count(0)
        rows[2]["change_percent"] = "-0.00001"
        wake_reader(page)
        tiny = page.locator('.macro-home-asset[href*="asset=HYPE"] .macro-home-change')
        expect(tiny).to_have_attribute("data-tone", "bearish")
        expect(tiny).to_have_text("-0.00001%")
        rows[2]["change_percent"] = "0E-8"
        wake_reader(page)
        expect(tiny).to_have_attribute("data-tone", "neutral")
        expect(tiny).to_have_text("0%")
        browser.close()


def test_home_macro_renders_before_assets_and_does_not_load_other_verdicts():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors, state = [], {"hold_assets": True}
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_home(page, state)
        response = page.goto(BASE_URL + "/", wait_until="domcontentloaded")
        assert response.status == 200 and page.url.endswith("/monitoring-page")
        expect(page.locator('[data-macro-key="effr"]').first).to_contain_text("4.25")
        expect(page.locator('[data-macro-key="us02y_yield"]').first).to_contain_text("尚无有效观测")
        expect(page.get_by_role("heading", name="近期事件", exact=True)).to_have_count(0)
        expect(page.locator("#macro-home-events")).to_have_count(0)
        expect(page.locator('.app-sidebar [data-page-link="macro-calendar"]')).to_be_visible()
        assert len(page.locator("[data-home-group]").all()) == 5
        forbidden = [
            "/macro/calendar",
            # P1-2 (2026-11-16)：跨页核验摘要改为本页读取 /monitoring/dashboard
            # （本页自身契约，不再是 other verdicts）；仍禁止强制刷新。
            "/monitoring/dashboard/refresh",
            "/research/workbench",
            "/btc-derivatives/",
            "/strategy/",
            "/analysis/",
            "/structure/",
            "reference-divergence",
            "/execution/",
        ]
        page.wait_for_timeout(1300)  # Give idle callbacks a chance to run.
        assert not any(token in url for url in state["requests"] for token in forbidden)
        assert page.locator("#monitoring-terminal-summary").count() == 0
        assert page.locator("#reference-tools-body").is_hidden()
        state["assets_route"].fulfill(json={"observations": []})
        expect(page.locator(".macro-home-assets")).to_be_visible()
        expect(page.locator('.app-sidebar [data-page-link="market-analysis"]')).to_be_visible()
        expect(page.locator('.app-sidebar [data-page-link="market-structure"]')).to_be_visible()
        capture_workbench(page, "macro-home-2560x1440")
        assert not errors and page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()


def test_home_link_context_back_forward_and_folded_tools():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {}
        install_home(page, state)
        page.goto(BASE_URL + "/monitoring-page")
        expect(page.locator(".macro-home-assets")).to_contain_text("BTC")
        page.locator('.macro-home-asset[href*="asset=ETH"]').click()
        expect(page.locator(".research-workbench")).to_be_visible()
        expect(page.locator('[data-product="SPOT"]')).to_have_attribute("aria-pressed", "true")
        expect(page.locator('[data-timeframe="1d"]')).to_have_attribute("aria-pressed", "true")
        expect(page.locator("[data-research-exit-gap]")).to_contain_text("未提供独立目标位")
        assert "asset=ETH" in page.url and "product=SPOT" in page.url
        expect(page.locator('[data-research-asset="ETH"]')).to_have_attribute(
            "aria-pressed", "true"
        )
        for selector in (
            "[data-research-strategy]",
            "[data-research-jump=readings]",
            "[data-source-audit]",
            "[data-strategy-dialog]",
            "[data-reading-save]",
        ):
            assert page.locator(selector).count() == 0
        page.go_back()
        expect(page.locator(".macro-home-page")).to_be_visible()
        page.go_forward()
        expect(page.locator(".research-workbench")).to_be_visible()
        page.locator('[data-shell-action="toggle-tools"]').click()
        expect(page.locator('.app-sidebar [data-page-link="gold-allocation"]')).to_be_visible()
        expect(page.locator('.app-sidebar [data-page-link="ashare-etf"]')).to_be_visible()
        expect(page.locator('.app-sidebar [data-page-link="knowledge-base"]')).to_be_visible()
        browser.close()


def test_home_lkg_and_missing_scoring_do_not_erase_real_observations():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"macro": {**macro(), "status": "unavailable", "total_score": None}}
        install_home(page, state)
        page.goto(BASE_URL + "/monitoring-page")
        expect(page.locator('[data-macro-key="effr"]').first).to_contain_text("4.25")
        state["fail"] = True
        wake_reader(page)
        expect(page.locator("#macro-home-status")).to_contain_text("保留上次观测")
        expect(page.locator('[data-macro-key="effr"]').first).to_contain_text("4.25")
        expect(page.locator("#monitoring-refresh")).to_have_count(0)
        capture_workbench(page, "macro-home-retained-on-failure")
        browser.close()


def test_repeated_automatic_read_failures_have_one_notice_and_recovery_clears_it():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {}
        install_home(page, state)
        page.goto(BASE_URL + "/monitoring-page")
        expect(page.locator(".macro-home-asset")).to_have_count(4)
        state.update(asset_fail=True)
        for _ in range(2):
            wake_reader(page)
            expect(page.locator(".macro-home-read-notice")).to_have_count(1)
            expect(page.locator('[data-macro-key="effr"]').first).to_contain_text("4.25")
        assert not any("/macro/calendar" in url for url in state["requests"])
        state.update(asset_fail=False)
        wake_reader(page)
        expect(page.locator(".macro-home-read-notice")).to_have_count(0)
        expect(page.locator(".macro-home-asset")).to_have_count(4)
        browser.close()


def test_leaving_home_cancels_macro_task_polling():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"macro": {**macro(), "freshness_state": "stale", "refresh_task_key": "macro-home"}}
        install_home(page, state)
        page.goto(BASE_URL + "/monitoring-page")
        expect(page.locator("#macro-home-status")).to_contain_text("正在更新")
        page.locator('.app-sidebar [data-page-link="market-events"]').click()
        expect(page.locator(".events-feed-shell")).to_be_visible()
        count = state.get("polls", 0)
        page.wait_for_timeout(1300)
        assert state.get("polls", 0) == count
        browser.close()


def test_home_all_reads_fail_explicitly_and_macro_survives_asset_failure():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"fail": True, "asset_fail": True}
        install_home(page, state)
        page.goto(BASE_URL + "/monitoring-page")
        expect(page.locator("#macro-home-status")).to_contain_text("暂不可读")
        expect(page.locator("#macro-home-assets")).to_contain_text("暂不可读")
        expect(page.locator("#macro-home-assets .macro-home-asset")).to_have_count(4)
        expect(page.locator("#macro-home-assets")).not_to_contain_text("0.00")
        expect(page.locator("[data-home-group]")).to_have_count(5)
        state["fail"] = False
        wake_reader(page)
        expect(page.locator('[data-macro-key="effr"]').first).to_contain_text("4.25")
        expect(page.locator("#macro-home-assets")).to_contain_text("暂不可读")
        assert "hint_payload" not in state
        capture_workbench(page, "macro-home-independent-failures")
        page.locator('.macro-home-asset[href*="asset=ETH"]').click()
        expect(page.locator(".research-workbench")).to_be_visible()
        expect(page.locator('[data-research-asset="ETH"]')).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(page.locator('[data-product="SPOT"]')).to_have_attribute("aria-pressed", "true")
        expect(page.locator('[data-timeframe="1d"]')).to_have_attribute("aria-pressed", "true")
        assert "asset=ETH" in page.url and "product=SPOT" in page.url
        browser.close()


def test_home_completed_macro_job_bypasses_cache_and_preserves_other_groups():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        old = {**macro(), "freshness_state": "stale", "refresh_task_key": "macro-stable"}
        new = macro()
        new["snapshot_at"] = "2026-10-26T10:00:00Z"
        new["layers"][0]["indicators"][0]["value_num"] = "4.50"
        state = {"macro_versions": [old, new], "task_status": "completed"}
        install_home(page, state)
        page.goto(BASE_URL + "/monitoring-page")
        expect(page.locator('[data-macro-key="effr"]').first).to_contain_text("4.5")
        expect(page.locator('[data-macro-key="dxy"]').first).to_contain_text("103.25")
        expect(page.locator("#monitoring-topbar")).to_contain_text("2026-10-26 10:00 UTC")
        assert state["macro_reads"] == 2 and state["polls"] == 1
        browser.close()


def test_home_failed_macro_job_retains_raw_values_without_market_verdict():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"macro": {**macro(), "refresh_task_key": "failed-macro"}, "task_status": "error"}
        install_home(page, state)
        page.goto(BASE_URL + "/monitoring-page")
        expect(page.locator("#macro-home-status")).to_contain_text("更新未完成")
        expect(page.locator('[data-macro-key="effr"]').first).to_contain_text("4.25")
        expect(page.locator(".macro-score-block, .terminal-summary-card")).to_have_count(0)
        assert state["macro_reads"] == 1 and state["polls"] == 1
        browser.close()


def test_leaving_during_automatic_read_cannot_start_more_home_reads():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, held = {}, []
        install_home(page, state)
        page.goto(BASE_URL + "/monitoring-page")
        expect(page.locator('[data-macro-key="effr"]').first).to_contain_text("4.25")
        page.route("**/api/v1/monitoring/macro-overview**", lambda route: held.append(route))
        with page.expect_request("**/api/v1/monitoring/macro-overview"):
            wake_reader(page)
        page.locator('.app-sidebar [data-page-link="market-events"]').click()
        expect(page.locator(".events-feed-shell")).to_be_visible()
        before = state["macro_reads"]
        held[0].fulfill(json=macro())
        page.wait_for_timeout(300)
        assert state["macro_reads"] == before
        assert "hint_payload" not in state
        browser.close()


def test_home_cold_macro_receipt_is_availability_without_a_market_verdict():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"macro": {**macro(), "freshness_state": "missing", "refresh_task_key": "cold"}}
        install_home(page, state)
        page.goto(BASE_URL + "/monitoring-page")
        expect(page.locator("#macro-home-status")).to_contain_text("待补齐，正在更新")
        expect(page.locator('[data-macro-key="effr"]').first).to_contain_text("4.25")
        expect(page.locator(".macro-score-block, .terminal-summary-vote")).to_have_count(0)
        browser.close()


def test_partial_asset_availability_keeps_whole_verified_row_and_recovers():
    old = dict(
        asset="BTC",
        provider="okx",
        product="SPOT",
        timeframe="1d",
        quote="USDT",
        status="ready",
        snapshot_id="research-price:verified-old",
        published_at="2026-10-25T00:01:00Z",
        bar_open_ms=1792800000000,
        bar_close_ms=1792886400000,
        open="100",
        close="123.45",
        change_percent="23.45",
    )
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"assets": {"observations": [old]}}
        install_home(page, state)
        page.goto(BASE_URL + "/monitoring-page")
        btc = page.locator('.macro-home-asset[href*="asset=BTC"]')
        eth = page.locator('.macro-home-asset[href*="asset=ETH"]')
        expect(btc).to_contain_text("123.45 USDT")
        gap = {
            **old,
            "status": "unavailable",
            "snapshot_id": None,
            "close": None,
            "open": None,
            "change_percent": None,
            "bar_close_ms": None,
        }
        healthy = {
            **old,
            "asset": "ETH",
            "snapshot_id": "research-price:eth",
            "close": "200",
            "change_percent": "100",
        }
        state["assets"] = {"observations": [gap, healthy]}
        wake_reader(page)
        expect(btc).to_contain_text("123.45 USDT")
        expect(btc).to_contain_text("上次发布 · 本轮读取未完成")
        expect(eth).to_contain_text("200 USDT")
        retained = page.evaluate(
            """async ({old,next}) => {
          const {retainAssetObservations} = await import('/static/pages/monitoringHome.js');
          return retainAssetObservations({observations:[old]},next).observations[0];
        }""",
            {"old": old, "next": state["assets"]},
        )
        assert retained == {**old, "status": "stale", "retained_after_failure": True}
        state["assets"] = {
            "observations": [{**old, "close": "125.75", "change_percent": "25.75"}, healthy]
        }
        expect(page.locator("#monitoring-refresh")).to_have_count(0)
        wake_reader(page)
        expect(btc).to_contain_text("125.75 USDT")
        expect(btc).not_to_contain_text("本轮读取未完成")
        capture_workbench(page, "macro-home-asset-row-retention-and-recovery")
        browser.close()
