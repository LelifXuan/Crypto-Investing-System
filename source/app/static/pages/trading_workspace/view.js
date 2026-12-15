import { chartWindowReady } from "../referenceInstruments.js";
import { technicalReading, structureReading, referenceChartSelection, structurePreviewSelection, TIMEFRAME } from "./reference_evidence.js?v=workspace-gate-20261213";
import { renderIndicatorChart, renderStructureChart } from "./evidence_charts.js?v=workspace-gate-20261213";
/**
 * 交易工作区骨架：布局渲染与 URL 状态纯函数（W1-C / P05.1）。
 *
 * 合同：trading-workspace-contract-v1（app/schemas/trading_workspace.py 冻结）。
 * 渲染输入是合同 payload（W1 阶段为 tests/fixtures/trading_workspace/
 * contract_v1_normal.json 的解析结果；真实 API 接入后保持同一形状）。
 *
 * 标的与周期选择后先展示技术与结构研判，逐根读值的价格图按需展开。
 *
 * URL 状态约定（同文档「冻结口径」）：
 *   查询参数固定为 horizon / instrument / product；市场由路径区分
 *   （/crypto 与 /traditional，本函数以 pathname 判定）。
 *   五个交易级别视图共用本模块（WORKSPACE_VIEWS 五项），不建五套页面；
 *   /traditional 只有周线与日线，不提供 4h 假入口（G-U01）。
 *   非法参数不静默吞掉：回落到默认值并生成 notices 说明（G-U01）。
 *
 * 降级原则（设计手册 7.10 / 8）：
 *   空态说明「为什么没有」与「下一步」；缺字段显示「待评估」，不伪造 0 值；
 *   可用态（ready/stale/missing 等）与市场方向分开表达。
 *
 * 本模块保持纯函数（不触碰 DOM），可被 Node 直接导入做行为校验；
 * DOM 装配与取数生命周期在 index.js。
 */

import { escapeHtml } from "../../core/dom.js";
import { appState, isRetiredCryptoInstrument } from "../../core/state.js";
import { chartNumber as formatLevelPrice } from "../research/chart_presentation.js";
import { renderConditionChanges } from "./judgment_changes.js";
import { renderPriceChart } from "./chart.js?v=workspace-gate-20261213";
import {
  EVENT_TIMING_LABELS,
  OBSERVATION_NOTES,
  JUDGMENT_EVENT_PREVIEW_LIMIT,
  buildChainRows,
  buildEventRows,
  describeFrozenAssumptions,
  describeJudgment,
  describeTrackingEntry,
  formatMoment,
  judgmentSetupLabel,
  judgmentStateLabel,
  judgmentVersionLabel,
  summariseEvolution,
  summariseTrackedEvents,
} from "./judgments.js";
import {
  PLAN_COST_FIELDS,
  PLAN_FIELD_LABELS,
  buildBudgetRows,
  buildPlanPreview,
  describePlanEligibility,
  initialPlanDraft,
  isTerminalOpportunity,
  matchesPlanScope,
  planFieldError,
  planSnapshotId,
  planStatusLabel,
} from "./plan_controls.js";

// ---------------------------------------------------------------------------
// 合同词表（与 app/schemas/trading_workspace.py 对齐，只读消费）
// ---------------------------------------------------------------------------

export const CONTRACT_VERSION = "trading-workspace-contract-v1";

export const MARKET_CRYPTO = "crypto";
export const MARKET_TRADITIONAL = "traditional";

// 合同 Instrument.market 的传统市场取值：commodity/equity 是细分资产市场，
// ``traditional`` 是 C71 首批 OKX 现货代币（XQQQ/XAUT）登记的工作区市场。
// 三者都属于「指数与黄金」页，缺任一个都会把真实标的过滤成「尚未接入」。
const TRADITIONAL_CONTRACT_MARKETS = ["commodity", "equity", "traditional"];

export const HORIZON_WEEKLY = "weekly";
export const HORIZON_DAILY = "daily";
export const HORIZON_H4 = "h4";

/** 五个交易级别视图的共享入口（算法合同 3 表）。一份模块、五项配置。 */
export const WORKSPACE_VIEWS = [
  { market: MARKET_CRYPTO, horizon: HORIZON_WEEKLY, label: "周线" },
  { market: MARKET_CRYPTO, horizon: HORIZON_DAILY, label: "日线" },
  { market: MARKET_CRYPTO, horizon: HORIZON_H4, label: "4H" },
  { market: MARKET_TRADITIONAL, horizon: HORIZON_WEEKLY, label: "周线" },
  { market: MARKET_TRADITIONAL, horizon: HORIZON_DAILY, label: "日线" },
];

/** 第一次进入默认 CRYPTO 周线（冻结口径 1.2）。 */
export const DEFAULT_VIEW = WORKSPACE_VIEWS[0];

export function viewsForMarket(market) {
  return WORKSPACE_VIEWS.filter((view) => view.market === market);
}

export function isSupportedHorizon(market, horizon) {
  return viewsForMarket(market).some((view) => view.horizon === horizon);
}

function normalizeMarket(market) {
  return market === MARKET_TRADITIONAL ? MARKET_TRADITIONAL : MARKET_CRYPTO;
}

function marketLabel(market) {
  return market === MARKET_TRADITIONAL ? "指数与黄金" : "CRYPTO";
}

function horizonLabel(horizon) {
  const view = WORKSPACE_VIEWS.find((item) => item.horizon === horizon);
  return view ? view.label : horizon;
}

// ---------------------------------------------------------------------------
// 展示词表：可用态与市场方向分开（设计手册 8）；状态词不带动词
// ---------------------------------------------------------------------------

const AVAILABILITY_META = {
  ready: { label: "已就绪", chip: "chip-info" },
  stale: { label: "旧快照", chip: "chip-warning" },
  missing: { label: "缺失", chip: "chip-neutral" },
  unavailable: { label: "不可用", chip: "chip-danger" },
  not_applicable: { label: "不适用", chip: "chip-neutral" },
};

const OPPORTUNITY_STATE_META = {
  watching: { label: "观察中", chip: "chip-neutral" },
  armed: { label: "待触发", chip: "chip-info" },
  triggered: { label: "曾触发", chip: "chip-info" },
  expired: { label: "已过期", chip: "chip-neutral" },
  invalidated: { label: "已失效", chip: "chip-neutral" },
  closed: { label: "已结束", chip: "chip-neutral" },
};

const DIRECTION_META = {
  long: { label: "做多", chip: "chip-bullish-soft" },
  short: { label: "做空", chip: "chip-bearish-soft" },
};

const SETUP_LABELS = {
  trend_pullback: "趋势回调",
  breakout_retest: "突破回踩",
};

const CONDITION_LABELS = {
  zone_high: "触发区间上沿",
  zone_low: "触发区间下沿",
  confirm_close_gt: "确认收盘高于",
  confirm_close_lt: "确认收盘低于",
  close_below: "收盘低于",
  close_above: "收盘高于",
  protective_boundary: "保护边界",
  // 机会/计划载荷里实际出现的键。此前未登记 对应 前台直接显示原始键名
  // （如 ``protective_stop`` / ``chase_limit``），属于机器信息外露。
  protective_stop: "保护止损",
  chase_limit: "追价上限",
  entry_zone_high: "入场区间上沿",
  entry_zone_low: "入场区间下沿",
  target: "目标价",
  targets: "目标价",
};

const PLAN_LABELS = {
  entry_zone_low: "入场区间下沿",
  entry_zone_high: "入场区间上沿",
  protective_stop: "保护止损",
};

const PENDING_TEXT = "待评估";
const UNAVAILABLE_TEXT = "尚未接入";

// ---------------------------------------------------------------------------
// 加载相位与旧快照（LKG）口径（P05.3）
//
// 相位只描述「这次请求走到哪一步」，不描述市场好坏：
//   loading    无任何成功载荷、请求在途：四区骨架（不是通用 loading 壳）
//   ready      展示的载荷与当前选择一致，且最近一次请求成功
//   refreshing 旧发布保留在内部，等待新发布时只显示骨架
//   stale      刷新失败，隐藏旧数据并在后台恢复
//   error      暂无有效数据，保留导航
// ---------------------------------------------------------------------------

export const WORKSPACE_PHASES = Object.freeze({
  LOADING: "loading",
  READY: "ready",
  REFRESHING: "refreshing",
  STALE: "stale",
  ERROR: "error",
});

/**
 * 由状态推导相位（纯函数，Node 可直接校验）。
 * 内部保留缓存状态。渲染前将未验证的刷新和失败映射为骨架和空态。
 * 后台静默重读期间只延续同范围、时效内的有效发布。
 */
export function resolveWorkspacePhase({
  hasPayload = false,
  refreshing = false,
  refreshFailed = false,
  seeded = false,
  quiet = false,
} = {}) {
  if (!hasPayload) {
    return refreshFailed ? WORKSPACE_PHASES.ERROR : WORKSPACE_PHASES.LOADING;
  }
  if (quiet && refreshing) return WORKSPACE_PHASES.READY;
  if (refreshing) return WORKSPACE_PHASES.REFRESHING;
  if (refreshFailed) return WORKSPACE_PHASES.STALE;
  if (seeded) return WORKSPACE_PHASES.REFRESHING;
  return WORKSPACE_PHASES.READY;
}

/** 失败原因码到可见说明的映射。未知码如实回显原文，不猜结论。 */
const FAILURE_REASON_LABELS = {
  network: "网络不可达",
  payload: "响应格式无法解析",
  identity_mismatch: "响应与所选标的不一致",
  instrument_identity_incomplete: "标的目录信息不完整，请切换标的或核对合约配置",
  instrument_retired: "该标的已从工作区移除，请切换标的",
  reference_only_instrument: "该标的仅提供独立图表分析",
  workspace_capability_unavailable: "工作区尚未就绪",
  refresh_timeout: "等待行情更新超时，请重新加载",
  refresh_failed: "行情快照生成失败",
  candle_stale: "尚未取得最新已收盘行情",
  traditional_calendar_not_integrated: "指数与黄金交易日历尚未接入",
  no_closed_candles: "当前周期暂无已收盘 K 线",
  candle_provisional_only: "当前周期尚无可核验的收盘价",
  external_reads_disabled: "外部行情读取已关闭",
  traditional_instrument_not_onboarded: "该标的尚未接入指数与黄金工作区",
  unknown: "未识别原因",
};

/** HTTP 状态码对应的业务表达（区分「稍后重试」与「换个选择」两类处置）。 */
function httpStatusLabel(status) {
  // 只用字符串比较：view.js 禁止把合同数值做数值化改写（静态守卫）。
  const code = String(status ?? "").trim();
  if (!/^\d{3}$/.test(code)) return "接口返回异常";
  if (code === "409") return "该标的或周期尚不具备生成条件（需换标的或周期）";
  if (code === "404") return "该视图暂无已发布数据";
  if (code === "429") return "请求过于频繁，请稍后重试";
  if (code.startsWith("5")) return `数据服务暂时不可用（${code}），可稍后重试`;
  if (code.startsWith("4")) return `请求未被接受（${code}）`;
  return `接口返回异常（${code}）`;
}

export function failureReasonLabel(code) {
  const raw = code ? String(code) : "";
  if (!raw) return "";
  if (FAILURE_REASON_LABELS[raw]) return FAILURE_REASON_LABELS[raw];
  const httpMatch = /^http_(\d{3})$/.exec(raw);
  if (httpMatch) return httpStatusLabel(httpMatch[1]);
  // 兼容旧口径：无状态码的 "http" 不再笼统称"接口返回异常"。
  if (raw === "http") return "接口返回异常";
  return raw;
}

/**
 * 缺口码到可见说明的映射。后端 ``gaps`` 是**为什么这里没有结论**的稳定 reason code；
 * 不翻译就等于让用户面对一个无法解释的空面板（AGENTS §九.1）。
 *
 * 只登记已确认语义的码；未登记的码原样回显（``failureReasonLabel`` 的同一口径），
 * 绝不猜一条"看起来合理"的中文说明去覆盖真实原因。
 */
const GAP_REASON_LABELS = {
  candle_stale: "行情已过期",
  candle_after_analysis: "部分收盘价在分析后才可核实，已从本版工作区行情和参考价中排除。",
  candle_provisional_only: "现有行情均在收盘前记录，暂无可核验的收盘价。",
  no_closed_candles: FAILURE_REASON_LABELS.no_closed_candles,
  profile_market_not_applicable: "该视图的冻结配置未覆盖此标的所属市场，因此不产出机会判定。",
  series_timeframe_not_supported: "结构尚未确认",
  series_bar_calendar_not_supported: "交易条件尚待确认",
  short_tool_missing: "做空能力尚未核验，当前仅评估多头。",
  no_verifiable_target: "原判断未提供可核验的结构目标位。",
  swing_atr_warming: "已闭合 K 线不足，ATR 尚未播种，摆动链路给不出已确认锚点。",
  structure_insufficient_confirmed_extremes: "已确认摆动高低点不足，结构趋势未能判定。",
  structure_future_bars_ignored: "存在晚于分析时点的 K 线，已剔除不计。",
  quote_volume_not_archived: "归档未持久化成交额（只有一列成交量），依赖成交额的指标保持不可用。",
  archive_window_trimmed: "归档窗口被裁剪：更早的 K 线接收时刻不可核验或存在缺口，未进入装配。",
  publication_cold_start: "该视图尚无已发布快照，正在生成第一版。",
  publication_refreshing: "该视图正在重新发布。",
  refresh_timeout: "等待刷新任务超时，可稍后重试。",
};

/** 缺口码到说明文本的映射（未知码原样回显，不伪造解释）。 */
export function gapReasonLabel(code) {
  const raw = code ? String(code) : "";
  if (!raw) return "";
  return GAP_REASON_LABELS[raw] || raw;
}

/**
 * 从 payload 收集「必须让用户看见」的缺口说明。
 *
 * 数据可用（``availability=ready``）**不等于**结论可用：归档过期、结构未确认、
 * 无做空工具都会让面板只剩「暂无机会」。这些原因必须显式列出，否则空态会被
 * 读成"市场没有机会"（AGENTS §九.1「冷缓存不是市场结论」的同源约束）。
 */
export function collectGapNotices(payload) {
  const data = payload && typeof payload === "object" ? payload : {};
  const notices = [];
  const push = (code, extra) => {
    const raw = code ? String(code) : "";
    if (!raw) return;
    // 同一原因码只保留一条：后端 ``gaps`` 里可能已带 ``candle_stale``（无细节），
    // freshness 分支再补一次带「最后收盘时刻」的同一码，会让页面上同一条过期
    // 提示重复出现两次。按 code 去重，并优先保留带 extra 的那条（信息更多）。
    const existing = notices.find((item) => item.code === raw);
    if (existing) {
      if (extra && !existing.extra) {
        existing.extra = extra;
        existing.key = `${raw}:${extra}`;
      }
      return;
    }
    const key = extra ? `${raw}:${extra}` : raw;
    notices.push({ key, code: raw, label: gapReasonLabel(raw), extra: extra || "" });
  };
  for (const gap of Array.isArray(data.gaps) ? data.gaps : []) {
    if (["quote_volume_not_archived", "archive_window_trimmed"].includes(gap)) continue;
    push(gap);
  }
  // 结构未确认必须给理由（后端 structure_reason），不能只说"暂无机会"。
  if (data.structure_source === "unconfirmed" && data.structure_reason) {
    push(data.structure_reason);
  }
  // 过期说明的另一半证据：最后一根已闭合 K 线时刻（后端 freshness）。
  const freshness = data.freshness && typeof data.freshness === "object" ? data.freshness : null;
  if (freshness && freshness.state === "stale" && freshness.last_bar_close) {
    push("candle_stale", String(freshness.last_bar_close));
  }
  return notices;
}

// ---------------------------------------------------------------------------
// 渲染小工具
// ---------------------------------------------------------------------------

function chip(label, className) {
  return `<span class="chip ${escapeHtml(className)}">${escapeHtml(label)}</span>`;
}

function pendingValue(reason) {
  return `<span class="tws-pending" title="${escapeHtml(reason)}">${PENDING_TEXT}</span>`;
}

function decimalText(value) {
  if (value === null || value === undefined || value === "") return null;
  return String(value);
}

function decimalOrPending(value, reason) {
  const text = decimalText(value);
  if (text === null) return pendingValue(reason);
  const compact = text.replace(/(\.\d{6})\d{3,}$/, "$1…");
  return `<span title="${escapeHtml(text)}">${escapeHtml(compact)}</span>`;
}

/** 合同时间是 UTC ISO 字符串：只做字符串整形，不做时区换算。 */
export function formatUtc(iso) {
  const raw = decimalText(iso);
  if (raw === null) return null;
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.\d+)?(?:Z|\+00:00)$/.exec(raw);
  if (!match) return raw;
  return `${match[1]} ${match[2]} UTC`;
}

