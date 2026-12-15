/**
 * J1 信号记录与复盘（C67「零手填复盘」）：纯函数模型（无 DOM、无数值化）。
 *
 * 为什么单独成模块（与 plan_controls.js 同一分工）：
 * - `view.js` 只负责把已经翻译好的事实画成 HTML，不再解析合同里的 JSON
 *   字符串，也不做任何十进制数值化改写（合同价格/数量是定点字符串）；
 * - `index.js` 只负责取数与生命周期；
 * - 本模块承担"后端事实 -> 可读业务词表"的映射，Node 可直接导入做行为校验。
 *
 * 三条硬约束（来自 C67，不是可选优化）：
 * 1. **零手填**：本模块只消费后端已冻结/已落库的字段；缺字段给稳定原因码，
 *    不生成任何需要用户输入或补猜的默认值。
 * 2. **未知不是零**：`sizing_json.complete=false` / `cost_assumptions_json.complete=false`
 *    一律明说"未冻结"，绝不据此推算净收益；`tracked.availability=unavailable`
 *    一律明说"跟踪状态未知"，不能当作"没有结果事实"。
 * 3. **歧义不是胜利**：`path_ambiguous` 是独立结论（同一根 K 线同时跨过止损与
 *    目标，先后顺序不可知），它既不进"到达目标"的计数，也不进"触及止损"的
 *    计数；任何把这它读成胜负的展示都是编造顺序。
 */

function text(value) {
  if (value === null || value === undefined) return null;
  const raw = String(value);
  return raw === "" ? null : raw;
}

/** 合同时间是 UTC ISO 字符串：只做字符串整形，不做时区换算、不构造 Date。 */
export function formatMoment(iso) {
  const raw = text(iso);
  if (raw === null) return null;
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.\d+)?(?:Z|\+00:00)$/.exec(raw);
  if (!match) return raw;
  return `${match[1]} ${match[2]} UTC`;
}

/** 解析后端以 TEXT 存/传的 JSON 对象；坏 JSON 视为"缺字段"，不猜内容。 */
export function parseJsonObject(raw) {
  if (raw && typeof raw === "object" && !Array.isArray(raw)) return raw;
  const source = text(raw);
  if (source === null) return null;
  try {
    const parsed = JSON.parse(source);
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) return parsed;
    return null;
  } catch {
    return null;
  }
}

