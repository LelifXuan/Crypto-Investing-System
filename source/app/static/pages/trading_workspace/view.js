/**
 * 交易工作区骨架：布局渲染与 URL 状态纯函数（W1-C / P05.1）。
 *
 * 合同：trading-workspace-contract-v1（app/schemas/trading_workspace.py 冻结）。
 * 渲染输入是合同 payload（W1 阶段为 tests/fixtures/trading_workspace/
 * contract_v1_normal.json 的解析结果；真实 API 接入后保持同一形状）。
 *
 * 布局约定（docs/trading-workspace-p00-freeze-20261116.md 1.2）：
 *   左「自选与机会列表（含扫描）」、中「主图、结构与关键位」、
 *   右「本级别机会/计划（触发、失效、目标、期限、预算）」、
 *   下方「相关证据（资金与衍生品 / 资产专属背景 / 环境与事件）」。
 * 证据一级分组不超过 3 个；默认主图 1 个（G-U03）。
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

// ---------------------------------------------------------------------------
// 合同词表（与 app/schemas/trading_workspace.py 对齐，只读消费）
// ---------------------------------------------------------------------------

export const CONTRACT_VERSION = "trading-workspace-contract-v1";

export const MARKET_CRYPTO = "crypto";
export const MARKET_TRADITIONAL = "traditional";

const TRADITIONAL_CONTRACT_MARKETS = ["commodity", "equity"];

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
  return market === MARKET_TRADITIONAL ? "大宗／美股" : "CRYPTO";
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
  triggered: { label: "已触发", chip: "chip-info" },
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
//   refreshing 展示的是上一次成功载荷（LKG）、新请求在途：必须标注旧
//   stale      LKG 仍在，但最近一次刷新失败：保留旧结果，明确说失败
//   error      从未成功且失败：错误空态 + 重试，不填占位数值
// degraded（接口未就绪回落到结构示例）是**正交**标志，不并入相位：
// 「示例数据」与「加载中/旧快照」是两件事，不能互相覆盖。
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
 * 关键约束：有 LKG 时永远不退化成 loading/error 骨架 —— 旧结果保持可读。
 *
 * `seeded` 表示载荷来自**上一次挂载**的会话缓存（离页重开预热）：它尚未经
 * 本次实测，因此不能算 ready，按「旧结果 + 待重读」呈现。
 */
export function resolveWorkspacePhase({
  hasPayload = false,
  refreshing = false,
  refreshFailed = false,
  seeded = false,
} = {}) {
  if (!hasPayload) {
    return refreshFailed ? WORKSPACE_PHASES.ERROR : WORKSPACE_PHASES.LOADING;
  }
  if (refreshing) return WORKSPACE_PHASES.REFRESHING;
  if (refreshFailed) return WORKSPACE_PHASES.STALE;
  if (seeded) return WORKSPACE_PHASES.REFRESHING;
  return WORKSPACE_PHASES.READY;
}

/** 失败原因码到可见说明的映射。未知码如实回显原文，不猜结论。 */
const FAILURE_REASON_LABELS = {
  network: "网络不可达",
  http: "接口返回异常",
  payload: "响应格式无法解析",
  identity_mismatch: "响应与所选标的不一致",
  workspace_capability_unavailable: "工作区尚未就绪",
  traditional_calendar_not_integrated: "大宗／美股交易日历尚未接入",
  unknown: "未识别原因",
};

export function failureReasonLabel(code) {
  const raw = code ? String(code) : "";
  if (!raw) return "";
  return FAILURE_REASON_LABELS[raw] || raw;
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
  return text === null ? pendingValue(reason) : escapeHtml(text);
}

/** 合同时间是 UTC ISO 字符串：只做字符串整形，不做时区换算。 */
function formatUtc(iso) {
  const raw = decimalText(iso);
  if (raw === null) return null;
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.\d+)?(?:Z|\+00:00)$/.exec(raw);
  if (!match) return raw;
  return `${match[1]} ${match[2]} UTC`;
}