function timeCell(iso, missingReason) {
  // 只接受标量时间字符串：若误传入对象（例如整个 freshness 块），formatUtc 会
  // 把 ``String(obj)`` 原样回显成「...ail=last_bar_close...」这类乱码。显式拒绝
  // 非标量，退回占位符而不是把内部结构画到页面上。
  if (typeof iso !== "string" && typeof iso !== "number") return pendingValue(missingReason);
  const text = formatUtc(iso);
  if (text === null) return pendingValue(missingReason);
  return `<time class="tws-mono" datetime="${escapeHtml(String(iso))}">${escapeHtml(text)}</time>`;
}

function availabilityChip(state) {
  const meta = AVAILABILITY_META[state];
  if (!meta) return chip(PENDING_TEXT, "chip-neutral");
  return chip(meta.label, meta.chip);
}

/** 可用态词表的纯文本形态（顶栏上下文用）；未知值如实回落「待评估」。 */
export function availabilityLabel(state) {
  const meta = AVAILABILITY_META[state];
  return meta ? meta.label : PENDING_TEXT;
}

function factRow(label, valueHtml) {
  return `
    <div class="tws-fact-row">
      <dt>${escapeHtml(label)}</dt>
      <dd>${valueHtml}</dd>
    </div>`;
}

function sectionHead(title, summary) {
  return `
    <div class="section-head">
      <h2>${escapeHtml(title)}</h2>
      ${summary ? `<p class="section-summary">${escapeHtml(summary)}</p>` : ""}
    </div>`;
}

function opportunityIdFromVersion(version) {
  const text = decimalText(version);
  if (text === null) return null;
  const match = /^(.*)@v\d+$/.exec(text);
  return match ? match[1] : text;
}

/**
 * 计划数组转索引（U2 计划映射，2026-11-18）。
 *
 * 背景：研究计划 DTO（后端 ``plan_row_to_dict``）带 ``opportunity_id`` +
 * ``snapshot_id``，**不带** ``opportunity_version``；而合同 v1 的示例/旧发布体计划
 * 只有 ``opportunity_version``（形如 ``opp-id@v1``）。此前本模块只读
 * ``plan.opportunity_version``，真实计划一律匹配不上 —— 已保存的计划在页面上
 * 永远是「暂无计划」。
 *
 * 匹配顺序（前者优先）：
 *   1. ``opportunity_id``（真实 DTO 主键，跨快照也认）；
 *   2. ``opportunity_version`` 解析出的机会 id（向后兼容合同 v1 数据）。
 * ``snapshot_id`` 单独记录在 ``plan`` 上，由调用方判断是否与本行快照一致：
 * 同一机会在新快照重发时，旧快照计划**可以继续展示**（它仍是已保存的事实），
 * 但必须标出来「绑定的是另一份快照」，不能冒充当前快照下冻结的条件。
 */
export function buildPlansIndex(plans) {
  const byOpportunity = new Map();
  const byVersion = new Map();
  for (const plan of Array.isArray(plans) ? plans : []) {
    if (!plan || typeof plan !== "object") continue;
    const directId = decimalText(plan.opportunity_id);
    if (directId) {
      if (!byOpportunity.has(directId)) byOpportunity.set(directId, plan);
      continue;
    }
    const derived = opportunityIdFromVersion(decimalText(plan.opportunity_version));
    if (derived && !byVersion.has(derived)) byVersion.set(derived, plan);
  }
  return { byOpportunity, byVersion };
}

/**
 * 为一条机会取计划：返回 ``{plan, matchedBy}``。
 * ``matchedBy`` 取值 ``opportunity_id`` / ``opportunity_version`` / null，
 * 供渲染层区分「按真实身份匹配」与「按旧版本串兜底」。
 */
export function matchPlanForOpportunity(index, opportunity) {
  const opportunityId = opportunity ? decimalText(opportunity.opportunity_id) : null;
  if (!opportunityId) return { plan: null, matchedBy: null };
  const direct = index && index.byOpportunity ? index.byOpportunity.get(opportunityId) : null;
  if (direct) return { plan: direct, matchedBy: "opportunity_id" };
  const legacy = index && index.byVersion ? index.byVersion.get(opportunityId) : null;
  if (legacy) return { plan: legacy, matchedBy: "opportunity_version" };
  return { plan: null, matchedBy: null };
}

/**
 * 把运行期保存的计划叠加到载荷计划列表（同 ``plan_id`` 覆盖，读回版本优先）。
 * 不修改入参：页面把叠加结果只用于渲染，gate 里的已发布载荷保持原样。
 */
export function withOverlayPlans(plans, overlay) {
  const base = Array.isArray(plans) ? [...plans] : [];
  for (const plan of Array.isArray(overlay) ? overlay : []) {
    if (!plan || typeof plan !== "object") continue;
    const planId = decimalText(plan.plan_id);
    const index = base.findIndex((item) => item && decimalText(item.plan_id) === planId && planId);
    if (index >= 0) base[index] = plan;
    else base.unshift(plan);
  }
  return base;
}

// ---------------------------------------------------------------------------
// URL 状态纯函数
// ---------------------------------------------------------------------------

/**
 * 解析 URL 状态。入参形如 { pathname, search }，不读全局 location，
 * 便于纯函数校验。非法 horizon 回落默认并写入 notices，不静默吞掉。
 */
export function parseWorkspaceUrlState({ pathname = "", search = "" } = {}) {
  const market = String(pathname).includes("traditional")
    ? MARKET_TRADITIONAL
    : MARKET_CRYPTO;
  const params = new URLSearchParams(search || "");
  const rawHorizon = (params.get("horizon") || "").trim();
  const notices = [];
  let horizon = DEFAULT_VIEW.horizon;
  if (rawHorizon) {
    if (isSupportedHorizon(market, rawHorizon)) {
      horizon = rawHorizon;
    } else {
      notices.push({
        code: "horizon-unsupported",
        message:
          market === MARKET_TRADITIONAL && rawHorizon === HORIZON_H4
            ? "本市场只提供周线与日线视图，已回落到周线。"
            : `不支持的级别“${rawHorizon}”，已回落到周线。`,
      });
    }
  }
  const instrument = (params.get("instrument") || "").trim() || null;
  const retired = market === MARKET_CRYPTO && isRetiredCryptoInstrument(instrument);
  if (retired) {
    notices.push({ code: "instrument-retired", message: "该标的已移除，已切换至默认标的。" });
  }
  return {
    market,
    horizon,
    horizonRequested: rawHorizon || null,
    instrument: retired ? null : instrument,
    product: retired ? null : (params.get("product") || "").trim() || null,
    notices,
  };
}

/** 序列化为查询串。参数顺序固定 horizon、instrument、product，便于回放比对。 */
export function serializeWorkspaceUrlState({ horizon = "", instrument = "", product = "" } = {}) {
  const params = new URLSearchParams();
  if (horizon) params.set("horizon", horizon);
  if (instrument) params.set("instrument", instrument);
  if (product) params.set("product", product);
  const query = params.toString();
  return query ? `?${query}` : "";
}

// ---------------------------------------------------------------------------
// 选择解析：URL 状态 + 合同 payload
// ---------------------------------------------------------------------------

function normalizePayload(payload) {
  const data = payload && typeof payload === "object" ? payload : {};
  return {
    // All projections, including asynchronous reference patches and the
    // expanded price chart, must share the same display boundary.
    references: Object.fromEntries(Object.entries(data.references || {}).map(([kind, ref]) => {
      const tf = kind === "dailySma" ? "1d" : TIMEFRAME[data.horizon];
      if (ref?.state !== "ready") return [kind, { ...ref, bundle: null }];
      const bundle = ref.bundle;
      if (!chartWindowReady(bundle, tf) || (bundle.decision_state ?? "ready") !== "ready") {
        return [kind, { ...ref, state: "missing", bundle: null }];
      }
      return [kind, ref];
    })),
    priceReference: data.price_reference || null,
    context: data.context || null,
    contextFailed: Boolean(data.context_error),
    contractVersion: data.contract_version || null,
    instruments: Array.isArray(data.instruments) ? data.instruments : [],
    series: Array.isArray(data.series) ? data.series : [],
    observations: Array.isArray(data.observations) ? data.observations : [],
    featureSets: Array.isArray(data.feature_sets) ? data.feature_sets : [],
    opportunities: Array.isArray(data.opportunities) ? data.opportunities : [],
    plans: Array.isArray(data.plans) ? data.plans : [],
    budgetPolicies: Array.isArray(data.budget_policies) ? data.budget_policies : [],
    publishedViews: Array.isArray(data.published_views) ? data.published_views : [],
    // 载荷级发布身份：计划保存要绑定它，不能从别的标的的快照视图里借一个。
    snapshotId: data.snapshot_id ? String(data.snapshot_id) : null,
    // 载荷级发布时刻（后端 GET 出口回显的 served.published_at，取自发布头）。
    // 与 published_view.as_of 是**两件事**：as_of 是 PIT 分析边界，
    // published_at 是这份快照真正发布的时刻，不能互相顶替。
    publishedAt: data.published_at ? String(data.published_at) : null,
    // 载荷回显的作用域（GET 出口写入）。后端按
    // ``{instrument_id}|{horizon}|{profile_id}`` 的 view_key 发布，因此这两个
    // 回显字段就是「这份载荷的发布身份属于谁」的直接证据。
    instrumentId: data.instrument_id ? String(data.instrument_id) : null,
    horizon: data.horizon ? String(data.horizon) : null,
    // 结论可用性证据（只读透传，不参与计算）：为什么没有机会 / 行情覆盖到哪一天。
    gaps: Array.isArray(data.gaps) ? data.gaps : [],
    structureSource: data.structure_source || null,
    structureReason: data.structure_reason || null,
    freshness: data.freshness && typeof data.freshness === "object" ? data.freshness : null,
  };
}

function instrumentMatchesMarket(instrument, market) {
  const contractMarket = instrument && instrument.market;
  if (market === MARKET_TRADITIONAL) {
    return TRADITIONAL_CONTRACT_MARKETS.includes(contractMarket);
  }
  return contractMarket === MARKET_CRYPTO && !isRetiredCryptoInstrument(instrument.instrument_id);
}

function opportunityMatchesMarket(opportunity, market) {
  const contractMarket = opportunity && opportunity.market;
  if (market === MARKET_TRADITIONAL) {
    return TRADITIONAL_CONTRACT_MARKETS.includes(contractMarket);
  }
  return contractMarket === MARKET_CRYPTO;
}

/**
 * 把 URL 状态解析成可渲染的选择对象。
 * 身份事实（instrument.product）优先于 URL 猜测（G-D01）：产品不一致时
 * 按登记身份显示并记录 product-mismatch 说明。
 */
export function resolveWorkspaceSelection(payload, urlState) {
  const data = normalizePayload(payload);
  const market = normalizeMarket(urlState && urlState.market);
  const horizon = urlState && urlState.horizon ? urlState.horizon : DEFAULT_VIEW.horizon;
  const notices = [...((urlState && urlState.notices) || [])];
  const pageInstruments = data.instruments.filter((item) => instrumentMatchesMarket(item, market));

  let instrument = null;
  const requestedInstrument = urlState && urlState.instrument;
  const requestedProduct = urlState && urlState.product;
  if (requestedInstrument) {
    instrument =
      pageInstruments.find((item) => item.instrument_id === requestedInstrument) || null;
    if (!instrument) {
      notices.push({
        code: "instrument-unknown",
        message: `未找到标的“${requestedInstrument}”，已使用默认标的。`,
      });
    }
  }
  if (!instrument && requestedProduct) {
    instrument = pageInstruments.find((item) => item.product === requestedProduct) || null;
    if (!instrument) {
      notices.push({
        code: "product-unknown",
        message: `未找到产品“${requestedProduct}”对应的标的，已使用默认标的。`,
      });
    }
  }
  if (!instrument && pageInstruments.length) {
    instrument = pageInstruments[0];
  }

  let product = requestedProduct || null;
  if (instrument) {
    if (product && product !== instrument.product) {
      notices.push({
        code: "product-mismatch",
        message: `URL 产品“${product}”与登记身份不一致，已按登记产品“${instrument.product}”显示。`,
      });
    }
    product = instrument.product;
  }
  if (!instrument && !pageInstruments.length && market === MARKET_TRADITIONAL) {
    notices.push({
      code: "market-uncovered",
      message: "指数与黄金标的尚未接入真实数据，覆盖后自动显示。",
    });
  }

  const series = data.series.filter((item) => instrument && item.instrument_id === instrument.instrument_id);
  const seriesIds = new Set(series.map((item) => item.series_id));
  const assetPrefix = instrument ? `${String(instrument.asset).toLowerCase()}:` : null;
  const observations = data.observations.filter((item) => {
    if (!instrument) return false;
    const scope = String(item.scope || "");
    return seriesIds.has(scope) || (assetPrefix ? scope.toLowerCase().startsWith(assetPrefix) : false);
  });

  // 计划映射（U2）：真实 DTO 按 opportunity_id 匹配，合同 v1 旧数据按
  // opportunity_version 兜底（见 buildPlansIndex 注释）。
  const plansIndex = buildPlansIndex(data.plans);

  const opportunityRows = data.opportunities
    .filter((item) => opportunityMatchesMarket(item, market))
    .map((opportunity) => {
      const { plan, matchedBy } = matchPlanForOpportunity(plansIndex, opportunity);
      return {
        opportunity,
        plan,
        planMatchedBy: matchedBy,
        instrumentId: plan
          ? plan.instrument_id || plan.execution_instrument_id || null
          : null,
      };
    });

  const horizonRows = opportunityRows.filter((row) => row.opportunity.primary_horizon === horizon);
  // An opportunity id is opaque. Only offer a switch inside the publication
  // that proves the current instrument and horizon, never across a legacy list.
  const scoped = instrument && data.instrumentId === instrument.instrument_id && data.horizon === horizon;
  const candidates = horizonRows.filter(row =>
    !row.opportunity.instrument_id || row.opportunity.instrument_id === instrument?.instrument_id);
  const scopedRows = scoped ? candidates.filter(row => !row.instrumentId || row.instrumentId === data.instrumentId) : [];
  const counts = new Map();
  for (const { opportunity: { opportunity_id: id } } of scopedRows) {
    if (id) counts.set(id, (counts.get(id) || 0) + 1);
  }
  const choices = scopedRows.filter(row => counts.get(row.opportunity.opportunity_id) === 1);
  for (const row of choices) {
    row.choiceKey = JSON.stringify([market, data.instrumentId, horizon,
      row.opportunity.opportunity_id, row.opportunity.episode_id]);
  }
  let activeRow = choices.find(row => row.choiceKey === urlState?.choiceKey) || null;
  if (!activeRow && instrument) {
    activeRow = candidates.find((row) => row.instrumentId === instrument.instrument_id) || null;
  }
  if (!activeRow) {
    activeRow = candidates.find((row) => !row.instrumentId) || null;
  }

  const { featureSet, featureSetNote } = pickFeatureSet(data.featureSets, {
    market,
    horizon,
    // 归属锚点：合同 v1 的 FeatureSet 不带 instrument_id，只能借「当前行」的
    // 已发布机会确定它属于谁。没有当前行就没有归属证据，不展示数值。
    attributable: Boolean(activeRow),
  });

  // 发布视图只能由「当前行」链到：没有当前行就没有属于它的快照身份。
  // 过去在 payload 只有一个 published_view 时无条件采用它，结果切到另一个
  // 标的仍显示上一标的的 snapshot_id —— 快照身份与所选标的不匹配（G-U02）。
  let publishedView = null;
  if (activeRow) {
    const wanted = activeRow.plan
      ? decimalText(activeRow.plan.opportunity_version)
      : null;
    publishedView =
      data.publishedViews.find((item) => wanted && item.opportunity_version === wanted) || null;
    if (!publishedView) {
      publishedView =
        data.publishedViews.find(
          (item) =>
            opportunityIdFromVersion(item.opportunity_version) ===
            (activeRow.opportunity.opportunity_id || null),
        ) || null;
    }
    // 真实发布体的 ``opportunity_version`` 是「投影口径@内容哈希」，与机会 id
    // 无关（见 projection.build_published_view），上面两条规则在真实数据上恒不命中。
    // 第三条按**快照 id 一致性**认领：只有载荷顶层回显的 snapshot_id 与视图
    // 自己的 snapshot_id 完全相同才采用——这仍是「当前行」链到的同一份发布，
    // 不会把别的标的快照套过来（无回显时保持 null）。
    if (!publishedView && data.snapshotId) {
      publishedView =
        data.publishedViews.find(
          (item) => decimalText(item.snapshot_id) === data.snapshotId,
        ) || null;
    }
  }
  // 第四条：**载荷作用域自证**。上面三条都以「当前行」为锚点，但没有已发布
  // 机会时 activeRow 恒为 null —— 而发布体本身是**按视图**发布的：后端用
  // ``view_key = {instrument_id}|{horizon}|{profile_id}`` 取头，再把同一份
  // published_view 随载荷返回，并在 GET 出口回显 ``instrument_id`` / ``horizon``。
  // 于是「载荷自证作用域 + snapshot_id 与视图一一对应」就是完整的归属证据：
  // 只要回显的 instrument/horizon 与本次解析出的选择完全一致，这份快照就是
  // 当前标的与级别的发布，不是从别处借来的。
  //
  // 2026-11-18（E1 实测）：此前缺这一条，明明 GET 已返回 snapshot_id 与
  // published_views[0]，页面仍写「未发布」「当前标的与级别没有已发布快照」，
  // 顶栏状态也是「未发布」——发布身份在 DOM 上丢失，与 API 对照不一致。
  if (
    !publishedView &&
    data.snapshotId &&
    instrument &&
    data.instrumentId === instrument.instrument_id &&
    (!data.horizon || data.horizon === horizon)
  ) {
    publishedView =
      data.publishedViews.find((item) => decimalText(item.snapshot_id) === data.snapshotId) ||
      null;
  }
  // 发布时刻属于**载荷**（GET 出口回显发布头），不属于 published_view 的形状
  // （合同 v1 的 PublishedView 没有 published_at 字段，只有 as_of）。这里只在
  // 快照 id 一致时把它挂到视图上供展示，绝不跨快照借用：改形状会破坏合同。
  if (publishedView && data.publishedAt) {
    if (decimalText(publishedView.snapshot_id) === data.snapshotId) {
      publishedView = { ...publishedView, published_at: data.publishedAt };
    }
  }
  const budgetPolicy = data.budgetPolicies.length ? data.budgetPolicies[0] : null;

  return {
    market,
    horizon,
    product,
    instrument,
    series,
    priceReference: data.instrumentId === instrument?.instrument_id && data.horizon === horizon ? data.priceReference : null,
    context: data.context?.instrument_id === instrument?.instrument_id && data.context?.horizon === horizon ? data.context : null,
    contextFailed: data.contextFailed,
    references: data.instrumentId === instrument?.instrument_id && data.horizon === horizon ? data.references : {},
    observations,
    opportunityRows,
    choices: choices.includes(activeRow) ? choices : [],
    activeRow,
    plan: activeRow ? activeRow.plan : null,
    featureSet,
    featureSetNote,
    publishedView,
    budgetPolicy,
    // 载荷自己的发布身份（计划保存/预算作用域都要核验它，不能拿 UUID 猜）。
    snapshotId: data.snapshotId,
    // 载荷级发布时刻（发布头回显）。``publishedView.as_of`` 是 PIT 分析边界，
    // 不能当发布时间用；两者都渲染，各自标注真实口径。
    publishedAt: data.publishedAt,
    hasInstruments: pageInstruments.length > 0,
    notices,
    // 结论可用性（只读）：缺口码、结构未确认理由、归档覆盖新鲜度。
    gaps: data.gaps,
    structureSource: data.structureSource,
    structureReason: data.structureReason,
    freshness: data.freshness,
    gapNotices: collectGapNotices(payload),
    // J1 信号记录与复盘运行期状态（index.js 注入；纯渲染输入，不参与选择解析）。
    judgmentUi: {
      stage: "idle",
      payload: null,
      error: null,
      notice: "",
    },
  };
}

