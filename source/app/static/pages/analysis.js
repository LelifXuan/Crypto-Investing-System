import { chartWindowReady, checkReferenceInstrument, persistReferenceSelection, referenceState, REFERENCE_TIMEFRAMES } from "./referenceInstruments.js";
import { flowReference } from "./flowReference.js";
import { mountAutomaticRead } from "../ui/automaticRead.js";
import {referenceRsi,referenceKdj,referenceCci,applyReferenceMaturity,describeReferenceMacd,describeReferenceObv as obvInterpretation,describeReferenceCci as cciInterpretation} from "./analysisMaturity.js";
import { bandwidthPercent, volatilityLevel } from "./analysisVolatility.js";
import { referenceVegas } from "./analysisVegas.js";
import { calculateDmi, DMI_FORMULA_VERSION } from "./analysisDmi.js";
let automaticRead = null;
let api;
let invalidateCache;
let appState;
let getWindowProfile;
let escapeHtml;
let formatDateTime;
let formatChartTime;
let formatMagnitude;
let formatNumber;
let impactChip;
let knowledgeTooltip;
let setRoot;
let statusBanner;
let updatePageContext;
let barDataset;
let candleDataset;
let destroyChartsForPage;
let getSeriesColor;
let lineDataset;
let renderChart;
const sanitizeChartSeries = (values) => Array.isArray(values) ? values.map(finiteInputNumber) : [];
let scheduleAnalysisMatrixWarmup;
let waitForPrecomputeTask;
let waitForAbortableDelay;
let rangeStateLabel;
let mountDropdown;
let activeRangeClassification = null;
let activeDirectionalBias = null;
let mountAnalysisWorkbench;
let observeChartsForPage;
let workbench = null;
let pageController = null;
let markController = null;
let markExpiryTimer = null;
let markActivity = "";
let markPaused = false;
let latestDisplayedMark = null;
let markInstrumentId = null;

async function ensureDeps() {
  if (api && mountAnalysisWorkbench) {
    return;
  }
  // PERF-R4: 共享 core/ui 模块一律走无版本路径——带 ?v= 与不带是两个 URL，
  // 浏览器会双份下载+双份实例化（同一模块状态被劈成两份）。版本失效由
  // 入口模块（main.js loadPageModule）承担，图内共享模块保持单一实例。
  const [apiModule, stateModule, domModule, precomputeModule, rangeModule, dropdownModule, workbenchModule] = await Promise.all([
    import(`../core/api.js`),
    import(`../core/state.js`),
    import(`../core/dom.js`),
    import(`../core/precompute.js`),
    import(`../core/rangeState.js`),
    import(`../ui/dropdown.js`),
    import('./analysisWorkbench.js'),
  ]);
  ({ api, invalidateCache } = apiModule);
  ({ getWindowProfile } = stateModule);
  ({
    escapeHtml,
    formatChartTime,
    formatDateTime,
    formatMagnitude,
    formatNumber,
    impactChip,
    knowledgeTooltip,
    setRoot,
    statusBanner,
    updatePageContext,
  } = domModule);
  ({ scheduleAnalysisMatrixWarmup, waitForPrecomputeTask, waitForAbortableDelay } = precomputeModule);
  ({ rangeStateLabel } = rangeModule);
  ({ mountDropdown } = dropdownModule);
  ({ mountAnalysisWorkbench } = workbenchModule);
}

// charts.js warms a real canvas at module evaluation. On a cold graphics
// process that can stall the main thread before the first network read.
// Let the quote, readings and controls paint before starting that import.
async function ensurePlotting(token) {
  if (renderChart) return;
  await nextAnimationFrame();
  if (!isRunActive(token)) return;
  ({
    barDataset,
    candleDataset,
    destroyChartsForPage,
    getSeriesColor,
    lineDataset,
    renderChart,
    observeChartsForPage,
  } = await import("../ui/charts.js"));
}

const MIN_ANALYSIS_CANDLES = {
  "1h": 40,
  "4h": 40,
  "1d": 40,
  "1w": 20,
  "1M": 12,
};

function minCandlesFor(timeframe) {
  return MIN_ANALYSIS_CANDLES[timeframe] || 40;
}

function toNumber(value) {
  return Number(value ?? 0);
}

function finiteInputNumber(value) {
  if (value === null || value === undefined || value === "") return null;
  const numeric = Number(value);
  return Number.isFinite(numeric) ? numeric : null;
}

function themeColor(token, fallback) {
  const value = getComputedStyle(document.documentElement)
    .getPropertyValue(token)
    .trim();
  return value || fallback;
}

function ema(values, period) {
  const multiplier = 2 / (period + 1);
  let prev = values[0] ?? 0;
  return values.map((value, index) => {
    if (index === 0) return prev;
    prev = (value - prev) * multiplier + prev;
    return prev;
  });
}

function sma(values, period) {
  const output = [];
  let sum = 0;
  for (let index = 0; index < values.length; index += 1) {
    sum += values[index];
    if (index >= period) {
      sum -= values[index - period];
      output.push(sum / period);
    } else if (index === period - 1) {
      output.push(sum / period);
    } else {
      output.push(sum / (index + 1));
    }
  }
  return output;
}

function rollingStd(values, period) {
  if (values.length < period) return values.map(() => 0);
  const output = new Array(values.length);
  let sum = 0;
  let sumSq = 0;
  let count = 0;
  for (let index = 0; index < values.length; index += 1) {
    const val = values[index];
    if (count < period) {
      sum += val;
      sumSq += val * val;
      count += 1;
    } else {
      const old = values[index - period];
      sum += val - old;
      sumSq += val * val - old * old;
    }
    const mean = sum / count;
    const variance = Math.max(0, sumSq / count - mean * mean);
    output[index] = count === 0 ? 0 : Math.sqrt(variance);
  }
  return output;
}

function rsi(values, period = 14) { return referenceRsi(values,period); }

// 2026-11-16（证据与事件页审查 P1-1）：全平盘输入下 EMA 差值的浮点残差
// （~2e-10）曾被当作有效动量，MACD 图渲染出 2.0e-10 量级的科学计数法刻度，
// 用户会误读为有效读数。修法与 RSI「无涨跌则不定义」同源：先按相对价格
// 尺度把不可判别的残差归零，再由既有空态逻辑接管。
// 阈值口径：MACD_NOISE_RELATIVE_TOLERANCE × 收盘价绝对值均值——相对口径
// 避免高/低价标的阈值失配；版本化以便调参留痕。
const MACD_NOISE_RELATIVE_TOLERANCE = 1e-9;
const MACD_NOISE_VERSION = "analysis-macd-noise-v1";

/**
 * MACD 是否含可判别信号：任一时间点 |柱|、|线| 或 |信号| 非零即视为有信号。
 * 归零后全为 0 ⇒ 无判别力，调用方应渲染空态而非贴零刻度。
 */
function macdHasSignal(macdValues) {
  const series = [
    macdValues?.hist || [],
    macdValues?.line || [],
    macdValues?.signal || [],
  ];
  return series.some((values) => values.some((value) => Number.isFinite(value) && value !== 0));
}

function denyIndistinguishable(values, tolerance) {
  return values.map((value) => (
    Number.isFinite(value) && Math.abs(value) <= tolerance ? 0 : value
  ));
}

function macd(values) {
  const fast = ema(values, 12);
  const slow = ema(values, 26);
  const line = fast.map((value, index) => value - slow[index]);
  const signal = ema(line, 9);
  const hist = line.map((value, index) => value - signal[index]);
  const finiteCloses = values.filter(Number.isFinite);
  const scale = finiteCloses.length
    ? finiteCloses.reduce((sum, value) => sum + Math.abs(value), 0) / finiteCloses.length
    : 0;
  const tolerance = scale * MACD_NOISE_RELATIVE_TOLERANCE;
  return {
    line: denyIndistinguishable(line, tolerance),
    signal: denyIndistinguishable(signal, tolerance),
    hist: denyIndistinguishable(hist, tolerance),
  };
}

function obv(closes, volumes) {
  const output = [0];
  for (let index = 1; index < closes.length; index += 1) {
    const previous = output[index - 1];
    // An unknown contribution invalidates cumulative OBV. A flat close
    // contributes zero independently of the traded quantity.
    if (previous === null || (closes[index] !== closes[index - 1] && volumes[index] === null)) {
      output.push(null);
      continue;
    }
    if (closes[index] > closes[index - 1]) {
      output.push(previous + volumes[index]);
    } else if (closes[index] < closes[index - 1]) {
      output.push(previous - volumes[index]);
    } else {
      output.push(previous);
    }
  }
  return output;
}

function vwap(highs, lows, closes, volumes, window = 50) {
  const output = new Array(closes.length).fill(null);
  let weightedSum = 0;
  let volumeSum = 0;
  let lastGap = -1;
  const weighted = closes.map((close, index) => ((highs[index] + lows[index] + close) / 3) * (volumes[index] || 0));
  for (let index = 0; index < closes.length; index += 1) {
    if (volumes[index] === null) lastGap = index;
    weightedSum += weighted[index];
    volumeSum += volumes[index] || 0;
    if (index >= window) {
      weightedSum -= weighted[index - window];
      volumeSum -= volumes[index - window] || 0;
    }
    if (index - lastGap >= window && volumeSum > 0) {
      output[index] = weightedSum / volumeSum;
    }
  }
  return output;
}

function kdj(highs, lows, closes, period = 9) { return referenceKdj(highs,lows,closes,period); }

function cci(highs, lows, closes, period = 20) { return referenceCci(highs,lows,closes,period); }

function atr(highs, lows, closes, period = 14) {
  const ranges = highs.map((high, index) => {
    if (index === 0) return high - lows[index];
    return Math.max(
      high - lows[index],
      Math.abs(high - closes[index - 1]),
      Math.abs(lows[index] - closes[index - 1]),
    );
  });
  // Match the published ATR: the first value is the mean of the first
  // period true ranges, then Wilder's recursive smoothing (alpha = 1/n).
  const output = Array(ranges.length).fill(null);
  if (!Number.isInteger(period) || period <= 0 || ranges.length < period) return output;
  const initial = ranges.slice(0, period);
  if (!initial.every(Number.isFinite)) return output;
  let value = initial.reduce((sum, range) => sum + range, 0) / period;
  output[period - 1] = value;
  for (let index = period; index < ranges.length; index += 1) {
    if (!Number.isFinite(ranges[index])) break;
    value = ((period - 1) * value + ranges[index]) / period;
    output[index] = value;
  }
  return output;
}

function adx(highs, lows, closes, period = 14) {
  return calculateDmi(highs, lows, closes, period);
}

function bbands(values, period = 20, multiplier = 2) {
  const middle = sma(values, period);
  const std = rollingStd(values, period);
  const upper = middle.map((value, index) => value + (std[index] * multiplier));
  const lower = middle.map((value, index) => value - (std[index] * multiplier));
  const width = upper.map((value, index) => Number.isFinite(value) && Number.isFinite(lower[index]) && middle[index]>0 ? (value-lower[index])/middle[index] : null);
  return { upper, middle, lower, width };
}

function buildLabels(candles, timeframe) {
  return candles.map((item) => {
    if (timeframe === "1h" || timeframe === "4h") {
      return formatChartTime(item.ts_open);
    }
    return formatChartTime(item.ts_open, true).slice(0, 10);
  });
}

function classifyEmaRegime({ closes, ema6, ema24, ema52, atrValues, sampleCount }) {
  if(sampleCount<52) return {state:"unavailable",tone:"neutral",label:"排列待确认",summary:"EMA6/24/52 完整周期不足，排列待确认。"};
  const c = closes.at(-1);
  const e6 = ema6.at(-1);
  const e24 = ema24.at(-1);
  const e52 = ema52.at(-1);
  if (![c, e6, e24, e52].every((value) => Number.isFinite(value) && value > 0)) {
    return {state:"unavailable",tone:"neutral",label:"排列待确认",summary:"最近收盘价或均线缺失，排列待确认。"};
  }
  const bullishOrder = e6 > e24 && e24 > e52;
  const bearishOrder = e6 < e24 && e24 < e52;
  const emaMax = Math.max(e6, e24, e52);
  const emaMin = Math.min(e6, e24, e52);
  const spreadPct = c > 0 ? ((emaMax - emaMin) / c) * 100 : 0;
  const atr = atrValues?.at(-1);
  const distAtr = Number.isFinite(atr) && atr > 0 ? Math.abs(c - e6) / atr : null;
  // A price's percentage distance from EMA6 uses EMA6 as the reference.
  const distPct = Math.abs((c - e6) / e6) * 100;
  const extended = (distAtr !== null && distAtr >= 1.5) || distPct >= 3.0;
  const atrDetail = distAtr === null ? "" : ` (${distAtr.toFixed(1)}x ATR)`;

  if (bullishOrder) {
    if (c < e6) return { state: "bullish_pullback", tone: "neutral", label: "多头排列但收盘回落", summary: `EMA 多头排列 · 最近收盘价低于 EMA6 ${distPct.toFixed(1)}%${atrDetail}，上行结构面临回撤。` };
    if (extended) return { state: "risk_hot", tone: "event", label: "多头延续但追高风险", summary: `EMA 多头排列 · 最近收盘价高于 EMA6 ${distPct.toFixed(1)}%${atrDetail}，追高风险上升。` };
    if (spreadPct >= 0.8) return { state: "strong_bullish", tone: "bullish", label: "多头排列", summary: `EMA 多头排列 · 均线间距 ${spreadPct.toFixed(2)}%，趋势结构健康。` };
    return { state: "bullish", tone: "bullish", label: "多头排列", summary: `EMA 多头排列 · 均线间距偏窄 ${spreadPct.toFixed(2)}%，方向向上但动能温和。` };
  }
  if (bearishOrder) {
    if (c > e6) return { state: "bearish_rebound", tone: "neutral", label: "空头排列但收盘反弹", summary: `EMA 空头排列 · 最近收盘价高于 EMA6 ${distPct.toFixed(1)}%${atrDetail}，下行结构面临反弹。` };
    if (extended) return { state: "risk_cold", tone: "event", label: "空头延续但追空风险", summary: `EMA 空头排列 · 最近收盘价低于 EMA6 ${distPct.toFixed(1)}%${atrDetail}，追空风险上升。` };
    if (spreadPct >= 0.8) return { state: "strong_bearish", tone: "bearish", label: "空头排列", summary: `EMA 空头排列 · 均线间距 ${spreadPct.toFixed(2)}%，空头结构清晰。` };
    return { state: "bearish", tone: "bearish", label: "空头排列", summary: `EMA 空头排列 · 均线间距偏窄，空头结构但动能温和。` };
  }

  if (spreadPct <= 0.6) return { state: "neutral", tone: "neutral", label: "均线纠缠", summary: `EMA 均线纠缠 · EMA6/24/52 间距仅 ${spreadPct.toFixed(2)}%，方向优势不足，等待收盘脱离成本带。` };
  return { state: "neutral", tone: "neutral", label: "均线交错", summary: `EMA 均线交错 · 排列尚未形成一致，需等待方向确认。` };
}

