import { readAnalysisEvidence } from "../analysis.js?v=workspace-gate-20261213";
import { primaryStructure, currentStructureView, reversalFrames, shortClassicWindow } from "../structureReading.js";

export const TIMEFRAME = { weekly: "1w", daily: "1d", h4: "4h" };
const DURATION = { "1w": 604800000, "1d": 86400000, "4h": 14400000 };
const BIAS = { bullish: "偏多", bearish: "偏空", weak_bullish: "弱偏多", weak_bearish: "弱偏空", neutral: "中性", uncertain: "结构分歧", no_clear_structure: "无清晰结构", unavailable: "待确认" };

export function referenceUrls(instrument, horizon) {
  const timeframe = TIMEFRAME[horizon] || "1d";
  const query = new URLSearchParams({ instrument_id: instrument, timeframe });
  const urls = {
    analysis: `/api/v1/analysis/bundle?${query}`,
    structure: `/api/v1/structure/tab/bundle?${query}&include_geometry=true`,
    dailySma: null,
  };
  // CONTRACTS 行 29/704：「周／日 MA50/200 为日线 SMA」「周线页面引用日SMA50，
  // 且输入相同时必须共享日线的对应观测」。非日线周期要显示 SMA，必须引用**日线**
  // 序列，不能用本周期收盘自己算（那是"50 周均线"，另一个指标）。
  if (timeframe !== "1d") {
    urls.dailySma = `/api/v1/analysis/bundle?${new URLSearchParams({
      instrument_id: instrument,
      timeframe: "1d",
    })}`;
  }
  return urls;
}

function okxDaily(instrument, timeframe) {
  return timeframe === "1d" && ["xqqq-usdt", "xaut-usdt"].includes(instrument);
}

// A single publication can span gaps, but it must never splice UTC and OKX
// native bars, different sources, repeated timestamps or different markets.
function validRows(rows, instrument, timeframe) {
  const daily = okxDaily(instrument, timeframe);
  let previous = -Infinity;
  let phase;
  return Array.isArray(rows) && rows.every((row) => {
    if (row?.instrument_id !== instrument || row.timeframe !== timeframe || row.source !== rows[0].source) return false;
    const stamp = Date.parse(row.ts_open);
    if (!(stamp > previous)) return false;
    previous = stamp;
    if (!daily) return true;
    phase ??= stamp % DURATION["1d"];
    return (phase === 0 || phase === 16 * 3600000) && stamp % DURATION["1d"] === phase;
  });
}

function validScope(bundle, kind, instrument, timeframe) {
  if (!bundle || (bundle.instrument_id != null && bundle.instrument_id !== instrument) ||
      (bundle.timeframe != null && bundle.timeframe !== timeframe)) return false;
  const identity = kind === "structure" ? bundle.snapshot || bundle.candles?.[0] : bundle;
  return identity?.instrument_id === instrument && identity.timeframe === timeframe &&
    validRows(bundle.candles ?? [], instrument, timeframe);
}

function nativeDay(bundle) {
  const row = bundle?.candles?.[0];
  return Boolean(row && okxDaily(row.instrument_id, row.timeframe) &&
    Date.parse(row.ts_open) % DURATION["1d"] === 16 * 3600000);
}

function checkedStructure(bundle, instrument, timeframe) {
  const higher = bundle?.higher_timeframe;
  if (!higher) return bundle;
  // The API mirrors the parent task at the top level when the child has
  // no job. A hidden parent's failure must not mark a fresh child stale.
  const childOnly = () => ({
    ...bundle,
    higher_timeframe: null,
    refresh_task_key: bundle.refresh_task_key === higher.refresh_task_key ? null : bundle.refresh_task_key,
  });
  // The independently labelled 16:00 UTC comparison must stay on that day.
  // A parent would silently replace the preview's daily candles and reading.
  if (nativeDay(bundle)) return childOnly();
  const parent = { "4h": "1d", "1d": "1w", "1w": "30d" }[timeframe];
  const normalize = (tf) => tf === "1M" ? "30d" : tf;
  const snapshot = higher.snapshot;
  const rows = higher.candles ?? [];
  if (normalize(higher.timeframe) !== parent ||
      (snapshot && (snapshot.instrument_id !== instrument || normalize(snapshot.timeframe) !== parent)) ||
      (higher.instrument_id != null && higher.instrument_id !== instrument) ||
      !validRows(rows, instrument, rows[0]?.timeframe ?? parent) ||
      (rows.length && normalize(rows[0].timeframe) !== parent) ||
      (higher.status === "active" && rows.length < 2) || nativeDay(higher)) {
    return childOnly();
  }
  return bundle;
}