/**
 * 取与当前选择匹配的特征集。
 *
 * 合同 v1 的 FeatureSet 没有 instrument_id 字段（冻结，不在此升版）：它只带
 * `profile_version`（市场前缀 + 级别 + 版本号）。因此匹配规则是：
 *   1. 必须与当前市场、级别同名；
 *   2. 必须有归属证据（当前行已发布机会，`attributable`）——同一 payload 可能
 *      含多个标的，没有归属锚点时无法证明这份特征属于谁。
 * 任一条件不满足就不展示数值（宁缺不串），只说明缺什么（G-U02 不串标的）。
 */
function pickFeatureSet(featureSets, { market, horizon, attributable = false }) {
  const sets = Array.isArray(featureSets) ? featureSets.filter(Boolean) : [];
  if (!sets.length) return { featureSet: null, featureSetNote: "" };
  const prefix = `${market === MARKET_TRADITIONAL ? "traditional" : "crypto"}-`;
  const matches = sets.filter((item) => {
    const version = String(item.profile_version || "");
    if (!version.startsWith(prefix)) return false;
    // profile_version 形如「市场-级别-版本号」；级别同名才认。
    return version.slice(prefix.length).startsWith(`${horizon}-`);
  });
  if (!matches.length) {
    return { featureSet: null, featureSetNote: "该标的与级别尚无特征集发布。" };
  }
  if (!attributable) {
    return {
      featureSet: null,
      featureSetNote: "特征集未带标的身份，当前级别又没有已发布机会可作归属依据，因此不展示数值。",
    };
  }
  return { featureSet: matches[0], featureSetNote: "" };
}

export function selectionFromUrlState(urlState) {
  const market = normalizeMarket(urlState && urlState.market);
  return {
    market,
    horizon: urlState && urlState.horizon ? urlState.horizon : DEFAULT_VIEW.horizon,
    product: (urlState && urlState.product) || null,
    instrument: null,
    series: [],
    observations: [],
    opportunityRows: [],
    activeRow: null,
    plan: null,
    featureSet: null,
    featureSetNote: "",
    publishedView: null,
    budgetPolicy: null,
    snapshotId: null,
    hasInstruments: false,
    notices: [...((urlState && urlState.notices) || [])],
    gaps: [],
    structureSource: null,
    structureReason: null,
    freshness: null,
    gapNotices: [],
    judgmentUi: {
      stage: "idle",
      payload: null,
      error: null,
      notice: "",
    },
  };
}

// ---------------------------------------------------------------------------
// 区域渲染
// ---------------------------------------------------------------------------

export function renderNotices(notices) {
  const items = (notices || []).filter(Boolean);
  if (!items.length) return "";
  return `
    <div class="tws-notices" role="status">
      ${items
        .map((notice) => `<p class="tws-notice">${escapeHtml(notice.message || "")}</p>`)
        .join("")}
    </div>`;
}

/**
 * 缺口说明条（``gaps`` / ``structure_reason`` / ``freshness``）。
 *
 * 与 ``renderNotices``（选择解析期的一次性提示，如「未找到标的已用默认」）分开：
 * 这里讲的是**这一份载荷为什么给不出结论**，属于每条载荷自己的证据，不是选择过程
 * 的副作用。有缺口才渲染，无缺口零输出（不占版面）。
 */
export function renderGapNotices(gapNotices, activeRow = null) {
  // Product restrictions already control plan eligibility; do not repeat
  // implementation contracts or short-tool disclaimers above the chart.
  // Snapshot gaps include every setup. The conditions panel already explains
  // the selected setup's target, including why it may be missing.
  const items = (gapNotices || []).filter((item) => item && item.label &&
    !(activeRow?.opportunity && item.code === "no_verifiable_target") &&
    !["archive_window_trimmed", "quote_volume_not_archived", "structure_future_bars_ignored",
      "candle_after_analysis", "publication_refreshing", "publication_cold_start"].includes(item.code) &&
    !["short_tool_missing", "series_timeframe_not_supported", "series_bar_calendar_not_supported"].includes(item.code));
  if (!items.length) return "";
  return `
    <div class="tws-gap-status" role="status" aria-label="数据状态">
      ${items
        .map(
          (item) =>
            `<span data-ws-gap="${escapeHtml(item.code || "")}" title="${escapeHtml(item.extra ? `最后收盘 ${formatUtc(item.extra) || item.extra}` : "")}">${escapeHtml(item.label)}</span>`,
        )
        .join("")}
    </div>`;
}

/**
 * 级别切换器。`pendingHorizon` 是用户刚点、数据尚未到达的级别：
 * 它不能抢走 `is-active`（那会让页面声称展示了新级别），改用 `is-pending`
 * + aria-busy 标记「已收到，正在取数」，避免点击像没反应。
 */
export function renderHorizonSwitcher(selection, pendingHorizon = null) {
  const market = normalizeMarket(selection && selection.market);
  const active = selection && selection.horizon ? selection.horizon : DEFAULT_VIEW.horizon;
  const pending = pendingHorizon && pendingHorizon !== active ? pendingHorizon : null;
  const buttons = viewsForMarket(market)
    .map((view) => {
      const isActive = view.horizon === active;
      const isPending = view.horizon === pending;
      return `
        <button
          type="button"
          class="tws-horizon-btn${isActive ? " is-active" : ""}${isPending ? " is-pending" : ""}"
          data-ws-horizon="${escapeHtml(view.horizon)}"
          ${isPending ? 'data-ws-pending="true" aria-busy="true"' : ""}
          aria-pressed="${String(isActive)}">
          ${escapeHtml(view.label)}
        </button>`;
    })
    .join("");
  return `
    <div class="tws-horizon-switch" role="group" aria-label="交易级别">
      ${buttons}
    </div>`;
}

function renderOpportunityChoices(selection) {
  const choices = selection.choices || [];
  if (choices.length < 2) return "";
  return `<div class="tws-horizon-switch tws-opportunity-switch" role="group" aria-label="选择交易机会">
    ${choices.map(({ opportunity }, index) => {
      const selected = selection.activeRow?.opportunity.opportunity_id === opportunity.opportunity_id;
      const setup = SETUP_LABELS[opportunity.setup] || `机会 ${index + 1}`;
      const state = isTerminalOpportunity(opportunity)
        ? "已结束" : OPPORTUNITY_STATE_META[opportunity.state]?.label;
      const label = [setup, DIRECTION_META[opportunity.direction]?.label, state].filter(Boolean).join(" · ");
      return `<button type="button" class="tws-horizon-btn${selected ? " is-active" : ""}"
        data-ws-opportunity="${escapeHtml(opportunity.opportunity_id)}"
        aria-pressed="${selected}">${escapeHtml(label)}</button>`;
    }).join("")}
  </div>`;
}

export function renderLeftList(payload, selection, pendingInstrument = null, instrumentOptions = null) {
  const data = normalizePayload(payload);
  const selectedId = selection.instrument?.instrument_id || pendingInstrument;
  const published = data.instruments.filter((item) => instrumentMatchesMarket(item, selection.market));
  // The catalog supplies navigation only. Prices and judgments stay bound to their publication.
  let ids = instrumentOptions;
  if (Array.isArray(ids) && selection.market === MARKET_CRYPTO) {
    // Older servers only advertise the default. Keep other active Crypto instruments
    // from this publication selectable without restoring archived symbols.
    const active = new Set(appState.instruments.map((item) => item.id));
    const extra = published.map((item) => item.instrument_id).filter((id) => active.has(id));
    ids = [...new Set([...ids, ...extra])].filter((id) => !isRetiredCryptoInstrument(id));
  }
  const choices = Array.isArray(ids)
    ? ids.map((id) => published.find((item) => item.instrument_id === id)
      || { instrument_id: id, asset: id.replace(/-usdt-perp$/i, "").toUpperCase() })
    : published;
  const instrumentButtons = choices
    .map((item) => {
      const isActive = item.instrument_id === selectedId;
      // 刚点选、数据尚未到达的标的：标 is-pending 但不标 is-active，
      // 面板内容仍属于旧标的，两者状态必须能被分清（G-U02）。
      const isPending = !isActive && pendingInstrument === item.instrument_id;
      return `
        <button
          type="button"
          class="tws-list-item tws-instrument-item${isActive ? " is-active" : ""}${isPending ? " is-pending" : ""}"
          data-ws-instrument="${escapeHtml(item.instrument_id)}"
          data-ws-product="${escapeHtml(item.product || "")}"
          ${isPending ? 'data-ws-pending="true" aria-busy="true"' : ""}
          ${isActive ? 'aria-current="true"' : ""}>
          <span class="tws-list-item__title">${escapeHtml(item.asset || item.instrument_id)}</span>
          <span class="tws-list-item__meta">${escapeHtml(
            [item.venue, item.product].filter(Boolean).join(" · "),
          )}</span>
        </button>`;
    })
    .join("");

  return `<span class="tws-instrument-label">标的</span>
    <div class="tws-instrument-options">${instrumentButtons || '<span class="tws-caption">尚未接入可选标的。</span>'}</div>`;
}

function priceSourceName(selection) {
  if (selection.chartWindowSource === "structure_bundle") return "结构页行情";
  if (selection.chartWindowSource === "analysis_bundle") return "技术指标页行情";
  return "工作区收盘序列";
}

// Use the selected publication, including any higher-timeframe substitution.
// The zoom level, thumbnail crop and 20-bar range are not history counts.
function coverageLabel(window, count) {
  if (!count) return "";
  const first = window.priceCandles?.[0];
  const timeframe = first?.timeframe || window.series?.[0]?.bar_interval || TIMEFRAME[window.horizon];
  const period = { "4h": "4 小时线", "1d": "日线", "1w": "周线", "30d": "月线", "1M": "月线" }[timeframe];
  const venue = String(first?.source || window.instrument?.venue || "").split(":")[0].toLowerCase();
  const exchange = { okx: "OKX", gateio: "Gate.io", binance: "Binance" }[venue];
  return [exchange, priceSourceName(window), `${count} 根${period || "K 线"}`].filter(Boolean).join(" · ");
}

export function renderChartPanel(payload, selection) {
  const chartSelection = referenceChartSelection(selection);
  const paired = chartSelection.chartWindowOrigin === "structure_published";
  const reading = paired ? structureReading(selection.references.structure) : { levels: [] };
  const levelRows = reading.levels.map(({ label, price }) => {
    if (price == null || price === "") return factRow(label, pendingValue("待确认"));
    const display = formatLevelPrice(price);
    return factRow(label, `<span title="${escapeHtml(price)}">${escapeHtml(display)}</span>`);
  });
  const levels = levelRows.length ? `<dl class="tws-facts">${levelRows.join("")}</dl>` : "";
  // 标题兑现：没有已确认形态时不要继续承诺"关键位"。此时图上仍画出区间与骨架
  // 几何，但系统没有给出可执行的关键价位——如实说明这一点，比留一个空区块让读者
  // 以为"关键位应该在下面"要好（ACCEPTANCE §1：空态必须说明原因）。
  const titleSuffix = !paired ? "主图 · 价格走势" : reading.levels.length ? "主图 · 结构与关键位" : "主图 · 收盘与结构几何";
  const coverage = coverageLabel(chartSelection, chartSelection.observations?.length);
  const sourceNote = coverage
    ? `<p class="tws-caption" data-ws-price-source="${chartSelection.chartWindowSource}">${escapeHtml(coverage)}${paired ? "" : "，暂无配套结构，未叠加形态或交易价位。"}</p>`
    : "";
  const noPrimaryNote = !paired || reading.primary || reading.view?.search || reading.reversals?.length
    ? ""
    : `<p class="tws-caption" data-ws-no-primary-structure>暂无已确认形态，图上仅显示已发布的摆动骨架与区间几何；确认后会在此列出关键位。</p>`;
  // 主图画的是**结构发布配对**的 K 线窗口，工作区机会用的是独立刷新的行情窗口；
  // 两者可以不一致。不解释的话，读者会看到 caption 的时刻比页头早而以为数据错乱。
  //
  // 2026-11-21（Codex 复核 T02）：归属与时间比较必须是**窗口级**的，且三种关系
  // 都要能说清，不能一律写"滞后"：
  //   - 两窗口相同：不渲染提示（避免每页挂一句无意义说明）；
  //   - 同一 UTC 日但差 4 小时（如 4h 周期）：按小时/根数说，不能四舍五入成"同日"
  //     就说没有差异，也不能说成"滞后 0 天"；
  //   - 主图**领先**工作区（结构发布比机会快）：方向必须反过来写，否则把领先
  //     说成滞后就是错误事实。
  const window = reading.view?.expanded ? null : windowDelta(chartSelection, payload);
  const windowNote = window
    ? `<p class="tws-caption" data-ws-window-delta data-ws-window-relation="${escapeHtml(window.relation)}">${escapeHtml(window.text)}</p>`
    : "";
  return `${sectionHead(titleSuffix, "")}
    ${sourceNote}
    ${renderPriceChart(chartSelection)}
    ${windowNote}
    ${reading.primary ? `<div class="tws-structure-reading"><h3>${escapeHtml(reading.primary.display_name || "当前形态")}</h3><p>${escapeHtml(reading.primary.explanation?.summary || "")}</p>${levels}</div>` : reading.reversals?.length ? levels : noPrimaryNote}
    ${reading.view?.history ? `<p class="tws-caption" data-retired-pattern>${escapeHtml(reading.view.history)}</p>` : ""}`;
}

/** 结构发布窗口的最后一个已闭合时刻（UTC ISO）；无数据返回空串。 */
export function structureWindowEnd(chartSelection) {
  const observations = chartSelection?.observations;
  if (!Array.isArray(observations) || observations.length === 0) return "";
  return String(observations.at(-1)?.event_time || "");
}

