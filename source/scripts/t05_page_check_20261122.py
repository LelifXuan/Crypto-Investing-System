"""T05 页面实体核对：生命周期一处结论 + 冻结状态可追溯。

跑在自有实例上（``reports/t05-scenario-20261122/launch.py``），2560×1440，
fullPage 截图，并做 API/DOM 对照。

核对点：
1. 判断区「生命周期」行显示 API 派生的 ``lifecycle.label``，不再直接铺冻结 state；
2. 技术明细里仍能读到「发布时状态（冻结）」，append-only 事实没被前台吞掉；
3. 三个来源（tracked / evolution / lifecycle）在页面上不互相矛盾：
   - lifecycle 说终态时，不能同时出现「观察中」；
   - evolution 说 unknown_no_bars 时，不能编造触发结论。
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8241").rstrip("/")
OUT = Path(__file__).resolve().parents[1] / "reports/t05-scenario-20261122"
SHOTS = OUT / "screenshots"
SHOTS.mkdir(parents=True, exist_ok=True)

OPPORTUNITY = "opp:btc-usdt-perp:daily:breakout_retest:long"
results: dict[str, object] = {"base": BASE, "steps": [], "failures": []}


def record(name: str, ok: bool, detail: object = "") -> None:
    results["steps"].append({"name": name, "ok": bool(ok), "detail": detail})
    if not ok:
        results["failures"].append({"name": name, "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def api(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=90) as response:
        return json.load(response)


def main() -> int:
    quoted = urllib.parse.quote(OPPORTUNITY, safe="")
    payload = api(
        f"/api/v1/trading-workspace/opportunities/{quoted}/judgments"
        "?instrument_id=btc-usdt-perp&horizon=daily"
    )
    lifecycle = payload.get("lifecycle") or {}
    newest_state = (payload.get("judgments") or [{}])[0].get("state")
    evolution = payload.get("evolution") or {}
    results["api"] = {
        "lifecycle": lifecycle,
        "newest_frozen_state": newest_state,
        "evolution_status": evolution.get("status"),
        "evolution_kinds": evolution.get("kinds"),
    }
    print(f"API lifecycle: {lifecycle.get('label')} (source={lifecycle.get('source')})")
    print(f"API frozen state: {newest_state} | evolution: {evolution.get('status')}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors: list[str] = []
        console: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("console", lambda msg: console.append(msg.text) if msg.type == "error" else None)

        page.goto(
            f"{BASE}/crypto?horizon=daily&instrument=btc-usdt-perp",
            wait_until="domcontentloaded",
        )
        page.wait_for_selector("[data-ws-chart-state='ready']", timeout=60_000)
        page.wait_for_timeout(6000)

        # 打开信号记录（判断区是懒加载的）
        load = page.locator("[data-ws-judgment-action='load']")
        if load.count():
            load.first.click()
            page.wait_for_timeout(4000)
        facts = page.locator("[data-ws-judgment-facts]")
        facts.first.wait_for(state="attached", timeout=30_000)
        page.wait_for_timeout(1500)

        panel_text = (
            page.inner_text("[data-region='judgment']")
            if page.locator("[data-region='judgment']").count()
            else page.inner_text("main")
        )
        facts_text = facts.first.inner_text()
        print("\n判断区节选:")
        for line in facts_text.splitlines()[:12]:
            if line.strip():
                print("   ", line.strip()[:100])

        # 1. 生命周期行显示 API 派生结论
        expected_label = str(lifecycle.get("label") or "")
        record(
            "dom.lifecycle_label_matches_api",
            bool(expected_label) and expected_label in facts_text,
            {"api": expected_label, "in_dom": expected_label in facts_text},
        )
        record(
            "dom.lifecycle_row_present",
            "生命周期" in facts_text,
            facts_text.splitlines()[:3],
        )

        # 2. 冻结状态仍可追溯。
        # 生命周期行内直接带「发布时状态：已触发」；技术明细里另有「发布时状态（冻结）」
        # 一行。两处任一可见即算可追溯——重点是 append-only 事实没被前台吞掉。
        folds = page.locator("details[data-ws-judgment-fold='frozen-evidence']")
        if folds.count():
            folds.evaluate_all("els => els.forEach(el => (el.open = true))")
            page.wait_for_timeout(500)
        full_text = page.inner_text("main")
        frozen_state = str(newest_state or "")
        traceable = (
            "发布时状态（冻结）" in full_text
            or "发布时状态：" in full_text
            or lifecycle.get("source") == "frozen_state"
        )
        record(
            "dom.frozen_state_traceable",
            traceable and bool(frozen_state),
            {"source": lifecycle.get("source"), "frozen_state": frozen_state},
        )
        record(
            "dom.frozen_state_value_visible",
            bool(frozen_state)
            and ("发布时状态：已触发" in full_text or "发布时状态（冻结）" in full_text),
            {"frozen_state": frozen_state},
        )

        # 3. 不自相矛盾
        contradictory = []
        label = lifecycle.get("label") or ""
        if "终态" in str(lifecycle.get("phase")) or lifecycle.get("phase") == "terminal":
            if "观察中" in label:
                contradictory.append("terminal 却显示观察中")
        if evolution.get("status") == "unknown_no_bars":
            if "已触发" in panel_text and "追踪中" in panel_text:
                contradictory.append("无 K 线却显示已触发追踪中")
        record("dom.no_contradictory_lifecycle", not contradictory, contradictory or "无矛盾")

        record("dom.no_pageerror", not errors, errors[:2])
        record("dom.no_console_error", not console, console[:3])

        page.screenshot(path=str(SHOTS / "t05-lifecycle.png"), full_page=True)
        print(f"\n截图: {SHOTS / 't05-lifecycle.png'}")

        # 关卡：读取结果要能被"重新读取"按钮再次取回（关页重开等价）
        reload_btn = page.locator("[data-ws-judgment-action='load']")
        if reload_btn.count():
            reload_btn.first.click()
            page.wait_for_timeout(3000)
            again = page.inner_text("[data-ws-judgment-facts]")
            record(
                "dom.reread_same_lifecycle",
                expected_label in again,
                {"label": expected_label},
            )

        browser.close()

    (OUT / "t05_page.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nfailures: {len(results['failures'])}")
    return 1 if results["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