function signalTone(text) {
  if (text.startsWith("多头排列") || text.startsWith("强趋势偏多") || text.startsWith("多头增强") || text.startsWith("偏多") || text.startsWith("中性偏多") || text.startsWith("强势扩张") || text.startsWith("超卖修复") || text.startsWith("趋势成形偏多") || text.startsWith("金叉")) return "bullish";
  if (text.startsWith("空头排列") || text.startsWith("强趋势偏空") || text.startsWith("空头增强") || text.startsWith("偏空") || text.startsWith("中性偏空") || text.startsWith("弱势扩张") || text.startsWith("死叉")) return "bearish";
  if (text.startsWith("超买风险") || text.startsWith("过热") || text.startsWith("事件型") || text.startsWith("多头延续但") || text.startsWith("空头延续但")) return "event";
  return "neutral";
}

function signalLabel(text) {
  if (text.includes("待确认") || text.includes("窗口不足")) return "待确认";
  if (text.startsWith("强趋势偏多")) return "强趋势偏多";
  if (text.startsWith("强趋势偏空")) return "强趋势偏空";
  if (text.startsWith("趋势成形偏多")) return "趋势成形偏多";
  if (text.startsWith("趋势成形偏空")) return "趋势成形偏空";
  if (text.startsWith("多头增强")) return "多头增强";
  if (text.startsWith("空头增强")) return "空头增强";
  if (text.startsWith("多头延续但")) return "多头偏离风险";
  if (text.startsWith("空头延续但")) return "空头偏离风险";
  if (text.startsWith("均线纠缠")) return "均线纠缠";
  if (text.startsWith("偏多")) return "偏多";
  if (text.startsWith("偏空")) return "偏空";
  if (text.startsWith("中性偏多")) return "中性偏多";
  if (text.startsWith("中性偏空")) return "中性偏空";
  if (text.startsWith("超买风险")) return "超买风险";
  if (text.startsWith("超卖修复")) return "超卖修复";
  if (text.startsWith("强势扩张")) return "强势扩张";
  if (text.startsWith("弱势扩张")) return "弱势扩张";
  if (text.startsWith("事件型")) return "事件型";
  if (text.startsWith("扩张")) return "波动扩张";
  if (text.startsWith("压缩")) return "波动压缩";
  if (text.startsWith("常态")) return "波动正常";
  if (text.startsWith("金叉")) return "金叉偏多";
  if (text.startsWith("死叉")) return "死叉偏空";
  if (text.startsWith("过热回撤")) return "过热风险";
  if (text.startsWith("超跌修复")) return "超跌风险";
  if (text.startsWith("趋势弱")) return "趋势弱";
  if (text.startsWith("放量")) return "放量";
  if (text.startsWith("量能")) return "量能平稳";
  if (text.startsWith("中性")) return "中性";
  return "";
}

/**
 * 均线趋势解读。
 *
 * 合同（CONTRACTS「当前统一边界」）要求周/日引用**日线 SMA50/200**；4h EMA 参数
 * 候选身份保留。因此这张卡同时给出两组读数，并明确各自周期不足时的状态——不能
 * 用 EMA 顶替 SMA，也不能因为 SMA200 尚在预热就整卡留空（2026-11-21 Codex 复核
 * T02：此前未展示合同要求的两条日线 SMA）。
 */
/**
 * SMA50/200 的周期身份（CONTRACTS 行 29 / 704）。
 *
 * 合同要求「周／日 MA50/200 为日线 SMA」，并明确「日SMA50 与 4h EMA50 不强行
 * 一致」「周线页面引用日SMA50，且输入相同时必须共享日线的对应观测」。所以：
 *
 * - **日线**：直接采用本周期 core 的 ``sma_50`` / ``sma_200``（就是日线 SMA）；
 * - **其它周期**（周线 / 4h / 1h …）：不能拿本周期 closes 算 50/200，那会得到
 *   "4h SMA50""周 SMA50"——身份不同、含义不同。这里**不产出** SMA 序列，
 *   由调用方按"未引用日线来源"如实标注缺口；
 * - 只有显式提供了 ``dailySma``（日线来源的同身份序列）时才透传。
 *
 * 返回空对象表示"本周期没有日线 SMA"，页面必须说明缺口而不是画一条假均线。
 */
function smaIdentity(timeframe, core, dailySma, closes) {
  const normalized = String(timeframe || "").trim().toLowerCase();
  const isDaily = normalized === "1d" || normalized === "1dutc" || normalized === "daily";
  if (isDaily) {
    return {
      sma50: sanitizeChartSeries(core?.sma_50),
      sma200: sanitizeChartSeries(core?.sma_200),
      smaBasis: "daily",
      smaComparisonClose: null,  // 日线自身直接用 close，无需替换
      smaComparisonAt: null,
    };
  }
  // 非日线周期：只有调用方显式附带**日线**序列时才使用。
  const daily = dailySma || (core && core._daily_sma) || null;
  if (daily) {
    const series = sanitizeChartSeries(daily.sma_50);
    const series200 = sanitizeChartSeries(daily.sma_200);
    // 引用日线 SMA 时，比较对象也必须是**日线收盘**，不能沿用本周期收盘
    // （2026-11-21 Codex 反例：日均线 100、日收盘 90、周收盘 110，用周收盘比
    // 会得出"上方"，而正确结论是"下方"）。
    return {
      sma50: series,
      sma200: series200,
      smaBasis: "daily_referenced",
      smaComparisonClose: Number.isFinite(daily.close) ? daily.close : null,
      smaComparisonAt: daily.close_at || null,
    };
  }
  return {
    sma50: null,
    sma200: null,
    smaBasis: "not_daily_period",
    smaComparisonClose: null,
    smaComparisonAt: null,
    smaClosesUnused: Boolean(closes),
  };
}

function trendInterpretation(close, ema6Value, ema24Value, ema52Value, sampleCount, sma50Value, sma200Value, smaBasis, smaComparisonClose, smaComparisonAt) {
  const emaPart = (() => {
    if(sampleCount<52) return "EMA6/24/52 完整周期不足，排列待确认。";
    if (![close,ema6Value,ema24Value,ema52Value].every(v=>Number.isFinite(v) && v>0)) return "EMA6/24/52 当前读数待确认。";
    const position=close>ema6Value ? "上方" : close<ema6Value ? "下方" : "附近";
    if (ema6Value > ema24Value && ema24Value > ema52Value) return `EMA 多头排列；价格在 EMA6 ${position}。`;
    if (ema6Value < ema24Value && ema24Value < ema52Value) return `EMA 空头排列；价格在 EMA6 ${position}。`;
    return "EMA 均线纠缠／交错，尚未形成同向排列。";
  })();
  const smaPart = (() => {
    // 非日线周期没有日线 SMA 来源时必须说明身份，不能写"尚未形成"——
    // 后者会让读者以为再等几根就有了，实际是这个周期的 SMA 根本不是合同口径。
    if (smaBasis === "not_daily_period") {
      return "SMA50/200 采用日线收盘价，本周期未引入日线数据。";
    }
    const has50 = Number.isFinite(sma50Value) && sma50Value > 0;
    const has200 = Number.isFinite(sma200Value) && sma200Value > 0;
    if (!has50 && !has200) return `SMA50/200 尚未形成（需 50 / 200 根已闭合日线）。`;
    // 2026-11-21（Codex 复核）：均线是"日线口径"时，比较对象也必须是**日线收盘**。
    // 反例：日均线 100、日收盘 90、周收盘 110。用周收盘去比会得出"上方"，
    // 而正确结论是"下方"。这里显式切换比较对象，并标出该收盘的时点。
    const referenced = smaBasis === "daily_referenced";
    const compareClose = referenced ? smaComparisonClose : close;
    const compareLabel = referenced
      ? `日收盘${smaComparisonAt ? `（${smaComparisonAt}）` : ""}`
      : "价格";
    if (!Number.isFinite(compareClose) || compareClose <= 0) {
      // 引用日线 SMA 但拿不到对应日线收盘：不给位置结论，只给均线读数。
      const basisOnly = referenced ? "（日线口径）" : "";
      return `SMA50${basisOnly} ${Math.round(sma50Value * 100) / 100}${
        has200 ? `、SMA200 ${Math.round(sma200Value * 100) / 100}` : ""
      }；缺少对应日线收盘，暂不判断价格位置。`;
    }
    const basis = referenced ? "（日线口径）" : "";
    if (!has200) {
      const pos = compareClose > sma50Value ? "上方" : compareClose < sma50Value ? "下方" : "附近";
      return `SMA50${basis} 已可用（${compareLabel}在${pos}）；SMA200 尚需更多已闭合日线。`;
    }
    const pos50 = compareClose > sma50Value ? "上方" : compareClose < sma50Value ? "下方" : "附近";
    const pos200 = compareClose > sma200Value ? "上方" : compareClose < sma200Value ? "下方" : "附近";
    return `SMA50/200${basis}：${compareLabel}在 SMA50 ${pos50}、SMA200 ${pos200}。`;
  })();
  return `${emaPart} ${smaPart}`;
}

function rsiReading(value) {
  if (!Number.isFinite(value)) return { label: "动量待确认", detail: "RSI 读数待确认，需完整且有效的计算窗口。" };
  if (value >= 75) return { label: "动量超买", detail: "超买风险，动量很强但追高回撤风险上升。" };
  if (value >= 60) return { label: "动量偏强", detail: "偏多，RSI 处于强势区但尚未极端。" };
  if (value > 45) return { label: "动量中性", detail: "中性，RSI 位于45至60之间。" };
  if (value > 30) return { label: "动量偏弱", detail: "偏空，反弹动能仍不足。" };
  return { label: "动量超卖", detail: "超卖修复，空头惯性较强但存在技术修复弹性。" };
}

const TREND_VERDICTS = {
  bullish: "趋势偏多", strong_bullish: "趋势偏多", risk_hot: "趋势偏多", bullish_pullback: "多头回调",
  bearish: "趋势偏空", strong_bearish: "趋势偏空", risk_cold: "趋势偏空", bearish_rebound: "空头反弹",
  neutral: "趋势不明朗", unavailable: "趋势待确认",
};

function macdInterpretation(histValue,lineValue,signalValue,previousHistValue=null) {
  return describeReferenceMacd(histValue,lineValue,signalValue,previousHistValue);
}



function adxInterpretation(adxValue, plusDiValue, minusDiValue) {
  if (![adxValue,plusDiValue,minusDiValue].every(Number.isFinite)) return "当前尚未形成可用的趋势强度读数。";
  const strength=adxValue<20 ? "ADX低于20，单向运动强度较弱" : adxValue<25 ? "ADX处于20至25之间" : "ADX不低于25，单向运动强度较高";
  const side=plusDiValue>minusDiValue ? "正向DI高于负向DI" : minusDiValue>plusDiValue ? "负向DI高于正向DI" : "正负DI相同";
  return `${strength}；${side}。`;
}

function volumeInterpretation(volumes, { chartCaption = false } = {}) {
  // Preserve candle positions: dropping a zero would move an older spike
  // into the last five and compare a different candle to the baseline.
  const sample = (volumes || []).slice(-25);
  if (sample.at(-1) === 0) return "本根成交量为零，暂不判断放量质量。";
  if (!sample.every(value => Number.isFinite(value) && value >= 0)) return "成交量记录不完整，暂不判断放量质量。";
  if (sample.length < 10) return "成交量样本不足，暂不判断放量质量。";
  const latest = sample.at(-1);
  const recent3 = sample.slice(-3);
  const recent5 = sample.slice(-5);
  const baselineSource = sample.slice(0, -5);
  const baseline = baselineSource.reduce((sum, value) => sum + value, 0) / baselineSource.length;
  if (baseline <= 0) return "基准期没有成交量，暂不比较放量幅度。";
  // Only the volume bars are plotted. Keep availability notices above them.
  if (chartCaption) return `成交量 · 最近 ${volumes.length} 根`;
  const recentAvg = recent3.reduce((sum, value) => sum + value, 0) / recent3.length;
  const recentMax = Math.max(...recent5);
  const latestRatio = latest / baseline;
  const recentRatio = recentAvg / baseline;
  const maxRatio = recentMax / baseline;

  if (recentRatio >= 1.6 || latestRatio >= 1.8 || maxRatio >= 2.2) {
    return "近五根出现明显放量，需结合收盘位置判断价格是否同步推进。";
  }
  if (recentRatio >= 1.25 || latestRatio >= 1.35 || maxRatio >= 1.6) {
    return "成交量温和放大，量能已经抬升，但还不是极端爆量。";
  }
  if (recentRatio <= 0.7 && latestRatio <= 0.8) {
    return "成交量收缩，当前价格动作缺少量能确认。";
  }
  return "成交量接近近期均量，暂未出现持续放量。";
}

function kdjInterpretation(kValue, dValue, jValue, prevKValue = null, prevDValue = null) {
  if (![kValue,dValue,jValue].every(Number.isFinite)) return "KDJ 读数待确认，窗口不足或价格区间退化。";
  const goldenCross = [prevKValue,prevDValue].every(Number.isFinite) && prevKValue <= prevDValue && kValue > dValue;
  const deadCross = [prevKValue,prevDValue].every(Number.isFinite) && prevKValue >= prevDValue && kValue < dValue;
  if (jValue >= 95) return "超买风险，J 值极端偏高，短线追涨需谨慎。";
  if (jValue <= 5) return "超卖修复，J 值极端偏低，存在反弹弹性。";
  if (goldenCross && kValue >= 50) return "偏多，KDJ 金叉并进入强势区。";
  if (deadCross && kValue <= 50) return "偏空，KDJ 死叉并进入弱势区。";
  if (kValue > dValue && kValue >= 55) return "中性偏多，K 线位于 D 线上方但非新金叉。";
  if (kValue < dValue && kValue <= 45) return "中性偏空，K 线位于 D 线下方且动能偏弱。";
  return "中性，KDJ 尚未形成明确动能方向。";
}

function vwapInterpretation(close, vwap50, vwap100, slope10, spreadPct) {
  const has50 = Number.isFinite(vwap50);
  const has100 = Number.isFinite(vwap100);
  if (!has50 || !has100) return "VWAP 成本读数待确认，需完整窗口与成交量。";
  if (close > vwap50 && vwap50 > vwap100 && slope10 > 0) {
    return "偏多：现价 > VWAP50 > VWAP100；VWAP50 斜率 > 0。";
  }
  if (close < vwap50 && vwap50 < vwap100 && slope10 < 0) {
    return "偏空：现价 < VWAP50 < VWAP100；VWAP50 斜率 < 0。";
  }
  if (Number.isFinite(spreadPct) && spreadPct >= 0.5) return "中性偏多：VWAP50 > VWAP100；现价关系尚未确认。";
  if (Number.isFinite(spreadPct) && spreadPct <= -0.5) return "中性偏空：VWAP50 < VWAP100；现价关系尚未确认。";
  return "中性，价格接近 VWAP 成本区，方向优势不足。";
}


function useSeries(values, fallback, expectedLength) {
  return Array.isArray(values) && values.length === expectedLength
    ? sanitizeChartSeries(values)
    : fallback;
}

function useSeriesOrBuild(values, buildFallback, expectedLength) {
  if (Array.isArray(values) && values.length === expectedLength) {
    return sanitizeChartSeries(values);
  }
  return buildFallback();
}