/**
 * 主图窗口 vs 工作区窗口的关系（纯函数，Node 可直接校验）。
 *
 * 返回 ``null`` 表示无需说明（两窗口相同或任一侧时刻不可解析）；
 * 否则返回 ``{relation, text}``，``relation`` ∈ ``structure_behind`` /
 * ``structure_ahead``，供门禁断言而不必解析中文。
 *
 * 时间差按**实际毫秒差**计算，不假设一根就是一天：日线 4 小时差与 4h 周期
 * 4 小时差是不同的事实，前者是"同一天内"，后者是"差一根"。
 */
export function windowDelta(chartSelection, payload) {
  const structureIso = structureWindowEnd(chartSelection);
  const workspaceIso = String((payload?.freshness && payload.freshness.last_bar_open) || "");
  if (!structureIso || !workspaceIso) return null;
  const structureMs = Date.parse(structureIso);
  const workspaceMs = Date.parse(workspaceIso);
  if (!Number.isFinite(structureMs) || !Number.isFinite(workspaceMs)) return null;
  if (structureMs === workspaceMs) return null;
  const structureLabel = utcStampLabel(structureMs);
  const workspaceLabel = utcStampLabel(workspaceMs);
  const later = structureMs > workspaceMs;
  const gap = Math.abs(structureMs - workspaceMs);
  const origin = chartSelection?.chartWindowOrigin || "structure_published";
  const windowName = origin === "fallback" ? priceSourceName(chartSelection) : "结构发布配对的 K 线";
  const aheadText = `主图使用${windowName}（至 ${structureLabel}），比工作区行情窗口（至 ${workspaceLabel}）更新 ${durationLabel(gap)}；图上证据可能已包含机会尚未采用的收盘。`;
  const behindText = `主图使用${windowName}（至 ${structureLabel}）；工作区行情窗口已到 ${workspaceLabel}，主图窗口落后 ${durationLabel(gap)}。`;
  return {
    relation: later ? "structure_ahead" : "structure_behind",
    origin,
    text: later ? aheadText : behindText,
  };
}

/** epoch ms 转 ``YYYY-MM-DD HH:MM UTC``（保留小时，4h 周期不能只显示日期）。 */
function utcStampLabel(ms) {
  const iso = new Date(ms).toISOString();
  return `${iso.slice(0, 10)} ${iso.slice(11, 16)} UTC`;
}

/** 毫秒差换算人读时长；整日写"N 天"，否则写"N 小时"（不少于 1）。 */
function durationLabel(ms) {
  const hours = Math.round(ms / 3_600_000);
  if (hours >= 24 && hours % 24 === 0) return `${hours / 24} 天`;
  if (hours >= 24) return `${Math.floor(hours / 24)} 天 ${hours % 24} 小时`;
  return `${Math.max(1, hours)} 小时`;
}

// ---------------------------------------------------------------------------
// U2 研究计划闭环：已保存计划 + 计划表单
//
// 后端合同（app/api/v1/endpoints/trading_workspace.py）：
//   POST /plans/budget           声明作用域研究预算（预留前置，否则 409 未声明）
//   POST /plans                  保存（几何冻结 + 幂等 + 预算口径校验）
//   GET  /plans/{plan_id}        读回（冻结条件原样返回）
//   POST /plans/{id}/reserve     预留（返回 budget_after）
//   POST /plans/{id}/release     释放（精确退还，返回 budget_after）
// 所有金额/价格都是 Decimal 字符串；本文件不做数值化改写（交给 plan_controls）。
// ---------------------------------------------------------------------------

/** 计划身份的展示行：`plan_id`/快照/口径等"这条记录属于谁"的硬事实。 */
function renderPlanIdentityRows(plan, selection) {
  const rows = [];
  const planId = plan.plan_id ? String(plan.plan_id) : "";
  if (planId) {
    rows.push(
      factRow("计划编号", `<span class="tws-mono" data-ws-plan-id>${escapeHtml(planId)}</span>`),
    );
  }
  const snapshotId = plan.snapshot_id ? String(plan.snapshot_id) : "";
  const currentSnapshot = planSnapshotId(selection);
  if (snapshotId) {
    rows.push(
      factRow(
        "绑定快照",
        `<span class="tws-mono">${escapeHtml(snapshotId)}</span>${
          currentSnapshot && currentSnapshot !== snapshotId
            ? '<span class="tws-caption">（与当前已发布快照不同：这是旧快照下冻结的条件）</span>'
            : ""
        }`,
      ),
    );
  }
  const opportunityId = plan.opportunity_id ? String(plan.opportunity_id) : "";
  if (opportunityId) {
    rows.push(factRow("所属机会", `<span class="tws-mono">${escapeHtml(opportunityId)}</span>`));
  }
  rows.push(factRow("计划状态", escapeHtml(planStatusLabel(plan.status))));
  return rows;
}

/**
 * 几何来源标注：这一项是**发布事实**还是**用户假设**。
 *
 * 2026-11-22 审计：原来只有「几何冻结」一行，读起来像"这条计划的条件都已由系统
 * 确认"。实际它只说明值已落库可原样读回——客户端自己算的目标同样满足。于是页面
 * 会同时出现"已保存计划的目标 80444…"与"没有可确认的结构目标位，不能建立"。
 *
 * 现在逐项标注来源；``geometry_basis`` 缺失（老行）时按 unknown 处理，不补
 * published。
 */
const GEOMETRY_BASIS_LABEL = {
  published: "发布事实",
  user_assumption: "用户假设",
  unknown: "来源未知",
};

function geometryBasisOf(plan, field) {
  const basis = plan && plan.geometry_basis && typeof plan.geometry_basis === "object"
    ? plan.geometry_basis
    : null;
  const raw = basis ? String(basis[field] || "") : "";
  return GEOMETRY_BASIS_LABEL[raw] ? raw : "unknown";
}

/** 一项几何值的来源尾巴；``published`` 不加标注（那是默认期待的状态）。 */
function geometryBasisNote(plan, field) {
  const basis = geometryBasisOf(plan, field);
  if (basis === "published") return "";
  const tone = basis === "user_assumption" ? " is-assumption" : " is-unknown";
  return `<span class="tws-caption${tone}" data-ws-plan-basis="${escapeHtml(field)}" data-ws-plan-basis-kind="${escapeHtml(basis)}">（${escapeHtml(GEOMETRY_BASIS_LABEL[basis])}，非发布事实）</span>`;
}

/** 整条计划的来源结论：全部发布 / 含用户假设 / 未知。 */
function geometrySourceSummary(plan) {
  const fields = ["entry_zone_low", "entry_zone_high", "protective_stop", "targets"];
  const kinds = fields.map((field) => geometryBasisOf(plan, field));
  if (kinds.includes("unknown")) return { kind: "unknown", label: "来源未登记（升级前保存的计划）" };
  if (kinds.includes("user_assumption")) {
    return { kind: "user_assumption", label: "含用户假设：标注项不是发布体里的价位" };
  }
  return { kind: "published", label: "全部来自已发布判断" };
}

/** 冻结条件行（入场区/止损/目标/金额/费用）：缺字段显示待评估，绝不补零。 */
function renderFrozenGeometryRows(plan) {
  const targets = Array.isArray(plan.targets) ? plan.targets : [];
  const targetsHtml = targets.length
    ? targets.map((value) => `<span class="tws-mono">${escapeHtml(String(value))}</span>`).join("、")
    : pendingValue("计划未提供目标价位");
  const costs = plan.costs && typeof plan.costs === "object" ? plan.costs : {};
  const costEntries = Object.entries(costs);
  const costsHtml = costEntries.length
    ? `<ul class="tws-inline-list">${costEntries
        .map(([key, value]) => {
          const label = (PLAN_COST_FIELDS.find((item) => item.key === key) || {}).label || key;
          return `<li>${escapeHtml(label)} <span class="tws-mono">${escapeHtml(String(value))}</span></li>`;
        })
        .join("")}</ul>`
    : '<span class="tws-caption">未设置费用口径（按零成本研究口径）</span>';
  // 合同 v1 的计划带 `deadline` / `risk_policy_id`；U2 存档计划不带。
  // 缺就不出这一行（不为空字段铺"待评估"占位：右栏高度有限，占位行会把
  // 关键条件挤出视口；字段缺失由"几何冻结"行与性质说明一并承担）。
  const policyRows = [
    plan.deadline ? factRow("期限", timeCell(plan.deadline, "未提供期限")) : "",
    plan.risk_policy_id
      ? factRow(
          "风险策略",
          `<span class="tws-mono">${escapeHtml(String(plan.risk_policy_id))}</span>`,
        )
      : "",
  ]
    .filter(Boolean)
    .join("");
  const source = geometrySourceSummary(plan);
  return `
    ${factRow("入场区间", `${decimalOrPending(plan.entry_zone_low, "缺入场区间下沿")} 至 ${decimalOrPending(plan.entry_zone_high, "缺入场区间上沿")}${geometryBasisNote(plan, "entry_zone_low")}`)}
    ${factRow("保护止损", `${decimalOrPending(plan.protective_stop, "缺保护止损")}${geometryBasisNote(plan, "protective_stop")}`)}
    ${factRow("目标", `${targetsHtml}${geometryBasisNote(plan, "targets")}`)}
    ${factRow("计划金额", decimalOrPending(plan.amount, "缺计划金额"))}
    ${factRow("费用口径", costsHtml)}
    ${policyRows}
    ${factRow("几何冻结", plan.geometry_frozen ? "已冻结（保存时落库，读回逐字段一致）" : "未冻结（该记录缺少完整几何，不能当作条件复核）")}
    ${factRow(
      "几何来源",
      `<span data-ws-plan-geometry-source="${escapeHtml(source.kind)}">${escapeHtml(source.label)}</span>`,
    )}`;
}

/**
 * 已保存计划：**先说明它是什么**，再列条件。
 *
 * `research_only` / `execution_authority` 是后端固定字段（不是可选展示项）：
 * 少写一句就会被读成"系统让我下单"。
 */
export function renderSavedPlan(plan, selection) {
  const budgetVersion = plan.budget_version ? String(plan.budget_version) : "";
  return `
    <h3>已保存计划</h3>
    <dl class="tws-facts" data-ws-saved-plan>
      ${renderPlanIdentityRows(plan, selection).join("")}
      ${renderFrozenGeometryRows(plan)}
      ${factRow("预算口径", budgetVersion
        ? `<span class="tws-mono">${escapeHtml(budgetVersion)}</span>`
        : pendingValue("记录未带预算口径"))}
      ${factRow("保存时刻", timeCell(plan.created_at, "缺保存时刻"))}
    </dl>`;
}

function renderOtherReservations(state, busy) {
  const older = state.otherReservations || [];
  return `
    ${state.reservationWarning ? `<p role="status" class="tws-caption">${escapeHtml(state.reservationWarning)}</p>` : ""}
    ${older.length ? `<details data-ws-previous-reservations>
      <summary>其他仍占用预算的计划（${older.length}）</summary>
      <p class="tws-caption">以下版本属于同一机会。释放只退回原预留额度，计划金额可能与预留额度不同。</p>
      ${older.map((item) => `
        <dl class="tws-facts">
          ${factRow("计划标识", escapeHtml(item.plan_id))}
          ${factRow("绑定快照", escapeHtml(item.snapshot_id))}
          ${factRow("计划金额", decimalOrPending(item.amount, "未提供计划金额"))}
        </dl>
        <button type="button" class="tws-btn" data-ws-plan-action="release-previous"
          data-ws-previous-id="${escapeHtml(item.plan_id)}" ${busy ? "disabled" : ""}>释放此版本预留</button>
      `).join("")}
    </details>` : ""}`;
}

/**
 * 计划工作台：资格预检、表单、预览、保存、读回、预留与释放。
 *
 * 渲染输入 `selection.planUi`（由 index.js 维护的运行期状态）：
 *   stage     idle | form | preview | saving | saved | reserving | releasing | error
 *   draft     草案（字符串）
 *   preview   buildPlanPreview 的结果
 *   errors    字段级错误（来自本地校验或后端拒因）
 *   saved     已保存计划 DTO（读回结果）
 *   budget    最近一次 budget_after（声明/预留/释放任一动作后）
 *   notice    一次性提示（成功/失败说明，已翻译为业务文案）
 * 该状态缺省时按"未开始"渲染：先给出资格结论，不摆一份死表单。
 */
