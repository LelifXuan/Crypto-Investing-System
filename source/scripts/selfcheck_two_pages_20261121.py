"""两页自验：BTC 周/日/4h × 正常态、缺数、恢复（2026-11-21）。

ACCEPTANCE §2 要求「BTC 周、日、4h 分别验证」，并明确「日SMA50/200 与 4h EMA
身份明确」。本脚本对三个周期各跑一遍：真实 API 取样 → 冷启动到真内容 →
逐区核对 → 截图；再把观测到的问题汇总成清单，供逐项修复。

正常态一律直连真实业务 API，不拦截、不注入 fixture。
运行：``BASE_URL=http://127.0.0.1:8170 python scripts/selfcheck_two_pages_20261121.py``
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8170").rstrip("/")
OUT = Path(__file__).resolve().parents[1] / "reports/r1-selfcheck-20261121"
SHOTS = OUT / "screenshots"
SHOTS.mkdir(parents=True, exist_ok=True)

HORIZONS = ("weekly", "daily", "h4")
findings: list[dict] = []
results: dict[str, object] = {"base": BASE, "horizons": {}, "context": {}, "findings": findings}


def api(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=90) as response:
        return json.load(response)


def settle_api(path: str, *, attempts: int = 24, delay: float = 3.0) -> dict:
    """轮询到该视图真正发布（availability=ready 且带观测），再取样。

    冷缺失时后端返回 ``availability=refreshing`` + 任务回执，这是**预期**的
    可跟踪状态（AGENTS §九.2），不是产品缺陷。自验必须在"数据到齐"后断言，
    否则会把冷启动窗口误记成"0 条观测"。
    """
    last: dict = {}
    for index in range(attempts):
        last = api(path)
        observations = last.get("observations") or []
        if last.get("availability") == "ready" and observations:
            return last
        if index == 0:
            print(f"    (等待发布: {last.get('availability')} job={last.get('job_id')})")
        time.sleep(delay)
    return last


def note(kind: str, detail: str) -> None:
    findings.append({"kind": kind, "detail": detail})
    print(f"  NOTE {kind}: {detail}")


def check(name: str, ok: bool, detail: object = "") -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        note("fail", f"{name}: {detail}")
    return ok


def main() -> int:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)

        for horizon in HORIZONS:
            entry: dict[str, object] = {}
            payload = settle_api(
                f"/api/v1/trading-workspace/opportunities?market=crypto"
                f"&horizon={horizon}&instrument_id=btc-usdt-perp"
            )
            observations = payload.get("observations") or []
            freshness = payload.get("freshness") or {}
            entry["api"] = {
                "availability": payload.get("availability"),
                "observation_count": len(observations),
                "last_observation": observations[-1] if observations else None,
                "freshness": freshness,
                "bar_interval": freshness.get("bar_interval"),
                "structure_source": payload.get("structure_source"),
                "opportunities": len(payload.get("opportunities") or []),
                "gaps": payload.get("gaps"),
            }

            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors: list[str] = []
            console: list[str] = []
            bad: list[str] = []
            page.on("pageerror", lambda exc, _e=errors: _e.append(str(exc)))
            page.on(
                "console",
                lambda msg, _c=console: _c.append(msg.text) if msg.type == "error" else None,
            )
            page.on(
                "response",
                lambda resp, _b=bad: (
                    _b.append(f"{resp.status} {resp.url}") if resp.status >= 400 else None
                ),
            )
            page.goto(
                f"{BASE}/crypto?horizon={horizon}&instrument=btc-usdt-perp",
                wait_until="domcontentloaded",
            )
            try:
                page.wait_for_selector("[data-ws-chart-state='ready']", timeout=45_000)
            except Exception:  # noqa: BLE001 — 记为该周期未就绪，继续下一个
                page.wait_for_timeout(3000)
                entry["chart_ready"] = False
                note("chart_not_ready", f"{horizon}: 45s 内未出现可读主图")
            else:
                entry["chart_ready"] = True
                page.wait_for_timeout(7000)

            caption = page.inner_text(".tws-caption") if page.query_selector(".tws-caption") else ""
            entry["caption"] = caption
            entry["active_horizon"] = page.get_attribute(
                "[data-ws-horizon].is-active, [data-ws-horizon][aria-pressed='true']",
                "data-ws-horizon",
            )
            entry["window_delta"] = (
                page.inner_text("[data-ws-window-delta]")
                if page.query_selector("[data-ws-window-delta]")
                else None
            )

            # 均线身份：日线必须显示 SMA50/200，4h 必须说明不提供
            analysis_text = (
                page.inner_text("[data-ws-reference=analysis]")
                if page.query_selector("[data-ws-reference=analysis]")
                else ""
            )
            # 图例行（"收盘 | EMA30 | EMA60 | SMA50 | SMA200"）才是"是否画了 SMA"；
            # 单纯搜 "SMA50" 会被缺口说明句本身命中（"不提供 SMA50/200" 含该串），
            # 那样断言永远为真、等于没测。
            legend = ""
            for line in analysis_text.splitlines():
                if "EMA30" in line and "EMA60" in line:
                    legend = line
                    break
            entry["analysis_legend"] = legend
            entry["analysis_has_sma"] = "SMA50" in legend
            entry["analysis_says_not_daily"] = "不提供 SMA50/200" in analysis_text
            entry["reference_state"] = page.get_attribute(
                "[data-ws-reference=structure]", "data-source-state"
            )

            # 交易条件区：无机会时也必须说明，而不是留空
            conditions = (
                page.inner_text("[data-region=conditions]")
                if page.query_selector("[data-region=conditions]")
                else ""
            )
            entry["conditions_text"] = conditions[:400]

            page.screenshot(path=str(SHOTS / f"crypto-{horizon}.png"), full_page=True)
            entry["pageerror"] = errors[:3]
            entry["console_error"] = console[:3]
            entry["http_error"] = bad[:3]
            page.close()

            print(f"\n[{horizon}]")
            check("chart_ready", bool(entry["chart_ready"]))
            check("no_pageerror", not errors, errors[:2])
            check("no_console_error", not console, console[:2])
            check("no_http_error", not bad, bad[:2])
            check("has_observations", len(observations) >= 50, len(observations))
            check("horizon_matches", entry["active_horizon"] == horizon, entry["active_horizon"])
            if horizon == "daily":
                check("daily_shows_sma", bool(entry["analysis_has_sma"]), analysis_text[:80])
            if horizon in {"h4", "weekly"}:
                # 非日线周期：既不能画 SMA 曲线，也要说明为什么不提供。
                check(
                    "non_daily_does_not_fake_sma",
                    not entry["analysis_has_sma"] and bool(entry["analysis_says_not_daily"]),
                    {
                        "legend": entry.get("analysis_legend"),
                        "has_sma": entry["analysis_has_sma"],
                        "says_not_daily": entry["analysis_says_not_daily"],
                    },
                )
            check("conditions_explained", bool(conditions.strip()), conditions[:60])
            results["horizons"][horizon] = entry

        # ---- 环境与事件 ------------------------------------------------
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors, console, bad = [], [], []
        page.on("pageerror", lambda exc, _e=errors: _e.append(str(exc)))
        page.on("console", lambda msg: console.append(msg.text) if msg.type == "error" else None)
        page.on(
            "response",
            lambda resp: bad.append(f"{resp.status} {resp.url}") if resp.status >= 400 else None,
        )
        page.goto(f"{BASE}/context", wait_until="domcontentloaded")
        page.wait_for_selector("[data-mc-group='timeline'] li", timeout=45_000)
        page.wait_for_timeout(4000)
        obs = page.query_selector_all("[data-observation]")
        timeline = page.eval_on_selector_all(
            "[data-mc-group='timeline'] li",
            """els => els.map(e => ({
                text: e.innerText,
                timing: e.querySelector('[data-event-timing]')?.dataset.eventTiming,
                pending: e.querySelector('[data-pending-release]') !== null,
            }))""",
        )
        news = page.query_selector_all("[data-mc-group='news'] li")
        results["context"] = {
            "observations": len(obs),
            "timeline": len(timeline),
            "news": len(news),
            "future": [row["text"][:50] for row in timeline if row["timing"] == "upcoming"],
            "pending": [row["text"][:50] for row in timeline if row["pending"]],
        }
        page.screenshot(path=str(SHOTS / "context.png"), full_page=True)
        page.close()
        browser.close()

        print("\n[context]")
        check("context_observations", len(obs) >= 40, len(obs))
        check("context_timeline", len(timeline) >= 4, len(timeline))
        check("context_news", len(news) >= 10, len(news))
        check("context_no_pageerror", not errors, errors[:2])
        check("context_no_http_error", not bad, bad[:2])
        check(
            "context_separates_future_and_missing",
            bool(results["context"]["future"]) and bool(results["context"]["pending"]),
            {
                "future": len(results["context"]["future"]),
                "pending": len(results["context"]["pending"]),
            },
        )

    results["findings"] = findings
    (OUT / "selfcheck.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nfindings: {len(findings)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
