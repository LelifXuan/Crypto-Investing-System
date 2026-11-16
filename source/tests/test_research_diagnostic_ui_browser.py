"""Browser plugin not available: staged assets exercise the real ASGI diagnostic chain."""

import asyncio
import hashlib
import os
import re
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from playwright.async_api import async_playwright, expect
from retained_research_components import install_retained_components_async
from test_research_browser import install_research
from test_research_diagnostic_execution import completed_fixture_request, counts
from test_research_diagnostic_execution import context as execution_context
from test_research_experiment_browser import CapturedFixture, SyncRoute
from test_research_strategy_sources import END
from test_workbench_browser_contract import BASE_URL

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints.research_diagnostic_executions import make_diagnostic_execution_router
from app.api.v1.endpoints.research_diagnostic_inputs import make_diagnostic_input_router
from app.api.v1.endpoints.research_diagnostics import make_diagnostic_router
from app.api.v1.endpoints.research_strategies import make_strategy_router
from app.db.models.eventing import EventStore
from app.schemas.research_price import ResearchPriceSnapshot
from app.services.research_diagnostic_inputs import diagnostic_input_index
from app.services.research_price import analyze_history
from app.services.research_publication import PRICE_EVENT

STAGED_ASSETS = os.environ.get("DIAGNOSTIC_UI_STAGED_ASSETS")