function timeCell(iso, missingReason) {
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
  return {
    market,
    horizon,
    horizonRequested: rawHorizon || null,
    instrument: (params.get("instrument") || "").trim() || null,
    product: (params.get("product") || "").trim() || null,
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
    contractVersion: data.contract_version || null,
    instruments: Array.isArray(data.instruments) ? data.instruments : [],
    series: Array.isArray(data.series) ? data.series : [],
    observations: Array.isArray(data.observations) ? data.observations : [],
    featureSets: Array.isArray(data.feature_sets) ? data.feature_sets : [],
    opportunities: Array.isArray(data.opportunities) ? data.opportunities : [],
    plans: Array.isArray(data.plans) ? data.plans : [],
    budgetPolicies: Array.isArray(data.budget_policies) ? data.budget_policies : [],
    publishedViews: Array.isArray(data.published_views) ? data.published_views : [],
  };
}

function instrumentMatchesMarket(instrument, market) {
  const contractMarket = instrument && instrument.market;
  if (market === MARKET_TRADITIONAL) {
    return TRADITIONAL_CONTRACT_MARKETS.includes(contractMarket);
  }
  return contractMarket === MARKET_CRYPTO;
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
      message: "大宗／美股标的尚未接入真实数据，覆盖后自动显示。",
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

  const plansByVersion = new Map();
  for (const plan of data.plans) {
    const key = decimalText(plan.opportunity_version);
    if (key && !plansByVersion.has(key)) plansByVersion.set(key, plan);
  }
  const plansByOpportunity = new Map();
  for (const [version, plan] of plansByVersion) {
    const opportunityId = opportunityIdFromVersion(version);
    if (opportunityId && !plansByOpportunity.has(opportunityId)) {
      plansByOpportunity.set(opportunityId, plan);
    }
  }

  const opportunityRows = data.opportunities
    .filter((item) => opportunityMatchesMarket(item, market))
    .map((opportunity) => {
      const plan = plansByOpportunity.get(opportunity.opportunity_id) || null;
      return {
        opportunity,
        plan,
        instrumentId: plan ? plan.execution_instrument_id : null,
      };
    });

  const horizonRows = opportunityRows.filter((row) => row.opportunity.primary_horizon === horizon);
  let activeRow = null;
  if (instrument) {
    activeRow = horizonRows.find((row) => row.instrumentId === instrument.instrument_id) || null;
  }
  if (!activeRow) {
    activeRow = horizonRows.find((row) => !row.instrumentId) || null;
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
  }
  const budgetPolicy = data.budgetPolicies.length ? data.budgetPolicies[0] : null;

  return {
    market,
    horizon,
    product,
    instrument,
    series,
    observations,
    opportunityRows,
    activeRow,
    plan: activeRow ? activeRow.plan : null,
    featureSet,
    featureSetNote,
    publishedView,
    budgetPolicy,
    hasInstruments: pageInstruments.length > 0,
    notices,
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
    hasInstruments: false,
    notices: [...((urlState && urlState.notices) || [])],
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

function renderOpportunityRow(row, selection) {
  const opportunity = row.opportunity || {};
  const stateMeta = OPPORTUNITY_STATE_META[opportunity.state] || {
    label: PENDING_TEXT,
    chip: "chip-neutral",
  };
  const directionMeta = DIRECTION_META[opportunity.direction] || null;
  const setupLabel = SETUP_LABELS[opportunity.setup] || opportunity.setup || PENDING_TEXT;
  const isActive =
    Boolean(selection.activeRow) && selection.activeRow.opportunity.opportunity_id === opportunity.opportunity_id;
  return `
    <button
      type="button"
      class="tws-list-item tws-opportunity-item${isActive ? " is-active" : ""}"
      data-ws-opportunity="${escapeHtml(opportunity.opportunity_id || "")}"
      data-ws-horizon="${escapeHtml(opportunity.primary_horizon || "")}"
      ${isActive ? 'aria-current="true"' : ""}>
      <span class="tws-list-item__title">${escapeHtml(opportunity.opportunity_id || PENDING_TEXT)}</span>
      <span class="tws-list-item__meta">
        ${directionMeta ? chip(directionMeta.label, directionMeta.chip) : ""}
        ${chip(stateMeta.label, stateMeta.chip)}
        ${chip(horizonLabel(opportunity.primary_horizon || ""), "chip-neutral")}
      </span>
      <span class="tws-list-item__meta">${escapeHtml(String(setupLabel))}</span>
    </button>`;
}

export function renderLeftList(payload, selection, pendingInstrument = null) {
  const data = normalizePayload(payload);
  const selectedId = selection.instrument ? selection.instrument.instrument_id : null;
  const instrumentButtons = data.instruments
    .filter((item) => instrumentMatchesMarket(item, selection.market))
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

  const rows = selection.opportunityRows || [];
  const opportunityItems = rows.length
    ? rows.map((row) => renderOpportunityRow(row, selection)).join("")
    : `
      <div class="tws-empty">
        <p>当前市场暂无已发布机会。</p>
        <p class="tws-empty-hint">新机会发布后会出现在此列表，并可一键定位到对应级别。</p>
      </div>`;

  const instrumentSection = instrumentButtons
    ? `<div class="tws-list-group"><h3>标的</h3>${instrumentButtons}</div>`
    : `
      <div class="tws-list-group">
        <h3>标的</h3>
        <div class="tws-empty">
          <p>${selection.market === MARKET_TRADITIONAL ? "大宗／美股标的尚未接入真实数据。" : "尚未接入可选标的。"}</p>
          <p class="tws-empty-hint">数据接入后将在此显示自选与执行产品身份。</p>
        </div>
      </div>`;

  return `
    ${sectionHead("自选与机会列表", "扫描与详情引用同一发布结果；选择后同步 URL 状态。")}
    ${instrumentSection}
    <div class="tws-list-group">
      <h3>机会（含扫描）</h3>
      ${opportunityItems}
    </div>`;
}

export function renderChartPanel(payload, selection) {
  const series = selection.series || [];
  const seriesCaption = series.length
    ? series
        .map((item) =>
          [item.bar_interval, item.price_basis, item.volume_unit, item.provider]
            .filter(Boolean)
            .join(" · "),
        )
        .join("；")
    : "未登记行情序列";
  const instrumentCaption = selection.instrument
    ? `标的身份：${[selection.instrument.instrument_id, selection.instrument.product, selection.instrument.calendar_id]
        .filter(Boolean)
        .join(" · ")}`
    : "标的身份：未选择";
  const plan = selection.plan;

  const levelRows = [];
  if (plan) {
    levelRows.push(factRow("入场区间下沿", decimalOrPending(plan.entry_zone_low, "计划未提供入场区间下沿")));
    levelRows.push(factRow("入场区间上沿", decimalOrPending(plan.entry_zone_high, "计划未提供入场区间上沿")));
    levelRows.push(factRow("保护止损", decimalOrPending(plan.protective_stop, "计划未提供保护止损")));
    const targets = Array.isArray(plan.targets) ? plan.targets : [];
    if (targets.length) {
      levelRows.push(
        factRow("目标", targets.map((value) => `<span class="tws-mono">${escapeHtml(String(value))}</span>`).join("、")),
      );
    } else {
      levelRows.push(factRow("目标", pendingValue("计划未提供目标价位")));
    }
  }
  const invalidation = (selection.activeRow && selection.activeRow.opportunity.invalidation) || null;
  if (invalidation && typeof invalidation === "object") {
    for (const [key, value] of Object.entries(invalidation)) {
      levelRows.push(
        factRow(
          CONDITION_LABELS[key] || key,
          decimalOrPending(value, "该失效条件价位缺失"),
        ),
      );
    }
  }

  const levelBlock = levelRows.length
    ? `<dl class="tws-facts">${levelRows.join("")}</dl>`
    : `
      <div class="tws-empty">
        <p>当前级别暂无已发布价位。</p>
        <p class="tws-empty-hint">计划发布后，入场区间、保护止损与目标将显示在此。</p>
      </div>`;

  return `
    ${sectionHead("主图 · 结构与关键位", "默认主图 1 个；图表数据接入后在此绘制。")}
    <div class="tws-chart-slot" data-ws-chart-slot>
      <div class="tws-empty tws-empty--stage">
        <p>主图数据源${UNAVAILABLE_TEXT}，暂无 K 线、结构与指标曲线可显示。</p>
        <p class="tws-empty-hint">当前骨架只渲染已发布合同内容，不显示示意价格。数据接入后将在此显示所选级别的主图。</p>
      </div>
    </div>
    <div class="tws-levels">
      <h3>关键价位</h3>
      ${levelBlock}
    </div>
    <p class="tws-caption">序列身份：${escapeHtml(seriesCaption)}</p>
    <p class="tws-caption">${escapeHtml(instrumentCaption)}</p>`;
}

export function renderConditionsPanel(payload, selection) {
  const row = selection.activeRow;
  const opportunity = row ? row.opportunity : null;
  const plan = selection.plan;

  let opportunityBlock;
  if (opportunity) {
    const stateMeta = OPPORTUNITY_STATE_META[opportunity.state] || {
      label: PENDING_TEXT,
      chip: "chip-neutral",
    };
    const directionMeta = DIRECTION_META[opportunity.direction] || null;
    const setupLabel = SETUP_LABELS[opportunity.setup] || opportunity.setup || PENDING_TEXT;
    const trigger = opportunity.trigger && typeof opportunity.trigger === "object" ? opportunity.trigger : {};
    const invalidation =
      opportunity.invalidation && typeof opportunity.invalidation === "object" ? opportunity.invalidation : {};
    const triggerRows = Object.entries(trigger)
      .map(([key, value]) =>
        factRow(CONDITION_LABELS[key] || key, decimalOrPending(value, "该触发条件价位缺失")),
      )
      .join("");
    const invalidationRows = Object.entries(invalidation)
      .map(([key, value]) =>
        factRow(CONDITION_LABELS[key] || key, decimalOrPending(value, "该失效条件价位缺失")),
      )
      .join("");
    const blocked = Array.isArray(opportunity.blocked_reasons) ? opportunity.blocked_reasons : [];
    const blockedHtml = blocked.length
      ? `<ul class="tws-inline-list">${blocked
          .map((reason) => `<li>${escapeHtml(String(reason))}</li>`)
          .join("")}</ul>`
      : '<span class="tws-caption">无附加限制</span>';

    opportunityBlock = `
      <div class="tws-opportunity">
        <div class="tws-opportunity__head">
          <span class="tws-mono">${escapeHtml(opportunity.opportunity_id || PENDING_TEXT)}</span>
          ${directionMeta ? chip(directionMeta.label, directionMeta.chip) : ""}
          ${chip(stateMeta.label, stateMeta.chip)}
          ${chip(String(setupLabel), "chip-neutral")}
        </div>
        <p class="tws-caption">事件标识 <span class="tws-mono">${escapeHtml(opportunity.episode_id || PENDING_TEXT)}</span>；重复尝试归同一事件，不改写市场失效。</p>
        <h3>触发条件</h3>
        <dl class="tws-facts">${triggerRows || `<div class="tws-fact-row"><dt>条件</dt><dd>${pendingValue("未提供触发条件")}</dd></div>`}</dl>
        <h3>失效条件</h3>
        <dl class="tws-facts">${invalidationRows || `<div class="tws-fact-row"><dt>条件</dt><dd>${pendingValue("未提供失效条件")}</dd></div>`}</dl>
        <dl class="tws-facts">
          ${factRow("有效期至", timeCell(opportunity.expires_at, "未提供有效期"))}
          ${factRow("独立限制", blockedHtml)}
        </dl>
      </div>`;
  } else {
    opportunityBlock = `
      <div class="tws-empty">
        <p>当前级别暂无已发布机会。</p>
        <p class="tws-empty-hint">可切换交易级别查看其他机会，或等待新发布。</p>
      </div>`;
  }

  let planBlock;
  if (plan) {
    const targets = Array.isArray(plan.targets) ? plan.targets : [];
    const targetsHtml = targets.length
      ? targets.map((value) => `<span class="tws-mono">${escapeHtml(String(value))}</span>`).join("、")
      : pendingValue("计划未提供目标价位");
    planBlock = `
      <h3>计划</h3>
      <dl class="tws-facts">
        ${factRow("执行标的", `<span class="tws-mono">${escapeHtml(plan.execution_instrument_id || PENDING_TEXT)}</span>`)}
        ${factRow("入场区间", `${decimalOrPending(plan.entry_zone_low, "缺入场区间下沿")} 至 ${decimalOrPending(plan.entry_zone_high, "缺入场区间上沿")}`)}
        ${factRow("保护止损", decimalOrPending(plan.protective_stop, "缺保护止损"))}
        ${factRow("目标", targetsHtml)}
        ${factRow("期限", timeCell(plan.deadline, "未提供期限"))}
        ${factRow("风险策略", `<span class="tws-mono">${escapeHtml(plan.risk_policy_id || PENDING_TEXT)}</span>`)}
        ${factRow("研究标记", plan.research_only ? "research_only：候选基线，不是已校准交易参数" : "非 research_only")}
      </dl>`;
  } else {
    planBlock = `
      <h3>计划</h3>
      <div class="tws-empty">
        <p>当前机会暂无已发布计划。</p>
        <p class="tws-empty-hint">条件满足不等于已成交；计划发布后在此显示执行参考。</p>
      </div>`;
  }

  const budget = selection.budgetPolicy;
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
      <p class="tws-caption">待定参数未确定前不构成交易参数；不读取账户也可研究。</p>`;
  } else {
    budgetBlock = `
      <h3>预算与限制</h3>
      <div class="tws-empty">
        <p>尚未接入预算政策。</p>
        <p class="tws-empty-hint">政策发布后在此显示已确认比例与待定参数。</p>
      </div>`;
  }

  return `
    ${sectionHead("本级别机会与计划", "触发、失效、目标、期限、预算只反映当前所选级别。")}
    ${opportunityBlock}
    ${planBlock}
    ${budgetBlock}`;
}

function renderEvidenceGroup(title, bodyHtml) {
  return `
    <div class="tws-evidence-group">
      <h3>${escapeHtml(title)}</h3>
      ${bodyHtml}
    </div>`;
}

function renderFeatureBlock(featureSet, note = "") {
  if (!featureSet) {
    return `
      <div class="tws-empty">
        <p>尚未接入特征指标。</p>
        <p class="tws-empty-hint">${escapeHtml(note || "特征集发布后在此显示取值、可用态与版本。")}</p>
      </div>`;
  }
  const features = featureSet.features && typeof featureSet.features === "object" ? featureSet.features : {};
  const availability = featureSet.availability && typeof featureSet.availability === "object" ? featureSet.availability : {};
  const rows = Object.entries(features)
    .map(([key, value]) =>
      factRow(
        key,
        `<span class="tws-mono">${escapeHtml(decimalText(value) ?? PENDING_TEXT)}</span> ${availabilityChip(availability[key])}`,
      ),
    )
    .join("");
  return `
    <dl class="tws-facts">${rows || `<div class="tws-fact-row"><dt>特征</dt><dd>${pendingValue("特征集为空")}</dd></div>`}</dl>
    <p class="tws-caption">公式版本 ${escapeHtml(featureSet.formula_version || PENDING_TEXT)}；配置版本 ${escapeHtml(featureSet.profile_version || PENDING_TEXT)}；输入哈希 <span class="tws-mono">${escapeHtml(featureSet.input_hash || PENDING_TEXT)}</span></p>
    <p class="tws-caption">事实时刻 ${timeCell(featureSet.as_of, "缺 as_of")}</p>`;
}

function renderObservationBlock(observations) {
  const items = observations || [];
  if (!items.length) {
    return `
      <div class="tws-empty">
        <p>尚无可展示观测事实。</p>
        <p class="tws-empty-hint">观测须带可知时间三元组；缺值不以零代替。</p>
      </div>`;
  }
  return `
    <ul class="tws-evidence-list">
      ${items
        .map((item) => {
          const quality = item.quality === "ok" ? "正常" : escapeHtml(String(item.quality || PENDING_TEXT));
          return `
          <li class="tws-evidence-item">
            <div class="tws-evidence-item__head">
              <span class="tws-mono">${escapeHtml(item.scope || PENDING_TEXT)}</span>
              ${availabilityChip(item.quality === "missing" ? "missing" : "ready")}
            </div>
            <p class="tws-evidence-item__value">
              <span class="tws-mono">${escapeHtml(decimalText(item.value) ?? PENDING_TEXT)}</span>
              ${escapeHtml(item.unit || "")}
            </p>
            <p class="tws-caption">事实时刻 ${timeCell(item.event_time, "缺事实时刻")}；首次可知 ${timeCell(item.available_at, "缺可知时刻")}；收到 ${timeCell(item.received_at, "缺收到时刻")}</p>
            <p class="tws-caption">来源版本 ${escapeHtml(item.source_revision || PENDING_TEXT)}；质量 ${quality}</p>
          </li>`;
        })
        .join("")}
    </ul>`;
}

function renderProvenance(publishedView, contractVersion) {
  if (!publishedView) {
    // 没有属于当前行的发布视图时不摆假身份：快照、时间、来源都不填占位数值。
    return `
    <div class="tws-provenance">
      <h3>发布版本与来源</h3>
      <div class="tws-empty">
        <p>当前标的与级别没有已发布快照。</p>
        <p class="tws-empty-hint">不借用其他标的或级别的快照身份；发布后在此显示版本与来源。</p>
      </div>
      <p class="tws-caption">合同版本 <span class="tws-mono">${escapeHtml(contractVersion || PENDING_TEXT)}</span></p>
    </div>`;
  }
  const view = publishedView;
  const refs = Array.isArray(view.source_refs) ? view.source_refs : [];
  return `
    <div class="tws-provenance">
      <h3>发布版本与来源</h3>
      <dl class="tws-facts">
        ${factRow("快照身份", `<span class="tws-mono">${escapeHtml(view.snapshot_id || PENDING_TEXT)}</span>`)}
        ${factRow("发布时间", timeCell(view.as_of, "缺发布时间"))}
        ${factRow("系统可用态", availabilityChip(view.system_availability))}
        ${factRow("来源引用", refs.length
          ? `<span class="tws-mono">${refs.map((ref) => escapeHtml(String(ref))).join("、")}</span>`
          : pendingValue("未提供来源引用"))}
        ${factRow("合同版本", `<span class="tws-mono">${escapeHtml(view.contract_version || contractVersion || PENDING_TEXT)}</span>`)}
      </dl>
      <p class="tws-caption">旧快照保留身份与来源，可回放；可用态不参与多空方向。</p>
    </div>`;
}

export function renderEvidenceBand(payload, selection) {
  const data = normalizePayload(payload);
  const fundingGroup = renderEvidenceGroup(
    "资金与衍生品",
    `
      <div class="tws-empty">
        <p>尚未接入可展示证据。</p>
        <p class="tws-empty-hint">资金费率、持仓与衍生品数据接入后在此显示，原始值按需展开。</p>
      </div>`,
  );
  const assetGroup = renderEvidenceGroup(
    "资产专属背景",
    `${renderFeatureBlock(selection.featureSet, selection.featureSetNote)}${renderObservationBlock(selection.observations)}`,
  );
  const eventsGroup = renderEvidenceGroup(
    "环境与事件",
    `
      <div class="tws-empty">
        <p>尚未接入可展示证据。</p>
        <p class="tws-empty-hint">环境与事件时间线接入后在此显示，事件不与价格证据混算。</p>
      </div>`,
  );
  return `
    ${sectionHead("相关证据", "证据一级分组固定三组；按所选标的过滤，不替代市场方向。")}
    <div class="tws-evidence-grid">
      ${fundingGroup}
      ${assetGroup}
      ${eventsGroup}
    </div>
    ${renderProvenance(selection.publishedView, data.contractVersion)}`;
}

// ---------------------------------------------------------------------------
// 骨架装配
// ---------------------------------------------------------------------------

function renderSkeletonPanel(title) {
  return `
    <div class="tws-skeleton" role="status" aria-label="${escapeHtml(title)}数据准备中">
      <div class="tws-skeleton-row tws-skeleton-row--head"></div>
      <div class="tws-skeleton-row"></div>
      <div class="tws-skeleton-row"></div>
      <div class="tws-skeleton-row tws-skeleton-row--short"></div>
      <p class="tws-caption">${escapeHtml(title)}数据准备中。</p>
    </div>`;
}

function renderErrorPanel(title) {
  return `
    <div class="tws-empty">
      <p>${escapeHtml(title)}数据未能加载。</p>
      <p class="tws-empty-hint">骨架与空态保持就绪；可稍后重试或等待数据接入。</p>
    </div>`;
}

/**
 * 旧快照（LKG）水印：切换标的后、新数据到达前，或刷新失败时，展示上一份
 * 成功结果。文案只说「这是旧结果」，不带多空方向，也不冒充当前行情。
 */
function renderStaleBanner(phase, shown, requested, options = {}) {
  const isRefreshing = phase === WORKSPACE_PHASES.REFRESHING;
  const reasonLabel = failureReasonLabel(options.failureReason);
  // 已展示内容自己的身份（不是用户此刻点选的身份）。
  const shownInstrument = shown && shown.instrument ? shown.instrument.instrument_id : "";
  const shownHorizon = shown ? horizonLabel(shown.horizon) : "";
  const wantedInstrument = requested && requested.instrument ? String(requested.instrument) : "";
  const wantedHorizon = requested && requested.horizon ? horizonLabel(requested.horizon) : "";
  const switchedInstrument = Boolean(wantedInstrument && shownInstrument && wantedInstrument !== shownInstrument);
  const switchedHorizon = Boolean(wantedHorizon && shownHorizon && wantedHorizon !== shownHorizon);
  // 身份漂移时必须点名「正在展示谁、你想看谁」，否则用户会把旧标的区间
  // 读成新标的（G-U02）。主语必须是**已展示**的身份。
  const wantedParts = [];
  if (switchedInstrument) wantedParts.push(`标的 ${wantedInstrument}`);
  if (switchedHorizon) wantedParts.push(`级别 ${wantedHorizon}`);
  const identityNote = wantedParts.length
    ? `下列内容仍属于${shownInstrument ? ` ${shownInstrument}` : ""}${switchedHorizon ? ` ${shownHorizon}` : ""}；${wantedParts.join("、")} 的结果到达后自动替换。`
    : isRefreshing
      ? "新数据到达后自动替换，无需重复点击。"
      : "已保留上次成功结果，可稍后重试。";
  const headline = isRefreshing
    ? "正在读取新数据"
    : `刷新未完成${reasonLabel ? `（${reasonLabel}）` : ""}`;
  return `
    <p
      class="tws-lkg-banner${isRefreshing ? " is-refreshing" : ""}"
      role="status"
      data-ws-lkg="${escapeHtml(isRefreshing ? "refreshing" : "stale")}">
      <span class="tws-lkg-banner__title">${escapeHtml(headline)}</span>
      <span class="tws-lkg-banner__detail">${escapeHtml(identityNote)}</span>
    </p>`;
}

/**
 * 骨架装配。phase 取值：loading / ready / refreshing / stale / error。
 * 五种 phase 共享同一区域骨架（结构稳定，避免 CLS），只替换区域内容。
 *
 * 冷态不空白（AGENTS §十一.3）：loading 相位也输出四个 data-region，
 * 用区域化骨架而不是通用 loading 壳，实例检查不会判定为「仍在加载」。
 * LKG 相位（refreshing/stale）渲染的是真实旧载荷 —— 失败不清空可读结果。
 */
export function renderWorkspaceShell(payload, selection, options = {}) {
  const requested = options.phase;
  const phase =
    typeof requested === "string" && Object.values(WORKSPACE_PHASES).includes(requested)
      ? requested
      : WORKSPACE_PHASES.READY;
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
  const contextLine = [
    marketLabel(sel.market),
    horizonLabel(sel.horizon),
    sel.instrument ? sel.instrument.instrument_id : "未选择标的",
    sel.product ? sel.product : "未选择产品",
  ].join(" · ");

  let left;
  let center;
  let right;
  let evidence;
  if (phase === WORKSPACE_PHASES.LOADING) {
    left = renderSkeletonPanel("列表");
    center = renderSkeletonPanel("图表");
    right = renderSkeletonPanel("条件");
    evidence = renderSkeletonPanel("证据");
  } else if (phase === WORKSPACE_PHASES.ERROR) {
    left = renderErrorPanel("列表");
    center = renderErrorPanel("图表");
    right = renderErrorPanel("条件");
    evidence = renderErrorPanel("证据");
  } else {
    // 旧载荷的列表里可能根本没有用户刚选的标的（新标的还没发布）：
    // 用 is-pending 标出「已收到选择、正在取数」，不给假 active。
    const requestedInstrument = options.requested ? options.requested.instrument : null;
    left = renderLeftList(payload, sel, requestedInstrument);
    center = renderChartPanel(payload, sel);
    right = renderConditionsPanel(payload, sel);
    evidence = renderEvidenceBand(payload, sel);
  }

  const retryButton =
    phase === WORKSPACE_PHASES.ERROR || phase === WORKSPACE_PHASES.STALE
      ? '<button type="button" class="tws-retry" data-ws-retry>重新加载</button>'
      : "";

  // 2026-11-17：真实 API 不可用时回落到示例合同，必须在页面顶部明说，
  // 不得让用户把示例数据当真实行情（与「冷缓存不是市场结论」同源）。
  const degraded = Boolean(options.degraded);
  const degradeReason = options.degradeReason ? String(options.degradeReason) : "";
  const degradedBanner = degraded
    ? `<p class="tws-degraded-banner" role="status" data-ws-degraded="${escapeHtml(degradeReason || "unknown")}">接口尚未就绪${degradeReason ? `（${escapeHtml(degradeReason)}）` : ""}；下列为结构示例，不代表当前市场行情。</p>`
    : "";

  const staleBanner =
    phase === WORKSPACE_PHASES.REFRESHING || phase === WORKSPACE_PHASES.STALE
      ? renderStaleBanner(phase, sel, options.requested, options)
      : "";
  // 仅在「已展示内容」与「用户新选择」不一致时把新选择列为 pending，
  // 否则同一级别会被标成一边 active 一边 pending。
  const requestedHorizon = options.requested ? options.requested.horizon : null;
  const pendingHorizon =
    requestedHorizon && requestedHorizon !== sel.horizon ? requestedHorizon : null;

  return `
    <div
      class="tws-root"
      data-ws-phase="${escapeHtml(phase)}"
      ${degraded ? 'data-ws-degraded="true"' : ""}
      ${phase === WORKSPACE_PHASES.REFRESHING || phase === WORKSPACE_PHASES.STALE ? 'data-ws-lkg="true"' : ""}>
      <header class="tws-header">
        <div class="tws-header__text">
          <p class="eyebrow">TRADING WORKSPACE</p>
          <p class="tws-context-line">${escapeHtml(contextLine)}</p>
        </div>
        ${renderHorizonSwitcher(sel, pendingHorizon)}
        ${retryButton}
      </header>
      ${degradedBanner}
      ${staleBanner}
      ${renderNotices(sel.notices)}
      <div class="tws-grid">
        <aside class="tws-panel tws-left" data-region="left-list" aria-label="自选与机会列表">${left}</aside>
        <section class="tws-panel tws-center" data-region="chart" aria-label="主图与关键位">${center}</section>
        <aside class="tws-panel tws-right" data-region="conditions" aria-label="本级别机会与计划">${right}</aside>
        <section class="tws-panel tws-evidence" data-region="evidence" aria-label="相关证据">${evidence}</section>
      </div>
    </div>`;
}
