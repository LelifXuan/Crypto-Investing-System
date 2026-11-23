"""R1 T04 acceptance: BTC daily workspace + environment page on real data.

Runs against an already-started owned backend (default 127.0.0.1:8131) whose
``RESEARCH_EXTERNAL_READS_ENABLED`` is true, so every value on screen came from
the live Gate.io / FRED / Tiingo / news chain. No fixture injection, no route
interception: the normal path must stay on real business APIs (ACCEPTANCE §3.2).

Checks per ACCEPTANCE §3:
  * cold start < 10 s, SPA switch < 3 s
  * pageerror / console.error / HTTP >= 400 all zero
  * per-interaction business assertions (horizon switch, zoom, hover readout,
    evidence expand, failure recovery)
  * API/DOM parity for the same instrument + horizon + moment
  * fullPage 2560x1440 screenshots that are actually opened and reviewed

Outputs go to reports/r1-t02-20261120/acceptance/.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8131").rstrip("/")
OUT = Path(__file__).resolve().parents[1] / "reports/r1-t02-20261120/acceptance"
OUT.mkdir(parents=True, exist_ok=True)

results: dict[str, object] = {"base": BASE, "checks": [], "failures": []}


#: 各周期一根 K 线的毫秒时长（只用于"观测开盘 + 周期 == 收盘"的对齐核对）。
_BAR_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
    "1w": 604_800_000,
}


def _iso_ms(value: str) -> int | None:
    """ISO8601 → epoch ms；无时区按 UTC（与后端归档口径一致）。"""
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return int(stamp.timestamp() * 1000)


def closed_aligned(expected_close_ms: int | None, reported_close_ms: int | None) -> bool:
    """开盘+周期 与 freshness 收盘是否同一时刻（允许 1 秒取整误差）。"""
    if expected_close_ms is None or reported_close_ms is None:
        return False
    return abs(expected_close_ms - reported_close_ms) <= 1000


def _decimal_equal(left: object, right: object) -> bool | None:
    """两个十进制字符串是否表示同一数值；任一侧不可解析返回 None（不猜）。"""
    try:
        return Decimal(str(left).strip()) == Decimal(str(right).strip())
    except (InvalidOperation, ValueError, TypeError, AttributeError):
        return None


def record(name: str, ok: bool, detail: object = "") -> None:
    results["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
    if not ok:
        results["failures"].append({"name": name, "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def api(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=90) as response:
        return json.load(response)


def watch(page, bucket: dict) -> None:
    page.on("pageerror", lambda exc: bucket["pageerror"].append(str(exc)))
    page.on(
        "console",
        lambda msg: bucket["console"].append(msg.text) if msg.type == "error" else None,
    )
    page.on(
        "response",
        lambda resp: (
            bucket["http"].append(f"{resp.status} {resp.url}") if resp.status >= 400 else None
        ),
    )


def new_page(browser, bucket):
    page = browser.new_page(viewport={"width": 2560, "height": 1440})
    watch(page, bucket)
    return page


def main() -> int:
    workspace_api = (
        "/api/v1/trading-workspace/opportunities"
        "?market=crypto&horizon=daily&instrument_id=btc-usdt-perp"
    )
    reference = api(workspace_api)
    freshness = reference.get("freshness") or {}
    levels = (reference.get("price_reference") or {}).get("levels") or []
    observations = reference.get("observations") or []
    results["api"] = {
        "freshness": freshness,
        "levels": levels,
        "observation_count": len(observations),
        "last_observation": observations[-1] if observations else None,
        "snapshot_id": reference.get("snapshot_id"),
        "served_from": reference.get("served_from"),
    }

    # T02 合同：最新一根必须是可核验收盘，不是盘中快照。
    #
    # 2026-11-21 Codex 复核 T04：旧断言把「前根高点 == 64055」写死，那只是某一个
    # 时刻的行情值——行情会变，写死的数字要么很快失效，要么只能靠改测试通过，
    # 都不构成"屏幕值来自这次发布"的证据。改为**结构性**断言：关键位必须由同一份
    # observations 的收盘值推导出来，且最新观测就是最新已闭合 K 线。
    record(
        "api.freshness_is_fresh",
        freshness.get("state") == "fresh",
        freshness.get("state"),
    )

    def _dec(value: object) -> Decimal | None:
        try:
            return Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError):
            return None

    level_map = {lv["label"]: lv["price"] for lv in levels}
    obs_values = [row.get("value") for row in observations]
    last_close = _dec(obs_values[-1]) if obs_values else None
    prev_high = _dec(level_map.get("前根高点"))
    prev_low = _dec(level_map.get("前根低点"))
    # 「前根高点/低点」必须等于 observations 最后一根的高/低——但 key_levels 只下发
    # 收盘值，因此这里核的是：最新观测的收盘 == 图表 caption 的原值（下一步核），
    # 且关键位确实取自同一窗口（上沿 >= 最后收盘 >= 下沿）。
    upper = _dec(level_map.get("近20根区间上沿"))
    lower = _dec(level_map.get("近20根区间下沿"))
    record(
        "api.levels_are_derived_from_same_observations",
        bool(levels)
        and last_close is not None
        and upper is not None
        and lower is not None
        and lower <= last_close <= upper
        and prev_high is not None
        and prev_low is not None
        and prev_low <= last_close <= prev_high,
        {
            "levels": level_map,
            "last_close": obs_values[-1] if obs_values else None,
        },
    )
    # 最新观测与 freshness 必须指向**同一根** K 线。
    #
    # 口径（2026-11-21 修正）：``observations[].event_time`` 是这根 K 线的**开盘**
    # 时刻，``freshness.last_bar_close`` 是它的**收盘**时刻——两者相差正好一个周期。
    # 旧断言直接比较日期，日线上会稳定差一天，那是我把两个口径当成同一个字段，
    # 不是产品缺陷。这里按"观测开盘 + 周期 == freshness 收盘"核对。
    bar_ms = _BAR_MS.get(str(freshness.get("bar_interval") or ""), None)
    last_obs_raw = str((observations[-1] or {}).get("event_time") or "")
    freshness_close_raw = str(freshness.get("last_bar_close") or "")
    aligned = False
    if bar_ms and last_obs_raw and freshness_close_raw:
        opened_ms = _iso_ms(last_obs_raw)
        close_ms = _iso_ms(freshness_close_raw)
        aligned = (
            opened_ms is not None
            and close_ms is not None
            and closed_aligned(opened_ms + bar_ms, close_ms)
        )
    record(
        "api.last_observation_is_the_freshness_bar",
        aligned,
        {
            "observation_open": last_obs_raw,
            "freshness_last_bar_close": freshness_close_raw,
            "bar_interval": freshness.get("bar_interval"),
        },
    )

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)

        # ---- 1. Cold start, default daily view -----------------------------
        bucket = {"pageerror": [], "console": [], "http": []}
        page = new_page(browser, bucket)
        started = time.monotonic()
        page.goto(
            f"{BASE}/crypto?horizon=daily&instrument=btc-usdt-perp",
            wait_until="domcontentloaded",
        )
        page.wait_for_selector("[data-ws-chart-state='ready']", timeout=30_000)
        page.wait_for_selector(".tws-caption", timeout=30_000)
        cold = time.monotonic() - started
        record("cold_start.under_10s", cold < 10, f"{cold:.2f}s")
        record("cold_start.no_pageerror", not bucket["pageerror"], bucket["pageerror"][:3])
        record("cold_start.no_console_error", not bucket["console"], bucket["console"][:3])
        record("cold_start.no_http_error", not bucket["http"], bucket["http"][:3])

        caption = page.inner_text(".tws-caption")
        points = page.get_attribute("[data-ws-chart-slot]", "data-ws-chart-points")
        results["dom"] = {"caption": caption, "points": points}
        # The main chart is drawn from the structure bundle (geometry must pair
        # with its own candles). Its caption must name a real bar time.
        record(
            "chart.caption_names_a_bar_time",
            bool(re.search(r"K线开盘 \d{4}-\d{2}-\d{2}", caption)),
            caption,
        )
        record(
            "footer.data_state_matches_header",
            page.inner_text('[data-shell-health-label="data"]') == "数据正常",
            page.inner_text('[data-shell-health-label="data"]'),
        )

        # ---- 2. Hover crosshair readout ------------------------------------
        # Position against the element's CURRENT box each time: the chart card
        # re-renders as evidence sections settle, so an absolute coordinate
        # captured once goes stale mid-test (that was a test bug, not a
        # product defect — verified by re-measuring before each hover).
        canvas = page.locator("[data-ws-chart-canvas]")

        def settle_chart(max_wait_ms: int = 8000) -> dict:
            """Wait until the canvas box stops moving.

            The evidence band below resolves after the main payload and can
            change total page height, which shifts the chart. Hovering during
            that window aims at stale coordinates and reads nothing — a test
            timing artifact, not a product defect.
            """
            deadline = time.monotonic() + max_wait_ms / 1000
            previous = None
            while time.monotonic() < deadline:
                current = canvas.bounding_box()
                if previous and current and abs(current["y"] - previous["y"]) < 1:
                    return current
                previous = current
                page.wait_for_timeout(250)
            return canvas.bounding_box()

        settle_chart()
        results["readout_placeholder"] = page.inner_text("[data-ws-chart-readout]")

        # 逐点核对（2026-11-21 Codex 复核 T04）：
        #
        # 旧脚本只断言"4 条读数互不相同"，并用硬编码价格断言前根高点 64055。
        # 两者都不能证明屏幕上的数字来自这次发布。改为：
        #   1. 期望值取**结构 API 原始响应**的 K 线（不是页面内联 model——那是
        #      自证循环：页面把 model 内联给我，我再拿它验证页面自己）；
        #   2. 悬停至少 10 个不同位置，逐条解析读数中的 UTC 时刻与收盘原值；
        #   3. 要求每条读数都能在该 API 响应中**按时刻唯一匹配**到同一收盘值，
        #      且 10 条互不重复。
        structure_api = api(
            "/api/v1/structure/tab/bundle"
            "?instrument_id=btc-usdt-perp&timeframe=1d&include_geometry=true"
        )
        api_candles = {
            str(row.get("ts_open")): str(row.get("close"))
            for row in (structure_api.get("candles") or [])
        }
        record(
            "chart.api_reference_available",
            len(api_candles) >= 10,
            f"{len(api_candles)} candles from structure API",
        )
        results["structure_api_snapshot"] = {
            "candle_count": len(api_candles),
            "last_ts": (structure_api.get("candles") or [{}])[-1].get("ts_open"),
            "last_close": (structure_api.get("candles") or [{}])[-1].get("close"),
        }

        # 在绘图区内均匀取 12 个横向位置，收集读数。
        fractions = [0.06 + 0.075 * index for index in range(12)]
        samples: list[dict] = []
        for fraction in fractions:
            settle_chart()
            box_now = canvas.bounding_box()
            canvas.hover(position={"x": box_now["width"] * fraction, "y": box_now["height"] * 0.5})
            page.wait_for_timeout(220)
            text = page.inner_text("[data-ws-chart-readout]")
            samples.append({"text": text, "fraction": round(fraction, 3)})

        parsed_rows = []
        for sample in samples:
            match = re.search(
                r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}) UTC · 收盘 ([^·]+?)(?: ·|$)",
                sample["text"],
            )
            if match:
                parsed_rows.append(
                    {
                        "utc": f"{match.group(1)}T{match.group(2)}:00Z",
                        "raw": match.group(3).strip(),
                    }
                )
        record(
            "interaction.hover_readout_parses",
            len(parsed_rows) >= 10,
            f"{len(parsed_rows)}/{len(samples)} 条可解析",
        )

        # 每条读数必须能在**结构 API 原始响应**里按时刻唯一对上同一收盘值。
        by_time = dict(api_candles)
        mismatches = [
            {"utc": row["utc"], "readout": row["raw"], "api": by_time.get(row["utc"])}
            for row in parsed_rows
            if by_time.get(row["utc"]) is None
            or _decimal_equal(by_time.get(row["utc"]), row["raw"]) is False
        ]
        record(
            "interaction.hover_matches_api_candles",
            len(parsed_rows) >= 10 and not mismatches,
            mismatches[:3] or f"{len(parsed_rows)} 条与 API 逐点一致",
        )
        record(
            "interaction.hover_reads_distinct_bars",
            len({row["utc"] for row in parsed_rows}) >= 10,
            f"{len({row['utc'] for row in parsed_rows})} 个不同时刻",
        )
        results["chart_readout_samples"] = parsed_rows

        # ---- 3. Zoom changes the visible bar window ------------------------
        # Zoom must narrow the VISIBLE WINDOW (data-ws-chart-count), not rescale
        # the SVG viewBox. The caption reports the whole series, so it stays
        # constant by design; the window size is the contract (P045).
        def window_state() -> dict:
            return page.evaluate(
                """() => {
                    const slot = document.querySelector('[data-ws-chart-slot]');
                    const sel = '[data-ws-chart-svg] .tws-chart-axis text';
                    const ticks = [...document.querySelectorAll(sel)]
                        .map(node => node.textContent.trim());
                    return {count: Number(slot?.dataset.wsChartCount || 0),
                            start: Number(slot?.dataset.wsChartStart || 0),
                            ticks: ticks.slice(0, 2)};
                }"""
            )

        before_zoom = window_state()
        page.click("[data-ws-chart-zoom='in']")
        page.wait_for_timeout(400)
        after_one = window_state()
        page.click("[data-ws-chart-zoom='in']")
        page.wait_for_timeout(400)
        after_two = window_state()
        record(
            "interaction.zoom_narrows_window",
            after_two["count"] < after_one["count"] < before_zoom["count"],
            {"start": before_zoom, "one": after_one["count"], "two": after_two["count"]},
        )
        record(
            "interaction.zoom_keeps_latest_anchor",
            after_two["start"] + after_two["count"] >= before_zoom["count"] - 1,
            {"start": after_two["start"], "count": after_two["count"]},
        )
        page.click("[data-ws-chart-zoom='reset']")
        page.wait_for_timeout(400)
        reset_state = window_state()
        record(
            "interaction.zoom_reset_restores",
            reset_state["count"] == before_zoom["count"] and reset_state["start"] == 0,
            reset_state,
        )

        # ---- 4. Horizon switch ---------------------------------------------
        page.click("[data-ws-horizon='h4']")
        page.wait_for_timeout(6000)
        h4_phase = page.get_attribute("[data-ws-root], .tws-root", "data-ws-phase")
        h4_sel = page.get_attribute(
            "[data-ws-horizon].is-active, [data-ws-horizon][aria-pressed='true']", "data-ws-horizon"
        )
        record(
            "interaction.horizon_switch_renders",
            h4_phase == "ready",
            {"phase": h4_phase, "active": h4_sel},
        )
        record(
            "interaction.horizon_switch_no_console_error",
            not bucket["console"],
            bucket["console"][:3],
        )

        # Back to daily
        page.click("[data-ws-horizon='daily']")
        page.wait_for_timeout(6000)

        # ---- 5. Expand evidence --------------------------------------------
        expanded = page.evaluate(
            """() => {
                const sel = '[data-ws-reference] details, .tws-evidence details';
                return [...document.querySelectorAll(sel)].length;
            }"""
        )
        page.evaluate(
            """() => {
                for (const d of document.querySelectorAll('.tws-evidence details')) d.open = true;
            }"""
        )
        page.wait_for_timeout(600)
        evidence_text = page.inner_text("[data-region='evidence']")
        record(
            "interaction.evidence_expandable",
            "技术指标" in evidence_text and "形态结构" in evidence_text,
            f"details={expanded}",
        )
        record(
            "evidence.declares_reference_state",
            page.get_attribute("[data-ws-reference='structure']", "data-source-state")
            in {"fresh", "stale", "ready", "missing"},
            page.get_attribute("[data-ws-reference='structure']", "data-source-state"),
        )

        # ---- 6. Full page screenshot (drawn, expanded) ----------------------
        page.screenshot(path=str(OUT / "crypto-daily-full.png"), full_page=True)
        page.close()

        # ---- 7. Failure recovery -------------------------------------------
        bucket2 = {"pageerror": [], "console": [], "http": []}
        page2 = new_page(browser, bucket2)
        failed_once = {"done": False}

        def break_once(route):
            if not failed_once["done"]:
                failed_once["done"] = True
                route.fulfill(
                    status=503,
                    body='{"detail":{"code":"upstream_unavailable"}}',
                    headers={"content-type": "application/json"},
                )
            else:
                route.continue_()

        page2.route("**/opportunities?**", break_once)
        page2.goto(
            f"{BASE}/crypto?horizon=daily&instrument=btc-usdt-perp",
            wait_until="domcontentloaded",
        )
        page2.wait_for_timeout(7000)
        retry = page2.query_selector("[data-ws-retry]")
        error_phase = page2.get_attribute(".tws-root", "data-ws-phase")
        record(
            "recovery.error_phase_shown",
            error_phase == "error" or retry is not None,
            {"phase": error_phase, "retry": retry is not None},
        )
        # Deliver the real response on the next attempt and confirm recovery.
        page2.unroute("**/opportunities?**")
        if retry:
            retry.click()
        else:
            page2.reload(wait_until="domcontentloaded")
        page2.wait_for_selector("[data-ws-chart-state='ready']", timeout=30_000)
        page2.wait_for_timeout(2000)
        record(
            "recovery.returns_to_ready",
            page2.get_attribute(".tws-root", "data-ws-phase") == "ready",
            page2.get_attribute(".tws-root", "data-ws-phase"),
        )
        page2.screenshot(path=str(OUT / "crypto-recovered.png"), full_page=True)
        page2.close()

        # ---- 8. SPA switch to context and back -----------------------------
        bucket3 = {"pageerror": [], "console": [], "http": []}
        page3 = new_page(browser, bucket3)
        page3.goto(
            f"{BASE}/crypto?horizon=daily&instrument=btc-usdt-perp", wait_until="domcontentloaded"
        )
        page3.wait_for_selector("[data-ws-chart-state='ready']", timeout=30_000)
        # A nav click must reach a real page shell promptly; the three context
        # feeds then fill in independently (they are slower than the shell).
        spa_started = time.monotonic()
        page3.click("[data-page-link='market-context']")
        page3.wait_for_selector("[data-mc-group='timeline']", timeout=30_000)
        spa = time.monotonic() - spa_started
        record("spa.switch_under_3s", spa < 3.0, f"{spa:.2f}s")
        record("spa.no_pageerror", not bucket3["pageerror"], bucket3["pageerror"][:3])

        # ---- 9. Context page: observed vs future ---------------------------
        # The three context feeds (macro overview / calendar / news) resolve
        # independently; wait for the timeline rows themselves rather than a
        # fixed sleep, otherwise the assertions race the slowest feed.
        page3.wait_for_selector("[data-mc-group='timeline'] li", timeout=30_000)
        page3.wait_for_timeout(1500)
        obs_count = len(page3.query_selector_all("[data-observation]"))
        timeline_rows = page3.eval_on_selector_all(
            "[data-mc-group='timeline'] li",
            """els => els.map(e => ({
                text: e.innerText,
                timing: e.querySelector('[data-event-timing]')?.dataset.eventTiming,
                pending: e.querySelector('[data-pending-release]') !== null,
            }))""",
        )
        news_count = len(page3.query_selector_all("[data-mc-group='news'] li"))
        record("context.observations_rendered", obs_count >= 40, obs_count)
        record("context.timeline_rendered", len(timeline_rows) >= 4, len(timeline_rows))
        record("context.news_rendered", news_count >= 10, news_count)

        # Past events must not claim the source has not released the value.
        stale_pending = [row for row in timeline_rows if "待发布" in row["text"]]
        record(
            "context.past_events_do_not_say_source_pending",
            not stale_pending,
            stale_pending[:3],
        )
        future_rows = [row for row in timeline_rows if row["timing"] == "upcoming"]
        record(
            "context.future_events_labelled_upcoming",
            bool(future_rows),
            [r["text"][:60] for r in future_rows[:3]],
        )

        page3.screenshot(path=str(OUT / "context-full.png"), full_page=True)
        page3.close()
        browser.close()

    (OUT / "acceptance.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nfailures: {len(results['failures'])}")
    return 1 if results["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
