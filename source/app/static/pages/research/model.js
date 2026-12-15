const researchProfiles = {
  "ema-vegas-confirmation-v1": {price: "crypto-price-v1", periods: [30,60,120]},
  "ema-vegas-confirmation-v2": {price: "crypto-price-v2", periods: [30,60,90]},
  "ema-vegas-arrangement-v3": {price: "crypto-price-v2", periods: [30,60,90], arrangement: true},
  "ema-vegas-arrangement-v4": {price: "crypto-price-v3", periods: [6,24,52], arrangement: true},
};
export function researchProfile(system) { return researchProfiles[system?.formula_version]; }
export const ASSETS = ["BTC", "ETH", "HYPE", "OKB"];
export const PHASES = {
  queued: "等待任务", starting: "任务启动", reading_published: "读取发布版本",
  retrieving_history: "获取历史行情", calculating_closed_bars: "计算收盘证据",
  publishing_snapshot: "发布研究结果", published: "已发布", completed: "已完成",
  failed: "本次更新未成功", cancelled: "更新已中断", interrupted: "更新已中断",
};
export const MATURITY = { ready: "周期完整 · 初值影响已衰减", warming: "周期完整 · 初值影响未充分衰减", immature: "周期不足", missing: "证据不足" };
export function priceView(state, asset = state.asset, timeframe = state.timeframe) {
  return state.data?.prices?.find((item) => item.series.asset === asset && item.series.timeframe === timeframe
    && item.series.product === state.product && (!item.snapshot || ["asset", "product", "timeframe"].every((key) => item.snapshot.analysis?.series?.[key] === item.series[key])));
}
export function trendLabel(view) {
  if (!view?.snapshot) return view?.status === "building" ? "正在获取证据" : "行情证据不足";
  return directionLabel(view.snapshot.analysis.trend);
}
export function directionLabel(value) { return {bullish_alignment:"多头排列",bearish_alignment:"空头排列",mixed:"均线纠缠",conflict:"双系统方向冲突",unavailable:"均线历史不足"}[value] || "证据不足"; }
// Stable per-timeframe readers, also used by the frozen VEGAS contract checks.
// v1/v2 keep their historical gates; v3 confirms arrangement, not entry.
export function confirmedTrend(view) { return view?.trend_systems?.confirmed ? view.trend_systems.combined_direction : "unavailable"; }
export function observedTrend(view) { const s = view?.trend_systems; return (s?.formula_version === "ema-vegas-confirmation-v2" || researchProfile(s)?.arrangement) && ["ready","warming"].includes(s.ema_maturity) && ["ready","warming"].includes(s.vegas_maturity) ? s.combined_direction : confirmedTrend(view); }
export function vegasFilter(view) { const s = view?.trend_systems; return !(s?.formula_version === "ema-vegas-confirmation-v2" || researchProfile(s)?.arrangement) ? "" : s.vegas_direction === "bullish_alignment" ? "不看空" : s.vegas_direction === "bearish_alignment" ? "不看多" : s.vegas_direction === "unavailable" ? "通道历史不足，方向过滤待核验" : "排列过渡，不生成方向许可"; }
export function vegasLabel(value) { return {bullish_alignment:"多头排列",bearish_alignment:"空头排列",mixed:"通道纠缠 / 过渡",unavailable:"通道历史不足"}[value] || "通道待核验"; }
export function systemsLabel(view) {
  const s = view?.trend_systems;
  if (!view?.snapshot) return trendLabel(view);
  if (!s) return `${trendLabel(view)}；VEGAS 待核验`;
  const legacy = s.formula_version === "ema-vegas-confirmation-v1";
  const profile = researchProfile(s);
  if (!profile) return "均线参数待核验";
  const current = profile.arrangement, fast = profile.periods[0];
  const maturity = [s.ema_maturity,s.vegas_maturity].some(m=>["immature","missing"].includes(m)) ? "（周期不足）" : !current && [s.ema_maturity,s.vegas_maturity].includes("warming") ? "（仍在预热，排列可观察）" : "";
  const position = current ? ({above:`；价格在 EMA${fast} 上方`,below:`；价格在 EMA${fast} 下方`,at:`；价格等于 EMA${fast}`})[s[`price_vs_ema${fast}`]] || "" : "";
  return `EMA ${profile.periods.join("/")} ${directionLabel(s.ema_direction)} · VEGAS${legacy ? "" : "（EMA12 判定）"} ${vegasLabel(s.vegas_direction)}${maturity}${legacy ? " · 旧参数，待刷新" : ` · ${vegasFilter(view)}`}${position}`;
}
export function number(value, digits = 2) {
  if (value === null || value === undefined || value === "") return "待核验";
  const parsed = Number(value);
  return Number.isFinite(parsed) ? new Intl.NumberFormat("zh-CN", { maximumFractionDigits: digits }).format(parsed) : "待核验";
}
export function compact(value) {
  if (value === null || value === undefined || value === "") return "待核验";
  const parsed = Number(value);
  return Number.isFinite(parsed) ? new Intl.NumberFormat("zh-CN", { notation: "compact", maximumFractionDigits: 2 }).format(parsed) : "待核验";
}
export function utc(value) {
  if (value === null || value === undefined || value === "") return "时间待核验";
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date.toISOString().slice(0, 16).replace("T", " ") : "时间待核验";
}
export function stale(view) { return ["stale", "stale_revalidating"].includes(view?.status); }
