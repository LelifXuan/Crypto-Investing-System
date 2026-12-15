"""guide-fab flaky 诊断工具（保留在仓库供专项排查复用）。

复用 test_knowledge_user_guides 的在役页面和截图时序，
挂全局事件追踪（keydown/click/pointerdown capture + hidden 属性 MutationObserver），
循环跑到 reload 后面板未恢复展开为止，输出关闭事件的完整 trace。
"""

import os
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from test_knowledge_user_guides import PAGES, reveal_navigation
from test_strategy_operator_commands import install_strategy_fixture
from test_workbench_browser_contract import BASE_URL, capture_workbench

KEY = "terminal.guide.expanded"

INIT = """
window.__trace = [];
const record = (what, extra) => window.__trace.push([
  Math.round(performance.now()), what, extra || "",
]);
document.addEventListener("keydown", (e) => record(
  "keydown", e.key + " defaultPrevented=" + e.defaultPrevented
    + " target=" + (e.target && e.target.className || "").toString().slice(0, 40),
), true);
document.addEventListener("click", (e) => record(
  "click", "target=" + (e.target && e.target.className || "").toString().slice(0, 40),
), true);
document.addEventListener("pointerdown", (e) => record(
  "pointerdown", "target=" + (e.target && e.target.className || "").toString().slice(0, 40),
), true);
new MutationObserver((muts) => {
  for (const m of muts) {
    if (m.type === "attributes" && m.attributeName === "hidden") {
      record("panel-hidden", m.target.hidden
        + " ls=" + localStorage.getItem("%KEY%"));
    }
    if (m.type === "attributes" && m.attributeName === "aria-expanded") {
      record("fab-expanded", m.target.getAttribute("aria-expanded"));
    }
    if (m.type === "childList") {
      for (const n of m.addedNodes) {
        if (n.nodeType === 1 && n.classList && n.classList.contains("page-guide-fab")) {
          record("fab-mounted", "");
        }
      }
      for (const n of m.removedNodes) {
        if (n.nodeType === 1 && n.classList && n.classList.contains("page-guide-fab")) {
          record("fab-unmounted", "");
        }
      }
    }
  }
}).observe(document.documentElement, {
  subtree: true, attributes: true, childList: true,
  attributeFilter: ["hidden", "aria-expanded"],
});
"""


def wait_true(fn, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


def run_once(browser, pid, route, width, height, attempt):
    page = browser.new_page(viewport={"width": width, "height": height}, reduced_motion="reduce")
    install_strategy_fixture(page)
    page.add_init_script(INIT.replace("%KEY%", f"{KEY}.{pid}"))
    page.goto(f"{BASE_URL}{route}")
    fab = page.locator(".page-guide-fab")
    fab.wait_for(state="attached")
    reveal_navigation(page)
    panel = page.locator(f"#{fab.get_attribute('aria-controls')}")
    assert panel.is_hidden()
    fab.click()
    assert wait_true(lambda: panel.is_visible())
    capture_workbench(page, f"flake-{attempt}-open")
    fab.click()
    assert wait_true(lambda: panel.is_hidden())
    fab.press("Enter")
    assert wait_true(lambda: panel.is_visible())
    page.keyboard.press("Escape")
    if panel.is_visible():
        page.keyboard.press("Escape")
    assert wait_true(lambda: panel.is_hidden())
    reveal_navigation(page)
    fab.press("Space")
    ok_before = wait_true(lambda: panel.is_visible())
    before_reload = page.evaluate("window.__trace")
    page.reload()
    restored = wait_true(lambda: panel.is_visible(), timeout=5.0)
    trace = page.evaluate("window.__trace")
    ls = page.evaluate(f"localStorage.getItem('{KEY}.{pid}')")
    print(
        f"attempt {attempt} ({pid} {width}x{height}): before_ok={ok_before} "
        f"restored={restored} ls_after_reload={ls}"
    )
    if not (ok_before and restored):
        for phase, rows in (("before reload", before_reload), ("after reload", trace)):
            print(phase, rows)
        capture_workbench(page, f"flake-{attempt}-FAIL")
    page.close()
    return ok_before and restored


if __name__ == "__main__":
    os.environ.setdefault(
        "WORKBENCH_SCREENSHOT_DIR", str(Path(__file__).resolve().parents[1] / "reports/guide-flake")
    )
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for attempt in range(1, 13):
            for pid, route in PAGES:
                if not run_once(browser, pid, route, 2560, 1440, attempt):
                    raise SystemExit(1)
        browser.close()