function renderPlanWorkspace(selection, eligibility) {
  const state = selection.planUi && typeof selection.planUi === "object" ? selection.planUi : {};
  const stage = state.stage ? String(state.stage) : "idle";
  const busy = ["saving", "releasing", "reserving"].includes(stage);
  const notice = state.notice ? String(state.notice) : "";
  const noticeTone = state.noticeTone === "danger" ? " is-danger" : "";
  const noticeHtml = notice
    ? `<p class="tws-plan-notice${noticeTone}" role="status" data-ws-plan-notice>${escapeHtml(notice)}</p>`
    : "";
  const budgetRows = buildBudgetRows(state.budget);
  const budgetDetails = budgetRows.length
    ? `<dl class="tws-facts">${budgetRows.map((row) => factRow(
        row.label, row.mono ? `<span class="tws-mono">${escapeHtml(row.value)}</span>` : escapeHtml(row.value),
      )).join("")}</dl>`
    : "";

  const otherReservations = renderOtherReservations(state, busy);

  if (!eligibility.eligible) {
    const opportunity = selection.activeRow?.opportunity;
    const finished = isTerminalOpportunity(opportunity)
      || eligibility.blockers.some((item) => item.detailCode === "plan_target_missing");
    const saved = state.saved;
    const canManage = matchesPlanScope(saved, selection)
      && saved.plan_id === selection.plan?.plan_id && ["reserved", "released"].includes(saved.status);
    return `
      <section class="tws-plan" data-ws-plan-section data-ws-plan-stage="ineligible">
        <h3>建立研究计划</h3>
        <p class="tws-caption">当前条件不能冻结计划。</p>
        <ul class="tws-plan-blockers">
          ${eligibility.blockers
            .map(
              (item) => `
            <li data-ws-plan-blocker="${escapeHtml(item.detailCode)}">
              <span class="tws-plan-blocker__text">${escapeHtml(item.text)}</span>
            </li>`,
            )
            .join("")}
        </ul>
        ${finished ? "" : '<p class="tws-caption">条件补齐后会在此出现可填写的计划表单。</p>'}
        ${noticeHtml}
        ${canManage || budgetDetails ? "<h4>已保存计划的预算</h4>" : ""}
        ${budgetDetails}
        ${canManage ? renderPlanActions(state, busy, selection, true) : ""}
        ${otherReservations}
      </section>`;
  }

  const direction = eligibility.direction;
  const draft = state.draft && typeof state.draft === "object" ? state.draft : initialPlanDraft(selection);
  const errors = Array.isArray(state.errors) ? state.errors : [];
  const preview =
    state.preview && typeof state.preview === "object" ? state.preview : buildPlanPreview(draft, { direction });
  const snapshotId = eligibility.snapshotId;
  const opportunity = selection.activeRow.opportunity;
  const fieldError = (name) => planFieldError(errors, name);
  const errorRow = (name) => {
    const text = fieldError(name);
    return text ? `<p class="tws-plan-error" role="alert">${escapeHtml(text)}</p>` : "";
  };
  const directionLabel = (DIRECTION_META[direction] || {}).label || PENDING_TEXT;

  const targetValue = typeof draft.targets === "string" ? draft.targets : "";
  const costInputs = PLAN_COST_FIELDS.map((item) => {
    const value = draft.costs && draft.costs[item.key] ? String(draft.costs[item.key]) : "";
    return `
      <label class="tws-plan-field tws-plan-field--compact">
        <span class="tws-plan-label">${escapeHtml(item.label)}</span>
        <input
          type="text"
          inputmode="decimal"
          autocomplete="off"
          spellcheck="false"
          value="${escapeHtml(value)}"
          data-ws-plan-cost="${escapeHtml(item.key)}"
          ${busy ? "disabled" : ""}
        />
      </label>`;
  }).join("");

  const previewRows = Array.isArray(preview.rows) ? preview.rows : [];
  const previewHtml = previewRows.length
    ? `
      <dl class="tws-facts tws-plan-preview" data-ws-plan-preview>
        ${previewRows
          .map(
            (row) => `
          <div class="tws-fact-row">
            <dt>${escapeHtml(row.label)}</dt>
            <dd>${row.mono ? `<span class="tws-mono">${escapeHtml(row.value)}</span>` : escapeHtml(row.value)}${
              row.hint ? `<span class="tws-caption">${escapeHtml(row.hint)}</span>` : ""
            }</dd>
          </div>`,
          )
          .join("")}
      </dl>`
    : "";
  const previewNotes = Array.isArray(preview.notes) && preview.notes.length
    ? `<ul class="tws-plan-notes">${preview.notes
        .map((note) => `<li>${escapeHtml(note)}</li>`)
        .join("")}</ul>`
    : "";

  const globalErrors = errors.filter((item) => !item.field);
  const globalErrorHtml = globalErrors.length
    ? `<div class="tws-plan-error" role="alert" data-ws-plan-error>${globalErrors
        .map((item) => `<p>${escapeHtml(item.text)}</p>`)
        .join("")}</div>`
    : "";

  const budgetFormOpen = Boolean(state.budgetFormOpen);
  const budgetDraft = typeof state.budgetDraft === "string" ? state.budgetDraft : "";
  const budgetError = errorRow("total");
  const budgetForm = budgetFormOpen
    ? `
      <div class="tws-plan-budget-form" data-ws-plan-budget-form="true">
        <label class="tws-plan-field">
          <span class="tws-plan-label">研究预算总额</span>
          <input type="text" inputmode="decimal" autocomplete="off" spellcheck="false"
            value="${escapeHtml(budgetDraft)}"
            data-ws-plan-budget-total ${busy ? "disabled" : ""} />
          ${budgetError}
        </label>
        <div class="tws-plan-actions">
          <button type="button" class="tws-btn tws-btn--primary" data-ws-plan-action="budget-submit" ${
            busy ? "disabled" : ""
          }>声明预算</button>
          <button type="button" class="tws-btn" data-ws-plan-action="budget-cancel" ${busy ? "disabled" : ""}>取消</button>
        </div>
        <p class="tws-caption">总额变化只覆盖声明，不改写已发生的预留/释放事实；未声明时不能预留。</p>
      </div>`
    : `
      <div class="tws-plan-actions">
        <button type="button" class="tws-btn" data-ws-plan-action="budget" ${busy ? "disabled" : ""}>声明研究预算</button>
      </div>`;
  const budgetHtml = `
    <div class="tws-plan-budget" ${budgetRows.length ? "data-ws-plan-budget" : 'data-ws-plan-budget="undeclared"'}>
      <h4>研究预算</h4>
      ${budgetDetails || '<p class="tws-caption">该级别与市场尚未声明研究预算。声明总额后才能预留；未声明前不给出任何可用额度。</p>'}
      ${budgetForm}
    </div>`;

  // 已保存后把编辑器折叠：页面高度守卫要求"最多几项、其余折叠"。
  // 保存成功后用户主要是核对与预留/释放，不需要再看一份填满的输入框；
  // 收起状态仍保留完整表单（展开即可改条件另存），不删除任何字段。
  const editorFolded = stage === "saved";
  const editorHtml = `
    <p class="tws-caption">方向 ${escapeHtml(direction === "long" ? "做多" : "做空")}</p>
    <details class="tws-plan-editor" ${editorFolded ? "" : "open"} data-ws-plan-editor>
      <summary>${editorFolded ? "修改条件并另存为新计划" : "计划条件"}</summary>
      <div class="tws-plan-fields">
        <label class="tws-plan-field">
          <span class="tws-plan-label">入场区下沿</span>
          <input type="text" inputmode="decimal" autocomplete="off" spellcheck="false"
            value="${escapeHtml(draft.entry_zone_low || "")}"
            data-ws-plan-field="entry_zone_low" ${busy ? "disabled" : ""} />
          ${errorRow("entry_zone_low")}
        </label>
        <label class="tws-plan-field">
          <span class="tws-plan-label">入场区上沿</span>
          <input type="text" inputmode="decimal" autocomplete="off" spellcheck="false"
            value="${escapeHtml(draft.entry_zone_high || "")}"
            data-ws-plan-field="entry_zone_high" ${busy ? "disabled" : ""} />
          ${errorRow("entry_zone_high")}
        </label>
        <label class="tws-plan-field">
          <span class="tws-plan-label">保护止损</span>
          <input type="text" inputmode="decimal" autocomplete="off" spellcheck="false"
            value="${escapeHtml(draft.protective_stop || "")}"
            data-ws-plan-field="protective_stop" ${busy ? "disabled" : ""} />
          ${errorRow("protective_stop")}
        </label>
        <label class="tws-plan-field tws-plan-field--wide">
          <span class="tws-plan-label">目标价（由近到远，逗号分隔）</span>
          <input type="text" inputmode="decimal" autocomplete="off" spellcheck="false"
            value="${escapeHtml(targetValue)}"
            data-ws-plan-field="targets" ${busy ? "disabled" : ""} />
          ${errorRow("targets")}
        </label>
        <label class="tws-plan-field">
          <span class="tws-plan-label">计划金额（${escapeHtml(
            selection.instrument && selection.instrument.settle_currency
              ? String(selection.instrument.settle_currency)
              : "报告币种",
          )}）</span>
          <input type="text" inputmode="decimal" autocomplete="off" spellcheck="false"
            value="${escapeHtml(draft.amount || "")}"
            data-ws-plan-field="amount" ${busy ? "disabled" : ""} />
          ${errorRow("amount")}
        </label>
      </div>
      <details class="tws-plan-costs" ${Object.values(draft.costs || {}).some((value) => String(value || "").trim()) ? "open" : ""}>
        <summary>费用口径（可选，未填写按零成本研究口径）</summary>
        <div class="tws-plan-fields tws-plan-fields--costs">${costInputs}</div>
      </details>
      ${errorRow("costs")}
      <div class="tws-plan-actions">
        <button type="button" class="tws-btn" data-ws-plan-action="preview" ${busy ? "disabled" : ""}>预览</button>
        <button type="button" class="tws-btn tws-btn--primary" data-ws-plan-action="save" ${
          preview.ok && stage === "preview" && !busy ? "" : "disabled"
        }>保存计划</button>
      </div>

      ${previewHtml}
      ${previewNotes}
    </details>`;

  return `
    <section class="tws-plan" data-ws-plan-section data-ws-plan-stage="${escapeHtml(stage)}">
      <h3>建立研究计划</h3>

      ${noticeHtml}
      ${globalErrorHtml}
      ${editorHtml}
      ${budgetHtml}
      ${renderPlanActions(state, busy, selection)}
      ${otherReservations}
    </section>`;
}

/** 已保存计划的后续动作：预留/释放 + 读回身份。 */
function renderPlanActions(state, busy, selection, releaseOnly = false) {
  const saved = state.saved && typeof state.saved === "object" ? state.saved : null;
  if (!saved) return "";
  const status = saved.status ? String(saved.status) : "";
  const matched = matchesPlanScope(saved, selection) && saved.plan_id === selection.plan?.plan_id;
  const canReserve = matched && status === "draft" && saved.snapshot_id === planSnapshotId(selection);
  const canRelease = matched && status === "reserved";
  return `
    <div class="tws-plan-saved" data-ws-plan-saved="true">
      <p class="tws-caption">
        已读回的计划 <span class="tws-mono">${escapeHtml(saved.plan_id || "")}</span>
        · 状态 ${escapeHtml(planStatusLabel(status))}
      </p>
      <div class="tws-plan-actions">
        ${releaseOnly ? "" : `<button type="button" class="tws-btn" data-ws-plan-action="reserve" ${
          canReserve && !busy ? "" : "disabled"
        }>预留预算</button>`}
        <button type="button" class="tws-btn" data-ws-plan-action="release" ${
          canRelease && !busy ? "" : "disabled"
        }>释放预留</button>
      </div>

    </div>`;
}

export function renderEmptyConditions(payload, selection) {
  const sourceUnavailable = Object.values(selection.references || {}).some((ref) => ["failed", "missing"].includes(ref?.state));
  // 支持范围随发布源变化，只说明当前序列的限制。
  const structureReason = String(payload?.structure_reason || "");
  const unconfirmedText = (() => {
    if (structureReason === "series_timeframe_not_supported") {
      return "该交易级别暂不提供结构确认，因此不显示交易条件。行情与关键价位仍照常显示。";
    }
    if (structureReason === "series_bar_calendar_not_supported") {
      return "该序列的日界与结构判定口径不一致，交易条件待确认；行情与关键价位仍照常显示。";
    }
    return "交易条件尚未确认。";
  })();
  // 2026-11-21（Codex 复核 T02）：这两种状态可以**同时成立**，不能互相遮蔽。
  // 周线永久不支持结构判定（能力边界），而附属分析源此刻可能恰好也缺数
  // （临时状态）。旧写法按 sourceUnavailable 短路，只显示"分析尚未就绪"，
  // 读者会一直等一个永不满足的条件。现在两句并列，先讲永久限制，再讲临时缺数。
  const permanent = payload?.structure_source === "unconfirmed" ? unconfirmedText : "";
  const temporary = sourceUnavailable ? "分析尚未就绪，交易条件待确认。" : "";
  const emptyText = [permanent, temporary].filter(Boolean).join(" ")
    || "当前级别暂无已发布机会。";
  return `<p class="tws-condition-empty" data-ws-condition-state="${sourceUnavailable ? "analysis_pending" : payload?.structure_source === "unconfirmed" ? "structure_unsupported" : "no_opportunity"}">${emptyText}</p>`;
}

export function renderConditionsPanel(payload, selection) {
  const row = selection.activeRow;
  const opportunity = row ? row.opportunity : null;
  const plan = selection.plan;

  const eligibility = describePlanEligibility(selection);
  let opportunityBlock;
  if (opportunity) {
    const stateMeta = OPPORTUNITY_STATE_META[opportunity.state] || {
      label: PENDING_TEXT,
      chip: "chip-neutral",
    };
    const directionMeta = DIRECTION_META[opportunity.direction] || null;
    const setupLabel = SETUP_LABELS[opportunity.setup] || opportunity.setup || PENDING_TEXT;
    const validity = opportunity.current_validity || {};
    const terminalLabels = {
      stop_hit: "后续已触及保护位", target_hit: "后续已触及目标位",
      path_ambiguous: "后续同根触及保护与目标，路径待核验",
      invalidated: "条件已失效", expired_no_trigger: "条件已过期",
      observation_exhausted: "观察窗口已结束",
    };
    const validityLabel = validity.status === "verified"
      ? "已核验至最近完整 K 线"
      : validity.status === "terminal"
        ? terminalLabels[validity.terminal_kind] || "该判断已终止"
        : validity.reason === "trigger_reassessment_due" ? "原形态已到复核期，需重新核验"
          : validity.reason === "trigger_review_inconsistent" ? "原形态复核记录不一致，当前有效性待核验"
            : "当前有效性待核验";
    const terminal = isTerminalOpportunity(opportunity);
    const terminalTime = validity.terminal_at
      ? factRow(validity.reason === "judgment_terminal" ? "本版终态记录时刻" : "原形态终态收盘", timeCell(validity.terminal_at)) : "";
    const triggerHistory = opportunity.state === "triggered" ? `
      <div data-ws-trigger-validity="${escapeHtml(validity.status || "unverified")}">
        <p class="tws-caption">历史触发事实，不代表当前成交或持仓。${escapeHtml(validityLabel)}。</p>
        <dl class="tws-facts">
          ${factRow("触发确认收盘", opportunity.triggered_at ? timeCell(opportunity.triggered_at) : "旧快照未留存触发时刻")}
          ${factRow("核验至", validity.checked_through ? timeCell(validity.checked_through) : "尚无完整路径核验")}
          ${factRow("核验发布", validity.review_published_at ? timeCell(validity.review_published_at) : "尚无核验发布")}
          ${validity.last_checked_at ? factRow("后台最近复核", timeCell(validity.last_checked_at)) : ""}
          ${terminalTime}
        </dl>
      </div>` : terminal ? `
      <div data-ws-trigger-validity="terminal">
        <p class="tws-caption">${escapeHtml(terminalLabels[validity.terminal_kind] || "该判断已结束")}。</p>
        ${terminalTime ? `<dl class="tws-facts">${terminalTime}</dl>` : ""}
      </div>` : "";
    const trigger = opportunity.trigger && typeof opportunity.trigger === "object" ? opportunity.trigger : {};
    const invalidation =
      opportunity.invalidation && typeof opportunity.invalidation === "object" ? opportunity.invalidation : {};
    const missingTarget = eligibility.blockers.some(
      (item) => item.detailCode === "plan_target_missing" && item.code === "plan_blocked_reason");
    const triggerRows = Object.entries(trigger)
      .map(([key, value]) =>
        factRow(CONDITION_LABELS[key] || key, key === "target" && value == null && missingTarget
          ? "原判断无可核验目标" : decimalOrPending(value, "该触发条件价位缺失")),
      )
      .join("");
    const invalidationRows = Object.entries(invalidation)
      .map(([key, value]) =>
        factRow(CONDITION_LABELS[key] || key, decimalOrPending(value, "该失效条件价位缺失")),
      )
      .join("");

    opportunityBlock = `
      <div class="tws-opportunity">
        <div class="tws-opportunity__head">
          <span>${escapeHtml(selection.instrument?.asset || "交易机会")}</span>
          ${directionMeta ? chip(directionMeta.label, directionMeta.chip) : ""}
          ${chip(terminal && opportunity.state !== "triggered" ? "已结束" : stateMeta.label, terminal ? "chip-neutral" : stateMeta.chip)}
          ${chip(String(setupLabel), "chip-neutral")}
        </div>
        ${triggerHistory}
        <h3>触发条件</h3>
        <dl class="tws-facts">${triggerRows || `<div class="tws-fact-row"><dt>条件</dt><dd>${pendingValue("未提供触发条件")}</dd></div>`}</dl>
        <h3>失效条件</h3>
        <dl class="tws-facts">${invalidationRows || `<div class="tws-fact-row"><dt>条件</dt><dd>${pendingValue("未提供失效条件")}</dd></div>`}</dl>
        <dl class="tws-facts">
          ${factRow("有效期至", timeCell(opportunity.expires_at, "未提供有效期"))}
        </dl>
      </div>`;
  } else {
    opportunityBlock = renderEmptyConditions(payload, selection);
  }

  const budget = selection.budgetPolicy;
  if (!opportunity && !plan && !budget) {
    return opportunityBlock;
  }

  let planBlock = "";
  if (opportunity || plan) {
    const workspace = renderPlanWorkspace(selection, eligibility);
    planBlock = (plan ? renderSavedPlan(plan, selection) : "") + workspace;
  }
  let budgetBlock;
  if (budget) {
    const weights = budget.horizon_weights && typeof budget.horizon_weights === "object" ? budget.horizon_weights : {};
    const weightValue = weights[selection.horizon];
    const riskLimits = budget.risk_limits && typeof budget.risk_limits === "object" ? budget.risk_limits : {};
    const leverage = budget.leverage_policy && typeof budget.leverage_policy === "object" ? budget.leverage_policy : {};
    const pending = Array.isArray(budget.pending_params) ? budget.pending_params : [];
    budgetBlock = `
      <h3>预算与限制</h3>
      <dl class="tws-facts">
        ${factRow("报告币种", escapeHtml(budget.report_currency || PENDING_TEXT))}
        ${factRow("资本口径", escapeHtml(budget.capital_basis || PENDING_TEXT))}
        ${factRow("本级别权重", decimalOrPending(weightValue, "该级别权重未配置"))}
        ${factRow("单计划风险上限", decimalOrPending(riskLimits.per_plan, "未设置，待用户确认"))}
        ${factRow("默认杠杆", decimalOrPending(leverage.default, "未设置"))}
        ${factRow("待定参数", pending.length
          ? `<ul class="tws-inline-list">${pending.map((name) => `<li>${escapeHtml(String(name))}</li>`).join("")}</ul>`
          : '<span class="tws-caption">无</span>')}
      </dl>
      `;
  } else {
    budgetBlock = "";
  }

  return `
    ${renderOpportunityChoices(selection)}
    <div class="tws-condition-grid">
      <div class="tws-condition-opportunity">${opportunityBlock}</div>
      ${planBlock ? `<div class="tws-condition-plan">${planBlock}</div>` : ""}
      ${budgetBlock ? `<div class="tws-condition-budget">${budgetBlock}</div>` : ""}
    </div>`;
}

function renderEvidenceGroup(title, bodyHtml) {
  return `
    <div class="tws-evidence-group">
      <h3>${escapeHtml(title)}</h3>
      ${bodyHtml}
    </div>`;
}

export function renderContextGroups(selection) {
  const groups = [];
  const context = selection.context;
  for (const group of context?.environment?.groups || []) {
    const values = (group.core_values || []).filter((item) => item.display_value != null && (!item.availability || item.availability === "ready"));
    if (!values.length) continue;
    groups.push(renderEvidenceGroup(group.label || "市场环境", `<dl class="tws-facts">${values.map((item) =>
      factRow(item.label || "环境读数", `${escapeHtml(String(item.display_value))} ${escapeHtml(item.unit || "")}<small>${escapeHtml(formatUtc(item.event_time) || "")}</small>`),
    ).join("")}</dl>`));
  }
  const events = context?.event_timeline?.summary_events || [];
  if (events.length) groups.push(renderEvidenceGroup("近期事件", `<ul class="tws-event-tags" role="list">${events.map((item) =>
    `<li><strong>${escapeHtml(item.display_title || item.event_type || "市场事件")}</strong>
      <span class="tws-event-meta">
        ${item.event_time ? `<time datetime="${escapeHtml(item.event_time)}">${escapeHtml(formatUtc(item.event_time))}</time>` : ""}
        ${item.pending_release ? "<span>等待公布</span>" : ""}
      </span></li>`,
  ).join("")}</ul>`));
  return `${groups.length ? `<div class="tws-evidence-grid">${groups.join("")}</div>` : ""}`;
}