function calcAnalysis(candles,bundle=null) { return applyReferenceMaturity(rawCalcAnalysis(candles,bundle)); }

function rawCalcAnalysis(candles, bundle = null) {
  const closes = candles.map((item) => toNumber(item.close));
  const highs = candles.map((item) => toNumber(item.high));
  const lows = candles.map((item) => toNumber(item.low));
  const volumes = candles.map(({ volume }) => {
    const value = finiteInputNumber(volume);
    return value !== null && value >= 0 ? value : null;
  });
  const core = bundle?.core_indicator_series || {};
  const secondary = bundle?.secondary_indicator_series || {};
  const validDmi = secondary._dmi_formula === DMI_FORMULA_VERSION
    && [secondary.adx_14, secondary.plus_di, secondary.minus_di].every(v=>Array.isArray(v) && v.length===closes.length);
  const dmi = validDmi ? {adxValues:sanitizeChartSeries(secondary.adx_14),
    plusDi:sanitizeChartSeries(secondary.plus_di),minusDi:sanitizeChartSeries(secondary.minus_di)}
    : adx(highs,lows,closes,14);
  const hasFullBundle = core?.ema_12 && core?.rsi_14 && core?.macd_hist;
  if (hasFullBundle) {
    const vegas = ema(closes, 144);
    return {
      closes, volumes, trendSampleCount:closes.length,
      ema12: useSeriesOrBuild(core.ema_12, () => ema(closes, 12), closes.length),
      ema6: useSeriesOrBuild(core.ema_6, () => ema(closes, 6), closes.length),
      ema24: useSeriesOrBuild(core.ema_24, () => ema(closes, 24), closes.length), ema52: useSeriesOrBuild(core.ema_52, () => ema(closes, 52), closes.length),
      // 合同（CONTRACTS 行 29/704）：周／日 MA50/200 为**日线 SMA**；4h 的 EMA
      // 是另一身份，"日SMA50 与 4h EMA50 不强行一致"。因此 SMA 只在日线周期
      // 直接采用本周期 core 序列；其它周期必须显式引用日线来源，不能拿当前周期
      // 的 closes 冒充日线 SMA（2026-11-21 Codex 复核 T02）。
      ...smaIdentity(bundle.timeframe, core, bundle._daily_sma),
      vegasFastLow: vegas, vegasFastHigh: ema(closes, 169),
      vegasSlowLow: ema(closes, 576), vegasSlowHigh: ema(closes, 676),
      rsiValues: sanitizeChartSeries(core.rsi_14),
      macdValues: { line: sanitizeChartSeries(core.macd_line), signal: sanitizeChartSeries(core.macd_signal), hist: sanitizeChartSeries(core.macd_hist) },
      atrValues: sanitizeChartSeries(core.atr_14),
      adxValues: dmi,
      boll: { upper: sanitizeChartSeries(secondary.bbands_upper), middle: sanitizeChartSeries(secondary.bbands_middle), lower: sanitizeChartSeries(secondary.bbands_lower), width: sanitizeChartSeries(secondary.bbands_width), percentB: sanitizeChartSeries(secondary.percent_b) },
      obvValues: sanitizeChartSeries(secondary.obv),
      kdjValues: { k: sanitizeChartSeries(secondary.kdj_k), d: sanitizeChartSeries(secondary.kdj_d), j: sanitizeChartSeries(secondary.kdj_j) },
      cciValues: sanitizeChartSeries(secondary.cci_20),
      natrValues: sanitizeChartSeries(core.natr_14),
      vwapValues: {
        vwap50: secondary.vwap_50 ? sanitizeChartSeries(secondary.vwap_50) : vwap(highs, lows, closes, volumes, 50),
        vwap100: secondary.vwap_100 ? sanitizeChartSeries(secondary.vwap_100) : vwap(highs, lows, closes, volumes, 100),
        spreadPct: sanitizeChartSeries(secondary.vwap_spread_pct),
        slope10: sanitizeChartSeries(secondary.vwap_slope_10),
      },
    };
  }
  let computedMacd = null;
  let computedAtr = null;
  let computedBoll = null;
  let computedKdj = null;
  const ensureMacd = () => (computedMacd ||= macd(closes));
  const ensureAtr = () => (computedAtr ||= atr(highs, lows, closes, 14));
  const ensureBoll = () => (computedBoll ||= bbands(closes, 20, 2));
  const ensureKdj = () => (computedKdj ||= kdj(highs, lows, closes, 9));
  return {
    closes,
    volumes,
    trendSampleCount:closes.length,
    ema12: useSeriesOrBuild(core.ema_12, () => ema(closes, 12), closes.length),
    ema6: useSeriesOrBuild(core.ema_6, () => ema(closes, 6), closes.length),
    ema24: useSeriesOrBuild(core.ema_24, () => ema(closes, 24), closes.length),
    ema52: useSeriesOrBuild(core.ema_52, () => ema(closes, 52), closes.length),
    ...smaIdentity(bundle.timeframe, core, bundle._daily_sma, closes),
    vegasFastLow: ema(closes, 144),
    vegasFastHigh: ema(closes, 169),
    vegasSlowLow: ema(closes, 576),
    vegasSlowHigh: ema(closes, 676),
    rsiValues: useSeriesOrBuild(core.rsi_14, () => rsi(closes, 14), closes.length),
    macdValues: {
      line: useSeriesOrBuild(core.macd_line, () => ensureMacd().line, closes.length),
      signal: useSeriesOrBuild(core.macd_signal, () => ensureMacd().signal, closes.length),
      hist: useSeriesOrBuild(core.macd_hist, () => ensureMacd().hist, closes.length),
    },
    atrValues: useSeriesOrBuild(core.atr_14, () => ensureAtr(), closes.length),
    adxValues: dmi,
    boll: {
      upper: useSeriesOrBuild(secondary.bbands_upper, () => ensureBoll().upper, closes.length),
      middle: useSeriesOrBuild(secondary.bbands_middle, () => ensureBoll().middle, closes.length),
      lower: useSeriesOrBuild(secondary.bbands_lower, () => ensureBoll().lower, closes.length),
      width: useSeriesOrBuild(secondary.bbands_width, () => ensureBoll().width, closes.length),
      percentB: useSeriesOrBuild(
        secondary.percent_b,
        () => {
          const built = ensureBoll();
          return closes.map((value, index) => {
            const range = built.upper[index] - built.lower[index];
            return range === 0 ? null : (value - built.lower[index]) / range;
          });
        },
        closes.length,
      ),
    },
    obvValues: useSeriesOrBuild(secondary.obv, () => obv(closes, volumes), closes.length),
    vwapValues: {
      vwap50: useSeriesOrBuild(secondary.vwap_50, () => vwap(highs, lows, closes, volumes, 50), closes.length),
      vwap100: useSeriesOrBuild(secondary.vwap_100, () => vwap(highs, lows, closes, volumes, 100), closes.length),
      spreadPct: useSeriesOrBuild(
        secondary.vwap_spread_pct,
        () => {
          const fast = vwap(highs, lows, closes, volumes, 50);
          const slow = vwap(highs, lows, closes, volumes, 100);
          return fast.map((value, index) => {
            const base = slow[index] || 0;
            return value === null || !base ? null : ((value - base) / base) * 100;
          });
        },
        closes.length,
      ),
      slope10: useSeriesOrBuild(
        secondary.vwap_slope_10,
        () => {
          const fast = vwap(highs, lows, closes, volumes, 50);
          return fast.map((value, index) => {
            const previous = index >= 10 ? fast[index - 10] : null;
            return value === null || previous === null || !previous ? null : ((value - previous) / previous) * 100;
          });
        },
        closes.length,
      ),
    },
    kdjValues: {
      k: useSeriesOrBuild(secondary.kdj_k, () => ensureKdj().k, closes.length),
      d: useSeriesOrBuild(secondary.kdj_d, () => ensureKdj().d, closes.length),
      j: useSeriesOrBuild(secondary.kdj_j, () => ensureKdj().j, closes.length),
    },
    cciValues: useSeriesOrBuild(secondary.cci_20, () => cci(highs, lows, closes, 20), closes.length),
  };
}

function sliceSeries(values, limit) {
  return Array.isArray(values) ? values.slice(-limit) : values;
}

function sliceAnalysisForDisplay(analysis, limit) {
  return {
    ...analysis,
    closes: sliceSeries(analysis.closes, limit),
    volumes: sliceSeries(analysis.volumes, limit),
    ema12: sliceSeries(analysis.ema12, limit),
    ema6: sliceSeries(analysis.ema6, limit),
    ema24: sliceSeries(analysis.ema24, limit),
    ema52: sliceSeries(analysis.ema52, limit),
    vegasFastLow: sliceSeries(analysis.vegasFastLow, limit),
    vegasFastHigh: sliceSeries(analysis.vegasFastHigh, limit),
    vegasSlowLow: sliceSeries(analysis.vegasSlowLow, limit),
    vegasSlowHigh: sliceSeries(analysis.vegasSlowHigh, limit),
    rsiValues: sliceSeries(analysis.rsiValues, limit),
    atrValues: sliceSeries(analysis.atrValues, limit),
    obvValues: sliceSeries(analysis.obvValues, limit),
    vwapValues: {
      vwap50: sliceSeries(analysis.vwapValues?.vwap50 || [], limit),
      vwap100: sliceSeries(analysis.vwapValues?.vwap100 || [], limit),
      spreadPct: sliceSeries(analysis.vwapValues?.spreadPct || [], limit),
      slope10: sliceSeries(analysis.vwapValues?.slope10 || [], limit),
    },
    cciValues: sliceSeries(analysis.cciValues, limit),
    macdValues: {
      line: sliceSeries(analysis.macdValues.line, limit),
      signal: sliceSeries(analysis.macdValues.signal, limit),
      hist: sliceSeries(analysis.macdValues.hist, limit),
    },
    adxValues: {
      adxValues: sliceSeries(analysis.adxValues.adxValues, limit),
      plusDi: sliceSeries(analysis.adxValues.plusDi, limit),
      minusDi: sliceSeries(analysis.adxValues.minusDi, limit),
    },
    boll: {
      upper: sliceSeries(analysis.boll.upper, limit),
      middle: sliceSeries(analysis.boll.middle, limit),
      lower: sliceSeries(analysis.boll.lower, limit),
      width: sliceSeries(analysis.boll.width, limit),
      percentB: sliceSeries(analysis.boll.percentB, limit),
    },
    kdjValues: {
      k: sliceSeries(analysis.kdjValues.k, limit),
      d: sliceSeries(analysis.kdjValues.d, limit),
      j: sliceSeries(analysis.kdjValues.j, limit),
    },
  };
}

function normalizeOhlcCandles(candles) {
  return candles.map((item) => ({
    ...item,
    open: finiteInputNumber(item.open),
    high: finiteInputNumber(item.high),
    low: finiteInputNumber(item.low),
    close: finiteInputNumber(item.close),
  })).filter((item) => [item.open, item.high, item.low, item.close].every(Number.isFinite));
}

function heroTemplate() {
  const spot = appState.instrument.priceKind === "last";
  return `
    <div class="analysis-overview">
    <section class="analysis-hero-grid">
      <article class="card analysis-hero-card">
        <div class="analysis-hero-top">
          <div>
            <p class="eyebrow">MARKET ANALYSIS</p>
            <h2 class="page-display-title">行情与指标一体视图</h2>
            <p class="section-summary" id="analysis-summary"></p>
          </div>
          <div class="toolbar compact-toolbar">
            ${appState.group === "stock" ? '<button type="button" class="secondary" data-equity-jump aria-controls="equity-flows" aria-expanded="false">原股资金</button>' : ""}
            <button type="button" class="secondary" data-flow-jump aria-controls="analysis-order-flow">订单流研究</button>
            <button class="dropdown"
                    data-dropdown-id="analysis-timeframe"
                    data-dropdown-size="compact"
                    type="button"
                    aria-haspopup="listbox"
                    aria-expanded="false">
              <span class="dropdown-icon" data-slot="icon" hidden></span>
              <span class="dropdown-label">${appState.selectedTimeframe || ""}</span>
              <span class="dropdown-arrow" aria-hidden="true">
                <svg viewBox="0 0 10 10" width="11" height="11">
                  <path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>
                </svg>
              </span>
            </button>
            <button class="dropdown"
                    data-dropdown-id="analysis-window"
                    data-dropdown-size="compact"
                    type="button"
                    aria-haspopup="listbox"
                    aria-expanded="false">
              <span class="dropdown-icon" data-slot="icon" hidden></span>
              <span class="dropdown-label">${{short:"短窗",default:"默认",long:"长窗"}[appState.selectedViewWindow] || ""}</span>
              <span class="dropdown-arrow" aria-hidden="true">
                <svg viewBox="0 0 10 10" width="11" height="11">
                  <path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>
                </svg>
              </span>
            </button>

          </div>
        </div>
        <div class="instrument-switcher">
          ${appState.instruments.map((item) => `
            <button class="instrument-pill ${item.id === appState.selectedInstrumentId ? "is-active" : ""}" data-instrument-id="${item.id}">
              <strong>${item.code}</strong>
              <span>${item.name}</span>
            </button>
          `).join("")}
        </div>
      </article>
      <article class="card realtime-card">
        <div class="card-head-inline">
          <div>
            <p class="eyebrow" id="analysis-quote-source">${spot ? spotSource() : "MARK SNAPSHOT"}</p>
            <h2><span id="analysis-quote-title">${spot ? "现货最新成交价" : "标记价格"}</span> ${spot ? "" : knowledgeTooltip("Mark / Index / Deviation", "tone-bullish", "页面可见时自动更新报价。", { extra: "只显示 15 秒内可核验的报价。" })}</h2>
          </div>
          <span class="chip chip-neutral" id="analysis-mark-freshness">报价快照</span>
        </div>
        <p class="live-price" id="analysis-mark-price">-</p>
        <div class="status-grid">
          <div class="mini-card">
            <span>最近刷新</span>
            <strong id="analysis-mark-updated">-</strong>
            <small id="analysis-mark-next">-</small>
          </div>
          <div class="mini-card">
            <span>最近收盘</span>
            <strong id="analysis-mark-close">-</strong>
            <small id="analysis-mark-aux">-</small>
          </div>
        </div>
      </article>
    </section>
    <div class="analysis-readout-head">
      <h3 id="analysis-readout-title">指标概览</h3>
      <section id="analysis-statusbar" aria-live="polite"></section>
    </div>
    <section class="grid cols-3" id="analysis-signal-cards" aria-labelledby="analysis-readout-title"></section>
    </div>
    <section class="analysis-chart-grid">
      <article class="card analysis-chart-card analysis-chart-ema">
        <div class="section-head">
          <div><p class="eyebrow">TREND</p><h2>价格与 EMA</h2></div>
          <p class="section-summary" id="analysis-window-copy"></p>
        </div>
        <div class="chart-wrap"><canvas id="analysis-price-chart" role="img" aria-label="价格与 EMA 趋势图"></canvas></div>
      </article>
      <article class="card analysis-chart-card analysis-chart-vegas">
        <div class="section-head">
          <div><p class="eyebrow">STRUCTURE</p><h2>Vegas 通道</h2></div>
          <p class="section-summary" id="analysis-vegas-copy"></p>
        </div>
        <div class="chart-wrap"><canvas id="analysis-vegas-chart" role="img" aria-label="Vegas 通道图"></canvas></div>
      </article>
      <article class="card analysis-chart-card analysis-chart-boll">
        <div class="section-head">
          <div><p class="eyebrow">VOLATILITY</p><h2>BOLL</h2></div>
          <p class="section-summary" id="analysis-boll-copy"></p>
        </div>
        <div class="chart-wrap"><canvas id="analysis-boll-chart" role="img" aria-label="布林带波动率图"></canvas></div>
      </article>
      <article class="card analysis-chart-card analysis-chart-rsi">
        <div class="section-head">
          <div><p class="eyebrow">MOMENTUM</p><h2>RSI</h2></div>
          <p class="section-summary" id="analysis-rsi-copy"></p>
        </div>
        <div class="chart-wrap"><canvas id="analysis-rsi-chart" role="img" aria-label="RSI 动量图"></canvas></div>
      </article>
      <article class="card analysis-chart-card analysis-chart-volume">
        <div class="section-head">
          <div><p class="eyebrow">VOLUME</p><h2>成交量</h2></div>
          <p class="section-summary" id="analysis-volume-copy"></p>
        </div>
        <div class="chart-wrap"><canvas id="analysis-volume-chart" role="img" aria-label="成交量图"></canvas></div>
      </article>
      <article class="card analysis-chart-card analysis-chart-macd">
        <div class="section-head">
          <div><p class="eyebrow">MOMENTUM</p><h2>MACD</h2></div>
          <p class="section-summary" id="analysis-macd-copy"></p>
        </div>
        <div class="chart-wrap"><canvas id="analysis-macd-chart" role="img" aria-label="MACD 动量图"></canvas></div>
      </article>
    </section>
    ${appState.group === "stock" ? '<div id="equity-flows" hidden></div>' : ""}
    <div id="analysis-order-flow"></div>
  `;
}

