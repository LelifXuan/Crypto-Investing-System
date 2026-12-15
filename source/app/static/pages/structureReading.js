// Shared selection of the server-screened primary shape. No detector runs here.
export function classicPatternCandidates(classicPatterns) {
  if (!classicPatterns || !["classic-pattern-region-v1", "classic-pattern-region-v2"].includes(classicPatterns.version)) return [];
  return [classicPatterns.primary, ...(classicPatterns.candidates || [])].filter(Boolean);
}

export function primaryStructure(snapshot) {
  return classicPatternCandidates(snapshot?.classic_patterns)
    .find((item) => item.display_role === "primary" && item.renderable !== false) || null;
}

// A bundle can describe an earlier confirmed break even when the detector now
// calls the same shape forming. Project its fixed levels for both chart pages.
export function structureSnapshotWithProgress(bundle) {
  const snapshot = bundle?.snapshot;
  const primary = primaryStructure(snapshot);
  const progress = bundle?.target_progress;
  if (!primary?.id || progress?.pattern_id !== primary.id) return snapshot;
  const { confirmation_closed_at: confirmed, first_target_closed_at: first,
    second_target_closed_at: second, invalidated_closed_at: invalidated } = progress;
  if (invalidated || second) {
    // An older cached bundle may still publish the completed shape as primary.
    return { ...snapshot, classic_patterns: { ...snapshot.classic_patterns, primary: null, candidates: [] },
      active_items: (snapshot.active_items || []).filter((item) => item.system !== "classic"),
      overall: { ...snapshot.overall, text_decision: null } };
  }
  if (!(invalidated || second || first || confirmed)) return snapshot;

  const direction = primary.direction_bias;
  const confirmationLabel = direction === "bearish" ? "向下跌破已确认"
    : direction === "bullish" ? "向上突破已确认" : "突破已确认";
  const events = [[confirmed, confirmationLabel], [first, "第一止盈位已达"],
    [second, "第二止盈位已达"], [invalidated, "形态已失效"]].filter(([at]) => at);
  const statusText = events.at(-1)[1];
  const evidence = events.map(([at, label]) => `${at.slice(0, 16).replace("T", " ")} UTC 收盘确认：${label}。`);
  const explanation = primary.explanation || {};
  const frozen = progress.confirmed_levels || {};
  const levels = { ...primary.levels, ...frozen };
  const labels = { breakout_confirm: "突破确认位", breakdown_confirm: "跌破确认位", invalidation: "失效位",
    stop_loss: "止损位", take_profit_1: "第一止盈位", take_profit_2: "第二止盈位" };
  const keyLevels = Object.entries(labels).flatMap(([key, label]) => {
    const item = explanation.key_levels?.find((row) => row.key === key);
    const value = frozen[key] ?? item?.value ?? levels[key];
    if (value == null) return [];
    const reached = (key === "take_profit_1" && first) || (key === "take_profit_2" && second);
    return [{ key, label: (item?.label || label) + (reached ? "（已达）" : ""), value }];
  });
  const status = invalidated ? "invalidated" : direction === "bearish" ? "breakdown_confirmed"
    : direction === "bullish" ? "breakout_confirmed" : primary.status;
  const updated = { ...primary, levels, status, target_progress: progress, explanation: {
    ...explanation, status_text: statusText, evidence, summary: evidence.join(""),
    key_levels: keyLevels, tooltip: [primary.display_name, ...evidence].filter(Boolean).join("｜"),
  } };
  const patterns = snapshot.classic_patterns;
  return { ...snapshot, classic_patterns: { ...patterns,
    primary: patterns.primary === primary ? updated : patterns.primary,
    candidates: (patterns.candidates || []).map((item) => item === primary ? updated : item),
  } };
}

const PERIOD_NAMES = { "1h": "小时线", "4h": "4小时线", "1d": "日线", "1w": "周线", "30d": "月线", "1M": "月线" };

// Mirror structure/classic.py for empty region readings only. Reversals,
// swings and volume profiles are independently published on shorter windows.
const MIN_CLASSIC_CANDLES = 40;
export function shortClassicWindow(snapshot, candles) {
  const n = candles?.length;
  if (!snapshot || !n || n >= MIN_CLASSIC_CANDLES || primaryStructure(snapshot)) return null;
  const period = PERIOD_NAMES[snapshot.timeframe] || snapshot.timeframe;
  return {
    title: "样本不足",
    state: `已收盘 ${n} / ${MIN_CLASSIC_CANDLES} 根`,
    note: `${period}经典图形历史不足（已收盘 ${n} 根，至少需要 ${MIN_CLASSIC_CANDLES} 根）。`,
    reasons: ["矩形、三角形、楔形和通道待确认。M 顶和 W 底单独检查。"],
  };
}

// _scan in structure/reversals.py needs a left pivot plus two spaced
// anchors. This is a necessary condition only, never a local detector.
export function reversalMinimum(timeframe) {
  const lag = {"1h":4, "4h":3, "1d":3, "1w":2, "30d":2, "1M":2}[timeframe];
  return lag ? 3 * lag + 1 : null;
}

