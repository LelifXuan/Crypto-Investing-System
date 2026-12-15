// Independent OKX perpetual observation. No chart data or signals are merged
// into the parent instrument (which can be a spot token or a different venue).
import { readOrderProgress } from "./equityProgress.js";
import { requestJson } from "../core/api.js";
import { escapeHtml as esc } from "../core/dom.js";

const PERIODS = { "1h": "1 小时", "4h": "4 小时", "1d": "日线", "1w": "周线" };
const BASIS = { reported: "主动成交", estimated: "小周期估算", cvd: "CVD 结构" };
const SIGNAL = {
  price_up_flow_down: "价涨 · 差额为负", price_down_flow_up: "价跌 · 差额为正",
  aligned: "价格与差额同向", neutral: "价格持平或差额为零", unknown: "证据不足",
};
const QUALITY = {
  matched: "成交额已核对", partial: "成交额差异小于主动差额",
  uncertain: "成交额差异可能改变方向，暂不判定", missing: "缺少主动成交数据",
};
const active = new WeakMap();
const finite = v => v != null && String(v).trim() !== "" && Number.isFinite(Number(v));
// Some cached UTC publications omit the offset. Never shift them by the browser timezone.
const epoch = t => t ? Date.parse(/Z$|[+-]\d\d:\d\d$/.test(t) ? t : `${t}Z`) : NaN;
const time = t => Number.isFinite(epoch(t)) ? new Date(epoch(t)).toISOString().slice(0, 16).replace("T", " ") : "—";
const format = (v, digits = 2, signed = false) => {
  if (!finite(v)) return "—";
  const n = Number(v);
  if (n && Math.abs(n) < 10 ** -digits) return (n > 0 && signed ? "+" : "") + n.toPrecision(3);
  return n.toLocaleString("en-US", { maximumFractionDigits: digits, signDisplay: signed ? "exceptZero" : "auto" });
};
const pct = (v, signed = false) => {
  if (!finite(v)) return "—";
  const n = Number(v);
  if (n && Math.abs(n) < .005) return format(n * 100, 2, signed) + " bp";
  return format(v, 2, signed) + "%";
};
const price = v => format(v, 6);
const delta = v => format(v, 2, true);
const signedCell = v => `<span class="${finite(v) && v > 0 ? "of-up" : finite(v) && v < 0 ? "of-down" : ""}">${delta(v)}</span>`;
const band = (a, b) => finite(a) && finite(b) ? `${price(a)} – ${price(b)}` : "未收窄";
const groups = (map, key, selected) => Object.entries(map).map(([id, label]) =>
  `<button class="secondary" type="button" data-flow-${key}="${id}" aria-pressed="${selected === id}">${label}</button>`).join("");

// The API retains raw mismatches for auditing. Do not give an indeterminate
// sign a directional color, a place on the scale or an absorption label.
function displayBar(bar) {
  if (bar.quality === "matched" || bar.quality === "partial") return bar;
  return {...bar, buy:null, sell:null, reported:null, normalized_pct:null, cvd:null,
    segment:null, reported_signal:"unknown", absorption:null};
}

// Index by confirmation close, never by the earlier CVD pivot. Two different
// types of pivot can be confirmed on one candle, so keep both descriptions.
function confirmations(bars, divergences, basis) {
  if (basis === "cvd") {
    const known = new Map();
    for (const d of divergences) {
      const t = epoch(d.known_at);
      if (!Number.isFinite(t)) continue;
      if (!known.has(t)) known.set(t, []);
      known.get(t).push(d.kind);
    }
    return bars.map(b => known.get(epoch(b.close_at))?.join("、") || "");
  }
  return bars.map(b => {
    const signal = b[basis + "_signal"];
    return signal === "price_up_flow_down" || signal === "price_down_flow_up" ? SIGNAL[signal] : "";
  });
}

function markers(events) {
  return events.map((label,i) => label ?
    `<i data-flow-mark="${i}" style="left:${100 * (i+.5) / events.length}%"></i>` : "").join("");
}

function eventLabel(events, basis, index, primary) {
  if (primary && basis === "estimated") return "正在核对小周期估算";
  return BASIS[basis] + " · " + (events[index] || "本根无确认记录");
}

