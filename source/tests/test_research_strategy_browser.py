"""Browser plugin not available; integrated UI transport plus independent DB replay.

Synthetic archives are isolated fixtures. Browser requests are revalidated against
the actual append-only domain after the interaction, never called real market proof.
"""

import json
import os
from copy import deepcopy
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from retained_research_components import install_retained_components
from test_research_browser import install_research
from test_research_strategies import registered_inputs as registered_inputs
from test_research_strategies import write
from test_research_strategy_sources import publications as publications
from test_workbench_browser_contract import BASE_URL

from app.schemas.research_opportunity import ResearchOpportunityTerms
from app.schemas.research_strategy import (
    ResearchStrategyClose,
    ResearchStrategyReplayRequest,
    ResearchStrategyRevision,
    ResearchStrategyWrite,
    strategy_identity,
    strategy_payload_hash,
    strategy_request_hash,
)
from app.schemas.research_strategy_lookup import StrategyInstrumentLookup
from app.services.research_chart import build_research_chart
from app.services.research_strategy_lookup import lookup_strategy_instrument


@pytest.fixture
async def strategy_ui(registered_inputs):
    domain, terms, time = registered_inputs
    raw = terms.model_dump(mode="json")
    raw["parameters"].update(zone_fraction="0.5", cooldown_bars=1)
    raw["parameters"]["version"] = "liquid-strategy-parameters-v1"
    raw["parameters"].pop("entry_model")
    raw["parameters"].pop("small_partial_policy")
    raw["filters"].update(
        range_midrank_max="0", true_range_midrank_max="0", quote_volume_equal_window_ratio_min="0"
    )
    raw["costs"] = dict(
        version="aggregate-round-trip-cost-v1",
        basis="round_trip_entry_notional",
        round_trip_rate="0.01",
    )
    raw.pop("risk_budget")
    raw.update(version="research-opportunity-terms-v1", allocation_policy=dict(cap_percent="20"))
    terms = ResearchOpportunityTerms.model_validate(raw)
    proposal = await domain.preview(terms)
    assert proposal.status == "ready_for_opportunity_decision"
    projection = await lookup_strategy_instrument(
        domain.publications,
        StrategyInstrumentLookup(
            series=terms.sources.series,
            source_attempt_ids=(terms.instrument.source_attempt_id,),
            as_of=terms.sources.as_of,
            maximum_age_seconds=terms.instrument.maximum_age_seconds,
            research_validity_seconds=terms.instrument.research_validity_seconds,
        ),
        now=time["now"],
    )
    proto = await domain.write(write(terms), tenant_id="local", actor_id="browser")
    evaluated = await domain.replay(
        proto.revision_id,
        ResearchStrategyReplayRequest(
            evaluation_snapshot_id=terms.sources.snapshot_id, as_of=time["now"]
        ),
        tenant_id="local",
    )
    sources, charts, histories = [], {}, {}
    for identity in (terms.sources.snapshot_id, terms.sources.primary_snapshot_id):
        snapshot = await domain.publications.snapshot(identity, as_of=time["now"])
        sources.append(snapshot.model_dump(mode="json"))
        histories[identity] = await domain.publications.history(snapshot)
        charts[identity] = build_research_chart(
            snapshot, await domain.publications.history(snapshot), 120
        ).model_dump(mode="json")
    data = dict(
        terms=terms.model_dump(mode="json"),
        proposal=proposal.model_dump(mode="json"),
        discovery=projection.model_dump(mode="json"),
        replay=evaluated.model_dump(mode="json"),
        as_of=time["now"].isoformat(),
        snapshots=sources,
        charts=charts,
        histories=histories,
        previews=[],
        writes=[],
        receipts=[],
    )
    yield data
    for body, expected in data["previews"]:
        actual = await domain.preview(ResearchOpportunityTerms.model_validate(body))
        assert actual.model_dump(mode="json") == expected
    for path, body, expected in data["receipts"]:
        request = (
            ResearchStrategyClose.model_validate(body)
            if body["operation"] == "close"
            else ResearchStrategyWrite.model_validate(body)
        )
        target = (
            None if path.endswith("/strategies") else path.split("/strategies/")[1].split("/")[0]
        )
        actual = await domain.write(
            request, tenant_id="local", actor_id="browser", strategy_id=target
        )
        assert actual.model_dump(mode="json") == expected


