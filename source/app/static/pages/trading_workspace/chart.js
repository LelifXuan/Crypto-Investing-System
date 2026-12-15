/** Fixed plot viewport; zoom changes the visible bars, never the entire SVG. */
function escapeHtml(value) {
  return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function formatAxisValue(value) {
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return "—";
  const abs = Math.abs(numeric);
  const digits = abs >= 1000 ? 0 : abs >= 1 ? 2 : 4;
  // Integer zeroes are significant: 62000 must never become 62.
  return numeric.toFixed(digits).replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "");
}

const GEOMETRY = { W: 920, H: 320, padL: 8, padR: 154, padT: 14, padB: 26 };
const EMPTY_CHART = `<div class="tws-chart-slot" data-ws-chart-slot data-ws-chart-state="empty">
  <div class="tws-empty"><p>当前级别还没有已闭合观测。</p></div></div>`;

function jsonForScript(value) {
  return JSON.stringify(value).replace(/</g, "\\u003c").replace(/>/g, "\\u003e");
}

export function renderPriceChart(selection, options = {}) {
  const allPoints = [];
  for (const item of selection?.observations || []) {
    const value = Number(item.value), time = Date.parse(item.event_time || "");
    if (!Number.isFinite(value) || value <= 0 || !Number.isFinite(time)) continue;
    allPoints.push({ value, time, iso: item.event_time, raw: String(item.value) });
  }
  allPoints.sort((a, b) => a.time - b.time);
  if (allPoints.length < 2) return EMPTY_CHART;
  const total = allPoints.length;
  const count = Math.max(2, Math.min(total, Math.round(options.count || total)));
  const start = Math.max(0, Math.min(total - count, Math.round(options.start || 0)));
  const points = allPoints.slice(start, start + count);
  const { padL, padR, padT, padB } = GEOMETRY;
  const W = options.width || GEOMETRY.W, H = options.height || GEOMETRY.H;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const t0 = points[0].time, t1 = points.at(-1).time;
  const candles = (selection.priceCandles || []).filter((row) => {
    const time = Date.parse(row.ts_open);
    return time >= t0 && time <= t1;
  });
  const values = points.map((point) => point.value);
  for (const candle of candles) {
    for (const price of [candle.high, candle.low]) {
      const value = Number(price);
      if (Number.isFinite(value) && value > 0) values.push(value);
    }
  }
  let min = Math.min(...values), max = Math.max(...values);
  const padding = max === min ? Math.abs(max) * 0.005 || 1 : (max - min) * 0.06;
  min -= padding;
  max += padding;
  const barInset = Math.min(12, plotW / count * 0.65) / 2 + 2;
  const x = (time) => padL + barInset + ((time - t0) / (t1 - t0 || 1)) * (plotW - barInset * 2);
  const y = (value) => padT + (1 - (value - min) / (max - min)) * plotH;
  const pointData = points.map((point, index) => ({
    iso: point.iso, raw: point.raw, index: start + index,
    cx: Number(x(point.time).toFixed(2)), cy: Number(y(point.value).toFixed(2)),
  }));
  const levels = [];
  const pushLevel = (label, price) => {
    const value = Number(price);
    if (Number.isFinite(value) && value > 0) levels.push({ label, price: String(price), value });
  };
  for (const item of selection.priceReference?.levels || []) pushLevel(item.label, item.price);
  if (selection.plan) {
    pushLevel("保护止损", selection.plan.protective_stop);
    pushLevel("入场下沿", selection.plan.entry_zone_low);
    pushLevel("入场上沿", selection.plan.entry_zone_high);
  }
  pushLevel("保护止损", selection.activeRow?.opportunity?.invalidation?.protective_stop);
  // Merge coincident labels; leave their exact original values in the model.
  const grouped = new Map();
  for (const level of levels.filter((item) => item.value >= min && item.value <= max)) {
    const key = level.value;
    if (!grouped.has(key)) grouped.set(key, { ...level, labels: [] });
    if (!grouped.get(key).labels.includes(level.label)) grouped.get(key).labels.push(level.label);
  }
  const labelRows = [...grouped.values()].sort((a, b) => b.value - a.value);
  let nextY = padT;
  for (const row of labelRows) {
    row.labelY = Math.max(y(row.value) + 4, nextY);
    nextY = row.labelY + 14;
  }
  // Pack back into the price gutter; price lines keep their actual y coordinate.
  let bottom = padT + plotH;
  for (let i = labelRows.length - 1; i >= 0; i -= 1) {
    labelRows[i].labelY = Math.min(labelRows[i].labelY, bottom);
    bottom = labelRows[i].labelY - 14;
  }
  const levelLines = labelRows.map((row) => `<line class="tws-chart-level" x1="${padL}" y1="${y(row.value)}" x2="${padL + plotW}" y2="${y(row.value)}"/>`).join("");
  const shortLabel = { "突破确认位": "突破", "跌破确认位": "跌破", "失效位": "失效", "止损位": "止损" };
  const levelLabels = labelRows.map((row) => `<text class="tws-chart-level-label" x="${padL + plotW + 6}" y="${row.labelY}">${escapeHtml(row.labels.length > 1 ? row.labels.map((label) => shortLabel[label] || label).join("/") : row.labels[0])} ${escapeHtml(formatAxisValue(row.value))}</text>`).join("");
  const path = pointData.map((point, index) => `${index ? "L" : "M"}${point.cx},${point.cy}`).join(" ");
  const baseline = padT + plotH;
  const area = `${path} L${x(t1)},${baseline} L${x(t0)},${baseline} Z`;
  const candleMarkup = candles.map((row) => {
    const [o, h, l, c] = [row.open, row.high, row.low, row.close].map(Number);
    if (![o, h, l, c].every(Number.isFinite)) return "";
    const cx = x(Date.parse(row.ts_open));
    const width = Math.max(1, Math.min(12, plotW / count * 0.65));
    return `<g class="tws-candle ${c >= o ? "is-up" : "is-down"}"><line x1="${cx}" y1="${y(h)}" x2="${cx}" y2="${y(l)}"/><rect x="${cx - width / 2}" y="${Math.min(y(o), y(c))}" width="${width}" height="${Math.max(0.7, Math.abs(y(o) - y(c)))}"/></g>`;
  }).join("");
  const overlays = (selection.structureOverlays || []).map((overlay) => {
    const mapped = (overlay.points || []).map((point) => {
      const time = point.time ?? point.ts ?? point.ts_open ?? point.timestamp;
      const stamp = typeof time === "number" ? (time < 1e12 ? time * 1000 : time) : Date.parse(time);
      const price = Number(point.price ?? point.value ?? point.close ?? point.level);
      return Number.isFinite(stamp) && Number.isFinite(price) && price > 0 ? `${x(stamp)},${y(price)}` : null;
    });
    if (mapped.length < 2 || mapped.some((point) => point === null)) return "";
    return overlay.kind === "region" ? `<polygon class="tws-pattern-region" points="${mapped.join(" ")}"/>`
      : `<polyline class="tws-pattern-${escapeHtml(overlay.kind)}" points="${mapped.join(" ")}" fill="none"/>`;
  }).join("");
  const firstBar = selection.priceCandles?.[0];
  const model = {
    instrumentId: firstBar?.instrument_id || selection.instrument?.instrument_id || null,
    timeframe: firstBar?.timeframe || selection.series?.[0]?.bar_interval || null,
    observations: allPoints.map((point) => ({ value: point.raw, event_time: point.iso })),
    priceCandles: selection.priceCandles || [],
    priceReference: { levels: levels.map(({ label, price }) => ({ label, price })) },
    structureOverlays: selection.structureOverlays || [], chartLabel: selection.chartLabel || "",
  };
  const first = pointData[0], last = pointData.at(-1);
  return `<div class="tws-chart-slot" data-ws-chart-slot data-ws-chart-state="ready" data-ws-chart-points="${total}">
    ${selection.chartLabel ? `<p class="tws-chart-title">${escapeHtml(selection.chartLabel)}</p>` : ""}
    <div class="tws-chart-toolbar" data-ws-chart-toolbar>
      <button type="button" class="tws-chart-btn" data-ws-chart-zoom="in" aria-label="放大图表">＋</button>
      <button type="button" class="tws-chart-btn" data-ws-chart-zoom="out" aria-label="缩小图表">－</button>
      <button type="button" class="tws-chart-btn" data-ws-chart-zoom="reset" aria-label="复位图表">复位</button>
      <output class="tws-chart-readout" data-ws-chart-readout aria-live="polite">移动指针或用左右键查看每一根观测</output>
    </div>
    <div class="tws-chart-canvas" data-ws-chart-canvas tabindex="0" role="application" aria-label="K线图；左右键读值，加减号缩放，Home复位">
      <svg class="tws-chart-svg" data-ws-chart-svg viewBox="0 0 ${W} ${H}" role="img" aria-label="已闭合收盘价走势，共 ${total} 个观测">
        <defs><clipPath id="tws-plot-clip"><rect x="${padL}" y="${padT}" width="${plotW}" height="${plotH}"/></clipPath></defs>
        <g class="tws-chart-grid">${[padT, padT + plotH / 2, baseline].map((cy) => `<line x1="${padL}" y1="${cy}" x2="${padL + plotW}" y2="${cy}"/>`).join("")}</g>
        <g data-ws-chart-plot clip-path="url(#tws-plot-clip)">
          ${candleMarkup || `<path class="tws-chart-area" d="${area}" fill="var(--accent-soft)"/><path class="tws-chart-line" d="${path}" fill="none"/>`}
          <g data-ws-structure-overlays>${overlays}</g>${levelLines}
          <g class="tws-chart-crosshair" data-ws-chart-crosshair hidden>
            <line class="tws-chart-crosshair-v" data-ws-chart-crosshair-v x1="0" y1="${padT}" x2="0" y2="${baseline}"/>
            <line class="tws-chart-crosshair-h" data-ws-chart-crosshair-h x1="${padL}" y1="0" x2="${padL + plotW}" y2="0"/>
            <circle class="tws-chart-crosshair-dot" data-ws-chart-crosshair-dot cx="0" cy="0" r="3"/>
          </g><circle class="tws-chart-last" cx="${last.cx}" cy="${last.cy}" r="3"/>
        </g>
        <g data-ws-chart-axes>${levelLabels}
          <text class="tws-chart-axis" x="${padL}" y="${H - 8}">${escapeHtml(first.iso.slice(0, 10))}</text>
          <text class="tws-chart-axis" x="${padL + plotW}" y="${H - 8}" text-anchor="end">${escapeHtml(last.iso.slice(0, 10))}</text>
          <text class="tws-chart-axis" x="${padL + plotW + 6}" y="${padT + 4}">${escapeHtml(formatAxisValue(max))}</text>
          <text class="tws-chart-axis" x="${padL + plotW + 6}" y="${baseline}">${escapeHtml(formatAxisValue(min))}</text>
        </g>
      </svg>
    </div>
    <script type="application/json" data-ws-chart-points-data>${jsonForScript(pointData)}</script>
    ${options.includeModel === false ? "" : `<script type="application/json" data-ws-chart-model>${jsonForScript(model)}</script>`}
    <p class="tws-caption">最新收盘 ${escapeHtml(allPoints.at(-1).raw)} · K线开盘 ${escapeHtml(allPoints.at(-1).iso.slice(0, 16).replace("T", " "))} UTC · 共 ${total} 个观测</p>
  </div>`;
}

