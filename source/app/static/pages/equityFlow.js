import { mountSessions } from "./equitySessions.js";
import { readEquityProgress } from "./equityProgress.js";
import { requestJson } from "../core/api.js";
import { escapeHtml as esc } from "../core/dom.js";
import { comparisonCursor, matchesMarket, pairStatus, relativeValue } from "./equityComparison.js";

const NAMES = { total: "全部", large: "大单", medium: "中单", small: "小单" };
// The backend cools down each failed feed for 90 seconds.
const RETRY_DELAY_MS = 91000;
const CORE_FEEDS = ["coinglass","prices","short_volume","short_interest"];
const FEEDS = { coinglass: "CoinGlass 成交资金", prices: "ChartExchange 日线",
  short_volume: "FINRA 卖空成交", short_interest: "FINRA 空头持仓", eastmoney: "东方财富分档" };
const valid = v => v != null && v !== "" && Number.isFinite(Number(v));
function num(v, signed = false) {
  if (!valid(v)) return "—";
  const n = Number(v);
  if (!n) return "0";
  // Keep small nonzero flows distinct from zero, including on narrow SVG
  // axes where amounts are displayed in hundreds of millions of dollars.
  if (Math.abs(n) < .00001) {
    return (signed && n > 0 ? "+" : "") + n.toExponential(1).replace(".0e","e");
  }
  return n.toLocaleString("zh-CN", {
    maximumFractionDigits: Math.abs(n) < .01 ? 5 : 2, signDisplay: signed ? "exceptZero" : "auto",
  });
}
const pct = (v, signed = false) => signed ? relativeValue(v) : valid(v) ? num(v) + "%" : "—";
const scaled = (v, unit, signed = false) => valid(v) ? num(Number(v) / unit, signed) : "—";
const cash = (v, signed = true) => scaled(v, 1e8, signed);
const shares = v => scaled(v, 1e4);
const moneyCell = v => `<span class="eq-sign" data-tone="${v > 0 ? 'in' : v < 0 ? 'out' : 'flat'}">${cash(v)}</span>`;
const table = (labels, body) => `<div class="eq-scroll"><table><thead><tr>${labels.map(s => `<th>${s}</th>`).join("")}</tr></thead><tbody>${body}</tbody></table></div>`;
const row = cells => `<tr>${cells.map(s => `<td>${s}</td>`).join("")}</tr>`;
const buttons = (labels, picked) => Object.entries(labels).map(([key, title]) =>
  `<button type="button" data-eq-size="${key}" aria-pressed="${picked === key}">${title}</button>`).join("");