@pytest.fixture
async def context(tmp_path, monkeypatch):
    async with asynccontextmanager(execution_context.__wrapped__)(tmp_path) as values:
        pub, registry, domain, reader, clock = values
        selected, _upper, _entry = await completed_fixture_request(pub)
        original = await pub.snapshot(selected.sources[0].snapshot_id)
        history = (await pub.history(original)).model_copy(
            update={"received_at": END + timedelta(seconds=2)}
        )
        body = history.model_dump_json().encode()
        root = ResearchPriceSnapshot(
            snapshot_id="research-price:" + hashlib.sha256(body).hexdigest(),
            published_at=END + timedelta(seconds=3),
            history_document=pub.documents.put(body),
            analysis=analyze_history(history, now=END + timedelta(seconds=2)),
        )
        async with pub.database.writer_session() as session:
            session.add(
                EventStore(
                    event_id=root.snapshot_id,
                    event_type=PRICE_EVENT,
                    schema_version=1,
                    source="okx",
                    partition_key=f"research-price:{history.series.key}",
                    ts_event=END,
                    ts_ingest=root.published_at,
                    payload=root.model_dump(mode="json"),
                )
            )

        class Workbench:
            publications = pub
            jobs = domain.jobs

        workbench = Workbench()

        def dependency():
            return workbench

        app = FastAPI()
        app.include_router(
            make_diagnostic_router(dependency, service_factory=lambda _: registry),
            prefix="/api/v1/research",
        )
        app.include_router(
            make_diagnostic_execution_router(dependency, service_factory=lambda _: domain),
            prefix="/api/v1/research",
        )
        app.include_router(make_diagnostic_input_router(dependency), prefix="/api/v1/research")
        app.include_router(make_strategy_router(dependency), prefix="/api/v1/research")
        app.dependency_overrides[get_current_user] = lambda: CurrentUser(
            user_id="browser",
            tenant_id="local",
            username="browser",
            roles=["analyst"],
            is_active=True,
        )
        import app.api.v1.endpoints.research_diagnostic_inputs as inputs

        async def fixed(publications):
            return await diagnostic_input_index(publications, now=clock[0])

        monkeypatch.setattr(inputs, "diagnostic_input_index", fixed)
        capture, state = CapturedFixture(), {}
        install_research(capture, state)
        records = SimpleNamespace(
            requests=[], started=[], drop=None, drop_before=None, hold_page=False, page_gate=None
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:

            async def handle(route):
                url = urlsplit(route.request.url)
                path = unquote(url.path)
                if path.startswith("/static/"):
                    staged = (
                        Path(STAGED_ASSETS) / "app" / path.lstrip("/") if STAGED_ASSETS else None
                    )
                    if staged and staged.is_file():
                        await route.fulfill(
                            path=str(staged),
                            content_type="text/css"
                            if staged.suffix == ".css"
                            else "application/javascript",
                        )
                    else:
                        await route.continue_()
                    return
                if (
                    path.startswith("/api/v1/research/historical-diagnostic")
                    or path == "/api/v1/research/strategies"
                ):
                    records.started.append((path, route.request.method))
                    if records.hold_page and path.endswith("/candidates"):
                        await records.page_gate.wait()
                    body = route.request.post_data_json if route.request.method == "POST" else None
                    if (
                        records.drop_before
                        and path.endswith(records.drop_before)
                        and body is not None
                    ):
                        records.drop_before = None
                        records.requests.append((path, body, 0, {}))
                        await route.abort("failed")
                        return
                    response = await client.request(
                        route.request.method,
                        url.path + ("?" + url.query if url.query else ""),
                        json=body,
                    )
                    records.requests.append((path, body, response.status_code, response.json()))
                    if (
                        records.drop
                        and path.endswith(records.drop)
                        and body is not None
                        and response.status_code in (201, 202)
                    ):
                        records.drop = None
                        await route.abort("failed")
                        return
                    await route.fulfill(status=response.status_code, json=response.json())
                    return
                adapter = SyncRoute(route.request)
                capture.handler(adapter)
                if not adapter.reply or adapter.reply[0] == "fallback":
                    await route.continue_()
                elif adapter.reply[0] == "abort":
                    await route.abort(adapter.reply[1])
                else:
                    await route.fulfill(**adapter.reply[1])

            yield SimpleNamespace(
                pub=pub,
                registry=registry,
                domain=domain,
                reader=reader,
                clock=clock,
                records=records,
                handle=handle,
            )


async def open_panel(page, context):
    await page.route("**/api/v1/**", context.handle)
    await page.route("**/static/**", context.handle)
    await install_retained_components_async(page)
    await page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
    await expect(page.locator(".research-workbench")).to_be_visible()
    await page.locator('[data-product="SPOT"]').click()
    await page.locator("[data-research-strategy]").click()
    dialog = page.locator("[data-strategy-dialog]")
    await dialog.locator('[data-strategy-action="diagnostic-mode"]').click()
    panel = dialog.locator("[data-strategy-diagnostics]")
    await expect(panel.locator("[data-diagnostic-form]")).to_be_visible()
    return dialog, panel


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
async def test_explicit_registration_run_report_candidate_and_readonly_reopen(
    context, width, height
):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        dialog, panel = await open_panel(page, context)
        assert not any(body is not None for _, body, _, _ in context.records.requests)
        await panel.get_by_role("button", name="核验三族共同参数", exact=True).click()
        await expect(panel.locator("[data-diagnostic-preview]")).to_contain_text("540 个候选")
        await panel.locator('[data-diagnostic-action="register"]').click()
        await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_enabled()
        assert (
            sum(
                path.endswith("/historical-diagnostics") and body is not None
                for path, body, _, _ in context.records.requests
            )
            == 1
        )
        await panel.locator('[data-diagnostic-action="run"]').click()
        await expect(panel.locator("[data-diagnostic-report]")).to_be_visible(timeout=30000)
        await expect(panel.locator("[data-diagnostic-candidates]")).to_be_visible(timeout=30000)
        await panel.locator('[data-diagnostic-action="candidate"]').first.click()
        await expect(panel.locator("[data-diagnostic-detail]")).to_be_visible()
        await panel.locator('[data-diagnostic-action="split"][data-split="validation"]').click()
        await expect(panel.locator("[data-diagnostic-report] h3")).to_contain_text("验证窗")
        await expect(panel.locator("[data-diagnostic-report]")).not_to_contain_text("undefined")
        before = await counts(context.pub)
        post_count = sum(body is not None for _, body, _, _ in context.records.requests)
        await dialog.get_by_role("button", name="关闭条件策略", exact=True).click()
        await page.locator("[data-research-strategy]").click()
        await dialog.locator('[data-strategy-action="diagnostic-mode"]').click()
        await expect(panel.locator("[data-diagnostic-report]")).to_be_visible(timeout=30000)
        await expect(panel.locator('[data-diagnostic-action="new"]')).to_be_enabled(timeout=30000)
        await expect(panel.locator('[data-diagnostic-progress="published"]')).to_be_visible()
        assert await counts(context.pub) == before
        assert sum(body is not None for _, body, _, _ in context.records.requests) == post_count
        output = Path(os.environ["REFERENCE_SCREENSHOT_DIR"])
        output.mkdir(parents=True, exist_ok=True)
        await panel.locator("[data-diagnostic-report] h3").scroll_into_view_if_needed()
        await page.evaluate(
            "new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))"
        )
        await page.screenshot(path=str(output / f"diagnostic-stage-{width}.png"), full_page=True)
        await panel.locator("[data-diagnostic-report] details").first.evaluate(
            "(node)=>node.open=true"
        )
        await panel.locator("[data-diagnostic-report] details").first.scroll_into_view_if_needed()
        await page.screenshot(
            path=str(output / f"diagnostic-stage-{width}-observations.png"), full_page=True
        )
        assert not errors, errors
        await browser.close()


async def test_cross_market_missing_sources_keep_the_full_candidate_inventory(context):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(viewport={"width": 2560, "height": 1440})
        _dialog, panel = await open_panel(page, context)
        await panel.get_by_text("比较范围", exact=True).click()
        await (
            panel.locator(".diagnostic-universe label")
            .filter(has_text="ETH · 现货 · 4H")
            .get_by_role("checkbox")
            .check()
        )
        await register_parameters(panel)
        await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_enabled()
        registration = next(
            value
            for path, body, status, value in context.records.requests
            if path.endswith("/historical-diagnostics") and body and status == 201
        )
        assert len(registration["request"]["protocol"]["universe"]) == 2
        assert all(v["series"]["asset"] == "BTC" for v in registration["request"]["sources"])
        await panel.locator('[data-diagnostic-action="run"]').click()
        await expect(panel.locator("[data-diagnostic-report]")).to_be_visible(timeout=30000)
        await expect(panel.locator('[data-diagnostic-action="new"]')).to_be_enabled(timeout=30000)
        report = next(
            value["report"]
            for path, _body, status, value in context.records.requests
            if path.endswith("/report") and status == 200
        )
        assert report["grid_candidates"] == report["received_candidates"] == 1080
        assert all(
            s["all_nonpurged"]["arms"]["price_breakout"]["unknown"] > 0
            for s in report["splits"].values()
        )
        await expect(panel.locator("[data-diagnostic-report]")).to_contain_text("2 个范围")
        await browser.close()


async def test_large_candidate_page_reduces_limit_without_reexecuting(context):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(viewport={"width": 2560, "height": 1440})
        _dialog, panel = await open_panel(page, context)
        limits = []

        async def budget(route):
            limit = int(parse_qs(urlsplit(route.request.url).query)["limit"][0])
            limits.append(limit)
            if limit > 3:
                await route.fulfill(
                    status=413,
                    json={"detail": "diagnostic_candidate_page_byte_budget_reduce_limit"},
                )
            else:
                await route.fallback()

        await page.route(
            re.compile(r"/historical-diagnostic-executions/[^/]+/candidates\?"), budget
        )
        await register_parameters(panel)
        await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_enabled()
        await panel.locator('[data-diagnostic-action="run"]').click()
        await expect(panel.locator("[data-diagnostic-candidates]")).to_be_visible(timeout=30000)
        assert limits == [24, 12, 6, 3]
        assert await panel.locator('[data-diagnostic-action="candidate"]').count() == 3
        assert len(context.domain.jobs._jobs) == 1
        await browser.close()


async def test_unavailable_local_recovery_storage_prevents_post_and_retains_same_uuid(context):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(viewport={"width": 2560, "height": 1440})
        _dialog, panel = await open_panel(page, context)
        await page.evaluate("""()=>{window.originalDiagnosticSetItem=Storage.prototype.setItem;
          Storage.prototype.setItem=function(){
            throw new DOMException('test quota','QuotaExceededError')};}""")
        await register_parameters(panel)
        await expect(panel.locator("[data-diagnostic-status]")).to_contain_text("无法保存请求身份")
        assert not any(body is not None for _, body, _, _ in context.records.requests)
        await page.evaluate("()=>{Storage.prototype.setItem=window.originalDiagnosticSetItem;}")
        await panel.locator('[data-diagnostic-action="retry"]').click()
        await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_enabled()
        assert sum(body is not None for _, body, _, _ in context.records.requests) == 1
        await browser.close()


async def register_parameters(panel):
    await panel.get_by_role("button", name="核验三族共同参数", exact=True).click()
    await expect(panel.locator("[data-diagnostic-preview]")).to_be_visible()
    await panel.locator('[data-diagnostic-action="register"]').click()


async def test_lookup_existing_registration_leaves_unrelated_draft_out_of_report(context):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(viewport={"width": 2560, "height": 1440})
        _dialog, panel = await open_panel(page, context)
        await register_parameters(panel)
        await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_enabled()
        accepted = next(
            value
            for path, body, status, value in context.records.requests
            if path.endswith("/historical-diagnostics") and body and status == 201
        )
        await panel.locator('[data-diagnostic-action="new"]').click()
        await expect(panel.locator("[data-diagnostic-form]")).to_be_visible()
        await panel.get_by_text("三族参数、退出规则与成本", exact=True).click()
        await panel.get_by_text("形成窗口、期限与重入规则", exact=True).click()
        await panel.locator('[name="holding_bars"]').fill("83")
        await panel.get_by_text("读取其他记录与价格版本", exact=True).click()
        await panel.get_by_role("textbox", name="历史诊断参数记录ID").fill(
            accepted["registration_id"]
        )
        await panel.locator('[data-diagnostic-action="lookup"]').click()
        await expect(panel.locator('[data-diagnostic-action="new"]')).to_be_enabled()
        assert await panel.locator("[data-diagnostic-form]").count() == 0
        await panel.locator('[data-diagnostic-action="new"]').click()
        await expect(panel.locator('[name="holding_bars"]')).to_have_value("83")
        await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_disabled()
        await browser.close()


async def test_editing_cannot_run_old_parameters_without_explicit_return(context):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(viewport={"width": 2560, "height": 1440})
        dialog, panel = await open_panel(page, context)
        await register_parameters(panel)
        await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_enabled()
        before = await counts(context.pub)
        await panel.locator('[data-diagnostic-action="new"]').click()
        await panel.get_by_text("三族参数、退出规则与成本", exact=True).click()
        await panel.get_by_text("形成窗口、期限与重入规则", exact=True).click()
        await panel.locator('[name="holding_bars"]').fill("83")
        await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_disabled()
        await panel.locator('[data-diagnostic-action="cancel-edit"]').click()
        await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_enabled()
        assert await panel.locator("[data-diagnostic-form]").count() == 0
        assert await counts(context.pub) == before and not context.domain.jobs._jobs
        panel = await reopen(page, dialog)
        await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_enabled()
        assert await panel.locator("[data-diagnostic-form]").count() == 0
        await panel.locator('[data-diagnostic-action="new"]').click()
        await expect(panel.locator('[name="holding_bars"]')).to_have_value("83")
        await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_disabled()
        assert await counts(context.pub) == before and not context.domain.jobs._jobs
        await browser.close()


async def reopen(page, dialog):
    await dialog.get_by_role("button", name="关闭条件策略", exact=True).click()
    await page.locator("[data-research-strategy]").click()
    await dialog.locator('[data-strategy-action="diagnostic-mode"]').click()
    return dialog.locator("[data-strategy-diagnostics]")


@pytest.mark.parametrize("before_acceptance", [False, True])
async def test_registration_response_loss_recovers_without_automatic_post(
    context, before_acceptance
):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        dialog, panel = await open_panel(page, context)
        if before_acceptance:
            context.records.drop_before = "/historical-diagnostics"
        else:
            context.records.drop = "/historical-diagnostics"
        await register_parameters(panel)
        await expect(panel.locator('[data-diagnostic-action="retry"]')).to_be_enabled()
        sent = [
            body
            for path, body, _, _ in context.records.requests
            if path.endswith("/historical-diagnostics") and body
        ]
        assert len(sent) == 1
        before = await counts(context.pub)
        panel = await reopen(page, dialog)
        if before_acceptance:
            await expect(panel.locator("[data-diagnostic-status]")).to_contain_text("不会自动重发")
            assert await counts(context.pub) == before
            assert (
                len(
                    [
                        body
                        for path, body, _, _ in context.records.requests
                        if path.endswith("/historical-diagnostics") and body
                    ]
                )
                == 1
            )
            await panel.locator('[data-diagnostic-action="retry"]').click()
            await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_enabled()
            sent = [
                body
                for path, body, _, _ in context.records.requests
                if path.endswith("/historical-diagnostics") and body
            ]
            assert len(sent) == 2 and sent[0] == sent[1]
        else:
            await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_enabled()
            assert await counts(context.pub) == before
            assert (
                len(
                    [
                        body
                        for path, body, _, _ in context.records.requests
                        if path.endswith("/historical-diagnostics") and body
                    ]
                )
                == 1
            )
        assert not context.domain.jobs._jobs and not errors
        await browser.close()


async def test_execution_response_loss_is_found_by_uuid_without_another_job(context):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        dialog, panel = await open_panel(page, context)
        await register_parameters(panel)
        await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_enabled()
        context.records.drop = "/historical-diagnostic-executions"
        await panel.locator('[data-diagnostic-action="run"]').click()
        await expect(panel.locator('[data-diagnostic-action="retry"]')).to_be_enabled()
        posted = [
            body
            for path, body, _, _ in context.records.requests
            if path.endswith("/historical-diagnostic-executions") and body
        ]
        assert len(posted) == 1
        receipt = next(
            value
            for path, body, status, value in context.records.requests
            if path.endswith("/historical-diagnostic-executions") and body and status == 202
        )
        assert (
            await context.domain.jobs.wait(receipt["attempt"]["job_id"], timeout_seconds=30)
        ).status == "success"
        before = await counts(context.pub)
        panel = await reopen(page, dialog)
        await expect(panel.locator("[data-diagnostic-report]")).to_be_visible(timeout=30000)
        await expect(panel.locator('[data-diagnostic-action="new"]')).to_be_enabled(timeout=30000)
        await expect(panel.locator('[data-diagnostic-action="retry"]')).to_be_hidden()
        assert await counts(context.pub) == before
        assert len(context.domain.jobs._jobs) == 1
        assert (
            len(
                [
                    body
                    for path, body, _, _ in context.records.requests
                    if path.endswith("/historical-diagnostic-executions") and body
                ]
            )
            == 1
        )
        assert not errors
        await browser.close()


async def test_report_precedes_candidates_and_late_reply_cannot_change_new_scope(
    context,
):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        dialog, panel = await open_panel(page, context)
        await register_parameters(panel)
        await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_enabled()
        context.records.hold_page = True
        context.records.page_gate = asyncio.Event()
        await panel.locator('[data-diagnostic-action="run"]').click()
        await expect(panel.locator("[data-diagnostic-report]")).to_be_visible(timeout=30000)
        assert await panel.locator("[data-diagnostic-candidates]").count() == 0
        await dialog.get_by_role("button", name="关闭条件策略", exact=True).click()
        await page.locator('[data-research-asset="ETH"]').click()
        await page.locator("[data-research-strategy]").click()
        await dialog.locator('[data-strategy-action="diagnostic-mode"]').click()
        await expect(panel.locator("[data-diagnostic-form]")).to_be_visible()
        context.records.hold_page = False
        context.records.page_gate.set()
        await page.wait_for_timeout(100)
        assert await panel.locator("[data-diagnostic-report]").count() == 0
        await expect(panel.locator(".diagnostic-form-caption")).to_contain_text("ETH")
        assert not errors
        await browser.close()


async def test_closing_running_job_stops_client_polling_and_does_not_cancel_server_execution(
    context, monkeypatch
):
    entered, release = asyncio.Event(), asyncio.Event()
    original = context.domain._engine

    async def held(registration):
        entered.set()
        await release.wait()
        return await original(registration)

    monkeypatch.setattr(context.domain, "_engine", held)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(viewport={"width": 2560, "height": 1440})
        dialog, panel = await open_panel(page, context)
        await register_parameters(panel)
        await expect(panel.locator('[data-diagnostic-action="run"]')).to_be_enabled()
        await panel.locator('[data-diagnostic-action="run"]').click()
        await asyncio.wait_for(entered.wait(), 5)
        await expect(panel.locator('[data-diagnostic-progress="running"]')).to_be_visible()
        await dialog.get_by_role("button", name="关闭条件策略", exact=True).click()

        def status_count():
            return sum(
                path.startswith("/api/v1/research/historical-diagnostic-executions/")
                and method == "GET"
                for path, method in context.records.started
            )

        before = status_count()
        await page.wait_for_timeout(1100)
        assert status_count() == before
        job = next(iter(context.domain.jobs._jobs))
        assert context.domain.jobs.status(job).status == "running"
        release.set()
        assert (await context.domain.jobs.wait(job, timeout_seconds=30)).status == "success"
        await browser.close()
