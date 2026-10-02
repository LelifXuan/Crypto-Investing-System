"""guide-fab flaky 诊断工具（保留在仓库供专项排查复用）。

完整复刻 test_knowledge_user_guides 的测试序列（含 capture_workbench 截图时序），
挂全局事件追踪（keydown/click/pointerdown capture + hidden 属性 MutationObserver），
循环跑到 reload 后面板未恢复展开为止，输出关闭事件的完整 trace。
"""

import sys
import time

sys.path.insert(0, "tests")

from pathlib import Path  # noqa: E402

from playwright.sync_api import sync_playwright  # noqa: E402
from test_strategy_operator_commands import install_strategy_fixture  # noqa: E402

BASE = "http://127.0.0.1:8002"
SHOTS = Path(__file__).resolve().parents[2] / "audit-artifacts" / "perf-probe" / "shots"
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


def reveal_navigation(page):
    opener = page.get_by_role("button", name="打开导航", exact=True)
    if opener.is_visible():
        opener.click()


def wait_true(fn, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


def run_once(browser, pid, route, width, height, attempt):
    page = browser.new_page(
        viewport={"width": width, "height": height}, reduced_motion="reduce"
    )
    install_strategy_fixture(page)
    page.add_init_script(INIT.replace("%KEY%", f"{KEY}.{pid}"))
    page.goto(f"{BASE}{route}")
    fab = page.locator(".page-guide-fab")
    fab.wait_for(state="attached")
    reveal_navigation(page)
    panel = page.locator(f"#{fab.get_attribute('aria-controls')}")
    assert panel.is_hidden()
    fab.click()
    assert wait_true(lambda: panel.is_visible())
    page.screenshot(path=str(SHOTS / f"flake-{attempt}-open.png"))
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
    page.reload()
    restored = wait_true(lambda: panel.is_visible(), timeout=5.0)
    trace = page.evaluate("window.__trace")
    ls = page.evaluate(f"localStorage.getItem('{KEY}.{pid}')")
    print(
        f"attempt {attempt} ({pid} {width}x{height}): before_ok={ok_before} "
        f"restored={restored} ls_after_reload={ls}"
    )
    if not restored:
        print("--- TRACE (failure) ---")
        for row in trace:
            print("   ", row)
        page.screenshot(path=str(SHOTS / f"flake-{attempt}-FAIL.png"))
    page.close()
    return restored


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    cases = [
        ("monitoring-overview", "/monitoring-page", 1100, 800),
        ("ai-strategy", "/strategy-page", 1100, 800),
        ("btc-derivatives", "/btc-derivatives-page", 390, 844),
    ]
    failures = 0
    for attempt in range(1, 13):
        pid, route, w, h = cases[(attempt - 1) % len(cases)]
        if not run_once(browser, pid, route, w, h, attempt):
            failures += 1
            break
    print(f"done, failures={failures}")
    browser.close()