/** 解析 JSON 数组；坏 JSON 或非数组一律 null（调用方据此显示"未冻结"）。 */
export function parseJsonArray(raw) {
  if (Array.isArray(raw)) return raw;
  const source = text(raw);
  if (source === null) return null;
  try {
    const parsed = JSON.parse(source);
    return Array.isArray(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

// ---------------------------------------------------------------------------
// 词表：方向 / 修订性质 / 追踪结论 / 追踪状态
// ---------------------------------------------------------------------------

export const JUDGMENT_DIRECTION_LABELS = {
  long: "做多",
  short: "做空",
};

/** 形态（setup）与判断状态（state）的业务表达；未登记的值回退原文不隐藏。 */
export const JUDGMENT_SETUP_LABELS = {
  breakout_retest: "突破回踩",
  trend_pullback: "趋势回调",
};

export const JUDGMENT_STATE_LABELS = {
  watching: "观察中",
  armed: "等待触发",
  triggered: "已触发",
  expired: "已到期",
  invalidated: "已失效",
  closed: "已结束",
  blocked: "受阻",
};

/** 规则/口径版本号的业务表达（机器版本号留后台，前台只说是什么口径）。 */
export const JUDGMENT_VERSION_LABELS = {
  "trading-workspace-setups-v1": "机会规则 v1",
  "trading-workspace-lifecycle-v1": "生命周期口径 v1",
  "trading-workspace-projection-v1": "发布投影 v1",
  "trading-workspace-projection-v2": "发布投影 v2",
  "trading-workspace-projection-v3": "发布投影 v3",
  "trading-workspace-timeline-v1": "期限口径 v1",
};

export function judgmentSetupLabel(value) {
  const raw = String(value || "").trim();
  if (!raw) return "";
  return JUDGMENT_SETUP_LABELS[raw] || raw;
}

export function judgmentStateLabel(value) {
  const raw = String(value || "").trim();
  if (!raw) return "";
  return JUDGMENT_STATE_LABELS[raw] || raw;
}

export function judgmentVersionLabel(value) {
  const raw = String(value || "").trim();
  if (!raw) return "";
  return JUDGMENT_VERSION_LABELS[raw] || raw;
}

/**
 * 追踪事实列表默认只展示最近 N 条，其余折叠。
 * 页面高度守卫：一条长追踪历史（200 根 K 线 = 200 条事实）铺开会把整页拉到
 * 数万像素——历史上已经发生过一次同类回退（33,000px 压到 2,300px）。
 */
export const JUDGMENT_EVENT_PREVIEW_LIMIT = 5;

/**
 * 修订性质。`substantive` 表示条件真的变了（旧版条件不能套到新版结论上）；
 * `republished` 表示条件没变、只是新快照重发。两者都不是"市场又给了一次机会"。
 */
export const REVISION_KIND_META = {
  initial: {
    label: "首版",
    tone: "chip-neutral",
    note: "该机会第一次留存的判断。",
  },
  substantive: {
    label: "实质修订",
    tone: "chip-info",
    note: "冻结记录有修订。请对照哪些条件发生了变化，分别核对各自结果。",
  },
  republished: {
    label: "同条件重发",
    tone: "chip-neutral",
    note: "条件未变，只是随新快照重发；结论仍按各自版本分别记录。",
  },
};

export function describeRevisionKind(kind) {
  const raw = text(kind);
  const meta = raw ? REVISION_KIND_META[raw] : null;
  return {
    code: raw,
    label: meta ? meta.label : "版本性质未登记",
    tone: meta ? meta.tone : "chip-neutral",
    note: meta ? meta.note : "该修订性质没有登记说明；条件请以下方冻结字段为准。",
  };
}

/**
 * 追踪事实词表（与 publication.JUDGMENT_TRACK_KINDS 一一对应）。
 *
 * `outcome` 只用于分类展示，不参与任何"胜率/盈亏"推算：
 *   progress  过程事实（进入触发区）
 *   target    到达目标
 *   stop      触及止损
 *   ambiguous 路径歧义（独立结论，不可读作胜负）
 *   no_trade  未成交类结局（失效/到期）
 *   open_end  观察窗口用尽（没有结局，不是失败）
 *
 * 颜色一律用中性/信息色：不能用多空方向色，也不能用涨跌色表达"输赢"。
 */
export const TRACK_KIND_META = {
  triggered: {
    label: "进入触发区",
    tone: "chip-info",
    outcome: "progress",
  },
  expired_no_trigger: {
    label: "到期未触发",
    tone: "chip-neutral",
    outcome: "no_trade",
  },
  invalidated: {
    label: "触发前失效",
    tone: "chip-neutral",
    outcome: "no_trade",
  },
  target_hit: {
    label: "到达目标",
    tone: "chip-info",
    outcome: "target",
  },
  stop_hit: {
    label: "触及止损",
    tone: "chip-neutral",
    outcome: "stop",
  },
  path_ambiguous: {
    label: "路径歧义",
    tone: "chip-warning",
    outcome: "ambiguous",
  },
  observation_exhausted: {
    label: "观察窗口用尽",
    tone: "chip-neutral",
    outcome: "open_end",
  },
};

export function describeTrackKind(kind) {
  const raw = text(kind);
  const meta = raw ? TRACK_KIND_META[raw] : null;
  return {
    code: raw,
    label: meta ? meta.label : "结论性质未登记",
    tone: meta ? meta.tone : "chip-neutral",
    outcome: meta ? meta.outcome : "unknown",
  };
}

/**
 * 追踪游标状态。`paused` 是"缺少可判定输入"，与"还在等"（idle）完全不同：
 * 它不是在等行情，而是这条判断永远无法被确认触发。
 */
export const TRACKING_STATUS_META = {
  pending: {
    label: "尚未读取 K 线",
    tone: "chip-neutral",
    note: "追踪游标已建立，后台还没有读过任何已闭合 K 线。",
  },
  idle: {
    label: "已读取，等待结论",
    tone: "chip-info",
    note: "后台已核对部分收盘数据，尚无终止结论。进度以最后核对时间为准。",
  },
  running: {
    label: "正在推进",
    tone: "chip-info",
    note: "后台正在按已闭合 K 线推进这条判断。",
  },
  terminal: {
    label: "已出结论",
    tone: "chip-neutral",
    note: "该判断已到终态，不再继续追踪。",
  },
  paused: {
    label: "已暂停",
    tone: "chip-warning",
    note: "",
  },
};

export function describeTrackingStatus(status) {
  const raw = text(status);
  const meta = raw ? TRACKING_STATUS_META[raw] : null;
  return {
    code: raw,
    label: meta ? meta.label : "状态未登记",
    tone: meta ? meta.tone : "chip-neutral",
    note: meta ? meta.note : "该追踪状态没有登记说明，请以下方追踪事实为准。",
  };
}

/**
 * 暂停原因：与后端 `JudgmentTracker.track_judgment` 的判据一致（冻结时没有
 * 入场区，或方向不是多/空）。这里只**复述机制**，不新增推断：判据不完全满足
 * 时给通用文案，不猜一个"大概是这样"的原因。
 */
export function describePausedReason(judgment) {
  const trigger = parseJsonObject(judgment && judgment.trigger_json);
  const direction = text(judgment && judgment.direction);
  const hasZone = Boolean(
    trigger && trigger.entry_zone_low !== undefined && trigger.entry_zone_high !== undefined,
  );
  const hasDirection = direction === "long" || direction === "short";
  if (!hasZone) {
    return {
      code: "entry_zone_not_frozen",
      text: "冻结时没有可判定的入场区，触发过程无法确认，因此暂停追踪。这不是市场结论，也不是没有结果。",
    };
  }
  if (!hasDirection) {
    return {
      code: "direction_unknown",
      text: "冻结的方向不是多/空，触发判定不可用，因此暂停追踪。这不是市场结论。",
    };
  }
  return {
    code: "unknown",
    text: "该判断的追踪已暂停：缺少可判定的冻结条件，系统不猜结局。",
  };
}

// ---------------------------------------------------------------------------
// 未知原因码（后端 JUDGMENT_UNKNOWN_REASONS 的稳定码）
// ---------------------------------------------------------------------------

export const JUDGMENT_UNKNOWN_REASON_TEXT = {
  targets_unknown: "冻结时没有可核验的目标价位（几何确知无目标或未提供）。",
  expiry_unknown: "该级别没有登记期限参数，且发布体未给到期时刻。",
  sizing_unknown: "缺风险预算/杠杆/数量口径，因此不写数量与金额。",
  costs_unknown: "缺可核验的费用模型（费率/最低费用）。",
  slippage_unknown: "缺滑点假设，因此不输出净收益。",
};

/** 未登记的原因码一律给保守通用文案，不把机器码原样显示给用户。 */
export const JUDGMENT_UNKNOWN_REASON_FALLBACK = "该字段在冻结时未知，系统没有补默认值。";

export function unknownReasonText(code) {
  const raw = text(code);
  if (raw === null) return JUDGMENT_UNKNOWN_REASON_FALLBACK;
  return JUDGMENT_UNKNOWN_REASON_TEXT[raw] || JUDGMENT_UNKNOWN_REASON_FALLBACK;
}

// ---------------------------------------------------------------------------
// 数量 / 成本口径：缺就是缺，绝不据此推算金额
// ---------------------------------------------------------------------------

const SIZING_ROWS = [
  ["quantity", "数量"],
  ["leverage", "杠杆"],
  ["risk_budget", "风险预算"],
  ["margin", "保证金"],
];

const COST_ROWS = [
  ["fee_rate_per_side", "单边费率"],
  ["min_fee_per_order", "单笔最低费用"],
  ["entry_slippage_rate", "入场滑点"],
  ["exit_slippage_rate", "出场滑点"],
];

function frozenRows(source, spec) {
  if (!source) return [];
  const rows = [];
  for (const [key, label] of spec) {
    const value = text(source[key]);
    if (value !== null) rows.push({ key, label, value });
  }
  return rows;
}

function reasonList(source) {
  if (!source) return [];
  const raw = source.blocked_reasons;
  return (Array.isArray(raw) ? raw : [])
    .map((item) => text(item))
    .filter(Boolean)
    .map((code) => ({ code, text: unknownReasonText(code) }));
}

/**
 * 数量/成本口径的**冻结状态**。
 *
 * `complete` 不是 `true` 一律按"未冻结"处理（包含字段缺失、坏 JSON、老库 NULL）：
 * 缺口径时任何净收益/收益率都是编造的，本模块不产出，也不让调用方有机会算。
 */
export function describeFrozenAssumptions(judgment) {
  const sizing = parseJsonObject(judgment && judgment.sizing_json);
  const costs = parseJsonObject(judgment && judgment.cost_assumptions_json);
  const sizingComplete = Boolean(sizing && sizing.complete === true);
  const costsComplete = Boolean(costs && costs.complete === true);
  return {
    hasSizingColumn: Boolean(sizing),
    hasCostColumn: Boolean(costs),
    sizingComplete,
    costsComplete,
    // 两者都缺失（老库/升级前留存）：给"尚未冻结"，而不是"零成本"。
    missingColumns: !sizing && !costs,
    frozen: sizingComplete && costsComplete,
    sizingRows: sizingComplete ? frozenRows(sizing, SIZING_ROWS) : [],
    costRows: costsComplete ? frozenRows(costs, COST_ROWS) : [],
    sizingBlockers: reasonList(sizing),
    costBlockers: reasonList(costs),
    costSource: text(costs && costs.source),
    policyVersion: text(sizing && sizing.policy_version),
  };
}

// ---------------------------------------------------------------------------
// 原始判断（冻结条件）
// ---------------------------------------------------------------------------

export const CONDITION_LABELS = {
  entry_zone_low: "入场区下沿",
  entry_zone_high: "入场区上沿",
  chase_limit: "追价上限",
  target: "目标价",
  protective_stop: "保护止损",
  confirm_close_gt: "确认收盘高于",
  confirm_close_lt: "确认收盘低于",
  zone_low: "区间下沿",
  zone_high: "区间上沿",
  close_above: "收盘高于",
  close_below: "收盘低于",
  protective_boundary: "保护边界",
};

function conditionRows(source) {
  if (!source) return [];
  const rows = [];
  for (const [key, value] of Object.entries(source)) {
    const shown = text(value);
    if (shown === null) continue;
    rows.push({ key, label: CONDITION_LABELS[key] || key, value: shown });
  }
  return rows;
}

/**
 * 把一条留存判断压成可渲染的冻结事实（全部是字符串，不做数值化）。
 *
 * `schemaUpgradePending` 为真时新增列**不存在**（不是 0）——调用方必须显示
 * "尚未冻结"，不能把缺失当成"没有目标/零费用"。
 */
export function describeJudgment(judgment, { schemaUpgradePending = false } = {}) {
  const row = judgment && typeof judgment === "object" ? judgment : {};
  const trigger = parseJsonObject(row.trigger_json);
  const invalidation = parseJsonObject(row.invalidation_json);
  const targets = parseJsonArray(row.targets_json);
  const freshness = parseJsonObject(row.data_freshness_json);
  const supporting = parseJsonObject(row.supporting_json);
  const opposing = parseJsonObject(row.opposing_json);
  // targets_json 为 NULL（升级前留存）或列不存在（旧库）时不要声称"确知无目标"：
  // 只有**解析成功**的数组才是已知。显式空列表 [] 才是"冻结时确知无目标"。
  const targetsKnown = targets !== null && !schemaUpgradePending;
  const targetList = (targets || []).map((item) => text(item)).filter(Boolean);
  const unknownReasons = (freshness && Array.isArray(freshness.unknown_reasons)
    ? freshness.unknown_reasons
    : []
  )
    .map((item) => text(item))
    .filter(Boolean)
    .map((code) => ({ code, text: unknownReasonText(code) }));
  return {
    judgmentId: text(row.judgment_id),
    snapshotId: text(row.snapshot_id),
    opportunityId: text(row.opportunity_id),
    episodeId: text(row.episode_id),
    direction: text(row.direction),
    directionLabel: JUDGMENT_DIRECTION_LABELS[text(row.direction)] || null,
    setup: text(row.setup),
    state: text(row.state),
    asOf: text(row.as_of),
    publishedAt: text(row.published_at),
    triggerRows: conditionRows(trigger),
    invalidationRows: conditionRows(invalidation),
    hasTrigger: Boolean(trigger),
    hasInvalidation: Boolean(invalidation),
    targets: targetList,
    targetsKnown,
    expiresAt: text(row.expires_at),
    expiryBars: text(row.expiry_bars),
    expiryRule: text(row.expiry_rule),
    rulesVersion: text(row.rules_version),
    timelineVersion: text(row.timeline_version),
    projectionVersion: text(row.projection_version),
    conditionsMet: (supporting && Array.isArray(supporting.conditions_met)
      ? supporting.conditions_met
      : []
    )
      .map((item) => text(item))
      .filter(Boolean),
    blockedConditions: (supporting && Array.isArray(supporting.blocked_reasons)
      ? supporting.blocked_reasons
      : []
    )
      .map((item) => text(item))
      .filter(Boolean),
    conditionsNotMet: (opposing && Array.isArray(opposing.conditions_not_met)
      ? opposing.conditions_not_met
      : []
    )
      .map((item) => text(item))
      .filter(Boolean),
    pathUncertain: Boolean(opposing && opposing.path_uncertain),
    freshnessAvailability: text(freshness && freshness.availability),
    freshnessStructureSource: text(freshness && freshness.structure_source),
    unknownReasons,
    revisionKind: describeRevisionKind(row.revision_kind),
    priorJudgmentId: text(row.prior_judgment_id),
    contentSha256: text(row.content_sha256),
    schemaUpgradePending: Boolean(schemaUpgradePending),
  };
}

// ---------------------------------------------------------------------------
// 修订链
// ---------------------------------------------------------------------------

export function buildChainRows(chain) {
  return (Array.isArray(chain) ? chain : [])
    .filter((row) => row && typeof row === "object")
    .map((row) => {
      const revision = describeRevisionKind(row.revision_kind);
      return {
        judgmentId: text(row.judgment_id),
        snapshotId: text(row.snapshot_id),
        version: text(row.version),
        revisionCode: revision.code,
        revisionLabel: revision.label,
        revisionTone: revision.tone,
        revisionNote: revision.note,
        publishedAt: text(row.published_at),
        asOf: text(row.as_of),
        state: text(row.state),
        direction: text(row.direction),
        directionLabel: JUDGMENT_DIRECTION_LABELS[text(row.direction)] || null,
        setup: text(row.setup),
        priorJudgmentId: text(row.prior_judgment_id),
        contentSha256: text(row.content_sha256),
      };
    });
}

// ---------------------------------------------------------------------------
// 后台追踪事实（权威）
// ---------------------------------------------------------------------------

const DETAIL_REASON_TEXT = {
  stop_and_target_in_same_bar: "该根 K 线同时跨过止损与目标",
  expired_without_entry_zone_touch: "等待窗口用尽仍未触及入场区",
  entry_zone_not_frozen: "冻结时没有入场区，触发过程不可判定",
  direction_unknown: "方向不可识别",
};

const DETAIL_FIELD_LABELS = [
  ["stop", "止损价"],
  ["target", "目标价"],
  ["entry_zone_low", "入场区下沿"],
  ["entry_zone_high", "入场区上沿"],
  ["bar_high", "该根最高"],
  ["bar_low", "该根最低"],
  ["expiry_bars", "期限根数"],
  ["bars_since_publish", "发布后已过根数"],
];

/**
 * 单条追踪事实 -> 可渲染行。
 *
 * `path_ambiguous` 单独成态：`ambiguous=true`，并附上该根区间与止损/目标两个
 * 价位（来自 detail_json）。调用方渲染时必须先处理这个标记，不能落到"到达
 * 目标"的分支里。
 */
export function buildEventRow(event) {
  const row = event && typeof event === "object" ? event : {};
  const kind = describeTrackKind(row.kind);
  const detail = parseJsonObject(row.detail_json);
  const openAt = text(row.bar_open_at);
  const closeAt = text(row.bar_close_at);
  const ambiguous = kind.code === "path_ambiguous";
  const detailRows = [];
  if (detail) {
    for (const [key, label] of DETAIL_FIELD_LABELS) {
      const value = text(detail[key]);
      if (value !== null) detailRows.push({ key, label, value });
    }
  }
  // 该根的高/低/收也有独立列（即使 detail 里没有）：用列值兜底，仍原样展示。
  const barHigh = text(row.bar_high_text);
  const barLow = text(row.bar_low_text);
  const barClose = text(row.bar_close_text);
  if (barHigh !== null && !detailRows.some((item) => item.key === "bar_high")) {
    detailRows.push({ key: "bar_high", label: "该根最高", value: barHigh });
  }
  if (barLow !== null && !detailRows.some((item) => item.key === "bar_low")) {
    detailRows.push({ key: "bar_low", label: "该根最低", value: barLow });
  }
  if (barClose !== null) {
    detailRows.push({ key: "bar_close", label: "该根收盘", value: barClose });
  }
  const reasonCode = text(detail && detail.reason);
  return {
    eventId: text(row.event_id),
    judgmentId: text(row.judgment_id),
    kind: kind.code,
    kindLabel: kind.label,
    tone: kind.tone,
    outcome: kind.outcome,
    ambiguous,
    barOpenAt: openAt,
    barCloseAt: closeAt,
    barOpenMs: text(row.bar_open_ms),
    barWindow:
      openAt !== null && closeAt !== null
        ? `${formatMoment(openAt)} 至 ${formatMoment(closeAt)}`
        : null,
    barWindowMissingReason:
      openAt === null && closeAt === null
        ? "该事实没有绑定 K 线时刻（升级前遗留行），区间不可复核"
        : "该事实只记录了 K 线的一端时刻，区间不完整",
    detailRows,
    reasonCode,
    reasonText: reasonCode ? DETAIL_REASON_TEXT[reasonCode] || "该判定原因未登记" : null,
    stop: text(detail && detail.stop),
    target: text(detail && detail.target),
    direction: text(detail && detail.direction),
    priceSource: text(row.price_source),
    ruleVersion: text(row.rule_version),
    observedAt: text(row.observed_at),
  };
}

export function buildEventRows(events) {
  const rows = (Array.isArray(events) ? events : [])
    .filter((event) => event && typeof event === "object")
    .map(buildEventRow);
  // 后端已按 K 线时间升序返回；这里不再排序（不重解释事实顺序）。
  return rows;
}

/**
 * 结果事实汇总。**不做胜率**：只逐类计数，并显式声明歧义不计入胜负。
 *
 * 为什么不做胜率：`path_ambiguous` 的存在说明本版没有更低周期数据可以确定
 * 先后顺序；把歧义排除在分母外会让"到达目标"看起来比事实更好，把它算作
 * 失败又会编造顺序。逐类计数并标注"不计入胜负"是唯一不篡改事实的表达。
 */
export function summariseTrackedEvents(events, rows = buildEventRows(events)) {
  const counts = new Map();
  for (const row of rows) counts.set(row.kind, (counts.get(row.kind) || 0) + 1);
  const summaryRows = Object.keys(TRACK_KIND_META)
    .filter((kind) => counts.has(kind))
    .map((kind) => {
      const meta = TRACK_KIND_META[kind];
      return {
        kind,
        label: meta.label,
        tone: meta.tone,
        count: counts.get(kind),
        note:
          kind === "path_ambiguous"
            ? "不计入胜负，结论未定"
            : "",
      };
    });
  return {
    total: rows.length,
    rows: summaryRows,
    ambiguousCount: counts.get("path_ambiguous") || 0,
    targetCount: counts.get("target_hit") || 0,
    stopCount: counts.get("stop_hit") || 0,
    hasAmbiguity: counts.has("path_ambiguous"),
  };
}

/** 每条判断的追踪游标状态（`status` 缺失 = 没有游标行，不是"没有结论"）。 */
export function describeTrackingEntry(trackingRow, judgment) {
  const row = trackingRow && typeof trackingRow === "object" ? trackingRow : null;
  if (!row) {
    return {
      hasRow: false,
      status: null,
      statusLabel: "未建立追踪游标",
      tone: "chip-neutral",
      note: "追踪表里没有这条判断的游标行（升级前留存，或发布事务尚未补齐）。",
      pausedReason: null,
      terminalKind: null,
      terminalKindLabel: null,
      barsProcessed: null,
      expiryBars: null,
      lastCheckedAt: null,
      phase: null,
    };
  }
  const status = describeTrackingStatus(row.status);
  const pausedReason = status.code === "paused" ? describePausedReason(judgment) : null;
  const terminalKind = describeTrackKind(row.terminal_kind);
  return {
    hasRow: true,
    status: status.code,
    statusLabel: status.label,
    tone: status.tone,
    note: pausedReason ? pausedReason.text : status.note,
    pausedReason,
    terminalKind: terminalKind.code,
    terminalKindLabel: terminalKind.code ? terminalKind.label : null,
    barsProcessed: text(row.bars_processed),
    expiryBars: text(row.expiry_bars),
    lastCheckedAt: text(row.last_checked_at),
    phase: text(row.phase),
    cursorBarOpenAt: text(row.cursor_bar_open_at),
    priceSource: text(row.price_source),
  };
}

// ---------------------------------------------------------------------------
// 只读演变（derived_only）：不是事实，绝不可与 tracked 混读
// ---------------------------------------------------------------------------

export const EVENT_TIMING_LABELS = {
  before_publication: "发布前回放",
  overlaps_publication: "事件 K 线跨越发布时间",
  after_publication: "首个事件在发布后",
  unknown: "暂无可核对的事件时间",
};

export const OBSERVATION_NOTES = {
  tracking_unavailable: "追踪记录暂不可用。",
  incomplete_events: "事件与追踪记录不完整，暂不能核对。",
  ambiguous: "同一根 K 线触及两侧边界，先后不明，不计胜负。",
  untriggered: "追踪结束前未确认触发。",
  open: "尚未得到终态记录。",
  window_ended: "观察期结束，未确定退出价格。",
  publication_uncertain: "无法把这次触价归入发布后的完整观察区间。",
  no_execution_model: "已记录触价，未冻结完整的模拟成交及成本规则。",
};

export const EVOLUTION_STATUS_TEXT = {
  coverage_gap: "时间序列不连续，已在缺口前停止。休市时段也需核对。",
  unknown_clock: "判断或行情时间无法核实，已停止重算。",
  unconfirmed_bar: "缺少收盘后的来源确认，已停止重算。",
  source_mismatch: "行情来源缺失或变化，已停止重算。",
  invalid_bar: "K 线价格缺失或超出范围，已停止重算。",
  evolving: "已按当前已闭合 K 线重算",
  no_judgments: "没有留存判断，无法重算",
  unknown_no_bars: "当前没有可用的已闭合 K 线，重算暂不可用",
  unknown_bar_interval: "该级别没有登记 K 线周期，重算不可用",
};

/**
 * 演变重算的展示模型。
 *
 * `derivedOnly` 必须为真才允许展示结论（后端恒定返回 `derived_only=true`）；
 * 若后端某天漏标记，这里按"未标记 = 不可当作事实"处理，照样以只读口径展示。
 */
export function summariseEvolution(evolution) {
  const row = evolution && typeof evolution === "object" ? evolution : null;
  if (!row) {
    return {
      available: false,
      status: null,
      statusText: "本次响应没有附带重算结果",
      derivedOnly: false,
      rows: [],
      kinds: [],
      latest: null,
    };
  }
  const status = text(row.status);
  const latest = row.latest && typeof row.latest === "object" ? row.latest : null;
  const latestKind = latest ? describeTrackKind(latest.kind) : null;
  const kinds = (Array.isArray(row.kinds) ? row.kinds : [])
    .map((kind) => describeTrackKind(kind))
    .filter((item) => item.code);
  const rows = [];
  if (text(row.bars_checked) !== null) {
    rows.push({ key: "bars_checked", label: "检查根数", value: text(row.bars_checked) });
  }
  if (kinds.length) {
    rows.push({
      key: "kinds",
      label: "结论序列",
      value: kinds.map((item) => item.label).join("、"),
    });
  }
  if (latestKind && latestKind.code) {
    rows.push({
      key: "latest",
      label: "最新一根",
      value: `${formatMoment(latest.ts) || "时刻缺失"} · ${latestKind.label}`,
    });
  }
  return {
    available: true,
    status,
    statusText: status ? EVOLUTION_STATUS_TEXT[status] || "重算状态未登记" : "未标记重算状态",
    derivedOnly: row.derived_only === true,
    rows,
    kinds,
    latest: latestKind && latestKind.code ? { ...latestKind, ts: text(latest.ts) } : null,
    everTriggered: row.ever_triggered === true,
    everInvalidated: row.ever_invalidated === true,
    everTargetReached: row.ever_target_reached === true,
    pathAmbiguous: row.path_ambiguous === true,
    expiredNoTrigger: row.expired_no_trigger === true,
  };
}
