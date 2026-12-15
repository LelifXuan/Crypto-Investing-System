/**
 * 交易工作区 U2 研究计划闭环：纯函数模型（无 DOM、无浮点）。
 *
 * 为什么单独成模块：
 * - `view.js` 只做渲染，禁止把合同金额再解析成浮点数（金额是 Decimal 字符串，
 *   任何浮点再解析都会破坏"读回与保存逐字段一致"）；本模块用 BigInt 定点运算承担
 *   预览所需的中位数/差值/比值，`view.js` 只消费已经算好的字符串；
 * - `index.js` 只做取数与生命周期，业务判定（资格、几何、拒因文案）在这里集中，
 *   静态测试与 Node 行为测试都能直接导入。
 *
 * 三条硬约束（与后端合同一致，不是可选优化）：
 * 1. **不猜价位**：缺字段就是缺，不补 0、不推导默认止损；
 * 2. **拒因不裸露机器码**：所有 reason code 映射为业务中文，未知码给保守通用文案，
 *    机器码只保留在 `detailCode` 字段里供 data-* 属性/日志使用；
 * 3. **金额全程字符串**：入参、出参、比较都用规范化十进制文本，绝不转 float。
 */

// ---------------------------------------------------------------------------
// 十进制定点运算（BigInt）
// ---------------------------------------------------------------------------

const DECIMAL_TEXT = /^-?\d+(?:\.\d+)?$/;

/** 解析为 {digits, scale, negative}；非法返回 null（不抛异常，调用方决定文案）。 */
function toScaled(value) {
  const raw = value === null || value === undefined ? "" : String(value).trim();
  if (!DECIMAL_TEXT.test(raw)) return null;
  const negative = raw.startsWith("-");
  const body = negative ? raw.slice(1) : raw;
  const dot = body.indexOf(".");
  const intPart = dot < 0 ? body : body.slice(0, dot);
  const fracPart = dot < 0 ? "" : body.slice(dot + 1);
  const digits = `${intPart}${fracPart}`.replace(/^0+(?=\d)/, "");
  return { digits: BigInt(digits === "" ? "0" : digits), scale: fracPart.length, negative };
}

function pow10(exponent) {
  return BigInt(10) ** BigInt(exponent);
}

/** 两个定点数对齐到同一 scale。 */
function align(a, b) {
  const scale = Math.max(a.scale, b.scale);
  const aDigits = a.digits * pow10(scale - a.scale);
  const bDigits = b.digits * pow10(scale - b.scale);
  const aSigned = a.negative ? -aDigits : aDigits;
  const bSigned = b.negative ? -bDigits : bDigits;
  return { a: aSigned, b: bSigned, scale };
}

/** 定点数转规范文本（无指数、无多余尾零、负零归一为 0）。 */
function scaledToText(digits, scale) {
  const negative = digits < BigInt(0);
  const abs = negative ? -digits : digits;
  let text = abs.toString();
  if (scale > 0) {
    text = text.padStart(scale + 1, "0");
    const intPart = text.slice(0, text.length - scale);
    let fracPart = text.slice(text.length - scale).replace(/0+$/, "");
    text = fracPart ? `${intPart}.${fracPart}` : intPart;
  }
  return negative && text !== "0" ? `-${text}` : text;
}

/** 校验是否为合法十进制文本（供 UI 逐字段提示）。 */
export function isDecimalText(value) {
  const raw = value === null || value === undefined ? "" : String(value).trim();
  return DECIMAL_TEXT.test(raw);
}

export function decAdd(left, right) {
  const a = toScaled(left);
  const b = toScaled(right);
  if (!a || !b) return null;
  const { a: av, b: bv, scale } = align(a, b);
  return scaledToText(av + bv, scale);
}

export function decSub(left, right) {
  const a = toScaled(left);
  const b = toScaled(right);
  if (!a || !b) return null;
  const { a: av, b: bv, scale } = align(a, b);
  return scaledToText(av - bv, scale);
}

export function decMul(left, right) {
  const a = toScaled(left);
  const b = toScaled(right);
  if (!a || !b) return null;
  const product = a.digits * b.digits;
  const signed = a.negative === b.negative ? product : -product;
  return scaledToText(signed, a.scale + b.scale);
}

/**
 * 除法：保留 `scale` 位小数，half-away-from-zero 舍入。
 * 只用于展示比值/百分比；书面金额从不经过除法。
 */
export function decDiv(left, right, scale = 6) {
  const a = toScaled(left);
  const b = toScaled(right);
  if (!a || !b || b.digits === BigInt(0)) return null;
  const numerator = a.digits * pow10(b.scale + scale);
  const denominator = b.digits * pow10(a.scale);
  let quotient = numerator / denominator;
  const remainder = numerator % denominator;
  if (remainder * BigInt(2) >= denominator) quotient += BigInt(1);
  const signed = a.negative === b.negative ? quotient : -quotient;
  return scaledToText(signed, scale);
}

export function decAbs(value) {
  const parsed = toScaled(value);
  if (!parsed) return null;
  return scaledToText(parsed.digits, parsed.scale);
}

