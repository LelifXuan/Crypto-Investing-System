import { readSessionProgress } from "./equityProgress.js";
import { escapeHtml as esc } from "../core/dom.js";
import { waitForAbortableDelay, waitForPrecomputeTask } from "../core/precompute.js";
import { relativeValue } from "./equityComparison.js";

// Wait out the default 120 s cooldown of a failed hourly chart task.
const RETRY_MS = 121000;
const stamp = value => new Date(value).toISOString().slice(0,16).replace("T"," ");
const number = value => typeof value === "string" && /^-?\d+(?:\.\d+)?(?:e[+-]?\d+)?$/i.test(value)
  && Number.isFinite(Number(value));
const optional = value => value === null || number(value);

const HOUR = 3600000;

// These checks compare the displayed fields of one publication. The backend
// computes the percentages in Decimal. Allow only display conversion noise.
function matchesChange(first, last, change) {
  if (first === null || last === null) return change === null;
  if (change === null) return false;
  const ratio = Number(last) / Number(first);
  return Math.abs((ratio - 1)*100 - Number(change)) <=
    400 * Number.EPSILON * Math.max(1,ratio);
}

function weekendBounds(row, start, end, opening) {
  if (!row.weekend) return row.weekend_pct === null &&
    row.weekend_start_at == null && row.weekend_end_at == null;
  const from = Date.parse(row.weekend_start_at), to = Date.parse(row.weekend_end_at);
  if (!(from > start && to < opening && from % HOUR === 0 && to % HOUR === 0 &&
      [47,48,49].includes((to-from)/HOUR))) return false;
  if (end < to) return row.weekend_pct === null;
  // When the core close traded, both midnight observations are independently
  // visible on the trace. A zero-volume midnight cannot yield a weekend return.
  if (row.token_start == null) return true;
  const seen = t => row.hourly_pct[(t-start)/HOUR-1] !== null;
  return (row.weekend_pct !== null) === (seen(from) && seen(to));
}

function valid(report, instrument, symbol) {
  if (report?.version !== "equity-session-gaps-v1" || report.instrument_id !== instrument ||
      report.symbol !== symbol || report.status !== "ready" || !Array.isArray(report.rows) ||
      !report.rows.length || report.rows.length > 20) return false;
  const last = Date.parse(report.token_through);
  const age = Date.parse(report.as_of) - last;
  const through = report.prices_through;
  if (through !== null && (!/^\d{4}-\d{2}-\d{2}$/.test(through) ||
      !Number.isFinite(Date.parse(through)) || through > stamp(report.as_of).slice(0,10))) return false;
  return age >= 0 && age < 3600000 && report.rows.every((r,i) => {
    const start = Date.parse(r.close_at), end = Date.parse(r.through);
    const opening = Date.parse(r.next_open_at);
    const hours = (end-start)/HOUR;
    return start % HOUR === 0 && last % HOUR === 0 && opening % HOUR === HOUR/2 &&
      start <= end && end === Math.min(last,opening-HOUR/2) &&
      r.day === stamp(start).slice(0,10) && r.next_day === stamp(r.next_open_at).slice(0,10) &&
      (!i || r.day === report.rows[i-1].next_day) &&
      Array.isArray(r.hourly_pct) && r.hourly_pct.length === hours && hours <= 240 &&
      Number.isInteger(r.traded_hours) && r.traded_hours >= 0 && r.traded_hours <= hours &&
      [r.stock_open,r.stock_close,r.token_start,r.token_end].every(x=>x === null || (number(x) && x>0)) &&
      [r.stock_gap_pct,r.token_pct,r.weekend_pct,...r.hourly_pct].every(optional) &&
      (r.token_start == null ? r.hourly_pct.every(x=>x === null) :
        r.hourly_pct.filter(x=>x !== null).length === r.traded_hours) &&
      matchesChange(r.token_start,r.token_end,r.token_pct) &&
      (r.stock_close == null || (through && r.day <= through)) &&
      (r.stock_open == null || (through && r.next_day <= through)) &&
      matchesChange(r.stock_close,r.stock_open,r.stock_gap_pct) &&
      (r.hourly_pct.at(-1) ?? null) === r.token_pct &&
      typeof r.weekend === "boolean" && typeof r.early_close === "boolean" &&
      weekendBounds(r,start,end,opening);
  });
}

