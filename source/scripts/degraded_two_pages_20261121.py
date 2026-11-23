"""两页的缺数与恢复（ACCEPTANCE §2/§3.5，2026-11-21）。

正常态已由 ``selfcheck_two_pages_20261121.py`` 覆盖（直连真实 API）。本脚本只补
**错误态**，因为正常态通过和错误态正确是两项独立要求（TASKS「工作顺序与责任」）：

场景（都只拦截必要的那一路，其余仍走真实 API）：
  A. 结构 bundle 失败   → 主图必须保留 OHLC，并把证据标 stale/failed + 说明
  B. 机会接口 503 一次  → 出现重试入口，点击后恢复 ready
  C. 宏观一路失败        → 环境页其余两路仍在，失败那路显示"读取失败"
  D. 三路全失败          → 环境页不清空、给出可理解的失败状态而非空白

运行：``BASE_URL=http://127.0.0.1:8170 python scripts/degraded_two_pages_20261121.py``
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8170").rstrip("/")
OUT = Path(__file__).resolve().parents[1] / "reports/r1-selfcheck-20261121"
SHOTS = OUT / "degraded"
SHOTS.mkdir(parents=True, exist_ok=True)

results: dict[str, object] = {"base": BASE, "scenarios": [], "failures": []}


def record(name: str, ok: bool, detail: object = "") -> None:
    results["scenarios"].append({"name": name, "ok": bool(ok), "detail": detail})
    if not ok:
        results["failures"].append({"name": name, "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def main() -> int:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)

        # ---- A. 结构 bundle 失败：主图必须保留 OHLC -------------------------
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors: list[str] = []
        page.on("pageerror", lambda exc, _e=errors: _e.append(str(exc)))
        page.route(
            "**/api/v1/structure/tab/bundle**",
            lambda route: route.fulfill(
                status=503,
                body='{"detail":{"code":"structure_unavailable"}}',
                headers={"content-type": "application/json"},
            ),
        )
        page.goto(
            f"{BASE}/crypto?horizon=daily&instrument=btc-usdt-perp",
            wait_until="domcontentloaded",
        )
        page.wait_for_timeout(9000)
        chart = page.query_selector("[data-ws-chart-state='ready']")
        state = page.get_attribute("[data-ws-reference='structure']", "data-source-state")
        text = (
            page.inner_text("[data-region='chart']")
            if page.query_selector("[data-region='chart']")
            else ""
        )
        page.screenshot(path=str(SHOTS / "crypto-structure-failed.png"), full_page=True)
        record(
            "structure_failed.keeps_ohlc",
            chart is not None,
            {"chart": chart is not None, "chart_excerpt": text[:80]},
        )
        record(
            "structure_failed.marks_reference_state",
            state in {"failed", "missing", "stale"},
            state,
        )
        record("structure_failed.no_pageerror", not errors, errors[:2])
        page.close()

        # ---- B. 机会接口 503 一次 → 重试恢复 -------------------------------
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda exc, _e=errors: _e.append(str(exc)))
        fired = {"done": False}

        def fail_once(route) -> None:
            if not fired["done"]:
                fired["done"] = True
                route.fulfill(
                    status=503,
                    body='{"detail":{"code":"upstream_unavailable"}}',
                    headers={"content-type": "application/json"},
                )
            else:
                route.continue_()

        page.route("**/opportunities?**", fail_once)
        page.goto(
            f"{BASE}/crypto?horizon=daily&instrument=btc-usdt-perp",
            wait_until="domcontentloaded",
        )
        page.wait_for_timeout(7000)
        retry = page.query_selector("[data-ws-retry]")
        phase = page.get_attribute(".tws-root", "data-ws-phase")
        page.screenshot(path=str(SHOTS / "crypto-error-state.png"), full_page=True)
        record(
            "error.failure_state_visible", phase == "error" or retry is not None, {"phase": phase}
        )
        page.unroute("**/opportunities?**")
        if retry:
            retry.click()
        else:
            page.reload(wait_until="domcontentloaded")
        try:
            page.wait_for_selector("[data-ws-chart-state='ready']", timeout=45_000)
            recovered = True
        except Exception:  # noqa: BLE001
            recovered = False
        page.screenshot(path=str(SHOTS / "crypto-recovered.png"), full_page=True)
        record(
            "error.recovers_to_ready", recovered, page.get_attribute(".tws-root", "data-ws-phase")
        )
        record("error.no_pageerror", not errors, errors[:2])
        page.close()

        # ---- C. 环境页单路失败 ---------------------------------------------
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.route(
            "**/api/v1/monitoring/macro-overview**",
            lambda route: route.fulfill(
                status=503,
                body='{"detail":"macro_unavailable"}',
                headers={"content-type": "application/json"},
            ),
        )
        page.goto(f"{BASE}/context", wait_until="domcontentloaded")
        page.wait_for_timeout(10_000)
        # 三路状态在顶栏的 data-mc-source 芯片上；观测区只显示分组内容。
        chips = page.inner_text(".mc-sources") if page.query_selector(".mc-sources") else ""
        macro_chip = (
            page.inner_text("[data-mc-source='macro']")
            if page.query_selector("[data-mc-source='macro']")
            else ""
        )
        timeline = page.query_selector_all("[data-mc-group='timeline'] li")
        news = page.query_selector_all("[data-mc-group='news'] li")
        page.screenshot(path=str(SHOTS / "context-macro-failed.png"), full_page=True)
        record(
            "context_macro_failed.other_feeds_survive",
            len(timeline) >= 4 and len(news) >= 10,
            {"timeline": len(timeline), "news": len(news)},
        )
        record(
            "context_macro_failed.reports_read_failure",
            "读取失败" in macro_chip,
            {"chip": macro_chip, "all": chips[:100]},
        )
        page.close()

        # ---- D. 环境页三路全失败 -------------------------------------------
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        for pattern in (
            "**/api/v1/monitoring/macro-overview**",
            "**/api/v1/marketevents**",
            "**/api/v1/trading-workspace/context**",
        ):
            page.route(
                pattern,
                lambda route: route.fulfill(
                    status=503,
                    body='{"detail":"unavailable"}',
                    headers={"content-type": "application/json"},
                ),
            )
        page.goto(f"{BASE}/context", wait_until="domcontentloaded")
        page.wait_for_timeout(10_000)
        body_text = page.inner_text("#page-root") if page.query_selector("#page-root") else ""
        page.screenshot(path=str(SHOTS / "context-all-failed.png"), full_page=True)
        record(
            "context_all_failed.shows_understandable_state",
            bool(body_text.strip()) and ("失败" in body_text or "读取" in body_text),
            body_text[:160].replace("\n", " | "),
        )
        record(
            "context_all_failed.no_raw_machine_keys",
            "cache_meta" not in body_text and "publication_clock_unverifiable" not in body_text,
            "",
        )
        # 读失败不得写成"确实没有"：那是把故障当成真实零结果（ACCEPTANCE §2）。
        record(
            "context_all_failed.does_not_claim_true_empty",
            "读取失败" in body_text and "没有已收录的事件排期" not in body_text,
            body_text[-160:].replace("\n", " | "),
        )
        page.close()
        browser.close()

    (OUT / "degraded.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nfailures: {len(results['failures'])}")
    return 1 if results["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