function stale(bundle) {
  return bundle.is_stale || ["stale", "expired", "due", "lagging"].includes(bundle.freshness_state) || bundle.cache_state === "stale";
}

export function hasPublishedChart(reference) {
  const bundle = reference?.bundle;
  return Boolean(bundle?.snapshot && bundle.candles?.length >= 2 && !nativeDay(bundle));
}

export function collectReferences(results, { instrument, horizon, previous = {} }) {
  const timeframe = TIMEFRAME[horizon];
  const output = {};
  for (const kind of ["analysis", "structure"]) {
    const result = results[kind];
    const received = result?.status === "fulfilled" ? result.value : null;
    const structure = kind === "structure";
    const valid = validScope(received, kind, instrument, timeframe);
    // Structure warming receipts can be anonymous until the first bar arrives.
    const cold = structure && received && !received.snapshot && !received.candles?.length &&
      (received.instrument_id ?? instrument) === instrument && (received.timeframe ?? timeframe) === timeframe;
    const incoming = valid || cold ? (structure ? checkedStructure(received, instrument, timeframe) : received) : null;
    const old = previous[kind]?.bundle;
    const oldValid = old?.candles?.length && (!structure || (old.snapshot && old.candles.length >= 2)) &&
      validScope(old, kind, instrument, timeframe);
    const complete = valid && (structure ? Boolean(incoming.snapshot && incoming.candles.length >= 2) : Boolean(incoming.candles?.length));
    // Native daily references are useful on their own, but must never displace
    // an already published UTC workspace window, even if they arrive later.
    const retain = oldValid && (!complete || (nativeDay(incoming) && !nativeDay(old)));
    const bundle = retain ? old : valid ? incoming : null;
    // A fresh child can display a previous publication of its parent. Only
    // inherit that age when the parent actually supplies the chart.
    const oldParent = structure && bundle?.higher_timeframe?.is_stale && currentStructureView(bundle).expanded;
    const state = retain || oldParent ? "stale"
      : !complete ? (result?.status === "rejected" ? "failed" : "missing")
        : stale(bundle) ? "stale" : "ready";
    output[kind] = { bundle, state, nativeDay: nativeDay(bundle),
      taskKey: incoming?.refresh_task_key || null,
      higherTaskKey: incoming?.higher_timeframe?.refresh_task_key || null };
  }
  // 日线 SMA 引用（仅非日线周期请求）。只接受**同标的 + 1d 身份**的响应，
  // 且必须带 sma_50/sma_200 序列；否则置 null，由页面如实标缺口。
  const dailyResult = results.dailySma;
  const dailyBundle = dailyResult?.status === "fulfilled" ? dailyResult.value : null;
  if (timeframe !== "1d" && dailyResult) {
    const core = dailyBundle?.core_indicator_series || {};
    const usable = dailyBundle && dailyBundle.instrument_id === instrument &&
      String(dailyBundle.timeframe || "1d") === "1d" && dailyBundle.candles?.length &&
      validScope(dailyBundle, "analysis", instrument, "1d") && !nativeDay(dailyBundle) &&
      (core.sma_50 || core.sma_200);
    const old = previous.dailySma?.bundle;
    const fallback = validScope(old, "analysis", instrument, "1d") && !nativeDay(old) ? old : null;
    // A cold daily bundle can carry a job before either series is available.
    output.dailySma = {
      bundle: usable ? dailyBundle : fallback,
      nativeDay: nativeDay(dailyBundle),
      state: usable ? (stale(dailyBundle) ? "stale" : "ready")
        : fallback ? "stale" : dailyResult.status === "rejected" ? "failed" : "missing",
      taskKey: validScope(dailyBundle, "analysis", instrument, "1d")
        ? dailyBundle.refresh_task_key || null : null,
    };
  }
  return output;
}

