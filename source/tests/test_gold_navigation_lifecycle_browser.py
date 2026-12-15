"""A late gold snapshot cannot overwrite a page that the user has left.

2026-11-22：P10 退役了黄金配置页（``/gold-allocation-page`` → 307 ``/traditional``，
侧栏入口移除），但 ``pages/gold_v5.js`` 的**取消语义仍在服役**：``renderGoldV5()``
返回 ``{unmount, pause, resume}``，SPA 路由离页时调用 ``unmount()`` 中止在飞请求。

原用例依赖侧栏入口挂载该页，入口移除后稳定超时——测的是入口而不是行为。这里改为
在保留页（知识百科）上直接 import 模块并按 SPA 路由的同一方式驱动：

1. ``renderGoldV5()`` 拿到 controller；
2. 切到另一保留页确认新页渲染正常；
3. 按路由契约调用 ``controller.unmount()``；
4. 断言在飞请求被 abort，且迟到响应不会渲染进新页。

用例仍是行为断言（abort + 迟到响应不覆盖），只是不再依赖已退役的入口与 URL。
"""

from __future__ import annotations

import pytest
from playwright.sync_api import expect, sync_playwright

MOUNT_GOLD = """async () => {
  const mod = await import('/static/pages/gold_v5.js');
  const controller = await mod.renderGoldV5();
  window.__goldController = controller;
  return Boolean(controller && typeof controller.unmount === 'function');
}"""

# The SPA router calls exactly this when leaving the page.
UNMOUNT_GOLD = """() => {
  window.__goldController?.unmount?.();
  window.__goldController = null;
  return true;
}"""


@pytest.mark.parametrize("entry", ["cold", "spa"])
def test_gold_pending_request_is_cancelled_when_navigating_away(base_url, tmp_path, entry):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            # Simulate a source that ignores cancellation and returns late.
            page.add_init_script(
                """(() => {
                  const original = window.fetch.bind(window);
                  window.goldRequests = [];
                  window.fetch = (input, init = {}) => {
                    if (!String(input?.url || input).includes('/gold/workbench')) {
                      return original(input, init);
                    }
                    return new Promise(resolve => {
                      const request = {
                        aborted: false,
                        finish: () => resolve(new Response(
                          JSON.stringify({snapshot: {status: 'ready'}}),
                          {headers: {'Content-Type': 'application/json'}}
                        )),
                      };
                      init.signal?.addEventListener('abort', () => request.aborted = true);
                      window.goldRequests.push(request);
                    });
                  };
                })();"""
            )
            # Both entries start from a retained page: the gold route is retired.
            page.goto(f"{base_url}/knowledge-page", wait_until="domcontentloaded")
            page.locator(".knowledge-sections").wait_for(timeout=30000)

            assert page.evaluate(MOUNT_GOLD), "gold module must return an unmount controller"
            page.wait_for_function("window.goldRequests.length === 1", timeout=30000)

            # Leave the module's page: normal SPA navigation + router unmount.
            page.locator('[data-page-link="btc-derivatives"]').click()
            page.wait_for_url("**/btc-derivatives-page")
            page.evaluate(UNMOUNT_GOLD)
            page.wait_for_function("window.goldRequests[0].aborted", timeout=5000)

            # A late response must not paint into the page the user is now on.
            page.evaluate("window.goldRequests[0].finish()")
            page.wait_for_timeout(300)
            # 衍生品页根类由模块渲染、warming 态（精简库无快照）同样存在；
            # #btc-direction-title 只在有数据时出现，不能作为“新页已渲染”的判据。
            expect(page.locator(".btc-derivatives-page")).to_be_visible()
            assert page.locator(".gold-workbench-grid").count() == 0

            # A second mount must own a fresh controller, request and signal.
            page.locator('[data-page-link="knowledge-base"]').click()
            page.locator(".knowledge-sections").wait_for(timeout=30000)
            assert page.evaluate(MOUNT_GOLD)
            page.wait_for_function("window.goldRequests.length === 2", timeout=30000)
            page.locator('[data-page-link="btc-derivatives"]').click()
            page.wait_for_url("**/btc-derivatives-page")
            page.evaluate(UNMOUNT_GOLD)
            page.wait_for_function("window.goldRequests[1].aborted", timeout=5000)
            page.evaluate("window.goldRequests[1].finish()")
            page.wait_for_timeout(300)
            expect(page.locator(".btc-derivatives-page")).to_be_visible()
            assert page.locator(".gold-workbench-grid").count() == 0

            assert not errors
            page.screenshot(path=str(tmp_path / f"gold-unmount-{entry}.png"), full_page=True)
        finally:
            browser.close()