// Only percentages are projected to pixels. Each missing trade breaks the line.
function hourReading(row, index) {
  const at = Date.parse(row.close_at) + index * HOUR;
  const weekend = row.weekend && at >= Date.parse(row.weekend_start_at) && at <= Date.parse(row.weekend_end_at);
  const value = index ? row.hourly_pct[index-1] : "0";
  const change = value === null ? "本小时无成交" : index ? "较核心收盘 "+relativeValue(value) : "核心收盘基准";
  return `${stamp(at)} UTC${weekend ? " · 纽约周末" : ""} · ${change}`;
}

function spark(row) {
  if (row.token_start == null || !row.traded_hours) return "—";
  const points = ["0",...row.hourly_pct];
  const scale = Math.max(...points.map(x=>Math.abs(Number(x)))) || 1;
  let path = "", dots = "";
  points.forEach((x,i)=>{
    if (x == null) return;
    const px = 3 + i * 174 / (points.length-1), py = 17 - Number(x) / scale * 14;
    path += (points[i-1] == null ? "M" : "L") + px + " " + py;
    if (points[i-1] == null && points[i+1] == null || i === points.length-1) {
      dots += `<circle cx="${px}" cy="${py}" r="2"/>`;
    }
  });
  const last = points.length - 1;
  const edge = t => 3 + 174 * Math.min(1,(Date.parse(t)-Date.parse(row.close_at))/(last*HOUR));
  const shade = row.weekend && Date.parse(row.through) > Date.parse(row.weekend_start_at)
    ? `<rect data-session-weekend x="${edge(row.weekend_start_at)}" width="${edge(row.weekend_end_at)-edge(row.weekend_start_at)}" height="34" opacity=".12"/>` : "";
  return `<div class="eq-session-scrub" tabindex="0" role="slider" data-session-hour
    aria-label="${esc(row.day)} 收盘后的代币变动，左右键逐小时查看"
    aria-valuemin="0" aria-valuemax="${last}" aria-valuenow="${last}"
    aria-valuetext="${esc(hourReading(row,last))}">
    <svg class="eq-session-trace" aria-hidden="true" viewBox="0 0 180 34">
    ${shade}<path d="M0 17H180" stroke="currentColor" opacity=".24"/>
    <path d="${path}" fill="none" stroke="currentColor" stroke-width="1.6"/>${dots}
    <line data-session-cursor x1="177" x2="177" y1="0" y2="34" stroke="currentColor" stroke-dasharray="3 2"/>
    </svg></div>`;
}

function bindHours(host, signal, current) {
  function select(plot, index) {
    const day = plot.closest("[data-session-day]").dataset.sessionDay;
    const row = current()?.rows.find(r=>r.day === day);
    if (!row) return;
    const last = row.hourly_pct.length;
    const i = Math.min(last,Math.max(0,index));
    const previous = host.querySelector("[data-session-hour][data-active]");
    if (previous === plot && i === Number(plot.getAttribute("aria-valuenow"))) return;
    previous?.removeAttribute("data-active");
    plot.setAttribute("data-active","");
    const value = hourReading(row,i);
    plot.setAttribute("aria-valuenow",String(i));
    plot.setAttribute("aria-valuetext",value);
    const cursor = plot.querySelector("[data-session-cursor]");
    const x = String(3 + i*174/last);
    cursor.setAttribute("x1",x);
    cursor.setAttribute("x2",x);
    host.querySelector("[data-session-reading]").textContent = value;
  }
  const target = e => e.target.closest("[data-session-hour]");
  function point(e) {
    const plot = target(e);
    if (!plot) return;
    const box = plot.querySelector("svg").getBoundingClientRect();
    const last = Number(plot.getAttribute("aria-valuemax"));
    if (box.width) select(plot,Math.round(((e.clientX-box.left)*180/box.width-3)*last/174));
  }
  host.addEventListener("pointermove",point,{signal});
  host.addEventListener("click",point,{signal});
  host.addEventListener("focusin",e=>{
    const plot = target(e);
    if (plot) select(plot,Number(plot.getAttribute("aria-valuenow")));
  },{signal});
  host.addEventListener("keydown",e=>{
    const plot = target(e);
    if (!plot) return;
    const i = Number(plot.getAttribute("aria-valuenow"));
    const keys = {Home:0,End:Number(plot.getAttribute("aria-valuemax")),ArrowLeft:i-1,ArrowRight:i+1};
    if (!Object.hasOwn(keys,e.key)) return;
    e.preventDefault();
    select(plot,keys[e.key]);
  },{signal});
}