def install_strategy(page, data, *, fail_once=False):
    install_retained_components(page)
    state = {}
    install_research(page, state)
    state["price_snapshots"].update({s["snapshot_id"]: s for s in data["snapshots"]})
    state["price_charts"].update(data["charts"])
    state["price_histories"].update(data["histories"])
    stored, attempts = [], []
    data["writes"] = attempts

    def handle(route):
        url = urlsplit(route.request.url)
        path = unquote(url.path)
        if path.endswith("/workbench"):
            product = parse_qs(url.query).get("product", ["SPOT"])[0]
            result = deepcopy(state["price_markets"][product])
            result["generated_at"] = data["as_of"]
            if product == "SPOT":
                for view in result["prices"]:
                    if view["series"]["asset"] == "BTC":
                        view["snapshot"] = next(
                            s
                            for s in data["snapshots"]
                            if s["analysis"]["series"]["timeframe"] == view["series"]["timeframe"]
                        )
            route.fulfill(json=result)
        elif "/prices/" in path and path.endswith("/chart"):
            identity = path.split("/prices/")[1].split("/")[0]
            if identity in data["charts"]:
                route.fulfill(json=data["charts"][identity])
            else:
                route.fallback()
        elif "/liquidity/" in path:
            # Keep the existing ordinary liquidity fixture, adding only its
            # explicit catalog citation; this is not a real order-book sample.
            response = dict(
                asset="BTC",
                product="SPOT",
                as_of=data["as_of"],
                sources=[
                    dict(
                        kind="book",
                        status="source_unavailable",
                        record=None,
                        attempt_id=data["terms"]["instrument"]["source_attempt_id"],
                    )
                ],
            )
            route.fulfill(json=response)
        elif path.endswith("/strategy-instrument/lookup"):
            data["lookups"] = data.get("lookups", 0) + 1
            route.fulfill(json=data["discovery"])
        elif path.endswith("/strategy-proposals"):
            body = route.request.post_data_json
            normalized = ResearchOpportunityTerms.model_validate(body).model_dump(mode="json")
            expected = deepcopy(data["proposal"])
            expected["terms"] = normalized
            # Only hypothesis text may change in this transport fixture. The
            # teardown recomputes the entire proposal from real raw archives.
            data["previews"].append((body, expected))
            data["latest_proposal"] = expected
            route.fulfill(json=expected)
        elif path.endswith("/replay") and "/strategy-revisions/" in path:
            result = deepcopy(data["replay"])
            result["revision_id"] = path.split("/strategy-revisions/")[1].split("/")[0]
            route.fulfill(json=result)
        elif route.request.method == "GET" and path.endswith("/strategies"):
            if data.get("list_failure"):
                route.fulfill(
                    status=503, json={"detail": "strategy_archive_or_contract_unavailable"}
                )
                return
            heads = {}
            for r in stored:
                heads[r["strategy_id"]] = r
            route.fulfill(
                json=dict(items=list(heads.values()), as_of=data["as_of"], next_cursor=None)
            )
        elif route.request.method == "GET" and path.endswith("/revisions"):
            target = path.split("/strategies/")[1].split("/")[0]
            route.fulfill(json=[r for r in reversed(stored) if r["strategy_id"] == target])
        elif route.request.method == "POST" and "/strategies" in path:
            body = route.request.post_data_json
            attempts.append(deepcopy(body))
            existing = next(
                (r for r in stored if r["request"]["request_id"] == body["request_id"]), None
            )
            if existing:
                route.fulfill(json=existing)
                return
            request = (
                ResearchStrategyClose.model_validate(body)
                if body["operation"] == "close"
                else ResearchStrategyWrite.model_validate(body)
            )
            parent = next(
                (r for r in stored if r["revision_id"] == body["expected_revision_id"]), None
            )
            identity = strategy_identity("local", request.request_id)
            target = parent["strategy_id"] if parent else None
            proposal = (
                parent["proposal"] if body["operation"] == "close" else data["latest_proposal"]
            )
            result = ResearchStrategyRevision(
                strategy_id=target or "research-strategy:" + identity,
                revision_id="research-strategy-revision:" + identity,
                revision_number=parent["revision_number"] + 1 if parent else 1,
                previous_revision_id=body["expected_revision_id"],
                tenant_id="local",
                actor_id="browser",
                recorded_at=data["as_of"],
                status="closed" if body["operation"] == "close" else "active",
                request=request,
                proposal=proposal,
                request_hash=strategy_request_hash(request, target),
                proposal_hash=strategy_payload_hash(proposal),
            ).model_dump(mode="json")
            stored.append(result)
            data["receipts"].append((path, body, result))
            if fail_once and len(attempts) == 1:
                # Server accepted it, but the browser receives an unavailable
                # response. Retrying must recover this exact stored receipt.
                route.fulfill(
                    status=503, json={"detail": "strategy_archive_or_contract_unavailable"}
                )
            else:
                route.fulfill(json=result)
        else:
            route.fallback()

    page.route("**/api/v1/research/**", handle)
    return state