/** -1 / 0 / 1；非法返回 null。 */
export function decCmp(left, right) {
  const a = toScaled(left);
  const b = toScaled(right);
  if (!a || !b) return null;
  const { a: av, b: bv } = align(a, b);
  if (av === bv) return 0;
  return av < bv ? -1 : 1;
}

export function decIsPositive(value) {
  const parsed = toScaled(value);
  return Boolean(parsed) && parsed.digits > BigInt(0);
}

// ---------------------------------------------------------------------------
// 拒因词表：机器码转业务中文（未知码不暴露原文）
// ---------------------------------------------------------------------------

/**
 * 计划域拒因文案。键与后端稳定 reason code 一致（端点是唯一真源），
 * 值是可读业务原因；不含方向措辞、不掺市场判断。
 */
export const PLAN_REASON_TEXT = {
  plan_current_validity_unverified: "该条件曾触发，但当前有效性未核验或已经终止，不能据此建立新计划。",
  plan_opportunity_terminal: "这份判断已经结束，请查看最新判断。已保存的计划仍可核对。",
  plan_scope_mismatch: "所选标的、市场、周期或机会与原判断不一致，请重新读取后再保存。",
  // 几何（与 _validate_plan_geometry 一一对应）
  plan_geometry_required: "入场区上下沿与保护止损必填：研究计划必须冻结完整条件，不能留空。",
  plan_geometry_entry_zone_inverted: "入场区下沿必须不高于上沿。",
  plan_geometry_stop_inside_entry_zone: "保护止损必须落在入场区之外：多头在下方、空头在上方。",
  plan_geometry_long_stop_not_below_entry: "多头计划的保护止损必须低于入场区下沿。",
  plan_geometry_short_stop_not_above_entry: "空头计划的保护止损必须高于入场区上沿。",
  plan_geometry_target_not_beyond_entry: "目标价必须落在入场方向的有利一侧。",
  plan_geometry_targets_unordered: "目标价必须由近到远排列：多头递增、空头递减。",
  plan_direction_required: "计划方向必须是做多或做空。",
  // 金额与费用
  plan_amount_invalid: "金额必须是合法的正十进制数，不能使用浮点写法。",
  plan_cost_invalid: "费用口径必须是非负十进制数。",
  plan_costs_unknown_field: "费用口径包含未登记字段：已取消保存，避免把未生效的费用当成已计入。",
  plan_fields_required: "计划缺少必要身份字段（标的、机会、快照或幂等键）。",
  // 预算
  plan_budget_invalid: "研究预算总额必须是正的十进制数。",
  plan_budget_undeclared: "该级别与市场尚未声明研究预算，不能预留；请先声明总额。",
  plan_budget_exhausted: "研究预算不足，本次未预留任何额度。",
  plan_budget_version_mismatch: "预算口径已更新，请按当前口径重新核对后再提交。",
  plan_budget_scope_ineligible: "该级别与市场没有可用的研究预算池。",
  // 机会与状态
  plan_opportunity_not_published: "该机会没有已发布留存，不能建计划；请等发布成功后再试。",
  plan_idempotency_conflict: "同一幂等键对应的条件已变化：本次未写入任何记录，请按新条件重新提交。",
  plan_state_conflict: "计划状态已变化，当前动作不适用。",
  plan_state_inconsistent: "计划状态与预算事实不一致，需人工核对，系统不会自动补写。",
  plan_not_found: "未找到该研究计划。",
  plan_horizon_unknown: "级别不在研究预算范围内。",
  instrument_identity_incomplete: "标的身份缺失，不能建计划。",
  // 传输层
  network: "网络不可达，本次操作没有确认结果；请稍后重试。",
  http: "接口返回异常，本次操作没有确认结果。",
  payload: "响应格式无法识别，本次操作没有确认结果。",
  unknown: "计划操作未完成：未识别原因，请核对条件后重试。",
};

export const PLAN_REASON_FALLBACK = "计划操作未完成：已保留当前条件，请核对后重试。";

/** 未知码不显示原码，只给保守通用文案。 */
export function planReasonText(code) {
  const raw = code ? String(code) : "";
  return PLAN_REASON_TEXT[raw] || PLAN_REASON_FALLBACK;
}

/** 机会 `blocked_reasons` 里几何相关缺口码的文案（前缀会被剥掉）。 */
export const PLAN_BLOCKED_GAP_TEXT = {
  no_verifiable_target: "原判断未提供可核验的结构目标位，暂不能建立计划。",
  net_reward_risk_min: "按入场区间内最不利的价格计算，扣费后的收益风险比未达到要求。",
  target_already_reached_at_trigger: "触发确认时价格已到达原目标位，请查看后续判断。",
  pullback_zone_touched: "尚未回到原定入场区间。",
  confirmation_close_beyond_zone: "触及入场区后，后续收盘价尚未确认回调结束。",
  retest_bar_after_breakout: "突破后的完整 K 线尚未回踩确认区间。",
  retest_close_holds_buffer: "回踩后的收盘价尚未满足突破确认条件。",
  protective_not_touched: "入场前价格已经触及保护边界。",
  borrow_uncertain: "借券条件尚未核实。",
  zone_geometry_valid: "入场区与保护边界的几何还不可用，不能冻结计划条件。",
  target_available: "尚未确认可核验的目标位，计划不能建立。",
  structure_trend_confirmed: "结构趋势尚未确认，计划方向没有可核验依据。",
  structure_insufficient_confirmed_extremes: "已确认摆动高低点不足，结构目标不可核验。",
  swing_atr_warming: "已闭合 K 线不足，波动区间尚未播种，计划无法给出可核验的风险边界。",
  atr_available: "缺少可核验的波动区间，计划无法核对风险边界。",
  short_tool_missing: "该标的没有已核验的做空工具，做空计划不能建立。",
};

