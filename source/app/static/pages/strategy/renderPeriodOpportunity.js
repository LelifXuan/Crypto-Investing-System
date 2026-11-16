import { cleanUserText } from "./adapter.js?v=e9-refresh-job-v1";
import { formatPlanPrice } from "./formatPlanPrice.js";
import { hasValidExecutionLevels } from "./executionLevels.js";

const PERIOD = { "1w": "周线", "1d": "日线", "4h": "4H", "1h": "1H" };
const SIDE = { LONG: "做多", SHORT: "做空", NONE: "等待方向" };
// A4（2026-11-16 交易有效性审查 P2）：模型杠杆是单仓保证金数学，不含账户
// 权益与组合风险。任何杠杆数字都必须同屏标注该口径，避免被读作账户级建议。
const LEVERAGE_CAVEAT = "未计入账户资金/组合风险";
const STATUS = {
  READY: "可按计划执行",
  WAIT_TRIGGER: "等待入场触发",
  WAIT_LEVELS: "等待有效进出场价位",
  WAIT_DATA: "执行数据准备中",
  WAIT_RISK: "风险预算不足",
  NO_DIRECTION: "暂无交易方向",
  BLOCKED: "暂停开仓",
  invalid_execution_levels: "执行价位几何关系无效",
  PRICE_UNAVAILABLE: "行情暂不可用", PRICE_STALE: "价格待更新",
  INVALID_PLAN_LEVELS: "进出场价位关系失效", SETUP_INVALIDATED: "原计划已失效",
  STOP_HIT: "已到达止损参考", TP2_HIT: "已到达交易目标", SETUP_EXPIRED: "原计划已到期",
  data_not_fresh: "策略数据已过期", strategy_degraded: "策略证据不完整",
  period_decision_missing: "本周期判断尚未发布", period_decision_unavailable: "本周期判断不可用",
};
const TARGET_SOURCE = { trade_plan: "交易周期结构", observed_structure: "已观测结构位", atr_projection: "基于交易周期 ATR 的模型投影" };

