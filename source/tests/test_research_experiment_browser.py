"""Browser plugin not available: real source REST and synthetic raw domain fixtures.

Transport is forwarded to the production router, not forged journal receipts.
The controlled fixture clock is synthetic and never a historical live-signal claim.
"""

import asyncio
import os
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from playwright.async_api import async_playwright, expect
from retained_research_components import install_retained_components_async
from sqlalchemy import func, select
from test_research_browser import install_research
from test_research_strategies import registered_inputs as registered_inputs
from test_research_strategy_revision_replay import evaluation
from test_research_strategy_sources import publications as publications
from test_workbench_browser_contract import BASE_URL

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints.research import get_research_workbench, router
from app.db.models.eventing import EventOutbox, EventStore
from app.services.research_archive_inventory import inventory_archive
from app.services.research_chart import build_research_chart


class CapturedFixture:
    def route(self, pattern, handler):
        self.handler = handler


class SyncRoute:
    def __init__(self, request):
        self.request, self.reply = request, None

    def fulfill(self, **kwargs):
        self.reply = ("fulfill", kwargs)

    def abort(self, reason="failed"):
        self.reply = ("abort", reason)

    def fallback(self):
        self.reply = ("fallback", None)

    def continue_(self):
        self.reply = ("fallback", None)


@pytest.fixture
async def experiment_browser(registered_inputs, monkeypatch):
    domain, terms, time = registered_inputs
    import app.services.research_experiments as experiments
    import app.services.research_strategies as strategies

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return time["now"].astimezone(tz) if tz else time["now"].replace(tzinfo=None)

    monkeypatch.setattr(experiments, "datetime", Clock)
    monkeypatch.setattr(strategies, "datetime", Clock)
    capture, state = CapturedFixture(), {}
    install_research(capture, state)
    for identity in (terms.sources.snapshot_id, terms.sources.primary_snapshot_id):
        snapshot = await domain.publications.snapshot(identity)
        state["price_snapshots"][identity] = snapshot.model_dump(mode="json")
        history = await domain.publications.history(snapshot)
        state["price_histories"][identity] = history
        state["price_charts"][identity] = build_research_chart(snapshot, history, 120).model_dump(
            mode="json"
        )

    class Workbench:
        publications = domain.publications

    workbench = Workbench()
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_research_workbench] = lambda: workbench
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="browser", tenant_id="local", username="browser", roles=["analyst"], is_active=True
    )
    records = {
        "requests": [],
        "drop": True,
        "hold": False,
        "gate": asyncio.Event(),
        "read_failure": False,
    }
    sources = {"4h": terms.sources.snapshot_id, "1d": terms.sources.primary_snapshot_id}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:

        async def handle(route):
            path = unquote(urlsplit(route.request.url).path)
            if path.startswith(("/api/v1/research/experiment", "/api/v1/research/strateg")):
                if records["hold"] and path.endswith("/experiment-catalog"):
                    await records["gate"].wait()
                if records["read_failure"] and route.request.method == "GET":
                    await route.fulfill(
                        status=503, json={"detail": "experiment_catalog_unavailable"}
                    )
                    return
                body = route.request.post_data_json if route.request.method == "POST" else None
                response = await client.request(
                    route.request.method,
                    urlsplit(route.request.url).path
                    + (
                        "?" + urlsplit(route.request.url).query
                        if urlsplit(route.request.url).query
                        else ""
                    ),
                    json=body,
                )
                payload = response.json()
                records["requests"].append((path, body, response.status_code, payload))
                if (
                    path.endswith("/experiments")
                    and body is not None
                    and response.status_code == 201
                ):
                    records["registration"] = payload
                    time["now"] += timedelta(seconds=2)
                if (
                    path.endswith("/strategies")
                    and body is not None
                    and response.status_code == 201
                ):
                    count = sum(
                        p.endswith("/strategies") and b is not None
                        for p, b, _, _ in records["requests"]
                    )
                    if records["drop"] and count == 2:
                        records["drop"] = False
                        await route.abort("failed")
                        return
                await route.fulfill(status=response.status_code, json=payload)
                return
            if path.endswith("/workbench"):
                product = "SWAP" if "SWAP" in route.request.url else "SPOT"
                payload = deepcopy(state["price_markets"][product])
                payload["generated_at"] = time["now"].isoformat()
                if product == "SPOT":
                    for view in payload["prices"]:
                        if view["series"]["asset"] == "BTC":
                            view["snapshot"] = state["price_snapshots"][
                                sources[view["series"]["timeframe"]]
                            ]
                await route.fulfill(json=payload)
                return
            if "/liquidity/" in path:
                await route.fulfill(
                    json=dict(
                        asset="BTC",
                        product="SPOT",
                        as_of=time["now"].isoformat(),
                        sources=[
                            dict(
                                kind="book",
                                status="source_unavailable",
                                record=None,
                                attempt_id=terms.instrument.source_attempt_id,
                            )
                        ],
                    )
                )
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
            domain=domain,
            terms=terms,
            time=time,
            state=state,
            sources=sources,
            handle=handle,
            records=records,
        )