/** 未知缺口码的通用文案（机器码只进 data 属性）。 */
export const PLAN_BLOCKED_GENERIC = "该机会仍有一条未满足的研究条件，因此暂不能冻结计划。";

/**
 * 缺口码去重分组：同一根因在发布体里会出现多次
 * （``PLAN_INCOMPLETE:no_verifiable_target`` + ``INPUT_GAP:no_verifiable_target``
 * + ``CONDITION_NOT_MET:target_available``），页面上只应说明一次。
 * 组名同时作为 ``data-ws-plan-blocker`` 的稳定标识（实例检查据此定位）。
 */
const BLOCKED_DEDUPE_GROUP = {
  no_verifiable_target: "plan_target_missing",
  target_available: "plan_target_missing",
  zone_geometry_valid: "plan_entry_zone_missing",
  atr_available: "plan_atr_missing",
  swing_atr_warming: "plan_atr_missing",
  structure_trend_confirmed: "plan_structure_unconfirmed",
  structure_insufficient_confirmed_extremes: "plan_structure_unconfirmed",
  short_tool_missing: "plan_short_tool_missing",
};

/** 缺口码转去重标识（未登记的码用自身）。 */
export function blockedReasonGroup(detailCode) {
  const raw = detailCode ? String(detailCode) : "";
  return BLOCKED_DEDUPE_GROUP[raw] || raw;
}

const BLOCKED_PREFIXES = ["PLAN_INCOMPLETE:", "INPUT_GAP:", "CONDITION_NOT_MET:"];

/** 把一条 `blocked_reasons` 拆成 {prefix, detailCode, text}；不泄露原码。 */
export function describeBlockedReason(reason) {
  const raw = reason === null || reason === undefined ? "" : String(reason).trim();
  if (!raw) return null;
  for (const prefix of BLOCKED_PREFIXES) {
    if (raw.startsWith(prefix)) {
      const detailCode = raw.slice(prefix.length);
      return {
        prefix,
        detailCode,
        text: PLAN_BLOCKED_GAP_TEXT[detailCode] || PLAN_BLOCKED_GENERIC,
      };
    }
  }
  // 未带前缀的码（老发布体）：同样按已知表翻译，未知给通用文案。
  return {
    prefix: "",
    detailCode: raw,
    text: PLAN_BLOCKED_GAP_TEXT[raw] || PLAN_BLOCKED_GENERIC,
  };
}

/** 计划状态词表（状态只描述记录阶段，不描述市场方向）。 */
export const PLAN_STATUS_LABELS = {
  draft: "草稿（未预留）",
  reserved: "已预留（占用研究预算）",
  released: "已释放（预算已退回）",
};

export function planStatusLabel(status) {
  const raw = status ? String(status) : "";
  return PLAN_STATUS_LABELS[raw] || "状态待核对";
}

export const PLAN_DIRECTION_ITEMS = [
  { value: "long", label: "做多" },
  { value: "short", label: "做空" },
];

export const PLAN_FIELD_LABELS = {
  direction: "方向",
  entry_zone_low: "入场区下沿",
  entry_zone_high: "入场区上沿",
  protective_stop: "保护止损",
  targets: "目标价",
  amount: "计划金额",
  total: "研究预算总额",
  costs: "费用口径",
};

/**
 * 费用字段：键与后端 ``budget.CostModel`` 完全一致。
 * 未填写的字段不进入请求体（等价于零成本模型，后端也允许显式零成本）。
 */
export const PLAN_COST_FIELDS = [
  { key: "entry_fee_rate", label: "入场费率" },
  { key: "exit_fee_rate", label: "出场费率" },
  { key: "min_fee_per_order", label: "每笔最低费用" },
  { key: "entry_slippage_rate", label: "入场滑点率" },
  { key: "exit_slippage_rate", label: "出场滑点率" },
];

// ---------------------------------------------------------------------------
// 资格：先说明"为什么不能建"，再谈表单
// ---------------------------------------------------------------------------

function triggerOf(opportunity) {
  const trigger = opportunity && opportunity.trigger;
  return trigger && typeof trigger === "object" ? trigger : {};
}

function invalidationOf(opportunity) {
  const invalidation = opportunity && opportunity.invalidation;
  return invalidation && typeof invalidation === "object" ? invalidation : {};
}

function decimalOrNull(value) {
  if (value === null || value === undefined) return null;
  const text = String(value).trim();
  return text ? text : null;
}