function chartLane(bars, keys, label) {
  const values = bars.flatMap(bar => keys.map(key => bar[key])).filter(finite).map(Number);
  if (!values.length) return `<div class="of-empty">${label} · 当前窗口数据不足</div>`;
  const isDelta = keys[0] === "reported";
  if (isDelta) values.push(0);
  const lo = Math.min(...values), hi = Math.max(...values);
  const y = value => hi === lo ? 50 : 92 - (Number(value) - lo) / (hi - lo) * 84;
  const step = 1000 / bars.length;
  const x = i => step * (i + 0.5);
  let shapes = "";
  // Bars use their true zero baseline. Missing observations never become zero.
  if (isDelta) {
    shapes += `<line x1="0" y1="${y(0)}" x2="1000" y2="${y(0)}" stroke="var(--border-strong)"/>`;
    bars.forEach(({ reported }, i) => {
      if (!finite(reported)) return;
      if (Number(reported) === 0) {
        shapes += `<line data-flow-zero x1="${x(i)-step*.32}" x2="${x(i)+step*.32}" y1="${y(0)}" y2="${y(0)}" stroke="var(--text-secondary)" stroke-width="3"/>`;
        return;
      }
      shapes += `<rect x="${x(i) - step * .32}" y="${Math.min(y(0), y(reported))}" width="${step * .64}" height="${Math.abs(y(0) - y(reported))}" fill="var(--${reported >= 0 ? "bullish" : "bearish"})"/>`;
    });
  }
  const key = keys.at(-1);
  const line = bars.map((bar, i) => {
    if (!finite(bar[key])) return "";
    const prev = bars[i - 1];
    const join = finite(prev?.[key]) && (key !== "cvd" || (bar.segment != null && bar.segment === prev.segment));
    // Round caps make isolated points visible even on a one-observation segment.
    return `${join ? "L" : "M"}${x(i)} ${y(bar[key])}h0`;
  }).join(" ");
  shapes += `<path d="${line}" fill="none" stroke="var(--${key === "cvd" ? "info" : "accent"})" stroke-width="2" stroke-linecap="round" vector-effect="non-scaling-stroke"/>`;
  return `<div class="of-lane"><div><span>${format(hi)}</span><b>${label}</b><span>${format(lo)}</span></div>
    <svg viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true">${shapes}</svg></div>`;
}

function chartReading(bar, primary) {
  return `<b>${time(bar.close_at)} UTC 收盘</b>
    <span>开 ${price(bar.open)} · 收 ${price(bar.close)}（${pct(bar.change_pct, true)}）</span>
    <span>主动 Δ ${signedCell(bar.reported)}</span><span>估算 Δ ${primary ? "核对中" : signedCell(bar.estimated)}</span>
    <span>CVD ${delta(bar.cvd)}</span><span>主动差占比 ${pct(bar.normalized_pct, true)}</span>
    <span>${QUALITY[bar.quality] || QUALITY.missing}</span>`;
}

function chart(bars, events, basis, primary) {
  const last = bars.length - 1;
  const dates = [bars[0], bars.at(-1)].map(bar => `<span>${time(bar.close_at)}</span>`).join("");
  return `<div class="of-row of-start of-caption" data-flow-reading>${chartReading(bars.at(-1),primary)}</div>
    <div class="of-row of-nav">
      <div class="of-buttons" role="group" aria-label="图表标记口径">${groups(BASIS,"basis",basis)}</div>
      <b data-flow-confirmation>${esc(eventLabel(events,basis,last,primary))}</b>
      <div class="of-buttons" role="group" aria-label="按确认时间定位背离">
        <button type="button" data-flow-prev ${events.slice(0,last).some(Boolean) ? "" : "disabled"}>上次背离</button>
        <button type="button" data-flow-next disabled>下次背离</button>
      </div>
    </div>
    <div data-flow-chart tabindex="0" role="group" aria-label="依次显示收盘价、主动差额柱与估算差额线、分段 CVD。左右键逐根读取，Home 和 End 定位首尾。">
      ${chartLane(bars, ["close"], "收盘价")}
      <div data-flow-delta>${chartLane(bars, ["reported", "estimated"], "Delta")}</div>
      ${chartLane(bars, ["cvd"], "CVD")}
      <div class="of-marks" data-flow-marks aria-hidden="true">${markers(events)}</div>
      <div class="of-track"><i data-flow-cursor style="left:${100 - 50 / bars.length}%"></i></div>
    </div>
    <div class="of-row of-dates">${dates}</div>
    <p class="of-note">短竖线标记背离确认时间。柱为主动买额减卖额，短横线为零，缺值留空。紫线为估算，蓝线为分段 CVD。左右键逐根查看。</p>`;
}

export function orderFlowStats(stats, basis, primary = false) {
  if (primary && basis === "estimated") return '<p class="of-note">正在核对小周期成交额与价格。</p>';
  const part = stats.find(item => item.basis === basis);
  if (!part) return '<p>尚无该口径的统计。</p>';
  const cvd = basis === "cvd";
  const detail = cvd
    ? "第二个摆动点再收两根后起算，顶背离观察向下，底背离观察向上。"
    : "开收方向与差额相反时记录，按差额方向核对后续收盘。";
  const rows = part.horizons.map(h => `<tr><td>${esc(h.bars)} 根</td><td>${esc(h.aligned)} / ${esc(h.samples)}</td>
      <td>${esc(h.opposed)} / ${esc(h.flat)}</td><td>${pct(h.mean_pct, true)}</td>
      <td>${pct(h.mfe_pct)} / ${pct(h.mae_pct)}</td><td>${format(h.payoff)}</td></tr>`).join("");
  return `<p>${esc(part.eligible)} ${cvd ? "对摆动点" : "根可比 K 线"}，${esc(part.events)} 次背离。${detail}</p>
    <div class="of-scroll"><table><thead><tr><th>期限</th><th>同向 / 样本</th><th>反向 / 持平</th>
    <th>平均变化</th><th>有利 / 不利波动</th><th>均幅比</th></tr></thead><tbody>${rows}</tbody></table></div>
    <p class="of-note">只统计已到期样本。平均变化按观察方向计算，波动为各样本最大有利和不利幅度的均值。均幅比为同向样本平均幅度除以反向样本平均幅度。样本可能重叠，未计交易成本。</p>`;
}

