"""Run the real shared ESM selector across simulated SPA mounts."""

import subprocess
from pathlib import Path


def run_reference(script: str) -> None:
    subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            """
            import assert from "node:assert/strict";
            const store = new Map([["terminal.instrument_id", "xaut-usdt"]]);
            globalThis.localStorage = {
                getItem: key => store.get(key) ?? null,
                setItem: (key, value) => store.set(key, value),
            };
            const { referenceState, persistReferenceSelection, checkReferenceInstrument } =
                await import("./app/static/pages/referenceInstruments.js");
            """
            + script,
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        timeout=15,
    )


def test_reference_groups_isolate_selection_and_display_preferences():
    run_reference("""
        const crypto = referenceState("market-analysis", "");
        assert.equal(crypto.instrument.code, "BTC");
        assert.deepEqual(crypto.instruments.map(i => i.code), ["BTC", "ETH", "HYPE", "OKB"]);
        crypto.selectedInstrumentId = "eth-usdt-perp";
        crypto.selectedTimeframe = "4h";
        crypto.persist();
        crypto.write("structurePriceMode", "candles");
        const equity = referenceState("stock-analysis", "?instrument=xnvda-usdt&timeframe=1w");
        assert.deepEqual(equity.instruments.map(i => [i.code, i.name]), [
            ["MU", "美光科技"], ["WDC", "西部数据"], ["AMD", "超威半导体"],
            ["NVDA", "英伟达"], ["ANT", "Anthropic"],
        ]);
        assert.ok(equity.instruments.every(i =>
            i.id === "x" + i.code.toLowerCase() + "-usdt" && i.priceKind === "last"));
        equity.selectedViewWindow = "long";
        equity.write("structurePriceMode", "line");
        equity.persist();
        const traditional = referenceState("traditional-analysis", "");
        assert.deepEqual(traditional.instruments.map(i => i.code), ["XQQQ", "XAUT"]);
        assert.equal(traditional.instrument.code, "XAUT");
        assert.equal(traditional.structureHref,
                     "/traditional/structure?instrument=xaut-usdt&timeframe=1d");
        assert.equal(traditional.read("structurePriceMode"), null);
        const { persistState } = await import("./app/static/core/state.js");
        persistState();
        const reopened = referenceState("market-structure", "?instrument=xmu-usdt&timeframe=1M");
        assert.equal(reopened.structureHref,
                     "/structure-page?instrument=eth-usdt-perp&timeframe=4h");
        assert.equal(reopened.selectedViewWindow, "default");
        assert.equal(reopened.read("structurePriceMode"), "candles");
        const next = referenceState("stock-structure", "?instrument=xaut-usdt&timeframe=1d");
        assert.equal(next.structureHref, "/stocks/structure?instrument=xnvda-usdt&timeframe=1w");
        assert.equal(next.selectedViewWindow, "long");
        assert.equal(next.read("structurePriceMode"), "line");
    """)


def test_manual_switch_updates_bookmark_and_rejects_cross_asset_snapshots():
    run_reference("""
        const href = "http://localhost/stocks/indicators?instrument=xmu-usdt&timeframe=1h&focus=breakout";
        globalThis.window = {
            location: new URL(href),
            history: {
                state: {pageId: "stock-analysis", href},
                replaceState(state, _, url) { this.state = state; window.location = url; },
            },
        };
        const state = referenceState("stock-analysis", window.location.search);
        state.selectedInstrumentId = "xant-usdt";
        state.selectedTimeframe = "1M";
        persistReferenceSelection(state);
        assert.equal(window.history.state.pageId, "stock-analysis");
        assert.equal(window.history.state.href, window.location.href);
        assert.equal(window.location.searchParams.get("focus"), "breakout");
        assert.equal(referenceState("stock-analysis", window.location.search).structureHref,
                     "/stocks/structure?instrument=xant-usdt&timeframe=1M");
        const selected = {instrument_id: "xant-usdt"};
        const wrong = {instrument_id: "btc-usdt-perp"};
        checkReferenceInstrument({snapshot: selected, candles: [selected]}, selected.instrument_id);
        for (const bundle of [wrong, {snapshot: wrong}, {candles: [selected, wrong]},
            {higher_timeframe: {snapshot: wrong}}, {higher_timeframe: {candles: [wrong]}}]) {
            const check = () => checkReferenceInstrument(bundle, selected.instrument_id);
            assert.throws(check, /标的不一致/);
        }
        delete globalThis.localStorage;
        const fallback = referenceState("stock-structure", "?instrument=btc-usdt-perp");
        assert.equal(fallback.instrument.code, "MU");
    """)


def test_main_chart_checks_freshness_and_period_independently_of_task_status():
    run_reference("""
        const { chartWindowReady } = await import("./app/static/pages/referenceInstruments.js");
        const ready = {status: "ready", cache_state:"fresh", freshness_state:"fresh",
                       snapshot:{timeframe:"30d"}, candles:[{timeframe:"30d"}]};
        assert.equal(chartWindowReady(ready, "1M"), true);
        assert.equal(chartWindowReady(ready, "1d"), false);
        for (const extra of [
            {status:"stale"}, {cache_state:"missing"}, {cache_state:"updating"},
            {is_stale:true}, {refresh_enqueued:true}, {timeframe:"1d"},
            {candles:[]}, {candles:[...ready.candles,{timeframe:"4h"}]},
            {snapshot:{timeframe:"1d"}}, ...["unknown","missing","due","expired","stale","lagging"]
                .map(freshness_state=>({freshness_state}))
        ]) {
            assert.equal(chartWindowReady({...ready, ...extra}, "1M"), false);
        }
    """)
