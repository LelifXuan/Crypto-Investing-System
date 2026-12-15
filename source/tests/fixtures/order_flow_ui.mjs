import assert from "node:assert/strict";
import { mountOrderFlow, orderFlowContent, orderFlowStats } from "../../app/static/pages/orderFlow.js";

const bar = {
  close_at: "2026-10-12T00:00:00Z", open: "700", close: "714", change_pct: "2",
  buy: "10", sell: "20", quote_volume: "30", reported: "-10", estimated: "8",
  cvd: "-10", segment: 1, normalized_pct: "-33.33", position_pct: "87.5",
  reported_signal: "price_up_flow_down", estimated_signal: "aligned", efficiency: "0",
  absorption: "可能有被动买盘承接", context: "跌破后收回", quality: "matched",
};
const horizon = { bars: 1, samples: 0, aligned: 0, opposed: 0, flat: 0,
  mean_pct: null, mfe_pct: null, mae_pct: null, payoff: null };
const dto = {
  version: "okx-order-flow-v1", instrument_id: "xmu-usdt", timeframe: "1w",
  symbol: "MU-USDT-SWAP", status: "ready", lower_timeframe: "1h",
  bars: [{ ...bar, close_at: "2026-09-28T00:00:00Z", segment: 0 },
    { ...bar, close_at: "2026-10-05T00:00:00Z", reported: "3", estimated: null, segment: null,
      cvd: null, reported_signal: "unknown", quality: "uncertain", absorption: null }, bar],
  stats: [{ basis: "reported", eligible: 2, events: 1, horizons: [horizon] },
    { basis: "cvd", eligible: 0, events: 0, horizons: [horizon] }],
  divergences: [{ kind: "常规顶背离", first_price: "691", second_price: "725",
    first_cvd: "91", second_cvd: "72", known_at: bar.close_at, neckline: "640" }],
  patterns: [{ name: "左高右低 M 顶", stage: "已收复", neck_low: "737.88", neck_high: "823.03",
    inner_low: "770.10", inner_high: "804", first: "1255.00", second: "1108.72", note: "<untrusted>" }],
};

const html = orderFlowContent(dto);
for (const expected of ["MU-USDT-SWAP", "2026-10-12 00:00 UTC", "常规顶背离", "已收复",
  "737.88 – 823.03", "770.1 – 804", "价涨 · 差额为负", "可能有被动买盘承接",
  "价格与差额同向", "成交额差异可能改变方向", "每百万 USDT", "0%", "0 / 0", "&lt;untrusted&gt;"]) {
  assert.ok(html.includes(expected), expected);
}
assert.doesNotMatch(html, /NaN|Infinity|undefined|<untrusted>/);
const preview = { ...bar, close_at: "2026-10-13T08:00:00Z", reported: "777777" };
const projected = orderFlowContent({ ...dto, preview });
assert.match(html, /本周预览暂缺.*每小时主动买卖总额/);
assert.doesNotMatch(projected, /本周预览暂缺|两种差额方向相反/);
assert.match(orderFlowContent({ ...dto, preview: bar }), /两种差额方向相反/);
for (const estimated of ["0", null]) {
  assert.doesNotMatch(orderFlowContent({ ...dto, preview: { ...bar, estimated } }), /两种差额方向相反/);
}
assert.doesNotMatch(orderFlowContent({ ...dto, timeframe: "1d" }), /本周预览暂缺/);
assert.match(projected, /本周进行中 · 截至 2026-10-13 08:00 UTC 完整小时，未计入统计/);
assert.equal(projected.split("777,777").length, 2, "preview should only occur once");
assert.match(projected, /最近已收盘周线/);
assert.equal(projected.split("最近已收盘")[1], html.split("最近已收盘")[1]);
assert.doesNotMatch(orderFlowContent({ ...dto, preview, timeframe: "1d" }), /本周进行中/);
const dated = ["2026-10-03T00:00:00", "2026-10-05T00:00:00Z", "2026-10-04T00:00:00+00:00"]
  .map(known_at => ({ ...dto.divergences[0], known_at }));
const sorted = orderFlowContent({ ...dto, divergences: dated });
assert.match(sorted, /10-05 00:00 UTC 确认.*10-04 00:00 UTC 确认.*10-03 00:00 UTC 确认/s);
const simultaneous = [{...dto.divergences[0]}, {...dto.divergences[0], kind:"隐性底背离"}];
const cohort = { basis:"cvd", phase:"early", events: simultaneous.map((d, index) =>
  ({...d, strength_pct:index === 0 ? "12.345" : "0"})) };