export function renderPeriodOpportunity(decision, model, helpers) {
  const { escapeHtml } = helpers;
  const trade = PERIOD[decision.trade_timeframe] || decision.trade_timeframe;
  const execution = PERIOD[decision.execution_timeframe] || decision.execution_timeframe;
  const side = SIDE[decision.side] || SIDE.NONE;
  const scan = model.scan_item;
  const stale = ["stale", "stale_revalidating"].includes(model.cache_state);
  // Old-rule levels are display-only history; the active decision remains
  // disabled until the tracked refresh publishes a current-rule snapshot.
  const displayPlan = stale && decision.historical_plan ? decision.historical_plan : decision;
  const dataPending = ["WAIT_DATA", "PRICE_UNAVAILABLE", "PRICE_STALE"].includes(decision.status);
  const gateRejected = stale || scan?.qualified === false || decision.status !== "READY" || decision.permission !== "allow";
  // Keep a published stale plan readable as history, with execution disabled.
  const claimedLevels = (!gateRejected || stale) && displayPlan.levels_active && Boolean(displayPlan.entry_zone?.length);
  // A1（2026-11-16 交易有效性审查 P1-1）：详情抽屉是执行读取路径上最后一道
  // 显示防线。矩阵层（executionLevels.hasValidExecutionLevels）与扫描接口层
  // （scan_safety.guard_scan_execution）都拒绝 null/零价/几何无效的执行价位，
  // 但本渲染器此前只检查 entry_zone?.length——畸形已发布快照（历史快照、
  // 写入异常、旧规则残留）仍会渲染「可按计划执行 + 建议 N×」。
  // 守卫口径与 executionLevels.js 完全一致：全部价位必须是有效正数，且
  // 止损、首目标、周期目标与入场区间保持 LONG/SHORT 正确方向关系。
  // stale 历史计划不走守卫：历史价位只读展示（杠杆「暂不使用」），
  // 与 2026-11-05 已核行为一致。
  const usablePrice = (value) => {
    if ((typeof value !== "number" && typeof value !== "string") || value === "") return false;
    const price = Number(value);
    return Number.isFinite(price) && price > 0;
  };
  const zoneValues = Array.isArray(displayPlan.entry_zone) ? displayPlan.entry_zone : [];
  const pricesUsable = zoneValues.length > 0 && zoneValues.every(usablePrice)
    && usablePrice(displayPlan.invalidation_price)
    && usablePrice(displayPlan.take_profit_1)
    && usablePrice(displayPlan.horizon_target);
  const geometryOk = !claimedLevels || hasValidExecutionLevels({
    entry_zone: displayPlan.entry_zone,
    stop_loss: displayPlan.invalidation_price,
    take_profit_1: displayPlan.take_profit_1,
    horizon_target: displayPlan.horizon_target,
    direction: decision.side,
  });
  const invalidPlanLevels = Boolean(claimedLevels) && !stale && !geometryOk;
  const rejected = gateRejected || invalidPlanLevels;
  const status = stale ? "旧快照 · 等待更新"
    : invalidPlanLevels
      // 价位缺失/为零与方向几何违反是两种失效，分开表述。
      ? (pricesUsable ? STATUS.invalid_execution_levels : STATUS.INVALID_PLAN_LEVELS)
      : scan?.qualified === false && decision.status === "READY"
        ? "交易门槛未通过" : STATUS[decision.status] || "状态待确认";
  // 价位/几何守卫失败时整组计划数字与杠杆卡片一并撤下：畸形价位不得以
  // 「计划参数」形态留在执行读取路径上。
  const levels = claimedLevels && !invalidPlanLevels;
  const zone = levels ? displayPlan.entry_zone.map(formatPlanPrice).join(" – ") : "未形成有效计划";
  const stop = levels && displayPlan.invalidation_price ? formatPlanPrice(displayPlan.invalidation_price) : "—";
  const target = levels && displayPlan.take_profit_1 ? formatPlanPrice(displayPlan.take_profit_1) : "—";
  const horizonTarget = levels && displayPlan.horizon_target ? formatPlanPrice(displayPlan.horizon_target) : "—";
  const firstRr = levels && displayPlan.first_risk_reward ? displayPlan.first_risk_reward : "—";
  const rr = levels && displayPlan.risk_reward?.value ? displayPlan.risk_reward.value : "—";
  const firstRrText = firstRr === "—" ? "—" : `${firstRr}:1`;
  const rrText = rr === "—" ? "—" : `${rr}:1`;
  const expectedMove = levels && displayPlan.expected_move_pct ? `${displayPlan.expected_move_pct}%` : "—";
  const stopDistance = levels && displayPlan.stop_distance_pct ? `${displayPlan.stop_distance_pct}%` : "—";
  const leverage = !rejected && decision.recommended_leverage > 0
    ? `建议 ${decision.recommended_leverage}×`
    : !rejected && decision.planned_leverage > 0
      ? `触发后计划 ${decision.planned_leverage}×`
      : "暂不使用";
  const evidenceGroups = [
    [`${trade}形态依据`, decision.setup_evidence || []],
    [`${execution}入场依据`, decision.execution_evidence || []],
  ].filter(([, lines]) => lines.length);
  const gateReasons = (scan?.qualification_reasons || [])
    .filter((reason) => reason !== decision.primary_reason?.code)
    .map((reason) => STATUS[reason] || "入场条件未满足")
    .filter(Boolean);
  const readable = (value) => cleanUserText(value).replace(/\b(1w|1d|4h|1h)\b/g, (tf) => PERIOD[tf]);
  // 价位守卫失败时，判断依据行不得再引用 primary_reason 里的可执行话术，
  // 只显示守卫给出的失效口径。
  const gateExplanation = invalidPlanLevels
    ? status
    : readable(decision.primary_reason?.message || status);
  const metric = (key, label, value) => `<div data-plan-metric="${key}"><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value)}</dd></div>`;
  return `<section class="strategy-period-opportunity card" data-tone="${rejected ? "neutral" : decision.side === "LONG" ? "bullish" : "bearish"}" data-opportunity-id="${escapeHtml(decision.opportunity_id || "")}" data-trade-timeframe="${escapeHtml(decision.trade_timeframe || "")}" data-execution-timeframe="${escapeHtml(decision.execution_timeframe || "")}">
    <div class="strategy-opportunity-heading">
      <div><p class="eyebrow">${escapeHtml(trade)}交易 · ${escapeHtml(execution)}执行</p><h2>${stale ? "上次交易计划" : dataPending ? "执行数据待更新" : rejected ? "暂无可执行机会" : `${escapeHtml(side)}机会`}</h2></div>
      <span class="strategy-opportunity-status">${escapeHtml(status)}</span>
    </div>
    <div class="strategy-period-gate" data-trade-eligible="${rejected ? "false" : "true"}"><p>${escapeHtml(gateExplanation)}</p>${gateReasons.length ? `<small>${escapeHtml([...new Set(gateReasons)].join("；"))}</small>` : ""}</div>
    ${levels ? `<dl class="strategy-plan-prices">
      ${metric("entry", "入场区间", zone)}
      ${metric("stop", `${PERIOD[decision.stop_source] || trade}结构失效参考`, stop)}
      ${metric("first-target", `${execution}第一目标`, target)}
      ${metric("trade-target", `${trade}交易目标${decision.target_source === "atr_projection" ? " · 模型估计" : ""}`, horizonTarget)}
    </dl>
    <dl class="strategy-plan-ratios">
      ${metric("rr", "交易盈亏比", rrText)}
      ${metric("first-rr", "首目标盈亏比", firstRrText)}
      ${metric("move", "目标幅度", expectedMove)}
      ${metric("stop-distance", "失效价距离", stopDistance)}
    </dl>` : ""}
    ${evidenceGroups.length || levels ? `<details class="strategy-collapsible strategy-plan-evidence"><summary>入场依据与计划参数</summary>
      <div class="strategy-evidence-columns">${evidenceGroups.map(([label, lines]) => `<section><h3>${escapeHtml(label)}</h3><ul>${[...new Set(lines)].map((line) => `<li>${escapeHtml(readable(line))}</li>`).join("")}</ul></section>`).join("")}</div>
      ${levels ? `<dl class="strategy-plan-parameters">
        ${metric("target-source", "交易目标来源", TARGET_SOURCE[decision.target_source] || "来源待确认")}
        ${metric("leverage", "模型杠杆参考", leverage)}
      </dl><p class="strategy-leverage-caveat">杠杆为单仓保证金参考口径，${LEVERAGE_CAVEAT}。</p>${decision.leverage_reason ? `<p class="strategy-leverage-reason">${escapeHtml(decision.leverage_reason)}</p>` : ""}` : ""}
    </details>` : ""}
  </section>`;
}