def fill_strategy(dialog, data):
    dialog.get_by_role("button", name="填入演示参数").click()
    expect(dialog.get_by_label("计入综合成本预留")).to_be_checked()
    expect(dialog.locator('[name="aggregate_cost_percent"]')).to_have_value("1")
    expect(dialog.locator('[name="entry_fee_rate"]')).to_have_count(0)
    expect(dialog.locator('[name="equity"]')).to_have_count(0)
    expect(dialog.locator('[name="use_risk"]')).to_have_count(0)
    dialog.locator('[name="thesis"]').fill(data["terms"]["thesis"])
    dialog.locator('[name="reason"]').fill("Browser preregistered example")


@pytest.mark.parametrize("viewport", [(2560, 1440), (390, 844)])
def test_integrated_strategy_registration_retry_revision_close_and_replay(strategy_ui, viewport):
    data = strategy_ui
    errors, console = [], []
    output = Path(os.environ["RESEARCH_SCREENSHOT_DIR"])
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport=dict(width=viewport[0], height=viewport[1]), timezone_id="UTC"
        )
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda item: console.append(item.text) if item.type == "error" else None)
        install_strategy(page, data, fail_once=True)
        response = page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        assert response.status == 200 and "市场研究" in page.title()
        expect(page.locator(".research-workbench")).to_be_visible()
        launch = page.locator("[data-research-strategy]")
        expect(launch).to_be_visible()
        launch.click()
        dialog = page.locator("[data-strategy-dialog]")
        expect(dialog).to_be_visible()
        expect(dialog.locator('[data-strategy-action="new"]')).to_be_enabled()
        expect(dialog.locator("[data-strategy-source-notice]")).to_have_attribute(
            "data-current-catalog-attempts", "1"
        )
        if dialog.locator('[data-strategy-action="evidence"]').count():
            dialog.locator('[data-strategy-action="evidence"]').click()
        fill_strategy(dialog, data)
        dialog.get_by_role("button", name="生成价量研究候选").click()
        try:
            expect(dialog.locator("[data-strategy-preview]")).to_contain_text("机会规则已核验")
        except AssertionError:
            page.screenshot(
                path=str(output / f"strategy-contract-{viewport[0]}-preview-failure.png"),
                full_page=True,
            )
            raise AssertionError(
                f"Preview status: {dialog.locator('[data-strategy-status]').inner_text()}; "
                f"page errors={errors}; console={console}; previews={len(data['previews'])}"
            ) from None
        original_discovery = deepcopy(data["discovery"])
        data["discovery"].update(
            status="unavailable", projection=None, error_code="strategy_catalog_stale"
        )
        dialog.get_by_role("button", name="生成价量研究候选").click()
        expect(dialog.locator("[data-strategy-preview]")).to_contain_text("保留上次完整候选")
        expect(dialog.get_by_role("button", name="登记研究候选", exact=True)).to_be_disabled()
        data["discovery"] = original_discovery
        dialog.get_by_role("button", name="生成价量研究候选").click()
        expect(dialog.get_by_role("button", name="登记研究候选", exact=True)).to_be_enabled()
        dialog.locator("[data-strategy-preview]").scroll_into_view_if_needed()
        expect(dialog.locator("[data-strategy-preview]")).to_contain_text("影线越界并收回不算破坏")
        expect(dialog.locator("[data-strategy-allocation]")).to_contain_text("10%")
        expect(dialog.locator("[data-strategy-preview]")).to_contain_text(
            "下一完整周期按该参考价完整成交"
        )
        gap = dialog.evaluate(
            "node=>node.querySelector(':scope>header').getBoundingClientRect().top-node.getBoundingClientRect().top"
        )
        assert 0 <= gap <= 2
        page.screenshot(
            path=str(output / f"strategy-contract-{viewport[0]}-candidate.png"), full_page=True
        )
        dialog.get_by_role("button", name="登记研究候选", exact=True).click()
        expect(dialog.get_by_role("button", name="重试确认原请求")).to_be_enabled()
        first = deepcopy(data["writes"][0])
        dialog.get_by_role("button", name="关闭条件策略").click()
        expect(dialog).not_to_be_visible()
        launch.click()
        expect(dialog.get_by_role("button", name="重试确认原请求")).to_be_enabled()
        expect(dialog.locator('[name="equity"]')).to_have_count(0)
        dialog.get_by_role("button", name="重试确认原请求").click()
        expect(dialog.locator("[data-strategy-receipt]")).to_be_visible()
        assert data["writes"][1] == first
        expect(dialog.locator('[data-strategy-action="revise"]')).to_be_enabled()
        dialog.locator('[data-strategy-action="replay"]').click()
        expect(dialog.locator("[data-strategy-replay-result]")).to_contain_text(
            "模型净收益（入场名义金额口径，未加杠杆）"
        )
        expect(dialog.locator("[data-strategy-replay-result]")).to_contain_text("等待触发")
        expect(dialog.locator("[data-strategy-replay-result] dl")).to_contain_text("模型净收益")
        expect(dialog.locator("[data-strategy-replay-result] dl")).not_to_contain_text("USDT")
        expect(dialog.locator("[data-strategy-replay-result] dl")).not_to_contain_text(
            "固定持有成本"
        )
        dialog.locator('[data-strategy-action="revise"]').click()
        expect(dialog.locator('[name="family"]').first).to_be_disabled()
        dialog.locator('[name="thesis"]').fill("Explicitly revised hypothesis")
        dialog.locator('[name="reason"]').fill("Append revision without moving evidence")
        dialog.get_by_role("button", name="生成价量研究候选").click()
        expect(dialog.get_by_role("button", name="追加修订版本")).to_be_enabled()
        dialog.get_by_role("button", name="追加修订版本").click()
        expect(dialog.locator("[data-strategy-receipt]")).to_contain_text("版本 2")
        assert data["writes"][-1]["expected_revision_id"] == data["receipts"][0][2]["revision_id"]
        dialog.locator('[data-strategy-action="select"]').click()
        dialog.locator("[data-strategy-history] summary").click()
        expect(dialog.locator('[data-strategy-action="history"]')).to_have_count(2)
        dialog.locator('[data-strategy-action="history"]').last.click()
        expect(dialog.locator('[data-strategy-action="revise"]')).to_be_disabled()
        dialog.locator('[data-strategy-action="select"]').click()
        expect(dialog.locator('[data-strategy-action="close-contract"]')).to_be_enabled()
        dialog.locator('[data-strategy-action="close-contract"]').click()
        dialog.get_by_label("关闭原因").fill("End new entries; no actual close order")
        dialog.get_by_role("button", name="确认关闭新入场资格").click()
        expect(dialog.locator("[data-strategy-receipt]")).to_contain_text("版本 3")
        expect(dialog.locator('[data-strategy-action="replay"]')).to_be_disabled()
        assert len(data["receipts"]) == 3 and len(data["writes"]) == 4
        page.evaluate("document.querySelector('[data-strategy-dialog]').scrollTop=0")
        expect(dialog.get_by_role("button", name="关闭条件策略")).to_be_in_viewport()
        assert dialog.evaluate("node=>node.scrollWidth<=node.clientWidth+1")
        page.screenshot(
            path=str(output / f"strategy-contract-{viewport[0]}-closed.png"), full_page=True
        )
        dialog.get_by_role("button", name="关闭条件策略").click()
        expect(launch).to_be_focused()
        assert errors == [] and not [line for line in console if "503" not in line]
        (output / f"strategy-contract-{viewport[0]}-proof.json").write_text(
            json.dumps(
                dict(
                    url=page.url,
                    title=page.title(),
                    viewport=viewport,
                    fixture_only=True,
                    writes=4,
                    immutable_revisions=3,
                    exact_money=True,
                    console=console,
                    pageerrors=errors,
                )
            ),
            encoding="utf-8",
        )
        browser.close()


