// Presentation-only projections of one published dashboard. Never mutate the
// source chart, resample missing days, or treat a shorter window as a new fact.
export const HISTORY_WINDOWS = Object.freeze({
  leverage_pressure_timeline: "30D",
  key_levels_history: "180D",
  "options_risk_premium_history-sentiment": "180D",
  "options_risk_premium_history-hedge_cost": "180D",
});

export function chartViewKey(chartId, riskView = null) {
  return `${chartId}${riskView ? `-${riskView}` : ""}`;
}

function utcDay(value) {
  // Numeric labels in this contract are epoch milliseconds, never array indexes.
  if (typeof value !== "number" && !/^\d{4}-\d{2}-\d{2}/.test(String(value || ""))) return null;
  const time = typeof value === "number" ? value : Date.parse(value);
  return Number.isFinite(time) ? Math.floor(time / 86400000) : null;
}

function finiteValue(value) {
  return (typeof value === "number" || (typeof value === "string" && value.trim() !== ""))
    && Number.isFinite(Number(value));
}

function historyEnd(asOf) {
  const time = typeof asOf === "number" ? asOf : Date.parse(asOf);
  return /^\d{4}-\d{2}-\d{2}$/.test(String(asOf)) ? time + 86400000 - 1 : time;
}

export function historyCoverage(chart, asOf) {
  const end = historyEnd(asOf);
  const observations = (chart?.labels || []).flatMap((label, index) => {
    const day = utcDay(label);
    const time = typeof label === "number" ? label : Date.parse(label);
    if (day === null || (Number.isFinite(end) && time > end)
      || !(chart.datasets || []).some((series) => finiteValue(series.data?.[index]))) return [];
    return [{ label, day, time }];
  }).sort((a, b) => a.time - b.time);
  return {
    observations,
    start: observations[0]?.label ?? null,
    end: observations.at(-1)?.label ?? null,
    points: observations.length,
  };
}

export function historyWindowState(chart, { selected = "all", asOf } = {}) {
  const coverage = historyCoverage(chart, asOf);
  const end = utcDay(asOf);
  const seen = new Set();
  const values = ["30D", "90D", "180D", "365D"].filter((window) => {
    if (end === null) return false;
    const start = end - Number(window.slice(0, -1)) + 1;
    // Both UTC boundary dates need actual readings. A distant old point plus
    // a few recent readings must not unlock months of supposedly usable history.
    // Internal gaps stay untouched; this does not claim daily completeness.
    const inside = coverage.observations.filter((point) => point.day >= start);
    const identity = JSON.stringify(inside.map((point) => point.time));
    if (inside[0]?.day !== start || inside.at(-1)?.day !== end
      || !coverage.observations.some((point) => point.day < start)
      || inside.length < 2 || seen.has(identity)) return false;
    seen.add(identity);
    return true;
  });
  values.push("all");
  return { ...coverage, values, selected: values.includes(selected) ? selected : "all" };
}

export function historyRangeLabel(coverage) {
  if (!coverage.points) return "";
  const clock = (value) => {
    if (/^\d{4}-\d{2}-\d{2}$/.test(String(value))) return String(value);
    return new Date(value).toISOString().slice(0, 16).replace("T", " ");
  };
  const start = clock(coverage.start), end = clock(coverage.end);
  return `${start}${start === end ? "" : ` 至 ${end}`} UTC`;
}

export function projectBtcChart(chart, { window, asOf, strikeRangePct, spotPrice, trimEmptyEdges = false } = {}) {
  if (!chart) return chart;
  const labels = chart.labels || [];
  let indices = labels.map((_, i) => i);
  if (window === "all" && utcDay(asOf) !== null) {
    indices = indices.filter((i) => utcDay(labels[i]) !== null
      && (typeof labels[i] === "number" ? labels[i] : Date.parse(labels[i])) <= historyEnd(asOf));
  }
  if (window && /^\d+D$/.test(window)) {
    const end = utcDay(asOf);
    const days = Number(window.slice(0, -1));
    if (end !== null && days > 0) {
      indices = indices.filter((i) => {
        const day = utcDay(labels[i]);
        return day !== null && day >= end - days + 1 && day <= end
          && (typeof labels[i] === "number" ? labels[i] : Date.parse(labels[i])) <= historyEnd(asOf);
      });
    }
  }
  if (strikeRangePct && strikeRangePct !== "all") {
    const spot = Number(spotPrice), range = Number(strikeRangePct) / 100;
    if (Number.isFinite(spot) && spot > 0 && Number.isFinite(range) && range >= 0) {
      indices = indices.filter((i) => {
        const strike = Number(labels[i]);
        return Number.isFinite(strike) && Math.abs(strike - spot) / spot <= range + 1e-12;
      });
    }
  }
  if (trimEmptyEdges) {
    const observed = (index) => (chart.datasets || []).some((dataset) => finiteValue(dataset.data?.[index]));
    const first = indices.findIndex(observed);
    let last = indices.length - 1;
    while (last >= 0 && !observed(indices[last])) last -= 1;
    // Only trim outside the observed window. Interior holes must remain holes.
    indices = first < 0 ? [] : indices.slice(first, last + 1);
  }
  return {
    ...chart,
    labels: indices.map((i) => labels[i]),
    datasets: (chart.datasets || []).map((dataset) => ({
      ...dataset, data: indices.map((i) => dataset.data?.[i] ?? null),
      ...(Array.isArray(dataset.observed_at)
        ? { observed_at: indices.map((i) => dataset.observed_at[i] ?? null) } : {}),
    })),
    metadata: { ...chart.metadata, ...(window ? { actual_window: window } : {}), data_points: indices.length },
  };
}
