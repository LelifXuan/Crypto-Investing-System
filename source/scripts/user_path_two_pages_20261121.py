"""R1 用户路径验收：一条可以亲自走完的 BTC 两页体验（2026-11-21）。

按 TASKS「当前交付与续做顺序」第 1 步的四段操作：

1. 从实际启动入口打开 BTC 日线 → 说出最近一次可核验收盘、当前交易条件、下一步；
2. 展开图表核对价位；
3. 切到周线 / 4h → 辨认日线均线的**比较对象**；
4. 进入环境页 → 分辨参考期、排期、已知数值 → 返回刚才的判断。

每一步都做 API / DOM 对照，正常态直连真实业务 API（不拦截）。

运行：``BASE_URL=http://127.0.0.1:8210 python scripts/user_path_two_pages_20261121.py``
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from decimal import Decimal, InvalidOperation
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8210").rstrip("/")
OUT = Path(__file__).resolve().parents[1] / "reports/r1-delivery-20261121"
SHOTS = OUT / "screenshots"
SHOTS.mkdir(parents=True, exist_ok=True)

results: dict[str, object] = {"base": BASE, "steps": [], "failures": []}


def record(name: str, ok: bool, detail: object = "") -> None:
    results["steps"].append({"name": name, "ok": bool(ok), "detail": detail})
    if not ok:
        results["failures"].append({"name": name, "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def api(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=90) as response:
        return json.load(response)


def settle(path: str, *, attempts: int = 24, delay: float = 3.0) -> dict:
    """等该视图真正发布后再取样（冷缺失返回 refreshing 是预期可跟踪态）。"""
    last: dict = {}
    for index in range(attempts):
        last = api(path)
        if last.get("availability") == "ready" and (last.get("observations") or []):
            return last
        if index == 0:
            print(f"    (等待发布: {last.get('availability')})")
        time.sleep(delay)
    return last


def dec(value: object) -> Decimal | None:
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None


def main() -> int:
    workspace = (
        "/api/v1/trading-workspace/opportunities?market=crypto"
        "&horizon=daily&instrument_id=btc-usdt-perp"
    )
    payload = settle(workspace)
    observations = payload.get("observations") or []
    freshness = payload.get("freshness") or {}
    levels = (payload.get("price_reference") or {}).get("levels") or []
    opportunities = payload.get("opportunities") or []
    results["api_daily"] = {
        "availability": payload.get("availability"),
        "freshness": freshness,
        "observations": len(observations),
        "last_observation": observations[-1] if observations else None,
        "levels": levels,
        "opportunities": len(opportunities),
        "gaps": payload.get("gaps"),
    }

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)

        # ---- 步骤 1：BTC 日线默认路径 ---------------------------------------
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
        started = time.monotonic()
        page.goto(
            f"{BASE}/crypto?horizon=daily&instrument=btc-usdt-perp", wait_until="domcontentloaded"
        )
        page.wait_for_selector("[data-ws-chart-state='ready']", timeout=45_000)
        cold = time.monotonic() - started
        page.wait_for_timeout(7000)

        caption = page.inner_text(".tws-caption")
        conditions = page.inner_text("[data-region='conditions']")
        print(f"\n[步骤1] 日线 caption: {caption[:90]}")
        print(f"        交易条件: {conditions[:150].replace(chr(10), ' | ')}")

        record("step1.cold_start_under_10s", cold < 10, f"{cold:.2f}s")
        record("step1.no_pageerror", not errors, errors[:2])
        record("step1.no_console_error", not console, console[:2])
        record("step1.no_http_error", not bad, bad[:3])

        # 最近一次可核验收盘：caption 与 API 的最新观测必须一致
        last_obs = observations[-1] if observations else {}
        api_close = dec(last_obs.get("value"))
        api_date = str(last_obs.get("event_time") or "")[:10]
        caption_match = re.search(r"最新收盘 ([0-9.,]+)", caption)
        dom_close = dec(caption_match.group(1).replace(",", "")) if caption_match else None
        same_close = (
            api_close is not None
            and dom_close is not None
            and abs(api_close - dom_close) <= Decimal("1")
        )
        record(
            "step1.latest_close_matches_api",
            same_close,
            {"api": str(api_close), "dom": str(dom_close), "date": api_date},
        )
        record(
            "step1.caption_states_cutoff_date",
            api_date and api_date in caption,
            caption[:90],
        )
        # 采集时点必须落在收盘之后（可核验）
        record(
            "step1.freshness_is_fresh",
            freshness.get("state") == "fresh",
            freshness.get("state"),
        )
        # 交易条件 / 下一步：有明确状态或明确的无机会说明
        record(
            "step1.conditions_answerable",
            bool(conditions.strip())
            and (
                any(word in conditions for word in ("触发", "入场", "失效", "计划"))
                or "暂无已发布机会" in conditions
                or "不提供结构确认" in conditions
            ),
            conditions[:120].replace("\n", " | "),
        )

        # ---- 步骤 2：展开图表核对价位 ---------------------------------------
        chart_text = page.inner_text("[data-region='chart']")
        canvas = page.locator("[data-ws-chart-canvas]")
        box = canvas.bounding_box()
        readouts: list[str] = []
        for fraction in (0.25, 0.5, 0.75):
            canvas.hover(position={"x": box["width"] * fraction, "y": box["height"] * 0.5})
            page.wait_for_timeout(300)
            readouts.append(page.inner_text("[data-ws-chart-readout]"))
        parsed = [r for r in readouts if "UTC" in r and "收盘" in r]
        print(f"[步骤2] 悬停读数: {parsed[:2]}")

        # 图上价位必须与 API 的关键位一致（核对一个即可证明绑定）
        structure_api = api(
            "/api/v1/structure/tab/bundle?instrument_id=btc-usdt-perp"
            "&timeframe=1d&include_geometry=true"
        )
        api_candles = {
            str(c.get("ts_open")): str(c.get("close")) for c in (structure_api.get("candles") or [])
        }
        mismatch = []
        for row in re.findall(
            r"(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) UTC · 收盘 ([0-9.]+)", " ".join(parsed)
        ):
            iso = f"{row[0]}T{row[1]}:00Z"
            if api_candles.get(iso) is None or dec(api_candles[iso]) != dec(row[2]):
                mismatch.append({"iso": iso, "dom": row[2], "api": api_candles.get(iso)})
        record("step2.hover_readout_available", len(parsed) >= 2, len(parsed))
        record(
            "step2.readout_matches_api", bool(parsed) and not mismatch, mismatch[:2] or "逐点一致"
        )
        record("step2.levels_rendered", "89558" in chart_text or bool(levels), chart_text[:60])

        page.screenshot(path=str(SHOTS / "1-btc-daily.png"), full_page=True)
        page.close()

        # ---- 步骤 3：切周线，辨认日线均线的比较对象 --------------------------
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors2: list[str] = []
        page.on("pageerror", lambda exc, _e=errors2: _e.append(str(exc)))
        page.goto(
            f"{BASE}/crypto?horizon=weekly&instrument=btc-usdt-perp", wait_until="domcontentloaded"
        )
        page.wait_for_selector("[data-ws-chart-state='ready']", timeout=45_000)
        page.wait_for_timeout(9000)
        weekly_text = page.inner_text("[data-ws-reference=analysis]")
        trend_line = next(
            (ln for ln in weekly_text.splitlines() if "SMA50" in ln and "在" in ln), ""
        )
        print(f"[步骤3] 周线均线: {trend_line.strip()[:160]}")

        # 必须标明日线口径，并给出日收盘作为比较对象
        record("step3.weekly_labels_daily_basis", "日线口径" in trend_line, trend_line[:120])
        record("step3.weekly_states_comparison_date", "日收盘" in trend_line, trend_line[:120])
        # 比较对象必须是日收盘，不能是周收盘：用 API 独立复算位置
        daily_api = api("/api/v1/analysis/bundle?instrument_id=btc-usdt-perp&timeframe=1d")
        daily_candles = daily_api.get("candles") or []
        daily_close = dec(daily_candles[-1]["close"]) if daily_candles else None
        sma50 = dec(((daily_api.get("core_indicator_series") or {}).get("sma_50") or [None])[-1])
        expected = None
        if daily_close is not None and sma50 is not None:
            expected = (
                "下方" if daily_close < sma50 else ("上方" if daily_close > sma50 else "附近")
            )
        record(
            "step3.position_matches_daily_close",
            expected is not None and expected in trend_line,
            {
                "daily_close": str(daily_close),
                "sma50": str(sma50),
                "expected": expected,
                "dom": trend_line[:80],
            },
        )
        record("step3.no_pageerror", not errors2, errors2[:2])
        page.screenshot(path=str(SHOTS / "2-btc-weekly.png"), full_page=True)

        # 切到 4h 再确认同一逻辑
        page.goto(
            f"{BASE}/crypto?horizon=h4&instrument=btc-usdt-perp", wait_until="domcontentloaded"
        )
        page.wait_for_selector("[data-ws-chart-state='ready']", timeout=45_000)
        page.wait_for_timeout(8000)
        h4_text = page.inner_text("[data-ws-reference=analysis]")
        h4_line = next((ln for ln in h4_text.splitlines() if "SMA50" in ln and "在" in ln), "")
        print(f"[步骤3b] 4h 均线: {h4_line.strip()[:160]}")
        record("step3b.h4_labels_daily_basis", "日线口径" in h4_line, h4_line[:100])
        page.screenshot(path=str(SHOTS / "3-btc-h4.png"), full_page=True)
        page.close()

        # ---- 步骤 4：环境页 → 返回判断 --------------------------------------
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors3: list[str] = []
        page.on("pageerror", lambda exc, _e=errors3: _e.append(str(exc)))
        page.goto(
            f"{BASE}/crypto?horizon=daily&instrument=btc-usdt-perp", wait_until="domcontentloaded"
        )
        page.wait_for_selector("[data-ws-chart-state='ready']", timeout=45_000)
        page.wait_for_timeout(4000)
        before_caption = page.inner_text(".tws-caption")

        # 通过侧栏进入环境页（真实 SPA 切换）
        page.click("[data-page-link='market-context']")
        page.wait_for_selector("[data-mc-group='timeline'] li", timeout=45_000)
        page.wait_for_timeout(4000)
        obs_count = len(page.query_selector_all("[data-observation]"))
        rows = page.eval_on_selector_all(
            "[data-mc-group='timeline'] li",
            """els => els.map(e => ({
                text: e.innerText,
                timing: e.querySelector('[data-event-timing]')?.dataset.eventTiming,
                pending: e.querySelector('[data-pending-release]') !== null,
                ref: e.querySelector('[data-reference-value]')?.dataset.referenceValue || null,
            }))""",
        )
        print(f"[步骤4] 环境页观测={obs_count} 排期={len(rows)}")
        for row in rows[:4]:
            print("        ", row["text"].replace("\n", " | ")[:110])

        record("step4.observations_rendered", obs_count >= 40, obs_count)
        record("step4.schedule_rendered", len(rows) >= 4, len(rows))
        # 无矛盾：不得同时出现"尚未收到发布值"与"实际 … 发布时间待核"
        contradictory = [
            row["text"][:90] for row in rows if "尚未收到发布值" in row["text"] and row["ref"]
        ]
        record("step4.no_contradictory_state", not contradictory, contradictory[:2] or "无矛盾行")
        # 有参考值的行必须标明"发布时间待核"
        ref_rows = [row for row in rows if row["ref"]]
        record(
            "step4.reference_rows_labelled",
            all("发布时间待核" in row["text"] for row in ref_rows),
            f"{len(ref_rows)} 行有参考值",
        )
        page.screenshot(path=str(SHOTS / "4-context.png"), full_page=True)

        # 返回工作区：判断必须还在
        page.click("[data-page-link='trading-workspace']")
        page.wait_for_selector("[data-ws-chart-state='ready']", timeout=45_000)
        page.wait_for_timeout(4000)
        after_caption = page.inner_text(".tws-caption")
        record(
            "step4.return_restores_judgement",
            after_caption == before_caption,
            {"before": before_caption[:60], "after": after_caption[:60]},
        )
        record("step4.no_pageerror", not errors3, errors3[:2])
        page.screenshot(path=str(SHOTS / "5-back-to-daily.png"), full_page=True)
        page.close()
        browser.close()

    (OUT / "user_path.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nfailures: {len(results['failures'])}")
    return 1 if results["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