function renderEvidenceBand(selection) {
  return `${renderContextGroups(selection)}
    ${renderJudgmentSection(selection)}`;
}

// Same lower bound as services/structure/classic.py. This is an explanation
// for absent geometry, never a client-side veto of published results.
const MIN_CLASSIC_CANDLES = 40;

export function renderReadings(selection, kind = null) {
  const references = selection.references || {};
  const sourceState = (ref) => ref?.state === "ready" ? ""
    : ref?.pending && ref.state !== "failed" ? "正在更新" : "暂无可用数据";
  // 日线 SMA 引用随 references 一起传：非日线周期的 SMA50/200 必须取自日线序列，
  // 不能由本周期收盘计算（合同 行 29/704）。
  const technical = kind === "structure" ? [] : technicalReading({ ...references.analysis, dailySma: references.dailySma });
  const structures = kind === "analysis" ? { cards: [] } : structureReading(references.structure);
  const technicalCoverage = coverageLabel({
    chartWindowSource: "analysis_bundle", priceCandles: references.analysis?.bundle?.candles,
  }, technical[0]?.chart?.times?.length);
  const preview = kind === "analysis" ? {} : structurePreviewSelection(selection);
  const bars = preview.priceCandles?.length || 0;
  const structureCoverage = coverageLabel(preview, bars || preview.observations?.length);
  const shortHistory = bars > 0 && bars < MIN_CLASSIC_CANDLES && !structures.primary && !structures.reversals?.length;
  const traditional = selection.market === MARKET_TRADITIONAL;
  const nativeNote = (ref) => ref?.nativeDay
    ? '<p class="tws-caption" data-ws-native-day>OKX 原生日线于 16:00 UTC 开始，仅供对照。工作区主图采用 00:00 UTC 日线。</p>' : "";
  const dailyNote = references.dailySma?.nativeDay && !references.dailySma.bundle
    ? "日线 SMA 暂缺，OKX 原生日线与工作区日界不同。"
    : "";
  const sourceHeader = (title, ref, href, coverage) => `<div class="tws-reading-head"><h3>${title}</h3>
    ${coverage ? `<span data-ws-coverage>${escapeHtml(coverage)}</span>` : ""}
    <span role="status" aria-busy="${Boolean(ref?.pending && ref.state !== "ready")}">${escapeHtml(sourceState(ref))}</span><a href="${href}" data-page-link>完整分析</a></div>`;
  const query = new URLSearchParams({ instrument: selection.instrument?.instrument_id || "", timeframe: selection.series?.[0]?.bar_interval || TIMEFRAME[selection.horizon] });
  return `
    ${sectionHead("技术与结构研判", "")}
    <div class="tws-reading-grid">
      <section data-ws-reference="analysis" data-source-state="${escapeHtml(references.analysis?.state || "missing")}">
        ${sourceHeader("技术指标", references.analysis, `${traditional ? "/traditional/indicators" : "/indicators-page"}?${query}`, technicalCoverage)}
        ${nativeNote(references.analysis)}
        ${dailyNote ? `<p class="tws-caption" data-ws-daily-sma-note>${dailyNote}</p>` : ""}
        ${technical.length ? `<div class="tws-technical-readings">${technical.map((item) => `<article><h4>${escapeHtml(item.title)}</h4>${renderIndicatorChart(item)}<p>${escapeHtml(item.text)}</p></article>`).join("")}</div>` : references.analysis?.pending ? renderSkeletonPanel("技术指标") : ""}
      </section>
      <section data-ws-reference="structure" data-source-state="${escapeHtml(references.structure?.state || "missing")}">
        ${sourceHeader("形态结构", references.structure, `${traditional ? "/traditional/structure" : "/structure-page"}?${query}`, structureCoverage)}
        ${nativeNote(references.structure)}
        ${shortHistory ? `<p class="tws-caption" data-ws-short-history>历史不足 ${MIN_CLASSIC_CANDLES} 根，经典形态待确认。</p>` : ""}
        ${structures.view?.search && !references.structure?.nativeDay ? `<p class="tws-caption" data-structure-search>${escapeHtml(structures.view.search)}</p>` : ""}
        <div class="tws-structure-evidence">
          ${kind === "analysis" ? "" : renderStructureChart(selection)}
          ${structures.cards.length ? `<div>${structures.cards.map((item) => `<article class="tws-structure-card"><div><h4>${escapeHtml(item.title)}</h4><span>${escapeHtml(item.state)}</span></div>${item.reasons.length ? `<ul>${item.reasons.map((reason) => `<li>${escapeHtml(String(reason))}</li>`).join("")}</ul>` : ""}</article>`).join("")}</div>` : ""}
        </div>
      </section>
    </div>`;
}

// ---------------------------------------------------------------------------
// J1 信号记录与复盘（C67 零手填复盘）
//
// 放在证据带末尾（整行宽度），不放进右栏条件区，理由有两条：
//   1. 右栏已有「已保存计划 + 计划编辑器 + 预算」，再加一段可展开的复盘记录会把
//      「预算与限制」挤出首屏；证据带本来就是整行、可折叠的摘要区（观测清单
//      已用同一折叠口径）。
//   2. 追踪事实需要展示「K 线区间 + 该根高低 + 两个价位」，右栏 380px 会被截断，
//      整行才能把区间与价位并排看清楚。
//
// 取数是**懒加载**的：section 默认只有标题、说明与一个「读取信号记录」按钮，
// 不打开就不发请求（避免每次进页面都多发一次 judgments 请求）。
//
// 零手填：本区块**没有任何输入控件**。系统已知的方向、价位、时间、原因、尝试
// 次数与结果全部来自留存行与后台事实；未知字段给稳定原因码，而不是让用户填。
// ---------------------------------------------------------------------------

const JUDGMENT_STAGE_TEXT = {
  idle: "尚未读取",
  loading: "正在读取",
  ready: "已读取",
  empty: "无留存记录",
  error: "读取失败",
};

function judgmentLoadButton(label, disabled = false) {
  return `<button type="button" class="tws-btn" data-ws-judgment-action="load" ${
    disabled ? "disabled" : ""
  }>${escapeHtml(label)}</button>`;
}

function renderJudgmentIdle(ui) {
  const note = ui && ui.notice ? String(ui.notice) : "";
  return `
    <div class="tws-empty" data-ws-judgment-empty="idle">


      ${note ? `<p class="tws-caption" role="status">${escapeHtml(note)}</p>` : ""}
      <div class="tws-plan-actions">${judgmentLoadButton("读取信号记录")}</div>
    </div>`;
}

function renderJudgmentEmpty(ui) {
  const code = ui && ui.error && ui.error.code ? String(ui.error.code) : "";
  const text =
    code === "judgment_not_found"
      ? "该机会还没有留存判断：判断在发布成功时自动留存，因此发布前没有可复盘的记录。"
      : code === "no_opportunity"
        ? "当前级别与标的没有已发布机会，因此没有可复盘的判断。"
        : "该机会暂无留存判断。";
  return `
    <div class="tws-empty" data-ws-judgment-empty="${escapeHtml(code || "unknown")}">
      <p>${escapeHtml(text)}</p>

      <div class="tws-plan-actions">${judgmentLoadButton("重新读取")}</div>
    </div>`;
}

function renderJudgmentError(ui) {
  const message = ui && ui.error && ui.error.text ? String(ui.error.text) : "读取信号记录失败。";
  const code = ui && ui.error && ui.error.code ? String(ui.error.code) : "unknown";
  return `
    <div class="tws-empty" data-ws-judgment-empty="error" data-ws-judgment-error="${escapeHtml(code)}">
      <p>${escapeHtml(message)}</p>
      <p class="tws-empty-hint">已读取到的内容不会被这次失败改写；可稍后重试。</p>
      <div class="tws-plan-actions">${judgmentLoadButton("重试")}</div>
    </div>`;
}

/**
 * 冻结数量/成本口径缺失：显式说明"未冻结"，且声明不输出净收益。
 * `shownCodes` 是上方「冻结时未知项」已列出的原因码：同一条事实不在两处重复。
 */
function renderFrozenAssumptionBlock(assumptions, shownCodes = new Set()) {
  const blockers = [...assumptions.sizingBlockers, ...assumptions.costBlockers];
  const seen = new Set();
  const unique = blockers.filter((item) => {
    if (seen.has(item.code) || shownCodes.has(item.code)) return false;
    seen.add(item.code);
    return true;
  });
  const sizingRowsHtml = assumptions.sizingRows
    .map((row) => factRow(row.label, `<span class="tws-mono">${escapeHtml(row.value)}</span>`))
    .join("");
  const costRowsHtml = assumptions.costRows
    .map((row) => factRow(row.label, `<span class="tws-mono">${escapeHtml(row.value)}</span>`))
    .join("");
  const frozenRows = `${sizingRowsHtml}${costRowsHtml}`;
  const sizingMissing = !assumptions.sizingComplete;
  const costsMissing = !assumptions.costsComplete;
  // 标题措辞固定：两侧都缺时用合同口径「未冻结数量/成本口径」；只缺一半时
  // 点名缺的那一半并说明另一半已冻结（不把已冻结的数值一起说成未知）。
  const title = sizingMissing && costsMissing
    ? "未冻结数量/成本口径"
    : sizingMissing
      ? "未冻结数量/风险口径（费用口径已冻结）"
      : "未冻结费用/滑点口径（数量口径已冻结）";
  const missingText = sizingMissing && costsMissing
    ? "数量、杠杆、风险预算与费用/滑点假设"
    : sizingMissing
      ? "数量、杠杆与风险预算"
      : "费用/滑点假设";

  if (assumptions.frozen) {
    return `
      <div data-ws-judgment-frozen="true">
        <dl class="tws-facts">${frozenRows}</dl>
        ${
          assumptions.costSource
            ? `<p class="tws-caption">费用来源 ${escapeHtml(assumptions.costSource)}</p>`
            : ""
        }
        ${
          assumptions.policyVersion
            ? `<p class="tws-caption">口径版本 <span class="tws-mono">${escapeHtml(assumptions.policyVersion)}</span></p>`
            : ""
        }
      </div>`;
  }
  // 部分冻结时也要展示**已冻结的那一半**：已核验的数值不能被"另一半缺失"
  // 一起藏掉（那是把真数据也当成未知）。只有缺失的那一半才声明未冻结。
  return `
    <div class="tws-judgment-missing" data-ws-judgment-frozen-absent="true">
      <p class="tws-judgment-missing__title">${escapeHtml(title)}</p>

      ${
        frozenRows
          ? `<p class="tws-caption">已冻结的部分（仅列事实，不参与金额推算）：</p>
             <dl class="tws-facts">${frozenRows}</dl>`
          : ""
      }
      ${
        unique.length
          ? `<ul class="tws-inline-list tws-judgment-reasons">${unique
              .map(
                (item) =>
                  `<li data-ws-judgment-reason="${escapeHtml(item.code)}">${escapeHtml(item.text)}</li>`,
              )
              .join("")}</ul>`
          : '<p class="tws-caption">留存行连缺口原因也没有记录（升级前留存），按未知处理。</p>'
      }
    </div>`;
}

function renderJudgmentFacts(record, lifecycle, comparison) {
  const triggerRows = record.triggerRows
    .map((row) => factRow(row.label, `<span class="tws-mono">${escapeHtml(row.value)}</span>`))
    .join("");
  // 生命周期只显示 API 派生的一处结论：`state` 是发布时冻结的分析状态，追踪终态
  // 发生在发布之后。两个都当标题结论会让「已触发」和「已触及止损」并排出现。
  // 冻结状态保留在下方技术明细里（可追溯，但不做标题结论）。
  const lifecycleLabel = lifecycle?.source === "frozen_state"
    ? "仅有原判断 · " + (judgmentStateLabel(record.state) || PENDING_TEXT)
    : lifecycle?.label || null;
  const lifecycleTone =
    lifecycle && lifecycle.phase === "terminal"
      ? lifecycle.outcome === "target_hit" ? "chip-bull" : "chip-neutral"
      : lifecycle && lifecycle.phase === "triggered" ? "chip-info"
        : lifecycle && lifecycle.phase === "unknown" ? "chip-warning" : "chip-neutral";
  const lifecycleNote =
    lifecycle && lifecycle.phase === "terminal" && lifecycle.terminal_at
      ? `<span class="tws-caption">终态记录于 ${timeCell(lifecycle.terminal_at)}</span>`
      : lifecycle && lifecycle.frozen_state && lifecycle.source !== "frozen_state"
        ? `<span class="tws-caption">发布时状态：${escapeHtml(judgmentStateLabel(lifecycle.frozen_state) || lifecycle.frozen_state)}</span>`
        : "";
  const stateCell = lifecycleLabel
    ? `<span class="tws-judgment-inline">${chip(lifecycleLabel, lifecycleTone)}${lifecycleNote}</span>`
    : "发布时状态 · " + escapeHtml(judgmentStateLabel(record.state) || PENDING_TEXT);
  const invalidationRows = record.invalidationRows
    .map((row) => factRow(row.label, `<span class="tws-mono">${escapeHtml(row.value)}</span>`))
    .join("");
  const targetsHtml = record.targetsKnown
    ? record.targets.length
      ? record.targets.map((value) => `<span class="tws-mono">${escapeHtml(value)}</span>`).join("、")
      : '<span class="tws-caption">未设置目标</span>'
    : pendingValue("升级前留存未冻结目标列表，目标为未知");
  const expiryHtml = record.expiresAt
    ? timeCell(record.expiresAt, "缺到期时刻")
    : record.expiryBars
      ? `<span class="tws-mono">${escapeHtml(record.expiryBars)}</span> 根该级别 K 线${
          record.expiryRule ? `（${escapeHtml(judgmentVersionLabel(record.expiryRule.split(":")[0]))}）` : ""
        }`
      : pendingValue("该级别没有登记期限参数，到期口径未知");
  const evidenceList = (items) =>
    items.length
      ? `<ul class="tws-inline-list">${items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>`
      : '<span class="tws-caption">无</span>';
  return `
    <dl class="tws-facts" data-ws-judgment-facts>
      ${factRow("方向", escapeHtml(record.directionLabel || record.direction || PENDING_TEXT))}
      ${factRow("形态", escapeHtml(judgmentSetupLabel(record.setup) || PENDING_TEXT))}
      ${factRow("生命周期", stateCell)}
      ${factRow("分析时点", timeCell(record.asOf, "缺分析时点"))}
      ${factRow("留存时刻", timeCell(record.publishedAt, "缺留存时刻"))}
      ${factRow(
        "修订性质",
        `<span class="tws-judgment-inline">${chip(
          record.revisionKind.label,
          record.revisionKind.tone,
        )}<span class="tws-caption">${escapeHtml(record.revisionKind.note)}</span></span>`,
      )}
      ${record.priorJudgmentId
        ? factRow("指向前版", '<span class="tws-caption">上一版判断（内容摘要见技术明细）</span>')
        : ""}
    </dl>
    ${renderJudgmentTechnicalDetail(record, lifecycle)}
    ${renderConditionChanges(record, comparison)}
    <h4 class="tws-judgment-subhead">触发条件（冻结）</h4>
    <dl class="tws-facts">
      ${triggerRows || `<div class="tws-fact-row"><dt>条件</dt><dd>${pendingValue("冻结时没有触发条件")}</dd></div>`}
    </dl>
    <h4 class="tws-judgment-subhead">失效条件（冻结）</h4>
    <dl class="tws-facts">
      ${invalidationRows || `<div class="tws-fact-row"><dt>条件</dt><dd>${pendingValue("冻结时没有失效条件")}</dd></div>`}
    </dl>
    <dl class="tws-facts">
      ${factRow("目标序列", targetsHtml)}
      ${factRow("到期口径", expiryHtml)}
    </dl>
    <details class="tws-evidence-fold" data-ws-judgment-fold="frozen-evidence">
      <summary class="tws-evidence-fold__summary">
        当时的支持与反对证据（满足 ${record.conditionsMet.length} / 未满足 ${record.conditionsNotMet.length}${
          record.blockedConditions.length ? ` / 阻断 ${record.blockedConditions.length}` : ""
        }）
      </summary>
      <dl class="tws-facts">
        ${factRow("满足的条件", evidenceList(record.conditionsMet))}
        ${factRow("未满足的条件", evidenceList(record.conditionsNotMet))}
        ${factRow("阻断原因", evidenceList(record.blockedConditions))}
        ${factRow(
          "路径不确定性",
          record.pathUncertain
            ? '<span class="tws-caption">冻结时已标记路径不确定（先后顺序不可判定）。</span>'
            : '<span class="tws-caption">未标记</span>',
        )}
        ${record.freshnessAvailability || record.freshnessStructureSource
          ? factRow(
              "输入可用态",
              `<span class="tws-mono">${escapeHtml(
                [record.freshnessAvailability, record.freshnessStructureSource]
                  .filter(Boolean)
                  .join(" · "),
              )}</span>`,
            )
          : ""}
      </dl>
    </details>
    ${
      record.unknownReasons.length
        ? `<div class="tws-judgment-unknown" data-ws-judgment-unknown="true">
            <p class="tws-caption">冻结时系统如实标注的未知项（数量/费用口径的逐条原因见下方对应小节）：</p>
            <ul class="tws-inline-list">${record.unknownReasons
              .map(
                (item) =>
                  `<li data-ws-judgment-unknown-reason="${escapeHtml(item.code)}">${escapeHtml(item.text)}</li>`,
              )
              .join("")}</ul>
          </div>`
        : ""
    }`;
}