let updateFlow = null;
let isMounted = false;
let markTimer = null;
let abortController = null;
let warmupController = null;
let analysisRequestPending = false;
let timeframeDropdown = null;
let windowDropdown = null;
let activeRenderToken = 0;
// 2026-08-11: debounce rapid symbol/timeframe switching to prevent
// loading state getting stuck (request chain blocking).
let analysisDebounceTimer = null;
let lastAnalysisKey = null;

const analysisCache = new Map();
const MAX_ANALYSIS_CACHE = 8;

function isRunActive(token) {
  return isMounted && token === activeRenderToken;
}

export function classifyVolatilityPhase(secondarySeries) {
  // Low width identifies compression; the recent slope determines whether
  // compression is still deepening or has started to release.
  const series = secondarySeries?.bbands_width;
  if (!Array.isArray(series) || series.length < 5) return null;
  const raw=series.slice(-91);
  const first=raw.findIndex(value=>value!==null && value!==undefined && value!=="");
  if(first<0) return null;
  // Leading warmup is allowed. A gap within the comparison window is not a
  // zero-width observation and must not be bridged into a market transition.
  const numeric=raw.slice(first).map(value=>value===null || value===undefined || value==="" ? NaN : Number(value));
  if(numeric.some(value=>!Number.isFinite(value) || value<0)) return null;
  if (numeric.length < 7) return null;
  const window = Math.min(90, numeric.length - 1);
  const baselineWindow = numeric.slice(-1 - window, -1);
  if (baselineWindow.length === 0) return null;
  const baseline = baselineWindow.reduce((sum, value) => sum + value, 0) / baselineWindow.length;
  const latest = numeric[numeric.length - 1];
  if (!baseline || baseline <= 0) return null;
  const ratio = latest / baseline;
  const recentAverage = numeric.slice(-3).reduce((sum, value) => sum + value, 0) / 3;
  const previousAverage = numeric.slice(-6, -3).reduce((sum, value) => sum + value, 0) / 3;
  const recentChange = previousAverage > 0 ? recentAverage / previousAverage - 1 : 0;
  const recentTrough = Math.min(...numeric.slice(-20));
  const reboundFromTrough = recentTrough > 0 ? latest / recentTrough - 1 : 0;
  const score = ratio < 0.5 ? 90 : ratio < 0.7 ? 75 : ratio < 0.85 ? 60
    : ratio < 1.15 ? 50 : ratio < 1.4 ? 40 : 25;

  let key = "normal";
  let label = "";
  if (ratio < 0.85 && recentChange < 0.08) {
    key = "compression";
    label = ratio < 0.5 ? "极端压缩（尚未扩张）" : "波动压缩（尚未扩张）";
  } else if (
    recentChange >= 0.08
    && reboundFromTrough >= 0.12
    && ratio < 1.15
  ) {
    key = "expansion_early";
    label = "压缩后初步扩张（尚未确认）";
  } else if (ratio >= 1.15 && recentChange >= 0.05) {
    key = "expansion_confirmed";
    label = "波动扩张已确认";
  } else if (ratio >= 1.15 && recentChange <= -0.05) {
    key = "cooling";
    label = "波动回落";
  }
  return {
    key,
    label,
    score,
    ratio,
    recentChange,
    reboundFromTrough,
  };
}

export function classifyDirectionalBias(input = {}) {
  const {
    close,
    ema6,
    ema24,
    ema52,
    emaReady=true,
    rsi,
    macdHist,
    macdLine,
    adx,
    plusDi,
    minusDi,
    vwap50,
    vwap100,
    obvLatest,
    obvBaseline,
  } = input;
  const validEma = emaReady && [ema6, ema24, ema52].every(value => Number.isFinite(value) && value > 0);
  const validDmi = [adx, plusDi, minusDi].every(Number.isFinite);
  const usable = validEma
    || Number.isFinite(rsi) || [macdHist,macdLine].every(Number.isFinite)
    || [vwap50,vwap100].every(Number.isFinite)
    || [obvLatest,obvBaseline].every(Number.isFinite)
    || validDmi;
  if (!usable) return {key:"unavailable",label:"待确认",score:null,
    summary:"方向读数待确认，现有窗口不足以比较趋势与动量。",reasons:[]};
  const evidence = [];
  let score = 0;

  if (validEma && ema6 > ema24 && ema24 > ema52) {
    score += 2;
    evidence.push({ side: "long", weight: 2, text: "均线结构向上" });
  } else if (validEma && ema6 < ema24 && ema24 < ema52) {
    score -= 2;
    evidence.push({ side: "short", weight: 2, text: "均线结构向下" });
  }
  if (Number.isFinite(vwap50) && Number.isFinite(vwap100)) {
    if (close > vwap50 && close > vwap100) {
      score += 1.5;
      evidence.push({ side: "long", weight: 1.5, text: "价格站上主要成交成本" });
    } else if (close < vwap50 && close < vwap100) {
      score -= 1.5;
      evidence.push({ side: "short", weight: 1.5, text: "价格受主要成交成本压制" });
    }
  }
  if (validDmi && adx >= 22 && plusDi > minusDi + 3) {
    score += 1.5;
    evidence.push({ side: "long", weight: 1.5, text: "买方趋势强度占优" });
  } else if (validDmi && adx >= 22 && minusDi > plusDi + 3) {
    score -= 1.5;
    evidence.push({ side: "short", weight: 1.5, text: "卖方趋势强度占优" });
  }
  if (macdHist > 0 && macdLine > 0) {
    score += 1;
    evidence.push({ side: "long", weight: 1, text: "中期动量偏多" });
  } else if (macdHist < 0 && macdLine < 0) {
    score -= 1;
    evidence.push({ side: "short", weight: 1, text: "中期动量偏空" });
  }
  if (Number.isFinite(rsi) && rsi >= 55) {
    score += 0.5;
    evidence.push({ side: "long", weight: 0.5, text: "短线动量偏强" });
  } else if (Number.isFinite(rsi) && rsi <= 45) {
    score -= 0.5;
    evidence.push({ side: "short", weight: 0.5, text: "短线动量偏弱" });
  }
  if (Number.isFinite(obvLatest) && Number.isFinite(obvBaseline)) {
    if (obvLatest > obvBaseline) {
      score += 0.5;
      evidence.push({ side: "long", weight: 0.5, text: "OBV高于20根均值" });
    } else if (obvLatest < obvBaseline) {
      score -= 0.5;
      evidence.push({ side: "short", weight: 0.5, text: "OBV低于20根均值" });
    }
  }

  const key = score >= 2 ? "bullish" : score <= -2 ? "bearish" : "neutral";
  const label = key === "bullish" ? "偏多" : key === "bearish" ? "偏空" : "多空接近平衡";
  const side = key === "bullish" ? "long" : key === "bearish" ? "short" : null;
  const reasons = evidence
    .filter((item) => side === null || item.side === side)
    .sort((left, right) => right.weight - left.weight)
    .slice(0, 2)
    .map((item) => item.text);
  const summary = reasons.length > 0
    ? `${label}：${reasons.join("、")}。`
    : `${label}：趋势、动量与价格位置尚未形成一致方向。`;
  return { key, label, score, summary, reasons };
}

export function buildUserTradeGuidance(phase, direction, mode = null) {
  if (!phase || !direction) return "数据更新中，暂不依据本模块开仓。";
  if (direction.key === "unavailable") return "方向依据尚不完整，等待有效读数与价格结构核验。";
  if (mode === "range" && phase.key === "expansion_confirmed") {
    if (direction.key === "bullish") {
      return "方向偏多，但价格仍在区间内；等待收盘突破区间上沿后右侧做多，未突破前不在中部追涨。";
    }
    if (direction.key === "bearish") {
      return "方向偏空，但价格仍在区间内；等待收盘跌破区间下沿后右侧做空，未跌破前不在中部追空。";
    }
    return "波动已经放大但价格仍在区间内，等待收盘离开区间后再跟随对应方向。";
  }
  if (phase.key === "compression") {
    if (direction.key === "bullish") {
      return "优先等待回踩支撑企稳后试多；收盘向上突破并放量后，可转为右侧跟随。做空只在支撑失守后考虑。";
    }
    if (direction.key === "bearish") {
      return "优先等待反弹受阻后试空；收盘向下跌破并放量后，可转为右侧跟随。做多只在压力位被有效收复后考虑。";
    }
    return "仅在区间上下边界考虑左侧交易，区间中部不追单；等待收盘突破后再跟随对应方向。";
  }
  if (phase.key === "expansion_early") {
    if (direction.key === "bullish") return "停止逆势摸顶，等待向上突破获得收盘与量能确认后右侧做多。";
    if (direction.key === "bearish") return "停止逆势抄底，等待向下跌破获得收盘与量能确认后右侧做空。";
    return "波动开始释放但方向未统一，暂缓开仓，等待价格与量能给出同向确认。";
  }
  if (phase.key === "expansion_confirmed") {
    if (direction.key === "bullish") return "采用右侧思路顺势做多，以突破位置失守作为退出条件。";
    if (direction.key === "bearish") return "采用右侧思路顺势做空，以跌破位置被收复作为退出条件。";
    return "波动已经扩张但多空证据冲突，避免追单，等待回踩确认。";
  }
  if (phase.key === "cooling") return "上一段扩张正在降温，不追涨杀跌，等待新的支撑或压力结构形成。";
  if (direction.key === "bullish") return "方向偏多，优先考虑回踩做多；未突破前控制追高风险。";
  if (direction.key === "bearish") return "方向偏空，优先考虑反弹做空；未跌破前控制追空风险。";
  return "多空没有明显优势，等待价格离开当前整理区后再选择方向。";
}

function renderAnalysisStatus(message, tone = "neutral", mode = null, secondarySeries = null, directionalBias = activeDirectionalBias) {
  // 2026-09-04: statusbar container restored. The earlier removal orphaned
  // renderModeBadge, which is the market-regime indicator (RANGE / TRANSITION)
  // required by test_analysis_mode_badge and test_analysis_workbench — it is
  // functional UI, not a decorative banner.
  const el = document.getElementById("analysis-statusbar");
  if (!el) return;
  if (tone === "loading") {
    // Keep a single indicator alive across the debounce, read and task receipt.
    const pending = el.querySelector(".status-loading");
    if (pending) {
      if (pending.textContent !== message) pending.textContent = message;
      return;
    }
    el.innerHTML = statusBanner(message, tone);
    return;
  }
  const badge = renderModeBadge(mode, secondarySeries, directionalBias);
  el.innerHTML = `${statusBanner(message, tone)}${badge}`;
}

function renderModeBadge(mode, secondarySeries = null, directionalBias = activeDirectionalBias) {
  const phase = classifyVolatilityPhase(secondarySeries);
  if (!phase || !directionalBias) {
    return "";
  }

  const rc = activeRangeClassification || {};
  const proximity = rc.boundary_proximity || "";

  // --- Status line ---
  let statusLine;
  if (directionalBias.key === "unavailable") {
    statusLine = "方向待确认";
  } else if (proximity === "near_low" && directionalBias.key === "bullish") {
    statusLine = "区间下沿 · 偏多";
  } else if (proximity === "near_low" && directionalBias.key === "bearish") {
    statusLine = "区间下沿 · 偏空";
  } else if (proximity === "near_high" && directionalBias.key === "bearish") {
    statusLine = "区间上沿 · 偏空";
  } else if (proximity === "near_high" && directionalBias.key === "bullish") {
    statusLine = "区间上沿 · 偏多";
  } else if (directionalBias.key === "bullish") {
    statusLine = "区间偏多";
  } else if (directionalBias.key === "bearish") {
    statusLine = "区间偏空";
  } else {
    statusLine = "区间震荡";
  }
  if (phase.key === "compression") {
    statusLine += " · 波动压缩";
  } else if (phase.key === "expansion_confirmed") {
    statusLine += " · 波动扩张";
  } else if (phase.key === "cooling") {
    statusLine += " · 波动回落";
  }

  // --- Inline SVG icons (avoid platform-dependent emoji / textual arrows) ---
  const rangeIcon = `
    <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <rect x="4" y="11" width="4" height="2" rx="1" fill="currentColor" />
      <rect x="10" y="8" width="4" height="8" rx="1" fill="currentColor" opacity="0.7" />
      <rect x="16" y="6" width="4" height="12" rx="1" fill="currentColor" opacity="0.45" />
    </svg>
  `;
  const transitionIcon = `
    <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path d="M3 14 L9 14 L12 8 L15 18 L21 12" fill="none" stroke="currentColor"
            stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
  `;
  const arrowIcon = `
    <svg viewBox="0 0 16 16" aria-hidden="true" focusable="false">
      <path d="M3 8 H12 M9 5 L12 8 L9 11" fill="none" stroke="currentColor"
            stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
  `;

  // --- Build three-zone output ---
  if (mode === "range") {
    return `
      <div class="status-mode-badge range-mode" data-mode="range">
        <span class="regime-icon" aria-hidden="true">${rangeIcon}</span>
        <div class="regime-info">
          <span class="regime-eyebrow">市场状态 · RANGE</span>
          <span class="regime-title">${escapeHtml(statusLine)}</span>
        </div>
        <a class="regime-action" href="${escapeHtml(appState.structureHref)}" data-page-link="${appState.group}-structure">
          <span>查看形态结构页</span>
          ${arrowIcon}
        </a>
      </div>
    `;
  }
  if (mode === "transition") {
    return `
      <div class="status-mode-badge transition-mode" data-mode="transition">
        <span class="regime-icon" aria-hidden="true">${transitionIcon}</span>
        <div class="regime-info">
          <span class="regime-eyebrow">市场状态 · TRANSITION</span>
          <span class="regime-title">${escapeHtml(statusLine)}</span>
        </div>
      </div>
    `;
  }
  return "";
}