function evidence(title, rows, empty, render) {
  const extra = rows.length > 2 ? `<details><summary>其余 ${rows.length - 2} 条</summary>${rows.slice(2).map(render).join("")}</details>` : "";
  return `<section><h4>${title}</h4>${rows.length ? rows.slice(0, 2).map(render).join("") + extra : `<p class="of-note">${empty}</p>`}</section>`;
}

function recent(bars) {
  const rows = [...bars].reverse().map(b => `<tr><td>${time(b.close_at)}</td><td>${price(b.open)}</td><td>${price(b.close)}</td>
      <td>${pct(b.change_pct, true)}</td><td>${format(b.quote_volume)}</td><td>${format(b.buy)}</td><td>${format(b.sell)}</td>
      <td>${signedCell(b.reported)}</td><td>${signedCell(b.estimated)}</td><td>${delta(b.cvd)}</td>
      <td>${pct(b.normalized_pct, true)}</td><td>${SIGNAL[b.reported_signal] || SIGNAL.unknown}</td>
      <td>${SIGNAL[b.estimated_signal] || SIGNAL.unknown}</td><td>${QUALITY[b.quality] || QUALITY.missing}</td>
      <td>${esc(b.absorption || "—")}</td><td>${esc(b.context || "—")}</td></tr>`).join("");
  return `<details class="of-history"><summary>逐根核对价格与成交额 · ${bars.length} 根</summary>
    <div class="of-scroll"><table><thead><tr><th>收盘 UTC</th><th>开盘价</th><th>收盘价</th><th>开收变化</th>
    <th>成交额</th><th>主动买额</th><th>主动卖额</th><th>主动 Δ</th><th>估算 Δ</th><th>CVD</th><th>主动差占比</th>
    <th>主动成交</th><th>小周期估算</th><th>成交额核对</th><th>潜在吸收</th><th>价格位置</th></tr></thead><tbody>${rows}</tbody></table></div></details>`;
}

const PHASE = { early: "历史前段", holdout: "历史留出", forward: "前瞻跟踪" };
const GROUP = { kind: "背离类型", regime: "市场阶段", location: "价格位置", pattern: "当时形态",
  strength: "差额强度", shape: "K 线形态", quality: "成交额核对" };

function eventRows(events, steps) {
  return [...events].reverse().map(e => {
    const outcome = e.break_side === "incomplete" ? "观察期不足" : e.break_side === "none" ? "未突破"
      : `第 ${esc(e.break_after)} 根${e.break_side === "up" ? "上破" : "下破"}`;
    return `<tr><td><button type="button" class="secondary" data-flow-index="${esc(e.index)}">${time(e.known_at)}</button></td>
      <td>${esc(e.kind)} · ${e.direction === "up" ? "向上" : "向下"}</td>
      <td>${esc(e.regime)}</td><td>${esc(e.location)}</td><td>${esc(e.pattern)}</td>
      <td>${pct(e.strength_pct)}</td><td>${esc(e.shape)}</td><td>${esc(e.quality)}</td>
      ${steps.map(n => `<td>${pct(e.moves[n], true)}</td>`).join("")}<td>${outcome}</td></tr>`;
  }).join("");
}

function comparison(events, group, steps) {
  const buckets = new Map();
  for (const event of events) {
    const label = event[group];
    if (!buckets.has(label)) buckets.set(label, []);
    buckets.get(label).push(event);
  }
  return [...buckets].map(([key, subset]) => {
    const cells = steps.map(n => {
      const mature = subset.filter(e => finite(e.moves[n]));
      return mature.length ? `<td>${mature.filter(e => Number(e.moves[n]) > 0).length} / ${mature.length}</td>` : "<td>—</td>";
    });
    return `<tr><td>${esc(key)}</td><td>${subset.length}</td>${cells.join("")}</tr>`;
  }).join("");
}

