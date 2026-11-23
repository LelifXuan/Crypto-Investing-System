import { readAnalysisEvidence } from "../analysis.js?v=workspace-daily-sma-20261121";
import { primaryStructure } from "../structureReading.js";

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

function validScope(bundle, kind, instrument, timeframe) {
  const identity = kind === "structure" ? bundle?.snapshot || bundle?.candles?.[0] : bundle;
  if (!identity || identity.instrument_id !== instrument || identity.timeframe !== timeframe) return false;
  return (bundle.candles || []).every((candle) => candle.instrument_id === instrument && candle.timeframe === timeframe);
}

export function collectReferences(results, { instrument, horizon, previous = {} }) {
  const timeframe = TIMEFRAME[horizon];
  const output = {};
  for (const kind of ["analysis", "structure"]) {
    const result = results[kind];
    let bundle = result?.status === "fulfilled" ? result.value : null;
    const valid = validScope(bundle, kind, instrument, timeframe);
    const old = previous[kind];
    const oldValid = old?.bundle && validScope(old.bundle, kind, instrument, timeframe) &&
      (kind === "analysis" || old.bundle.snapshot);
    // A missing/newly warming response must not erase a complete prior reading.
    const complete = valid && (kind === "structure" ? Boolean(bundle.snapshot) : Boolean(bundle.candles?.length));
    if (!complete && oldValid) bundle = old.bundle;
    else if (!valid) bundle = null;
    const state = !complete && oldValid ? "stale"
      : !complete ? (result?.status === "rejected" ? "failed" : "missing")
        : bundle.is_stale || ["stale", "expired", "due", "lagging"].includes(bundle.freshness_state) || bundle.cache_state === "stale" ? "stale" : "ready";
    output[kind] = { bundle, state, taskKey: result?.status === "fulfilled" ? result.value.refresh_task_key || null : null };
  }
  // 日线 SMA 引用（仅非日线周期请求）。只接受**同标的 + 1d 身份**的响应，
  // 且必须带 sma_50/sma_200 序列；否则置 null，由页面如实标缺口。
  const dailyResult = results.dailySma;
  const dailyBundle = dailyResult?.status === "fulfilled" ? dailyResult.value : null;
  const dailyValid = Boolean(
    dailyBundle &&
      dailyBundle.instrument_id === instrument &&
      String(dailyBundle.timeframe || "1d") === "1d" &&
      (dailyBundle.candles || []).length,
  );
  if (timeframe !== "1d" && dailyValid) {
    const core = dailyBundle.core_indicator_series || {};
    if (core.sma_50 || core.sma_200) {
      output.dailySma = {
        bundle: dailyBundle,
        state: dailyResult.status === "fulfilled" ? "ready" : "missing",
        taskKey: dailyBundle.refresh_task_key || null,
      };
    }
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
  const dailyClosed = (dailyBundle?.candles || []).map((row) => ({
    close: Number(row.close),
    ts_open: row.ts_open,
  }));
  const lastDaily = dailyClosed.length ? dailyClosed.at(-1) : null;
  const dailySma =
    dailyCore && (dailyCore.sma_50 || dailyCore.sma_200)
      ? {
          sma_50: dailyCore.sma_50,
          sma_200: dailyCore.sma_200,
          timeframe: "1d",
          close: lastDaily ? lastDaily.close : null,
          close_at: lastDaily ? String(lastDaily.ts_open || "").slice(0, 10) : null,
        }
      : null;
  return readAnalysisEvidence({ ...bundle, candles,
    core_indicator_series: sameWindow ? bundle.core_indicator_series : {},
    secondary_indicator_series: sameWindow ? bundle.secondary_indicator_series : {},
    ...(dailySma ? { _daily_sma: dailySma } : {}),
  }, { includeCharts: true });
}

export function structureReading(reference) {
  const snapshot = reference?.bundle?.snapshot;
  if (!snapshot) return { primary: null, cards: [], levels: [] };
  const primary = primaryStructure(snapshot);
  const cards = [];
  for (const key of ["swing", "classic", "profile"]) {
    const system = (snapshot.systems || []).find((item) => item.system === key);
    if (key === "classic" && snapshot.classic_patterns) {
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
  return { primary, cards, levels };
}

export function referenceChartSelection(selection) {
  const reference = selection.references?.structure;
  const bundle = reference?.bundle;
  if (!bundle?.snapshot || !bundle.candles?.length) {
    // A warming/failed structure must not discard the OHLC already returned
    // by either source. Select one exact-scope window; never splice sources.
    const candidates = [bundle, selection.references?.analysis?.bundle]
      .map((item) => item && ({ ...item, candles: (item.candles || []).filter((row) =>
        Date.parse(row.ts_open) + DURATION[row.timeframe] <= Date.now()) }))
      .filter((item) => item?.candles?.length)
      .sort((a, b) => Date.parse(b.candles.at(-1).ts_open) - Date.parse(a.candles.at(-1).ts_open));
    const chosen = candidates[0];
    const candles = chosen?.candles;
    // 2026-11-21（Codex 复核 T02）：回退窗口**不是**结构发布配对的那份 K 线，
    // 却曾被下游按"结构发布配对"描述，读者无法判断图上的价位属于谁。这里显式
    // 标注来源与身份，由 view 层据此写文案。
    const origin = chosen && chosen === bundle ? "analysis_bundle" : (chosen ? "analysis_bundle" : null);
    const hasGeometry = Boolean(bundle?.snapshot && bundle.candles?.length);
    return { ...selection, priceReference: null, chartWindowOrigin: "fallback",
      chartWindowSource: origin,
      chartWindowHasStructureGeometry: hasGeometry,
      structureOverlays: [],
      ...(candles ? { priceCandles: candles, observations: candles.map((row) => ({ value: row.close, event_time: row.ts_open })) } : {}),
    };
  }
  const reading = structureReading(reference);
  // Geometry belongs to these exact published candles, never to the workspace's
  // independently refreshed price window or a differently sized indicator set.
  const observations = bundle.candles.map((row) => ({ value: row.close, event_time: row.ts_open }));
  const primary = reading.primary;
  const active = primary && !["invalidated", "expired"].includes(primary.status);
  const overlays = [];
  if (active) {
    if (primary.region?.polygon_points?.length) overlays.push({ kind: "region", points: primary.region.polygon_points });
    for (const line of primary.lines || []) overlays.push({ kind: "boundary", points: line.points || [] });
  }
  for (const item of bundle.snapshot.geometry || []) {
    if (item.system === "swing" && item.visible !== false && /backbone|zigzag/.test(item.meta_json?.role || item.kind || "")) {
      overlays.push({ kind: "swing", points: item.points_json || [] });
    }
  }
  return { ...selection, observations, plan: null, activeRow: null,
    chartWindowOrigin: "structure_published",
    chartWindowSource: bundle.timeframe ? "structure_bundle" : null,
    chartWindowHasStructureGeometry: true,
    priceReference: { levels: reading.levels }, structureOverlays: overlays,
    priceCandles: bundle.candles,
    chartLabel: primary ? [primary.display_name, primary.explanation?.status_text].filter(Boolean).join(" · ") : "摆动结构",
  };
}