function setReadPending(isBusy) {
  const root = document.getElementById("page-root");
  if (root) root.dataset.analysisFetchState = isBusy ? "reading" : "idle";
}

const ANALYSIS_CHART_IDS = [
  "analysis-price-chart",
  "analysis-vegas-chart",
  "analysis-boll-chart",
  "analysis-rsi-chart",
  "analysis-volume-chart",
  "analysis-macd-chart",
];

// Cold reads and switches use the actual nine headings. Only these static
// labels are safe to show before the new instrument and timeframe are verified.
const SIGNAL_HEADINGS = {
  "ema-trend": { key: "ema-trend", title: "EMA 6", label: "均线趋势" },
  "adx": { key: "adx", title: "ADX", label: "趋势强度" },
  "macd": { key: "macd", title: "MACD", label: "柱状动量" },
  "rsi": { key: "rsi", title: "RSI 14", label: "相对强弱" },
  "volatility": { key: "volatility", title: "BOLL / ATR", label: "波动率" },
  "vwap": { key: "vwap", title: "VWAP", label: "成交成本" },
  "obv": { key: "obv", title: "OBV", label: "量能" },
  "kdj": { key: "kdj", title: "KDJ", label: "随机指标" },
  "cci": { key: "cci", title: "CCI 20", label: "价格偏离" },
};

function analysisLoadingCards() {
  return Object.values(SIGNAL_HEADINGS).map(({title, label}) => `
    <article class="signal-card analysis-skeleton-card" aria-hidden="true">
      <div class="card-head-inline"><strong>${title}</strong><small class="signal-label">${label}</small></div>
      <div class="analysis-value-slot"></div>
      <div class="analysis-copy-slot"></div>
    </article>
  `).join("");
}

function stopAnalysisWarmup() {
  warmupController?.abort();
  warmupController = null;
}

function warmAfterPaint(token) {
  // One matrix per settled selection. An unchanged automatic read must not
  // submit the same combinations every minute.
  if (warmupController || !isRunActive(token) || document.hidden) return;
  warmupController = new AbortController();
  scheduleAnalysisMatrixWarmup({
    instruments: appState.instruments,
    selectedInstrumentId: appState.selectedInstrumentId,
    selectedTimeframe: appState.selectedTimeframe,
    signal: warmupController.signal,
  });
}

function clearChartCaptions() {
  for (const key of ["window", "vegas", "boll", "rsi", "volume", "macd"]) {
    const copy = document.getElementById(`analysis-${key}-copy`);
    if (!copy) continue;
    // The caption element survives a scope change, including its native tooltip.
    copy.removeAttribute("title");
    copy.removeAttribute("aria-label");
    copy.textContent = "";
  }
}

function beginAnalysisTransition(message = "正在准备分析", reset = false) {
  if (!reset) updateFlow?.(appState);
  stopAnalysisWarmup();
  // Clear both the previous quote and its freshness before the debounced
  // read. A failed request must never leave another ticker's live badge.
  if (markInstrumentId !== appState.selectedInstrumentId) {
    cancelMarkRead();
    displayLatestMark(null);
  }
  if (appState.instrument.priceKind === "last") {
    const source = document.getElementById("analysis-quote-source");
    if (source) source.textContent = spotSource();
  }
  workbench?.beginContext(analysisContextKey(), reset);
  if (workbench?.hasData()) { renderAnalysisStatus(message, "loading"); return; }
  activeRangeClassification = null;
  activeDirectionalBias = null;
  const root = document.getElementById("page-root");
  root?.classList.add("analysis-is-transitioning");
  destroyChartsForPage?.("analysis-");
  const summary = document.getElementById("analysis-summary");
  if (summary) summary.textContent = "";
  // Only the last closed bar and range depend on the chosen chart window.
  for (const id of ["analysis-mark-close", "analysis-mark-aux"]) {
    const element = document.getElementById(id);
    if (element) element.textContent = "—";
  }
  const cards = document.getElementById("analysis-signal-cards");
  if (cards && !cards.querySelector(".analysis-skeleton-card")) cards.innerHTML = analysisLoadingCards();
  clearChartCaptions();
  ANALYSIS_CHART_IDS.forEach((id) => {
    const canvas = document.getElementById(id);
    const wrap = canvas?.closest(".chart-wrap") || document.querySelector(`[data-analysis-chart-id="${id}"]`);
    if (!wrap) return;
    wrap.dataset.analysisChartId = id;
    // A quiet plot grid keeps the space without suggesting a price path.
    if (!wrap.querySelector(".chart-skeleton")) {
      wrap.innerHTML = '<div class="chart-skeleton" aria-hidden="true"></div>';
    }
  });
  renderAnalysisStatus(message, "loading");
}

const ANALYSIS_CHART_A11Y = {
  "analysis-price-chart": "价格与 EMA 趋势图",
  "analysis-vegas-chart": "Vegas 通道图",
  "analysis-boll-chart": "布林带波动率图",
  "analysis-rsi-chart": "RSI 动量图",
  "analysis-volume-chart": "成交量图",
  "analysis-macd-chart": "MACD 动量图",
};

function restoreAnalysisCanvas(id) {
  const wrap = document.querySelector(`[data-analysis-chart-id="${id}"]`);
  if (wrap && !wrap.querySelector("canvas")) {
    const label = ANALYSIS_CHART_A11Y[id] || "分析图表";
    wrap.innerHTML = `<canvas id="${id}" role="img" aria-label="${label}"></canvas>`;
  }
  return document.getElementById(id);
}

function finishAnalysisTransition() {
  document.getElementById("page-root")?.classList.remove("analysis-is-transitioning");
}

function nextAnimationFrame() {
  const signal = pageController?.signal;
  return new Promise((resolve) => {
    if (signal?.aborted) { resolve(); return; }
    let frame;
    const finish = () => { cancelAnimationFrame(frame); signal?.removeEventListener("abort", finish); resolve(); };
    frame = requestAnimationFrame(finish);
    signal?.addEventListener("abort", finish, { once: true });
  });
}

async function renderChartBatch(defs, token = activeRenderToken) {
  // Let inexpensive charts share a frame. Stop after two draws or half
  // a 60 Hz frame, whichever comes first. Unchanged charts need no frame.
  let started = performance.now();
  let draws = 0;
  for (const [index, [key, , config]] of defs.entries()) {
    if (!isRunActive(token)) return;
    const canvas = restoreAnalysisCanvas(`${key}-chart`);
    if (!canvas?.isConnected) continue;
    // A single valid point has no line segment. Preserve dataset positions
    // for inspection and fill targets, including the first mature EMA.
    for (const dataset of config.data.datasets) {
      if (dataset.type !== "line" || dataset.renderAsCandles) continue;
      const first = dataset.data.findIndex(Number.isFinite);
      if (first >= 0 && first === dataset.data.findLastIndex(Number.isFinite)) dataset.pointRadius = 3;
    }
    // Filter only legend entries. Removing datasets would shift inspection
    // targets and change which two lines a Vegas band fills between.
    const plugins = (config.options ??= {}).plugins ??= {};
    const labels = (plugins.legend ??= {}).labels ??= {};
    const include = labels.filter;
    labels.filter = (item, data) => {
      const series = data.datasets[item.datasetIndex];
      return (!include || include(item, data)) &&
        (series?.renderAsCandles || series?.data.some(Number.isFinite));
    };
    if (key === "analysis-macd" || key === "analysis-rsi" || key === "analysis-vegas") {
      const hasData = (config.data?.datasets || []).some((dataset) =>
        (dataset.data || []).some((value) => value !== null && value !== undefined && Number.isFinite(Number(value))));
      const wrap = canvas.closest(".chart-wrap");
      let notice = wrap?.querySelector(".analysis-chart-empty");
      const message = key === "analysis-vegas" ? "暂无可绘制的均线"
        : key === "analysis-rsi" ? "RSI 暂无可用数据" : "MACD 暂无可用数据";
      if (!hasData) {
        if (!notice && wrap) {
          notice = document.createElement("div");
          notice.className = "analysis-chart-empty";
          notice.setAttribute("role", "status");
          notice.textContent = message;
          wrap.appendChild(notice);
        }
        config.options = { ...config.options, scales: { x: { display: false }, y: { display: false } },
          plugins: { ...config.options?.plugins, referenceLines: { annotations: [] }, legend: { display: false } } };
        canvas.setAttribute("aria-label", message);
      } else {
        notice?.remove();
        canvas.setAttribute("aria-label", ANALYSIS_CHART_A11Y[`${key}-chart`]);
      }
    }
    const prepared = workbench ? workbench.chartConfig(key, config) : config;
    if (!prepared) continue;
    renderChart(key, canvas, prepared);
    draws += 1;
    if (draws >= 2 || performance.now() - started >= 8) {
      if (index + 1 < defs.length) await nextAnimationFrame();
      started = performance.now();
      draws = 0;
    }
  }
}

function analysisReady(bundle) {
  return chartWindowReady(bundle, appState.selectedTimeframe)
    && (!bundle.view_window || bundle.view_window === appState.selectedViewWindow)
    && (bundle.decision_state ?? "ready") === "ready"
    && (bundle.candle_contract_version !== "analysis-closed-decimal-v1" || Boolean(bundle.publication_id));
}

async function loadAll(force = false, token = activeRenderToken, {background = false, signal: outerSignal} = {}) {
  if (!isRunActive(token)) return { status: "aborted", data: null, refreshed: false, error: null };
  if (!background && (force || !isMarkFresh(latestDisplayedMark))) {
    void enhanceLatestMark(token, { preferLive: true });
  }
  if (!background) { activeRangeClassification = null; activeDirectionalBias = null; }
  setReadPending(true);
  analysisRequestPending = true;
  try {
    abortController?.abort();
    abortController = new AbortController();
    const requestSignal = outerSignal ? AbortSignal.any([abortController.signal, outerSignal]) : abortController.signal;
    let bundle = await api.getAnalysisBundle(
      appState.selectedInstrumentId,
      appState.selectedTimeframe,
      appState.selectedViewWindow,
      { force: true, signal: requestSignal },
    );
    if (!isRunActive(token)) return { status: "aborted", data: null, refreshed: false, error: null };

    checkReferenceInstrument(bundle, appState.selectedInstrumentId);
    const previousPublication = bundle?.publication_id;
    const cached = analysisCache.get(analysisContextKey());
    const needsRefresh = force || !analysisReady(bundle);
    if (background && !needsRefresh && workbench?.hasData()
      && cached?.renderedKey === JSON.stringify(bundle)) {
      warmAfterPaint(token);
      return {status: "ready", data: bundle, refreshed: false, error: null};
    }
    if (needsRefresh) {
      // Do not put incomplete evidence or the previous chart on screen.
      if (background || workbench?.hasData()) beginAnalysisTransition("正在更新分析", true);
      let taskKey = force ? null : bundle?.refresh_task_key;
      if (!taskKey) {
        const receipt = await api.precomputeHint({
          current_page: "analysis",
          instrument_id: appState.selectedInstrumentId,
          timeframe: appState.selectedTimeframe === "1M" ? "30d" : appState.selectedTimeframe,
          view_window: appState.selectedViewWindow,
          visible: true,
          candidates: ["analysis"],
          reason: force ? "analysis_manual_reload" : "analysis_bundle_read",
          priority: force ? 2 : 3,
        }, {
          signal: requestSignal,
          timeoutMs: 10000,
        });
        if (!isRunActive(token)) return { status: "aborted" };
        taskKey = receipt?.queued_keys?.[0] || null;
      }
      if (!taskKey) throw new Error("分析刷新任务未创建");
      renderAnalysisStatus("正在更新分析", "loading");
      await waitForPrecomputeTask(taskKey, {
        signal: requestSignal,
        intervalMs: 1000,
        waitForCompletion: true,
        maxAttempts: 90,
      });
      if (!isRunActive(token)) return { status: "aborted" };
      invalidateCache("/analysis/bundle");
      bundle = await api.getAnalysisBundle(
        appState.selectedInstrumentId,
        appState.selectedTimeframe,
        appState.selectedViewWindow,
        { force: true, signal: requestSignal },
      );
      if (!isRunActive(token) || requestSignal.aborted) return { status: "aborted" };
      if (!analysisReady(bundle)) {
        throw new Error("交易判断任务结束，但完整分析快照尚未发布");
      }
      if (bundle.candle_contract_version === "analysis-closed-decimal-v1"
        && (!bundle.publication_id || previousPublication && bundle.publication_id === previousPublication)) {
        throw new Error("分析任务结束，但新的完整快照尚未发布");
      }
    }

    const result = await publishAnalysisBundle(bundle, token);
    if (!requestSignal.aborted && result.status === "ready") warmAfterPaint(token);
    return result;
  } catch (error) {
    if (error?.name === "AbortError") {
      return { status: "aborted", data: null, refreshed: false, error: null };
    }
    if (!isRunActive(token)) {
      return { status: "aborted", data: null, refreshed: false, error: null };
    }
    if (workbench?.hasData()) beginAnalysisTransition("", true);
    workbench?.failed();
    document.getElementById("analysis-summary").textContent = "";
    document.getElementById("analysis-signal-cards").replaceChildren();
    for (const id of ANALYSIS_CHART_IDS) {
      const wrap = document.querySelector(`[data-analysis-chart-id="${id}"]`);
      if (wrap) wrap.innerHTML = '<div class="empty-state">暂时无法显示</div>';
    }
    clearChartCaptions();
    renderAnalysisStatus("", "neutral");
    finishAnalysisTransition();
    return { status: "error", data: null, refreshed: false, error };
  } finally {
    if (isRunActive(token)) { analysisRequestPending = false; setReadPending(false); }
  }
}