function studyPanel(review, basis, phase, group) {
  const part = review?.cohorts?.find(c => c.phase === phase && c.basis === basis);
  if (!part) return '<p class="of-note">本次快照暂无分组复盘，可刷新订单流后重试。</p>';
  const { events, horizons } = part;
  const steps = horizons.map(h => h.bars);
  const headers = steps.map(n => `<th>${esc(n)} 根</th>`).join("");
  const dates = part.bars ? `${time(part.start_at)} 至 ${time(part.end_at)} UTC 收盘 · ${esc(part.bars)} 根` : "暂无已收盘 K 线";
  const intro = `<div class="of-row"><h4>按条件复盘 · ${BASIS[basis]}</h4>
    <div class="of-buttons" role="group" aria-label="复盘时段">${groups(PHASE,"phase",phase)}</div></div>
    <p>${dates} · ${events.length} 次背离</p>
    <p class="of-note">按本窗口内 ${time(review.forward_at)} UTC 前的 K 线先后划分，前 70% 为历史前段，其余留出对照。此后开盘的纳入前瞻跟踪。滚动窗口会变化，历史留出仅供回顾。</p>`;
  if (!events.length) return intro + '<p class="of-note">该时段暂无可比较事件。</p>';
  return intro + `<div class="of-buttons" role="group" aria-label="分组条件">${groups(GROUP,"group",group)}</div>
    <div class="of-grid"><section><h4>同向次数 / 已到期样本</h4>
    <div class="of-scroll"><table><thead><tr><th>${GROUP[group]}</th><th>事件数</th>${headers}</tr></thead>
    <tbody data-flow-buckets>${comparison(events,group,steps)}</tbody></table></div></section>
    <section><h4>本时段合计</h4><div class="of-scroll"><table><thead><tr>
    <th>期限</th><th>同向 / 样本</th><th>跨段 / 未到期</th><th>平均变化</th><th>有利 / 不利波动</th><th>均幅比</th></tr></thead>
    <tbody>${horizons.map(h => `<tr><td>${esc(h.bars)} 根</td><td>${h.samples ? esc(h.aligned)+" / "+esc(h.samples) : "—"}</td>
    <td>${esc(h.excluded_boundary)} / ${esc(h.pending)}</td><td>${pct(h.mean_pct,true)}</td>
    <td>${pct(h.mfe_pct)} / ${pct(h.mae_pct)}</td><td>${format(h.payoff)}</td></tr>`).join("")}</tbody></table></div></section></div>
    <p class="of-note">只比较同一时段内到期的事件，正值表示顺观察方向。样本可能重叠。市场阶段按此前 10 次收盘变化判断，净变化绝对值占路径至少 40% 时区分涨跌。形态按确认时的外带记录。实体或影线占振幅至少一半记为长。</p>
    <p class="of-note">${basis === "cvd" ? "强度按两摆动点间累计差额绝对值占主动成交总额计算。成交额差异可能累积，确认点比第二个摆动点晚两根。" : basis === "reported" ? "强度为主动差额绝对值占主动买卖总额的比重。" : "强度为小周期估算差额绝对值占成交额的比重。"}</p>
    <details class="of-events"><summary>逐次核对 · ${events.length} 次</summary>
    <p class="of-note">点击确认时间定位图表。末列记录随后 10 根内首次收盘突破确认 K 线高低点的结果，不参与分组。</p>
    <div class="of-scroll"><table><thead><tr><th>确认时间 UTC</th><th>事件与观察方向</th><th>阶段</th><th>位置</th>
    <th>当时形态</th><th>强度</th><th>实体与影线</th><th>核对</th>${headers}<th>后续突破</th></tr></thead>
    <tbody>${eventRows(events,steps)}</tbody></table></div></details>`;
}

export function orderFlowContent(data, basis = "reported", phase = "holdout", group = "kind") {
  return renderContent(chartData(data, basis), basis, phase, group);
}

function chartData(data, basis) {
  const bars = data.bars.map(displayBar);
  return {...data, bars, events:confirmations(bars, data.divergences, basis)};
}

function weekPreview(data, pending) {
  if (pending) return '<p class="of-note" role="status">正在核对本周已收盘的小时线</p>';
  const preview = data.preview?.quality === "matched" ? data.preview : null;
  const opposite = preview && finite(preview.reported) && finite(preview.estimated) &&
    Math.sign(Number(preview.reported)) * Math.sign(Number(preview.estimated)) < 0;
  return preview ? `<div class="of-row of-start of-context" data-flow-preview>
      <b>本周进行中 · 截至 ${time(preview.close_at)} UTC 完整小时，未计入统计</b>
      <span>价格 ${price(preview.close)}（${pct(preview.change_pct, true)}）</span>
      <span>主动 Δ ${signedCell(preview.reported)}</span><span>估算 Δ ${signedCell(preview.estimated)}</span>
      <span>主动差占比 ${pct(preview.normalized_pct, true)}</span>
      ${opposite ? "<b>两种差额方向相反</b>" : ""}
    </div>` : '<p class="of-note" data-flow-preview-missing>本周预览暂缺。只有周初至今已收盘的小时线连续，且每小时主动买卖总额与成交额核对一致，才显示预览。下方仅统计已收盘周线。</p>';
}

function facts({ bars, lower_timeframe, primaryOnly }) {
  const b = bars.at(-1);
  const items = [
    ["主动成交", SIGNAL[b.reported_signal] || SIGNAL.unknown, QUALITY[b.quality] || QUALITY.missing],
    [`${esc(lower_timeframe)} 方向估算`, primaryOnly ? "核对中" : SIGNAL[b.estimated_signal] || SIGNAL.unknown, "按子周期涨跌归类成交额"],
    ["主动买额 / 卖额", `${format(b.buy)} / ${format(b.sell)}`, "单位为 USDT"],
    ["价格推进效率", pct(b.efficiency), "每百万 USDT 成交额的开收变化绝对值"],
    ["收盘在振幅中的位置", pct(b.position_pct), "最低价为 0%，最高价为 100%"],
  ];
  return items.map(([k,v,n]) => `<div><span>${k}</span><strong>${v}</strong><span>${n}</span></div>`).join("");
}