const paired = orderFlowContent({...dto, divergences:simultaneous, review:{cohorts:[cohort]}});
assert.match(paired, /常规顶背离、隐性底背离/);
assert.match(paired, /常规顶背离<.*差额强度 12.35%.*隐性底背离<.*差额强度 0%/s);
assert.match(sorted, /同向样本平均幅度除以反向样本平均幅度/);
const marks = markup => [...markup.matchAll(/data-flow-mark="(\d+)"/g)].map(m => Number(m[1]));
assert.deepEqual(marks(html), [0,2]);
assert.deepEqual(marks(projected), [0,2], "weekly preview must not generate an event");
assert.deepEqual(marks(orderFlowContent(dto, "estimated")), []);
assert.deepEqual(marks(orderFlowContent(dto, "cvd")), [2], "use confirmation time");
assert.deepEqual(marks(orderFlowContent({...dto, divergences:dated}, "cvd")), [1]);
const questionable = {...bar, quality:"uncertain", reported:"951799", buy:"951809", normalized_pct:"91.217"};
const gap = orderFlowContent({...dto, bars:[bar, questionable], preview:questionable});
assert.deepEqual(marks(gap), [0]);
assert.doesNotMatch(gap, /951,799|951,809|91.217|data-flow-preview>/);
assert.equal((gap.match(/<rect /g) || []).length, 1);
assert.match(gap, /估算 Δ <span class="of-up">\+8/);
assert.match(orderFlowContent({...dto,bars:[{...bar,reported:"0",reported_signal:"neutral"}]}), /data-flow-zero/);
const chartPaths = content => content.split("data-flow-drawer")[0];
const paths = [...chartPaths(html).matchAll(/<path d="([^"]*)"/g)].map(m => m[1]);
assert.equal(paths.length, 3);
assert.match(paths[0], /L/);
assert.doesNotMatch(paths[1], /L/, "estimate must not bridge a missing bar");
assert.doesNotMatch(paths[2], /L/, "CVD must not bridge missing windows");
const boundary = orderFlowContent({ ...dto, bars: [{ ...bar, segment: 0 }, bar] });
const path = [...chartPaths(boundary).matchAll(/<path d="([^"]*)"/g)].at(-1)[1];
assert.doesNotMatch(path, /L/, "adjacent observations can be from different CVD segments");
assert.match(orderFlowStats(dto.stats, "cvd"), /0 对摆动点/);
assert.match(orderFlowStats(dto.stats, "estimated"), /尚无/);

// Test transport, concurrency and cancellation through the real requestJson.
// No browser or server. Deferred requests deliberately resolve out of order.
globalThis.window = { location: { origin: "https://example.test" }, setTimeout, clearTimeout };
globalThis.document = { querySelector: () => ({}) };
const calls = [];
globalThis.fetch = (url, { signal }) => new Promise(resolve => {
  calls.push({ url, signal, finish: payload => resolve({ ok: true, headers:new Headers({"content-type":"application/json"}), json: async () => payload }) });
});
const host = new EventTarget();
const el = dataset => ({ dataset, setAttribute() {}, replaceChildren() { this.innerHTML = ""; } });
const toggle = el({}), body = { hidden: true }, reload = el({}), state = el({}), results = el({});
const elements = { toggle, body, reload, state, results };
host.dataset = {};
host.querySelector = name => elements[name.slice(11, -1)];
host.querySelectorAll = () => [];
host.replaceChildren = () => {};
function click(button) {
  const event = new Event("click");
  Object.defineProperty(event, "target", { value: { closest: () => button } });
  host.dispatchEvent(event);
}
const settle = () => new Promise(resolve => setImmediate(resolve));
const dispose = mountOrderFlow(host, { instrumentId: dto.instrument_id, timeframe: "1M" });
assert.equal(calls.length, 0);
click(toggle);
assert.equal(state.dataset.flowState, "unsupported");
assert.equal(calls.length, 0);
click(el({ flowPeriod: "1d" }));
click(el({ flowPeriod: "1w" }));
assert.equal(calls.length, 2);
assert.ok(calls[0].signal.aborted);
assert.match(calls[1].url, /analysis\/order-flow\?instrument_id=xmu-usdt&timeframe=1w&stream=true$/);
calls[1].finish(dto);
calls[0].finish({ ...dto, timeframe: "1d", symbol: "obsolete" });
await settle();
assert.equal(state.dataset.flowState, "ready");
assert.equal(results.innerHTML, html);
click(reload);
assert.match(calls.at(-1).url, /force=true/);
calls.at(-1).finish({ ...dto, instrument_id: "xamd-usdt", symbol: "AMD-USDT-SWAP" });
await settle();
assert.equal(state.dataset.flowState, "unavailable");
assert.equal(results.innerHTML, "");
click(reload);
calls.at(-1).finish({ ...dto, status: "stale" });
await settle();
assert.equal(state.dataset.flowState, "unavailable");
assert.equal(results.innerHTML, "");
click(reload);
click(toggle);
assert.ok(calls.at(-1).signal.aborted);
calls.at(-1).finish(dto);
click(toggle);
calls.at(-1).finish({ ...dto, status: "unavailable", message: "数据源暂不可用", bars: [] });
await settle();
assert.equal(state.dataset.flowState, "unavailable");
assert.doesNotMatch(state.textContent, /上次发布/);
assert.equal(results.innerHTML, "");
click(el({ flowPeriod: "4h" }));
assert.equal(results.innerHTML, "");
dispose();
assert.ok(calls.at(-1).signal.aborted);
calls.at(-1).finish(dto);
await settle();
const count = calls.length;
click(reload);
assert.equal(calls.length, count);