def test_late_catalog_requires_explicit_evidence_rebind(strategy_ui):
    data = strategy_ui
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport=dict(width=2560, height=1440))
        install_strategy(page, data)
        page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        page.evaluate(
            """async data => {
              const module='/static/pages/research/strategy_contracts/index.js';
              const {createStrategyContracts}=await import(module);
              const root=document.createElement('div');document.body.append(root);
              const state={asset:'BTC',product:'SPOT',timeframe:'4h',liquidity:null,
                data:{generated_at:data.as_of,prices:data.snapshots.map(snapshot=>({series:snapshot.analysis.series,snapshot}))}};
              const lookups=[];
              const controller=createStrategyContracts(root,()=>state,{api:async (path,options)=>{
                if(path.endsWith('/strategies'))
                  return {items:[],as_of:data.as_of,next_cursor:null};
                if(path.endsWith('/strategy-instrument/lookup')) {
                  lookups.push(options.body);
                  return {status:'unavailable',projection:null,
                    error_code:'strategy_catalog_source_attempts_missing'};
                }
                throw Error('unexpected write or proposal');
              }});
              window.lateStrategy={controller,state,lookups};controller.open();
            }""",
            dict(as_of=data["as_of"], snapshots=data["snapshots"]),
        )
        dialog = page.locator("[data-strategy-dialog][open]")
        expect(dialog.locator('[data-strategy-action="new"]')).to_be_enabled()
        dialog.locator('[name="thesis"]').fill("Keep this draft when catalog arrives")
        identity = data["terms"]["instrument"]["source_attempt_id"]
        page.evaluate(
            """identity=>{const {state,controller}=window.lateStrategy;
              state.liquidity={asset:'BTC',product:'SPOT',sources:[{attempt_id:identity}]};controller.update();}""",
            identity,
        )
        expect(dialog.locator('[data-strategy-action="evidence"]')).to_be_visible()
        dialog.get_by_role("button", name="生成价量研究候选").click()
        expect(dialog.locator('[data-strategy-action="new"]')).to_be_enabled()
        assert page.evaluate("window.lateStrategy.lookups.at(-1).source_attempt_ids") == []
        dialog.locator('[data-strategy-action="evidence"]').click()
        expect(dialog.locator('[name="thesis"]')).to_have_value(
            "Keep this draft when catalog arrives"
        )
        dialog.get_by_role("button", name="生成价量研究候选").click()
        expect(dialog.locator('[data-strategy-action="new"]')).to_be_enabled()
        assert page.evaluate("window.lateStrategy.lookups.at(-1).source_attempt_ids") == [identity]
        page.evaluate("window.lateStrategy.controller.destroy();delete window.lateStrategy")
        browser.close()