function patternPanel({ primaryOnly, patterns }) {
  if (primaryOnly) return '<p class="of-note">正在核对形态与颈线</p>';
  return evidence("永续合约形态", patterns, "暂无可用的 M 顶或 W 底。", p =>
      `<p><b>${esc(p.name)}</b> · ${esc(p.stage)}<br>
       两端 ${price(p.first)} 与 ${price(p.second)} · 固定颈线带 ${band(p.neck_low,p.neck_high)}<br>
       ${p.inner_low != null && p.inner_high != null ? `内带 ${band(p.inner_low,p.inner_high)} · ` : ""}${esc(p.note)}</p>`);
}

// A single close can confirm both a high and a low pivot. Match the
// published review by time AND type. Never rank by subsequent outcomes.
function cvdRows({ bars, divergences, review }, order = "recent") {
  const closes = new Map(bars.map((b, i) => [epoch(b.close_at), i]));
  const key = d => `${epoch(d.known_at)}:${d.kind}`;
  const features = new Map();
  for (const cohort of review?.cohorts || []) {
    if (cohort.basis !== "cvd") continue;
    for (const event of cohort.events) features.set(key(event), event);
  }
  return divergences.map(d => {
    const event = features.get(key(d));
    const strength = event?.strength_pct;
    return { ...d, index: closes.get(epoch(d.known_at)), quality: event?.quality,
      strength: finite(strength) ? Number(strength) : null };
  }).sort((a, b) => {
    // Missing strength follows even a measured zero. Break ties by recency.
    if (order === "strength" && a.strength !== b.strength) return (b.strength ?? -1) - (a.strength ?? -1);
    return epoch(b.known_at) - epoch(a.known_at);
  });
}

const canSort = rows => rows.length > 1 && rows.some(d => d.strength != null);

function cvdList(rows, primaryOnly = false) {
  if (!rows.length) return '<p class="of-note">当前窗口内未见可确认的同段背离。</p>';
  return rows.map(d => `<article class="of-record">
    <div class="of-row"><h4>${esc(d.kind)}</h4><span>${time(d.known_at)} UTC 确认</span></div>
    <div class="of-row of-start"><b>差额强度 ${pct(d.strength)}</b>
      <span>${esc(d.quality || (primaryOnly ? "正在核对成交额" : "暂无核对结果"))}</span><span>颈线 ${price(d.neckline)}</span></div>
    <div class="of-scroll"><table><thead><tr><th>摆动点开盘 UTC</th><th>价格</th><th>CVD</th></tr></thead>
      <tbody>${["first","second"].map(p => `<tr><td>${time(d[p+"_at"])}</td>
      <td>${price(d[p+"_price"])}</td><td>${delta(d[p+"_cvd"])}</td></tr>`).join("")}</tbody></table></div>
    ${d.index == null ? "" : `<button type="button" data-flow-cvd-index="${d.index}">定位确认 K 线</button>`}
  </article>`).join("");
}

const PANELS = { cvd: "CVD 结构背离", review: "条件复盘", detail: "行情明细" };
function drawer(data, rows, basis, phase, group) {
  const { bars, symbol, stats, primaryOnly, review } = data;
  const b = bars.at(-1);
  const references = [b.absorption, b.context].filter(Boolean).map(esc).join(" · ");
  const waiting = '<p class="of-note" role="status">正在补充小周期估算与条件复盘</p>';
  return `<dialog class="of-drawer" data-flow-drawer aria-label="订单流研究详情">
    <header>
      <div class="of-row"><h3>${esc(symbol)} · ${PERIODS[data.timeframe]} · 订单流</h3>
        <button type="button" data-flow-close aria-label="关闭详情" autofocus>
          <svg width="18" height="18" viewBox="0 0 20 20" fill="none" aria-hidden="true">
          <path d="M4 4L16 16M4 16L16 4" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg>
        </button></div>
      <div class="of-buttons" role="group" aria-label="研究内容">${groups(PANELS,"panel","cvd")}</div>
    </header>
    <div class="of-scroll-body">
      <section data-flow-pane="cvd">
        <div class="of-row"><h4>已确认 · ${rows.length} 条</h4>
          <div class="of-buttons" role="group" aria-label="背离排序" data-flow-sort ${!canSort(rows) ? "hidden" : ""}>
            ${groups({recent:"最新确认",strength:"差额强度"},"order","recent")}
          </div></div>
        ${rows.length ? `<p class="of-note">第二个摆动点再收两根 K 线后确认。差额强度为两点间 CVD 变化的绝对值占同期主动成交总额的比例，不代表胜率。</p>` : ""}
        <div data-flow-list>${cvdList(rows, primaryOnly)}</div>
      </section>
      <section data-flow-pane="review" hidden>
        <div class="of-row"><h4>背离后的走势</h4><div class="of-buttons" role="group" aria-label="复盘口径">${groups(BASIS,"review-basis",basis)}</div></div>
        <div data-flow-stats>${orderFlowStats(stats, basis, primaryOnly)}</div>
        <div data-flow-details>${primaryOnly ? waiting : `<section class="of-study" data-flow-study>${studyPanel(review,basis,phase,group)}</section>`}</div>
      </section>
      <section data-flow-pane="detail" hidden>
        <h4>最近已收盘${PERIODS[data.timeframe]} · ${time(b.close_at)} UTC</h4>
        <div class="of-facts">${facts(data)}</div>
        ${references ? `<p class="of-context">${references}</p>` : ""}
        <div data-flow-pattern>${patternPanel(data)}</div>
        <div data-flow-history>${primaryOnly ? waiting : recent(bars)}</div>
      </section>
    </div>
  </dialog>`;
}

