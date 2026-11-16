// Display geometry only. This module never changes an indicator or Fib price.
export function createPriceAxis(values, mode = "linear", positiveValues = values) {
  const finite = values.filter(Number.isFinite);
  if (!finite.length) return null;
  const logarithmic = mode === "log" && positiveValues.every((v) => v > 0);
  const project = logarithmic ? Math.log : (v) => v;
  const inverse = logarithmic ? Math.exp : (v) => v;
  const transformed = finite.map(project);
  let lo = Math.min(...transformed), hi = Math.max(...transformed);
  const padding = (hi - lo || Math.max(Math.abs(hi) * .01, .01)) * .08;
  lo -= padding; hi += padding;
  return {
    mode: logarithmic ? "log" : "linear",
    fallback: mode === "log" && !logarithmic,
    min: inverse(lo), max: inverse(hi),
    fraction: (v) => (hi - project(v)) / (hi - lo),
    tick: (fraction) => inverse(lo + (hi - lo) * fraction),
  };
}

export function layoutPriceLabels(annotations, project, top, bottom, spacing = 18) {
  const rows = annotations.map((row) => ({ ...row, sourceY: project(row.price) }))
    .filter((row) => Number.isFinite(row.sourceY) && row.sourceY >= top - 12 && row.sourceY <= bottom + 4)
    .sort((a, b) => a.sourceY - b.sourceY);
  const gap = Math.min(spacing, (bottom - top) / Math.max(1, rows.length - 1));
  rows.forEach((row, i) => { row.y = Math.max(row.sourceY, i ? rows[i - 1].y + gap : top); });
  if (rows.length && rows.at(-1).y > bottom) {
    rows.at(-1).y = bottom;
    for (let i = rows.length - 2; i >= 0; i--) rows[i].y = Math.min(rows[i].y, rows[i + 1].y - gap);
  }
  return rows;
}

const KEY = "research.chart.display.v1";
export function readChartDisplay() {
  let saved;
  try { saved = JSON.parse(localStorage.getItem(KEY) || "{}"); } catch { saved = {}; }
  return { chartScale: saved?.chartScale === "log" ? "log" : "linear",
    chartRange: saved?.chartRange === "indicators" ? "indicators" : "price" };
}
export function saveChartDisplay(state) {
  try { localStorage.setItem(KEY, JSON.stringify({ chartScale: state.chartScale, chartRange: state.chartRange })); } catch { /* Storage is optional. */ }
}
