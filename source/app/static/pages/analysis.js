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
let sanitizeChartSeries;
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

function rsi(values, period = 14) {
  const output = [50];
  let avgGain = 0;
  let avgLoss = 0;
  for (let index = 1; index < values.length; index += 1) {
    const delta = values[index] - values[index - 1];
    const gain = Math.max(delta, 0);
    const loss = Math.max(-delta, 0);
    if (index <= period) {
      avgGain += gain;
      avgLoss += loss;
      output.push(50);
      continue;
    }
    avgGain = ((avgGain * (period - 1)) + gain) / period;
    avgLoss = ((avgLoss * (period - 1)) + loss) / period;
    const rs = avgLoss === 0 ? 100 : avgGain / avgLoss;
    output.push(100 - (100 / (1 + rs)));
  }
  return output;
}

function macd(values) {
  const fast = ema(values, 12);
  const slow = ema(values, 26);
  const line = fast.map((value, index) => value - slow[index]);
  const signal = ema(line, 9);
  const hist = line.map((value, index) => value - signal[index]);
  return { line, signal, hist };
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

function kdj(highs, lows, closes, period = 9) {
  const k = [];
  const d = [];
  const j = [];
  let prevK = 50;
  let prevD = 50;
  for (let index = 0; index < closes.length; index += 1) {
    const start = Math.max(0, index - period + 1);
    const high = Math.max(...highs.slice(start, index + 1));
    const low = Math.min(...lows.slice(start, index + 1));
    const rsv = high === low ? 50 : ((closes[index] - low) / (high - low)) * 100;
    const currentK = (2 * prevK + rsv) / 3;
    const currentD = (2 * prevD + currentK) / 3;
    const currentJ = 3 * currentK - 2 * currentD;
    k.push(currentK);
    d.push(currentD);
    j.push(currentJ);
    prevK = currentK;
    prevD = currentD;
  }
  return { k, d, j };
}

function cci(highs, lows, closes, period = 20) {
  const typical = closes.map((c, i) => (highs[i] + lows[i] + c) / 3);
  const output = new Array(typical.length);
  let sum = 0;
  const ring = new Array(period);
  let ringIdx = 0;
  let ringCount = 0;
  let devSum = 0;
  for (let i = 0; i < typical.length; i++) {
    sum += typical[i];
    if (i >= period) sum -= typical[i - period];
    const count = Math.min(period, i + 1);
    const mean = sum / count;
    const absDev = Math.abs(typical[i] - mean);
    if (ringCount >= period) devSum -= ring[ringIdx];
    ring[ringIdx] = absDev;
    ringIdx = (ringIdx + 1) % period;
    devSum += absDev;
    if (ringCount < period) ringCount++;
    const meanDev = devSum / (ringCount || 1);
    output[i] = meanDev === 0 ? 0 : (typical[i] - mean) / (0.015 * meanDev);
  }
  return output;
}

function atr(highs, lows, closes, period = 14) {
  const ranges = highs.map((high, index) => {
    if (index === 0) return high - lows[index];
    return Math.max(
      high - lows[index],
      Math.abs(high - closes[index - 1]),
      Math.abs(lows[index] - closes[index - 1]),
    );
  });
  return sma(ranges, period);
}

function wilderSmooth(values, period) {
  const output = [];
  let smoothed = 0;
  for (let index = 0; index < values.length; index += 1) {
    const value = Number(values[index] || 0);
    if (index < period) {
      smoothed += value;
      output.push(index === period - 1 ? smoothed : 0);
      continue;
    }
    smoothed = smoothed - (smoothed / period) + value;
    output.push(smoothed);
  }
  return output;
}

function adx(highs, lows, closes, period = 14) {
  const trueRanges = [];
  const plusDm = [];
  const minusDm = [];

  for (let index = 0; index < closes.length; index += 1) {
    if (index === 0) {
      trueRanges.push(highs[index] - lows[index]);
      plusDm.push(0);
      minusDm.push(0);
      continue;
    }
    const upMove = highs[index] - highs[index - 1];
    const downMove = lows[index - 1] - lows[index];
    trueRanges.push(Math.max(
      highs[index] - lows[index],
      Math.abs(highs[index] - closes[index - 1]),
      Math.abs(lows[index] - closes[index - 1]),
    ));
    plusDm.push(upMove > downMove && upMove > 0 ? upMove : 0);
    minusDm.push(downMove > upMove && downMove > 0 ? downMove : 0);
  }

  const smoothedTr = wilderSmooth(trueRanges, period);
  const smoothedPlusDm = wilderSmooth(plusDm, period);
  const smoothedMinusDm = wilderSmooth(minusDm, period);
  const plusDi = smoothedPlusDm.map((value, index) => {
    const trValue = smoothedTr[index] || 0;
    return trValue === 0 ? 0 : (value / trValue) * 100;
  });
  const minusDi = smoothedMinusDm.map((value, index) => {
    const trValue = smoothedTr[index] || 0;
    return trValue === 0 ? 0 : (value / trValue) * 100;
  });
  const dx = plusDi.map((value, index) => {
    const denominator = value + minusDi[index];
    return denominator === 0 ? 0 : (Math.abs(value - minusDi[index]) / denominator) * 100;
  });
  const adxValues = [];
  let prevAdx = 0;
  for (let index = 0; index < dx.length; index += 1) {
    if (index < (period * 2) - 2) {
      adxValues.push(0);
      continue;
    }
    if (index === (period * 2) - 2) {
      const initial = dx.slice(period - 1, (period * 2) - 1);
      prevAdx = initial.reduce((sum, value) => sum + value, 0) / initial.length;
      adxValues.push(prevAdx);
      continue;
    }
    prevAdx = ((prevAdx * (period - 1)) + dx[index]) / period;
    adxValues.push(prevAdx);
  }
  return { adxValues, plusDi, minusDi };
}

function bbands(values, period = 20, multiplier = 2) {
  const middle = sma(values, period);
  const std = rollingStd(values, period);
  const upper = middle.map((value, index) => value + (std[index] * multiplier));
  const lower = middle.map((value, index) => value - (std[index] * multiplier));
  const width = upper.map((value, index) => value - lower[index]);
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

function classifyEmaRegime({ closes, ema30, ema60, ema120, atrValues }) {
  const c = closes.at(-1) || 0;
  const e30 = ema30.at(-1) || 0;
  const e60 = ema60.at(-1) || 0;
  const e120 = ema120.at(-1) || 0;
  const bullishOrder = e30 > e60 && e60 > e120;
  const bearishOrder = e30 < e60 && e60 < e120;
  const emaMax = Math.max(e30, e60, e120);
  const emaMin = Math.min(e30, e60, e120);
  const spreadPct = c > 0 ? ((emaMax - emaMin) / c) * 100 : 0;
  const atr = atrValues?.at(-1) || Math.abs(c - e30);
  const distAtr = atr > 0 ? Math.abs(c - e30) / atr : 0;
  const distPct = c > 0 ? Math.abs((c - e30) / c) * 100 : 0;
  const extended = distAtr >= 1.5 || distPct >= 3.0;

  if (bullishOrder) {
    if (extended) return { state: "risk_hot", tone: "event", label: "多头延续但追高风险", summary: `EMA 多头排列 · 价格偏离 EMA30 ${distPct.toFixed(1)}% (${distAtr.toFixed(1)}x ATR)，趋势延续但追价风险上升。` };
    if (spreadPct >= 0.8) return { state: "strong_bullish", tone: "bullish", label: "多头排列", summary: `EMA 多头排列 · 均线间距 ${spreadPct.toFixed(2)}%，趋势结构健康。` };
    return { state: "bullish", tone: "bullish", label: "多头排列", summary: `EMA 多头排列 · 均线间距偏窄 ${spreadPct.toFixed(2)}%，方向向上但动能温和。` };
  }
  if (bearishOrder) {
    if (extended) return { state: "risk_cold", tone: "event", label: "空头延续但追空风险", summary: `EMA 空头排列 · 价格低于 EMA30 ${distPct.toFixed(1)}%，反弹仍受压制。` };
    if (spreadPct >= 0.8) return { state: "strong_bearish", tone: "bearish", label: "空头排列", summary: `EMA 空头排列 · 均线间距 ${spreadPct.toFixed(2)}%，空头结构清晰。` };
    return { state: "bearish", tone: "bearish", label: "空头排列", summary: `EMA 空头排列 · 均线间距偏窄，空头结构但动能温和。` };
  }

  if (spreadPct <= 0.6) return { state: "neutral", tone: "neutral", label: "均线纠缠", summary: `EMA 均线纠缠 · EMA30/60/120 间距仅 ${spreadPct.toFixed(2)}%，方向优势不足，等待收盘脱离成本带。` };
  return { state: "neutral", tone: "neutral", label: "均线交错", summary: `EMA 均线交错 · 排列尚未形成一致，需等待方向确认。` };
}

function signalTone(text) {
  if (text.startsWith("强趋势偏多") || text.startsWith("多头增强") || text.startsWith("偏多") || text.startsWith("中性偏多") || text.startsWith("强势扩张") || text.startsWith("超卖修复") || text.startsWith("趋势成形偏多") || text.startsWith("金叉")) return "bullish";
  if (text.startsWith("强趋势偏空") || text.startsWith("空头增强") || text.startsWith("偏空") || text.startsWith("中性偏空") || text.startsWith("弱势扩张") || text.startsWith("死叉")) return "bearish";
  if (text.startsWith("超买风险") || text.startsWith("过热") || text.startsWith("事件型") || text.startsWith("多头延续但") || text.startsWith("空头延续但")) return "event";
  return "neutral";
}

function signalLabel(text) {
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

function trendInterpretation(close, ema30Value, ema60Value, ema120Value, rsiValue) {
  if (close > ema30Value && ema30Value > ema60Value && ema60Value > ema120Value) return "偏多，价格站在 EMA30/60/120 之上。";
  if (close < ema30Value && ema30Value < ema60Value && ema60Value < ema120Value) return "偏空，价格位于均线体系下方。";
  if (rsiValue >= 60) return "中性偏多，趋势仍偏向多头。";
  if (rsiValue <= 40) return "中性偏空，结构尚未明显修复。";
  return "整理状态，等待方向确认。";
}

function rsiInterpretation(value) {
  if (value >= 75) return "超买风险，动量很强但追高回撤风险上升。";
  if (value >= 60) return "偏多，RSI 处于强势区但尚未极端。";
  if (value > 45) return "中性，情绪未到极端区。";
  if (value > 30) return "偏空，反弹动能仍不足。";
  return "超卖修复，空头惯性较强但存在技术修复弹性。";
}

function macdInterpretation(histValue, lineValue, signalValue, previousHistValue = 0) {
  const slope = histValue - previousHistValue;
  if (histValue > 0 && lineValue > 0 && slope > 0) return "偏多，MACD 在零轴上方增强，多头动能占优。";
  if (histValue > 0 && lineValue > signalValue) return "中性偏多，MACD 仍在零轴上方但柱状值扩张放缓。";
  if (histValue < 0 && lineValue < 0 && slope < 0) return "偏空，MACD 在零轴下方增强，空头动能占优。";
  if (histValue < 0 && slope > 0) return "中性偏空，零轴下方空头动能收敛，处于修复阶段。";
  return "中性，动量切换尚不明确。";
}

function vegasInterpretation(close, ema12Value, fastLow, fastHigh, slowLow) {
  if (close > fastHigh && ema12Value > fastHigh) return "偏多，价格与 EMA12 共同站上快轨。";
  if (close < slowLow && ema12Value < fastLow) return "偏空，价格跌出慢轨下沿。";
  if (close >= fastLow && close <= fastHigh) return "中性，价格回到快轨内部。";
  return "观望，通道结构尚未形成一致方向。";
}

function volatilityInterpretation(widthPct, atrValue, close = 1) {
  const natr = close > 0 ? (atrValue / close) * 100 : 0;
  if (widthPct >= 12 || natr >= 3.5) return "事件型，波动明显扩张，仓位宜更保守。";
  if (widthPct >= 9 || natr >= 2.5) return "扩张，波动高于常态，突破和假突破概率同时上升。";
  if (widthPct <= 6 && natr <= 1.5) return "压缩，波动处于收敛区，等待方向释放。";
  return "常态，波动处于正常区间。";
}

function adxInterpretation(adxValue, plusDiValue, minusDiValue) {
  const spread = Math.abs(plusDiValue - minusDiValue);
  if (adxValue >= 30 && plusDiValue > minusDiValue) return "强趋势偏多，ADX 高位且 +DI 明显占优。";
  if (adxValue >= 30 && minusDiValue > plusDiValue) return "强趋势偏空，ADX 高位且 -DI 明显占优。";
  if (adxValue >= 22 && plusDiValue > minusDiValue && spread >= 3) return "趋势成形偏多，+DI 领先但仍需价格确认。";
  if (adxValue >= 22 && minusDiValue > plusDiValue && spread >= 3) return "趋势成形偏空，-DI 领先但仍需价格确认。";
  if (adxValue < 18) return "趋势弱，ADX 偏低，当前更接近震荡。";
  return "中性，趋势强度正在酝酿但方向不够清晰。";
}

function obvInterpretation(obvValues, closeValues) {
  const latest = obvValues.at(-1) || 0;
  const baseline = sma(obvValues, 20).at(-1) || latest;
  const recent = obvValues.length > 6 ? latest - (obvValues.at(-6) || latest) : 0;
  const priceRecent = closeValues.length > 6 ? (closeValues.at(-1) || 0) - (closeValues.at(-6) || 0) : 0;
  if (latest > baseline && recent > 0 && priceRecent >= 0) return "偏多，量能与价格同步确认上行。";
  if (latest < baseline && recent < 0 && priceRecent <= 0) return "偏空，量能与价格同步走弱。";
  if (recent > 0 && priceRecent < 0) return "中性偏多，OBV 回升但价格尚未跟随，存在潜在吸筹。";
  if (recent < 0 && priceRecent > 0) return "中性偏空，价格上行但 OBV 背离，追涨质量不足。";
  if (recent > 0) return "中性偏多，OBV 短线回升但趋势仍需确认。";
  if (recent < 0) return "中性偏空，OBV 短线走弱但尚未破坏主结构。";
  return "中性，量能累积方向暂不明确。";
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

function kdjInterpretation(kValue, dValue, jValue, prevKValue = kValue, prevDValue = dValue) {
  const goldenCross = prevKValue <= prevDValue && kValue > dValue;
  const deadCross = prevKValue >= prevDValue && kValue < dValue;
  if (jValue >= 95) return "超买风险，J 值极端偏高，短线追涨需谨慎。";
  if (jValue <= 5) return "超卖修复，J 值极端偏低，存在反弹弹性。";
  if (goldenCross && kValue >= 50) return "偏多，KDJ 金叉并进入强势区。";
  if (deadCross && kValue <= 50) return "偏空，KDJ 死叉并进入弱势区。";
  if (kValue > dValue && kValue >= 55) return "中性偏多，K 线位于 D 线上方但非新金叉。";
  if (kValue < dValue && kValue <= 45) return "中性偏空，K 线位于 D 线下方且动能偏弱。";
  return "中性，KDJ 尚未形成明确动能方向。";
}

function cciInterpretation(value) {
  if (value >= 200) return "过热回撤风险，价格偏离均值过远。";
  if (value >= 100) return "强势扩张，价格处于偏多扩张区。";
  if (value <= -200) return "超跌修复，价格偏离过深，反弹弹性上升。";
  if (value <= -100) return "弱势扩张，价格处于偏空扩张区。";
  return "中性，价格仍在常态波动范围内。";
}

function vwapInterpretation(close, vwap50, vwap100, slope10, spreadPct) {
  const has50 = Number.isFinite(vwap50);
  const has100 = Number.isFinite(vwap100);
  if (!has50 || !has100) return "中性，VWAP 样本不足，等待更多成交量数据。";
  if (close > vwap50 && vwap50 > vwap100 && slope10 > 0) {
    return "偏多：现价 > VWAP50 > VWAP100；VWAP50 斜率 > 0。";
  }
  if (close < vwap50 && vwap50 < vwap100 && slope10 < 0) {
    return "偏空：现价 < VWAP50 < VWAP100；VWAP50 斜率 < 0。";
  }
  if (spreadPct >= 0.5) return "中性偏多：VWAP50 > VWAP100；现价关系尚未确认。";
  if (spreadPct <= -0.5) return "中性偏空：VWAP50 < VWAP100；现价关系尚未确认。";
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

function calcAnalysis(candles, bundle = null) {
  const closes = candles.map((item) => toNumber(item.close));
  const highs = candles.map((item) => toNumber(item.high));
  const lows = candles.map((item) => toNumber(item.low));
  const volumes = candles.map((item) => toNumber(item.volume));
  const core = bundle?.core_indicator_series || {};
  const secondary = bundle?.secondary_indicator_series || {};
  const hasFullBundle = core?.ema_12 && core?.rsi_14 && core?.macd_hist && secondary?.adx_14;
  if (hasFullBundle) {
    const vegas = ema(closes, 144);
    return {
      closes, volumes,
      ema12: sanitizeChartSeries(core.ema_12), ema30: sanitizeChartSeries(core.ema_30),
      ema60: sanitizeChartSeries(core.ema_60), ema120: sanitizeChartSeries(core.ema_120),
      vegasFastLow: vegas, vegasFastHigh: ema(closes, 169),
      vegasSlowLow: ema(closes, 576), vegasSlowHigh: ema(closes, 676),
      rsiValues: sanitizeChartSeries(core.rsi_14),
      macdValues: { line: sanitizeChartSeries(core.macd_line), signal: sanitizeChartSeries(core.macd_signal), hist: sanitizeChartSeries(core.macd_hist) },
      atrValues: sanitizeChartSeries(core.atr_14),
      adxValues: { adxValues: sanitizeChartSeries(secondary.adx_14), plusDi: sanitizeChartSeries(secondary.plus_di), minusDi: sanitizeChartSeries(secondary.minus_di) },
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
  let computedAdx = null;
  let computedBoll = null;
  let computedKdj = null;
  const ensureMacd = () => (computedMacd ||= macd(closes));
  const ensureAtr = () => (computedAtr ||= atr(highs, lows, closes, 14));
  const ensureAdx = () => (computedAdx ||= adx(highs, lows, closes, 14));
  const ensureBoll = () => (computedBoll ||= bbands(closes, 20, 2));
  const ensureKdj = () => (computedKdj ||= kdj(highs, lows, closes, 9));
  return {
    closes,
    volumes,
    ema12: useSeriesOrBuild(core.ema_12, () => ema(closes, 12), closes.length),
    ema30: useSeriesOrBuild(core.ema_30, () => ema(closes, 30), closes.length),
    ema60: useSeriesOrBuild(core.ema_60, () => ema(closes, 60), closes.length),
    ema120: useSeriesOrBuild(core.ema_120, () => ema(closes, 120), closes.length),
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
    adxValues: {
      adxValues: useSeriesOrBuild(secondary.adx_14, () => ensureAdx().adxValues, closes.length),
      plusDi: useSeriesOrBuild(secondary.plus_di, () => ensureAdx().plusDi, closes.length),
      minusDi: useSeriesOrBuild(secondary.minus_di, () => ensureAdx().minusDi, closes.length),
    },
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
            return range === 0 ? 0 : (value - built.lower[index]) / range;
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
            return value === null || !base ? 0 : ((value - base) / base) * 100;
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
            return value === null || previous === null || !previous ? 0 : ((value - previous) / previous) * 100;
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
    ema120: sliceSeries(analysis.ema120, limit),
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
            <button id="analysis-refresh" class="primary-button compact">刷新分析</button>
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
            <h2>标记价格 ${knowledgeTooltip("Mark / Index / Deviation", "tone-bullish", "每 15 秒更新报价，进入页面或切换品种立即读取。", { extra: "报价超过 60 秒未更新会标记为过期，历史价格仅供参考。" })}</h2>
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
  const numeric = series.map((value) => Number(value)).filter((value) => Number.isFinite(value));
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
    ema120,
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
  const evidence = [];
  let score = 0;

  if (ema30 > ema60 && ema60 > ema120) {
    score += 2;
    evidence.push({ side: "long", weight: 2, text: "均线结构向上" });
  } else if (ema30 < ema60 && ema60 < ema120) {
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
  if (rsi >= 55) {
    score += 0.5;
    evidence.push({ side: "long", weight: 0.5, text: "短线动量偏强" });
  } else if (rsi <= 45) {
    score -= 0.5;
    evidence.push({ side: "short", weight: 0.5, text: "短线动量偏弱" });
  }
  if (Number.isFinite(obvLatest) && Number.isFinite(obvBaseline)) {
    if (obvLatest > obvBaseline) {
      score += 0.5;
      evidence.push({ side: "long", weight: 0.5, text: "量能偏向流入" });
    } else if (obvLatest < obvBaseline) {
      score -= 0.5;
      evidence.push({ side: "short", weight: 0.5, text: "量能偏向流出" });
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
    return `<div class="status-mode-badge"><span>交易判断更新中</span></div>`;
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

function setRefreshBusy(isBusy, label = "刷新分析") {
  const button = document.getElementById("analysis-refresh");
  if (!button) return;
  button.setAttribute("aria-busy", isBusy ? "true" : "false");
  button.dataset.busy = isBusy ? "true" : "false";
  button.setAttribute("aria-label", isBusy ? `${label}，请稍候` : "刷新分析");
  // Keep the stable action label while work is running. The current task phase
  // is rendered in the status strip; changing this text made the otherwise
  // usable toolbar button disappear from text-based navigation and tests.
  button.textContent = "刷新分析";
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
  if (next) next.textContent = "等待后台快照";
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
      const prepared = workbench ? workbench.chartConfig(key, config) : config;
      if (prepared) renderChart(key, canvas, prepared);
    }
    if (index + 1 < defs.length) await nextAnimationFrame();
  }
}

async function loadAll(force = false, token = activeRenderToken) {
  if (!isRunActive(token)) return { status: "aborted", data: null, refreshed: false, error: null };
  void enhanceLatestMark(token, { preferLive: true });
  let bundleMode = null;
  let bundleSecondary = null;
  activeRangeClassification = null;
  activeDirectionalBias = null;
  // 2026-08-15: fade chart panels + paint skeletons before kicking off
  renderAnalysisStatus("正在读取缓存", "loading", bundleMode, bundleSecondary);
  setRefreshBusy(true, force ? "计算中" : "读取中");
  analysisRequestPending = true;
  try {
    abortController?.abort();
    abortController = new AbortController();
    const requestSignal = abortController.signal;
    let bundle = await api.getAnalysisBundle(
      appState.selectedInstrumentId,
      appState.selectedTimeframe,
      appState.selectedViewWindow,
      { force: true, signal: requestSignal },
    );
    if (!isRunActive(token)) return { status: "aborted", data: null, refreshed: false, error: null };

    const needsRefresh = force || ["missing", "stale", "refreshing", "error"].includes(bundle?.status);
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
      if (!taskKey) throw new Error("后台未返回可跟踪的分析任务");
      renderAnalysisStatus(force ? "正在刷新当前分析快照" : "当前快照准备中", "loading");
      setRefreshBusy(true, force ? "刷新中" : "计算中");
      await waitForPrecomputeTask(taskKey, {
        signal: requestSignal,
        intervalMs: 1000,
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
    document.getElementById("analysis-summary").textContent = "拉取失败，可手动重试";
    displayLatestMark(null);
    document.getElementById("analysis-signal-cards").innerHTML = errorState(errMsg);
    for (const id of ANALYSIS_CHART_IDS) {
      const wrap = document.querySelector(`[data-analysis-chart-id="${id}"]`);
      if (wrap) wrap.innerHTML = '<div class="empty-state">分析快照暂不可用，请刷新重试。</div>';
    }
    for (const key of ["window", "vegas", "boll", "rsi", "volume", "macd"]) {
      const copy = document.getElementById(`analysis-${key}-copy`);
      if (copy) copy.textContent = "";
    }
    renderAnalysisStatus("拉取失败：" + errMsg.substring(0, 40), "danger", bundleMode, bundleSecondary);
    finishAnalysisTransition();
    return { status: "error", data: null, refreshed: false, error };
  } finally {
    if (isRunActive(token)) { analysisRequestPending = false; setRefreshBusy(false); }
  }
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
      throw new Error(bundle.status_message || "后台任务完成，但分析快照仍没有有效 K 线");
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
      ema120: analysis.ema120,
      atrValues: analysis.atrValues,
    });
    const trendText = trendInterpretation(close, analysis.ema30.at(-1), analysis.ema60.at(-1), analysis.ema120.at(-1), analysis.rsiValues.at(-1));
    const rsiText = rsiInterpretation(analysis.rsiValues.at(-1) || 0);
    const macdText = macdInterpretation(
      analysis.macdValues.hist.at(-1) || 0,
      analysis.macdValues.line.at(-1) || 0,
      analysis.macdValues.signal.at(-1) || 0,
      analysis.macdValues.hist.at(-2) || 0,
    );
    const adxValue = analysis.adxValues.adxValues.at(-1) || 0;
    const plusDiValue = analysis.adxValues.plusDi.at(-1) || 0;
    const minusDiValue = analysis.adxValues.minusDi.at(-1) || 0;
    const adxText = adxInterpretation(adxValue, plusDiValue, minusDiValue);
    const bollWidth = analysis.boll.width.at(-1) || 0;
    const bollWidthPct = (bollWidth / (analysis.boll.middle.at(-1) || 1)) * 100;
    const volText = volatilityInterpretation(bollWidthPct, analysis.atrValues.at(-1) || 0, close);
    const vegasText = vegasInterpretation(close, analysis.ema12.at(-1) || 0, analysis.vegasFastLow.at(-1) || 0, analysis.vegasFastHigh.at(-1) || 0, analysis.vegasSlowLow.at(-1) || 0);
    const obvText = obvInterpretation(analysis.obvValues, analysis.closes);
    const vwap50 = analysis.vwapValues?.vwap50?.at(-1);
    const vwap100 = analysis.vwapValues?.vwap100?.at(-1);
    const vwapSpread = analysis.vwapValues?.spreadPct?.at(-1) || 0;
    const vwapSlope = analysis.vwapValues?.slope10?.at(-1) || 0;
    const vwapText = vwapInterpretation(close, Number(vwap50), Number(vwap100), Number(vwapSlope), Number(vwapSpread));
    const kValue = analysis.kdjValues.k.at(-1) || 0;
    const dValue = analysis.kdjValues.d.at(-1) || 0;
    const jValue = analysis.kdjValues.j.at(-1) || 0;
    const kdjText = kdjInterpretation(kValue, dValue, jValue, analysis.kdjValues.k.at(-2) || kValue, analysis.kdjValues.d.at(-2) || dValue);
    const cciValue = analysis.cciValues.at(-1) || 0;
    const cciText = cciInterpretation(cciValue);
    const latestCandle = candles.at(-1);
    activeDirectionalBias = classifyDirectionalBias({
      close,
      ema30: analysis.ema30.at(-1) || 0,
      ema60: analysis.ema60.at(-1) || 0,
      ema120: analysis.ema120.at(-1) || 0,
      rsi: analysis.rsiValues.at(-1) || 0,
      macdHist: analysis.macdValues.hist.at(-1) || 0,
      macdLine: analysis.macdValues.line.at(-1) || 0,
      adx: adxValue,
      plusDi: plusDiValue,
      minusDi: minusDiValue,
      vwap50: Number(vwap50),
      vwap100: Number(vwap100),
      obvLatest: analysis.obvValues.at(-1),
      obvBaseline: sma(analysis.obvValues, 20).at(-1),
    });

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
    const cards = [
      { key: "ema-trend", eyebrow: "TREND", title: "趋势信号", value: formatNumber(analysis.ema30.at(-1)), unit: "价格 · USDT", label: "EMA 30", desc: trendText, tone: signalTone(trendText), toneLabel: signalLabel(trendText) },
      { key: "adx", eyebrow: "TREND", title: "趋势强度", value: `${formatNumber(adxValue, 1)} / ${formatNumber(plusDiValue, 1)} / ${formatNumber(minusDiValue, 1)}`, unit: "0–100 强度分", label: "ADX / +DI / -DI", desc: adxText, tone: signalTone(adxText), toneLabel: signalLabel(adxText) },
      { key: "macd", eyebrow: "MOMENTUM", title: "MACD 柱状值", value: formatNumber(analysis.macdValues.hist.at(-1)), unit: "价差 · USDT", label: "MACD", desc: macdText, tone: signalTone(macdText), toneLabel: signalLabel(macdText) },
      { key: "rsi", eyebrow: "MOMENTUM", title: "动量信号", value: formatNumber(analysis.rsiValues.at(-1)), unit: "0–100 水平分", label: "RSI", desc: rsiText, tone: signalTone(rsiText), toneLabel: signalLabel(rsiText) },
      { key: "volatility", eyebrow: "VOLATILITY", title: "波动信号", value: `${formatNumber(bollWidthPct, 2)}% / ${formatNumber(analysis.atrValues.at(-1))}`, unit: "宽度 % / ATR USDT", label: "BOLL 宽度 / ATR", desc: volText, tone: signalTone(volText), toneLabel: signalLabel(volText) },
      { key: "vwap", eyebrow: "VOLUME", title: "VWAP 成本", value: `${formatNumber(vwap50)} / ${formatNumber(vwap100)}`, unit: "价格 · USDT", label: "VWAP 50 / 100", desc: vwapText, tone: signalTone(vwapText), toneLabel: signalLabel(vwapText) },
      { key: "obv", eyebrow: "VOLUME", title: "OBV 量能", value: formatMagnitude(analysis.obvValues.at(-1)), unit: "累计量能", label: "OBV", desc: obvText, tone: signalTone(obvText), toneLabel: signalLabel(obvText) },
      { key: "kdj", eyebrow: "MOMENTUM", title: "KDJ 动能", value: `${formatNumber(kValue, 1)} / ${formatNumber(dValue, 1)} / ${formatNumber(jValue, 1)}`, unit: "0–100 水平分", label: "K / D / J", desc: kdjText, tone: signalTone(kdjText), toneLabel: signalLabel(kdjText) },
      { key: "cci", eyebrow: "MOMENTUM", title: "CCI 偏离", value: formatNumber(cciValue, 1), unit: "偏离分 · 无固定区间", label: "CCI 20", desc: cciText, tone: signalTone(cciText), toneLabel: signalLabel(cciText) },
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
            lineDataset("EMA120", analysis.ema120, getSeriesColor("EMA120"), { borderWidth: 2.6 }),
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
            // EMA12 = bright + thin (active 12-period crossover signal).
            lineDataset("EMA12", analysis.ema12, getSeriesColor("EMA12"), { borderWidth: 1.6 }),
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
// A bundle's `mark` may itself be old (cached analysis snapshot taken minutes
// or days earlier). Showing that number on first paint — even for 200ms —
// tells the user the wrong price. We refuse to render a bundle-derived mark
// older than this and wait for the live /market-prices/marks/latest fetch
// to fill the card instead.
const BUNDLE_MARK_STALE_AFTER_MS = 30 * 1000;

function applyMarkFreshness(markPayload, { preferLive = false } = {}) {
  const freshnessEl = document.getElementById("analysis-mark-freshness");
  if (!freshnessEl) return;
  const ageMs = Date.now() - new Date(markPayload?.ts_event || "").getTime();
  const fresh = Number.isFinite(ageMs) && ageMs >= 0 && ageMs < MARK_STALE_AFTER_MS;
  freshnessEl.textContent = fresh ? "实时" : "报价过期";
  freshnessEl.className = fresh ? "chip chip-neutral" : "chip chip-warning";
  const next = document.getElementById("analysis-mark-next");
  if (next) next.textContent = fresh ? "每 15 秒更新" : "历史报价，仅供参考；正在重试";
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
  displayLatestMark(null);
  try {
    const markPayload = await api.getLatestMark(instrumentId, {
      preferLive, persistLive: false, force: true,
      signal: controller.signal, timeoutMs: 8000,
    });
    if (!isRunActive(token) || controller.signal.aborted || markController !== controller
        || appState.selectedInstrumentId !== instrumentId) return null;
    displayLatestMark(markPayload, { preferLive });
    return markPayload;
  } catch (error) {
    if (!controller.signal.aborted && isRunActive(token) && markController === controller) {
      applyMarkFreshness(latestDisplayedMark);
      const next = document.getElementById("analysis-mark-next");
      if (next) next.textContent = "报价更新失败，15 秒后重试";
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

  document.getElementById("analysis-refresh").addEventListener("click", refreshAnalysis, { signal: pageController.signal });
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
    markTimer = window.setInterval(refreshMarkOnly, 15000);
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
    async pause() {},
    async resume() {
      await refreshMarkOnly();
    },
    ready: loadPromise,
  };
}