// The second frame can add daily prices, never change the token window.
function tokenRows(report) {
  return JSON.stringify(report.rows.map(r=>[r.day,r.next_day,r.close_at,r.next_open_at,r.through,
    r.weekend,r.weekend_start_at,r.weekend_end_at,r.early_close,r.token_start,r.token_end,r.token_pct,r.weekend_pct,r.traded_hours,r.hourly_pct]));
}

function dayLabel(r, report) {
  return `${r.day}${r.early_close?" · 半日":""}${r.weekend?" · 跨周末":""}${Date.parse(report.as_of)<Date.parse(r.next_open_at)?" · 进行中":""}`;
}

function sessionsTable(host, report, weekend, updating, patch) {
  const rows = report.rows.filter(r=>!weekend || r.weekend).reverse();
  // Compare both horizons against the same stock openings on identical rows.
  // A partially observed weekend or a flat move has no direction to score.
  const comparable = rows.filter(r => r.traded_hours === r.hourly_pct.length &&
    Number(r.token_pct) && Number(r.stock_gap_pct));
  const matched = comparable.filter(r => r.weekend && Number(r.weekend_pct));
  const aligned = (sample,key) => sample.filter(r => (r[key] > 0) === (r.stock_gap_pct > 0)).length;
  const summary = comparable.length
    ? `整段变动与原股开盘跳空同向 ${aligned(comparable,"token_pct")} / ${comparable.length} 段。`
    : "暂无完整可比区间。";
  const contrast = matched.length
    ? `其中 ${matched.length} 个跨周末样本，整段同向 ${aligned(matched,"token_pct")} 次，仅看周末同向 ${aligned(matched,"weekend_pct")} 次。` : "";
  const note = updating ? "原股日线核验后补充开盘跳空和同向统计。" :
    weekend && matched.length && matched.length === comparable.length
      ? `与原股开盘跳空同向 · 整段 ${aligned(matched,"token_pct")} / ${matched.length} · 仅周末 ${aligned(matched,"weekend_pct")} / ${matched.length}`
      : summary+contrast;
  // Preserve horizontal scroll, filter focus and the SVGs when prices arrive.
  if (patch) {
    host.querySelector("[data-session-summary]").textContent = note;
    host.querySelectorAll("[data-session-day]").forEach((el,i)=>{
      const row = rows[i];
      if (el.dataset.sessionDay !== row.day) throw new Error("session_day_changed");
      el.cells[0].textContent = dayLabel(row,report);
      el.cells[5].textContent = relativeValue(row.stock_gap_pct);
      el.cells[6].textContent = row.stock_close ?? "—";
      el.cells[7].textContent = row.stock_open ?? "—";
    });
    return;
  }
  const labels = ["核心收盘日","代币区间走势","有成交小时","代币变动","其中周末","原股跳空","原股收盘 USD","下次开盘 USD","代币观测区间 UTC"];
  host.innerHTML = `<p class="eq-note" data-session-summary>${note}</p>
    ${rows.some(r=>r.token_start != null && r.traded_hours) ? `<div class="eq-row eq-session-key">
      <span>底色为纽约周末 · 悬停或用左右键逐小时查看</span>
      <span data-session-reading>涨跌以各行核心收盘时的代币价格为基准</span>
    </div>` : ""}
    ${rows.length ? `<div class="eq-scroll"><table><thead><tr>${labels.map(l=>`<th>${l}</th>`).join("")}</tr></thead>
    <tbody>${rows.map(r=>`<tr data-session-day="${esc(r.day)}">
      <td>${esc(dayLabel(r,report))}</td>
      <td>${spark(r)}</td><td>${r.traded_hours} / ${r.hourly_pct.length}</td>
      <td title="USDT · ${esc(r.token_start ?? "—")} 至 ${esc(r.token_end ?? "—")}">${relativeValue(r.token_pct)}</td>
      <td>${relativeValue(r.weekend_pct)}</td><td>${relativeValue(r.stock_gap_pct)}</td>
      <td>${esc(r.stock_close ?? "—")}</td><td>${esc(r.stock_open ?? "—")}</td>
      <td>${stamp(r.close_at)} 至 ${stamp(r.through)}</td>
    </tr>`).join("")}</tbody></table></div>` : '<p class="eq-note">当前窗口没有跨周末记录。</p>'}`;
}

