import { formatChartValue } from "../ui/charts.js";

export function hasHistoryContract(chart) {
  return chart?.metadata?.history_contract?.version === "btc-history-view.v1";
}

export function historyAsOf(chart, fallback) {
  const native = chart?.metadata?.history_contract?.window_as_of;
  if (native) return native;
  // Mixed old/native daily caches still end at a closed UTC day, not today.
  const labels = chart?.labels || [];
  if (hasHistoryContract(chart) && labels.length
    && labels.every(label => /^\d{4}-\d{2}-\d{2}$/.test(String(label)))) {
    const last = [...labels].sort().at(-1);
    if (!fallback || Date.parse(last) <= Date.parse(fallback)) return last;
  }
  return fallback;
}

export function leverageAvailability(chart) {
  const finite = series => (series?.data || []).some(value => value !== null && value !== undefined
    && value !== "" && typeof value !== "boolean" && Number.isFinite(Number(value)));
  const series = chart?.datasets || [];
  return {
    oi: series.some(item => item.label === "聚合 OI" && finite(item)),
    funding: series.some(item => ["Funding Rate", "Funding Z"].includes(item.label) && finite(item)),
    rawFunding: series.some(item => item.label === "Funding Rate" && finite(item)),
  };
}

export function fundingRateLabel(value) {
  return `${(Number(value) * 100).toFixed(4)}%`;
}

export function historyChartOptions(chart, labels, axes = {}) {
  if (!hasHistoryContract(chart)) return {};
  const dateOnly = chart.metadata.history_contract.bucket_precision === "date";
  const scales = dateOnly ? {
    x: { ticks: { callback(value) { return String(labels[value] || "").slice(5, 10); } } },
  } : {};
  const number = (value) => Number(value).toLocaleString("en-US", { maximumFractionDigits: 2 });
  if (chart.metadata.history_contract.quote_currency === "USDT") {
    if (axes.y_price) scales.y_price = { ticks: { callback: number } };
    if (axes.y_oi) scales.y_oi = { ticks: { callback(value) {
      const abs = Math.abs(Number(value));
      return abs >= 1e9 ? `${number(value / 1e9)}B`
        : abs >= 1e6 ? `${number(value / 1e6)}M` : number(value);
    } } };
  }
  if (axes.y_funding_rate) scales.y_funding_rate = {
    ticks: { callback: fundingRateLabel }, title: { display: true, text: "日均结算费率" },
  };
  return {
    scales,
    plugins: { tooltip: { callbacks: {
      title(items) { return String(items?.[0]?.label || ""); },
      label(context) {
        const dataset = context.dataset, value = context.parsed.y;
        const shown = dataset.yAxisID === "y_funding_rate" ? fundingRateLabel(value) : dataset.unit === "USDT"
          ? `${Number(value).toLocaleString("en-US", { maximumFractionDigits: 2 })} USDT`
          : formatChartValue(value, dataset.valueFormat || "raw");
        return `${dataset.label}: ${shown}`;
      },
      afterLabel(context) {
        const raw = context.dataset.observedAt?.[context.dataIndex];
        const date = raw && new Date(raw);
        if (!date || Number.isNaN(date.getTime())) return "";
        return `${new Intl.DateTimeFormat("sv-SE", {
          timeZone: "UTC", year: "numeric", month: "2-digit", day: "2-digit",
          hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
        }).format(date)} UTC`;
      },
    } } },
  };
}