/**
 * 技术明细（C59）：判断编号、快照 ID、内容摘要、规则/口径版本号这些机器标识
 * **默认折叠**，只给审计与排查用。普通阅读只看方向/形态/状态/时间/条件。
 */
function renderJudgmentTechnicalDetail(record, lifecycle) {
  const versions = [record.rulesVersion, record.timelineVersion, record.projectionVersion]
    .map((value) => judgmentVersionLabel(value))
    .filter(Boolean);
  // 冻结状态在技术明细里保留：标题区显示的是合成后的生命周期，原始发布状态
  // 仍可追溯（append-only 事实不能被前台折叠掉）。
  const frozenRow =
    lifecycle && lifecycle.source !== "frozen_state" && lifecycle.frozen_state
      ? factRow(
          "发布时状态（冻结）",
          `<span class="tws-caption">${escapeHtml(
            judgmentStateLabel(lifecycle.frozen_state) || lifecycle.frozen_state,
          )}</span>`,
        )
      : "";
  const rows = [
    frozenRow,
    factRow("判断编号", `<span class="tws-mono">${escapeHtml(record.judgmentId || PENDING_TEXT)}</span>`),
    factRow("快照", `<span class="tws-mono">${escapeHtml(record.snapshotId || PENDING_TEXT)}</span>`),
    record.contentSha256
      ? factRow("内容摘要", `<span class="tws-mono">${escapeHtml(record.contentSha256)}</span>`)
      : "",
    record.priorJudgmentId
      ? factRow("前版判断编号", `<span class="tws-mono">${escapeHtml(record.priorJudgmentId)}</span>`)
      : "",
    versions.length
      ? factRow(
          "规则与口径版本",
          `<span class="tws-caption">${escapeHtml(versions.join(" · "))}</span>`,
        )
      : "",
  ]
    .filter(Boolean)
    .join("");
  if (!rows) return "";
  return `
    <details class="tws-judgment-technical" data-ws-judgment-technical>
      <summary class="tws-evidence-fold__summary">技术明细（编号、摘要与规则版本，供审计核对）</summary>
      <dl class="tws-facts">${rows}</dl>
    </details>`;
}

function renderTrackingRow(entry) {
  const rows = [
    entry.terminalKindLabel ? factRow("终态结论", escapeHtml(entry.terminalKindLabel)) : "",
    entry.barsProcessed !== null
      ? factRow(
          "已回放根数",
          `<span class="tws-mono">${escapeHtml(entry.barsProcessed)}</span>${
            entry.expiryBars !== null
              ? `<span class="tws-caption">（期限 ${escapeHtml(entry.expiryBars)} 根）</span>`
              : ""
          }`,
        )
      : "",
    entry.cursorBarOpenAt ? factRow("游标位置", timeCell(entry.cursorBarOpenAt, "缺游标时刻")) : "",
    entry.lastCheckedAt ? factRow("最后检查", timeCell(entry.lastCheckedAt, "缺检查时刻")) : "",
  ]
    .filter(Boolean)
    .join("");
  return `
    <div class="tws-judgment-tracking" data-ws-judgment-tracking="${escapeHtml(entry.status || "no_row")}">
      <div class="tws-evidence-item__head">
        ${chip(entry.statusLabel, entry.tone)}
        <span class="tws-caption">后台追踪状态</span>
      </div>
      <p class="tws-caption">${escapeHtml(entry.note)}</p>
      ${rows ? `<dl class="tws-facts">${rows}</dl>` : ""}
    </div>`;
}

/** 路径歧义：独立成态。绝不落到「到达目标」分支，也不显示成「失败」。 */
function renderAmbiguousEvent(event) {
  return `
    <li class="tws-judgment-event tws-judgment-event--ambiguous"
        data-ws-judgment-event="path_ambiguous" data-ws-judgment-ambiguous="true">
      <div class="tws-evidence-item__head">
        ${chip("路径歧义", "chip-warning")}
        ${chip("不计入胜负", "chip-neutral")}
        ${event.judgmentId ? `<span class="tws-mono">${escapeHtml(event.judgmentId)}</span>` : ""}
      </div>
      <p class="tws-judgment-ambiguous__copy">同一根内同时触及止损与目标，先后顺序不可知。</p>
      <dl class="tws-facts">
        ${factRow(
          "K 线区间",
          event.barWindow
            ? `<span class="tws-mono" data-ws-judgment-bar-window>${escapeHtml(event.barWindow)}</span>`
            : pendingValue(event.barWindowMissingReason),
        )}
        ${factRow("止损价", event.stop ? `<span class="tws-mono">${escapeHtml(event.stop)}</span>` : pendingValue("该事实未记录止损价"))}
        ${factRow("目标价", event.target ? `<span class="tws-mono">${escapeHtml(event.target)}</span>` : pendingValue("该事实未记录目标价"))}
        ${factRow(
          "该根高低",
          event.detailRows.length
            ? event.detailRows
                .filter((row) => row.key === "bar_high" || row.key === "bar_low")
                .map((row) => `${escapeHtml(row.label)} <span class="tws-mono">${escapeHtml(row.value)}</span>`)
                .join("；") || pendingValue("该事实未记录高低价")
            : pendingValue("该事实未记录高低价"),
        )}
      </dl>
      <p class="tws-caption">
        ${
          event.reasonText
            ? `${escapeHtml(event.reasonText)}；`
            : ""
        }消歧需要更低周期数据，本版没有，因此既不记到达目标、也不记触及止损。
      </p>
      <p class="tws-caption">
        价格来源 ${escapeHtml(event.priceSource || PENDING_TEXT)}；规则版本
        <span class="tws-mono">${escapeHtml(event.ruleVersion || PENDING_TEXT)}</span>；观察到
        ${timeCell(event.observedAt, "缺观察时刻")}
      </p>
    </li>`;
}

function renderTrackedEvent(event) {
  if (event.ambiguous) return renderAmbiguousEvent(event);
  return `
    <li class="tws-judgment-event" data-ws-judgment-event="${escapeHtml(event.kind || "")}">
      <div class="tws-evidence-item__head">
        ${chip(event.kindLabel, event.tone)}
        <span class="tws-caption">后台追踪事实</span>
      </div>
      <dl class="tws-facts">
        ${factRow(
          "K 线区间",
          event.barWindow
            ? `<span class="tws-mono" data-ws-judgment-bar-window>${escapeHtml(event.barWindow)}</span>`
            : pendingValue(event.barWindowMissingReason),
        )}
        ${event.detailRows
          .map((row) => factRow(row.label, `<span class="tws-mono">${escapeHtml(row.value)}</span>`))
          .join("")}
      </dl>
      ${
        event.reasonText
          ? `<p class="tws-caption">判定原因：${escapeHtml(event.reasonText)}</p>`
          : ""
      }
      <p class="tws-caption">
        价格来源 ${escapeHtml(event.priceSource || PENDING_TEXT)}；规则版本
        <span class="tws-mono">${escapeHtml(event.ruleVersion || PENDING_TEXT)}</span>；观察到
        ${timeCell(event.observedAt, "缺观察时刻")}
      </p>
    </li>`;
}

function renderTrackedBlock(tracked) {
  if (!tracked || typeof tracked !== "object") {
    return `
      <div class="tws-empty" data-ws-judgment-tracked="absent">
        <p>本次响应没有附带追踪区块。</p>
        <p class="tws-empty-hint">跟踪状态未知，不能据此认为没有任何结果事实。</p>
      </div>`;
  }
  if (tracked.availability === "unavailable") {
    // unknown ≠ 否：读失败必须说"未知"，不能渲染成"确实没有触发过"。
    return `
      <div class="tws-judgment-unavailable" data-ws-judgment-tracked="unavailable" role="status">
        <p class="tws-judgment-unavailable__title">跟踪状态未知</p>
        <p class="tws-caption">
          后台追踪事实本次读取失败，因此既不能说「没有结果」，也不能说「已到达目标」。
          稍后重新读取。
        </p>
        <p class="tws-caption">失败原因：<span class="tws-mono">${escapeHtml(
          tracked.error ? String(tracked.error) : "未提供",
        )}</span></p>
      </div>`;
  }
  const events = buildEventRows(tracked.events).reverse();
  const summary = summariseTrackedEvents(tracked.events, events);
  const rawBacklog =
    tracked.backlog && tracked.backlog.unchecked_judgments !== undefined
      ? String(tracked.backlog.unchecked_judgments)
      : null;
  // 只做字符串比较：0 条时不必喊"仍在跟踪"，避免让已完成的机会显示未完成。
  const backlog = rawBacklog !== null && rawBacklog !== "0" ? rawBacklog : null;
  const preview = events.slice(0, JUDGMENT_EVENT_PREVIEW_LIMIT);
  const rest = events.slice(JUDGMENT_EVENT_PREVIEW_LIMIT);
  const summaryHtml = summary.rows.length
    ? `<ul class="tws-judgment-counts">${summary.rows
        .map(
          (row) =>
            `<li data-ws-judgment-count="${escapeHtml(row.kind)}">${chip(row.label, row.tone)}
              <span class="tws-mono">${escapeHtml(String(row.count))}</span>
              ${row.note ? `<span class="tws-caption">${escapeHtml(row.note)}</span>` : ""}</li>`,
        )
        .join("")}</ul>`
    : "";
  const emptyEvents = `
    <div class="tws-empty" data-ws-judgment-events="none">
      <p>暂时没有落库的结果事实。</p>
      <p class="tws-empty-hint">
        ${
          backlog !== null
            ? `仍有 ${escapeHtml(backlog)} 条判断在跟踪中：后台要等到新的已闭合 K 线才可能产生结论。`
            : "后台按已闭合 K 线推进，产生结论后会追加到此处。"
        }
      </p>
    </div>`;
  const foldRows = rest.length
    ? `<details class="tws-evidence-fold" data-ws-judgment-fold="events">
        <summary class="tws-evidence-fold__summary">展开更早的 ${rest.length} 条追踪事实</summary>
        <ul class="tws-evidence-list tws-evidence-list--folded">${rest
          .map((event) => renderTrackedEvent(event))
          .join("")}</ul>
      </details>`
    : "";
  return `
    <div data-ws-judgment-tracked="ready">
      <div class="tws-judgment-headrow">
        <h4 class="tws-judgment-subhead">后台追踪事实（权威）</h4>
        ${backlog !== null ? `<span class="tws-caption" data-ws-judgment-backlog>仍有 ${escapeHtml(backlog)} 条判断尚未到终态</span>` : ""}
      </div>
      <p class="tws-caption">仅统计本次读取的各版本事件。同一结构可能多次发布，事件条数不能当作机会数。</p>
      ${summaryHtml}
      ${
        events.length
          ? `<ul class="tws-evidence-list">${preview.map((event) => renderTrackedEvent(event)).join("")}</ul>${foldRows}`
          : emptyEvents
      }
      <p class="tws-caption">追踪事实只追加、不改写；同一判断同一根 K 线最多一条。</p>
    </div>`;
}

function renderChainBlock(chainRows) {
  if (!chainRows.length) return "";
  const items = chainRows
    .map((row) => {
      const prior =
        row.revisionCode === "substantive" && row.priorJudgmentId
          ? `指向上一版 ${row.priorJudgmentId}`
          : row.revisionNote;
      return `
        <li class="tws-judgment-chain__row" data-ws-judgment-chain-row="${escapeHtml(row.judgmentId || "")}">
          <div class="tws-evidence-item__head">
            <span class="tws-mono">v${escapeHtml(row.version || "?")}</span>
            ${chip(row.revisionLabel, row.revisionTone)}
            ${row.directionLabel ? chip(row.directionLabel, "chip-neutral") : ""}
            <span class="tws-caption">${escapeHtml(row.publishedAt ? formatMoment(row.publishedAt) || row.publishedAt : "留存时刻未知")}</span>
          </div>
          <p class="tws-caption">${escapeHtml(prior)}</p>
          ${
            row.contentSha256
              ? `<p class="tws-caption">内容摘要 <span class="tws-mono">${escapeHtml(row.contentSha256)}</span></p>`
              : ""
          }
        </li>`;
    })
    .join("");
  return `
    <h4 class="tws-judgment-subhead">修订链（历史不经改写，只追加）</h4>
    <ol class="tws-judgment-chain" data-ws-judgment-chain="true">${items}</ol>`;
}

function renderEvolutionBlock(evolution) {
  const summary = summariseEvolution(evolution);
  if (!summary.available) {
    return `
      <div class="tws-empty" data-ws-judgment-evolution="absent">
        <p>本次响应没有附带只读重算结果。</p>

      </div>`;
  }
  const flags = [
    summary.everTriggered ? "曾进入触发区" : "",
    summary.everTargetReached ? "曾到达目标" : "",
    summary.everInvalidated ? "曾触发前失效" : "",
    summary.expiredNoTrigger ? "曾到期未触发" : "",
  ].filter(Boolean);
  return `
    <div class="tws-judgment-evolution" data-ws-judgment-evolution="${escapeHtml(summary.status || "unknown")}"
         data-ws-judgment-derived="true">
      <div class="tws-judgment-headrow">
        <h4 class="tws-judgment-subhead">只读重算（非落库事实）</h4>
        ${chip("派生结果", "chip-info")}
        ${summary.derivedOnly ? chip("derived_only", "chip-neutral") : chip("未标记 derived_only", "chip-warning")}
      </div>
      <p class="tws-caption">
        下列结论是用当前已闭合 K 线重算出来的，只用于对照；它不推进追踪状态、不写入任何
        事实，也不能替代上方的后台追踪事实。${
          summary.derivedOnly ? "" : "后端本次未标记 derived_only，因此更不能当作事实。"
        }
      </p>
      <p class="tws-caption">重算状态：${escapeHtml(summary.statusText)}</p>
      ${
        summary.rows.length
          ? `<dl class="tws-facts">${summary.rows
              .map((row) => factRow(row.label, escapeHtml(row.value)))
              .join("")}</dl>`
          : ""
      }
      ${
        summary.pathAmbiguous
          ? '<p class="tws-judgment-ambiguous__copy">重算同样出现路径歧义：同一根内先后顺序不可知，不能读作到达目标。</p>'
          : ""
      }
      ${flags.length ? `<p class="tws-caption">重算标记：${escapeHtml(flags.join("、"))}</p>` : ""}
    </div>`;
}

function renderOriginalTrigger(record, origin) {
  if (record.state !== "triggered") return "";
  if (!origin?.triggered_at || !record.judgmentId || !record.snapshotId ||
      origin.judgment_id !== record.judgmentId || origin.snapshot_id !== record.snapshotId) {
    return `<p class="tws-caption" data-ws-origin="unknown">原形态在分析时已触发，原始触发时刻无法核实。下方追踪仅对应本版记录。</p>`;
  }
  const review = origin.review || {};
  const outcome = {
    target_hit: "触及目标位", stop_hit: "触及保护位",
    path_ambiguous: "同根触及目标和保护位，先后未知",
  }[review.terminal_kind];
  const result = review.status === "terminal" ? outcome || "已结束"
    : review.reason === "trigger_reassessment_due" ? "已到复核期"
      : review.reason === "trigger_path_gap" ? "行情有缺口"
        : review.status === "verified" ? "已核对至当时末根" : "路径待核实";
  // Only used outside the zone. A positive gap may round to zero at two decimal places.
  const gapPct = /^0(?:\.0+)?$/.test(origin.distance_pct)
    ? "不足万分之一" : escapeHtml(String(origin.distance_pct)) + "%";
  const gap = origin.position === "inside" ? "位于区间内"
    : origin.boundary != null && origin.distance_pct != null && ["below", "above"].includes(origin.position)
      ? `${origin.position === "above" ? "高于上沿" : "低于下沿"} ${gapPct}`
      : "距离无法核实";
  const rows = [
    factRow("原形态触发收盘", timeCell(origin.triggered_at)),
    factRow("截至分析时已过", review.elapsed_bars != null
      ? escapeHtml(String(review.elapsed_bars)) + " 根完整 K 线" : "完整根数无法核实"),
    review.reference_close_at && factRow("末根收盘时刻", timeCell(review.reference_close_at)),
    review.reference_close != null && factRow("分析时末根收盘", escapeHtml(String(review.reference_close))),
    factRow("相对原入场区", gap),
    review.checked_through && factRow("原路径核对至", timeCell(review.checked_through)),
    review.checked_through && review.bars_checked != null &&
      factRow("实际核对", escapeHtml(String(review.bars_checked)) + " 根"),
  ].filter(Boolean).join("");
  return `<div class="tws-judgment-tracking" data-ws-origin="verified">
    <div class="tws-evidence-item__head">${chip("原形态 · " + result, "chip-neutral")}
      <span class="tws-caption">按本版条件回看触发后的行情，不能证明触发时已知这些条件。</span>
    </div>
    <dl class="tws-facts">${rows}</dl>
  </div>`;
}