const statusFor = (data, key) => data.sources.find(s => s.source === key);
// Date.parse stops at milliseconds. Preserve the remaining digits of the UTC
// receipt so a replay cannot show a correction even one microsecond too early.
function instant(value) {
  const iso = /(?:T\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?(?:Z|[+-]\d{2}:\d{2})$/.exec(value);
  const ms = Date.parse(value);
  if (!iso || !Number.isFinite(ms)) throw new Error("Invalid receipt time");
  return BigInt(ms) * 1000n + BigInt((iso[1] || "").padEnd(6,"0").slice(3));
}

function stateLine(source) {
  if (source?.status !== "ready") return "—";
  return esc(source.through) + " · " + source.count + " 条";
}

// Filter the read model before building any SVG, tooltip, table or statistic.
// The server retains older versions for replay and evaluates each feed's
// own publication cadence (daily cash trades vs twice-monthly positions).
function verifiedStock(next) {
  const data = {...next};
  const sources = [];
  for (const key of Object.keys(FEEDS)) {
    const field = key === "coinglass" ? "flows" : key;
    const rows = next[field];
    const source = statusFor(next,key);
    if (["ready","partial"].includes(next.status) && source?.status === "ready" &&
        rows.length && source.count === rows.length &&
        source.through === rows.at(-1).day) sources.push(source);
    else data[field] = [];
  }
  data.sources = sources;
  if (!data.flows.length) data.windows = [];
  if (!data.prices.length) {
    // CoinGlass carries its own close. Price changes, coverage checks and
    // the price trend counts also require independent daily price bars.
    data.flows = data.flows.map(f => ({...f, change_pct:null, coverage_warning:false, price_mismatch:false}));
    data.windows = data.windows.map(w => ({...w, flagged:0, up_out:"—", down_in:"—", comparable:"—"}));
  }
  if (!data.flows.length && !data.short_volume.length && !data.short_interest.length && !data.eastmoney.length) {
    data.status = "unavailable";
  }
  return data;
}

function verifiedMarket(result, symbol) {
  // A valid feed can end earlier than its peers. Only display its observed
  // history through that date, never a carried-forward summary or pair.
  const history = new Map(result.rows.filter(r => r.source?.status === "ready" &&
    r.source.count > 0 && r.source.through &&
    (r.source.through < result.day || (r.source.through === result.day && r.count > 0)))
    .map(r => [r.symbol,r.source.through]));
  const ready = new Set([...history].filter(([,end]) => end === result.day).map(([key]) => key));
  if (!ready.size) return {day:null, rows:[]};
  const rows = result.rows.map(r => ready.has(r.symbol) ? r : {
    symbol:r.symbol, kind:r.kind, source:history.has(r.symbol) ? r.source : null,
  });
  const stocks = rows.filter(r => r.kind === "equity");
  const days = result.days?.map(d => {
    const net_pct = Object.fromEntries([...history].map(([k,end]) => [k,d.day <= end ? d.net_pct[k] : null]));
    const values = stocks.map(r => net_pct[r.symbol]).filter(valid);
    return {...d, net_pct, stocks_available:values.length, stocks_negative:values.filter(v => v < 0).length};
  });
  const candidates = ready.has(symbol) ? result.comparisons || [] : [];
  const comparisons = candidates.filter(c => ready.has(c?.benchmark) &&
    matchesMarket(c,days,result.day,symbol));
  return {...result, rows, days, comparisons, rejectedPair: comparisons.length < candidates.length};
}

function waiting(message) {
  return `<span class="eq-wait">${esc(message)}<span aria-hidden="true" class="shimmer-bar loading-pulse"></span></span>`;
}

// All numbers are decimal strings in the API. Convert only for screen geometry
// and labels. Gaps in the independent price series never become zeroes.
function chart(rows, kind, label, size) {
  if (!rows.length) return '<p class="eq-note">暂无可用记录。</p>';
  const amount = rows.map(d => Number(d.value));
  const prices = rows.filter(d => valid(d.price)).map(d => Number(d.price));
  const min = Math.min(0, ...amount), max = Math.max(0, ...amount);
  const bottom = Math.min(...prices), top = Math.max(...prices);
  const width = 750, height = 226, left = 70, right = 677, base = 191, start = 18;
  const step = (right - left) / rows.length;
  const x = i => left + (i + .5) * step;
  const y = v => start + (max - v) * (base - start) / (max - min || 1);
  const py = v => top === bottom ? 104 : start + (top - v) * (base - start) / (top - bottom);
  const zero = y(0);
  let path = "", join = false;
  const bars = rows.map((d,i) => {
    const h = y(amount[i]);
    if (valid(d.price)) path += (join ? "L" : "M") + x(i) + " " + py(Number(d.price));
    join = valid(d.price);
    const w = Math.min(step * .68, 38);
    return `<rect x="${x(i)-w/2}" width="${w}" y="${Math.min(h,zero)}" height="${amount[i] === 0 ? 0 : Math.max(Math.abs(h-zero),1)}"
      fill="${kind === "flow" || kind === "east" ? (amount[i] < 0 ? "#cb5361" : "#119687") : "#6888b9"}"
      opacity="${d.flag ? '.4' : '.93'}" rx="1"><title>${esc(d.day)} · ${num(d.value)}</title></rect>`;
  }).join("");
  // Keep the zero baseline legible on one-sided distributions. The text
  // boxes use up to 18 viewBox units. Leave the scale and bar heights intact.
  const legend = [...new Set([min,max,0])].filter(t => !t || Math.abs(y(t)-zero) >= 20).map(t =>
    `<text x="63" text-anchor="end" y="${y(t)+4}">${scaled(t,size)}</text>`).join("");
  const priceTicks = [...new Set(prices.length ? [top,bottom] : [])].map(t =>
    `<text x="686" class="eq-price" y="${py(t)+4}">${num(t)}</text>`).join("");
  const dates = [...new Set([0,Math.floor(rows.length/2),rows.length-1])].map(i =>
    `<text x="${x(i)}" y="217" text-anchor="middle">${esc(rows[i].day)}</text>`).join("");
  const grid = [start,104,base,zero].map(h =>
    `<line x1="${left}" x2="${right}" y1="${h}" y2="${h}" stroke="currentColor" opacity="${h === zero ? '.4' : '.13'}"/>`).join("");
  return `<div class="eq-plot" data-eq-chart="${kind}" role="group" aria-label="${label}，左右键逐期读取" tabindex="0">
    <svg viewBox="0 0 ${width} ${height}" aria-hidden="true">${grid}${legend}${priceTicks}${dates}${bars}
    <path d="${path}" fill="none" stroke="#be8023" stroke-width="2.3" stroke-linejoin="round"/>
    <line data-marker x1="${x(rows.length-1)}" x2="${x(rows.length-1)}" y1="10" y2="196" stroke="currentColor" stroke-dasharray="3 4"/></svg>
    <p class="eq-reading">${rows.at(-1).text}</p></div>`;
}

function flowSlice(data, range) {
  return range === "all" ? data.flows : data.flows.slice(-Number(range));
}

function rangeOptions(data, range) {
  const n = data.flows.length;
  if (n <= 5) return "";
  const sizes = [5,10,20,60].filter(v => v < n).map(String).concat("all");
  return `<div class="eq-row" data-eq-ranges><span>图表与大单对照</span>
    <div>${sizes.map(k => `<button type="button" data-eq-range="${k}" aria-pressed="${k === range}">${k === "all" ? "全部 "+n : "近 "+k} 条</button>`).join("")}</div></div>`;
}

function flowTrace(rows,basis) {
  return rows.map(f => ({
      row: f, day: f.day, price: f.close, value: f[basis].net, flag: f.coverage_warning || f.price_mismatch,
      text: `${esc(f.day)} · 收盘 $${num(f.close)} · ${NAMES[basis]}净额 ${moneyCell(f[basis].net)} 亿 · 流入 ${cash(f[basis].buy,false)} / 流出 ${cash(f[basis].sell,false)} 亿${f.coverage_warning ? " · 成交覆盖偏低" : ""}${f.price_mismatch ? " · 收盘价有差异" : ""}`
    }));
}

function series(data, basis, range) {
  const prices = new Map(data.prices.map(p => [p.day, p.close]));
  return {
    flow: flowTrace(flowSlice(data,range),basis),
    volume: data.short_volume.map(d => ({ day:d.day, value:d.short, price:prices.get(d.day),
      text: `${esc(d.day)} · 卖空 ${shares(d.short)} 万股 · 占场外 ${pct(100*d.short/d.total)} · 场外总量 ${shares(d.total)} 万股` })),
    interest: data.short_interest.map(d => ({ day:d.day, value:d.short, price:prices.get(d.day),
      text: `${esc(d.day)} 结算 · 持仓 ${shares(d.short)} 万股 · 回补天数 ${num(d.days_to_cover)} · 日均 ${shares(d.average_daily)} 万股` })),
    east: data.eastmoney.map(d => ({ day:d.day, value:d.main, price:d.close,
      text: `${esc(d.day)} · 主力 ${moneyCell(d.main)} 亿 · 超大 ${cash(d.extra_large)} / 大 ${cash(d.large)} / 中 ${cash(d.medium)} / 小 ${cash(d.small)} 亿` })),
  };
}

function oppositeFlow(f) {
  if (f.total.net < 0 && f.large.net > 0) return "当日总净流出，大单净流入。";
  if (f.total.net > 0 && f.large.net < 0) return "当日总净流入，大单净流出。";
  return "";
}

function distribution(f) {
  const max = Math.max(1, ...["large","medium","small"].flatMap(k => [+f[k].buy,+f[k].sell]));
  const parts = ["large","medium","small"].map(k => {
    const b = f[k];
    return `<div class="eq-split"><span>${NAMES[k]}</span>
      <span>${cash(b.buy,false)}</span>
      <div class="eq-sides"><i style="width:${b.buy/max*50}%"></i><i style="width:${b.sell/max*50}%"></i></div>
      <span>${cash(b.sell,false)}</span>${moneyCell(b.net)}</div>`;
  }).join("");
  return `<div class="eq-row"><h4>成交分布</h4><span>${esc(f.day)} · 亿美元</span></div>
    <div class="eq-split eq-headers"><span>分档</span><span>流入</span><span></span><span>流出</span><span>净额</span></div>
    ${parts}<div class="eq-split eq-total"><b>合计</b><span>${cash(f.total.buy,false)}</span><span></span><span>${cash(f.total.sell,false)}</span>${moneyCell(f.total.net)}</div>
    <p class="eq-note">${f.unclassified > 0 ? "含未分档成交，分档净额不可直接加总。" : ""}${oppositeFlow(f)}按成交规模分档，不能据此识别交易者身份。</p>`;
}

function daySummary(f) {
  if (!f) return "";
  const direction = !valid(f.total.net) ? "总净额缺失" : f.total.net < 0 ? "总净流出" : f.total.net > 0 ? "总净流入" : "总净额为零";
  const largeDirection = !valid(f.large.net) ? "大单净额缺失" : f.large.net > 0 ? "大单净流入" : f.large.net < 0 ? "大单净流出" : "大单净额为零";
  const opposite = oppositeFlow(f);
  return `<section class="eq-day-summary" aria-label="所选交易日摘要">
    <div class="eq-row"><h4>所选交易日</h4><button type="button" data-eq-open="distribution">成交分布</button></div>
    <p class="eq-day-label">${esc(f.day)}</p>
    <dl class="eq-day-figures">
      <div><dt>总净额 · 亿美元</dt><dd class="eq-total">${moneyCell(f.total.net)}</dd></div>
      <div><dt>大单净额 · 亿美元</dt><dd>${moneyCell(f.large.net)}</dd></div>
      <div class="eq-day-direction"><dt>方向</dt><dd>${direction} · ${largeDirection}${opposite ? "（与大单反向）" : ""}</dd></div>
    </dl>
    <p class="eq-note">${f.unclassified > 0 ? "含未分档成交，分档净额不可直接加总。" : ""}按成交规模分档，不能据此识别交易者身份。</p>
  </section>`;
}

function flowNotes(f) {
  return [f.coverage_warning && "覆盖偏低", f.price_mismatch && "价格有差异",
    f.unclassified > 0 && "有未分档"].filter(Boolean).join(" · ") || "—";
}

function outflowDetail(recent) {
  // Use the same trailing records for both counts. Removing suspect days
  // never pulls in an earlier session or changes the original totals.
  if (!recent.length) return "";
  const clean = recent.filter(f => !f.coverage_warning && !f.price_mismatch);
  const excluded = recent.length - clean.length;
  const opposite = f => f.total.net < 0 && f.large.net > 0;
  const count = rows => {
    if (!rows.length) return "没有剩余记录";
    const negative = rows.filter(f => f.total.net < 0);
    return negative.length
      ? `${rows.length} 条中 ${negative.length} 天总净流出，其中 ${negative.filter(opposite).length} 天大单净流入`
      : `${rows.length} 条中没有总净流出日`;
  };
  const dates = recent.filter(opposite).reverse();
  return `<details data-eq-outflows><summary>大单对照 · 最近 ${count(recent)}</summary>
    <p class="eq-note">${esc(recent[0].day)} 至 ${esc(recent.at(-1).day)}。
      ${excluded ? "剔除 "+excluded+" 条待核对记录后，"+count(clean)+"。" : ""}
      按成交规模分档，无法据此认定机构派发。</p>
    ${dates.length ? `<p class="eq-note">总净流出且大单净流入的交易日，净额单位为亿美元。点选日期核对上方分布与净额图。</p>
      ${table(["交易日","收盘 USD","总净额","大单净额","中单净额","小单净额","核对"],
        dates.map(f => row([`<button type="button" data-eq-day="${esc(f.day)}">${esc(f.day)}</button>`,num(f.close),
          ...["total","large","medium","small"].map(k => moneyCell(f[k].net)),flowNotes(f)])).join(""))}` : ""}
    </details>`;
}

function history(data) {
  return table(["交易日","收盘 USD","涨跌","流入","流出","净额","大单净额","中单净额","小单净额","核对"],
    [...data.flows].reverse().map(f => row([`<button type="button" data-eq-day="${esc(f.day)}">${esc(f.day)}</button>`,num(f.close),pct(f.change_pct,true),cash(f.total.buy,false),cash(f.total.sell,false),
      ...["total","large","medium","small"].map(k=>moneyCell(f[k].net)),flowNotes(f)])).join(""));
}

function windowRows(data) {
  const rows = (data.windows || []).filter(w => w.count <= 20);
  return rows.length ? rows : (data.windows || []);
}

function windows(data, range) {
  const latest = data.windows.at(-1);
  if (!latest) return "";
  const rows = windowRows(data);
  return `<section class="eq-window">
    <div class="eq-row"><h4>资金持续性</h4><button type="button" data-eq-open="windows">窗口明细</button></div>
    <div class="eq-window-bars">${rows.map(w => {
      const ratio = w.count ? w.negative / w.count * 100 : 0;
      return `<div class="eq-window-row" data-eq-window="${esc(w.count)}">
        <span>近 ${esc(w.count)} 条</span>
        <span class="eq-window-track" aria-hidden="true"><i class="${ratio > 0 ? "out" : "zero"}" style="width:${ratio}%"></i></span>
        <b>${esc(w.negative)} / ${esc(w.count)}</b>
        <small>${esc(w.start)} 至 ${esc(w.end)}</small>
      </div>`;
    }).join("")}</div>
    <p class="eq-note">${esc(latest.start)} 至 ${esc(latest.end)}，按来源记录计数。涨跌按原股前收比较。${latest.missing_sessions == null ? "交易日历不完整。" : latest.missing_sessions ? "缺少 "+latest.missing_sessions+" 个交易日。" : ""}${latest.flagged ? latest.flagged+" 条收盘有差异或成交额低于原股最低价乘成交量的一半。原始总额保留，价量对照已剔除。" : ""}</p>
    <div data-eq-split-window>${outflowDetail(flowSlice(data,range))}</div>
  </section>`;
}

function windowsDetail(data) {
  const latest = data.windows.at(-1);
  if (!latest) return '<p class="eq-note">暂无窗口记录。</p>';
  return `<p class="eq-note">最近记录窗口，按来源记录条数计数；涨跌以原股前收比较。</p>
    ${table(["最近记录","净流出天数","总净额","大单","中单","小单","价涨净流出","价跌净流入","可比日"],
      data.windows.map(w=>row([w.count+" 条",w.negative+" / "+w.count,moneyCell(w.net),moneyCell(w.large),moneyCell(w.medium),moneyCell(w.small),w.up_out,w.down_in,w.comparable])).join(""))}
    <p class="eq-note">${esc(latest.start)} 至 ${esc(latest.end)}，按来源记录计数。涨跌按原股前收比较。${latest.missing_sessions == null ? "交易日历不完整。" : latest.missing_sessions ? "缺少 "+latest.missing_sessions+" 个交易日。" : ""}${latest.flagged ? latest.flagged+" 条收盘有差异或成交额低于原股最低价乘成交量的一半。原始总额保留，价量对照已剔除。" : ""}</p>`;
}

function clearPanel(body) {
  for (const selector of ["[data-eq-cash]", "[data-eq-windows-slot]", ".eq-feeds", "[data-eq-extra]", ".eq-shorts"]) {
    const slot = body.querySelector(selector);
    if (!slot) continue;
    slot.replaceChildren();
    if (slot.matches(".eq-shorts")) slot.hidden = true;
  }
}

// A streamed read only adds completed sources. Keep independent chart nodes
// mounted, so a FINRA receipt cannot move the cursor on the cash-flow chart.
function renderPanel(body, data, traces, basis, range, prior) {
  // A fresh snapshot may omit a revoked provider. Only successive frames
  // of this same stream are incremental, so other reads replace all slots.
  if (!prior || data.status === "unavailable") clearPanel(body);
  if (data.status === "unavailable") return;
  const slot = selector => body.querySelector(selector);
  const added = key => statusFor(data,key) && !(prior && statusFor(prior,key));
  const last = data.flows.at(-1);
  const source = k => stateLine(statusFor(data,k));
  const plot = (key,title,amount,footer) => `<section><div class="eq-row"><h4>${title}</h4><span>${source(key)}</span></div>
    ${chart(traces[amount],amount,title,amount === "east" ? 1e8 : 1e4)}<p class="eq-note">${footer}</p></section>`;
  slot(".eq-feeds").innerHTML = data.sources.map(s =>
    `<span data-source="${esc(s.source)}" data-state="ready" title="${esc(s.fetched_at || s.message || "")}">${FEEDS[s.source]} · ${stateLine(s)}</span>`).join("") +
    '<button type="button" data-eq-open="sources">来源与读取时刻</button>';
  if (last && (added("coinglass") || added("prices"))) {
    slot("[data-eq-cash]").innerHTML = `<div class="eq-flow-grid">
      <section class="eq-flow-main">
        <div class="eq-row"><h4>CoinGlass 净流入 · 亿美元</h4><div>${buttons(NAMES,basis)}</div></div>
        ${rangeOptions(data,range)}
        <div data-flow-area>${chart(traces.flow,"flow","成交净额",1e8)}</div>
        <p class="eq-note">按来源买入减卖出。无法确认覆盖全部交易场所，净流出不等于资金撤离或形态确认。</p>
        <div class="eq-detail-links">
          <button type="button" data-eq-open="history">逐日明细</button>
        </div>
      </section>
      <div data-eq-distribution>${daySummary(last)}</div>
    </div>`;
    slot("[data-eq-windows-slot]").innerHTML = windows(data,range);
  }
  const shorts = slot(".eq-shorts");
  if (traces.volume.length || traces.interest.length) {
    shorts.hidden = false;
    if (traces.volume.length && (added("short_volume") || added("prices"))) {
      shorts.querySelector('[data-eq-chart="volume"]')?.closest("section").remove();
      shorts.insertAdjacentHTML("afterbegin", plot("short_volume","每日场外卖空 · 万股","volume","限 FINRA 公开报告的场外成交，包含豁免。卖空占比以同口径场外成交量为分母。"));
    }
    if (traces.interest.length && (added("short_interest") || added("prices"))) {
      shorts.querySelector('[data-eq-chart="interest"]')?.closest("section").remove();
      shorts.insertAdjacentHTML("beforeend", plot("short_interest","空头持仓 · 万股","interest","按结算日展示每月两次的持仓快照，实际公布滞后。不能用每日卖空成交推算持仓。"));
    }
  }
  if (added("eastmoney")) {
    slot("[data-eq-extra]").innerHTML = `<details data-eq-eastmoney><summary>东方财富独立对照 · 主力净额与收盘价 · ${source("eastmoney")}</summary>
      ${plot("eastmoney","东方财富主力净额 · 亿（来源单位）","east","主力为大单与超大单合计。分档、价格及成交归类可能不同，方向可相反，金额不与 CoinGlass 合并。")}</details>`;
  }
}

function pairFor(data, benchmark) {
  return data.comparisons?.find(p => p.benchmark === benchmark);
}

function relativeReceipts(data, symbol, benchmark) {
  return data.rows.filter(x => [symbol, benchmark].includes(x.symbol)).map(x => {
    const s = x.source;
    const stamp = s.fetched_at?.slice(0,19).replace("T"," ") || "—";
    return `${esc(x.symbol)} ${esc(stamp)}`;
  }).join(" · ");
}

function relative(data, symbol, benchmark) {
  const pair = pairFor(data, benchmark);
  if (!pair) return '<p class="eq-note">暂无同日可比数据。</p>';
  if (pair.status === "not_current") return '<p class="eq-note">原股或 ETF 缺少表头日期的记录，暂不比较。可在上表核对来源截至日。</p>';
  if (pair.status === "calendar_unavailable") return '<p class="eq-note">交易日历不足，无法对齐。</p>';
  const stock = esc(symbol), etf = esc(benchmark);
  const limit = Math.max(0, ...pair.windows.map(w => valid(w.spread_pp) ? Math.abs(Number(w.spread_pp)) : 0)) || 1;
  const windowBars = pair.windows.map(w => {
    const has = valid(w.spread_pp);
    const value = has ? Number(w.spread_pp) : 0;
    const tone = !has ? "" : value > 0 ? "pos" : value < 0 ? "neg" : "zero";
    const width = has ? Math.min(50, Math.abs(value) / limit * 50) : 0;
    return `<div class="eq-pair-window" data-eq-sessions="${esc(w.sessions)}">
      <span>近 ${esc(w.sessions)} 日</span>
      <span class="eq-pair-sample">${esc(w.count)} / ${esc(w.sessions)} 可比</span>
      <span class="eq-spread-track${has ? "" : " is-gap"}" aria-hidden="true">${has ? `<i class="${tone}" style="width:${width}%"></i>` : ""}</span>
      <b>${has ? relativeValue(w.spread_pp, " 个百分点") : "—"}</b>
    </div>`;
  }).join("");
  return `<div data-eq-pair-history></div>
    <div class="eq-pair-windows" data-eq-pair-windows>
      <div class="eq-row"><h5>窗口差值（百分点）</h5><span class="eq-note">${stock} 减 ${etf}，按共同交易日</span></div>
      ${windowBars || '<p class="eq-note">暂无窗口记录。</p>'}
      <p class="eq-note">差值为 ${stock} 累计净占比减 ${etf} 累计净占比，沿用 CoinGlass 原值，未按独立核价结果筛选。</p>
      ${pair.status === "incomplete" ? '<p class="eq-note">部分日期缺失或日历不足。缺失日期不计入双方汇总，不向前补足。</p>' : ""}
      <div class="eq-detail-links">
        <button type="button" data-eq-open="relative-windows">窗口表与口径</button>
        <button type="button" data-eq-open="relative-days">逐日配对</button>
      </div>
    </div>`;
}

function relativeWindowsDetail(data, symbol, benchmark) {
  const pair = pairFor(data, benchmark);
  if (!pair) return '<p class="eq-note">暂无同日可比数据。</p>';
  if (pair.status === "not_current") return '<p class="eq-note">原股或 ETF 缺少表头日期的记录，暂不比较。可在上表核对来源截至日。</p>';
  if (pair.status === "calendar_unavailable") return '<p class="eq-note">交易日历不足，无法对齐。</p>';
  const stock = esc(symbol), etf = esc(benchmark);
  const diff = n => relativeValue(n, "");
  return `${table(["交易日窗口","起始日","可比 / 计划",stock+" 净占比",etf+" 净占比","差值（百分点）","原股占比较低","仅原股净流出","双方净流出"],
    pair.windows.map(w => row([`近 ${esc(w.sessions)} 日`,esc(w.start),esc(w.count)+" / "+esc(w.sessions),
      relativeValue(w.stock_pct),relativeValue(w.benchmark_pct),diff(w.spread_pp),
      esc(w.weaker_days)+" 天",esc(w.stock_only_outflow)+" 天",esc(w.both_outflow)+" 天"])).join(""))}
    <p class="eq-note">按交易日历取窗口，仅保留双方均有记录的日期。差值为 ${stock} 累计净占比减 ${etf} 累计净占比。沿用 CoinGlass 原值，未按独立核价结果筛选。</p>
    <p class="eq-note">读取时间 UTC · ${relativeReceipts(data, symbol, benchmark)}</p>
    ${pair.status === "incomplete" ? '<p class="eq-note">部分日期缺失或日历不足。缺失日期不计入双方汇总，不向前补足。</p>' : ""}`;
}

function relativeDaysDetail(data, symbol, benchmark) {
  const pair = pairFor(data, benchmark);
  if (!pair) return '<p class="eq-note">暂无同日可比数据。</p>';
  if (!pair.days?.length) return '<p class="eq-note">暂无逐日配对记录。</p>';
  const stock = esc(symbol), etf = esc(benchmark);
  const diff = n => relativeValue(n, "");
  return table(["交易日",stock+" 净占比",etf+" 净占比","差值（百分点）","成交分类","计入对照"],
    [...pair.days].reverse().map(d => row([esc(d.day),relativeValue(d.stock_pct),relativeValue(d.benchmark_pct),
      diff(d.spread_pp),esc(pairStatus(d,symbol,benchmark)),d.spread_pp == null ? "排除" : "计入"])).join(""));
}

function relativePanel(data, symbol, benchmark) {
  if (!data.comparisons?.length) return "";
  return `<section class="eq-relative eq-relative-card"><div class="eq-row"><h4>${esc(symbol)} 与 ETF · 共同交易日</h4>
    <div role="group" aria-label="对照 ETF">${["SOXX","QQQ","SPY"].filter(k=>data.comparisons.some(c=>c.benchmark===k)).map(k =>
      `<button type="button" data-eq-benchmark="${k}" aria-pressed="${benchmark === k}">${k}</button>`).join("")}</div></div>
    <div data-eq-relative>${relative(data,symbol,benchmark)}</div></section>`;
}

function marketDaysTable(data) {
  if (!data.day || !data.days) return '<p class="eq-note">暂无同日可比数据。</p>';
  if (!data.days.length) return '<p class="eq-note">交易日历暂不可用，无法逐日对照。</p>';
  const stocks = data.rows.filter(s => s.kind === "equity");
  const etfs = data.rows.filter(s => s.kind === "etf");
  const latest = data.days.at(-1);
  const count = d => d.stocks_available ? esc(d.stocks_negative)+" / "+esc(d.stocks_available) : "—";
  const cell = v => {
    if (!valid(v)) return "—";
    const tone = v > 0 ? "in" : v < 0 ? "out" : "flat";
    const label = v > 0 && v < .01 ? "微流入 (&lt;0.01%)" : v < 0 && v > -.01 ? "微流出 (&lt;0.01%)" : pct(v,true);
    return `<span class="eq-sign" data-tone="${tone}">${label}</span>`;
  };
  return `<p class="eq-note">最近 ${esc(data.days.length)} 个交易日各标的净额占成交额的比例。家数只统计观察名单中当日有记录的原股，ETF 单列。缺失显示为横线，零值计入分母。</p>
    ${table(["交易日","原股净流出 / 可用",...stocks.map(s => esc(s.symbol)),...etfs.map(s => "ETF · "+esc(s.symbol))],
      [...data.days].reverse().map(d => row([esc(d.day),count(d),
        ...[...stocks,...etfs].map(s => cell(d.net_pct[s.symbol]))])).join(""))}
    <p class="eq-note">最新日 ${esc(latest.day)}：原股净流出 ${count(latest)} 家。</p>`;
}

function marketTable(data) {
  if (!data.day) return "暂无同日可比数据。";
  const sample = s => {
    if (!s.window_start) return "—";
    const gap = s.missing_sessions == null ? " · 日历待核对" : s.missing_sessions ? " · 缺 " + esc(s.missing_sessions) + " 日" : "";
    return esc(s.window_start) + gap;
  };
  return `${table(
    ["标的","类别","涨跌","当日净额","当日大单","当日净占比","起始日","净流出 / 记录","大单净流出 / 记录","累计净额","累计净占比","来源截至"],
    data.rows.map(s => row([esc(s.symbol),s.kind==="etf"?"ETF":"原股",pct(s.change_pct,true),moneyCell(s.net),moneyCell(s.large),
      pct(s.net_pct,true),sample(s),s.count ? esc(s.negative)+" / "+esc(s.count) : "—",
      s.count && s.large_negative != null ? esc(s.large_negative)+" / "+esc(s.count) : "—",
      moneyCell(s.window_net),pct(s.window_net_pct,true),stateLine(s.source)])).join(""))}
    <p class="eq-note">各取截至同日的最近 20 条，历史较短时按实有条数。累计净占比为累计净额除以同期成交额，包含来源未分档成交。未更新的标的留空。ETF 成交资金不代表份额申赎，不将重叠成分合计。</p>`;
}

function marketValue(row, mode) {
  return mode === "window" ? row.window_net_pct : row.net_pct;
}

function marketSummary(data, mode) {
  const stocks = data.rows.filter(r => r.kind === "equity");
  const ready = stocks.filter(r => r.count);
  const notes = [];
  for (const row of data.rows) {
    if (!row.count) notes.push(`${row.symbol} 当日未更新`);
    else if (row.missing_sessions == null) notes.push(`${row.symbol} 日历待核对`);
    else if (row.missing_sessions > 0) notes.push(`${row.symbol} 缺 ${row.missing_sessions} 个交易日`);
  }
  const label = mode === "window" ? "累计净占比" : "当日净占比";
  return [`截至 ${data.day}`, `原股 ${ready.length}/${stocks.length} 家有记录`, label, ...notes].join(" · ");
}

function marketBarRows(data, symbol, mode) {
  const rows = data.rows || [];
  const limit = Math.max(0, ...rows.map(r => marketValue(r, mode)).filter(valid).map(v => Math.abs(Number(v)))) || 1;
  const group = (kind, title) => {
    const list = rows.filter(r => r.kind === kind);
    return `<div class="eq-market-group" data-market-group="${kind}"><h5>${title}</h5>
      ${list.map(r => {
        const value = marketValue(r, mode);
        const has = valid(value);
        const current = r.symbol === symbol;
        const number = has ? Number(value) : 0;
        const tone = !has ? "" : number > 0 ? "pos" : number < 0 ? "neg" : "zero";
        const width = has ? Math.min(50, Math.abs(number) / limit * 50) : 0;
        const sample = r.count
          ? `${r.count} 条${r.missing_sessions == null ? " · 日历待核对" : r.missing_sessions ? " · 缺 " + r.missing_sessions + " 日" : ""}`
          : (r.source?.through ? `未更新 · 截至 ${r.source.through}` : "缺口");
        return `<div class="eq-market-row${current ? " is-current" : ""}" data-market-symbol="${esc(r.symbol)}"${current ? ' aria-current="true"' : ""}>
          <span class="eq-market-symbol">${esc(r.symbol)}${current ? ' <em>当前</em>' : ""}</span>
          <span class="eq-market-track${has ? "" : " is-gap"}" aria-hidden="true">${has ? `<i class="${tone}" style="width:${width}%"></i>` : ""}</span>
          <span class="eq-market-reading">${has ? relativeValue(value) : "—"}</span>
          <span class="eq-market-sample">${esc(sample)}</span>
        </div>`;
      }).join("")}
    </div>`;
  };
  return `${group("equity", "原股")}${group("etf", "ETF")}`;
}

function marketCard(data, symbol, mode) {
  if (!data.day) return "暂无同日可比数据。";
  return `<section class="eq-market-card" data-eq-market-card>
    <div class="eq-row"><h4>市场对照</h4>
      <div role="group" aria-label="对照口径">
        <button type="button" data-eq-market-mode="day" aria-pressed="${mode === "day"}">当日净占比</button>
        <button type="button" data-eq-market-mode="window" aria-pressed="${mode === "window"}">累计净占比</button>
      </div>
    </div>
    <p class="eq-note" data-eq-market-summary>${esc(marketSummary(data, mode))}</p>
    <div data-eq-market-bars>${marketBarRows(data, symbol, mode)}</div>
    <div class="eq-detail-links">
      <button type="button" data-eq-open="market-table">市场明细</button>
      <button type="button" data-eq-open="market-days">逐日横向对照</button>
    </div>
  </section>`;
}

function sourcesDetail(data) {
  return `${table(["来源","最后数据","读取时间 UTC","状态"], data.sources.map(s =>
    row([FEEDS[s.source],esc(s.through || "—"),esc(s.fetched_at?.slice(0,16).replace("T"," ") || "—"),
      esc(s.message || "可用")])).join(""))}
    <p class="eq-note"><a href="https://www.coinglass.com/stocks/${esc(data.symbol)}/funds" target="_blank" rel="noopener noreferrer">CoinGlass 资金页</a> ·
    <a href="https://www.finra.org/finra-data/browse-catalog/short-sale-volume-data/daily-short-sale-volume-files" target="_blank" rel="noopener noreferrer">FINRA 卖空成交</a> ·
    <a href="https://www.finra.org/finra-data/browse-catalog/equity-short-interest" target="_blank" rel="noopener noreferrer">FINRA 空头持仓</a></p>`;
}

export function mountEquityFlow(host, instrument, close, jump, replay, reopen) {
  if (!document.querySelector("link[data-equity-css]")) {
    const css = document.createElement("link");
    css.rel = "stylesheet";
    css.href = new URL("./equityFlow.css",import.meta.url).href;
    css.dataset.equityCss = "";
    document.head.append(css);
  }
  const lifecycle = new AbortController();
  const signal = lifecycle.signal;
  const symbol = instrument.split("-")[0].slice(1).toUpperCase();
  const cutoff = replay?.at;
  const utcTime = new Date(cutoff || Date.now() - 1000).toISOString().slice(0, 19);
  const title = cutoff ? ` · 回放至 ${utcTime.replace("T", " ")} UTC` : "";
  host.innerHTML = `<section class="eq-panel"><div class="eq-row"><h3>${esc(symbol)} · 原股资金${title}</h3>
    <div><button type="button" data-eq-latest ${cutoff ? "" : "hidden"}>返回最新</button>
    ${cutoff ? "" : '<button type="button" data-session-toggle aria-expanded="false">隔夜与周末</button>'}
    <button type="button" data-market-toggle ${cutoff ? "hidden" : ""} aria-expanded="false">${cutoff ? "当时市场对照" : "市场对照"}</button>
    <button type="button" data-eq-refresh ${cutoff ? "hidden" : ""}>刷新资金</button><button type="button" data-eq-close>收起</button></div></div>
    ${replay?.context ? `<p class="eq-note">代币形态 · ${esc(replay.context)} · 按该根 K 线收盘时刻核对原股资金。</p>` : ""}
    <details class="eq-replay" ${cutoff ? "open" : ""}><summary>按时点回放</summary>
      <form class="eq-row" data-eq-replay>
        <div><label>截止时间（UTC） <input type="datetime-local" required step="1" value="${utcTime}"></label>
        <button type="submit">查看当时资金</button></div>
        <span class="eq-note">仅读取该时刻前已留存的版本。交易日或结算日早于读取日的记录不会提前出现。</span>
      </form>
    </details>
    <section data-eq-sessions hidden></section>
    <p role="status" data-eq-status></p>
    <div data-eq-body aria-busy="false">
      <p class="eq-note" data-eq-intro>美股原股 · 仅按交易日统计，与代币、永续分开。金线为收盘价（右轴 USD），柱为左轴数值。可用指针或左右键逐期查看。</p>
      <div class="eq-feeds"></div>
      <div class="eq-primary-grid" data-eq-primary-grid>
        <div data-eq-primary>
          <div data-eq-cash></div>
          <div data-eq-windows-slot></div>
        </div>
        <div data-eq-market hidden></div>
      </div>
      <div class="eq-grid eq-shorts" hidden></div>
      <div data-eq-extra></div>
    </div>
    <dialog class="eq-drawer" data-eq-drawer aria-labelledby="eq-drawer-title">
      <header class="eq-drawer-head"><h2 id="eq-drawer-title"></h2><button type="button" data-eq-drawer-close>关闭</button></header>
      <div class="eq-drawer-body" tabindex="0"></div>
    </dialog>
  </section>`;
  const find = s => host.querySelector(s);
  const body = find("[data-eq-body]");
  const status = find("[data-eq-status]");
  const refresh = find("[data-eq-refresh]");
  const peers = find("[data-eq-market]");
  const drawer = find("[data-eq-drawer]");
  const form = find("[data-eq-replay]");
  const field = form.querySelector("input");
  field.addEventListener("input", () => field.setCustomValidity(""), {signal});
  form.addEventListener("submit", e => {
    e.preventDefault();
    const value = Date.parse(field.value + "Z");
    if (!Number.isFinite(value) || value > Date.now()) {
      field.setCustomValidity("请输入不晚于当前时间的 UTC 时刻");
      field.reportValidity();
      return;
    }
    reopen({ at: new Date(value).toISOString() });
  }, {signal});
  let data, latestFlowDay, traces, basis = "total", range, pending, comparison;
  let retry, marketRetry, marketMode = "day", selectedFlowDay;
  const drawerTitles = {
    distribution: "成交分布",
    history: "逐日明细 · CoinGlass · 亿美元",
    windows: "窗口明细 · 亿美元",
    sources: "来源与读取时间",
    "market-table": "市场明细 · 亿美元",
    "market-days": "逐日横向对照",
    "relative-windows": "ETF 对照 · 窗口表与口径",
    "relative-days": "逐日配对",
  };
  const stockDetails = new Set(["distribution","history","windows","sources"]);
  const drawerBody = drawer.querySelector(".eq-drawer-body");
  const drawerTitle = drawer.querySelector("#eq-drawer-title");
  let drawerKind = null, savedScroll = 0;
  signal.addEventListener("abort", () => {
    clearTimeout(retry);
    clearTimeout(marketRetry);
    closeDrawer(false);
  }, {once:true});
  let board, benchmark = symbol === "ANT" ? "QQQ" : "SOXX";
  const marketToggle = find("[data-market-toggle]");
  const refreshSessions = cutoff ? null : mountSessions(
    find("[data-eq-sessions]"),find("[data-session-toggle]"),instrument,symbol,signal,waiting
  );
  const drawPair = comparisonCursor(peers,signal);
  function showPair(focus = false) {
    drawPair(board?.comparisons?.find(p => p.benchmark === benchmark),symbol,focus);
  }
  function drawerContent(kind) {
    if (kind === "distribution") {
      const row = data?.flows?.find(f => f.day === selectedFlowDay) || data?.flows?.at(-1);
      return row ? distribution(row) : '<p class="eq-note">暂无可用记录。</p>';
    }
    if (kind === "history") return data ? history(data) : '<p class="eq-note">暂无可用记录。</p>';
    if (kind === "windows") return data ? windowsDetail(data) : '<p class="eq-note">暂无窗口记录。</p>';
    if (kind === "sources") return data ? sourcesDetail(data) : '<p class="eq-note">暂无来源记录。</p>';
    if (kind === "market-table") return board ? marketTable(board) : "暂无同日可比数据。";
    if (kind === "market-days") return board ? marketDaysTable(board) : "暂无同日可比数据。";
    if (kind === "relative-windows") return board ? relativeWindowsDetail(board, symbol, benchmark) : '<p class="eq-note">暂无同日可比数据。</p>';
    if (kind === "relative-days") return board ? relativeDaysDetail(board, symbol, benchmark) : '<p class="eq-note">暂无同日可比数据。</p>';
    return "";
  }
  // Receipts can replace both the table and its launcher. Keep identities
  // (day, source link and detail kind), never detached elements or row numbers.
  function drawerLauncher() {
    return body.querySelector(`[data-eq-open="${drawerKind}"]`);
  }
  function paintDrawer() {
    if (!drawerKind) return;
    if (!drawerLauncher()) {
      closeDrawer();
      return;
    }
    const active = document.activeElement;
    const day = active?.dataset.eqDay;
    const href = active?.getAttribute("href");
    const restore = drawer.open && drawerBody.contains(active);
    const scroll = drawerBody.scrollTop;
    const left = drawerBody.querySelector(".eq-scroll")?.scrollLeft || 0;
    drawerTitle.textContent = drawerTitles[drawerKind];
    drawerBody.innerHTML = drawerContent(drawerKind);
    if (!drawer.open) return;
    if (restore) {
      const match = day ? drawerBody.querySelector(`[data-eq-day="${CSS.escape(day)}"]`)
        : href ? drawerBody.querySelector(`a[href="${CSS.escape(href)}"]`) : null;
      (match || drawerBody).focus({preventScroll:true});
    }
    drawerBody.scrollTop = scroll;
    const grid = drawerBody.querySelector(".eq-scroll");
    if (grid) grid.scrollLeft = left;
  }
  function openDrawer(kind) {
    if (!Object.hasOwn(drawerTitles,kind)) return;
    drawerKind = kind;
    savedScroll = window.scrollY;
    paintDrawer();
    drawer.showModal();
    drawerBody.scrollTop = 0;
    drawer.querySelector("[data-eq-drawer-close]").focus({preventScroll:true});
  }
  function finishDrawer(restore) {
    if (!drawerKind || drawer.open) return;
    const trigger = drawerLauncher();
    drawerKind = null;
    drawerTitle.textContent = "";
    drawerBody.replaceChildren();
    if (!restore || signal.aborted || !host.isConnected) return;
    (trigger || find("[data-eq-close]"))?.focus({preventScroll:true});
    if (trigger && Math.abs(window.scrollY - savedScroll) > 1) {
      window.scrollTo({top:savedScroll,behavior:"instant"});
    }
  }
  function closeDrawer(restore = true) {
    if (drawer.open) drawer.close();
    finishDrawer(restore);
  }
  // Native Escape queues a close event. Ignore a late event after a new open.
  drawer.addEventListener("close", () => finishDrawer(true), {signal});
  drawer.addEventListener("click", e => {
    if (e.target === drawer) closeDrawer();
  }, {signal});
  function refreshPeerDrawer() {
    if (drawer.open && !stockDetails.has(drawerKind)) paintDrawer();
  }
  function retractStock() {
    clearPanel(body);
    data = traces = selectedFlowDay = null;
    if (stockDetails.has(drawerKind)) closeDrawer();
  }
  const disclosures = ["[data-eq-outflows]", "[data-eq-eastmoney]"];
  function readingState(saved) {
    // On refresh, keep the choices for plots still in flight. For visible
    // plots the user's most recent interaction always wins.
    const selected = {...saved?.selected};
    let focus;
    const active = document.activeElement;
    for (const plot of body.querySelectorAll("[data-eq-chart]")) {
      const key = plot.dataset.eqChart;
      selected[key] = traces[key][Number(plot.dataset.index)]?.day;
    }
    const expanded = disclosures.filter(k => find(k)?.open ?? saved?.expanded.includes(k));
    if (body.contains(active)) {
      for (const attr of ["data-eq-chart","data-eq-size","data-eq-range","data-eq-day","data-eq-open"]) {
        if (active.hasAttribute(attr)) focus = `[${attr}="${CSS.escape(active.getAttribute(attr))}"]`;
      }
      for (const k of disclosures) {
        if (active.matches(k+" > summary")) focus = k+" > summary";
      }
    }
    return {selected, expanded, focus};
  }
  function renderStock(next, {selected, expanded, focus}, prior, complete) {
    if (next.version !== "equity-flow-v1" || next.symbol !== symbol || next.instrument_id !== instrument) throw new Error();
    const at = cutoff;
    if (at ? instant(next.as_of) !== instant(at) : next.as_of != null) throw new Error();
    if (at && next.sources.some(s => s.count && (!s.archived ||
        instant(s.fetched_at) > instant(at)))) throw new Error();
    if (at && next.flows.length) {
      const source = statusFor(next,"coinglass");
      if (!source?.archived || source.count !== next.flows.length || source.through !== next.flows.at(-1).day) throw new Error();
    }
    const verified = verifiedStock(next);
    if (!complete && verified.status === "unavailable") return false;
    const through = verified.flows.at(-1)?.day;
    if (through && latestFlowDay && through < latestFlowDay) throw new Error("equity_day_regressed");
    // Within this request, each provider publishes once. Never combine
    // receipts from two different reads or leave a revoked plot on screen.
    if (prior && prior.sources.some(old => {
      const current = statusFor(verified,old.source);
      return !current || old.fetched_at !== current.fetched_at ||
        old.through !== current.through || old.count !== current.count;
    })) throw new Error("equity_source_changed");

    const top = host.getBoundingClientRect().top;
    const reveal = jump && !data && top > window.innerHeight * .48 && top < window.innerHeight
      && document.activeElement?.matches("[data-equity-jump],[data-flow-cutoff]");
    if (through) latestFlowDay = through;
    data = verified;
    if (cutoff) marketToggle.hidden = !data.flows.length;
    if (data.flows.length && (!range || Number(range) >= data.flows.length)) {
      range = data.flows.length > 60 ? "60" : "all";
    }
    traces = series(data,basis,range);
    renderPanel(body,data,traces,basis,range,prior);
    if (!data.flows.some(f => f.day === selectedFlowDay)) selectedFlowDay = through;
    for (const selector of expanded) {
      const details = find(selector);
      if (details) details.open = true;
    }
    for (const plot of body.querySelectorAll("[data-eq-chart]")) {
      const key = plot.dataset.eqChart;
      const index = traces[key].findIndex(f => f.day === selected[key]);
      if (index >= 0) inspect(plot,index);
    }
    if (focus) find(focus)?.focus({preventScroll:true});
    if (reveal) host.scrollIntoView({ block: "start", behavior: "instant" });
    if (!complete) {
      const feeds = find(".eq-feeds");
      feeds.insertAdjacentHTML("beforeend",waiting("正在补充其余数据"));
      feeds.lastElementChild.setAttribute("role","status");
    }
    if (drawer.open && stockDetails.has(drawerKind)) paintDrawer();
    status.textContent = data.status === "unavailable"
      ? (cutoff ? "截至该时点暂无可核验的归档。后续获取的历史记录已排除。" : "暂无可展示的原股资金。") : "";
    return true;
  }

  async function load(force, retrying = false) {
    if (pending || signal.aborted) return;
    clearTimeout(retry);
    const request = new AbortController();
    pending = request;
    // A supplemental read fills gaps while the verified charts remain interactive.
    // Capture their state at completion, including changes made during the request.
    const background = retrying && !!body.querySelector("[data-eq-chart]");
    const previous = background ? null : readingState();
    if (!background) {
      const height = body.offsetHeight;
      if (height) body.style.minHeight = Math.max(0,height - 72) + "px";
      retractStock();
      status.innerHTML = waiting(cutoff ? "正在读取历史资金" : "正在更新原股资金");
    }
    body.setAttribute("aria-busy","true");
    refresh.disabled = true;
    if (force && !peers.hidden) {
      clearTimeout(marketRetry);
      comparison?.abort();
      comparison = null;
      peers.innerHTML = `<p role="status">${waiting("正在更新市场对照")}</p>`;
      peers.setAttribute("aria-busy","true");
    }
    let needsRetry = true, staged = null;
    const apply = (snapshot, complete) => {
      if (request !== pending || signal.aborted) return;
      const current = staged || background ? readingState(previous) : previous;
      if (renderStock(snapshot,current,staged,complete)) staged = data;
    };
    try {
      // Replays use a single archive cutoff. Silent retries leave the
      // current interactive view intact until the replacement is complete.
      const next = cutoff || retrying
        ? await requestJson("/analysis/equity-flows", {
            params:{instrument_id:instrument,as_of:cutoff}, signal:request.signal, timeoutMs:23000 })
        : await readEquityProgress(instrument,force,request.signal,snapshot => apply(snapshot,false));
      if (request !== pending || signal.aborted) return;
      apply(next,true);
      // Only verified sources count. The optional Eastmoney feed alone
      // must not keep a complete US equity view polling.
      needsRetry = CORE_FEEDS.some(key => !statusFor(data,key));
    } catch {
      if (!signal.aborted && !background) {
        retractStock();
        status.textContent = cutoff ? "归档读取失败，请重试。" : "原股资金暂不可用。";
      }
    } finally {
      pending = null;
      if (!signal.aborted) {
        body.style.removeProperty("min-height");
        body.setAttribute("aria-busy","false");
        refresh.disabled = false;
        if (force) refreshSessions?.();
        else if (retrying && staged?.prices.length) refreshSessions?.(true);
        if (force && !peers.hidden && !comparison) void compare();
        // One quiet retry after the reader’s 90-second provider cooldown.
        // No animation while idle, no forced fetch or loop, never in replay.
        if (needsRetry && !cutoff && !retrying) {
          retry = setTimeout(() => void load(false,true), RETRY_DELAY_MS);
        }
      }
    }
  }
  async function compare(retrying = false) {
    clearTimeout(marketRetry);
    if (signal.aborted || peers.hidden) return;
    comparison?.abort();
    const request = new AbortController();
    comparison = request;
    let needsRetry = true;
    const background = retrying && !!peers.querySelector("[data-eq-market-card]");
    peers.setAttribute("aria-busy","true");
    if (!background) {
      peers.innerHTML = `<p data-eq-market-state role="status">${waiting("正在更新市场对照")}</p>`;
    }
    try {
      const result = await requestJson("/analysis/equity-flows/market",{
        params: {instrument_id:instrument,as_of:cutoff},signal:request.signal,timeoutMs:48000});
      if (request !== comparison || request.signal.aborted || signal.aborted) return;
      if (result.instrument_id !== instrument ||
          (cutoff ? instant(result.as_of) !== instant(cutoff) : result.as_of != null)) throw new Error();
      if (cutoff && result.rows.some(r => (r.count || r.source.count) &&
          (!r.source.archived || instant(r.source.fetched_at) > instant(cutoff)))) throw new Error();
      if (board?.day && (!result.day || result.day < board.day)) throw new Error();
      const verified = verifiedMarket(result,symbol);
      if (verified.comparisons?.length && !verified.comparisons.some(c => c.benchmark === benchmark)) {
        benchmark = verified.comparisons[0].benchmark;
      }
      const focused = document.activeElement?.dataset.eqBenchmark;
      const chartFocus = document.activeElement?.matches("[data-eq-comparison-chart]");
      const modeFocus = document.activeElement?.dataset.eqMarketMode;
      const openFocus = document.activeElement?.dataset.eqOpen;
      peers.innerHTML = marketCard(verified,symbol,marketMode) + relativePanel(verified,symbol,benchmark);
      board = verified;
      showPair(chartFocus);
      if (focused === benchmark) find('[data-eq-benchmark][aria-pressed="true"]')?.focus({preventScroll:true});
      if (modeFocus) peers.querySelector(`[data-eq-market-mode="${CSS.escape(modeFocus)}"]`)?.focus({preventScroll:true});
      if (openFocus) peers.querySelector(`[data-eq-open="${CSS.escape(openFocus)}"]`)?.focus({preventScroll:true});
      refreshPeerDrawer();
      // A shorter trading history, e.g. ANT, is valid. Retry missing feeds only.
      needsRetry = !verified.day || verified.rejectedPair || verified.rows.some(row => !row.count);
    } catch {
      if (request === comparison && !request.signal.aborted && !signal.aborted && !background) {
        peers.textContent = "市场对照暂不可用。";
      }
    } finally {
      if (request === comparison && !signal.aborted) {
        peers.setAttribute("aria-busy","false");
        if (needsRetry && !cutoff && !retrying) {
          marketRetry = setTimeout(() => void compare(true), RETRY_DELAY_MS);
        }
      }
    }
  }
  function inspect(plot,index) {
    const k = plot.dataset.eqChart;
    const records = traces[k];
    const i = Math.max(0,Math.min(records.length-1,index));
    if (plot.dataset.index===String(i)) return;
    plot.dataset.index=String(i);
    const marker=plot.querySelector("[data-marker]");
    const x = 70 + (i+.5)*607/records.length;
    marker.setAttribute("x1",x);
    marker.setAttribute("x2",x);
    plot.querySelector(".eq-reading").innerHTML=records[i].text;
    if (k==="flow") {
      selectedFlowDay = records[i].row.day;
      const dist = find("[data-eq-distribution]");
      if (dist) dist.innerHTML = daySummary(records[i].row);
      if (drawer.open && drawerKind === "distribution") paintDrawer();
    }
  }
  function redrawFlow(nextRange,day) {
    const previous = find('[data-eq-chart="flow"]');
    const selected = day ?? traces.flow[Number(previous?.dataset.index)]?.day;
    const rows = flowSlice(data,nextRange);
    if (range !== nextRange) {
      range = nextRange;
      for (const x of host.querySelectorAll("[data-eq-range]")) x.setAttribute("aria-pressed",String(x.dataset.eqRange===range));
      const split = find("[data-eq-split-window]");
      if (split) {
        const expanded = find("[data-eq-outflows]")?.open;
        split.innerHTML = outflowDetail(rows);
        if (expanded && split.firstChild) split.firstChild.open = true;
      }
    }
    traces.flow = flowTrace(rows,basis);
    find("[data-flow-area]").innerHTML = chart(traces.flow,"flow","成交净额",1e8);
    const plot = find('[data-eq-chart="flow"]');
    if (!plot) return;
    const index = rows.findIndex(f => f.day === selected);
    inspect(plot,index < 0 ? rows.length-1 : index);
    return plot;
  }
  host.addEventListener("pointermove",e=>{
    const plot = e.target.closest("[data-eq-chart]");
    if (!plot) return;
    const rect = plot.querySelector("svg").getBoundingClientRect();
    if (rect.width) inspect(plot, Math.floor(((e.clientX-rect.left)*750/rect.width-70)/607*traces[plot.dataset.eqChart].length));
  },{signal});
  host.addEventListener("keydown",e=>{
    const plot = e.target.closest("[data-eq-chart]");
    if (!plot) return;
    const last=traces[plot.dataset.eqChart].length-1;
    const i=Number(plot.dataset.index ?? last);
    const indices={Home:0,End:last,ArrowLeft:i-1,ArrowRight:i+1};
    if (!Object.hasOwn(indices,e.key)) return;
    e.preventDefault();
    inspect(plot,indices[e.key]);
  },{signal});
  host.addEventListener("click",e=>{
    const b=e.target.closest("button");
    if (!b) return;
    if (b.matches("[data-eq-close]")) close();
    else if (b.matches("[data-eq-latest]")) reopen();
    else if (b.matches("[data-eq-drawer-close]")) closeDrawer();
    else if (b===refresh && !cutoff) void load(true);
    else if (b.dataset.eqOpen) openDrawer(b.dataset.eqOpen);
    else if (b.dataset.eqMarketMode && board) {
      marketMode = b.dataset.eqMarketMode === "window" ? "window" : "day";
      const card = peers.querySelector("[data-eq-market-card]");
      if (card) {
        for (const x of card.querySelectorAll("[data-eq-market-mode]")) x.setAttribute("aria-pressed",String(x.dataset.eqMarketMode === marketMode));
        const summary = card.querySelector("[data-eq-market-summary]");
        if (summary) summary.textContent = marketSummary(board, marketMode);
        const bars = card.querySelector("[data-eq-market-bars]");
        if (bars) bars.innerHTML = marketBarRows(board, symbol, marketMode);
      }
      refreshPeerDrawer();
    } else if (b.dataset.eqBenchmark && board) {
      benchmark = b.dataset.eqBenchmark;
      for (const x of host.querySelectorAll("[data-eq-benchmark]")) x.setAttribute("aria-pressed",String(x===b));
      find("[data-eq-relative]").innerHTML = relative(board,symbol,benchmark);
      showPair();
      refreshPeerDrawer();
    } else if (b === marketToggle && !b.hidden) {
      peers.hidden = !peers.hidden;
      b.setAttribute("aria-expanded",String(!peers.hidden));
      if (peers.hidden) {
        clearTimeout(marketRetry);
        comparison?.abort();
        comparison = null;
        peers.replaceChildren();
        board = null;
        showPair();
        peers.setAttribute("aria-busy","false");
        if (drawer.open && !stockDetails.has(drawerKind)) closeDrawer(false);
      } else void compare();
    } else if (data && b.dataset.eqDay) {
      const index = traces.flow.findIndex(f => f.day === b.dataset.eqDay);
      if (drawer.open) closeDrawer(false);
      const plot = index < 0 ? redrawFlow("all",b.dataset.eqDay) : find('[data-eq-chart="flow"]');
      if (plot) {
        if (index >= 0) inspect(plot,index);
        plot.focus({preventScroll:true});
        plot.scrollIntoView({block:"center",behavior:"instant"});
      }
    } else if (data && b.dataset.eqRange) {
      redrawFlow(b.dataset.eqRange);
    } else if (data && b.dataset.eqSize) {
      basis=b.dataset.eqSize;
      for (const x of host.querySelectorAll("[data-eq-size]")) x.setAttribute("aria-pressed",String(x===b));
      redrawFlow(range);
    }
  },{signal});
  void load(false);
  return () => { lifecycle.abort(); pending?.abort(); comparison?.abort(); };
}