@pytest.mark.parametrize("viewport", [(2560, 1440), (390, 844)])
async def test_full_experiment_ui_preserves_partial_receipts_and_freezes_unknown_reports(
    experiment_browser, viewport
):
    data = experiment_browser
    errors, console = [], []
    out = Path(os.environ["RESEARCH_SCREENSHOT_DIR"])
    out.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(
            viewport={"width": viewport[0], "height": viewport[1]}, timezone_id="UTC"
        )
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: console.append(msg.text) if msg.type == "error" else None)
        await page.route("**/api/v1/**", data.handle)
        await install_retained_components_async(page)
        await page.add_init_script("""
          window.__experimentSignals=[]; const originalFetch=window.fetch;
          window.fetch=(url,options)=>{if(String(url).includes('/experiment'))
          window.__experimentSignals.push({url:String(url),signal:options?.signal});
          return originalFetch(url,options);};""")
        response = await page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
        assert response.status == 200
        await page.locator("[data-research-strategy]").click()
        dialog = page.locator("[data-strategy-dialog]")
        await dialog.locator('[data-strategy-action="experiment-mode"]').click()
        await expect(dialog.locator('[data-study-action="new"]')).to_be_enabled()
        await dialog.locator('[data-study-action="new"]').click()
        form = dialog.locator("[data-study-form]")
        await form.get_by_role("button", name="填入演示参数").click()
        await form.locator('[name="thesis"]').fill("Synthetic matched family comparison")
        await form.locator('[name="reason"]').fill("Freeze before the entry window")
        start = data.time["now"]
        windows = {
            "development_start": start - timedelta(days=120),
            "development_end": start - timedelta(days=60),
            "validation_start": start - timedelta(days=60),
            "validation_end": start - timedelta(seconds=1),
            "test_start": start + timedelta(seconds=1),
            "test_end": start + timedelta(days=30),
        }
        for name, value in windows.items():
            await form.locator(f'[name="{name}"]').fill(value.isoformat().replace("+00:00", "Z"))
        await form.locator('[name="embargo_bars"]').evaluate(
            "node=>{node.closest('details').open=true}"
        )
        await form.locator('[name="embargo_bars"]').fill("0")
        await form.get_by_role("button", name="核验三族共同参数").click()
        await expect(dialog.locator('[data-study-action="register"]')).to_be_visible()
        assert (
            await dialog.locator('[name="equity"], [name="leverage"], [name="risk_budget"]').count()
            == 0
        )
        await dialog.locator('[data-study-action="register"]').click()
        await expect(dialog.locator("[data-study-summary]")).to_contain_text("参数尝试 1")
        await expect(dialog.locator('[data-study-action="preview"]')).to_be_enabled()
        await dialog.locator('[data-study-action="preview"]').click()
        await expect(dialog.locator('[data-study-action="register-opportunity"]')).to_be_enabled(
            timeout=30000
        )
        await dialog.locator('[data-study-action="register-opportunity"]').click()
        await expect(dialog.locator("[data-study-status]")).to_contain_text("本批登记未全部确认")
        await expect(dialog.locator("[data-study-batch-status]")).to_contain_text("1/3")
        first_writes = [
            (b, reply)
            for path, b, status, reply in data.records["requests"]
            if path.endswith("/strategies") and b is not None and status == 201
        ]
        assert len(first_writes) == 2
        await page.screenshot(
            path=str(out / f"experiment-{viewport[0]}-partial.png"), full_page=True
        )
        await dialog.locator('[data-strategy-action="dismiss"]').click()
        if viewport[0] < 681:
            await page.locator('[data-shell-action="open-nav"]').click()
        await page.locator('[data-shell-action="toggle-tools"]').click()
        await page.locator('.app-sidebar [data-page-link="knowledge-base"]').click()
        await expect(page.locator(".knowledge-workspace")).to_be_visible()
        if viewport[0] < 681:
            await page.locator('[data-shell-action="open-nav"]').click()
        await page.locator('.app-sidebar [data-page-link="research-workbench"]').click()
        await page.locator("[data-research-strategy]").click()
        await dialog.locator('[data-strategy-action="experiment-mode"]').click()
        await expect(dialog.locator('[data-study-action="register-opportunity"]')).to_be_enabled()
        await dialog.locator('[data-study-action="register-opportunity"]').click()
        await expect(dialog.locator("[data-study-batch-status]")).to_contain_text(
            "事前清单已确认", timeout=30000
        )
        all_writes = [
            (b, reply)
            for path, b, status, reply in data.records["requests"]
            if path.endswith("/strategies") and b is not None and status == 201
        ]
        assert len(all_writes) == 4 and all_writes[2] == all_writes[1]
        await dialog.locator('[data-experiment-action="snapshot"]').click()
        await expect(dialog.locator("[data-experiment-detail]")).to_contain_text("已有评估 0 个")
        await expect(dialog.locator('[data-experiment-split="test"]')).to_contain_text("未评估")
        await dialog.locator('[data-study-action="evaluate"]').click()
        await expect(dialog.locator("[data-study-evaluation]")).to_contain_text("评估第1版")
        await dialog.locator('[data-experiment-action="snapshot"]').click()
        await expect(dialog.locator("[data-experiment-detail]")).to_contain_text("已有评估 1 个")
        first_report_id = await dialog.locator("[data-experiment-report]").get_attribute(
            "data-experiment-report"
        )
        revision = await data.domain.get(all_writes[0][1]["revision_id"], tenant_id="local")
        future = await evaluation(data.domain, revision)
        data.time["now"] = future.published_at
        data.sources["4h"] = future.snapshot_id
        data.state["price_snapshots"][future.snapshot_id] = future.model_dump(mode="json")
        history = await data.domain.publications.history(future)
        data.state["price_histories"][future.snapshot_id] = history
        data.state["price_charts"][future.snapshot_id] = build_research_chart(
            future, history, 120
        ).model_dump(mode="json")
        await page.evaluate("""
          Object.defineProperty(document,'hidden',{configurable:true,value:true});
          document.dispatchEvent(new Event('visibilitychange'));
          Object.defineProperty(document,'hidden',{configurable:true,value:false});
          document.dispatchEvent(new Event('visibilitychange'));
        """)
        await expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-snapshot-id", future.snapshot_id
        )
        # Existing page visibility handling closes/pauses detail dialogs.
        # Reopen explicitly rather than asserting against a hidden modal.
        await page.locator("[data-research-strategy]").click()
        await dialog.locator('[data-strategy-action="experiment-mode"]').click()
        await expect(dialog.locator('[data-study-action="evaluate"]')).to_be_enabled()
        await dialog.locator('[data-study-action="evaluate"]').click()
        await expect(dialog.locator("[data-study-evaluation]")).to_contain_text("评估第2版")
        actual_result = next(
            payload
            for path, body, status, payload in reversed(data.records["requests"])
            if path.endswith("/experiment-evaluations") and body and status == 201
        )
        assert any(row["net_return_percent"] is not None for row in actual_result["rows"])
        await dialog.locator('[data-experiment-action="snapshot"]').click()
        await expect(dialog.locator("[data-experiment-report]")).not_to_have_attribute(
            "data-experiment-report", first_report_id
        )
        assert await page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        assert (
            await dialog.locator('[data-strategy-action="dismiss"]').evaluate(
                "el=>getComputedStyle(el).whiteSpace"
            )
            == "nowrap"
        )
        await dialog.locator("[data-study-reports]").scroll_into_view_if_needed()
        for details in await dialog.locator("[data-experiment-report] details").all():
            await details.evaluate("el=>el.open=true")
        await dialog.locator("[data-experiment-report] header").scroll_into_view_if_needed()
        await page.screenshot(
            path=str(out / f"experiment-{viewport[0]}-report.png"), full_page=True
        )
        await dialog.locator('[data-experiment-split="test"]').scroll_into_view_if_needed()
        await page.screenshot(
            path=str(out / f"experiment-{viewport[0]}-holdout.png"), full_page=True
        )
        data.records["read_failure"] = True
        await dialog.locator('[data-study-action="catalog"]').click()
        await expect(dialog.locator("[data-study-catalog]")).to_contain_text("保留上次索引")
        await expect(dialog.locator("[data-experiment-detail]")).to_contain_text("已有评估 1 个")
        data.records["read_failure"] = False
        data.records["hold"] = True
        await dialog.locator('[data-study-action="catalog"]').click()
        await page.wait_for_function(
            "window.__experimentSignals.at(-1)?.url.includes('experiment-catalog')"
        )
        await dialog.locator('[data-strategy-action="dismiss"]').click()
        assert await page.evaluate("window.__experimentSignals.at(-1).signal.aborted")
        data.records["hold"] = False
        data.records["gate"].set()
        await page.wait_for_timeout(100)
        assert not errors, errors
        assert all("net::ERR_FAILED" in line or "503" in line for line in console), console
        await browser.close()
    async with data.domain.database.session_factory() as session:
        rows = (await session.scalars(select(EventStore))).all()
        assert sum(row.event_type == "research.strategy_revision.v1" for row in rows) == 3
        assert sum(row.event_type == "research.experiment_opportunity.v1" for row in rows) == 1
        assert sum(row.event_type == "research.experiment_evaluation.v1" for row in rows) == 2
        assert sum(row.event_type == "research.experiment_report.v1" for row in rows) == 3
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0
        database = Path(session.bind.url.database)
    audit = inventory_archive(database, data.domain.publications.documents.root)
    assert not audit.issues, [(i.root_id, i.code) for i in audit.issues]