function renderContent(data, basis, phase, group, pending = false) {
  const { bars, symbol, primaryOnly } = data;
  const b = bars.at(-1);
  const rows = cvdRows(data);
  const latest = rows[0];
  const latestKinds = rows.filter(d => epoch(d.known_at) === epoch(latest?.known_at)).map(d => esc(d.kind));
  return `<div class="of-row"><h3>OKX 永续 · ${esc(symbol)} · ${PERIODS[data.timeframe]}</h3>
    <span>独立于主图 · 价格和成交额均以 USDT 计</span></div>
    ${data.timeframe === "1w" ? `<div data-flow-week>${weekPreview(data, pending)}</div>` : ""}
    <div class="of-row of-summary">
      <div><span>最近已收盘${PERIODS[data.timeframe]} · ${time(b.close_at)} UTC</span>
        <h4>${SIGNAL[b.reported_signal] || SIGNAL.unknown} · 主动 Δ ${signedCell(b.reported)}</h4></div>
      <div><span>CVD 结构背离 · ${rows.length} 条${latest ? " · 最近确认" : ""}</span>
        <h4>${latest ? `${latestKinds.join("、")} · ${time(latest.known_at)} UTC` : "暂无确认记录"}</h4></div>
      <div class="of-buttons">${Object.entries(PANELS).map(([id,label]) =>
        `<button type="button" data-flow-open="${id}" aria-haspopup="dialog">${id === "cvd" ? "背离详情" : label}</button>`).join("")}</div>
    </div>
    ${chart(bars, data.events, basis, primaryOnly)}
    ${drawer(data,rows,basis,phase,group)}`;
}

function attachStyles() {
  if (document.querySelector("link[data-order-flow]")) return;
  const css = document.createElement("link");
  css.rel = "stylesheet";
  css.href = new URL("./orderFlow.css", import.meta.url).href;
  css.dataset.orderFlow = "";
  document.head.append(css);
}