export function technicalReading(reference, now = Date.now()) {
  const bundle = reference?.bundle;
  if (!bundle) return [];
  const duration = DURATION[bundle.timeframe];
  // Reuse the indicator page's calculation and interpretation, while excluding
  // its forming-bar fallback from the workspace's closed observations.
  let candles = (bundle.candles || []).filter((row) => Date.parse(row.ts_open) + duration <= now);
  let start = 0;
  for (let i = 1; i < candles.length; i += 1) {
    if (Date.parse(candles[i].ts_open) - Date.parse(candles[i - 1].ts_open) !== duration || candles[i].source !== candles[i - 1].source) start = i;
  }
  candles = candles.slice(start);
  const sameWindow = candles.length === bundle.candles.length;
  // 日线 SMA 引用（非日线周期才有）：把日线 core 的 sma_50/sma_200 挂到
  // `_daily_sma`，由 analysis.js 的 smaIdentity 决定用不用。
  //
  // 为什么不能直接塞进本周期 core：core 序列与 candles 必须等长，把日线序列塞进去
  // 会被当成本周期序列参与图表与数值。这里只做**只读引用**，身份由 smaBasis 标出。
  const dailyBundle = reference?.dailySma?.bundle;
  const dailyCore = dailyBundle?.core_indicator_series || null;
  // 除了均线序列，还要带上**日线收盘**与其时点：引用日均线时比较对象必须换成
  // 日收盘（Codex 反例：日均线 100、日收盘 90、周收盘 110）。
  const rows = dailyBundle?.candles || [];
  const count = rows.findIndex((row) => Date.parse(row.ts_open) + DURATION["1d"] > now);
  const closed = count < 0 ? rows.length : count;
  const lastDaily = rows[closed - 1];
  // Slice the level and its comparison close together. A forming bar must
  // never move a closed weekly reading, even when the daily source is ahead.
  const aligned = (series) => Array.isArray(series) && series.length === rows.length
    ? series.slice(0, closed) : null;
  const sma50 = aligned(dailyCore?.sma_50);
  const sma200 = aligned(dailyCore?.sma_200);
  const dailySma = lastDaily && (sma50 || sma200) ? {
    sma_50: sma50, sma_200: sma200, timeframe: "1d",
    close: lastDaily.close == null ? null : Number(lastDaily.close),
    close_at: String(lastDaily.ts_open).slice(0, 10),
  } : null;
  return readAnalysisEvidence({ ...bundle, candles,
    core_indicator_series: sameWindow ? bundle.core_indicator_series : {},
    secondary_indicator_series: sameWindow ? bundle.secondary_indicator_series : {},
    ...(dailySma ? { _daily_sma: dailySma } : {}),
  }, { includeCharts: true });
}

export function structureReading(reference) {
  const view = currentStructureView(reference?.bundle);
  const snapshot = view.snapshot;
  if (!snapshot) return { primary: null, cards: [], levels: [] };
  const primary = primaryStructure(snapshot);
  const frame = !primary && reversalFrames(reference.bundle).find((item) => item.timeframe === snapshot.timeframe);
  const reversals = (frame?.rows || []).map((row) => {
    const top = row.pattern_type === "double_top";
    const stage = row.stage === "confirmed" ? "颈线已确认" : row.stage === "testing_second_extreme"
      ? (top ? "第二峰试探中，尚未确认" : "第二底试探中，尚未确认") : "等待颈线确认";
    const name = row.display_name || (top ? "M 顶" : "W 底");
    return { row, name, label: `${frame.period} ${name} · ${stage}` };
  });
  const cards = [];
  for (const key of ["swing", "classic", "profile"]) {
    const system = (snapshot.systems || []).find((item) => item.system === key);
    if (key === "classic" && snapshot.classic_patterns) {
      if (reversals.length) {
        for (const item of reversals) cards.push({ key, title: item.label, state: "", reasons: [] });
        continue;
      }
      const short = shortClassicWindow(snapshot, view.candles);
      if (short) {
        cards.push({ key, title: short.title, state: short.state, reasons: short.reasons, tone: "neutral" });
        continue;
      }
      cards.push({ key, title: primary?.display_name || "暂无清晰形态",
        state: primary?.explanation?.status_text || "未形成主图形态",
        reasons: primary?.explanation?.evidence || [],
        summary: primary?.explanation?.summary || "", tone: primary?.direction_bias || "neutral" });
    } else if (system) {
      cards.push({ key, title: { swing: "摆动结构", profile: "成交量轮廓", classic: "经典形态" }[key],
        state: BIAS[system.direction || system.bias] || "待确认",
        reasons: (system.top_reasons || system.drivers_json || []).slice(0, 3),
        tone: system.direction || system.bias || "neutral" });
    }
  }
  const active = primary && !["invalidated", "expired"].includes(primary.status);
  const levels = active ? (primary.explanation?.key_levels || []).map((item) => ({ label: item.label, price: item.value })) : [];
  for (const card of cards) {
    card.reasons = card.reasons.filter((reason) => !/仅供|不构成|不代表|并非逐价真实成交|不等于突破确认/.test(String(reason)));
  }
  for (const { row, name } of reversals) {
    if (row.levels?.neckline != null) levels.push({ label: `${name}颈线`, price: row.levels.neckline });
  }
  return { primary, cards, levels, view, reversals };
}

