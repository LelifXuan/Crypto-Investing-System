import { cleanUserText } from "./adapter.js?v=e9-refresh-job-v1";

const PERIOD_LABEL = { "1w": "周线", "1d": "日线", "4h": "4H" };

export function renderTimeframeFocus(model, timeframe, helpers) {
  const { escapeHtml, formatNumber } = helpers;
  const node = (model.timeframe_stack || []).find((item) => item?.timeframe === timeframe);
  const period = PERIOD_LABEL[timeframe] || timeframe.toUpperCase();
  if (!node) {
    return `<section class="strategy-timeframe-focus card" data-timeframe="${escapeHtml(timeframe)}">
      <p class="eyebrow">SELECTED TIMEFRAME · ${escapeHtml(period)}</p>
      <h2>${escapeHtml(period)}数据待发布</h2>
      <p>该周期分析待更新。</p>
    </section>`;
  }

  const side = String(node.direction || "WAIT").toUpperCase();
  const tone = side === "LONG" ? "bullish" : side === "SHORT" ? "bearish" : "neutral";
  const conclusion = side === "LONG" ? "偏多" : side === "SHORT" ? "偏空" : "中性，无明确方向";
  const decision = model.opportunity_decisions?.[timeframe];
  const planEvidence = new Set([...(decision?.setup_evidence || []), ...(decision?.execution_evidence || [])]);
  const evidence = (Array.isArray(node.evidence) ? node.evidence : [])
    .filter((item) => !planEvidence.has(item))
    .map((item) => cleanUserText(String(item || "")))
    .filter((item) => item && !item.includes("当前策略状态") && !item.includes("INVALID_PLAN_LEVELS"));
  const score = (value) => value != null && Number.isFinite(Number(value)) ? formatNumber(value, 0) : "—";
  const confidence = node.confidence == null ? "—" : score(node.confidence);
  const qualityLabel = confidence === "—" ? "证据质量 待评估" : `证据质量 ${escapeHtml(confidence)}/100`;
  const livePrice = model.data_access?.unified
    ? model.data_access.unified.unified_state?.current_price ?? node.current_price
    : model.unified_state?.current_price ?? node.current_price;
  const historical = ["stale", "stale_revalidating"].includes(model.cache_state)
    || ["WAIT_DATA", "PRICE_UNAVAILABLE", "PRICE_STALE"].includes(decision?.status);
  const metrics = [
    ["多 / 空评分", `${score(node.long_score)} / ${score(node.short_score)}`],
    ...([
      ["参考价格", livePrice],
      ["支撑参考", node.key_support],
      ["压力参考", node.key_resistance],
      ["结构失效参考", node.invalidation],
    ].filter(([, value]) => value != null).map(([label, value]) => [label, formatNumber(value, 2)])),
  ];

  return `<section class="strategy-timeframe-focus card" data-timeframe="${escapeHtml(timeframe)}" data-tone="${tone}">
    <div class="strategy-timeframe-focus-head">
      <div>
        <h2>${historical ? "上次" : ""}${escapeHtml(period)}背景 · ${escapeHtml(conclusion)}</h2>
      </div>
      <span class="strategy-timeframe-focus-confidence" title="数据新鲜度、证据覆盖与信号一致性">${qualityLabel}</span>
    </div>
    <div class="strategy-timeframe-focus-metrics">
      ${metrics.map(([label, value]) => `<div><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`).join("")}
    </div>
    ${evidence.length ? `<details class="strategy-collapsible strategy-background-evidence"><summary>周期背景依据</summary><ul class="strategy-timeframe-focus-evidence">${[...new Set(evidence)].map((line) => `<li>${escapeHtml(line)}</li>`).join("")}</ul></details>` : ""}
  </section>`;
}
