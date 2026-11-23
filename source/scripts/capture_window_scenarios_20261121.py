"""T04 返修：同日 / 滞后两种图窗场景的截图证据（2026-11-21）。

Codex 复核要求「重新保存同日和滞后两种不同画面的证据」。此前只有一张截图，
无法证明页面在两种关系下都正确。

两张图都用**真实业务 API**加载，只在浏览器侧改写「工作区行情窗口」这一个字段来
构造滞后场景——因为真实环境里结构发布是否会落后一根取决于后台任务时序，不能
按需复现。改写的东西是明确的：只动 ``freshness.last_bar_open``，其余（K 线、
关键位、SMA、证据）全部来自同一份真实发布。

产出：
  screenshots/window-same-day.png       两窗相同 → 不应出现差异提示
  screenshots/window-lagged.png         结构落后一天 → 出现"落后"提示
  screenshots/window-structure-ahead.png 主图领先 → 出现"更新"提示（方向反转）
  window_scenarios.json                 每个场景的断言结果与实测文案

运行：``BASE_URL=http://127.0.0.1:8150 python scripts/capture_window_scenarios_20261121.py``
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8150").rstrip("/")
OUT = Path(__file__).resolve().parents[1] / "reports/r1-rework-20261121"
SHOTS = OUT / "screenshots"
SHOTS.mkdir(parents=True, exist_ok=True)

WORKSPACE_URL = f"{BASE}/crypto?horizon=daily&instrument=btc-usdt-perp"
DELTA_SELECTOR = "[data-ws-window-delta]"

results: dict[str, object] = {"base": BASE, "scenarios": [], "failures": []}


def record(name: str, ok: bool, detail: object = "") -> None:
    results["scenarios"].append({"name": name, "ok": bool(ok), "detail": detail})
    if not ok:
        results["failures"].append({"name": name, "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def _shift_iso(iso: str, *, days: int) -> str:
    text = str(iso or "").strip()
    if not text:
        return ""
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    stamp = datetime.fromisoformat(text)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return (stamp + timedelta(days=days)).isoformat()


def main() -> int:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)

        # ---- 场景 A：两窗相同（真实状态，不改写任何字段） -------------------
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(WORKSPACE_URL, wait_until="domcontentloaded")
        page.wait_for_selector("[data-ws-chart-state='ready']", timeout=45_000)
        page.wait_for_timeout(8000)
        same_note = page.query_selector(DELTA_SELECTOR)
        relation_same = page.get_attribute(".tws-root", "data-ws-phase")
        page.screenshot(path=str(SHOTS / "window-same-day.png"), full_page=True)
        record(
            "same_day.no_delta_note",
            same_note is None,
            {"phase": relation_same, "note": same_note.inner_text() if same_note else None},
        )
        record("same_day.no_pageerror", not errors, errors[:2])
        page.close()

        # ---- 场景 B：结构发布落后一天 ---------------------------------------
        # 把「工作区行情窗口」往后挪一天，模拟结构发布尚未跟上。
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        state: dict[str, object] = {}

        def lag_opportunities(route) -> None:
            response = route.fetch()
            try:
                body = response.json()
            except Exception:  # noqa: BLE001 — 非 JSON 直接放行
                route.fulfill(response=response)
                return
            fresh = body.get("freshness") or {}
            original = fresh.get("last_bar_open")
            if original:
                fresh["last_bar_open"] = _shift_iso(original, days=1)
                fresh["last_bar_close"] = _shift_iso(fresh.get("last_bar_close"), days=1)
                body["freshness"] = fresh
            state["api_original"] = original
            state["api_shifted"] = fresh.get("last_bar_open")
            route.fulfill(
                status=response.status,
                headers={**response.headers, "content-type": "application/json"},
                body=json.dumps(body),
            )

        page.route("**/opportunities?**", lag_opportunities)
        page.goto(WORKSPACE_URL, wait_until="domcontentloaded")
        page.wait_for_selector("[data-ws-chart-state='ready']", timeout=45_000)
        page.wait_for_selector(DELTA_SELECTOR, timeout=20_000)
        page.wait_for_timeout(2000)
        lag_note = page.query_selector(DELTA_SELECTOR)
        lag_text = lag_note.inner_text() if lag_note else ""
        lag_relation = lag_note.get_attribute("data-ws-window-relation") if lag_note else None
        page.screenshot(path=str(SHOTS / "window-lagged.png"), full_page=True)
        record(
            "lagged.delta_note_present",
            lag_note is not None,
            {"relation": lag_relation, "text": lag_text},
        )
        record(
            "lagged.relation_is_structure_behind",
            lag_relation == "structure_behind",
            lag_relation,
        )
        record(
            "lagged.text_says_behind_not_ahead",
            "落后" in lag_text and "更新" not in lag_text,
            lag_text[:80],
        )
        record("lagged.no_pageerror", not errors, errors[:2])
        state_payload = dict(state)
        page.close()

        # ---- 场景 C：主图领先（方向必须反转） -------------------------------
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))

        def ahead_opportunities(route) -> None:
            response = route.fetch()
            try:
                body = response.json()
            except Exception:  # noqa: BLE001
                route.fulfill(response=response)
                return
            fresh = body.get("freshness") or {}
            original = fresh.get("last_bar_open")
            if original:
                fresh["last_bar_open"] = _shift_iso(original, days=-1)
                fresh["last_bar_close"] = _shift_iso(fresh.get("last_bar_close"), days=-1)
                body["freshness"] = fresh
            route.fulfill(
                status=response.status,
                headers={**response.headers, "content-type": "application/json"},
                body=json.dumps(body),
            )

        page.route("**/opportunities?**", ahead_opportunities)
        page.goto(WORKSPACE_URL, wait_until="domcontentloaded")
        page.wait_for_selector("[data-ws-chart-state='ready']", timeout=45_000)
        page.wait_for_selector(DELTA_SELECTOR, timeout=20_000)
        page.wait_for_timeout(2000)
        ahead_note = page.query_selector(DELTA_SELECTOR)
        ahead_text = ahead_note.inner_text() if ahead_note else ""
        ahead_relation = ahead_note.get_attribute("data-ws-window-relation") if ahead_note else None
        page.screenshot(path=str(SHOTS / "window-structure-ahead.png"), full_page=True)
        record(
            "ahead.relation_is_structure_ahead",
            ahead_relation == "structure_ahead",
            {"relation": ahead_relation, "text": ahead_text},
        )
        record(
            "ahead.text_does_not_claim_lagging",
            "落后" not in ahead_text,
            ahead_text[:80],
        )
        record("ahead.no_pageerror", not errors, errors[:2])
        page.close()
        browser.close()

    results["lagged_api_shift"] = state_payload
    (OUT / "window_scenarios.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nfailures: {len(results['failures'])}")
    return 1 if results["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