export function currentStructureView(bundle, { includeBands = false } = {}) {
  const snapshot = structureSnapshotWithProgress(bundle);
  const view = { snapshot, candles: bundle?.candles || [], search: "", history: "", expanded: false };
  if (!snapshot) return view;
  const history = shortClassicWindow(snapshot, view.candles);
  if (history) view.search = history.note;
  const oldPrimary = primaryStructure(bundle.snapshot);
  const retired = bundle.retired_pattern || (oldPrimary?.id && bundle.target_progress?.pattern_id === oldPrimary.id
    ? { display_name: oldPrimary.display_name, progress: bundle.target_progress } : null);
  const progress = retired?.progress;
  const ended = progress?.second_target_closed_at || progress?.invalidated_closed_at;
  const period = PERIOD_NAMES[snapshot.timeframe] || snapshot.timeframe;
  if (ended) {
    const outcome = progress.second_target_closed_at ? "到达第二止盈位，形态结束" : "形态已失效";
    view.history = `历史形态 · ${period}${retired.display_name} · ${ended.slice(0, 16).replace("T", " ")} UTC ${outcome}。`;
  }
  if (primaryStructure(snapshot) || snapshot.classic_patterns?.reversals?.length
      || (includeBands && snapshot.classic_patterns?.reversal_observations?.length)) return view;
  const higher = bundle.higher_timeframe;
  if (!higher) return view;
  const local = history?.note || `${period}暂无有效形态。`;
  const next = PERIOD_NAMES[higher.timeframe] || higher.timeframe;
  const closedAt = higher.last_closed_at ? `已检查 ${higher.closed_bars} 根${next}，截至 ${higher.last_closed_at.slice(0, 16).replace("T", " ")} UTC 收盘。` : "";
  const higherSnapshot = structureSnapshotWithProgress(higher);
  const samePeriod = (value) => (value === "1M" ? "30d" : value) === (higher.timeframe === "1M" ? "30d" : higher.timeframe);
  if (higher.status === "active" && higherSnapshot?.instrument_id === snapshot.instrument_id
      && samePeriod(higherSnapshot.timeframe) && (primaryStructure(higherSnapshot) || higherSnapshot.classic_patterns?.reversals?.length) && higher.candles?.length
      && higher.candles.every((bar) => bar.instrument_id === snapshot.instrument_id && samePeriod(bar.timeframe))) {
    return { ...view, snapshot: higherSnapshot, candles: higher.candles, expanded: true,
      search: higher.is_stale
        ? `${local}主图显示${next}上次发布的 K 线及形态，尚未更新。${closedAt}`
        : `${local}主图显示${next} K 线及当前形态。${closedAt}` };
  }
  const outcome = higher.status === "no_pattern" ? `${next}${history ? "" : "也"}未识别出有效形态。`
    : higher.status === "pending" ? `正在读取${next}结构。`
    : higher.status === "insufficient_history" ? `${next}历史不足以判定经典形态。` : `${next}结构数据暂不可用。`;
  const swing = higher.swing_summary ? `${next}摆动观察：${higher.swing_summary} ` : "";
  view.search = `${local}${higher.is_stale ? "上次发布的结果显示，" : ""}${outcome}${swing}${closedAt}`;
  return view;
}

// Keep the selected period's evidence even if the chart falls back to a parent.
export function reversalFrames(bundle, scope) {
  const snapshot = structureSnapshotWithProgress(bundle);
  const instrumentId = snapshot?.instrument_id || scope?.instrumentId;
  const timeframe = snapshot?.timeframe || scope?.timeframe;
  if (!timeframe || !instrumentId) return [];
  const frames = [];
  function add(timeframe, active, recent, pattern, stale, status, asOf) {
    const reversal = (row) => ["double_top", "double_bottom"].includes(row?.pattern_type);
    const rows = (active || []).filter((row) => reversal(row) && ["testing_second_extreme", "awaiting_neckline", "confirmed"].includes(row.stage));
    const archived = (recent || []).filter((row) => reversal(row) && row.ended_at);
    frames.push({ timeframe, period: PERIOD_NAMES[timeframe] || timeframe, rows, archived, pattern,
      screened: Array.isArray(active), stale, status, asOf });
  }
  const classic = snapshot?.classic_patterns;
  add(timeframe, classic?.reversals, classic?.recent_reversals, primaryStructure(snapshot), bundle.is_stale);
  const higher = bundle.higher_timeframe;
  if (higher && (!higher.instrument_id || higher.instrument_id === instrumentId)
      && (!higher.snapshot || (higher.snapshot.instrument_id === instrumentId
      && higher.snapshot.timeframe === higher.timeframe))) {
    const parent = structureSnapshotWithProgress(higher);
    const retired = higher.retired_pattern;
    const recent = [...(higher.recent_reversals || parent?.classic_patterns?.recent_reversals || [])];
    const ended = retired?.progress?.second_target_closed_at || retired?.progress?.invalidated_closed_at;
    if (ended && !recent.some((row) => row.pattern_type === retired.pattern_type)) {
      recent.push({ ...retired, ended_at: ended, status: retired.progress.invalidated_closed_at ? "invalidated" : "completed",
        levels: retired.progress.confirmed_levels });
    }
    add(higher.timeframe, higher.reversal_patterns ?? parent?.classic_patterns?.reversals,
      recent, primaryStructure(parent) || higher.pattern, higher.is_stale, higher.status, higher.last_closed_at);
  }
  return frames.some((frame) => frame.screened || frame.rows.length || frame.archived.length) ? frames : [];
}

export function referenceScopeFromUrl(search, instruments, timeframes) {
  const query = new URLSearchParams(search);
  const instrument = query.get("instrument");
  const timeframe = query.get("timeframe");
  return {
    ...(instruments.some((item) => (item.instrument_id || item.id) === instrument) ? { selectedInstrumentId: instrument } : {}),
    ...(timeframes.includes(timeframe) ? { selectedTimeframe: timeframe } : {}),
  };
}
