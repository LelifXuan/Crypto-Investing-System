import { escapeHtml as esc } from "../core/dom.js";

const decimal = value => (typeof value === "number" ||
  (typeof value === "string" && /^-?\d+(?:\.\d+)?(?:e[+-]?\d+)?$/i.test(value))) &&
  Number.isFinite(Number(value));
const format = new Intl.NumberFormat("zh-CN", {maximumFractionDigits: 2, signDisplay: "exceptZero"});
const precise = new Intl.NumberFormat("zh-CN", {maximumFractionDigits: 5, signDisplay: "exceptZero"});

export function relativeValue(value, unit = "%") {
  if (!decimal(value)) return "—";
  const n = Number(value);
  // Tiny signed flows must not look like observed zero in either reading.
  if (n !== 0 && Math.abs(n) < .00001) return (n < 0 ? "−" : "+") + "不足 0.00001" + unit;
  return (Math.abs(n) < .01 ? precise : format).format(n) + unit;
}

export function pairStatus(d, stock, etf) {
  if (d.stock_pct == null && d.benchmark_pct == null) return "双方均缺";
  if (d.stock_pct == null) return stock + " 缺失";
  if (d.benchmark_pct == null) return etf + " 缺失";
  if (d.stock_pct < 0) return d.benchmark_pct < 0 ? "双方净流出" : "仅原股净流出";
  return d.benchmark_pct < 0 ? "仅 ETF 净流出" : "双方均未净流出";
}

// Pairing and spread calculation belong to the server. Do not compress the
// trading calendar, recreate a pair from two columns or backfill missing days.
export function alignedPair(pair, calendar, through) {
  if (!["ready","incomplete"].includes(pair?.status)) return false;
  const days = pair.days;
  return Array.isArray(days) && days.length >= 5 && days.length <= 20 &&
    Array.isArray(calendar) && calendar.length === days.length && days.at(-1)?.day === through &&
    (pair.status !== "ready" || days.length === 20) &&
    days.every((d, i) => {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(d?.day) || d.day !== calendar[i]?.day) return false;
      const complete = d.stock_pct != null && d.benchmark_pct != null;
      if (!complete && (pair.status === "ready" || d.day === through)) return false;
      return (!i || d.day > days[i-1].day) &&
        [d.stock_pct,d.benchmark_pct].every(x => x === null || decimal(x)) &&
        (complete ? decimal(d.spread_pp) : d.spread_pp === null);
    });
}

// The daily board and pair come from one publication. The server computes
// their shares at different Decimal precisions (44 and 80 significant digits).
// Compare at chart precision, retaining the distinction between a gap and zero.
function sameShare(paired, observed) {
  if (paired === null) return observed === null;
  if (!decimal(observed)) return false;
  const a = Number(paired), b = Number(observed);
  return Math.abs(a-b) <= Number.EPSILON * Math.max(Math.abs(a), Math.abs(b));
}

export function matchesMarket(pair, calendar, through, stock) {
  if (pair.status === "not_current" || pair.status === "calendar_unavailable") return true;
  if (!alignedPair(pair,calendar,through) || !Array.isArray(pair.windows)) return false;
  if (!pair.days.every((d,i) => {
    const shares = calendar[i].net_pct;
    return sameShare(d.stock_pct,shares?.[stock]) &&
      sameShare(d.benchmark_pct,shares?.[pair.benchmark]);
  })) return false;

  // Counts belong to fixed trading-day windows. Never extend the start to
  // compensate for a missing stock or ETF observation.
  return pair.windows.every((w,i) => {
    if (!w || w.sessions !== [5,10,20][i] || w.sessions > pair.days.length) return false;
    const slice = pair.days.slice(-w.sessions);
    return w.start === slice[0].day && w.count === slice.filter(d => d.spread_pp !== null).length;
  });
}

// Use the unrounded signs on the server's trading calendar. The stock run is
// independent of ETF coverage. Never look ahead or bridge a missing stock day.
export function flowRun(days, index, stock, etf) {
  const direction = value => value == null ? null : Math.sign(Number(value));
  const sign = direction(days[index].stock_pct);
  if (sign == null) return {length: 0, text: `${stock} 当日无记录，连续天数未知`};
  if (!sign) return {length: 0, text: `${stock} 当日净额为零`};
  let start = index, same = 0, missing = 0;
  while (start >= 0 && direction(days[start].stock_pct) === sign) {
    const peer = direction(days[start].benchmark_pct);
    if (peer == null) missing++;
    else if (peer === sign) same++;
    start--;
  }
  const length = index - start;
  const lowerBound = start < 0 || days[start].stock_pct == null;
  const flow = sign < 0 ? "净流出" : "净流入";
  const span = length === 1 ? days[index].day : `${days[start+1].day} 至 ${days[index].day}`;
  const text = [
    span,
    `${stock} 连续${flow}${lowerBound ? "至少" : ""} ${length} 个交易日`,
    `其中 ${etf} 同向 ${same} 天`,
    `仅 ${stock} ${flow} ${length-same-missing} 天`,
  ];
  if (missing) text.push(`${etf} 缺 ${missing} 天`);
  return {length, text: text.join(" · ")};
}