export function mountOrderFlow(host, { instrumentId, timeframe }) {
  if (!host) return () => {};
  attachStyles();
  active.get(host)?.();
  const lifecycle = new AbortController();
  let request;
  let retryTimer;
  let basis = "reported";
  let phase = "holdout";
  let group = "kind";
  let data = null;
  let index = 0;
  let period = timeframe;
  const visible = host.dataset.flowExpanded === "true";
  host.innerHTML = `<section class="order-flow">
    <div class="of-row of-head"><div class="of-row of-start"><h3>订单流研究</h3>
      <span class="of-intro">独立查看 OKX 永续合约的价格、主动成交与 CVD 背离</span></div>
      <div class="of-buttons of-controls" role="group" aria-label="订单流周期">${groups(PERIODS, "period", period)}</div>
      <div class="of-buttons">
        <button type="button" class="secondary" data-flow-reload>刷新订单流</button>
        <button type="button" data-flow-toggle aria-expanded="${visible}">${visible ? "收起" : "展开"}订单流</button>
      </div>
    </div>
    <div data-flow-body ${visible ? "" : "hidden"}>
    <div role="status" data-flow-state="idle"></div><div data-flow-results></div></div></section>`;
  const find = selector => host.querySelector(selector);
  const toggle = find("[data-flow-toggle]");
  const body = find("[data-flow-body]");
  const reload = find("[data-flow-reload]");
  const note = find("[data-flow-state]");
  const results = find("[data-flow-results]");
  function state(name, text) {
    note.dataset.flowState = name;
    note.textContent = text || "";
    results.setAttribute("aria-busy", String(name === "loading"));
    reload.disabled = name === "loading" || !Object.hasOwn(PERIODS, period);
  }
  function closeDrawer() {
    const dialog = find("[data-flow-drawer]");
    if (dialog?.open) dialog.close();
  }
  function selectPane(id) {
    const dialog = find("[data-flow-drawer]");
    dialog.querySelectorAll("[data-flow-panel]").forEach(b =>
      b.setAttribute("aria-pressed", String(b.dataset.flowPanel === id)));
    dialog.querySelectorAll("[data-flow-pane]").forEach(p => p.hidden = p.dataset.flowPane !== id);
    dialog.querySelector(".of-scroll-body").scrollTop = 0;
    if (!dialog.open) dialog.showModal();
  }
  function updateList(view, order) {
    const list = find("[data-flow-list]");
    const focused = list.contains(document.activeElement) && document.activeElement.dataset.flowCvdIndex;
    const rows = cvdRows(view, order);
    find("[data-flow-sort]").hidden = !canSort(rows);
    list.innerHTML = cvdList(rows);
    if (focused) list.querySelector(`[data-flow-cvd-index="${focused}"]`)?.focus({preventScroll:true});
    host.querySelectorAll("[data-flow-order]").forEach(b =>
      b.setAttribute("aria-pressed", String(b.dataset.flowOrder === order)));
  }
  function cancel() {
    closeDrawer();
    window.clearTimeout(retryTimer);
    request?.abort();
    request = null;
  }
  function unavailable(message, status = "unavailable") {
    state(status, message || "暂无可用的主动成交数据。");
  }
  async function read(force = false, retry = false) {
    cancel();
    const historyOpen = find(".of-history")?.open;
    const eventsOpen = find(".of-events")?.open;
    const opening = !data && !retry;
    results.replaceChildren();
    data = null;
    if (!Object.hasOwn(PERIODS, period)) {
      state("unsupported", "主图周期暂不支持订单流，请单独选择上方周期。");
      return;
    }
    state("loading", "正在更新订单流");
    const current = new AbortController();
    request = current;
    const matches = next => next.instrument_id === instrumentId && next.timeframe === period &&
      next.version === "okx-order-flow-v1";
    function show(next, pending) {
      // Only follow an explicit open when the reader is still waiting at the
      // bottom. A late response must never pull them away from another chart.
      const top = host.getBoundingClientRect?.().top;
      const reveal = opening && top != null && top > window.innerHeight * .48 &&
        top < window.innerHeight && host.contains(document.activeElement);
      const view = chartData(next, basis);
      closeDrawer();
      results.innerHTML = renderContent(view, basis, phase, group, pending);
      if (eventsOpen && find(".of-events")) find(".of-events").open = true;
      if (historyOpen && find(".of-history")) find(".of-history").open = true;
      if (reveal) host.scrollIntoView({ block: "start" });
      data = view;
      index = data.bars.length - 1;
      state(view.primaryOnly ? "primary" : pending ? "preview" : "ready", next.message);
    }
    function partial(next, primaryOnly) {
      if (request !== current || data || !matches(next) || next.status !== "ready" ||
          !next.bars?.length || next.preview || !next.generated_at) return;
      if (!primaryOnly && period !== "1w") return;
      show({...next,primaryOnly}, true);
    }
    function completeChart(next) {
      const view = chartData(next, basis);
      // Upgrade only the sections that depend on the supplement. Keep the
      // selected candle, focused control, price and CVD SVG nodes in place.
      if (period === "1w") find("[data-flow-week]").innerHTML = weekPreview(next, false);
      find(".of-facts").innerHTML = facts(view);
      find("[data-flow-delta]").innerHTML = chartLane(view.bars, ["reported", "estimated"], "Delta");
      find("[data-flow-marks]").innerHTML = markers(view.events);
      find("[data-flow-stats]").innerHTML = orderFlowStats(view.stats,basis);
      find("[data-flow-pattern]").innerHTML = patternPanel(view);
      find("[data-flow-details]").innerHTML = `<section class="of-study" data-flow-study>${studyPanel(view.review,basis,phase,group)}</section>`;
      find("[data-flow-history]").innerHTML = recent(view.bars);
      updateList(view, find('[data-flow-order][aria-pressed="true"]').dataset.flowOrder);
      if (eventsOpen && find(".of-events")) find(".of-events").open = true;
      if (historyOpen && find(".of-history")) find(".of-history").open = true;
      data = view;
      inspect(index);
      state("ready", next.message);
    }
    function reject(message, status) {
      closeDrawer();
      results.replaceChildren();
      data = null;
      unavailable(message, status);
    }
    try {
      const next = !force
        ? await readOrderProgress(instrumentId, period, current.signal, partial)
        : await requestJson("/analysis/order-flow", {
          params: { instrument_id: instrumentId, timeframe: period, force: force || undefined },
          signal: current.signal, timeoutMs: 75000,
        });
      if (request !== current) return;
      if (!matches(next)) {
        reject("返回的标的、周期或口径与请求不一致。");
      } else if (next.status === "stale") {
        reject("暂时没有可展示的订单流。");
      } else if (next.status !== "ready" || !next.bars?.length) {
        reject(next.message, next.status === "unsupported" ? "unsupported" : "unavailable");
      } else if (data?.primaryOnly) {
        const same = data.symbol === next.symbol && next.bars.length === data.bars.length &&
          next.bars.every((bar,i) => {
            const visible = displayBar(bar);
            return ["open_at","close_at","open","high","low","close","reported","cvd","quality","segment"]
              .every(k => data.bars[i][k] === visible[k]);
          });
        if (same) completeChart(next);
        else show(next, false);
      } else if (data && data.generated_at === next.generated_at && data.symbol === next.symbol &&
          data.bars.at(-1).close_at === next.bars.at(-1).close_at) {
        // Only the preview changed. Keep the SVG, selected candle and open review.
        find("[data-flow-week]").innerHTML = weekPreview(next, false);
        state("ready", next.message);
      } else {
        show(next, false);
      }
    } catch (error) {
      if (request !== current) return;
      // A transport interruption while waiting for the independent preview
      // does not invalidate already verified closed weeks. Never cross Monday.
      if (data && !data.primaryOnly && period === "1w" && Date.now() < epoch(data.bars.at(-1).close_at) + 7 * 86400000) {
        find("[data-flow-week]").innerHTML = weekPreview(data, false);
        state("ready", data.message);
      } else {
        reject(error.name === "TimeoutError" ? "订单流读取超时。" : "暂无可展示的订单流。");
      }
    } finally {
      if (request === current) {
        request = null;
        if (!retry && note.dataset.flowState === "unavailable") {
          retryTimer = window.setTimeout(() => {
            if (!body.hidden && !document.hidden && !lifecycle.signal.aborted) void read(false, true);
          }, 90000);
        }
      }
    }
  }
  function inspect(i) {
    index = Math.max(0, Math.min(data.bars.length - 1, i));
    const events = data.events;
    find("[data-flow-confirmation]").textContent = eventLabel(events,basis,index,data.primaryOnly);
    find("[data-flow-prev]").disabled = !events.slice(0,index).some(Boolean);
    find("[data-flow-next]").disabled = !events.slice(index+1).some(Boolean);
    find("[data-flow-reading]").innerHTML = chartReading(data.bars[index],data.primaryOnly);
    find("[data-flow-cursor]").style.left = `${100 * (index + .5) / data.bars.length}%`;
  }
  const on = (type, handler) => host.addEventListener(type, handler, { signal: lifecycle.signal });
  function selectBasis(value) {
    basis = value;
    data.events = confirmations(data.bars, data.divergences, basis);
    find("[data-flow-marks]").innerHTML = markers(data.events);
    inspect(index);
    host.querySelectorAll("[data-flow-basis],[data-flow-review-basis]").forEach(b =>
      b.setAttribute("aria-pressed", String((b.dataset.flowBasis || b.dataset.flowReviewBasis) === basis)));
    find("[data-flow-stats]").innerHTML = orderFlowStats(data.stats, basis, data.primaryOnly);
  }
  function updateStudy() {
    const panel = find("[data-flow-study]");
    if (!panel || !data.review) return;
    const eventsOpen = find(".of-events")?.open;
    panel.innerHTML = studyPanel(data.review, basis, phase, group);
    if (eventsOpen && find(".of-events")) find(".of-events").open = true;
  }
  on("click", event => {
    if (event.target === find("[data-flow-drawer]") && event.clientX < event.target.getBoundingClientRect().left) {
      closeDrawer();
      return;
    }
    const button = event.target.closest("button");
    if (!button) return;
    if (button.dataset.flowClose != null) {
      closeDrawer();
    } else if (data && (button.dataset.flowOpen || button.dataset.flowPanel)) {
      selectPane(button.dataset.flowOpen || button.dataset.flowPanel);
    } else if (data && button.dataset.flowOrder) {
      updateList(data, button.dataset.flowOrder);
    } else if (button === toggle) {
      body.hidden = !body.hidden;
      host.dataset.flowExpanded = String(!body.hidden);
      toggle.setAttribute("aria-expanded", String(!body.hidden));
      toggle.textContent = body.hidden ? "展开订单流" : "收起订单流";
      if (body.hidden) cancel();
      else read();
    } else if (button === reload) {
      read(true);
    } else if (button.dataset.flowPeriod && period !== button.dataset.flowPeriod) {
      period = button.dataset.flowPeriod;
      host.querySelectorAll("[data-flow-period]").forEach(b => b.setAttribute("aria-pressed", String(b === button)));
      read();
    } else if (data && (button.dataset.flowPrev != null || button.dataset.flowNext != null)) {
      const events = data.events;
      const step = button.dataset.flowPrev != null ? -1 : 1;
      for (let i = index + step; i >= 0 && i < events.length; i += step) {
        if (!events[i]) continue;
        inspect(i);
        if (button.disabled) find("[data-flow-chart]").focus({preventScroll:true});
        break;
      }
    } else if (data && (button.dataset.flowIndex != null || button.dataset.flowCvdIndex != null)) {
      closeDrawer();
      if (button.dataset.flowCvdIndex != null && basis !== "cvd") {
        selectBasis("cvd");
        updateStudy();
      }
      inspect(Number(button.dataset.flowCvdIndex ?? button.dataset.flowIndex));
      find("[data-flow-chart]").focus();
    } else if (data && (button.dataset.flowBasis || button.dataset.flowReviewBasis)) {
      selectBasis(button.dataset.flowBasis || button.dataset.flowReviewBasis);
      updateStudy();
    } else if (data?.review && (button.dataset.flowGroup || button.dataset.flowPhase)) {
      phase = button.dataset.flowPhase || phase;
      group = button.dataset.flowGroup || group;
      updateStudy();
      const key = button.dataset.flowPhase ? "phase" : "group";
      find(`[data-flow-${key}][aria-pressed="true"]`)?.focus({ preventScroll: true });
    }
  });
  on("pointermove", event => {
    const chart = event.target.closest("[data-flow-chart]");
    if (!chart || !data) return;
    const { left, width } = chart.querySelector(".of-track").getBoundingClientRect();
    if (!width) return;
    const i = Math.floor((event.clientX - left) * data.bars.length / width);
    if (i !== index) inspect(i);
  });
  on("keydown", event => {
    if (!event.target.matches("[data-flow-chart]") || !data) return;
    const keys = { Home: 0, End: data.bars.length - 1, ArrowLeft: index - 1, ArrowRight: index + 1 };
    if (!Object.hasOwn(keys, event.key)) return;
    event.preventDefault();
    inspect(keys[event.key]);
  });
  if (visible) read();
  function dispose() {
    if (active.get(host) !== dispose) return;
    active.delete(host);
    cancel();
    lifecycle.abort();
    host.replaceChildren();
  }
  active.set(host, dispose);
  return dispose;
}