/** Shared reading for the workspace; uses this page's existing formulas and text. */
export function readAnalysisEvidence(bundle, { includeCharts = false } = {}) {
  const candles = normalizeOhlcCandles(bundle?.candles || []);
  if (!candles.length) return [];
  const a = calcAnalysis(candles, bundle);
  const close = a.closes.at(-1);
  const last = (values) => values?.at(-1) ?? null;
  const rows = [
    { key: "trend", title: "均线趋势", text: trendInterpretation(close, last(a.ema6), last(a.ema24), last(a.ema52), a.trendSampleCount, last(a.sma50), last(a.sma200), a.smaBasis, a.smaComparisonClose, a.smaComparisonAt) },
    { key: "strength", title: "趋势强度", text: adxInterpretation(last(a.adxValues.adxValues), last(a.adxValues.plusDi), last(a.adxValues.minusDi)) },
    { key: "rsi", title: "RSI 动量", text: rsiReading(last(a.rsiValues)).detail },
    { key: "macd", title: "MACD 动量", text: macdHasSignal(a.macdValues) ? macdInterpretation(last(a.macdValues.hist), last(a.macdValues.line), last(a.macdValues.signal), a.macdValues.hist.at(-2) ?? null) : "MACD 暂无可用数据" },
    { key: "volatility", title: "波动状态", text: volatilityLevel(bandwidthPercent(last(a.boll.width)), last(a.atrValues), close).text },
    { key: "volume", title: "量能确认", text: volumeInterpretation(a.volumes) },
  ];
  const line = (label, values, tone) => ({ label, values, tone, type: "line" });
  const volumes = includeCharts ? a.volumes : [];
  const volumeMean = includeCharts ? sma(volumes.map((value) => value ?? 0), 20)
    .map((value, index) => index < 19 || volumes.slice(index - 19, index + 1).some((item) => item === null) ? null : value) : [];
  const charts = includeCharts ? {
    // 均线趋势图同时画本周期 EMA6/24/52与 SMA50/200（周/日引用口径）。
    // SMA 预热期返回 null，图形按断点处理，不用 0 或前值补造。
    // 只有日线周期（或显式引用日线来源）才画 SMA 曲线；非日线周期画一条
    // "本周期 SMA"就是错误身份——宁可少一条线，也不给假均线。
    // 只有**本周期就是日线**时才把 SMA 画进趋势图：日线 SMA 序列按日对齐，
    // 直接叠到周线/4h 图上会与横轴错位（那是画错而不是少画）。非日线周期只给
    // 读数与来源说明，图上不画。
    trend: { series: [line("收盘", a.closes, "ink"), line("EMA6", a.ema6, "ema-6"), line("EMA24", a.ema24, "ema-24"), line("EMA52", a.ema52, "ema-52"),
      ...(a.smaBasis === "daily"
        ? [line("SMA50", a.sma50, "bull"), line("SMA200", a.sma200, "bear")]
        : [])] },
    strength: { series: [line("ADX", a.adxValues.adxValues, "accent"), line("+DI", a.adxValues.plusDi, "bull"), line("−DI", a.adxValues.minusDi, "bear")], thresholds: [25], floorZero: true },
    rsi: { series: [line("RSI14", a.rsiValues, "accent")], domain: [0, 100], thresholds: [30, 70] },
    macd: { series: [{ label: "柱", values: a.macdValues.hist, type: "bar", tone: "direction" }, line("DIF", a.macdValues.line, "accent"), line("DEA", a.macdValues.signal, "info")], thresholds: [0] },
    volatility: { series: [line("收盘", a.closes, "ink"), line("上轨", a.boll.upper, "info"), line("中轨", a.boll.middle, "accent"), line("下轨", a.boll.lower, "info")] },
    volume: { series: [{ label: "成交量", values: volumes, type: "bar", tone: "muted" }, line("均量20", volumeMean, "accent")], thresholds: [0], floorZero: true },
  } : null;
  return rows.map((row) => ({ ...row, tone: signalTone(row.text),
    ...(charts ? { chart: { ...charts[row.key], times: candles.map((candle) => candle.ts_open) } } : {}),
  }));
}

function analysisContextKey() {
  return `${appState.selectedInstrumentId}:${appState.selectedTimeframe}:${appState.selectedViewWindow}`;
}
async function publishAnalysisBundle(bundle, token) {
  if (!isRunActive(token)) return { status: "aborted" };
  checkReferenceInstrument(bundle, appState.selectedInstrumentId);
  const profile = getWindowProfile(appState.selectedTimeframe, appState.selectedViewWindow);
  const minCandles = minCandlesFor(appState.selectedTimeframe);
    const bundleMode = bundle?.mode ?? null;
    activeRangeClassification = bundle || null;

    if (!isRunActive(token)) return { status: "aborted", data: null, refreshed: false, error: null };
    const candlesPayload = { candles: bundle.candles || [] };
    let markPayload = bundle.mark || null;
    let allCandles = normalizeOhlcCandles(candlesPayload.candles || []);
    if (!allCandles.length) {
      throw new Error(bundle.status_message || "本轮分析未取得有效K线");
    }
    const calcCandles = allCandles.slice(-profile.calcBars);
    const candles = calcCandles.slice(-profile.visibleBars);
    const cacheKey = `${appState.selectedInstrumentId}:${appState.selectedTimeframe}:${appState.selectedViewWindow}`;
    const contentKey = JSON.stringify([bundle.candles, bundle.core_indicator_series, bundle.secondary_indicator_series]);
    const cached = analysisCache.get(cacheKey);
    let analysis = cached?.contentKey === contentKey ? cached.analysis : null;
    if (!analysis) {
      analysis = sliceAnalysisForDisplay(calcAnalysis(calcCandles, bundle), profile.visibleBars);
      if (analysisCache.size >= MAX_ANALYSIS_CACHE) analysisCache.delete(analysisCache.keys().next().value);
      analysisCache.set(cacheKey, { contentKey, analysis });
    }
    const bundleSecondary = bundle.secondary_indicator_series?.bbands_width?.length === calcCandles.length
      ? { bbands_width: analysis.boll.width } : null;
    const labels = buildLabels(candles, appState.selectedTimeframe);
    const close = analysis.closes.at(-1) || 0;
    const emaRegime = classifyEmaRegime({
      closes: analysis.closes,
      ema6: analysis.ema6,
      ema24: analysis.ema24,
      ema52: analysis.ema52,
      atrValues: analysis.atrValues,
      sampleCount:analysis.trendSampleCount,
    });
    const trendText = trendInterpretation(close, analysis.ema6.at(-1), analysis.ema24.at(-1), analysis.ema52.at(-1),
      analysis.trendSampleCount, analysis.sma50?.at(-1), analysis.sma200?.at(-1),
      analysis.smaBasis, analysis.smaComparisonClose, analysis.smaComparisonAt);
    const rsi = rsiReading(analysis.rsiValues.at(-1));
    const rsiText = rsi.detail;
    // 2026-11-16（审查 P1-1）：无判别力时不得把归零残差解释成「位于零轴」——
    // 那是把「无读数」说成了「读数为零」，同属伪造结论。摘要与图表同步降级。
    const macdText = macdHasSignal(analysis.macdValues)
      ? macdInterpretation(
        analysis.macdValues.hist.at(-1) ?? null,
        analysis.macdValues.line.at(-1) ?? null,
        analysis.macdValues.signal.at(-1) ?? null,
        analysis.macdValues.hist.at(-2) ?? null,
      )
      : null;
    const macdDesc = macdText ?? "MACD 暂无可用数据";
    const adxValue = analysis.adxValues.adxValues.at(-1) ?? null;
    const plusDiValue = analysis.adxValues.plusDi.at(-1) ?? null;
    const minusDiValue = analysis.adxValues.minusDi.at(-1) ?? null;
    const adxText = adxInterpretation(adxValue, plusDiValue, minusDiValue);
    const bollWidthPct = bandwidthPercent(analysis.boll.width.at(-1));
    const atrValue = analysis.atrValues.at(-1) ?? null;
    const volReading = volatilityLevel(bollWidthPct, atrValue, close);
    const volText = volReading.text;
    const widthLabel = bollWidthPct === null ? "待确认" : bollWidthPct>0 && bollWidthPct<.01 ? "<0.01%" : `${formatNumber(bollWidthPct,2)}%`;
    const atrLabel = Number.isFinite(atrValue) ? formatNumber(atrValue) : "待确认";
    const vegasText = referenceVegas(analysis, candles.at(-1));
    const obvText = obvInterpretation(analysis.obvValues, analysis.closes);
    const vwap50 = analysis.vwapValues?.vwap50?.at(-1);
    const vwap100 = analysis.vwapValues?.vwap100?.at(-1);
    const vwapSpread = analysis.vwapValues?.spreadPct?.at(-1) ?? null;
    const vwapSlope = analysis.vwapValues?.slope10?.at(-1) ?? null;
    const vwapText = vwapInterpretation(close, vwap50, vwap100, vwapSlope, vwapSpread);
    const kValue = analysis.kdjValues.k.at(-1) ?? null;
    const dValue = analysis.kdjValues.d.at(-1) ?? null;
    const jValue = analysis.kdjValues.j.at(-1) ?? null;
    const kdjText = kdjInterpretation(kValue, dValue, jValue, analysis.kdjValues.k.at(-2) ?? null, analysis.kdjValues.d.at(-2) ?? null);
    const cciValue = analysis.cciValues.at(-1) ?? null;
    const cciText = cciInterpretation(cciValue);
    const latestCandle = candles.at(-1);
    activeDirectionalBias = classifyDirectionalBias({
      close,
      ema6: analysis.ema6.at(-1),
      ema24: analysis.ema24.at(-1),
      ema52: analysis.ema52.at(-1),
      emaReady:analysis.trendSampleCount>=52,
      rsi: analysis.rsiValues.at(-1) ?? null,
      macdHist: analysis.macdValues.hist.at(-1) ?? null,
      macdLine: analysis.macdValues.line.at(-1) ?? null,
      adx: adxValue,
      plusDi: plusDiValue,
      minusDi: minusDiValue,
      vwap50: Number.isFinite(vwap50) ? vwap50 : null,
      vwap100: Number.isFinite(vwap100) ? vwap100 : null,
      obvLatest: analysis.obvValues.at(-1),
      obvBaseline: analysis.obvBaseline,
    });
    if (bundle.decision_state === "pending") activeDirectionalBias = null;

    const riskNote = emaRegime.state === "risk_hot" ? "追高风险上升。"
      : emaRegime.state === "risk_cold" ? "追空风险上升。" : "";
    document.getElementById("analysis-summary").textContent = bundle.decision_state === "pending"
      ? "行情判断更新中。" : `${TREND_VERDICTS[emaRegime.state]}，${rsi.label}。${riskNote}`;
    const rsiLevels = analysis.rsiValues.some(Number.isFinite) ? [30, 70] : [];
    const windowCopy = document.getElementById("analysis-window-copy");
    windowCopy.textContent = `收盘 ${formatNumber(close)} · 最近 ${candles.length} 根`;
    windowCopy.title = emaRegime.summary;
    document.getElementById("analysis-vegas-copy").textContent = vegasText;
    document.getElementById("analysis-boll-copy").textContent = `宽度 ${widthLabel} · ATR ${atrLabel} · 20 根带宽`;
    document.getElementById("analysis-rsi-copy").textContent = rsiLevels.length
      ? `RSI 14 · ${rsiLevels.join(" / ")} 参考线 · 最近 ${candles.length} 根` : "RSI 14";
    document.getElementById("analysis-volume-copy").textContent =
      volumeInterpretation(analysis.volumes, { chartCaption: true });
    document.getElementById("analysis-macd-copy").textContent = `12 / 26 / 9 · 柱 DIF − DEA · 最近 ${candles.length} 根`;

    displayLatestMark(markPayload, { fromBundle: true });
    document.getElementById("analysis-mark-close").textContent = formatNumber(close);
    document.getElementById("analysis-mark-aux").textContent = latestCandle ? `${formatNumber(latestCandle.low)} - ${formatNumber(latestCandle.high)}` : "-";

    // UI3-SEM-001: every hero value carries an explicit unit tag (量纲) so a
    // price level, a bounded score and a raw cumulative quantity are never
    // read as the same kind of number. OBV gets magnitude formatting instead
    // of a 14-digit raw integer.
    const indicatorNumber=(value,digits=2)=>Number.isFinite(value) ? formatNumber(value,digits) : "待确认";
    const cards = [
      {
        ...SIGNAL_HEADINGS["ema-trend"], unit: "价格 · USDT",
        value: indicatorNumber(analysis.ema6.at(-1)), desc: trendText,
        tone: emaRegime.tone, toneLabel: emaRegime.label,
        viz: analysisSpark("ema", "EMA 6", analysis.ema6, candles),
      },
      {
        ...SIGNAL_HEADINGS["adx"], unit: "ADX / +DI / -DI · 0–100",
        value: [adxValue, plusDiValue, minusDiValue].map(v => indicatorNumber(v, 1)).join(" / "),
        desc: adxText, tone: signalTone(adxText),
        toneLabel: ![adxValue, plusDiValue, minusDiValue].every(Number.isFinite) ? "待确认"
          : adxValue < 20 ? "趋势弱" : adxValue < 25 ? "强度过渡" : "趋势强",
        viz: analysisAdxViz(adxValue, plusDiValue, minusDiValue),
      },
      {
        ...SIGNAL_HEADINGS["macd"], unit: "价差 · USDT",
        value: macdText ? indicatorNumber(analysis.macdValues.hist.at(-1)) : "待确认", desc: macdDesc,
        tone: signalTone(macdDesc), toneLabel: signalLabel(macdDesc),
        viz: macdText ? analysisSpark("macd", "MACD 柱", analysis.macdValues.hist, candles, { zeroLine: true, bars: true }) : "",
      },
      {
        ...SIGNAL_HEADINGS["rsi"], unit: "0–100 水平分",
        value: indicatorNumber(analysis.rsiValues.at(-1)), desc: rsiText,
        tone: signalTone(rsiText), toneLabel: signalLabel(rsiText),
        viz: analysisSpark("rsi", "RSI 14", analysis.rsiValues, candles),
      },
      {
        ...SIGNAL_HEADINGS["volatility"], unit: "带宽 % / ATR USDT",
        value: `${widthLabel} / ${atrLabel}`, desc: volText, tone: "neutral", toneLabel: volReading.label,
        viz: analysisSpark("width", "布林带宽", analysis.boll.width, candles, { percent: true }),
      },
      {
        ...SIGNAL_HEADINGS["vwap"], unit: "VWAP 50 / 100 · USDT",
        value: `${indicatorNumber(vwap50)} / ${indicatorNumber(vwap100)}`, desc: vwapText,
        tone: signalTone(vwapText), toneLabel: signalLabel(vwapText),
        viz: analysisSpark("vwap", "VWAP 50", analysis.vwapValues.vwap50, candles),
      },
      {
        ...SIGNAL_HEADINGS["obv"], unit: "累计收盘方向量",
        value: Number.isFinite(analysis.obvValues.at(-1)) ? formatMagnitude(analysis.obvValues.at(-1))
          : analysis.trendSampleCount < 2 ? "待确认" : "—",
        desc: obvText, tone: "neutral",
        toneLabel: obvText === "—" ? "" : obvText.includes("分歧") ? "量价分歧" : obvText.includes("同步") ? "量价同向" : "量能变化",
        viz: analysisSpark("obv", "OBV", analysis.obvValues, candles),
      },
      {
        ...SIGNAL_HEADINGS["kdj"], unit: "K、D 0–100，J 可越界",
        value: [kValue, dValue, jValue].map(v => indicatorNumber(v, 1)).join(" / "), desc: kdjText,
        tone: signalTone(kdjText), toneLabel: signalLabel(kdjText),
        viz: analysisSpark("kdj", "K 值", analysis.kdjValues.k, candles),
      },
      {
        ...SIGNAL_HEADINGS["cci"], unit: "偏离读数 · 无固定上下限",
        value: Number.isFinite(cciValue) ? indicatorNumber(cciValue, 1) : "—", desc: cciText,
        tone: "neutral", toneLabel: !Number.isFinite(cciValue) ? "" : cciValue > 0 ? "正向偏离" : cciValue < 0 ? "负向偏离" : "均值位置",
        viz: analysisSpark("cci", "CCI 20", analysis.cciValues, candles, { zeroLine: true }),
      },
    ];
    // Keep the order of partially available values. An entirely missing
    // group needs just one placeholder unless the three DI rows are shown.
    for (const card of cards) {
      if (/[0-9]/.test(card.value)) continue;
      card.unit = "";
      if (card.key !== "adx" && card.value.includes("待确认")) {
        card.value = "待确认";
        if (card.toneLabel === card.value) card.toneLabel = "";
      }
    }
    updateAnalysisCards(cards);

    const instrument = appState.instrument;
    updatePageContext({ status: "" });
    workbench?.update({ analysis, cards, bundle,
      phase: classifyVolatilityPhase(bundleSecondary), direction: activeDirectionalBias,
      descriptions: { vegas: vegasText, volume: volumeInterpretation(analysis.volumes) },
      context: { instrument: instrument?.code || appState.selectedInstrumentId, timeframe: appState.selectedTimeframe },
    });
    if (!isRunActive(token)) return { status: "aborted", data: null, refreshed: false, error: null };
    if (!renderChart) {
      try {
        await ensurePlotting(token);
      } catch (error) {
        if (!isRunActive(token)) return { status: "aborted" };
        for (const id of ANALYSIS_CHART_IDS) {
          const wrap = document.querySelector(`[data-analysis-chart-id="${id}"]`);
          if (wrap) wrap.innerHTML = '<div class="empty-state">绘图模块暂不可用</div>';
        }
        renderAnalysisStatus("已显示指标读数，绘图模块加载失败，可刷新重试", "warning");
        finishAnalysisTransition();
        return { status: "error", data: null, refreshed: false, error };
      }
    }
    if (!isRunActive(token)) return { status: "aborted" };
    workbench?.observeCharts(observeChartsForPage);
    await renderChartBatch([
      ["analysis-price", document.getElementById("analysis-price-chart"), {
        type: "line",
        axisProfile: "price",
        data: {
          labels,
          datasets: [
            lineDataset("收盘价", analysis.closes, getSeriesColor("收盘价"), { borderWidth: 2.4 }),
            // Short EMA = bright + thin; Long EMA = deep + thick (stable anchor).
            lineDataset("EMA6", analysis.ema6, getSeriesColor("EMA6"), { borderWidth: 1.6 }),
            lineDataset("EMA24", analysis.ema24, getSeriesColor("EMA24"), { borderWidth: 2.0 }),
            lineDataset("EMA52", analysis.ema52, getSeriesColor("EMA52"), { borderWidth: 2.6 }),
            lineDataset("VWAP50", analysis.vwapValues.vwap50, getSeriesColor("VWAP50"), { borderDash: [2, 4], borderWidth: 1.5 }),
            lineDataset("VWAP100", analysis.vwapValues.vwap100, getSeriesColor("VWAP100"), { borderDash: [10, 5], borderWidth: 2.4 }),
          ],
        },
      }],
      ["analysis-vegas", document.getElementById("analysis-vegas-chart"), {
        type: "line",
        axisProfile: "price",
        data: {
          labels,
          datasets: [
            // EMA12 判定线：淡红、加粗、55% 不透明度；与主研究页一致。
            lineDataset("EMA12", analysis.ema12, getSeriesColor("EMA12_signal"), { borderWidth: 3.2, opacity: .55 }),
            lineDataset("快轨 EMA144", analysis.vegasFastLow, getSeriesColor("Vegas_Fast"), { borderWidth: 2.6 }),
            lineDataset("快轨 EMA169", analysis.vegasFastHigh, getSeriesColor("Vegas_Fast"), { fill: "-1", backgroundColor: "rgba(110,155,148,0.12)", borderWidth: 2.6 }),
            lineDataset("慢轨 EMA576", analysis.vegasSlowLow, getSeriesColor("Vegas_Slow"), { borderDash: [8, 5], borderWidth: 2.6 }),
            lineDataset("慢轨 EMA676", analysis.vegasSlowHigh, getSeriesColor("Vegas_Slow"), { fill: "-1", backgroundColor: "rgba(93,78,126,0.10)", borderDash: [8, 5], borderWidth: 2.6 }),
          ],
        },
        options: {
          plugins: {
            legend: { labels: { filter: (item) => ["EMA12", "快轨 EMA144", "快轨 EMA169", "慢轨 EMA576", "慢轨 EMA676"].includes(item.text) } },
          },
        },
      }],
      ["analysis-boll", document.getElementById("analysis-boll-chart"), {
        type: "line",
        axisProfile: "price",
        data: {
          labels,
          datasets: [
            candleDataset("K 线", candles, {
              order: 0,
              // BOLL is a volatility view, not an order-entry view. Keep its
              // candles inside the editorial blue/plum family: rising bodies
              // are pale/outlined while falling bodies are denser/filled, so
              // direction remains legible without relying on red versus green.
              upStrokeColor: themeColor("--info", "#3e6f9f"),
              upColor: "rgba(230, 238, 246, 0.38)",
              downStrokeColor: themeColor("--accent", "#554a78"),
              downColor: "rgba(85, 74, 120, 0.42)",
            }),
            lineDataset("上轨", analysis.boll.upper, themeColor("--info", "#3e6f9f"), {
              order: 2,
              borderDash: [5, 5],
              borderWidth: 1.5,
              fill: 2,
              backgroundColor: "rgba(85, 74, 120, 0.07)",
            }),
            lineDataset("下轨", analysis.boll.lower, themeColor("--info", "#3e6f9f"), {
              order: 2,
              borderDash: [5, 5],
              borderWidth: 1.5,
            }),
            lineDataset("中轨", analysis.boll.middle, themeColor("--accent-strong", "#40365f"), {
              order: 1,
              borderWidth: 2.3,
            }),
          ],
        },
        options: {
          plugins: {
            legend: {
              labels: {
                filter: (item) => ["K 线", "上轨", "中轨", "下轨"].includes(item.text),
                sort: (a, b) => ["K 线", "上轨", "中轨", "下轨"].indexOf(a.text)
                  - ["K 线", "上轨", "中轨", "下轨"].indexOf(b.text),
              },
            },
            tooltip: {
              callbacks: {
                label(context) {
                  if (context.dataset.renderAsCandles) {
                    const candle = candles[context.dataIndex];
                    if (!candle) return "K 线";
                    return [
                      `开 ${formatNumber(candle.open)}`,
                      `高 ${formatNumber(candle.high)}`,
                      `低 ${formatNumber(candle.low)}`,
                      `收 ${formatNumber(candle.close)}`,
                    ];
                  }
                  return `${context.dataset.label}: ${formatNumber(context.parsed.y)}`;
                },
              },
            },
          },
        },
      }],
      ["analysis-rsi", document.getElementById("analysis-rsi-chart"), {
        type: "line",
        axisProfile: "oscillator",
        data: {
          labels,
          datasets: [
            lineDataset("RSI", analysis.rsiValues, getSeriesColor("RSI"), { borderWidth: 2.0 }),
          ],
        },
        options: {
          plugins: {
            referenceLines: {
              annotations: rsiLevels.map(y => ({ type: "horizontalLine", y, dash: [4, 4] })),
            },
          },
        },
      }],
      ["analysis-volume", document.getElementById("analysis-volume-chart"), {
        type: "bar",
        axisProfile: "volume",
        data: { labels, datasets: [barDataset("成交量", analysis.volumes, "rgba(184,146,74,0.7)")] },
      }],
      // 2026-11-17（回归修复）：恢复无条件挂载。空态由既有 mountChart 的 hasData
      // 判定统一处理（追加 .analysis-chart-empty + 隐藏刻度 + 清空 annotation）。
      // 此前用条件挂载跳过整张图，反而让该机制无从执行，破坏既有浏览器契约。
      ["analysis-macd", document.getElementById("analysis-macd-chart"), {
        type: "bar",
        axisProfile: "centeredZero",
        data: {
          labels,
          datasets: [
            barDataset("柱状图", analysis.macdValues.hist, analysis.macdValues.hist.map((value) => value >= 0 ? "rgba(124,155,138,0.55)" : "rgba(194,114,90,0.55)")),
            lineDataset("MACD", analysis.macdValues.line, getSeriesColor("MACD"), { borderWidth: 2.0 }),
            lineDataset("信号线", analysis.macdValues.signal, getSeriesColor("信号线"), { borderDash: [7, 4], borderWidth: 1.8 }),
          ],
        },
      }],
    ], token);
    // 2026-11-17（回归修复）：删除此前用 innerHTML 覆盖 chart-wrap 的做法。
    // 既有机制已完整处理 MACD 空态——mountChart 的 hasData 判定会追加
    // .analysis-chart-empty（文案「MACD 暂无可用数据」）并隐藏刻度、清空 annotation。
    // 用 innerHTML 覆盖会摧毁该结构与 canvas，导致 .analysis-chart-empty 消失。
    if (!isRunActive(token)) return { status: "aborted" };
    // Only degraded reads announce themselves. A healthy load renders no
    // banner at all: the charts, the mark price and the regime badge below
    // already show the data arrived, so "数据已就绪" spent a full row of
    // attention confirming what the user can see. statusBanner() returns ""
    // for an empty message, leaving just the mode badge in the statusbar.
    const degradedSamples = allCandles.length < minCandles;
    renderAnalysisStatus(
      degradedSamples ? "样本较少，仅显示已满足周期要求的读数" : "",
      degradedSamples ? "warning" : "success",
      bundleMode,
      bundleSecondary,
    );
    finishAnalysisTransition();
    // Publication metadata can change while candles stay identical. Only skip
    // a later paint after this complete bundle has actually rendered.
    if (ANALYSIS_CHART_IDS.every(id => window.Chart?.getChart(document.getElementById(id)))) {
      analysisCache.get(cacheKey).renderedKey = JSON.stringify(bundle);
    }
    return {
      status: bundle.status || "ready",
      data: { candles: candlesPayload.candles || [], mark: markPayload, bundle },
      refreshed: Boolean(bundle.refreshed),
      error: null,
    };
}

