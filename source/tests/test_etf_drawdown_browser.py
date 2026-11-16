"""The ETF page must distinguish observed and unavailable drawdown."""

import os
from datetime import date
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_etf_page_data_display_browser import install_etf_data
from test_etf_simulation_drawdown import _simulation


@pytest.mark.parametrize(
    ("missing", "amount", "note"),
    [
        (set(), "-50%", "排除定投入金，含假设费用"),
        ({("159201", date(2025, 3, 5))}, "-50%", "缺 1 日行情，可能低估"),
        ({("159201", date(2025, 3, 7))}, "暂不可用", "净值数据不足"),
    ],
)
def test_strategy_drawdown_and_data_coverage_are_rendered(base_url, missing, amount, note):
    result = _simulation(prices={date(2025, 3, 7): 0.5}, missing=missing)
    result["meta"].update(data_source="fixture", price_basis="unadjusted")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )
        install_etf_data(page, simulation=result)
        response = page.goto(base_url + "/ashare-etf-page", wait_until="domcontentloaded")
        assert response.status == 200
        card = page.locator(".etf-equity-stat").filter(has_text="净值最大回撤")
        expect(card).to_contain_text(amount)
        expect(card).to_contain_text(note)
        expect(page.locator(".etf-equity-stat").filter(has_text="策略累计投入")).to_contain_text(
            "14,000"
        )
        expect(page.locator("#etf-equity-curve")).to_contain_text(
            "曲线是包含定投的账户权益；净值回撤排除新增投入"
        )
        expect(page.locator("#etf-equity-canvas")).to_be_visible()
        if not missing and (output := os.getenv("WORKBENCH_SCREENSHOT_DIR")):
            # The controlled scenario uses 7,000 initial and 7,000 periodic;
            # align the controls with the synthetic response before capture.
            page.evaluate("""() => {
                document.querySelector('#etf-equity-initial-capital').value = '7000';
                document.querySelector('#etf-equity-monthly-amount').value = '7000';
            }""")
            destination = Path(output)
            destination.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(destination / "etf-drawdown.png"), full_page=True)
        assert not errors
        browser.close()