/** 发布几何里的目标：先看机会 trigger.target，再看已发布计划的 targets。 */
export function publishedTargets(selection) {
  const row = selection && selection.activeRow;
  const opportunity = row ? row.opportunity : null;
  const triggerTarget = decimalOrNull(triggerOf(opportunity).target);
  if (triggerTarget) return [triggerTarget];
  const plan = selection && selection.plan;
  const planTargets = plan && Array.isArray(plan.targets) ? plan.targets : [];
  const cleaned = planTargets.map((item) => decimalOrNull(item)).filter(Boolean);
  return cleaned;
}

/** 计划可用的快照身份：优先当前发布视图，其次载荷顶层（同一发布结果）。 */
export function planSnapshotId(selection) {
  if (!selection) return null;
  const view = selection.publishedView;
  const fromView = view ? decimalOrNull(view.snapshot_id) : null;
  if (fromView) return fromView;
  return decimalOrNull(selection.snapshotId);
}

// Release belongs to the saved plan, even after the same opportunity is
// republished. Reserving new budget additionally requires the current snapshot.
export function matchesPlanScope(plan, selection) {
  const opportunity = selection?.activeRow?.opportunity;
  return Boolean(plan?.plan_id
    && plan.instrument_id && plan.instrument_id === selection?.instrument?.instrument_id
    && plan.market && plan.market === selection?.market
    && plan.horizon && plan.horizon === selection?.horizon
    && plan.opportunity_id && plan.opportunity_id === opportunity?.opportunity_id);
}

export function isTerminalOpportunity(opportunity) {
  return opportunity?.current_validity?.status === "terminal"
    || ["expired", "invalidated", "closed"].includes(opportunity?.state);
}

/**
 * 资格判定：返回 {eligible, blockers[], snapshotId, direction}。
 *
 * 规则（严格口径）：只要还有未满足的研究条件（`blocked_reasons` 非空），就不显示
 * 可填写表单——避免用户在一份"条件并不完整"的机会上填出一份看起来成立的计划。
 * 这比后端更严：后端接受无目标的计划（研究记录），页面不替用户做这个决定。
 */
export function describePlanEligibility(selection) {
  const blockers = [];
  const row = selection && selection.activeRow;
  const opportunity = row ? row.opportunity : null;

  if (!opportunity) {
    return {
      eligible: false,
      blockers: [
        {
          code: "plan_no_opportunity",
          detailCode: "plan_no_opportunity",
          text: "当前级别没有已发布机会：没有可冻结的方向与价位，无法建立研究计划。",
        },
      ],
      snapshotId: null,
      direction: null,
    };
  }

  const snapshotId = planSnapshotId(selection);
  if (isTerminalOpportunity(opportunity) && opportunity.state !== "triggered") {
    blockers.push({
      code: "plan_opportunity_terminal",
      detailCode: "plan_opportunity_terminal",
      text: PLAN_REASON_TEXT.plan_opportunity_terminal,
    });
  } else if (opportunity.state === "triggered" && opportunity.current_validity?.status !== "verified") {
    blockers.push({
      code: "plan_current_validity_unverified",
      detailCode: "plan_current_validity_unverified",
      text: isTerminalOpportunity(opportunity)
        ? PLAN_REASON_TEXT.plan_opportunity_terminal
        : PLAN_REASON_TEXT.plan_current_validity_unverified,
    });
  }
  if (!snapshotId) {
    blockers.push({
      code: "plan_snapshot_missing",
      detailCode: "plan_snapshot_missing",
      text: "该机会没有已发布快照身份：计划必须绑定一份可核验快照，因此不能建立。",
    });
  }

  const direction = decimalOrNull(opportunity.direction);
  const directionValid = direction === "long" || direction === "short";
  if (!directionValid) {
    blockers.push({
      code: "plan_direction_required",
      detailCode: "plan_direction_required",
      text: PLAN_REASON_TEXT.plan_direction_required,
    });
  }

  const blocked = Array.isArray(opportunity.blocked_reasons) ? opportunity.blocked_reasons : [];
  for (const reason of blocked) {
    const described = describeBlockedReason(reason);
    if (!described) continue;
    blockers.push({
      code: "plan_blocked_reason",
      detailCode: described.detailCode,
      text: described.text,
    });
  }

  const trigger = triggerOf(opportunity);
  const invalidation = invalidationOf(opportunity);
  // 已发布计划的几何是第二条证据来源：合同 v1 的 fixture / 老发布体把入场区放在
  // 计划里（`entry_zone_low`），而真实发布体放在机会 `trigger` 里。两者都读，
  // 谁有就用谁——仍然只搬已发布值，不猜价位。
  const plan = selection && selection.plan && typeof selection.plan === "object" ? selection.plan : {};
  const entryLow = decimalOrNull(trigger.entry_zone_low) || decimalOrNull(plan.entry_zone_low);
  const entryHigh = decimalOrNull(trigger.entry_zone_high) || decimalOrNull(plan.entry_zone_high);
  const protectiveStop =
    decimalOrNull(invalidation.protective_stop) || decimalOrNull(plan.protective_stop);
  if (!entryLow || !entryHigh) {
    blockers.push({
      code: "plan_geometry_required",
      detailCode: "plan_entry_zone_missing",
      text: "已发布几何缺少入场区上下沿，计划无法冻结入场条件。",
    });
  }
  if (!protectiveStop) {
    blockers.push({
      code: "plan_geometry_required",
      detailCode: "plan_protective_stop_missing",
      text: "已发布几何缺少保护止损，计划无法冻结风险边界。",
    });
  }
  if (!publishedTargets(selection).length) {
    blockers.push({
      code: "plan_geometry_required",
      detailCode: "no_verifiable_target",
      text: PLAN_BLOCKED_GAP_TEXT.no_verifiable_target,
    });
  }

  // 去重：同一根因只说明一次。发布体常用三种前缀重复同一缺口
  // （PLAN_INCOMPLETE / INPUT_GAP / CONDITION_NOT_MET），按组名收敛；
  // ``detailCode`` 保留组名（稳定标识），``sourceCodes`` 记录被折叠的原码。
  const seen = new Set();
  const unique = [];
  for (const item of blockers) {
    const group = blockedReasonGroup(item.detailCode);
    if (seen.has(group)) {
      const existing = unique.find((entry) => entry.detailCode === group);
      if (existing) existing.sourceCodes.push(item.detailCode);
      continue;
    }
    seen.add(group);
    unique.push({ ...item, detailCode: group, sourceCodes: [item.detailCode] });
  }
  // Explain the original cutoff only for an explicit publication gap. A
  // missing field on a legacy record alone does not prove why it is absent.
  const gap = unique.find((item) => item.detailCode === "plan_target_missing");
  if (gap?.code === "plan_blocked_reason") {
    const cutoff = {
      trend_pullback: "确认回调参考位时",
      breakout_retest: "突破前一根 K 线收盘时",
    }[opportunity.setup];
    if (cutoff) gap.text = `${cutoff}，交易方向上没有已确认的结构目标位。后来确认的价位不会补入这份判断。`;
  }
  return {
    eligible: unique.length === 0,
    blockers: unique,
    snapshotId,
    direction: directionValid ? direction : null,
  };
}