export function referenceChartSelection(selection) {
  const reference = selection.references?.structure;
  const bundle = reference?.bundle;
  if (!hasPublishedChart(reference)) {
    // Choose one closed, renderable window. Never borrow levels or geometry
    // from another window, even if the last timestamps happen to coincide.
    const candidates = [
      ["structure_bundle", bundle],
      ["analysis_bundle", selection.references?.analysis?.bundle],
    ];
    const now = Date.now();
    let chosen;
    for (const [source, item] of candidates) {
      if (!item || nativeDay(item)) continue;
      const candles = (item.candles || []).filter((row) => Date.parse(row.ts_open) + DURATION[row.timeframe] <= now);
      if (candles.length < 2) continue;
      const end = Date.parse(candles.at(-1).ts_open);
      if (!chosen || end > chosen.end) chosen = { source, candles, end };
    }
    const candles = chosen?.candles;
    return { ...selection, plan: null, activeRow: null, priceReference: null,
      chartWindowOrigin: "fallback", chartWindowSource: chosen?.source || "workspace",
      chartWindowHasStructureGeometry: false, structureOverlays: [],
      priceCandles: candles || [],
      observations: candles ? candles.map((row) => ({ value: row.close, event_time: row.ts_open })) : selection.observations,
    };
  }
  return publishedChart(selection, reference);
}

// The reference thumbnail can show the separately labelled OKX day with its
// own paired candles. Its levels and window never feed the UTC workspace.
export function structurePreviewSelection(selection) {
  const reference = selection.references?.structure;
  if (!reference?.nativeDay) return referenceChartSelection(selection);
  if (!reference.bundle?.snapshot || reference.bundle.candles?.length < 2) return {};
  return { ...publishedChart(selection, reference), priceReference: null };
}

function publishedChart(selection, reference) {
  const reading = structureReading(reference);
  // Geometry belongs to these exact published candles, never to the workspace's
  // independently refreshed price window or a differently sized indicator set.
  const { candles, snapshot, expanded } = reading.view;
  const observations = candles.map((row) => ({ value: row.close, event_time: row.ts_open }));
  const primary = reading.primary;
  const active = primary && !["invalidated", "expired"].includes(primary.status);
  const overlays = [];
  for (const { row } of reading.reversals) {
    if (row.anchors?.length >= 2) overlays.push({ kind: "boundary", points: row.anchors });
  }
  if (active) {
    if (primary.region?.polygon_points?.length) overlays.push({ kind: "region", points: primary.region.polygon_points });
    for (const line of primary.lines || []) overlays.push({ kind: "boundary", points: line.points || [] });
  }
  for (const item of snapshot.geometry || []) {
    if (item.system === "swing" && item.visible !== false && /backbone|zigzag/.test(item.meta_json?.role || item.kind || "")) {
      overlays.push({ kind: "swing", points: item.points_json || [] });
    }
  }
  const label = primary ? [expanded && snapshot.timeframe, primary.display_name, primary.explanation?.status_text].filter(Boolean).join(" · ")
    : reading.reversals.map((item) => item.label).join("；") || "摆动结构";
  const previous = reference.state === "stale" || (expanded && reference.bundle.higher_timeframe?.is_stale);
  return { ...selection, observations, plan: null, activeRow: null,
    chartWindowOrigin: "structure_published",
    chartWindowSource: "structure_bundle",
    chartWindowHasStructureGeometry: true,
    priceReference: { levels: reading.levels }, structureOverlays: overlays,
    priceCandles: candles,
    chartLabel: previous ? `上次发布 · ${label}` : label,
  };
}