function comparisonMarkup(days, stock, etf) {
  const limit = Math.max(...days.flatMap(d => [d.stock_pct,d.benchmark_pct])
    .filter(decimal).map(x => Math.abs(Number(x))));
  // Keep both sides of zero on one scale; even an all-zero series has a baseline.
  const step = limit ? 10 ** Math.floor(Math.log10(limit)) : 1;
  const bound = Math.ceil(limit / step || 1) * step;
  const width = 1000 / days.length;
  const bar = (value, type, x) => {
    if (value == null) return "";
    const h = Math.abs(Number(value)) / bound * 100;
    // A short horizontal stroke denotes an observed zero. No glyph for a gap.
    return Number(value) === 0
      ? `<line class="${type}" x1="${x}" x2="${x+width*.28}" y1="100" y2="100" stroke-width="3"/>`
      : `<rect class="${type}" x="${x}" width="${width*.28}" y="${value > 0 ? 100-h : 100}" height="${h}" rx="1"/>`;
  };
  const pairs = days.map((d,i) => `<g data-pair-day="${esc(d.day)}" transform="translate(${i*width} 0)">
    <rect class="eq-pair-band" width="${width}" height="200"/>
    ${bar(d.stock_pct,"eq-pair-stock",width*.18)}${bar(d.benchmark_pct,"eq-pair-etf",width*.54)}
    </g>`).join("");
  const labels = [0,Math.floor((days.length-1)/2),days.length-1].map(i =>
    `<span style="left:${(i+.5)*100/days.length}%">${esc(days[i].day.slice(5))}</span>`).join("");
  return `<div class="eq-pair-history">
    <div class="eq-pair-axis" aria-hidden="true">
      <span>${esc(relativeValue(bound))}</span><span>0%</span><span>${esc(relativeValue(-bound))}</span>
    </div>
    <div class="eq-pair-plot" data-eq-comparison-chart role="slider" tabindex="0"
      aria-label="${esc(stock)} 与 ${esc(etf)} 每日净额占成交额比例，左右键选择交易日"
      aria-valuemin="1" aria-valuemax="${days.length}">
      <svg aria-hidden="true" viewBox="0 0 1000 200" preserveAspectRatio="none">
        <path class="eq-pair-grid" d="M0 0H1000 M0 50H1000 M0 150H1000 M0 200H1000"/>
        <path d="M0 100H1000" stroke="currentColor" opacity=".45"/>${pairs}
      </svg>
      <div aria-hidden="true" class="eq-pair-dates">${labels}</div>
    </div>
    <div class="eq-pair-reading">
      <p><strong>每日净占比</strong><time></time></p>
      <p><span class="eq-pair-stock">${esc(stock)}</span><b data-pair-stock></b></p>
      <p><span class="eq-pair-etf">${esc(etf)}</span><b data-pair-etf></b></p>
      <p><span>原股减 ETF</span><b data-pair-diff></b></p>
      <p data-pair-status></p>
    </div>
    <p class="eq-pair-run" data-pair-run></p></div>`;
}

export function comparisonCursor(host, signal) {
  let plot, days, stock, etf, chosenDay;
  function select(index, explicit = true) {
    const i = Math.max(0, Math.min(days.length-1, index));
    const day = days[i];
    if (explicit) chosenDay = day.day;
    if (plot.dataset.day === day.day) return;
    plot.dataset.day = day.day;
    const run = flowRun(days,i,stock,etf);
    plot.querySelectorAll("[data-pair-day]").forEach((g,j) => {
      g.toggleAttribute("data-active",j === i);
      g.toggleAttribute("data-in-run",j <= i && j > i-run.length);
    });
    const a = relativeValue(day.stock_pct);
    const b = relativeValue(day.benchmark_pct);
    const delta = relativeValue(day.spread_pp," 个百分点");
    const status = pairStatus(day,stock,etf);
    const reading = plot.nextElementSibling;
    reading.nextElementSibling.textContent = run.text;
    reading.querySelector("time").textContent = day.day;
    reading.querySelector("[data-pair-stock]").textContent = a;
    reading.querySelector("[data-pair-etf]").textContent = b;
    reading.querySelector("[data-pair-diff]").textContent = delta;
    reading.querySelector("[data-pair-status]").textContent = status;
    plot.setAttribute("aria-valuenow",String(i+1));
    plot.setAttribute("aria-valuetext",`${day.day}，${stock} ${a}，${etf} ${b}，差值 ${delta}，${status}，${run.text}`);
  }

  function pick(event) {
    if (!plot?.contains(event.target)) return;
    const entry = event.target.closest("[data-pair-day]");
    if (entry) select(days.findIndex(d => d.day === entry.dataset.pairDay));
  }
  host.addEventListener("pointermove",pick,{signal});
  host.addEventListener("click",pick,{signal});
  host.addEventListener("keydown",event => {
    if (event.target !== plot) return;
    const i = Number(plot.getAttribute("aria-valuenow")) - 1;
    const indices = {ArrowLeft:i-1,ArrowDown:i-1,ArrowRight:i+1,ArrowUp:i+1,Home:0,End:days.length-1};
    if (!Object.hasOwn(indices,event.key)) return;
    event.preventDefault();
    select(indices[event.key]);
  },{signal});
  return (pair, symbol, focus = false) => {
    const container = host.querySelector("[data-eq-pair-history]");
    plot = null;
    if (!container) return;
    days = pair.days;
    stock = symbol;
    etf = pair.benchmark;
    container.innerHTML = comparisonMarkup(days,stock,etf);
    plot = container.querySelector("[data-eq-comparison-chart]");
    const i = days.findIndex(d => d.day === chosenDay);
    if (i < 0) chosenDay = undefined;
    select(i < 0 ? days.length-1 : i, false);
    if (focus) plot.focus({preventScroll:true});
  };
}