// ---------------------------------------------------------------------------
// 草案：初始化、解析、校验
// ---------------------------------------------------------------------------

function firstDecimal(...values) {
  for (const value of values) {
    const text = decimalOrNull(value);
    if (text) return text;
  }
  return "";
}

/** 用已发布几何预填草案：只搬已有值，缺字段保持空（不猜）。 */
export function initialPlanDraft(selection) {
  const row = selection && selection.activeRow;
  const opportunity = row ? row.opportunity : null;
  const trigger = triggerOf(opportunity);
  const invalidation = invalidationOf(opportunity);
  const plan = (selection && selection.plan) || {};
  const targets = publishedTargets(selection);
  return {
    direction: decimalOrNull(opportunity && opportunity.direction) || "",
    entry_zone_low: firstDecimal(trigger.entry_zone_low, plan.entry_zone_low),
    entry_zone_high: firstDecimal(trigger.entry_zone_high, plan.entry_zone_high),
    protective_stop: firstDecimal(invalidation.protective_stop, plan.protective_stop),
    targets: targets.join(", "),
    amount: "",
    costs: {
      entry_fee_rate: "",
      exit_fee_rate: "",
      min_fee_per_order: "",
      entry_slippage_rate: "",
      exit_slippage_rate: "",
    },
  };
}

