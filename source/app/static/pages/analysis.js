import { referenceScopeFromUrl } from "./structureReading.js";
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
let persistState;
let errorState;
let escapeHtml;
let formatDateTime;
let formatChartTime;
let formatMagnitude;
let formatNumber;
let impactChip;
let knowledgeTooltip;
let setRoot;
let revealStagger;
let revealContentOnce;
let skeletonPhaseStyle;
let statusBanner;
let statusChip;
let syncStatusbarReadyState;
let updatePageContext;
let chartSkeleton;
let barDataset;
let candleDataset;
let destroyChartsForPage;
let getSeriesColor;
let lineDataset;
let renderChart;
let sanitizeChartSeries = (values) => Array.isArray(values) ? values.map(finiteInputNumber) : [];
let scheduleAnalysisMatrixWarmup;
let waitForPrecomputeTask;
let rangeStateLabel;
let mountDropdown;
let activeRangeClassification = null;
let activeDirectionalBias = null;
let mountAnalysisWorkbench;
let observeChartsForPage;
let workbench = null;
let pageController = null;
let markController = null;
let latestDisplayedMark = null;
let markInstrumentId = null;

async function ensureDeps() {
  if (api && appState && renderChart) {
    return;
  }
  // PERF-R4: 共享 core/ui 模块一律走无版本路径——带 ?v= 与不带是两个 URL，
  // 浏览器会双份下载+双份实例化（同一模块状态被劈成两份）。版本失效由
  // 入口模块（main.js loadPageModule）承担，图内共享模块保持单一实例。
  const [apiModule, stateModule, domModule, chartModule, precomputeModule, rangeModule, dropdownModule, workbenchModule] = await Promise.all([
    import(`../core/api.js`),
    import(`../core/state.js`),
    import(`../core/dom.js`),
    import(`../ui/charts.js`),
    import(`../core/precompute.js`),
    import(`../core/rangeState.js`),
    import(`../ui/dropdown.js`),
    import('./analysisWorkbench.js'),
  ]);
  ({ api, invalidateCache } = apiModule);
  ({ appState, getWindowProfile, persistState } = stateModule);
  ({
    errorState,
    escapeHtml,
    formatChartTime,
    formatDateTime,
    formatMagnitude,
    formatNumber,
    impactChip,
    knowledgeTooltip,
    setRoot,
    revealStagger,
    revealContentOnce,
    skeletonPhaseStyle,
    statusBanner,
    statusChip,
    syncStatusbarReadyState,
    updatePageContext,
    chartSkeleton,
  } = domModule);
  ({
    barDataset,
    candleDataset,
    destroyChartsForPage,
    getSeriesColor,
    lineDataset,
    renderChart,
    sanitizeChartSeries,
    observeChartsForPage,
  } = chartModule);
  ({ scheduleAnalysisMatrixWarmup, waitForPrecomputeTask } = precomputeModule);
  ({ rangeStateLabel } = rangeModule);
  ({ mountDropdown } = dropdownModule);
  ({ mountAnalysisWorkbench } = workbenchModule);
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
    const previous = output[index - 1] || 0;
    if (closes[index] > closes[index - 1]) {
      output.push(previous + (volumes[index] || 0));
    } else if (closes[index] < closes[index - 1]) {
      output.push(previous - (volumes[index] || 0));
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
  const weighted = closes.map((close, index) => ((highs[index] + lows[index] + close) / 3) * (volumes[index] || 0));
  for (let index = 0; index < closes.length; index += 1) {
    weightedSum += weighted[index];
    volumeSum += volumes[index] || 0;
    if (index >= window) {
      weightedSum -= weighted[index - window];
      volumeSum -= volumes[index - window] || 0;
    }
    if (index + 1 >= window && volumeSum > 0) {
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

function classifyEmaRegime({ closes, ema30, ema60, ema90, atrValues, sampleCount }) {
  if(sampleCount<90) return {state:"unavailable",tone:"neutral",label:"排列待确认",summary:"EMA30/60/90 完整周期不足，排列待确认。"};
  const c = closes.at(-1);
  const e30 = ema30.at(-1);
  const e60 = ema60.at(-1);
  const e90 = ema90.at(-1);
  if (![c, e30, e60, e90].every((value) => Number.isFinite(value) && value > 0)) {
    return {state:"unavailable",tone:"neutral",label:"排列待确认",summary:"最近收盘价或均线缺失，排列待确认。"};
  }
  const bullishOrder = e30 > e60 && e60 > e90;
  const bearishOrder = e30 < e60 && e60 < e90;
  const emaMax = Math.max(e30, e60, e90);
  const emaMin = Math.min(e30, e60, e90);
  const spreadPct = c > 0 ? ((emaMax - emaMin) / c) * 100 : 0;
  const atr = atrValues?.at(-1);
  const distAtr = Number.isFinite(atr) && atr > 0 ? Math.abs(c - e30) / atr : null;
  // A price's percentage distance from EMA30 uses EMA30 as the reference.
  const distPct = Math.abs((c - e30) / e30) * 100;
  const extended = (distAtr !== null && distAtr >= 1.5) || distPct >= 3.0;
  const atrDetail = distAtr === null ? "" : ` (${distAtr.toFixed(1)}x ATR)`;

  if (bullishOrder) {
    if (c < e30) return { state: "bullish_pullback", tone: "neutral", label: "多头排列但收盘回落", summary: `EMA 多头排列 · 最近收盘价低于 EMA30 ${distPct.toFixed(1)}%${atrDetail}，上行结构面临回撤。` };
    if (extended) return { state: "risk_hot", tone: "event", label: "多头延续但追高风险", summary: `EMA 多头排列 · 最近收盘价高于 EMA30 ${distPct.toFixed(1)}%${atrDetail}，追高风险上升。` };
    if (spreadPct >= 0.8) return { state: "strong_bullish", tone: "bullish", label: "多头排列", summary: `EMA 多头排列 · 均线间距 ${spreadPct.toFixed(2)}%，趋势结构健康。` };
    return { state: "bullish", tone: "bullish", label: "多头排列", summary: `EMA 多头排列 · 均线间距偏窄 ${spreadPct.toFixed(2)}%，方向向上但动能温和。` };
  }
  if (bearishOrder) {
    if (c > e30) return { state: "bearish_rebound", tone: "neutral", label: "空头排列但收盘反弹", summary: `EMA 空头排列 · 最近收盘价高于 EMA30 ${distPct.toFixed(1)}%${atrDetail}，下行结构面临反弹。` };
    if (extended) return { state: "risk_cold", tone: "event", label: "空头延续但追空风险", summary: `EMA 空头排列 · 最近收盘价低于 EMA30 ${distPct.toFixed(1)}%${atrDetail}，追空风险上升。` };
    if (spreadPct >= 0.8) return { state: "strong_bearish", tone: "bearish", label: "空头排列", summary: `EMA 空头排列 · 均线间距 ${spreadPct.toFixed(2)}%，空头结构清晰。` };
    return { state: "bearish", tone: "bearish", label: "空头排列", summary: `EMA 空头排列 · 均线间距偏窄，空头结构但动能温和。` };
  }

  if (spreadPct <= 0.6) return { state: "neutral", tone: "neutral", label: "均线纠缠", summary: `EMA 均线纠缠 · EMA30/60/90 间距仅 ${spreadPct.toFixed(2)}%，方向优势不足，等待收盘脱离成本带。` };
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
  return text.slice(0, 4);
}

/**
 * 均线趋势解读。
 *
 * 合同（CONTRACTS「当前统一边界」）要求周/日引用**日线 SMA50/200**；4h EMA 参数
 * 候选身份保留。因此这张卡同时给出两组读数，并明确各自周期不足时的状态——不能
 * 用 EMA 顶替 SMA，也不能因为 SMA200 尚在预热就整卡留空（2026-11-21 Codex 复核
 * T02：页面此前只有 EMA30/60，合同要求的两条均线完全不可见）。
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

function trendInterpretation(close, ema30Value, ema60Value, ema90Value, sampleCount, sma50Value, sma200Value, smaBasis, smaComparisonClose, smaComparisonAt) {
  const emaPart = (() => {
    if(sampleCount<90) return "EMA30/60/90 完整周期不足，排列待确认。";
    if (![close,ema30Value,ema60Value,ema90Value].every(v=>Number.isFinite(v) && v>0)) return "EMA30/60/90 当前读数待确认。";
    const position=close>ema30Value ? "上方" : close<ema30Value ? "下方" : "附近";
    if (ema30Value > ema60Value && ema60Value > ema90Value) return `EMA 多头排列；价格在 EMA30 ${position}。`;
    if (ema30Value < ema60Value && ema60Value < ema90Value) return `EMA 空头排列；价格在 EMA30 ${position}。`;
    return "EMA 均线纠缠／交错，尚未形成同向排列。";
  })();
  const smaPart = (() => {
    // 非日线周期没有日线 SMA 来源时必须说明身份，不能写"尚未形成"——
    // 后者会让读者以为再等几根就有了，实际是这个周期的 SMA 根本不是合同口径。
    if (smaBasis === "not_daily_period") {
      return "本周期不提供 SMA50/200（合同要求周／日引用日线 SMA，未引用日线来源时不给该读数）。";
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

function rsiInterpretation(value) {
  if (!Number.isFinite(value)) return "RSI 读数待确认，需完整且有效的计算窗口。";
  if (value >= 75) return "超买风险，动量很强但追高回撤风险上升。";
  if (value >= 60) return "偏多，RSI 处于强势区但尚未极端。";
  if (value > 45) return "中性，RSI 位于45至60之间。";
  if (value > 30) return "偏空，反弹动能仍不足。";
  return "超卖修复，空头惯性较强但存在技术修复弹性。";
}

function macdInterpretation(histValue,lineValue,signalValue,previousHistValue=null) {
  return describeReferenceMacd(histValue,lineValue,signalValue,previousHistValue);
}



function adxInterpretation(adxValue, plusDiValue, minusDiValue) {
  if (![adxValue,plusDiValue,minusDiValue].every(Number.isFinite)) return "当前尚未形成可用的趋势强度读数。";
  const strength=adxValue<20 ? "ADX低于20，单向运动强度较弱" : adxValue<25 ? "ADX处于20至25之间" : "ADX不低于25，单向运动强度较高";
  const side=plusDiValue>minusDiValue ? "正向DI高于负向DI" : minusDiValue>plusDiValue ? "负向DI高于正向DI" : "正负DI相同";
  return `${strength}；${side}。`;
}

function volumeInterpretation(volumes) {
  const clean = (volumes || []).map(Number).filter((value) => Number.isFinite(value) && value > 0);
  if (clean.length < 8) return "成交量样本不足，暂不判断放量质量。";
  const latest = clean.at(-1) || 0;
  const recent3 = clean.slice(-3);
  const recent5 = clean.slice(-5);
  const baselineWindow = clean.slice(Math.max(0, clean.length - 25), Math.max(0, clean.length - 5));
  const baselineSource = baselineWindow.length >= 5 ? baselineWindow : clean.slice(0, -1);
  const baseline = baselineSource.reduce((sum, value) => sum + value, 0) / Math.max(baselineSource.length, 1);
  const recentAvg = recent3.reduce((sum, value) => sum + value, 0) / recent3.length;
  const recentMax = Math.max(...recent5);
  const latestRatio = baseline > 0 ? latest / baseline : 0;
  const recentRatio = baseline > 0 ? recentAvg / baseline : 0;
  const maxRatio = baseline > 0 ? recentMax / baseline : 0;

  if (recentRatio >= 1.6 || latestRatio >= 1.8 || maxRatio >= 2.2) {
    return "成交量明显放大，近几根量柱高于近期均量，当前价格波动具备真实成交支撑。";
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
  const volumes = candles.map((item) => toNumber(item.volume));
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
      ema12: sanitizeChartSeries(core.ema_12), ema30: sanitizeChartSeries(core.ema_30),
      ema60: sanitizeChartSeries(core.ema_60), ema90: useSeriesOrBuild(core.ema_90, () => ema(closes, 90), closes.length),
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
    ema30: useSeriesOrBuild(core.ema_30, () => ema(closes, 30), closes.length),
    ema60: useSeriesOrBuild(core.ema_60, () => ema(closes, 60), closes.length),
    ema90: useSeriesOrBuild(core.ema_90, () => ema(closes, 90), closes.length),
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
    ema30: sliceSeries(analysis.ema30, limit),
    ema60: sliceSeries(analysis.ema60, limit),
    ema90: sliceSeries(analysis.ema90, limit),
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
            <p class="eyebrow">MARK SNAPSHOT</p>
            <h2>标记价格 ${knowledgeTooltip("Mark / Index / Deviation", "tone-bullish", "每 5 分钟检查报价更新，进入页面或切换品种立即读取。", { extra: "报价超过 15 秒未更新会标记为过期，显示最近一次历史报价。" })}</h2>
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
    <section id="analysis-statusbar"></section>
    <section class="grid cols-3" id="analysis-signal-cards"></section>
    </div>
    <section class="analysis-chart-grid">
      <article class="card analysis-chart-card analysis-chart-ema">
        <div class="section-head">
          <div><p class="eyebrow">TREND</p><h2>价格与 EMA</h2></div>
          <p class="section-summary" id="analysis-window-copy"></p>
        </div>
        <div class="chart-wrap"><canvas id="analysis-price-chart" role="img" aria-label="BTC 价格与 EMA 趋势图"></canvas></div>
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
  `;
}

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
    ema30,
    ema60,
    ema90,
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
  const usable = (emaReady && [ema30,ema60,ema90].every(Number.isFinite))
    || Number.isFinite(rsi) || [macdHist,macdLine].every(Number.isFinite)
    || [vwap50,vwap100].every(Number.isFinite)
    || [obvLatest,obvBaseline].every(Number.isFinite)
    || [adx,plusDi,minusDi].every(Number.isFinite);
  if (!usable) return {key:"unavailable",label:"待确认",score:null,
    summary:"方向读数待确认，现有窗口不足以比较趋势与动量。",reasons:[]};
  const evidence = [];
  let score = 0;

  if (emaReady && ema30 > ema60 && ema60 > ema90) {
    score += 2;
    evidence.push({ side: "long", weight: 2, text: "均线结构向上" });
  } else if (emaReady && ema30 < ema60 && ema60 < ema90) {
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
  if (adx >= 22 && plusDi > minusDi + 3) {
    score += 1.5;
    evidence.push({ side: "long", weight: 1.5, text: "买方趋势强度占优" });
  } else if (adx >= 22 && minusDi > plusDi + 3) {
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
  const badge = renderModeBadge(mode, secondarySeries, directionalBias);
  if (!badge) {
    el.innerHTML = statusBanner(message, tone);
    return;
  }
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
  if (proximity === "near_low" && directionalBias.key === "bullish") {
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
        <a class="regime-action" href="/structure-page">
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

// 2026-08-15: when switching instrument/timeframe/viewWindow, the user
// expects the chart positions to fade before the new data arrives. We
// stage a skeleton placeholder inside each chart-wrap so the brief
// period between switch-click and data-arrival reads as "switching",
// not as "blank". The skeleton is re-added each call because Chart.js
// replaces the canvas inner content on every render.
const ANALYSIS_CHART_IDS = [
  "analysis-price-chart",
  "analysis-vegas-chart",
  "analysis-boll-chart",
  "analysis-rsi-chart",
  "analysis-volume-chart",
  "analysis-macd-chart",
];

function analysisLoadingCards() {
  return Array.from({ length: 6 }, (_, cardIndex) => `
    <article class="signal-card analysis-skeleton-card" aria-hidden="true">
      <span class="shimmer-bar loading-pulse" style="${skeletonPhaseStyle(cardIndex * 3)}"></span>
      <span class="shimmer-bar loading-pulse" style="${skeletonPhaseStyle(cardIndex * 3 + 1)}"></span>
      <span class="shimmer-bar loading-pulse" style="${skeletonPhaseStyle(cardIndex * 3 + 2)}"></span>
    </article>
  `).join("");
}

function beginAnalysisTransition(message = "正在准备目标标的与周期") {
  workbench?.beginContext(analysisContextKey());
  if (workbench?.hasData()) { renderAnalysisStatus(message, "loading"); return; }
  const root = document.getElementById("page-root");
  root?.classList.add("analysis-is-transitioning");
  destroyChartsForPage?.("analysis-");
  const summary = document.getElementById("analysis-summary");
  if (summary) summary.innerHTML = '<span class="shimmer-bar loading-pulse"></span>';
  const price = document.getElementById("analysis-mark-price");
  if (price) {
    price.textContent = "—";
    price.classList.add("loading-pulse");
  }
  ["analysis-mark-updated", "analysis-mark-close", "analysis-mark-aux"].forEach((id) => {
    const element = document.getElementById(id);
    if (element) element.textContent = "—";
  });
  const next = document.getElementById("analysis-mark-next");
  if (next) next.textContent = "等待分析更新";
  const cards = document.getElementById("analysis-signal-cards");
  if (cards) cards.innerHTML = analysisLoadingCards();
  ["analysis-window-copy", "analysis-vegas-copy", "analysis-boll-copy", "analysis-rsi-copy", "analysis-volume-copy", "analysis-macd-copy"].forEach((id) => {
    const element = document.getElementById(id);
    if (element) element.innerHTML = '<span class="shimmer-bar loading-pulse"></span>';
  });
  ANALYSIS_CHART_IDS.forEach((id) => {
    const canvas = document.getElementById(id);
    const wrap = canvas?.closest(".chart-wrap") || document.querySelector(`[data-analysis-chart-id="${id}"]`);
    if (!wrap) return;
    wrap.dataset.analysisChartId = id;
    wrap.innerHTML = chartSkeleton();
  });
  renderAnalysisStatus(message, "loading");
}

const ANALYSIS_CHART_A11Y = {
  "analysis-price-chart": "BTC 价格与 EMA 趋势图",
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
  document.getElementById("analysis-mark-price")?.classList.remove("loading-pulse");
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
  // PERF-R3: 每帧只建一个图表实例（此前 2 个/帧仍形成 ~1.2s 长任务里的大段
  // 同步块）；帧间让出主线程，图表网格在几帧内铺完而不冻结输入。
  for (let index = 0; index < defs.length; index += 1) {
    if (!isRunActive(token)) return;
    for (const [key, , config] of defs.slice(index, index + 1)) {
      const canvas = restoreAnalysisCanvas(`${key}-chart`);
      if (!canvas?.isConnected) continue;
      if (key === "analysis-macd" || key === "analysis-rsi") {
        const hasData = (config.data?.datasets || []).some((dataset) =>
          (dataset.data || []).some((value) => value !== null && value !== undefined && Number.isFinite(Number(value))));
        const wrap = canvas.closest(".chart-wrap");
        let notice = wrap?.querySelector(".analysis-chart-empty");
        const message = key === "analysis-rsi" ? "RSI 暂无可用数据" : "MACD 暂无可用数据";
        if (!hasData) {
          if (!notice && wrap) {
            notice = document.createElement("div");
            notice.className = "analysis-chart-empty";
            notice.setAttribute("role", "status");
            notice.textContent = message;
            wrap.appendChild(notice);
          }
          config.options = { ...config.options, scales: { x: { display: false }, y: { display: false } },
            plugins: { ...config.options?.plugins, annotation: { annotations: {} }, legend: { display: false } } };
          canvas.setAttribute("aria-label", message);
        } else {
          notice?.remove();
          canvas.setAttribute("aria-label", ANALYSIS_CHART_A11Y[`${key}-chart`]);
        }
      }
      const prepared = workbench ? workbench.chartConfig(key, config) : config;
      if (prepared) renderChart(key, canvas, prepared);
    }
    if (index + 1 < defs.length) await nextAnimationFrame();
  }
}

async function loadAll(force = false, token = activeRenderToken, {background = false, signal: outerSignal} = {}) {
  if (!isRunActive(token)) return { status: "aborted", data: null, refreshed: false, error: null };
  void enhanceLatestMark(token, { preferLive: true });
  let bundleMode = null;
  let bundleSecondary = null;
  if (!background) { activeRangeClassification = null; activeDirectionalBias = null; }
  // 2026-08-15: fade chart panels + paint skeletons before kicking off
  if (!background) renderAnalysisStatus("正在读取缓存", "loading", bundleMode, bundleSecondary);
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

    const previousPublication = bundle?.publication_id;
    const cached = analysisCache.get(`${appState.selectedInstrumentId}:${appState.selectedTimeframe}:${appState.selectedViewWindow}`);
    if (background && !bundle.refresh_enqueued && !["missing","stale","refreshing","error"].includes(bundle.status)
      && !["due", "expired", "missing"].includes(bundle.freshness_state)
      && cached?.renderedKey === JSON.stringify(bundle)) {
      return {status: "ready", data: bundle, refreshed: false, error: null};
    }
    const needsRefresh = force || bundle?.refresh_enqueued
      || ["missing", "stale", "refreshing", "error"].includes(bundle?.status)
      || ["due", "expired", "missing"].includes(bundle?.freshness_state);
    if (needsRefresh && bundle?.candles?.length) {
      await publishAnalysisBundle(bundle, token);
      if (!isRunActive(token)) return { status: "aborted" };
    }
    if (needsRefresh) {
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
      renderAnalysisStatus(force ? "正在刷新当前分析快照" : "当前快照准备中", "loading");
      if (workbench?.hasData()) renderAnalysisStatus("交易判断更新中", "loading");
      setReadPending(true);
      let displayedEvidence = JSON.stringify([bundle.candles, bundle.core_indicator_series, bundle.secondary_indicator_series]);
      await waitForPrecomputeTask(taskKey, {
        signal: requestSignal,
        intervalMs: 1000,
        maxAttempts: 90,
        onProgress: async (_status, attempt) => {
          if (attempt % 3 !== 0 || !isRunActive(token)) return;
          const evidence = await api.getAnalysisBundle(
            appState.selectedInstrumentId, appState.selectedTimeframe, appState.selectedViewWindow,
            { force: true, signal: requestSignal },
          );
          if (!isRunActive(token) || !evidence.candles?.length) return;
          const signature = JSON.stringify([evidence.candles, evidence.core_indicator_series, evidence.secondary_indicator_series]);
          if (signature === displayedEvidence) return;
          await publishAnalysisBundle(evidence, token);
          displayedEvidence = signature;
          renderAnalysisStatus("交易判断更新中", "loading");
        },
      });
      if (!isRunActive(token)) return { status: "aborted" };
      invalidateCache("/analysis/bundle");
      bundle = await api.getAnalysisBundle(
        appState.selectedInstrumentId,
        appState.selectedTimeframe,
        appState.selectedViewWindow,
        { force: true, signal: requestSignal },
      );
      if (bundle.decision_state === "pending") {
        throw new Error("交易判断任务结束，但完整分析快照尚未发布");
      }
      if (bundle.candle_contract_version === "analysis-closed-decimal-v1"
        && (!bundle.publication_id || previousPublication && bundle.publication_id === previousPublication)) {
        throw new Error("分析任务结束，但新的完整快照尚未发布");
      }
    }

    return await publishAnalysisBundle(bundle, token);
  } catch (error) {
    if (error?.name === "AbortError") {
      return { status: "aborted", data: null, refreshed: false, error: null };
    }
    if (!isRunActive(token)) {
      return { status: "aborted", data: null, refreshed: false, error: null };
    }
    workbench?.failed();
    const errMsg = String(error?.message || error || "未知错误");
    if (workbench?.hasData()) {
      renderAnalysisStatus("刷新失败，保留最近有效分析快照", "warning");
      finishAnalysisTransition();
      return { status: "error", data: null, refreshed: false, error };
    }
    document.getElementById("analysis-summary").textContent = "分析暂不可读，系统将自动重读";
      // Analysis availability must not erase an independently delivered quote.
    document.getElementById("analysis-signal-cards").innerHTML = errorState(errMsg);
    for (const id of ANALYSIS_CHART_IDS) {
      const wrap = document.querySelector(`[data-analysis-chart-id="${id}"]`);
      if (wrap) wrap.innerHTML = '<div class="empty-state">分析快照暂不可用，系统将自动重读。</div>';
    }
    for (const key of ["window", "vegas", "boll", "rsi", "volume", "macd"]) {
      const copy = document.getElementById(`analysis-${key}-copy`);
      if (copy) copy.textContent = "";
    }
    renderAnalysisStatus("拉取失败：" + errMsg.substring(0, 40), "danger", bundleMode, bundleSecondary);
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
    { key: "trend", title: "均线趋势", text: trendInterpretation(close, last(a.ema30), last(a.ema60), last(a.ema90), a.trendSampleCount, last(a.sma50), last(a.sma200), a.smaBasis, a.smaComparisonClose, a.smaComparisonAt) },
    { key: "strength", title: "趋势强度", text: adxInterpretation(last(a.adxValues.adxValues), last(a.adxValues.plusDi), last(a.adxValues.minusDi)) },
    { key: "rsi", title: "RSI 动量", text: rsiInterpretation(last(a.rsiValues)) },
    { key: "macd", title: "MACD 动量", text: macdHasSignal(a.macdValues) ? macdInterpretation(last(a.macdValues.hist), last(a.macdValues.line), last(a.macdValues.signal), a.macdValues.hist.at(-2) ?? null) : "MACD 暂无可用数据" },
    { key: "volatility", title: "波动状态", text: volatilityLevel(bandwidthPercent(last(a.boll.width)), last(a.atrValues), close).text },
    { key: "volume", title: "量能确认", text: volumeInterpretation(a.volumes) },
  ];
  const line = (label, values, tone) => ({ label, values, tone, type: "line" });
  const volumes = includeCharts ? candles.map((candle) => finiteInputNumber(candle.volume)) : [];
  const volumeMean = includeCharts ? sma(volumes.map((value) => value ?? 0), 20)
    .map((value, index) => index < 19 || volumes.slice(index - 19, index + 1).some((item) => item === null) ? null : value) : [];
  const charts = includeCharts ? {
    // 均线趋势图同时画 EMA30/60（4h 身份）与 SMA50/200（周/日引用口径）。
    // SMA 预热期返回 null，图形按断点处理，不用 0 或前值补造。
    // 只有日线周期（或显式引用日线来源）才画 SMA 曲线；非日线周期画一条
    // "本周期 SMA"就是错误身份——宁可少一条线，也不给假均线。
    // 只有**本周期就是日线**时才把 SMA 画进趋势图：日线 SMA 序列按日对齐，
    // 直接叠到周线/4h 图上会与横轴错位（那是画错而不是少画）。非日线周期只给
    // 读数与来源说明，图上不画。
    trend: { series: [line("收盘", a.closes, "ink"), line("EMA30", a.ema30, "accent"), line("EMA60", a.ema60, "info"),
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
  const profile = getWindowProfile(appState.selectedTimeframe, appState.selectedViewWindow);
  const minCandles = minCandlesFor(appState.selectedTimeframe);
  let bundleMode, bundleSecondary;
    bundleMode = bundle?.mode ?? null;
    activeRangeClassification = bundle || null;
    bundleSecondary = bundle?.secondary_indicator_series || null;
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
    const labels = buildLabels(candles, appState.selectedTimeframe);
    const close = analysis.closes.at(-1) || 0;
    const emaRegime = classifyEmaRegime({
      closes: analysis.closes,
      ema30: analysis.ema30,
      ema60: analysis.ema60,
      ema90: analysis.ema90,
      atrValues: analysis.atrValues,
      sampleCount:analysis.trendSampleCount,
    });
    const trendText = trendInterpretation(close, analysis.ema30.at(-1), analysis.ema60.at(-1), analysis.ema90.at(-1), analysis.trendSampleCount);
    const rsiText = rsiInterpretation(analysis.rsiValues.at(-1) ?? null);
    // 2026-11-16（审查 P1-1）：无判别力时不得把归零残差解释成「位于零轴」——
    // 那是把「无读数」说成了「读数为零」，同属伪造结论。摘要与图表同步降级。
    const macdText = macdHasSignal(analysis.macdValues)
      ? macdInterpretation(
        analysis.macdValues.hist.at(-1) ?? null,
        analysis.macdValues.line.at(-1) ?? null,
        analysis.macdValues.signal.at(-1) ?? null,
        analysis.macdValues.hist.at(-2) ?? null,
      )
      : "MACD 暂无可用数据";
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
      ema30: analysis.ema30.at(-1) || 0,
      ema60: analysis.ema60.at(-1) || 0,
      ema90: analysis.ema90.at(-1) || 0,
      emaReady:analysis.trendSampleCount>=90,
      rsi: analysis.rsiValues.at(-1) ?? null,
      macdHist: analysis.macdValues.hist.at(-1) ?? null,
      macdLine: analysis.macdValues.line.at(-1) ?? null,
      adx: adxValue,
      plusDi: plusDiValue,
      minusDi: minusDiValue,
      vwap50: Number.isFinite(vwap50) ? vwap50 : null,
      vwap100: Number.isFinite(vwap100) ? vwap100 : null,
      obvLatest: analysis.obvValues.at(-1),
      obvBaseline: sma(analysis.obvValues, 20).at(-1),
    });
    if (bundle.decision_state === "pending") activeDirectionalBias = null;

    document.getElementById("analysis-summary").textContent = `${trendText.replace("。", "")} ${rsiText}`;
    document.getElementById("analysis-window-copy").textContent = emaRegime.summary;
    document.getElementById("analysis-vegas-copy").textContent = vegasText;
    document.getElementById("analysis-boll-copy").textContent = volText;
    document.getElementById("analysis-rsi-copy").textContent = rsiText;
    document.getElementById("analysis-volume-copy").textContent = volumeInterpretation(analysis.volumes);
    document.getElementById("analysis-macd-copy").textContent = macdText;

    displayLatestMark(markPayload, { fromBundle: true });
    document.getElementById("analysis-mark-close").textContent = formatNumber(close);
    document.getElementById("analysis-mark-aux").textContent = latestCandle ? `${formatNumber(latestCandle.low)} - ${formatNumber(latestCandle.high)}` : "-";

    // UI3-SEM-001: every hero value carries an explicit unit tag (量纲) so a
    // price level, a bounded score and a raw cumulative quantity are never
    // read as the same kind of number. OBV gets magnitude formatting instead
    // of a 14-digit raw integer.
    const indicatorNumber=(value,digits=2)=>Number.isFinite(value) ? formatNumber(value,digits) : "待确认";
    const cards = [
      { key: "ema-trend", eyebrow: "TREND", title: "趋势信号", value: formatNumber(analysis.ema30.at(-1)), unit: "价格 · USDT", label: "EMA 30", desc: trendText, tone: signalTone(trendText), toneLabel: signalLabel(trendText) },
      { key: "adx", eyebrow: "TREND", title: "趋势强度", value: [adxValue,plusDiValue,minusDiValue].map(v=>Number.isFinite(v)?formatNumber(v,1):"待确认").join(" / "), unit: "0–100 读数", label: "ADX / +DI / -DI", desc: adxText, tone: signalTone(adxText), toneLabel: ![adxValue,plusDiValue,minusDiValue].every(Number.isFinite) ? "待确认" : adxValue<20 ? "趋势弱" : adxValue<25 ? "强度过渡" : "趋势强" },
      { key: "macd", eyebrow: "MOMENTUM", title: "MACD 柱状值", value: indicatorNumber(analysis.macdValues.hist.at(-1)), unit: "价差 · USDT", label: "MACD", desc: macdText, tone: signalTone(macdText), toneLabel: signalLabel(macdText) },
      { key: "rsi", eyebrow: "MOMENTUM", title: "动量信号", value: indicatorNumber(analysis.rsiValues.at(-1)), unit: "0–100 水平分", label: "RSI", desc: rsiText, tone: signalTone(rsiText), toneLabel: signalLabel(rsiText) },
      { key: "volatility", eyebrow: "VOLATILITY", title: "波动信号", value: `${widthLabel} / ${atrLabel}`, unit: "宽度 % / ATR USDT", label: "BOLL 宽度 / ATR", desc: volText, tone: "neutral", toneLabel: volReading.label },
      { key: "vwap", eyebrow: "VOLUME", title: "VWAP 成本", value: `${indicatorNumber(vwap50)} / ${indicatorNumber(vwap100)}`, unit: "价格 · USDT", label: "VWAP 50 / 100", desc: vwapText, tone: signalTone(vwapText), toneLabel: signalLabel(vwapText) },
      { key: "obv", eyebrow: "VOLUME", title: "OBV 量能", value: Number.isFinite(analysis.obvValues.at(-1)) ? formatMagnitude(analysis.obvValues.at(-1)) : "—", unit: "累计收盘方向量", label: "OBV", desc: obvText, tone: "neutral", toneLabel: obvText === "—" ? "—" : obvText.includes("分歧") ? "量价分歧" : obvText.includes("同步") ? "量价同向" : "量能变化" },
      { key: "kdj", eyebrow: "MOMENTUM", title: "KDJ 动能", value: `${indicatorNumber(kValue, 1)} / ${indicatorNumber(dValue, 1)} / ${indicatorNumber(jValue, 1)}`, unit: "0–100 水平分", label: "K / D / J", desc: kdjText, tone: signalTone(kdjText), toneLabel: signalLabel(kdjText) },
      { key: "cci", eyebrow: "MOMENTUM", title: "CCI 偏离", value: Number.isFinite(cciValue) ? indicatorNumber(cciValue, 1) : "—", unit: "偏离读数 · 无固定上下限", label: "CCI 20", desc: cciText, tone: "neutral", toneLabel: !Number.isFinite(cciValue) ? "—" : cciValue > 0 ? "正向偏离" : cciValue < 0 ? "负向偏离" : "均值位置" },
    ];
    updateAnalysisCards(cards);

    const instrument = appState.instruments.find((item) => item.id === appState.selectedInstrumentId);
    updatePageContext({ status: "" });
    workbench?.update({ analysis, cards, bundle,
      phase: classifyVolatilityPhase(bundleSecondary), direction: activeDirectionalBias,
      descriptions: { vegas: vegasText, volume: volumeInterpretation(analysis.volumes) },
      context: { instrument: instrument?.code || appState.selectedInstrumentId, timeframe: appState.selectedTimeframe },
    });
    if (!isRunActive(token)) return { status: "aborted", data: null, refreshed: false, error: null };
    await renderChartBatch([
      ["analysis-price", document.getElementById("analysis-price-chart"), {
        type: "line",
        axisProfile: "price",
        data: {
          labels,
          datasets: [
            lineDataset("收盘价", analysis.closes, getSeriesColor("收盘价"), { borderWidth: 2.4 }),
            // Short EMA = bright + thin; Long EMA = deep + thick (stable anchor).
            lineDataset("EMA30", analysis.ema30, getSeriesColor("EMA30"), { borderWidth: 1.6 }),
            lineDataset("EMA60", analysis.ema60, getSeriesColor("EMA60"), { borderWidth: 2.0 }),
            lineDataset("EMA90", analysis.ema90, getSeriesColor("EMA90"), { borderWidth: 2.6 }),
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
            lineDataset("快轨", analysis.vegasFastLow, getSeriesColor("Vegas_Fast"), { borderWidth: 2.6 }),
            lineDataset("快轨", analysis.vegasFastHigh, getSeriesColor("Vegas_Fast"), { fill: "-1", backgroundColor: "rgba(110,155,148,0.12)", borderWidth: 2.6 }),
            lineDataset("慢轨", analysis.vegasSlowLow, getSeriesColor("Vegas_Slow"), { borderDash: [8, 5], borderWidth: 2.6 }),
            lineDataset("慢轨", analysis.vegasSlowHigh, getSeriesColor("Vegas_Slow"), { fill: "-1", backgroundColor: "rgba(93,78,126,0.10)", borderDash: [8, 5], borderWidth: 2.6 }),
          ],
        },
        options: {
          plugins: {
            legend: { labels: { filter: (item) => ["EMA12", "快轨", "慢轨"].includes(item.text) } },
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
            annotation: {
              annotations: {
                rsi70: { type: "line", yMin: 70, yMax: 70, borderColor: "#94a3b8", borderWidth: 1, borderDash: [4, 4] },
                rsi30: { type: "line", yMin: 30, yMax: 30, borderColor: "#94a3b8", borderWidth: 1, borderDash: [4, 4] },
              },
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
      degradedSamples ? "样本较少，已使用可用 K 线进行降级分析" : "",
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
    revealContentOnce(document.getElementById("analysis-signal-cards"), { signal: pageController?.signal });
    revealContentOnce(document.querySelector(".analysis-chart-grid"), { signal: pageController?.signal });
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
// A bundle's `mark` may itself be old (cached analysis snapshot taken minutes
// or days earlier). Showing that number on first paint — even for 200ms —
// tells the user the wrong price. We refuse to render a bundle-derived mark
// older than this and wait for the live /market-prices/marks/latest fetch
// to fill the card instead.
const BUNDLE_MARK_STALE_AFTER_MS = 30 * 1000;

function isMarkFresh(markPayload) {
  const ageMs = Date.now() - new Date(markPayload?.ts_event || "").getTime();
  return Number.isFinite(ageMs) && ageMs >= 0 && ageMs < MARK_STALE_AFTER_MS;
}

function applyMarkFreshness(markPayload, { preferLive = false } = {}) {
  const freshnessEl = document.getElementById("analysis-mark-freshness");
  if (!freshnessEl) return;
  const fresh = isMarkFresh(markPayload);
  freshnessEl.textContent = fresh ? "实时" : "报价过期";
  freshnessEl.className = fresh ? "chip chip-neutral" : "chip chip-warning";
  const next = document.getElementById("analysis-mark-next");
  if (next) next.textContent = fresh ? "每 5 分钟检查更新" : "历史报价 · 每 5 分钟重试";
}

function displayLatestMark(payload, options = {}) {
  if (markInstrumentId !== appState.selectedInstrumentId) {
    markInstrumentId = appState.selectedInstrumentId;
    latestDisplayedMark = null;
  }
  const fromBundle = options.fromBundle === true;
  const price = finiteInputNumber(payload?.mark_price);
  const timestamp = Date.parse(payload?.ts_event || "");
  const ageMs = Number.isFinite(timestamp) ? Date.now() - timestamp : Infinity;
  const bundleTooStale = fromBundle && ageMs > BUNDLE_MARK_STALE_AFTER_MS;
  if (!bundleTooStale
      && price !== null && price > 0 && Number.isFinite(timestamp)
      && timestamp <= Date.now() + 1000
      && (!latestDisplayedMark || timestamp >= Date.parse(latestDisplayedMark.ts_event))) {
    latestDisplayedMark = payload;
  }
  const markPayload = latestDisplayedMark;
  const value = document.getElementById("analysis-mark-price");
  if (value) value.textContent = markPayload ? formatNumber(markPayload.mark_price) : "—";
  const updated = document.getElementById("analysis-mark-updated");
  if (updated) updated.textContent = markPayload ? formatDateTime(markPayload.ts_event) : "等待最新报价";
  applyMarkFreshness(markPayload, options);
}

async function enhanceLatestMark(token = activeRenderToken, { preferLive = false } = {}) {
  if (!isRunActive(token)) return null;
  markController?.abort();
  const controller = new AbortController();
  markController = controller;
  const instrumentId = appState.selectedInstrumentId;
  // 2026-11-22 性能审查结论：这里原先有一句无条件的 ``displayLatestMark(null)``，
  // 怀疑它每次刷新都把价格刷成「—」。实测证伪并已删除该行：
  //
  // - ``displayLatestMark(null)`` 里 ``price`` 为 null 时不满足写入条件，
  //   ``latestDisplayedMark`` 保持原值，同标的刷新本来就不会闪空；
  // - 换标的的清空由 ``displayLatestMark`` 自己在
  //   ``markInstrumentId !== appState.selectedInstrumentId`` 时完成。
  //
  // 所以那一行既不清屏、也不参与任何状态判断，只是读了一次 DOM。删掉它不改变
  // 行为，也避免下一个人再把它误读成"这里会闪空"。
  try {
    const readQuote = () => api.getLatestMark(instrumentId, {
      preferLive, persistLive: false, force: true,
      signal: controller.signal, timeoutMs: 8000,
    });
    let markPayload = await readQuote();
    if (!isRunActive(token) || controller.signal.aborted || markController !== controller
        || appState.selectedInstrumentId !== instrumentId) return null;
    displayLatestMark(markPayload, { preferLive });
    if (preferLive && !isMarkFresh(markPayload)) {
      const next = document.getElementById("analysis-mark-next");
      if (next) next.textContent = "正在获取最新报价";
    }
    // The endpoint returns LKG immediately and fetches asynchronously. Read
    // its completed result within this cycle, rather than displaying a quote
    // that is always one five-minute interval behind. Each wait is abortable
    // and bounded; the regular refresh timer remains five minutes.
    for (let attempt = 0; preferLive && !isMarkFresh(markPayload) && attempt < MARK_READBACK_ATTEMPTS; attempt += 1) {
      if (!isRunActive(token) || controller.signal.aborted) return null;
      await new Promise((resolve) => {
        const cancel = () => { window.clearTimeout(timer); resolve(); };
        const timer = window.setTimeout(() => {
          controller.signal.removeEventListener("abort", cancel);
          resolve();
        }, 1000);
        controller.signal.addEventListener("abort", cancel, { once: true });
        if (controller.signal.aborted) cancel();
      });
      if (!isRunActive(token) || controller.signal.aborted) return null;
      markPayload = await readQuote();
    }
    if (!isRunActive(token) || controller.signal.aborted || markController !== controller
        || appState.selectedInstrumentId !== instrumentId) return null;
    displayLatestMark(markPayload, { preferLive });
    return markPayload;
  } catch (error) {
    if (!controller.signal.aborted && isRunActive(token) && markController === controller) {
      applyMarkFreshness(latestDisplayedMark);
      const next = document.getElementById("analysis-mark-next");
      if (next) next.textContent = "报价更新失败，5 分钟后重试";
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
  invalidateCache("/market-prices/marks/latest");
  return enhanceLatestMark(token, { preferLive: true });
}

function syncToolbarState() {
  if (timeframeDropdown) timeframeDropdown.setValue(appState.selectedTimeframe);
  if (windowDropdown) windowDropdown.setValue(appState.selectedViewWindow);
  document.querySelectorAll(".instrument-pill").forEach(pill => {
    pill.classList.toggle("is-active", pill.dataset.instrumentId === appState.selectedInstrumentId);
  });
}

// 2026-08-11: debounce helper — rapid clicks/dropdown changes only trigger
// ONE final loadAll() after 300ms of quiet, preventing request chain
// blocking that leaves loading state stuck.
function debouncedLoadAll() {
  if (analysisDebounceTimer) {
    clearTimeout(analysisDebounceTimer);
    analysisDebounceTimer = null;
  }
  const key = `${appState.selectedInstrumentId}:${appState.selectedTimeframe}:${appState.selectedViewWindow}`;
  lastAnalysisKey = key;
  abortController?.abort();
  const token = ++activeRenderToken;
  beginAnalysisTransition("正在切换标的与周期");
  analysisDebounceTimer = window.setTimeout(() => {
    analysisDebounceTimer = null;
    if (lastAnalysisKey !== key) return;
    loadAll(false, token).catch((error) => {
      if (isRunActive(token)) console.error("analysis:switch-load:error", error);
    });
  }, 300);
}

function bindEventHandlers() {
  document.querySelectorAll("[data-instrument-id]").forEach((button) => {
    button.addEventListener("click", async () => {
      appState.selectedInstrumentId = button.dataset.instrumentId;
      persistState();
      syncToolbarState();
      debouncedLoadAll();
    }, { signal: pageController.signal });
  });

  const timeframeRoot = document.querySelector('.dropdown[data-dropdown-id="analysis-timeframe"]');
  if (timeframeRoot) {
    timeframeDropdown = mountDropdown(timeframeRoot, {
      items: ["1h", "4h", "1d", "1w", "1M"].map((t) => ({ value: t, label: t })),
      value: appState.selectedTimeframe,
      placeholder: "选择周期",
      onChange: async (v) => {
        appState.selectedTimeframe = v;
        persistState();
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
        persistState();
        debouncedLoadAll();
      },
    });
  }


}

async function refreshAnalysis() {
  if (analysisRequestPending || analysisDebounceTimer || !isMounted) return;
  abortController?.abort();
  const token = ++activeRenderToken;
  beginAnalysisTransition("正在刷新当前分析快照");
  return loadAll(true, token);
}

function updateAnalysisCards(cards) {
  const container = document.getElementById("analysis-signal-cards");
  if (container.querySelector(".analysis-skeleton-card") || !container.querySelector("[data-workbench-id]")) container.replaceChildren();
  for (const item of cards) {
    const id = `analysis:${item.key}`;
    let card = container.querySelector(`[data-workbench-id="${id}"]`);
    if (!card) {
      card = document.createElement("article"); card.className = "card signal-card";
      card.dataset.workbenchId = id;
      // UI3-SEM-001: .signal-unit annotates the hero value's 量纲 (price
      // level / bounded score / cumulative quantity) — missing unit means
      // the card template lost its semantic tag.
      card.innerHTML = '<p class="eyebrow"></p><div class="card-head-inline"><strong></strong><span data-signal-tone></span></div><p class="signal-value"><span class="signal-number"></span><span class="signal-unit"></span></p><small class="signal-label"></small><p class="signal-copy"></p>';
      container.append(card);
    }
    for (const [selector, value] of [[".eyebrow", item.eyebrow], ["strong", item.title], [".signal-number", item.value], [".signal-unit", item.unit || ""], [".signal-label", item.label], [".signal-copy", item.desc]]) {
      const element = card.querySelector(selector); if (element.textContent !== value) element.textContent = value;
    }
    const tone = card.querySelector("[data-signal-tone]");
    const html = impactChip(item.tone, "", item.toneLabel);
    if (tone.innerHTML !== html) tone.innerHTML = html;
  }
}

export async function renderAnalysis({ commands } = {}) {
  await ensureDeps();
  Object.assign(appState, referenceScopeFromUrl(window.location.search, appState.instruments || [], ["1h", "4h", "1d", "1w", "1M"]));
  const token = ++activeRenderToken;

  if (!isMounted) {
    setRoot(heroTemplate());
    pageController = new AbortController();
    workbench = mountAnalysisWorkbench({ root: document.getElementById("page-root"), signal: pageController.signal,
      commands, refresh: refreshAnalysis, busy: () => analysisRequestPending || Boolean(analysisDebounceTimer), observeCharts: observeChartsForPage });
    for (const [copy, key] of [['window', 'ema-trend'], ['vegas', 'vegas'], ['boll', 'volatility'], ['rsi', 'rsi'], ['volume', 'volume'], ['macd', 'macd']]) {
      const head = document.getElementById(`analysis-${copy}-copy`)?.closest('.section-head');
      if (head) head.dataset.workbenchId = `analysis:${key}`;
    }
    bindEventHandlers();
    markTimer = window.setInterval(refreshMarkOnly, MARK_REFRESH_INTERVAL_MS);
    document.addEventListener("visibilitychange", refreshMarkOnly);
    isMounted = true;
  } else {
    syncToolbarState();
  }

  beginAnalysisTransition("正在读取当前分析快照");
  const loadPromise = loadAll(false, token).catch((error) => {
    if (isRunActive(token)) console.error("analysis:initial-load:error", error);
  });
  warmupController?.abort();
  warmupController = new AbortController();
  scheduleAnalysisMatrixWarmup({
    instruments: appState.instruments,
    selectedInstrumentId: appState.selectedInstrumentId,
    selectedTimeframe: appState.selectedTimeframe,
    signal: warmupController.signal,
  });

  automaticRead?.stop();
  automaticRead = mountAutomaticRead(async ({signal}) => {
    const result = await loadAll(false, ++activeRenderToken, {background: true, signal});
    return result.status !== "error";
  }, {signal: pageController.signal, isBusy: () => analysisRequestPending || Boolean(analysisDebounceTimer)});
  return {
    async unmount() {
      activeRenderToken += 1;
      markController?.abort(); markController = null;
      latestDisplayedMark = null; markInstrumentId = null;
      pageController?.abort(); pageController = null;
      workbench?.destroy(); workbench = null;
      timeframeDropdown?.destroy(); timeframeDropdown = null;
      windowDropdown?.destroy(); windowDropdown = null;
      analysisRequestPending = false;
      if (analysisDebounceTimer) { window.clearTimeout(analysisDebounceTimer); analysisDebounceTimer = null; }
      abortController?.abort();
      abortController = null;
      warmupController?.abort();
      warmupController = null;
      if (markTimer) {
        window.clearInterval(markTimer);
        markTimer = null;
      }
      destroyChartsForPage?.("analysis-");
      document.removeEventListener("visibilitychange", refreshMarkOnly);
      activeRangeClassification = null;
      activeDirectionalBias = null;
      isMounted = false;
    },
    async pause() { automaticRead?.pause(); },
    async resume() {
      automaticRead?.resume();
      await refreshMarkOnly();
    },
    ready: loadPromise,
  };
}
