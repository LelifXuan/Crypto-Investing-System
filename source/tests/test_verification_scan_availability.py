"""Real DOM verifies cold scan semantics; no backend or network is used."""

import pytest
from playwright.sync_api import sync_playwright
from verify_pages import verify_ai_strategy_data


@pytest.mark.parametrize(
    "count,label,status,disabled,expected_reason",
    [
        (15, "数据不足", "12 个单元数据更新中 · 部分周期数据不足", True, "pending-data-shell"),
        (15, "数据更新中", "扫描更新中", True, "pending-data-shell"),
        (15, "数据不足", "", True, None),
        (14, "数据更新中", "扫描更新中", True, None),
        (15, "unknown", "扫描更新中", True, None),
        (15, "更新失败", "扫描更新中", True, None),
        (15, "更新失败", "本轮更新失败，系统将自动重试", True, "failed-refresh-shell"),
        (15, "更新失败", "本轮更新失败", True, None),
        (15, "数据更新中", "本轮更新失败，系统将自动重试", True, None),
        (15, "数据更新中", "扫描更新中", False, None),
    ],
)
def test_scan_availability_checks_buttons_and_requires_complete_explicit_state(
    monkeypatch, count, label, status, disabled, expected_reason
):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        buttons = "".join(
            f'<td class="scan-cell-pending"><button class="scan-cell-btn" '
            f"{'disabled' if disabled else ''}>{'数据更新中' if i < 12 else label}</button></td>"
            for i in range(count)
        )
        page.set_content(
            '<main class="strategy-scan-page">'
            f'<p class="scan-status-line">{status}</p>'
            f'<table class="scan-matrix-table"><tbody><tr>{buttons}</tr></tbody></table>'
            '<div id="strategy-scan-ranked"></div></main>'
        )
        # The DOM is settled. Reduce only the missing-control wait, retaining
        # actual selectors, disabled checks and the verifier's exception branch.
        # 2026-11-25：合成等待 30ms 在负载机上抖动致 verifier 走异常分支；
        # 提到 300ms 仍远小于生产 5000ms，断言语义不变，只消调度抖动。
        wait = page.wait_for_selector
        monkeypatch.setattr(
            page,
            "wait_for_selector",
            lambda selector, **kw: wait(selector, **{**kw, "timeout": 300}),
        )
        page.set_default_timeout(300)
        valid, reason = verify_ai_strategy_data(page)
        assert valid is (expected_reason is not None), reason
        if expected_reason:
            assert reason == expected_reason
        browser.close()


def test_failed_refresh_can_mix_disabled_published_and_unavailable_cells(monkeypatch):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        cells = (
            '<td class="scan-cell-wait"><button class="scan-cell-btn" disabled>无机会</button></td>'
            * 3
            + '<td class="scan-cell-pending">'
            '<button class="scan-cell-btn" disabled>更新失败</button></td>' * 12
        )
        page.set_content(
            '<main class="strategy-scan-page">'
            '<p class="scan-status-line">本轮更新失败，系统将自动重试</p>'
            f'<table class="scan-matrix-table"><tbody><tr>{cells}</tr></tbody></table>'
            '<div id="strategy-scan-ranked"></div></main>'
        )
        wait = page.wait_for_selector
        monkeypatch.setattr(
            page,
            "wait_for_selector",
            lambda selector, **kw: wait(selector, **{**kw, "timeout": 300}),
        )
        page.set_default_timeout(300)
        assert verify_ai_strategy_data(page) == (True, "failed-refresh-shell")
        page.locator("#strategy-scan-ranked").evaluate(
            "element => { element.innerHTML = "
            "'<article class=scan-ranked-card>虚假机会</article>'; }"
        )
        valid, _ = verify_ai_strategy_data(page)
        assert not valid
        browser.close()


def test_ready_cell_arriving_at_timeout_is_still_checked_in_detail(monkeypatch):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        cells = (
            '<td class="scan-cell-pending"><button class="scan-cell-btn" disabled>'
            "数据准备中</button></td>"
        ) * 15
        page.set_content(
            '<main class="strategy-scan-page">'
            '<p class="scan-status-line">12 个单元数据准备中</p>'
            f'<table class="scan-matrix-table"><tbody><tr>{cells}</tr></tbody></table>'
            '<div id="strategy-scan-ranked"></div></main>'
        )
        wait = page.wait_for_selector

        def publish_at_timeout(selector, **kwargs):
            if selector == ".scan-cell-btn:not([disabled])":
                page.locator(".scan-cell-btn").first.evaluate("""button => {
                  button.disabled = false;
                  button.textContent = '无机会';
                  button.onclick = () => document.body.insertAdjacentHTML(
                    'beforeend', '<aside id="strategy-detail-panel">'
                    + '<div class="strategy-detail-pending">等待快照</div></aside>'
                  );
                }""")
                raise TimeoutError("cell became ready as the wait expired")
            return wait(selector, **kwargs)

        monkeypatch.setattr(page, "wait_for_selector", publish_at_timeout)
        assert verify_ai_strategy_data(page) == (True, "unpublished-detail-shell")
        browser.close()