/** 目标输入：逗号/顿号/空白分隔；返回 {values, invalid}。 */
export function parseTargetsInput(raw) {
  const text = raw === null || raw === undefined ? "" : String(raw);
  const parts = text
    .split(/[,\u3001;\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
  const values = [];
  const invalid = [];
  for (const part of parts) {
    if (!isDecimalText(part)) invalid.push(part);
    else values.push(part);
  }
  return { values, invalid };
}

/** 只保留填写过的费用字段；返回 {costs, invalidFields}（负值/非十进制都算非法）。 */
export function parseCostsInput(costs) {
  const source = costs && typeof costs === "object" ? costs : {};
  const result = {};
  const invalidFields = [];
  for (const key of Object.keys(source)) {
    const text = decimalOrNull(source[key]);
    if (!text) continue;
    if (!isDecimalText(text) || decCmp(text, "0") === -1) {
      invalidFields.push(key);
      continue;
    }
    result[key] = text;
  }
  return { costs: result, invalidFields };
}

function pushError(errors, code, field, detailCode) {
  errors.push({
    code,
    field: field || "",
    detailCode: detailCode || code,
    text: planReasonText(code),
  });
}

/**
 * 本地几何校验：与后端 `_validate_plan_geometry` 同序同义。
 * 本地只为即时反馈；最终裁决仍以后端 400/409 为准（不本地"修正"价位）。
 */
export function validatePlanDraft(draft, options = {}) {
  const errors = [];
  const data = draft && typeof draft === "object" ? draft : {};
  const direction = decimalOrNull(options.direction || data.direction);
  if (direction !== "long" && direction !== "short") {
    pushError(errors, "plan_direction_required", "direction");
  }

  const amount = decimalOrNull(data.amount);
  if (!amount) pushError(errors, "plan_geometry_required", "amount");
  else if (!isDecimalText(amount)) pushError(errors, "plan_amount_invalid", "amount");
  else if (!decIsPositive(amount)) pushError(errors, "plan_amount_invalid", "amount");

  const lowRaw = decimalOrNull(data.entry_zone_low);
  const highRaw = decimalOrNull(data.entry_zone_high);
  const stopRaw = decimalOrNull(data.protective_stop);
  if (!lowRaw) pushError(errors, "plan_geometry_required", "entry_zone_low");
  if (!highRaw) pushError(errors, "plan_geometry_required", "entry_zone_high");
  if (!stopRaw) pushError(errors, "plan_geometry_required", "protective_stop");

  const pricesValid =
    isDecimalText(lowRaw || "") && isDecimalText(highRaw || "") && isDecimalText(stopRaw || "");
  if ((lowRaw || highRaw || stopRaw) && !pricesValid) {
    if (lowRaw && !isDecimalText(lowRaw)) pushError(errors, "plan_amount_invalid", "entry_zone_low");
    if (highRaw && !isDecimalText(highRaw)) pushError(errors, "plan_amount_invalid", "entry_zone_high");
    if (stopRaw && !isDecimalText(stopRaw)) pushError(errors, "plan_amount_invalid", "protective_stop");
  }

  const targetsInput = parseTargetsInput(data.targets);
  for (const bad of targetsInput.invalid) {
    errors.push({
      code: "plan_amount_invalid",
      field: "targets",
      detailCode: `target_invalid:${bad}`,
      text: `目标价“${bad}”不是合法十进制数。`,
    });
  }

  if (pricesValid) {
    if (decCmp(lowRaw, highRaw) === 1) {
      pushError(errors, "plan_geometry_entry_zone_inverted", "entry_zone_high");
    }
    if (decCmp(lowRaw, stopRaw) !== 1 && decCmp(stopRaw, highRaw) !== 1) {
      pushError(errors, "plan_geometry_stop_inside_entry_zone", "protective_stop");
    } else if (direction === "long" && decCmp(stopRaw, lowRaw) !== -1) {
      pushError(errors, "plan_geometry_long_stop_not_below_entry", "protective_stop");
    } else if (direction === "short" && decCmp(stopRaw, highRaw) !== 1) {
      pushError(errors, "plan_geometry_short_stop_not_above_entry", "protective_stop");
    }

    const targets = targetsInput.values;
    let beyondFound = false;
    for (const target of targets) {
      const cmp = decCmp(target, direction === "short" ? lowRaw : highRaw);
      if (direction === "short" ? cmp !== -1 : cmp !== 1) {
        beyondFound = true;
        break;
      }
    }
    if (beyondFound) {
      pushError(errors, "plan_geometry_target_not_beyond_entry", "targets");
    } else {
      const ordered = targets.every((target, index) => {
        if (index === 0) return true;
        const cmp = decCmp(targets[index - 1], target);
        return direction === "short" ? cmp === 1 : cmp === -1;
      });
      if (targets.length > 1 && !ordered) {
        pushError(errors, "plan_geometry_targets_unordered", "targets");
      }
    }
  }

  const costs = parseCostsInput(data.costs);
  for (const field of costs.invalidFields) {
    errors.push({
      code: "plan_cost_invalid",
      field: "costs",
      detailCode: `cost_invalid:${field}`,
      text: `费用口径“${PLAN_FIELD_LABELS[field] || "费率"}”必须是非负十进制数。`,
    });
  }

  const seen = new Set();
  const unique = [];
  for (const error of errors) {
    const key = `${error.code}|${error.field}|${error.detailCode}`;
    if (seen.has(key)) continue;
    seen.add(key);
    unique.push(error);
  }
  return { ok: unique.length === 0, errors: unique };
}

// ---------------------------------------------------------------------------
// 预览：计算值全部由本模块给出（Decimal 字符串）
// ---------------------------------------------------------------------------

function riskUnit(direction, entryLow, entryHigh, stop) {
  const worst = direction === "short" ? entryLow : entryHigh;
  const diff = decSub(worst, stop);
  return diff === null ? null : decAbs(diff);
}

function rewardUnit(direction, entryLow, entryHigh, target) {
  const worst = direction === "short" ? entryLow : entryHigh;
  const diff = decSub(target, worst);
  return diff === null ? null : decAbs(diff);
}

function ratioText(numerator, denominator) {
  const ratio = decDiv(numerator, denominator, 4);
  if (ratio === null) return null;
  return `${ratio} : 1`;
}

/**
 * 预览行：只展示可从当前输入与已发布身份直接核对的量。
 * 任何一项算不出来就整行省略（不显示占位数值）。
 */
export function buildPlanPreview(draft, context = {}) {
  const validation = validatePlanDraft(draft, { direction: context.direction });
  if (!validation.ok) {
    return { ok: false, errors: validation.errors, rows: [], notes: [] };
  }
  const data = draft;
  const direction = context.direction || data.direction;
  const low = String(data.entry_zone_low).trim();
  const high = String(data.entry_zone_high).trim();
  const stop = String(data.protective_stop).trim();
  const targets = parseTargetsInput(data.targets).values;
  const rows = [];

  rows.push({
    label: "方向",
    value: direction === "short" ? "做空" : "做多",
  });
  rows.push({ label: "计划金额", value: String(data.amount).trim(), mono: true });
  rows.push({ label: "入场区", value: `${low} 至 ${high}`, mono: true });
  const midpoint = decDiv(decAdd(low, high), "2", 8);
  if (midpoint !== null) rows.push({ label: "入场区中点", value: midpoint, mono: true });
  rows.push({ label: "保护止损", value: stop, mono: true });

  const risk = riskUnit(direction, low, high, stop);
  if (risk !== null) {
    rows.push({
      label: "每单位风险",
      value: risk,
      mono: true,
      hint: "入场区最不利价与保护止损之差",
    });
  }

  const rewards = [];
  targets.forEach((target, index) => {
    const reward = rewardUnit(direction, low, high, target);
    if (reward === null) return;
    rewards.push({ target, reward });
    rows.push({
      label: `目标 ${index + 1} 每单位回报`,
      value: reward,
      mono: true,
      hint: `目标价 ${target}`,
    });
  });

  if (risk !== null && rewards.length) {
    const ratio = ratioText(rewards[0].reward, risk);
    if (ratio !== null) {
      rows.push({
        label: "回报风险比（第一目标）",
        value: ratio,
        mono: true,
        hint: "按入场区最不利价计算，未扣费用",
      });
    }
  }

  const costs = parseCostsInput(data.costs);
  const costKeys = Object.keys(costs.costs);
  const notes = [];
  if (costKeys.length) {
    const totalRate = costKeys
      .filter((key) => key.endsWith("_rate"))
      .reduce((acc, key) => decAdd(acc, costs.costs[key]) || acc, "0");
    const percent = decMul(totalRate, "100");
    if (percent !== null && percent !== "0") {
      rows.push({
        label: "费用率合计（入场与出场）",
        value: `${percent}%`,
        mono: true,
        hint: "按名义额比例估算，不含每笔最低费用",
      });
    }
    notes.push("费用按已填写费率计入研究口径；未填写的费用字段按零处理。");
  } else {
    notes.push("未填写费用口径：本预览不包含手续费与滑点。");
  }
  notes.push("预留时风险额与保证金均按计划金额计（研究口径，响应里 budget_after 可复核）。");

  return { ok: true, errors: [], rows, notes };
}

// ---------------------------------------------------------------------------
// 请求体与错误解码
// ---------------------------------------------------------------------------

/**
 * 组装 `POST /plans` 请求体。
 * 金额/价格原样传字符串（不改写精度、不补尾零）；`expected_budget_version` 只在
 * 已知口径时显式带上——空字符串会被后端判成口径不符。
 */
export function buildPlanPayload(draft, context, options = {}) {
  const data = draft && typeof draft === "object" ? draft : {};
  const targets = parseTargetsInput(data.targets).values;
  const costs = parseCostsInput(data.costs).costs;
  const body = {
    instrument_id: context.instrumentId,
    market: context.market,
    horizon: context.horizon,
    opportunity_id: context.opportunityId,
    snapshot_id: context.snapshotId,
    episode_id: context.episodeId || "",
    direction: (context.direction || data.direction || "").trim(),
    amount: String(data.amount === null || data.amount === undefined ? "" : data.amount).trim(),
    entry_zone_low: String(data.entry_zone_low || "").trim(),
    entry_zone_high: String(data.entry_zone_high || "").trim(),
    protective_stop: String(data.protective_stop || "").trim(),
    targets,
    idempotency_key: options.idempotencyKey || "",
  };
  if (Object.keys(costs).length) body.costs = costs;
  const expectedVersion = options.expectedBudgetVersion
    ? String(options.expectedBudgetVersion).trim()
    : "";
  if (expectedVersion) body.expected_budget_version = expectedVersion;
  return body;
}

/**
 * 解码失败响应，得到 {code, field, text, extra}。
 * FastAPI 的 detail 可能是 {code,message,field,...} 或字符串；字符串不直接展示
 * （可能含内部英文/路径），统一给业务文案。
 */
export function describePlanError(result) {
  const response = result && typeof result === "object" ? result : {};
  const payload = response.payload;
  const detail = payload && typeof payload === "object" ? payload.detail : null;
  let code = "unknown";
  let field = "";
  const extra = {};
  if (detail && typeof detail === "object") {
    code = detail.code ? String(detail.code) : "unknown";
    field = detail.field ? String(detail.field) : "";
    for (const key of Object.keys(detail)) {
      if (["code", "message", "field"].includes(key)) continue;
      extra[key] = detail[key];
    }
  } else if (typeof response.code === "string" && response.code) {
    code = response.code;
  }
  // 几何拒因的字段归属：后端有的给 field，有的只给相关值；按码补齐到具体输入。
  if (!field) {
    const byCode = {
      plan_geometry_entry_zone_inverted: "entry_zone_high",
      plan_geometry_stop_inside_entry_zone: "protective_stop",
      plan_geometry_long_stop_not_below_entry: "protective_stop",
      plan_geometry_short_stop_not_above_entry: "protective_stop",
      plan_geometry_target_not_beyond_entry: "targets",
      plan_geometry_targets_unordered: "targets",
    };
    field = byCode[code] || "";
  }
  return {
    code,
    field,
    detailCode: code,
    text: planReasonText(code),
    extra,
    status: typeof response.status === "number" ? response.status : null,
  };
}

/** 读取运行期预算口径（声明/预留/释放响应里都有 budget_version）。 */
export function budgetVersionOf(payload) {
  if (!payload || typeof payload !== "object") return "";
  const direct = decimalOrNull(payload.budget_version);
  if (direct) return direct;
  const after = payload.budget_after;
  if (after && typeof after === "object") return decimalOrNull(after.budget_version) || "";
  return "";
}

/**
 * 预算现状转展示行（全部原样字符串，不做加减）。
 * 未声明返回空数组：页面显示"尚未声明"，不填零。
 */
export function buildBudgetRows(budget) {
  if (!budget || typeof budget !== "object") return [];
  const rows = [];
  const add = (label, value, mono = true) => {
    if (value === null || value === undefined || value === "") return;
    rows.push({ label, value: String(value), mono });
  };
  add("作用域", budget.scope_key, false);
  add("已声明总额", budget.total);
  add("已占用风险额", budget.reserved_risk);
  add("已占用保证金", budget.reserved_margin);
  add("可用风险额", budget.available_risk);
  add("可用保证金", budget.available_margin);
  add("预算口径", budget.budget_version, false);
  add("声明时刻", budget.declared_at, false);
  return rows;
}

/**
 * 幂等键：同一次提交内容得到同一个键（重复点击重放原回执，不会建两条计划）。
 *
 * 只用请求体字符串做 64 位滚动哈希（FNV-1a 变体），不解析任何金额；
 * 键里带机会与快照尾部，便于事后核对"这条计划来自哪次提交"。
 */
export function planIdempotencyKey(payload) {
  const body = payload && typeof payload === "object" ? payload : {};
  const text = JSON.stringify(body);
  let hash = 0xcbf29ce484222325n;
  const prime = 0x100000001b3n;
  const mask = 0xffffffffffffffffn;
  for (let index = 0; index < text.length; index += 1) {
    hash ^= BigInt(text.charCodeAt(index));
    hash = (hash * prime) & mask;
  }
  const suffix = hash.toString(16).padStart(16, "0");
  const opportunity = String(body.opportunity_id || "opp").replace(/[^A-Za-z0-9_-]+/g, "-");
  const snapshot = String(body.snapshot_id || "snap").slice(-12).replace(/[^A-Za-z0-9_-]+/g, "-");
  return `twplan-ui-${opportunity}-${snapshot}-${suffix}`;
}

// ---------------------------------------------------------------------------
// 渲染辅助：字段值/提示（供 view.js 复用，避免两处转义规则不一致）
// ---------------------------------------------------------------------------

export function planFieldValue(draft, fieldName) {
  if (!draft || typeof draft !== "object") return "";
  if (fieldName === "costs") return "";
  const value = draft[fieldName];
  return value === null || value === undefined ? "" : String(value);
}

export function planCostValue(draft, costKey) {
  const costs = draft && draft.costs && typeof draft.costs === "object" ? draft.costs : {};
  const value = costs[costKey];
  return value === null || value === undefined ? "" : String(value);
}

/** 字段级错误：返回该字段第一条业务文案（没有就空串）。 */
export function planFieldError(errors, fieldName) {
  const list = Array.isArray(errors) ? errors : [];
  const hit = list.find((item) => item && item.field === fieldName);
  return hit ? hit.text : "";
}

/** 表单是否可提交（预览成功后才允许保存）。 */
export function canSubmitPreview(planState) {
  return Boolean(planState && planState.stage === "preview" && planState.preview && planState.preview.ok);
}

/**
 * 预算总额校验：必须是正的十进制字符串。
 * 单独成函数的原因：预算声明与计划金额是两组不同口径（总额 vs 单计划），
 * 复用 plan_amount_invalid 的语义会让用户以为自己的计划金额写错了。
 */
export function validateBudgetTotal(raw) {
  const text = raw === null || raw === undefined ? "" : String(raw).trim();
  if (!text) {
    return { ok: false, text: "请填写研究预算总额（十进制数，不能留空）。" };
  }
  if (!isDecimalText(text)) {
    return { ok: false, text: "研究预算总额必须是十进制数（如 10000 或 10000.50），不能含单位或逗号。" };
  }
  if (!decIsPositive(text)) {
    return { ok: false, text: "研究预算总额必须大于零。总额为零时无法预留任何计划。" };
  }
  return { ok: true, text: "" };
}

/** 供测试断言：金额字段名清单（新增字段必须同时更新测试）。 */
export const PLAN_MONEY_FIELDS = [
  "entry_zone_low",
  "entry_zone_high",
  "protective_stop",
  "targets",
  "amount",
];