def test_missing_catalog_cancel_resume_and_market_drafts_remain_separate(strategy_ui):
    data = strategy_ui
    data["discovery"].update(
        status="unavailable",
        projection=None,
        error_code="strategy_catalog_source_attempts_missing",
    )
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport=dict(width=2560, height=1440))
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_strategy(page, data)
        page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        # This case tests catalog availability after its price prerequisite;
        # opening before the workbench arrives correctly blocks generation.
        page.wait_for_function(
            "document.querySelector('#research-candle-chart')"
            "?.dataset.snapshotId?.startsWith('research-price:')"
        )
        launch = page.locator("[data-research-strategy]")
        launch.click()
        dialog = page.locator("[data-strategy-dialog]")
        expect(dialog.locator('[data-strategy-action="new"]')).to_be_enabled()
        dialog.locator('[name="thesis"]').fill("BTC draft stays with BTC")
        dialog.locator('[name="stop_atr"]').fill("2.12345678901234567890123456789")
        dialog.get_by_role("button", name="生成价量研究候选").click()
        expect(dialog.locator("[data-strategy-status]")).to_contain_text("没有可核验的规格来源")
        expect(dialog.locator('[data-strategy-action="register"]')).to_have_count(0)
        assert data["writes"] == [] and data["previews"] == []
        # close() queues a native close event. A fast reopen in this same task
        # must not let that old event dismiss the new dialog.
        page.evaluate("""() => {
          document.querySelector('[data-strategy-action="dismiss"]').click();
          document.querySelector('[data-research-strategy]').click();
        }""")
        expect(dialog).to_be_visible()
        expect(dialog.locator('[name="thesis"]')).to_have_value("BTC draft stays with BTC")
        page.keyboard.press("Escape")
        expect(dialog).not_to_be_visible()
        page.locator('[data-research-asset="ETH"]').click()
        launch.click()
        expect(dialog.locator('[name="thesis"]')).to_have_value("")
        expect(dialog.locator('[name="use_risk"]')).to_have_count(0)
        dialog.locator('[name="thesis"]').fill("ETH separate draft")
        page.keyboard.press("Escape")
        page.locator('[data-research-asset="BTC"]').click()
        launch.click()
        expect(dialog.locator('[name="thesis"]')).to_have_value("BTC draft stays with BTC")
        expect(dialog.locator('[name="stop_atr"]')).to_have_value("2.12345678901234567890123456789")
        page.evaluate(
            "Object.defineProperty(document,'hidden',{configurable:true,value:true});"
            "document.dispatchEvent(new Event('visibilitychange'))"
        )
        expect(dialog).not_to_be_visible()
        page.evaluate(
            "Object.defineProperty(document,'hidden',{configurable:true,value:false});"
            "document.dispatchEvent(new Event('visibilitychange'))"
        )
        launch.click()
        expect(dialog.locator('[name="thesis"]')).to_have_value("BTC draft stays with BTC")
        expect(page.locator("[data-strategy-dialog]")).to_have_count(1)
        assert data["writes"] == [] and errors == []
        browser.close()