export function mountPriceChart(root) {
  const slot = root?.querySelector("[data-ws-chart-slot][data-ws-chart-state='ready']");
  const canvas = slot?.querySelector("[data-ws-chart-canvas]");
  const dataEl = slot?.querySelector("[data-ws-chart-points-data]");
  const modelEl = slot?.querySelector("[data-ws-chart-model]");
  const readout = slot?.querySelector("[data-ws-chart-readout]");
  if (!canvas || !dataEl || !modelEl || !readout) return { destroy: () => {} };
  let points, model;
  try { points = JSON.parse(dataEl.textContent || "[]"); model = JSON.parse(modelEl.textContent || "{}"); }
  catch { return { destroy: () => {} }; }
  if (points.length < 2) return { destroy: () => {} };
  let total = points.length, minCount = Math.min(total, 12);
  const { padL, padR, padT, padB } = GEOMETRY;
  let W = GEOMETRY.W, H = GEOMETRY.H;
  let plotW = W - padL - padR, plotH = H - padT - padB;
  let svg = canvas.querySelector("[data-ws-chart-svg]");
  let crosshair = canvas.querySelector("[data-ws-chart-crosshair]");
  let visible = points, start = 0, count = total, activeIndex = -1, dragging = null;
  const idleReadout = readout.textContent;
  const hideCrosshair = () => {
    if (activeIndex >= 0) readout.textContent = idleReadout;
    activeIndex = -1;
    crosshair.hidden = true;
    crosshair.setAttribute("hidden", "");
  };
  const showAtIndex = (index) => {
    const p = visible.find((point) => point.index === index);
    if (!p) return;
    activeIndex = index;
    crosshair.hidden = false;
    crosshair.removeAttribute("hidden");
    const vLine = crosshair.querySelector("[data-ws-chart-crosshair-v]");
    const hLine = crosshair.querySelector("[data-ws-chart-crosshair-h]");
    const dot = crosshair.querySelector("[data-ws-chart-crosshair-dot]");
    vLine?.setAttribute("x1", p.cx); vLine?.setAttribute("x2", p.cx);
    hLine?.setAttribute("y1", p.cy); hLine?.setAttribute("y2", p.cy);
    dot?.setAttribute("cx", p.cx); dot?.setAttribute("cy", p.cy);
    readout.textContent = `${p.iso.slice(0, 16).replace("T", " ")} UTC · 收盘 ${p.raw} · 第 ${index + 1}/${total} 根`;
  };
  const clampView = () => {
    count = Math.max(minCount, Math.min(total, Math.round(count)));
    start = Math.max(0, Math.min(total - count, Math.round(start)));
  };
  const renderWindow = () => {
    clampView();
    const bounds = canvas.getBoundingClientRect();
    W = Math.max(280, Math.round(bounds.width || GEOMETRY.W));
    H = Math.max(240, Math.round(bounds.height || GEOMETRY.H));
    plotW = W - padL - padR; plotH = H - padT - padB;
    const template = document.createElement("template");
    template.innerHTML = renderPriceChart(model, { start, count, width: W, height: H, includeModel: false });
    const nextSvg = template.content.querySelector("[data-ws-chart-svg]");
    visible = JSON.parse(template.content.querySelector("[data-ws-chart-points-data]").textContent);
    // The outer coordinate system and axes never scale or move off the card.
    nextSvg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.replaceWith(nextSvg);
    svg = nextSvg;
    crosshair = svg.querySelector("[data-ws-chart-crosshair]");
    slot.dataset.wsChartZoom = (total / count).toFixed(2);
    slot.dataset.wsChartStart = String(start);
    slot.dataset.wsChartCount = String(count);
    slot.querySelector('[data-ws-chart-zoom="in"]').disabled = count <= minCount;
    slot.querySelector('[data-ws-chart-zoom="out"]').disabled = count >= total;
    if (activeIndex >= start && activeIndex < start + count) showAtIndex(activeIndex);
    else hideCrosshair();
  };
  const zoom = (factor, ratio = 1) => {
    const anchor = start + (count - 1) * ratio;
    const nextCount = Math.max(minCount, Math.min(total, Math.round(count / factor)));
    if (nextCount === count) return;
    count = nextCount;
    start = Math.round(anchor - (count - 1) * ratio);
    renderWindow();
  };
  const reset = () => {
    start = 0; count = total;
    hideCrosshair(); renderWindow();
    readout.textContent = "已复位；移动指针或用左右键查看每一根观测";
  };
  const pointer = (event) => {
    const matrix = svg.getScreenCTM();
    if (!matrix) return null;
    return new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
  };
  const inside = (p) => p && p.x >= padL && p.x <= padL + plotW && p.y >= padT && p.y <= padT + plotH;
  const indexFromEvent = (event) => {
    const p = pointer(event);
    if (!inside(p)) return -1;
    return visible.reduce((best, point) => Math.abs(point.cx - p.x) < Math.abs(best.cx - p.x) ? point : best).index;
  };
  const onPointerMove = (event) => {
    if (dragging) return;
    const index = indexFromEvent(event);
    if (index >= 0) showAtIndex(index); else hideCrosshair();
  };
  const onPointerLeave = () => { if (!dragging) hideCrosshair(); };
  const onWheel = (event) => {
    const p = pointer(event);
    if (!inside(p) || !event.deltaY) return;
    event.preventDefault();
    zoom(event.deltaY < 0 ? 1.25 : 0.8, (p.x - padL) / plotW);
  };
  const onPointerDown = (event) => {
    if (event.button !== 0 || !inside(pointer(event))) return;
    dragging = { clientX: event.clientX, start, count, pointerId: event.pointerId, moved: false };
    canvas.setPointerCapture?.(event.pointerId);
  };
  const onPointerMoveDrag = (event) => {
    if (!dragging) return;
    const matrix = svg.getScreenCTM();
    if (!matrix) return;
    const dx = (event.clientX - dragging.clientX) / matrix.a;
    if (Math.abs(event.clientX - dragging.clientX) > 3) dragging.moved = true;
    if (!dragging.moved) return;
    hideCrosshair();
    const wanted = dragging.start - dx / plotW * (dragging.count - 1);
    start = Math.round(wanted); renderWindow();
    canvas.classList.add("is-panning");
    if (start === 0) readout.textContent = "已到最早一根";
    else if (start === total - count) readout.textContent = "已到最新一根";
    else readout.textContent = `第 ${start + 1}–${start + count}/${total} 根`;
  };
  const finishDrag = () => {
    const previous = dragging; dragging = null;
    canvas.classList.remove("is-panning");
    if (previous && canvas.hasPointerCapture?.(previous.pointerId)) canvas.releasePointerCapture(previous.pointerId);
    return previous;
  };
  const onPointerUp = (event) => {
    const previous = finishDrag();
    if (previous && !previous.moved) {
      const index = indexFromEvent(event);
      if (index >= 0) showAtIndex(index);
    }
  };
  const onPointerCancel = () => { finishDrag(); hideCrosshair(); };
  const onKeyDown = (event) => {
    const key = event.key;
    if (key === "ArrowRight" || key === "ArrowLeft") {
      event.preventDefault();
      const base = activeIndex >= 0 ? activeIndex : start;
      const target = Math.max(0, Math.min(total - 1, base + (key === "ArrowRight" ? 1 : -1)));
      if (target < start || target >= start + count) {
        start = target < start ? target : target - count + 1;
        renderWindow();
      }
      showAtIndex(target);
    } else if (key === "Home") { event.preventDefault(); reset(); }
    else if (key === "+" || key === "=") { event.preventDefault(); zoom(1.25); }
    else if (key === "-" || key === "_") { event.preventDefault(); zoom(0.8); }
  };
  const onToolbarClick = (event) => {
    const button = event.target.closest("[data-ws-chart-zoom]");
    if (!button || button.disabled) return;
    const action = button.dataset.wsChartZoom;
    if (action === "in") zoom(1.25);
    else if (action === "out") zoom(0.8);
    else reset();
  };
  // Bind to the stable canvas: redraw replaces only the SVG, never its listeners.
  canvas.addEventListener("pointermove", onPointerMove);
  canvas.addEventListener("pointerleave", onPointerLeave);
  canvas.addEventListener("pointerdown", onPointerDown);
  canvas.addEventListener("pointermove", onPointerMoveDrag);
  canvas.addEventListener("pointerup", onPointerUp);
  canvas.addEventListener("pointercancel", onPointerCancel);
  canvas.addEventListener("lostpointercapture", onPointerCancel);
  canvas.addEventListener("keydown", onKeyDown);
  canvas.addEventListener("wheel", onWheel, { passive: false });
  slot.addEventListener("click", onToolbarClick);
  renderWindow();
  let destroyed = false;
  const resizeObserver = new ResizeObserver(() => {
    const bounds = canvas.getBoundingClientRect();
    if (!destroyed && (Math.round(bounds.width) !== W || Math.round(bounds.height) !== H)) renderWindow();
  });
  resizeObserver.observe(canvas);
  // The panel may have opened on fallback candles. A structure publication
  // must update its candles, geometry and labels together. Keep the canvas
  // mounted so a late response never discards focus, pointer capture or zoom.
  function refresh(html) {
    const template = document.createElement("template");
    template.innerHTML = html;
    const next = template.content.querySelector("[data-ws-chart-slot][data-ws-chart-state='ready']");
    if (!next || destroyed) return false;
    const nextModel = next.querySelector("[data-ws-chart-model]").textContent;
    const changed = nextModel !== modelEl.textContent;
    if (changed) {
      const nextData = next.querySelector("[data-ws-chart-points-data]").textContent;
      const incoming = JSON.parse(nextModel);
      // A higher-timeframe structure can share an opening timestamp with
      // the previous chart. Its bars are not the user's earlier selection.
      const sameSeries = incoming.instrumentId === model.instrumentId && incoming.timeframe === model.timeframe;
      const first = Date.parse(points[start].iso);
      const cursor = activeIndex >= 0 ? Date.parse(points[activeIndex].iso) : null;
      const pinned = start + count === total;
      const full = count === total;
      points = JSON.parse(nextData);
      model = incoming;
      total = points.length;
      minCount = Math.min(total, 12);
      if (full || !sameSeries) count = total;
      const match = sameSeries && !pinned ? points.findIndex(point => Date.parse(point.iso) === first) : -1;
      start = match < 0 ? total - count : match;
      activeIndex = sameSeries && cursor !== null ? points.findIndex(point => Date.parse(point.iso) === cursor) : -1;
      if (!sameSeries) finishDrag();
      slot.dataset.wsChartPoints = String(total);
      dataEl.textContent = nextData;
      modelEl.textContent = nextModel;
      readout.textContent = idleReadout;
    }
    slot.querySelector(".tws-chart-title")?.remove();
    const title = next.querySelector(".tws-chart-title");
    if (title) slot.prepend(title);
    slot.querySelector(".tws-caption").replaceWith(next.querySelector(".tws-caption"));
    // Replace the window provenance and key levels around the live chart.
    for (const node of [...root.childNodes]) if (node !== slot) node.remove();
    while (next.previousSibling) slot.before(next.parentNode.firstChild);
    while (next.nextSibling) slot.after(next.parentNode.lastChild);
    if (changed) renderWindow();
    return true;
  }
  return { refresh, destroy: () => {
    destroyed = true;
    resizeObserver.disconnect();
    finishDrag();
    canvas.removeEventListener("pointermove", onPointerMove);
    canvas.removeEventListener("pointerleave", onPointerLeave);
    canvas.removeEventListener("pointerdown", onPointerDown);
    canvas.removeEventListener("pointermove", onPointerMoveDrag);
    canvas.removeEventListener("pointerup", onPointerUp);
    canvas.removeEventListener("pointercancel", onPointerCancel);
    canvas.removeEventListener("lostpointercapture", onPointerCancel);
    canvas.removeEventListener("keydown", onKeyDown);
    canvas.removeEventListener("wheel", onWheel);
    slot.removeEventListener("click", onToolbarClick);
  } };
}