// Quote freshness is independent of analysis publication and market direction.
// Never let an older bundle overwrite a more recent live quote.
// Aligned with backend MarketService.LIVE_MARK_MAX_AGE_SECONDS (15s) so the
// UI does not claim "实时" for data the service already considers stale.
const MARK_STALE_AFTER_MS = 15 * 1000;
const MARK_REFRESH_INTERVAL_MS = 5 * 60 * 1000;
const MARK_READBACK_ATTEMPTS = 12;
const SPOT_WAIT_MS = 3000;
const SPOT_READBACK_MS = 30_000;
function isMarkFresh(markPayload) {
  const ageMs = Date.now() - Date.parse(markPayload?.ts_event || "");
  return finiteInputNumber(markPayload?.mark_price) > 0 && !["stale", "unsupported", "unavailable"].includes(markPayload.state) && !markPayload.error_code
    && Number.isFinite(ageMs) && ageMs >= 0 && ageMs < MARK_STALE_AFTER_MS;
}

function cancelMarkRead() {
  markController?.abort();
  markController = null;
  window.clearTimeout(markExpiryTimer);
  markExpiryTimer = null;
  markActivity = "";
}

function applyMarkFreshness(markPayload) {
  window.clearTimeout(markExpiryTimer);
  markExpiryTimer = null;
  const freshnessEl = document.getElementById("analysis-mark-freshness");
  if (!freshnessEl) return;
  const fresh = isMarkFresh(markPayload);
  const value = document.getElementById("analysis-mark-price");
  if (value) value.textContent = fresh ? formatNumber(markPayload.mark_price) : "—";
  const updated = document.getElementById("analysis-mark-updated");
  if (updated) updated.textContent = fresh ? formatDateTime(markPayload.ts_event) : "等待最新报价";
  freshnessEl.textContent = fresh ? "实时" : "尚无报价";
  freshnessEl.className = "chip chip-neutral";
  const next = document.getElementById("analysis-mark-next");
  if (next) next.textContent = markActivity || (fresh ? "自动更新" : "稍后自动重试");
  // A successful live quote gets one refresh when it expires. The slower
  // five-minute timer recovers from failures without a hot retry loop.
  if (fresh && !markPaused && !document.hidden) {
    const remaining = Date.parse(markPayload.ts_event) + MARK_STALE_AFTER_MS - Date.now();
    markExpiryTimer = window.setTimeout(() => {
      if (!isMounted || latestDisplayedMark !== markPayload) return;
      applyMarkFreshness(markPayload);
      if (!isMarkFresh(markPayload)) void refreshMarkOnly();
    }, Math.max(1, remaining));
  }
}

function spotSource() {
  return `OKX 现货 · ${appState.selectedInstrumentId.toUpperCase()}`;
}

function displayLatestMark(payload, options = {}) {
  if (markInstrumentId !== appState.selectedInstrumentId) {
    markInstrumentId = appState.selectedInstrumentId;
    latestDisplayedMark = null;
  }
  const spot = appState.instrument.priceKind === "last";
  const title = document.getElementById("analysis-quote-title");
  if (title) title.textContent = spot ? "现货最新成交价" : "标记价格";
  // A legacy analysis bundle mark is never a verified spot last quote.
  if ((spot && options.fromBundle) || (payload?.instrument_id && payload.instrument_id !== appState.selectedInstrumentId)) payload = null;
  const timestamp = Date.parse(payload?.ts_event || "");
  if (isMarkFresh(payload)
      && (!latestDisplayedMark || timestamp >= Date.parse(latestDisplayedMark.ts_event))) {
    latestDisplayedMark = payload;
  }
  const markPayload = latestDisplayedMark;
  applyMarkFreshness(markPayload);
}

async function enhanceLatestMark(token = activeRenderToken, { preferLive = false } = {}) {
  if (!isRunActive(token) || markController || document.hidden || markPaused) return null;
  const controller = new AbortController();
  markController = controller;
  const instrumentId = appState.selectedInstrumentId;
  const spot = appState.instrument.priceKind === "last";
  // Same-symbol window changes and background analysis reads replace the
  // render token. Neither owns this instrument's independent quote request.
  const active = () => isMounted && markController === controller && !controller.signal.aborted
    && appState.selectedInstrumentId === instrumentId;
  markActivity = "正在获取最新报价";
  applyMarkFreshness(latestDisplayedMark);
  try {
    const readQuote = async (waitMs) => {
      if (spot) {
        const quote = await api.getLatestQuote(instrumentId, {
          preferLive: preferLive && !waitMs, waitMs, signal: controller.signal,
        });
        if (quote?.instrument_id !== instrumentId || quote.price_kind !== "last") {
          return { state: "unavailable" };
        }
        return { ...quote, mark_price: quote.price };
      }
      return api.getLatestMark(instrumentId, {
        preferLive, persistLive: false, force: true,
        signal: controller.signal, timeoutMs: 8000,
      });
    };
    let waitMs;
    let budget = spot ? SPOT_READBACK_MS : MARK_READBACK_ATTEMPTS * 1000;
    while (active()) {
      const markPayload = await readQuote(waitMs);
      if (!active()) return null;
      // The spot API reports whether there is actual work to follow. Older
      // servers and derivative marks still use bounded one-second rereads.
      const tracked = spot && typeof markPayload?.refresh_pending === "boolean";
      if (!tracked) budget = Math.min(budget, MARK_READBACK_ATTEMPTS * 1000);
      const pending = preferLive && !markPayload?.error_code
        && !["unsupported", "unavailable"].includes(markPayload?.state)
        && (tracked ? markPayload.refresh_pending : !isMarkFresh(markPayload));
      markActivity = pending && budget > 0 ? "正在获取最新报价"
        : markPayload?.error_code ? "稍后自动重试" : "";
      displayLatestMark(markPayload, { preferLive });
      if (!pending || budget <= 0) return markPayload;
      waitMs = tracked ? Math.min(budget, SPOT_WAIT_MS) : undefined;
      budget -= waitMs || 1000;
      if (!tracked) await waitForAbortableDelay(1000, controller.signal);
    }
    return null;
  } catch (error) {
    if (active()) {
      markActivity = "稍后自动重试";
      applyMarkFreshness(latestDisplayedMark);
      console.warn("analysis:latest-mark:enhance-failed", error);
    }
    return null;
  } finally {
    if (markController === controller) markController = null;
  }
}

