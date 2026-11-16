import { formatChartValue } from "../ui/charts.js";

export function hasHistoryContract(chart) {
  return chart?.metadata?.history_contract?.version === "btc-history-view.v1";
}

export function historyAsOf(chart, fallback) {
  return chart?.metadata?.history_contract?.window_as_of || fallback;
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
  return {
    scales,
    plugins: { tooltip: { callbacks: {
      title(items) { return String(items?.[0]?.label || ""); },
      label(context) {
        const dataset = context.dataset, value = context.parsed.y;
        const shown = dataset.unit === "USDT"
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