export function mountSessions(host, button, instrument, symbol, signal, waiting) {
  let request, retry, report, updating, weekend = false;
  const clear = () => {
    report = null;
    host.replaceChildren();
  };
  const stop = () => {
    clearTimeout(retry);
    request?.abort();
    request = null;
    clear();
    host.setAttribute("aria-busy","false");
  };
  function show(patch = false) {
    for (const b of host.querySelectorAll("[data-gap-filter]")) {
      b.setAttribute("aria-pressed",String((b.dataset.gapFilter==="weekend")===weekend));
    }
    sessionsTable(host.querySelector("[data-session-table]"),report,weekend,updating,patch);
  }
  function render(next, preview) {
    if (!valid(next,instrument,symbol) || (preview && (report || next.prices_through !== null))) {
      throw new Error("invalid_session_snapshot");
    }
    const patch = Boolean(report);
    if (patch && (next.token_through !== report.token_through ||
        Date.parse(next.as_of) < Date.parse(report.as_of) || tokenRows(next) !== tokenRows(report))) {
      throw new Error("session_window_changed");
    }
    report = next;
    updating = preview;
    if (!patch) host.innerHTML = `<div class="eq-row"><h4>${esc(symbol)} · 核心时段外的代币走势</h4>
        <div role="group" aria-label="选择隔夜范围"><button type="button" data-gap-filter="all">全部</button>
        <button type="button" data-gap-filter="weekend">跨周末</button></div></div>
        <p class="eq-note" data-session-source role="status"></p>
        <div data-session-table></div>
        <p class="eq-note">按纽约核心交易时段，从收盘到下次开盘前最后一个完整小时，含延长交易。周末单列纽约周六零时至周一零时的代币涨跌，可能含夜盘。两者都不代表暗池成交。</p>
        <p class="eq-note">各行独立缩放，零成交小时断线。原股跳空待下个交易日日线发布后显示，未校正拆股和分红。同向统计仅含逐小时有成交、所比涨跌均非零的区间。</p>`;
    const price = preview ? waiting("正在核对原股日线") :
      (report.prices_through ? "ChartExchange 原股日线截至 "+esc(report.prices_through)+"。" : "暂无可核验的原股日线。");
    host.querySelector("[data-session-source]").innerHTML =
      `OKX 现货 ${esc(instrument.toUpperCase())} · 小时线截至 ${stamp(report.token_through)} UTC。${price}`;
    show(patch);
  }
  bindHours(host,signal,()=>report);
  signal.addEventListener("abort",stop,{once:true});
  async function load(retrying = false) {
    stop();
    const current = request = new AbortController();
    host.setAttribute("aria-busy","true");
    const pending = () => {
      clear();
      host.innerHTML = waiting("正在核对代币小时线与原股交易日");
    };
    pending();
    const get = () => readSessionProgress(instrument,current.signal,next=>{
      if (current === request) render(next,true);
    });
    try {
      let result = await get();
      // A job started before the close can finish after it. Discard any
      // preview from that hour before following the replacement task.
      for (const delay of [0, 1500]) {
        if (request !== current) return;
        if (result.status !== "warming" || result.instrument_id !== instrument ||
            result.symbol !== symbol || !result.refresh_task_key?.startsWith(`analysis:${instrument}:1h:`)) break;
        if (report) pending();
        if (delay) await waitForAbortableDelay(delay,current.signal);
        await waitForPrecomputeTask(result.refresh_task_key,{signal:current.signal,waitForCompletion:true});
        result = await get();
      }
      if (request === current) render(result,false);
    } catch {
      if (request === current) {
        clear();
        const note = retrying ? "暂时无法核对代币小时线。" : "代币小时线尚未就绪，稍后自动重试。";
        host.innerHTML = `<p class="eq-note">${note}<button type="button" data-session-retry>重新读取</button></p>`;
        if (!retrying) retry = setTimeout(() => {
          if (current === request && !host.hidden && !signal.aborted) void load(true);
        }, RETRY_MS);
      }
    } finally {
      if (request === current) host.setAttribute("aria-busy","false");
    }
  }
  host.addEventListener("click",event=>{
    const filter = event.target.closest("[data-gap-filter]");
    if (filter && report) {
      weekend = filter.dataset.gapFilter === "weekend";
      show();
    }
    if (event.target.closest("[data-session-retry]")) void load();
  },{signal});
  button.addEventListener("click",()=>{
    host.hidden = !host.hidden;
    button.setAttribute("aria-expanded",String(!host.hidden));
    if (host.hidden) stop();
    else void load();
  },{signal});
  return (recovered = false) => {
    if (host.hidden || signal.aborted) return;
    if (recovered && (!report || updating || report.prices_through)) return;
    void load();
  };
}