function renderObservation(record, observation) {
  if (!observation || observation.judgment_id !== record.judgmentId) return "";
  const timing = EVENT_TIMING_LABELS[observation.timing];
  const note = OBSERVATION_NOTES[observation.metrics_status];
  if (!timing || !note) return "";
  const rows = [
    observation.trigger_close_at && factRow(record.state === "triggered"
      ? "本版触及入场区的 K 线收盘" : "本版追踪触发收盘", timeCell(observation.trigger_close_at)),
    observation.terminal_close_at && factRow("终态 K 线收盘", timeCell(observation.terminal_close_at)),
    observation.minutes_until_trigger_close != null &&
      factRow(record.state === "triggered" ? "发布至触区收盘" : "发布至触发收盘", `${escapeHtml(String(observation.minutes_until_trigger_close))} 分钟`),
    observation.minutes_between_closes != null &&
      factRow(record.state === "triggered" ? "触区至终态收盘" : "触发至终态收盘", `${escapeHtml(String(observation.minutes_between_closes))} 分钟`),
  ].filter(Boolean).join("");
  return `<div class="tws-judgment-tracking" data-ws-observation="${escapeHtml(observation.timing)}">
    <div class="tws-evidence-item__head">
      ${chip(timing, "chip-neutral")}<span class="tws-caption">本版追踪 · 按事件 K 线收盘核对</span>
    </div>
    ${rows ? `<dl class="tws-facts">${rows}</dl>` : ""}
    ${record.state === "triggered" ? '<p class="tws-caption">原形态在发布时已触发。本版追踪只记录后续行情，触价不会恢复计划或预算资格。</p>' : ""}
    <p class="tws-caption">${escapeHtml(note)}触价不能证明成交，暂不计算风险倍数（R）、最大有利波动（MFE）和最大不利波动（MAE）。</p>
  </div>`;
}

function renderJudgmentRecord(record, trackingEntry, origins, lifecycle, comparison, observation) {
  const shownCodes = new Set(record.unknownReasons.map((item) => item.code));
  return `
    <article class="tws-judgment-record" data-ws-judgment-record="${escapeHtml(record.judgmentId || "")}">
      <h4 class="tws-judgment-subhead">原始判断（发布时冻结，不可改写）</h4>
      ${renderOriginalTrigger(record, origins?.[record.judgmentId])}
      ${renderObservation(record, observation)}
      ${renderJudgmentFacts(record, lifecycle, comparison)}
      <h4 class="tws-judgment-subhead">数量与成本口径</h4>
      ${renderFrozenAssumptionBlock(record.assumptions, shownCodes)}
      ${renderTrackingRow(trackingEntry)}
    </article>`;
}

export function renderJudgmentReady(ui, historical = false) {
  const payload = ui && ui.payload && typeof ui.payload === "object" ? ui.payload : {};
  const schemaPending = payload.schema_upgrade_pending === true;
  const judgments = Array.isArray(payload.judgments) ? payload.judgments : [];
  if (!judgments.length) {
    return renderJudgmentEmpty(ui);
  }
  const tracking = payload.tracked && typeof payload.tracked === "object" ? payload.tracked : null;
  const trackingMap =
    tracking && tracking.tracking && typeof tracking.tracking === "object" ? tracking.tracking : {};
  // 原始行与展示模型成对保存：暂停原因要读冻结的 trigger_json（原始列），
  // 展示模型只带已翻译的字段。
  const records = judgments.map((row) => ({
    raw: row,
    ...describeJudgment(row, { schemaUpgradePending: schemaPending }),
    assumptions: describeFrozenAssumptions(row),
  }));
  const oldest = records.slice(1);
  const newest = records[0];
  const schemaBanner = schemaPending
    ? `<div class="tws-judgment-schema" data-ws-judgment-schema="pending" role="status">
        <p>旧库尚未升级到 J1 列集合：目标、到期、费用/数量、证据与修订链等字段尚未冻结。</p>
        <p class="tws-caption">缺字段按未知处理，不补 0，也不据此推算任何金额。</p>
      </div>`
    : "";
  const olderFold = oldest.length
    ? `<details class="tws-evidence-fold" data-ws-judgment-fold="records">
        <summary class="tws-evidence-fold__summary">展开更早的 ${oldest.length} 条留存判断</summary>
        <div class="tws-judgment-records">${oldest
          .map((record) =>
            renderJudgmentRecord(
              record,
              describeTrackingEntry(trackingMap[record.judgmentId], record.raw),
              payload.origins,
            ),
          )
          .join("")}</div>
      </details>`
    : "";
  return `
    ${schemaBanner}
    ${renderJudgmentRecord(
      newest,
      describeTrackingEntry(trackingMap[newest.judgmentId], newest.raw),
      payload.origins,
      // 只有最新一条有 API 派生的生命周期；更早的留存记录按各自冻结状态显示。
      payload.lifecycle && typeof payload.lifecycle === "object" ? payload.lifecycle : null,
      payload.comparison,
      payload.observation,
    )}
    ${olderFold}
    ${historical ? "" : renderChainBlock(buildChainRows(payload.chain))}
    ${renderTrackedBlock(tracking)}
    ${renderEvolutionBlock(payload.evolution)}
    ${historical ? "" : `<div class="tws-plan-actions">
      ${judgmentLoadButton("重新读取")}
      <span class="tws-caption">后台追踪会在页面关闭后继续推进；重新读取只是再查一次已落库事实。</span>
    </div>`}`;
}

/**
 * 信号记录与复盘区块。
 * 读 `selection.judgmentUi`（index.js 维护的运行期状态）：
 *   stage  idle | loading | ready | empty | error
 *   payload judgments 端点原始响应（只读消费）
 *   error  { code, text }
 * 状态缺省时按「未读取」渲染：只有说明与一个读取按钮，不发请求、不摆死表格。
 */
export function renderJudgmentSection(selection) {
  const ui = selection && selection.judgmentUi && typeof selection.judgmentUi === "object"
    ? selection.judgmentUi
    : { stage: "idle" };
  const stage = ui.stage ? String(ui.stage) : "idle";
  const expanded = !ui.collapsed;
  let body;
  if (stage === "loading") {
    body = `
      <div class="tws-empty" data-ws-judgment-empty="loading" role="status">
        <p>正在读取留存判断与追踪事实…</p>

      </div>`;
  } else if (stage === "ready") {
    body = renderJudgmentReady(ui);
  } else if (stage === "empty") {
    body = renderJudgmentEmpty(ui);
  } else if (stage === "error") {
    body = renderJudgmentError(ui);
  } else {
    body = renderJudgmentIdle(ui);
  }
  return `
    <section class="tws-judgment" data-ws-judgment-section data-ws-judgment-stage="${escapeHtml(stage)}"
             aria-label="信号记录与复盘">
      <div class="section-head tws-judgment-heading">
        <h2>信号记录与复盘</h2>
        <button type="button" class="tws-btn" data-ws-judgment-toggle
                aria-controls="tws-judgment-body" aria-expanded="${expanded}">${expanded ? "收起" : "展开"}</button>
      </div>
      <div class="tws-judgment-body" id="tws-judgment-body"${expanded ? "" : " hidden"}>${body}</div>
    </section>`;
}


// ---------------------------------------------------------------------------
// 骨架装配
// ---------------------------------------------------------------------------

function renderSkeletonPanel(title, readings = false) {
  if (readings) {
    const tile = `<div aria-hidden="true" class="tws-wait-tile">
      <div class="tws-skeleton-row tws-skeleton-row--head"></div>
      <div class="tws-skeleton-row tws-wait-plot"></div>
      <div class="tws-skeleton-row tws-skeleton-row--short"></div>
    </div>`;
    return `<div class="tws-wait-readings" role="status" aria-label="行情更新中">
      <div class="tws-reading-head"><h3>${escapeHtml(title)}</h3><span class="tws-caption">正在准备行情</span></div>
      <div class="tws-wait-grid">
        <div class="tws-technical-readings">${tile.repeat(6)}</div>
        ${tile}
      </div>
    </div>`;
  }
  return `
    <div class="tws-skeleton" role="status" aria-label="${escapeHtml(title)}数据准备中">
      <div class="tws-skeleton-row tws-skeleton-row--head"></div>
      <div class="tws-skeleton-row"></div>
      <div class="tws-skeleton-row"></div>
      <div class="tws-skeleton-row tws-skeleton-row--short"></div>
      <p class="tws-caption">${escapeHtml(title)}数据准备中。</p>
    </div>`;
}

// One quiet, static message while automatic reads recover. Never repeat
// source diagnostics across the chart, conditions and evidence panels.
function renderErrorPanel() {
  return '<div class="tws-empty" role="status">暂时没有可展示的行情，恢复后将自动显示。</div>';
}

export function renderVixReading(vix = {}, now = Date.now()) {
  const quote = vix.quote;
  const stamp = Date.parse(quote?.observed_at);
  const deadline = Date.parse(quote?.valid_until);
  if (quote?.source === "yahoo:^VIX" && quote.value != null && stamp <= now && deadline > stamp &&
      quote.state === "fresh" && now <= deadline && !vix.quoteFailed) {
    const ageMinutes = Math.floor((now - stamp) / 60000);
    const age = `${Math.floor(ageMinutes / 60)} 小时 ${ageMinutes % 60} 分钟`;
    return `<strong>${escapeHtml(String(quote.value))} 点</strong> · 12 小时内报价 ·
      行情时刻 ${escapeHtml(formatUtc(quote.observed_at))} · 距行情 ${age} · Yahoo Finance ^VIX`;
  }
  const row = vix.row;
  if (vix.state === "ready" && row?.indicator_key === "vix" && row.source_ref === "fred:VIXCLS"
      && row.value_num != null && row.observation_ts) {
    const date = row.observation_ts.slice(0, 10);
    return `<strong>${escapeHtml(String(row.value_num))} 点</strong> · 缺少可核验的 12 小时内报价 · FRED 历史日收盘 ${escapeHtml(date)}`;
  }
  if (vix.state === "failed") return "暂无可用报价";
  return vix.state === "ready" ? "暂无可核验报价或日收盘观测" : "正在读取指数报价";
}

function renderVixReference(options) {
  if (options.requested?.market !== "traditional" || options.requested.instrument !== "xqqq-usdt") return "";
  return `<aside class="tws-panel" data-ws-vix aria-label="XQQQ 市场背景">
    <h3>VIX 波动率指数</h3><p data-ws-vix-reading>${renderVixReading(options.vix)}</p>
    <p class="tws-caption">XQQQ 市场背景 · 标普 500 期权反映的未来 30 天预期波动率 ·
    <a href="https://fred.stlouisfed.org/series/VIXCLS" target="_blank" rel="noopener noreferrer">FRED 日收盘历史</a></p>
  </aside>`;
}

/**
 * 骨架装配。phase 取值：loading / ready / refreshing / stale / error。
 * 五种 phase 共享同一区域骨架（结构稳定，避免 CLS），只替换区域内容。
 *
 * 冷态不空白（AGENTS §十一.3）：loading 相位也保留各 data-region，
 * 用区域化骨架而不是通用 loading 壳，实例检查不会判定为「仍在加载」。
 * 刷新时仅渲染骨架，失败时保留导航。
 */
export function renderWorkspaceShell(payload, selection, options = {}) {
  // The request gate can retain an older publication internally. Strip it
  // before constructing any markup, including folded charts and plan actions.
  let phase = options.phase || WORKSPACE_PHASES.READY;
  if (phase === WORKSPACE_PHASES.REFRESHING) phase = WORKSPACE_PHASES.LOADING;
  if (phase === WORKSPACE_PHASES.STALE) phase = WORKSPACE_PHASES.ERROR;
  if (phase !== WORKSPACE_PHASES.READY) {
    payload = null;
    selection = selectionFromUrlState(options.requested);
  }
  const sel = selection || {
    market: DEFAULT_VIEW.market,
    horizon: DEFAULT_VIEW.horizon,
    product: null,
    instrument: null,
    series: [],
    observations: [],
    opportunityRows: [],
    activeRow: null,
    plan: null,
    featureSet: null,
    publishedView: null,
    budgetPolicy: null,
    hasInstruments: false,
    notices: [],
  };


  const requestedInstrument = options.requested?.instrument;
  let left;
  let chartPlaceholder = "";
  let readings;
  let right;
  let evidence;
  if (phase === WORKSPACE_PHASES.LOADING) {
    left = renderSkeletonPanel("列表");
    readings = renderSkeletonPanel("技术与结构研判", true);
    chartPlaceholder = renderSkeletonPanel("图表");
    right = renderSkeletonPanel("条件");
    evidence = renderSkeletonPanel("证据");
  } else if (phase === WORKSPACE_PHASES.ERROR) {
    left = "";
    readings = renderErrorPanel();
    right = "";
    evidence = "";
  } else {
    // 旧载荷的列表里可能根本没有用户刚选的标的（新标的还没发布）：
    // 用 is-pending 标出「已收到选择、正在取数」，不给假 active。
    left = renderLeftList(payload, sel, requestedInstrument, options.instrumentOptions);
    readings = renderReadings(sel);
    right = renderConditionsPanel(payload, sel);
    evidence = renderEvidenceBand(sel);
  }

  if (options.instrumentOptions?.length && (phase === WORKSPACE_PHASES.LOADING || phase === WORKSPACE_PHASES.ERROR)) {
    left = renderLeftList(payload, sel, requestedInstrument, options.instrumentOptions);
  }

  // 2026-11-17：真实 API 不可用时回落到示例合同，必须在页面顶部明说，
  // 不得让用户把示例数据当真实行情（与「冷缓存不是市场结论」同源）。
  const degraded = Boolean(options.degraded);
  const degradeReason = options.degradeReason ? String(options.degradeReason) : "";
  const degradedBanner = degraded
    ? `<p class="tws-degraded-banner" role="status" data-ws-degraded="${escapeHtml(degradeReason || "unknown")}">接口尚未就绪${degradeReason ? `（${escapeHtml(degradeReason)}）` : ""}。</p>`
    : "";

  // 仅在「已展示内容」与「用户新选择」不一致时把新选择列为 pending，
  // 否则同一级别会被标成一边 active 一边 pending。
  const requestedHorizon = options.requested ? options.requested.horizon : null;
  const pendingHorizon =
    requestedHorizon && requestedHorizon !== sel.horizon ? requestedHorizon : null;

  // 同一机会重读时保留手动开合；匹配到新计划时按新内容重新决定默认状态。
  // 旧发布的计划只有 opportunity_version，没有 plan_id。
  const conditionScope = JSON.stringify([
    sel.market, sel.instrument?.instrument_id, sel.product, sel.horizon,
    sel.activeRow?.opportunity?.opportunity_id, sel.activeRow?.opportunity?.episode_id,
    sel.plan?.plan_id || sel.plan?.opportunity_version,
  ]);

  return `
    <div
      class="tws-root"
      data-ws-phase="${escapeHtml(phase)}"
      ${degraded ? 'data-ws-degraded="true"' : ""}
      aria-busy="${phase === WORKSPACE_PHASES.LOADING}">
      <header class="tws-header">
        <nav class="tws-instrument-bar" data-region="left-list" aria-label="自选标的">${left}</nav>
        ${renderHorizonSwitcher(sel, pendingHorizon)}
      </header>
      ${degradedBanner}
      ${renderNotices(sel.notices)}
      ${renderGapNotices(sel.gapNotices, sel.activeRow)}
      <div class="tws-grid">
        <section class="tws-panel" data-region="readings" aria-label="技术与结构研判">${readings}</section>
        <details class="tws-panel tws-conditions" data-region="conditions" data-ws-condition-fold="${escapeHtml(conditionScope)}"${sel.plan ? " open" : ""}>
          <summary><h2>交易条件与计划</h2>${sel.choices?.length > 1 ? ` · ${sel.choices.length} 个机会` : ""}</summary>
          ${right}
        </details>
        ${sel.instrument ? `<details class="tws-panel tws-conditions tws-history" data-ws-judgment-history>
          <summary><h2>历史判断与追踪</h2></summary>
          <div data-archive-body></div>
        </details>
        <details class="tws-panel tws-conditions tws-history" data-ws-history>
          <summary><h2>历史计划与预留</h2></summary>
          <div data-history-body></div>
        </details>` : ""}
        ${renderVixReference(options)}
        <details class="tws-panel tws-center" data-region="chart" data-ws-chart-fold>
          <summary>价格图与关键位</summary>
          <div data-ws-chart-body>${chartPlaceholder}</div>
        </details>
        <section class="tws-panel tws-evidence" data-region="evidence" aria-label="相关证据">${evidence}</section>
      </div>
    </div>`;
}