async function refreshMarkOnly() {
  const token = activeRenderToken;
  if (document.hidden || markController || !isRunActive(token)) return;
  if (appState.instrument.priceKind !== "last") invalidateCache("/market-prices/marks/latest");
  return enhanceLatestMark(token, { preferLive: true });
}

function syncToolbarState() {
  if (timeframeDropdown) timeframeDropdown.setValue(appState.selectedTimeframe);
  if (windowDropdown) windowDropdown.setValue(appState.selectedViewWindow);
  document.querySelectorAll(".instrument-pill").forEach(pill => {
    pill.classList.toggle("is-active", pill.dataset.instrumentId === appState.selectedInstrumentId);
  });
}

// Coalesce a burst of taps without delaying an isolated switch by 300 ms.
// The render token and abort signal also protect switches outside this window.
const SWITCH_DELAY_MS = 80;
function debouncedLoadAll() {
  if (analysisDebounceTimer) {
    clearTimeout(analysisDebounceTimer);
    analysisDebounceTimer = null;
  }
  const key = `${appState.selectedInstrumentId}:${appState.selectedTimeframe}:${appState.selectedViewWindow}`;
  lastAnalysisKey = key;
  abortController?.abort();
  const token = ++activeRenderToken;
  beginAnalysisTransition("正在更新分析");
  analysisDebounceTimer = window.setTimeout(() => {
    analysisDebounceTimer = null;
    if (lastAnalysisKey !== key) return;
    loadAll(false, token).catch((error) => {
      if (isRunActive(token)) console.error("analysis:switch-load:error", error);
    });
  }, SWITCH_DELAY_MS);
}

function bindEventHandlers() {
  document.querySelectorAll(".instrument-pill[data-instrument-id]").forEach((button) => {
    button.addEventListener("click", async () => {
      if (!appState.instruments.some(({ id }) => id === button.dataset.instrumentId)) return;
      appState.selectedInstrumentId = button.dataset.instrumentId;
      persistReferenceSelection(appState);
      syncToolbarState();
      debouncedLoadAll();
    }, { signal: pageController.signal });
  });

  const timeframeRoot = document.querySelector('.dropdown[data-dropdown-id="analysis-timeframe"]');
  if (timeframeRoot) {
    timeframeDropdown = mountDropdown(timeframeRoot, {
      items: REFERENCE_TIMEFRAMES.map((t) => ({ value: t, label: t })),
      value: appState.selectedTimeframe,
      placeholder: "选择周期",
      onChange: async (v) => {
        appState.selectedTimeframe = v;
        persistReferenceSelection(appState);
        debouncedLoadAll();
      },
    });
  }
  const windowRoot = document.querySelector('.dropdown[data-dropdown-id="analysis-window"]');
  if (windowRoot) {
    windowDropdown = mountDropdown(windowRoot, {
      items: [
        { value: "short", label: "短窗" },
        { value: "default", label: "默认" },
        { value: "long", label: "长窗" },
      ],
      value: appState.selectedViewWindow,
      placeholder: "选择窗口",
      onChange: async (v) => {
        appState.selectedViewWindow = v;
        persistReferenceSelection(appState);
        debouncedLoadAll();
      },
    });
  }


}

async function refreshAnalysis() {
  if (analysisRequestPending || analysisDebounceTimer || !isMounted) return;
  abortController?.abort();
  const token = ++activeRenderToken;
  beginAnalysisTransition("正在更新分析");
  return loadAll(true, token);
}

const vizEscape = value => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;")
  .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const vizDate = value => String(value || "").slice(0, 16).replace("T", " ");

function analysisAdxViz(adx, plus, minus) {
  const items = [["ADX", adx], ["+DI", plus], ["-DI", minus]];
  const values = items.map(([, value]) => finiteInputNumber(value));
  const rows = items.map(([label], index) => {
    const value = values[index];
    if (value === null) {
      return `<div class="viz-bar-row" data-viz-key="${label}"><span>${label}</span><span class="viz-track is-missing" aria-hidden="true"></span><b>—</b></div>`;
    }
    const width = Math.min(100, Math.max(0, value));
    return `<div class="viz-bar-row" data-viz-key="${label}"><span>${label}</span><span class="viz-track" aria-hidden="true"><i data-viz-value="${vizEscape(value)}" data-zero="${value === 0}" style="width:${width}%"></i></span></div>`;
  }).join("");
  const read = value => value === null ? "待确认" : formatNumber(value, 1);
  return `<div class="signal-viz signal-viz--adx" data-viz-kind="adx" data-viz-values="${vizEscape(values.map(value => value === null ? "" : value).join(","))}" role="img" aria-label="ADX ${read(values[0])}，+DI ${read(values[1])}，-DI ${read(values[2])}，同一 0–100 刻度">${rows}</div>`;
}

function analysisSpark(kind, label, values, candles, { zeroLine = false, bars = false, percent = false } = {}) {
  // Align by candle slot, including missing bars. Never stretch a short tail
  // to impersonate a full window or infer a series from a scalar.
  if (!Array.isArray(values) || values.length !== candles.length) return "";
  const slice = values.slice(-24).map(v => percent ? bandwidthPercent(v) : finiteInputNumber(v));
  const dates = candles.slice(-24).map(candle => candle.ts_open);
  const present = slice.map((value, index) => ({ value, index, date: dates[index] || "" }))
    .filter(point => point.value !== null);
  if (!present.length) return "";
  const W = 160, H = 32, padX = 3, padY = 3;
  const finiteValues = present.map(point => point.value);
  const min = Math.min(...finiteValues), max = Math.max(...finiteValues);
  const maxAbs = Math.max(1e-12, ...finiteValues.map(value => Math.abs(value)));
  const x = index => slice.length <= 1 ? W / 2 : padX + index / (slice.length - 1) * (W - 2 * padX);
  const y = value => zeroLine
    ? H / 2 - value / maxAbs * (H / 2 - padY)
    : max === min ? H / 2 : padY + (max - value) / (max - min) * (H - 2 * padY);
  const reading = value => kind === "obv" ? formatMagnitude(value)
    : formatNumber(value, kind === "cci" || kind === "kdj" ? 1 : 2) + (percent ? "%" : "");
  const last = present.at(-1);
  const aria = `${label}，最近 ${slice.length} 根，${present.length} 个有效点，最新 ${vizDate(last.date)} UTC 值 ${reading(last.value)}`;
  let path = "", markers = "", area = "";
  let segment = "", left = 0;
  for (const point of present) {
    const { value, index, date } = point;
    const px = x(index).toFixed(1), py = y(value).toFixed(1);
    const title = `<title>${vizEscape(vizDate(date))} UTC · ${label} ${vizEscape(reading(value))}</title>`;
    if (bars) {
      const height = value === 0 ? 1 : Math.max(0.75, Math.abs(H / 2 - y(value)));
      const top = H / 2 - (value > 0 ? height : value === 0 ? 0.5 : 0);
      const sign = value > 0 ? "positive" : value < 0 ? "negative" : "flat";
      // A neutral tick denotes an observed zero. A missing slot has no rect.
      markers += `<rect class="viz-${sign}" x="${px - 2}" y="${top.toFixed(2)}" width="4" height="${height.toFixed(2)}" rx="0.7">${title}</rect>`;
      continue;
    }
    const continues = slice[index - 1] != null;
    const ends = slice[index + 1] == null;
    if (!continues) left = px;
    segment += `${continues ? "L" : "M"}${px} ${py} `;
    if (ends) {
      if (continues) {
        path += segment;
        area += `${segment}L${px} ${H} L${left} ${H} Z `;
      }
      segment = "";
    }
    if ((!continues && ends) || point === last) {
      markers += `<circle cx="${px}" cy="${py}" r="0.25">${title}</circle>`;
    }
  }
  const line = path ? `<path class="viz-line" d="${path.trim()}"/>` : "";
  const shade = area && !zeroLine ? `<defs><linearGradient id="spark-${kind}" x2="0" y2="1">
    <stop stop-color="currentColor" stop-opacity=".18"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/>
    </linearGradient></defs><path d="${area}" fill="url(#spark-${kind})"/>` : "";
  const zero = zeroLine ? `<line class="viz-zero" x1="${padX}" x2="${W - padX}" y1="${H / 2}" y2="${H / 2}"/>` : "";
  return `<div class="signal-viz signal-viz--${kind}" data-viz-kind="${kind}" data-viz-points="${present.length}" data-viz-latest="${vizEscape(String(last.value))}" role="img" title="${vizEscape(aria)}" aria-label="${vizEscape(aria)}">
    <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true">${zero}${shade}${line}${markers}</svg>
    ${["kdj","vwap","width"].includes(kind) ? `<small>${label}</small>` : ""}
  </div>`;
}

// Comparing innerHTML with SVG source is unreliable after the browser normalizes
// self-closing elements. Preserve unchanged plots through same-scope refreshes.
const renderedCardPlots = new WeakMap();

function updateAnalysisCards(cards) {
  const container = document.getElementById("analysis-signal-cards");
  if (container.querySelector(".analysis-skeleton-card") || !container.querySelector("[data-workbench-id]")) container.replaceChildren();
  for (const item of cards) {
    const id = `analysis:${item.key}`;
    let card = container.querySelector(`[data-workbench-id="${id}"]`);
    if (!card) {
      card = document.createElement("article"); card.className = "card signal-card";
      card.dataset.workbenchId = id;
      card.innerHTML = `<div class="card-head-inline">
          <strong></strong><small class="signal-label"></small><span data-signal-tone></span>
        </div>
        <div class="signal-reading">
          <p class="signal-value"><span class="signal-number"></span><span class="signal-unit"></span></p>
          <div class="signal-viz-slot" data-signal-viz></div>
        </div>
        <p class="signal-copy"></p>`;
      container.append(card);
    }
    // Keep the complete interpretation for the workbench. Avoid repeating
    // a verdict already visible in this card's heading.
    const prefix = item.toneLabel || "";
    const desc = prefix && (item.desc.startsWith(prefix + "，") || item.desc.startsWith(prefix + "："))
      ? item.desc.slice(prefix.length + 1) : item.desc;
    const number = card.querySelector(".signal-number");
    if (number.textContent !== item.value) {
      number.innerHTML = item.value.split(" / ").map(vizEscape)
        .join(' <span class="signal-divider">/</span> ');
    }
    for (const [selector, value] of [["strong", item.title],
      [".signal-unit", item.unit || ""], [".signal-label", item.label], [".signal-copy", desc]]) {
      const element = card.querySelector(selector);
      if (element.textContent !== value) element.textContent = value;
    }
    const viz = card.querySelector("[data-signal-viz]");
    const vizHtml = item.viz || "";
    if (renderedCardPlots.get(viz) !== vizHtml) {
      viz.innerHTML = vizHtml;
      renderedCardPlots.set(viz, vizHtml);
    }
    const tone = card.querySelector("[data-signal-tone]");
    const html = prefix ? impactChip(item.tone, "", prefix).trim() : "";
    if (tone.innerHTML !== html) tone.innerHTML = html;
    card.dataset.tone = item.tone;
  }
}

export async function renderAnalysis({ commands } = {}) {
  await ensureDeps();
  appState = referenceState(document.body.dataset.page, window.location.search);
  const token = ++activeRenderToken;

  if (!isMounted) {
    setRoot(heroTemplate());
    pageController = new AbortController();
    updateFlow = flowReference(document.getElementById("analysis-order-flow"), pageController.signal);
    workbench = mountAnalysisWorkbench({ root: document.getElementById("page-root"), signal: pageController.signal,
      commands, refresh: refreshAnalysis, busy: () => analysisRequestPending || Boolean(analysisDebounceTimer) });
    for (const [copy, key] of [['window', 'ema-trend'], ['vegas', 'vegas'], ['boll', 'volatility'], ['rsi', 'rsi'], ['volume', 'volume'], ['macd', 'macd']]) {
      const head = document.getElementById(`analysis-${copy}-copy`)?.closest('.section-head');
      if (head) head.dataset.workbenchId = `analysis:${key}`;
    }
    bindEventHandlers();
    markTimer = window.setInterval(refreshMarkOnly, MARK_REFRESH_INTERVAL_MS);
    markPaused = false;
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        stopAnalysisWarmup();
        cancelMarkRead();
      } else {
        void refreshMarkOnly();
      }
    }, { signal: pageController.signal });
    isMounted = true;
  } else {
    syncToolbarState();
  }

  beginAnalysisTransition("正在准备分析");
  const loadPromise = loadAll(false, token).catch((error) => {
    if (isRunActive(token)) console.error("analysis:initial-load:error", error);
  });

  automaticRead?.stop();
  automaticRead = mountAutomaticRead(async ({signal}) => {
    const result = await loadAll(false, ++activeRenderToken, {background: true, signal});
    return result.status !== "error";
  }, {signal: pageController.signal, isBusy: () => analysisRequestPending || Boolean(analysisDebounceTimer)});
  return {
    async unmount() {
      activeRenderToken += 1;
      cancelMarkRead();
      latestDisplayedMark = null; markInstrumentId = null;
      pageController?.abort(); pageController = null;
      updateFlow = null;
      workbench?.destroy(); workbench = null;
      timeframeDropdown?.destroy(); timeframeDropdown = null;
      windowDropdown?.destroy(); windowDropdown = null;
      analysisRequestPending = false;
      if (analysisDebounceTimer) { window.clearTimeout(analysisDebounceTimer); analysisDebounceTimer = null; }
      abortController?.abort();
      abortController = null;
      stopAnalysisWarmup();
      if (markTimer) {
        window.clearInterval(markTimer);
        markTimer = null;
      }
      destroyChartsForPage?.("analysis-");
      activeRangeClassification = null;
      activeDirectionalBias = null;
      isMounted = false;
    },
    async pause() {
      markPaused = true;
      cancelMarkRead();
      stopAnalysisWarmup();
      automaticRead?.pause();
    },
    async resume() {
      markPaused = false;
      automaticRead?.resume();
      await refreshMarkOnly();
    },
    ready: loadPromise,
  };
}
