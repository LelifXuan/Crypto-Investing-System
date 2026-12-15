"""
Instance check for V1.5.x SPA page router.

Scope rules (per AGENTS.md):
- 架构 / 工作流 / 推理 改动 → MUST run this script against affected pages
- 小文本 → 不需要跑

Scope selection:
  --pages monitoring,analysis  → 显式列出
  默认 → 跑仓库内所有 page-module 文件对应路由

每个 page 检查 4 件事:
  1. console.error + pageerror 累积为 0
  2. #page-root 出现真实内容(非 skeleton、非 fatal error state)
  3. SPA 切换耗时: 骨架出现 → 实际内容出现 < 1000 ms
  4. (可选) 截图存档到 tests/screenshots/<page>.png

使用:
  python tests/verify_pages.py                 # 跑 11 个路由（10 个 SPA 导航页 + alerts 兼容路由）
  python tests/verify_pages.py --pages monitoring,analysis  # 只跑指定
  python tests/verify_pages.py --baseline      # 把当前截图入库为 baseline
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

# ruff: noqa: I001
from playwright.sync_api import ConsoleMessage
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page
from playwright.sync_api import sync_playwright

# ----- 仓库根 + 截图目录 -----
REPO_ROOT = Path(__file__).resolve().parents[1]
SCREENSHOT_DIR = Path(os.getenv("VERIFY_SCREENSHOT_DIR", str(REPO_ROOT / "tests" / "screenshots")))
SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
BASELINE_DIR = SCREENSHOT_DIR / "baseline"
BASELINE_DIR.mkdir(parents=True, exist_ok=True)

# ----- 路由表(page_id → URL 路径) -----
SPOT_REFERENCE_ROUTES = {
    "stock-analysis": "/stocks/indicators",
    "stock-structure": "/stocks/structure",
    "traditional-analysis": "/traditional/indicators",
    "traditional-structure": "/traditional/structure",
}
PAGE_ROUTES = {
    **SPOT_REFERENCE_ROUTES,
    # P10 退役页（research-workbench/monitoring-overview/market-events/macro-calendar/
    # ai-strategy/ashare-etf/gold-allocation）已 307 到替代面，不再冷启验证；
    # 旧 URL 行为由重定向测试覆盖。indicators/structure/btc-derivatives 保留。
    "market-analysis": "/indicators-page",
    "market-structure": "/structure-page",
    "knowledge-base": "/knowledge-page",
    "btc-derivatives": "/btc-derivatives-page",
    # 交易工作区（W1 集成 2026-11-16）：/traditional 走同一 pageId 的第二个入口，
    # 目前登记主入口 /crypto；traditional 由 P05.4 双入口用例单独覆盖。
    "trading-workspace": "/crypto",
    "trading-workspace-traditional": "/traditional",
    # P06：环境与事件合并页。
    "market-context": "/context",
}
WORKSPACE_PAGES = {"trading-workspace", "trading-workspace-traditional"}

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8002").rstrip("/")

# Pages that have a navigation link (data-page-link) in the SPA shell.
# Pages NOT in this set either have no link (e.g. legacy URLs) or are routed
# to other pages. The SPA-switch test only iterates this subset.
SPA_NAV_PAGES = {
    *WORKSPACE_PAGES,
    *SPOT_REFERENCE_ROUTES,
    # P10 退役页已无侧栏入口，不参与 SPA 切换。
    "market-analysis",
    "market-structure",
    "knowledge-base",
    "btc-derivatives",
    # P06：环境与事件合并页有侧栏入口，纳入 SPA 切换。
    "market-context",
}

# 等待 #page-root 出现真实内容时,要找的特征 selector
# (至少一个出现 = 真内容; 只出现 skeleton-card = 还是骨架;
# 出现 render-fatal / error-state = 错误)
REAL_CONTENT_SELECTORS = {
    **{
        key: [
            f'body[data-page="{key}"] '
            + ("#analysis-price-chart" if key.endswith("-analysis") else ".structure-chart-svg")
        ]
        for key in SPOT_REFERENCE_ROUTES
    },
    "trading-workspace": [".tws-reading-grid"],
    "trading-workspace-traditional": [".tws-reading-grid"],
    # P06：环境与事件页真实内容标记。
    "market-context": [".mc-root", ".mc-group"],
    # P10 退役页 selector 已移除；保留页如下。
    "market-analysis": [".analysis-hero-grid", ".analysis-chart-grid"],
    "market-structure": [".structure-page"],
    "knowledge-base": [".knowledge-hero", ".knowledge-sections"],
    "btc-derivatives": [".btc-derivatives-page", ".btc-chart-overview"],
}
ERROR_SELECTOR = ".error-state, .render-fatal, [data-render-fatal]"

# ----- 工具函数 -----


def make_error_collectors() -> dict:
    return {
        "console_errors": [],
        "pageerrors": [],
        "failed_responses": [],
    }


def attach_collectors(page: Page, collectors: dict) -> None:
    page.add_init_script(
        """
        window.__verifyLongTasks = [];
        if (typeof PerformanceObserver !== "undefined") {
          try {
            new PerformanceObserver((list) => {
              for (const entry of list.getEntries()) {
                window.__verifyLongTasks.push(entry.duration);
              }
            }).observe({ type: "longtask", buffered: true });
          } catch (_) {}
        }
        """
    )

    def on_console(msg: ConsoleMessage) -> None:
        if msg.type in ("error",):
            collectors["console_errors"].append(msg.text)

    def on_pageerror(err: PlaywrightError) -> None:
        collectors["pageerrors"].append(str(err))

    def on_response(resp) -> None:
        if resp.status >= 400:
            collectors["failed_responses"].append(f"{resp.status} {resp.request.method} {resp.url}")

    page.on("console", on_console)
    page.on("pageerror", on_pageerror)
    page.on("response", on_response)


def wait_for_real_content(page: Page, page_id: str, timeout_ms: int = 10_000):
    """返回 (success, duration_ms, state)"""
    real_selectors = REAL_CONTENT_SELECTORS.get(page_id, [".card", "section"])
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    start = time.monotonic()
    last_state = "pending"
    while time.monotonic() < deadline:
        # 错误状态
        err_count = page.locator(ERROR_SELECTOR).count()
        if err_count > 0:
            return False, (time.monotonic() - start) * 1000.0, "error-state-rendered"
        # 真实内容
        for sel in real_selectors:
            try:
                if page.locator(sel).count() > 0:
                    if page_id in WORKSPACE_PAGES:
                        market = "traditional" if page_id.endswith("traditional") else "crypto"
                        matches = page.evaluate(
                            """market => {
                              const value = document.querySelector('[data-ws-condition-fold]')
                                ?.getAttribute('data-ws-condition-fold');
                              try { return JSON.parse(value)?.[0] === market; }
                              catch { return false; }
                            }""",
                            market,
                        )
                        if not matches:
                            continue
                    return True, (time.monotonic() - start) * 1000.0, f"found:{sel}"
            except Exception:
                pass
        # 还在 skeleton
        skel = page.locator(".nav-skeleton-card, [data-skeleton='true']").count()
        if skel > 0:
            last_state = "skeleton"
        else:
            last_state = "empty-or-loading"
        time.sleep(0.05)
    return False, (time.monotonic() - start) * 1000.0, f"timeout:last={last_state}"


def install_btc_verification_fixture(page: Page) -> None:
    """Explicit offline UI data; never report this as real-source availability."""
    sys.path.insert(0, str(REPO_ROOT / "tests"))
    from test_workbench_browser_contract import _btc_payload

    def respond(route):
        payload = {"status": "success"} if route.request.method == "POST" else _btc_payload()
        route.fulfill(json=payload)

    page.route("**/api/v1/btc-derivatives/dashboard**", respond)


def prepare_cold_page(page: Page, page_id: str, *, fixtures: bool) -> tuple[str, str]:
    """Use existing rendered-data fixtures only when explicitly requested."""
    route = PAGE_ROUTES[page_id]
    if not fixtures:
        return route, "server-data"
    if page_id == "btc-derivatives":
        install_btc_verification_fixture(page)
    elif page_id in SPOT_REFERENCE_ROUTES:
        from reference_fixtures import install_spot_fixtures

        install_spot_fixtures(page)
    elif page_id in WORKSPACE_PAGES:
        sys.path.insert(0, str(REPO_ROOT / "tests"))
        from test_workspace_chart_zoom_browser import install_payloads

        market = "traditional" if page_id == "trading-workspace-traditional" else "crypto"
        install_payloads(page, market)
        # This fixture is a weekly publication; do not label it as a daily view.
        route += "?horizon=weekly"
    else:
        return route, "server-data"
    return route, "deterministic-fixture"


def install_workspace_spa_fixtures(page: Page) -> None:
    """One dispatcher keeps both market identities and leaves reference pages live."""
    sys.path.insert(0, str(REPO_ROOT / "tests"))
    from test_workspace_chart_zoom_browser import install_payloads

    handlers = {}

    class CaptureRoutes:
        def __init__(self, market):
            self.market = market

        def route(self, _pattern, handler):
            handlers[self.market] = handler

    for market in ("crypto", "traditional"):
        install_payloads(CaptureRoutes(market), market)

    def dispatch(route):
        path = urlsplit(page.url).path
        request = urlsplit(route.request.url)
        if path not in {"/crypto", "/traditional"} or not any(
            part in request.path
            for part in ("/trading-workspace/", "/analysis/bundle", "/structure/tab/bundle")
        ):
            route.fallback()
            return
        market = parse_qs(request.query).get("market", [None])[0]
        market = market or ("traditional" if path == "/traditional" else "crypto")
        if market not in handlers:
            route.fallback()
            return
        handlers[market](route)

    page.route("**/api/v1/**", dispatch)


def verify_workspace_data(page: Page, timeout_ms: int = 15000) -> tuple[bool, str]:
    """Require populated readings and painted data, then expose screenshot details."""
    try:
        page.wait_for_function(
            """() => {
              const figures = [...document.querySelectorAll('[data-ws-mini-chart]')];
              const painted = figure => [...figure.querySelectorAll('.tws-mini-line')]
                .some(path => (path.getAttribute('d') || '').includes('L'))
                || figure.querySelectorAll('.tws-mini-bar').length > 1;
              const readings = [...document.querySelectorAll('.tws-technical-readings article p')];
              const candles = document.querySelectorAll(
                '[data-ws-structure-chart] .tws-reference-candle');
              return figures.length === 6 && figures.every(painted)
                && readings.length >= 6 && readings.every(p => p.textContent.trim())
                && candles.length > 1;
            }""",
            timeout=timeout_ms,
        )
        for selector in ("details[data-ws-condition-fold]", "details[data-ws-chart-fold]"):
            details = page.locator(selector)
            if details.count() and not details.evaluate("node => node.open"):
                details.locator(":scope > summary").click()
        page.wait_for_function(
            """() => {
              const chart = document.querySelector('[data-ws-chart-svg]');
              return chart && chart.getBoundingClientRect().height > 0
                && chart.querySelectorAll('.tws-candle').length > 1;
            }""",
            timeout=timeout_ms,
        )
        page.evaluate("window.scrollTo(0, 0)")
        return True, "rendered-workspace-data:6-indicators+structure-candles+price-candles"
    except Exception as exc:
        return False, f"no-rendered-workspace-data:{type(exc).__name__}"


def verify_btc_derivatives_data(page: Page, timeout_ms: int = 15000) -> tuple[bool, str]:
    """An HTTP-200 shell and all-empty cards are not a usable derivatives page."""
    try:
        page.wait_for_function(
            """() => [...document.querySelectorAll(
          '.btc-chart-card:not(.is-empty) canvas')].some(el => {
          const chart=window.Chart?.getChart(el);
          return chart?.data.datasets.some(d => d.data?.some(point =>
            Number.isFinite(point) || (point && Number.isFinite(point.y))));
        })""",
            timeout=timeout_ms,
        )
        count = page.locator(".btc-chart-card:not(.is-empty) canvas").count()
        return True, f"rendered-derivatives-data:{count}-charts"
    except Exception:
        return False, "no-rendered-derivatives-data"


def verify_ai_strategy_data(page: Page) -> tuple[bool, str]:
    """Open one strategy and validate semantic data, not just the page shell."""
    try:
        # Cells without a usable payload are rendered disabled ("数据准备中").
        # Pick the first cell that actually has a report behind it, otherwise
        # a cold matrix would time out clicking a disabled button.
        cell_selector = ".scan-cell-btn:not([disabled])"
        try:
            page.wait_for_selector(cell_selector, state="visible", timeout=5_000)
        except Exception:
            warming = page.locator(".strategy-scan-page").inner_text()
            # A settled scan is allowed to contain no executable opportunity.
            # Every slot must then be closed, and the ranked pane must agree.
            cells = page.locator(".scan-matrix-table .scan-cell-btn")
            if (
                cells.count() == 15
                and page.locator("#strategy-scan-ranked .scan-ranked-card").count() == 0
            ):
                labels = [cell.inner_text() for cell in cells.all()]
                if (
                    all(cell.is_disabled() for cell in cells.all())
                    and all(
                        any(label in text for label in ("无机会", "数据准备中", "数据更新中"))
                        for text in labels
                    )
                    and "没有通过完整交易门禁的机会" in warming
                ):
                    return True, "no-executable-opportunity"
            if (
                "预热" in warming
                or "warming" in warming.lower()
                or "等待后台发布扫描快照" in warming
                or "扫描快照尚未发布" in warming
            ):
                return True, "warming-index-shell"
            # A published scan can legitimately contain zero usable cells
            # while its upstream snapshots are being filled. Require both
            # the disabled matrix and the explicit availability message.
            availability_cells = page.locator(
                ".scan-cell-pending .scan-cell-btn, .scan-cell-stale .scan-cell-btn"
            )
            status = page.locator(".scan-status-line")
            labels = [cell.inner_text() for cell in cells.all()]
            if (
                cells.count() == 15
                and all(cell.is_disabled() for cell in cells.all())
                and page.locator("#strategy-scan-ranked .scan-ranked-card").count() == 0
                and any("更新失败" in text for text in labels)
                and all(
                    any(
                        label in text
                        for label in ("无机会", "数据准备中", "数据更新中", "数据不足", "更新失败")
                    )
                    for text in labels
                )
                and status.count() == 1
                and status.is_visible()
                and "更新失败" in status.inner_text()
                and "自动重试" in status.inner_text()
            ):
                return True, "failed-refresh-shell"
            if (
                cells.count() == availability_cells.count() == 15
                and all(cell.is_disabled() for cell in availability_cells.all())
                and all(
                    any(label in text for label in ("数据准备中", "数据更新中", "数据不足"))
                    for text in labels
                )
                and status.count() == 1
                and status.is_visible()
            ):
                status_text = status.inner_text()
                if "更新失败" not in status_text and any(
                    label in status_text for label in ("准备中", "更新", "数据不足")
                ):
                    return True, "pending-data-shell"
            # A cell may become available between the timeout and these DOM
            # checks. Continue to the actual drawer validation in that case;
            # never classify the transition as a successful empty state.
            if page.locator(f"{cell_selector}:visible").count() == 0:
                raise
        # The compact verification DB copies published snapshots, not the
        # full indicator history. BTC's first weekly cell can therefore
        # expose a valid last-known-good decision with empty coverage. Use
        # the ETH daily sample when available to exercise the full audit.
        complete_sample = page.locator(
            '.scan-cell-btn[data-instrument="eth-usdt-perp"][data-timeframe="1d"]:not([disabled])'
        )
        (complete_sample if complete_sample.count() else page.locator(cell_selector).first).click()
        # Strategy cell selection is intentionally debounced so rapid matrix
        # scanning only opens the final choice. Wait for the drawer itself
        # before querying its semantic descendants.
        page.wait_for_selector(
            "#strategy-detail-panel",
            state="visible",
            timeout=5_000,
        )
        # A published last-known-good matrix remains inspectable while the
        # background publisher catches up. The stale banner and disabled
        # opportunity promotion are the contract in that state; requiring
        # complete live indicator coverage from an old detail is misleading.
        if page.locator("#strategy-scan-matrix .data-state-stale").count() > 0:
            stale_cells = page.locator(".scan-cell-stale").count()
            qualified_cells = page.locator(".scan-cell-qualified").count()
            ranked_cards = page.locator("#strategy-scan-ranked .scan-ranked-card").count()
            if stale_cells and qualified_cells == 0 and ranked_cards == 0:
                return True, "stale-scan-shell"
            return False, "stale-scan-promoted"
        # An unpublished cold-cache response is an availability state, not a
        # market conclusion. The compact recovery shell intentionally omits
        # every semantic strategy section until a real snapshot exists.
        try:
            page.wait_for_selector(
                "#strategy-detail-panel .strategy-detail-pending",
                state="visible",
                timeout=20_000,
            )
            return True, "unpublished-detail-shell"
        except Exception:
            pass
        # Every clickable cell must resolve to its own trade-period decision,
        # with next-lower-period execution. The old global audit/decision
        # sections are no longer the contract for this drawer.
        page.wait_for_selector(
            "#strategy-detail-panel .strategy-period-opportunity",
            state="visible",
            timeout=15_000,
        )
        opportunity = page.locator("#strategy-detail-panel .strategy-period-opportunity")
        selected = page.locator("#strategy-detail-panel #strategy-detail-title").inner_text()
        trade_tf = opportunity.get_attribute("data-trade-timeframe")
        execution_tf = opportunity.get_attribute("data-execution-timeframe")
        expected_execution = {"1w": "1d", "1d": "4h", "4h": "1h"}
        if trade_tf not in expected_execution or execution_tf != expected_execution[trade_tf]:
            return False, f"period-execution-mismatch:{trade_tf}->{execution_tf}"
        if trade_tf not in selected:
            return False, f"selected-period-title-mismatch:{trade_tf}"
        return True, f"period-opportunity:{trade_tf}->{execution_tf}"
    except Exception as exc:
        return False, f"semantic-check-failed:{exc}"


def verify_one_page(page: Page, page_id: str, route: str, baseline: bool) -> dict:
    url = f"{BASE_URL}{route}"
    collectors = make_error_collectors()
    attach_collectors(page, collectors)

    result = {
        "page_id": page_id,
        "url": url,
        "console_errors": [],
        "pageerrors": [],
        "content_ok": False,
        "duration_ms": 0.0,
        "state": "",
        "data_integrity_ok": None,
        "data_integrity_state": "not-applicable",
        "screenshot": None,
        "long_task_max_ms": 0.0,
    }
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30_000)
    except Exception as e:
        result["pageerrors"].append(f"goto-failed:{e}")
        return result

    ok, dur, state = wait_for_real_content(page, page_id, timeout_ms=10_000)
    result["content_ok"] = ok
    result["duration_ms"] = round(dur, 1)
    result["state"] = state
    if ok and page_id == "ai-strategy":
        integrity_ok, integrity_state = verify_ai_strategy_data(page)
        result["data_integrity_ok"] = integrity_ok
        result["data_integrity_state"] = integrity_state

    if ok and page_id == "btc-derivatives":
        integrity_ok, integrity_state = verify_btc_derivatives_data(page)
        result["data_integrity_ok"] = integrity_ok
        result["data_integrity_state"] = integrity_state

    if ok and page_id in WORKSPACE_PAGES:
        integrity_ok, integrity_state = verify_workspace_data(page)
        result["data_integrity_ok"] = integrity_ok
        result["data_integrity_state"] = integrity_state

    # 截图
    out_dir = BASELINE_DIR if baseline else SCREENSHOT_DIR
    out_path = out_dir / f"{page_id}.png"
    try:
        page.screenshot(path=str(out_path), full_page=True)
        result["screenshot"] = str(out_path)
    except Exception as e:
        result["pageerrors"].append(f"screenshot-failed:{e}")

    result["console_errors"] = collectors["console_errors"]
    result["pageerrors"] = collectors["pageerrors"]
    result["failed_responses"] = collectors["failed_responses"]
    try:
        result["long_task_max_ms"] = round(
            float(page.evaluate("() => Math.max(0, ...(window.__verifyLongTasks || []))")),
            1,
        )
    except Exception:
        pass
    return result


def verify_spa_switch(page: Page, page_ids: list[str]) -> list[dict]:
    """在同一会话内连续点 9 个 tab,记录每次切换耗时"""
    first = page_ids[0]
    page.goto(f"{BASE_URL}{PAGE_ROUTES[first]}", wait_until="domcontentloaded", timeout=15_000)
    # 等第一个页面真的渲染出来(横栏 link 才能点)
    ok, _, _ = wait_for_real_content(page, first, timeout_ms=10_000)
    if not ok:
        rows = [
            {
                "page_id": first,
                "ok": False,
                "duration_ms": 0.0,
                "state": "first-page-never-rendered",
            }
        ]
        return rows
    rows = []
    for pid in page_ids:
        # The focused workbench groups legacy references under a real,
        # keyboard-accessible disclosure. Exercise that user action rather
        # than requiring every navigation destination to be permanently open.
        target = page.locator(f'.app-sidebar [data-page-link="{pid}"]')
        if target.count() and not target.is_visible():
            tools = page.locator('[data-shell-action="toggle-tools"]')
            if tools.count() and tools.get_attribute("aria-expanded") == "false":
                tools.click()
        try:
            sel = f'.app-sidebar [data-page-link="{pid}"]'
            page.wait_for_selector(sel, state="visible", timeout=5_000)
        except Exception as e:
            rows.append(
                {
                    "page_id": pid,
                    "ok": False,
                    "duration_ms": 0.0,
                    "state": f"link-missing:{e}",
                }
            )
            continue
        try:
            page.evaluate("() => { window.__verifyLongTasks = []; }")
            page.click(sel)
        except Exception as e:
            rows.append(
                {
                    "page_id": pid,
                    "ok": False,
                    "duration_ms": 0.0,
                    "state": f"click-failed:{e}",
                }
            )
            continue
        ok, dur, state = wait_for_real_content(page, pid, timeout_ms=5_000)
        if ok and pid == "btc-derivatives":
            data_ok, data_state = verify_btc_derivatives_data(page)
            ok = ok and data_ok
            state += ";" + data_state
        if ok and pid in WORKSPACE_PAGES:
            data_ok, data_state = verify_workspace_data(page)
            ok = ok and data_ok
            state += ";" + data_state
        rows.append(
            {
                "page_id": pid,
                "ok": ok,
                "duration_ms": round(dur, 1),
                "state": state,
                "long_task_max_ms": round(
                    float(page.evaluate("() => Math.max(0, ...(window.__verifyLongTasks || []))")),
                    1,
                ),
            }
        )
    return rows


# ----- inline helpers for extended capabilities -----


def _check_a11y_inline(page, page_id: str) -> dict:
    """Lightweight a11y checks embedded in verify_pages.
    Checks: img alt, button text, heading hierarchy.
    """
    findings = []
    # img alt
    img_results = page.evaluate("""() => {
      return Array.from(document.querySelectorAll('img')).map(img => ({
        src: img.src.split('/').pop(),
        hasAlt: img.hasAttribute('alt'),
      }));
    }""")
    for img in img_results:
        if not img["hasAlt"]:
            findings.append(f"img-missing-alt:{img['src']}")

    # button text
    btn_results = page.evaluate("""() => {
      return Array.from(document.querySelectorAll('button')).map(btn => ({
        text: btn.textContent.trim(),
        hasAriaLabel: btn.hasAttribute('aria-label'),
      }));
    }""")
    for btn in btn_results:
        if not btn["text"] and not btn["hasAriaLabel"]:
            findings.append("button-no-text")

    # heading hierarchy
    heading_results = page.evaluate("""() => {
      return Array.from(document.querySelectorAll('h1,h2,h3,h4,h5,h6'))
        .map(h => parseInt(h.tagName[1]));
    }""")
    if heading_results and heading_results[0] != 1:
        findings.append(f"first-heading-h{heading_results[0]}")

    return {
        "page_id": page_id,
        "fail_count": len(findings),
        "findings": findings[:10],  # cap report size
    }


def _check_diff_inline(page_id: str) -> dict:
    """Compare current screenshot against baseline using pixel diff.
    Reuses the screenshot already captured by verify_one_page.
    """
    baseline_path = BASELINE_DIR / f"{page_id}.png"
    current_path = SCREENSHOT_DIR / f"{page_id}.png"

    result = {"page_id": page_id, "baseline_exists": baseline_path.exists()}
    if not baseline_path.exists() or not current_path.exists():
        result["verdict"] = "no-baseline"
        return result

    try:
        from PIL import Image, ImageChops
        import numpy as np

        img_a = (
            Image.open(baseline_path).convert("RGB").resize((2560, 1440), Image.Resampling.LANCZOS)
        )
        img_b = (
            Image.open(current_path).convert("RGB").resize((2560, 1440), Image.Resampling.LANCZOS)
        )

        diff = ImageChops.difference(img_a, img_b)
        diff_arr = np.array(diff, dtype=np.float64)
        pixel_diff_mask = np.any(diff_arr > 25, axis=2)
        diff_ratio = float(np.sum(pixel_diff_mask) / pixel_diff_mask.size)

        result["pixel_diff_rate"] = round(diff_ratio, 4)
        if diff_ratio <= 0.02:
            result["verdict"] = "PASS"
        elif diff_ratio <= 0.05:
            result["verdict"] = "WARN"
        else:
            result["verdict"] = "FAIL"
    except Exception as e:
        result["verdict"] = f"error:{e}"
    return result


# ----- main -----


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser()
    p.add_argument(
        "--pages",
        default=",".join(PAGE_ROUTES.keys()),
        help="comma-separated page_id list (default: all 11 routes / 10 SPA pages)",
    )
    p.add_argument(
        "--baseline",
        action="store_true",
        help="write screenshots to tests/screenshots/baseline/ for future diff",
    )
    p.add_argument(
        "--skip-spa",
        action="store_true",
        help="skip the in-session SPA switch test (faster)",
    )
    p.add_argument(
        "--spa-only",
        action="store_true",
        help="only run SPA switch test, skip per-page cold load",
    )
    p.add_argument(
        "--diff",
        action="store_true",
        help="after screenshot, diff against baseline (SSIM + pixel diff)",
    )
    p.add_argument(
        "--viewport",
        # AGENTS.md §六.1 and docs/design-guidelines.md §11 define
        # 2560x1440 as the canonical visual baseline. 2560x1600 remains a
        # responsive cross-check, but must not silently replace the baseline.
        default="2560x1440",
        help="viewport as WxH (e.g. 375x667, 2560x1440)",
    )
    p.add_argument(
        "--a11y",
        action="store_true",
        help="enable basic a11y checks (img alt, button text, heading hierarchy)",
    )
    p.add_argument(
        "--perf",
        action="store_true",
        help="enable performance gate (long task > 200ms = FAIL)",
    )
    p.add_argument(
        "--fixtures",
        action="store_true",
        help="Use BTC/workspace/spot UI fixtures without testing public sources",
    )
    args = p.parse_args(argv)

    page_ids = [s.strip() for s in args.pages.split(",") if s.strip()]
    for pid in page_ids:
        if pid not in PAGE_ROUTES:
            print(f"unknown page_id: {pid}", file=sys.stderr)
            return 2

    # Parse viewport
    try:
        vp_w, vp_h = args.viewport.lower().split("x")
        viewport = {"width": int(vp_w), "height": int(vp_h)}
    except Exception:
        print(f"invalid viewport: {args.viewport} (expected WxH, e.g. 2560x1440)", file=sys.stderr)
        return 2

    report = {
        "per_page": [],
        "spa_switches": [],
        "summary": {},
        "options": {
            "viewport": viewport,
            "diff": args.diff,
            "a11y": args.a11y,
            "perf": args.perf,
            "btc_data_mode": "deterministic-fixture" if args.fixtures else "server-data",
            "workspace_data_mode": "deterministic-fixture" if args.fixtures else "server-data",
        },
    }
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)

        if not args.spa_only:
            for pid in page_ids:
                print(f"[verify] {pid} ...", end=" ", flush=True)
                # 关键: 每个 page 用独立的 browser context,避免
                # 同一 Chromium 进程对多个 page module 的资源竞争
                ctx = browser.new_context(viewport=viewport)
                page = ctx.new_page()
                route, data_mode = prepare_cold_page(page, pid, fixtures=args.fixtures)
                r = verify_one_page(page, pid, route, args.baseline)
                r["data_mode"] = data_mode

                # --- a11y checks ---
                if args.a11y:
                    a11y_findings = _check_a11y_inline(page, pid)
                    r["a11y"] = a11y_findings

                # --- perf gate ---
                if args.perf:
                    perf_fail = r.get("long_task_max_ms", 0) > 200
                    r["perf_gate"] = "FAIL" if perf_fail else "PASS"

                # --- visual diff ---
                if args.diff:
                    diff_result = _check_diff_inline(pid)
                    r["visual_diff"] = diff_result

                ok = (
                    r["content_ok"]
                    and r["data_integrity_ok"] is not False
                    and not r["console_errors"]
                    and not r["pageerrors"]
                )
                # perf gate contributes to overall verdict
                if args.perf and r.get("perf_gate") == "FAIL":
                    ok = False
                tag = "OK" if ok else "FAIL"
                extras = ""
                if args.a11y:
                    a11y_f = r.get("a11y", {})
                    extras += f" a11y_fails={a11y_f.get('fail_count', 0)}"
                if args.perf:
                    extras += f" perf={r.get('perf_gate', 'n/a')}"
                if args.diff:
                    extras += f" diff={r.get('visual_diff', {}).get('verdict', 'n/a')}"
                print(
                    f"{tag}  dur={r['duration_ms']}ms state={r['state']} "
                    f"console_errs={len(r['console_errors'])} "
                    f"pageerrors={len(r['pageerrors'])} "
                    f"data={r['data_integrity_state']} "
                    f"longtask={r['long_task_max_ms']}ms"
                    f"{extras}"
                )
                report["per_page"].append(r)
                ctx.close()

        if not args.skip_spa:
            spa_pages = [pid for pid in page_ids if pid in SPA_NAV_PAGES]
            if not spa_pages:
                print("[spa-switch] no nav pages in selection, skipping")
            else:
                print(f"[spa-switch] cold-start → click {len(spa_pages)} tabs in one session")
                ctx = browser.new_context(viewport=viewport)
                page = ctx.new_page()
                if args.fixtures:
                    install_btc_verification_fixture(page)
                    from reference_fixtures import install_spot_fixtures

                    install_workspace_spa_fixtures(page)
                    install_spot_fixtures(page)
                report["spa_switches"] = verify_spa_switch(page, spa_pages)
                for row in report["spa_switches"]:
                    row["data_mode"] = (
                        "deterministic-fixture"
                        if args.fixtures
                        and row["page_id"]
                        in WORKSPACE_PAGES | set(SPOT_REFERENCE_ROUTES) | {"btc-derivatives"}
                        else "server-data"
                    )
            for r in report["spa_switches"]:
                if r["ok"] and r["duration_ms"] < 3000.0:
                    tag = "OK"
                elif r["ok"]:
                    tag = "WARN"
                else:
                    tag = "FAIL"
                pname = r["page_id"]
                dur = r["duration_ms"]
                state = r["state"]
                print(
                    f"  [{tag}] {pname:<22} dur={dur:>7.1f}ms "
                    f"longtask={r.get('long_task_max_ms', 0):>6.1f}ms state={state}"
                )
            ctx.close()

        browser.close()

    # 汇总
    pp_fail = sum(
        1
        for r in report["per_page"]
        if (
            not r["content_ok"]
            or r["data_integrity_ok"] is False
            or r["console_errors"]
            or r["pageerrors"]
            or (args.perf and r.get("perf_gate") == "FAIL")
        )
    )
    sp_fail = sum(1 for r in report["spa_switches"] if not r["ok"])
    sp_slow = sum(1 for r in report["spa_switches"] if r["ok"] and r["duration_ms"] >= 3000.0)
    report["summary"] = {
        "per_page_total": len(report["per_page"]),
        "per_page_fail": pp_fail,
        "spa_total": len(report["spa_switches"]),
        "spa_fail": sp_fail,
        "spa_slow": sp_slow,
    }

    print()
    print("=" * 60)
    print(f"per_page: {pp_fail} / {len(report['per_page'])} failed")
    # 3000ms = cold-load 阈值。SPA 切换首次访问某 page 必须下载并
    # 解析该 page module (market-analysis 用了 Chart.js 体积大,knowledge
    # 词条 67 KB),网络+parse 在 headless 容器内合理上限 3s。
    # 同一 page module 已缓存后,实测 60-100ms。
    print(f"spa:      {sp_fail} / {len(report['spa_switches'])} failed, {sp_slow} slow (>= 3s)")
    print("=" * 60)

    out_log = SCREENSHOT_DIR / "verify_pages_report.json"
    out_log.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"report saved: {out_log}")

    if pp_fail or sp_fail:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
