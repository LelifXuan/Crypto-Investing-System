// core/freshness.js — 全站新鲜度措辞的唯一来源（UI3-COPY-002）。
//
// 同一事实（数据旧）过去在不同页面有四种说法（「使用缓存」/「缓存 · 2 天前」/
// 「下方为上次快照…」/ 快照 ISO 时间戳），用户需要学四套语言。自本模块起，
// TTL→措辞映射表（见 docs/design-guidelines.md §7.7）是唯一口径：
// 任何页面展示「数据新旧 / 缓存 / 快照」都必须走 freshnessLabel / formatAge，
// 禁止再自造措辞。措辞只跟新鲜度档位走，TTL 阈值由数据源契约决定。

export const FRESHNESS_STATUS_TEXT = Object.freeze({
  fresh: "实时",
  cached: "缓存数据",
  expired: "旧快照",
  error: "数据源暂不可用，使用缓存",
  missing: "尚未更新",
});

// 研究快照类数据的默认 TTL（30 分钟，对齐衍生品快照的自动刷新节奏）。
// 更快节奏的源（如 15 秒报价）由调用方传入自己的 ttlSeconds。
export const FRESHNESS_DEFAULT_TTL_SECONDS = 1800;

// 超过 24 小时一律进入 expired 档：无论 TTL 多长，一天前的数据只能叫旧快照。
export const EXPIRED_AFTER_SECONDS = 86400;

function validAge(value) {
  if ((typeof value !== "number" && typeof value !== "string")
    || (typeof value === "string" && !value.trim())) return null;
  const age = Number(value);
  return Number.isFinite(age) && age >= 0 ? age : null;
}

export function formatAge(ageSeconds) {
  const value = validAge(ageSeconds);
  if (value === null) return "";
  if (value < 60) return `${Math.round(value)} 秒前`;
  if (value < 3600) return `${Math.round(value / 60)} 分钟前`;
  if (value < 86400) return `${Math.round(value / 3600)} 小时前`;
  return `${Math.round(value / 86400)} 天前`;
}

export function freshnessState(ageSeconds, ttlSeconds = FRESHNESS_DEFAULT_TTL_SECONDS) {
  const age = validAge(ageSeconds);
  const ttl = Number(ttlSeconds);
  if (age === null) return "missing";
  if (Number.isFinite(ttl) && age <= ttl) return "fresh";
  if (age <= EXPIRED_AFTER_SECONDS) return "cached";
  return "expired";
}

// ---------------------------------------------------------------------------
// 可用性（availability）——「数据能不能用来做判断」的唯一判定口径。
//
// 背景（2026-11-11 用户使用审查）：系统在「数据存在性」层面很严谨（有日期、
// 有来源、有时间戳），但在「数据可用性」层面没有表达通道。过期、待核验、
// 缺失这三种状态被压缩成「有」和「没有」两档，于是：
//   - gold_v5.js 用 `!!observed` 判 ready，12 天前的快照被标成 fresh；
//   - 图表按 `count > 0` 决定画不画，过期数据画得和实时一样鲜艳；
//   - 机会扫描 pending（还没算）与 idle（算完了确实没有）渲染成同一个破折号。
//
// 本函数只做「状态归类」，不产出文案、不产出交易结论：
//   - 文案一律走 freshnessLabel()（TTL→措辞唯一口径）；
//   - 是否可交易由策略层判断，不得由这里派生。
//
// 注意 PENDING 与 MISSING 的区别只是为了视觉与可交互性（前者正在构建、可等待，
// 后者没有且不打算有）。两者对用户的措辞仍共用「数据准备中」之外的既有口径，
// 由调用方按 design-guidelines §7.10 选择，本函数不新增用户可见词汇。
// ---------------------------------------------------------------------------
export const AVAILABILITY = Object.freeze({
  READY: "ready", // 存在且新鲜：可直接用于当前判断
  STALE: "stale", // 存在但超出 TTL：可展示，必须标记为旧
  UNVERIFIED: "unverified", // 存在但来源/口径未核验：可展示，禁止据此决策
  PENDING: "pending", // 不存在，正在构建：可等待
  MISSING: "missing", // 不存在，且未在构建：需要用户补输入或数据源恢复
});

/**
 * 归类一份数据当前的可用性。
 *
 * @param {object} input
 * @param {*} input.observedAt 观测时间戳；无法解析视为「没有数据」
 * @param {boolean} [input.hasData] 显式声明是否有载荷；省略时按 observedAt 推断
 * @param {boolean} [input.building] 是否有进行中的构建/刷新任务
 * @param {boolean} [input.verifying] 来源或口径是否尚未核验
 * @param {number} [input.ttlSeconds] 该数据源契约规定的 TTL
 * @returns {string} AVAILABILITY 之一
 */
export function availabilityOf({
  observedAt = null,
  hasData,
  building = false,
  verifying = false,
  ttlSeconds = FRESHNESS_DEFAULT_TTL_SECONDS,
} = {}) {
  const declared = typeof hasData === "boolean" ? hasData : null;
  const age = ageSecondsFrom(observedAt);
  // 三个入口语义：
  //   hasData:false            → 调用方明确声明没有载荷
  //   hasData:true             → 调用方明确声明有载荷（时间戳可能不可解析）
  //   省略 hasData             → 只能由可解析的观测时间推断
  const present = declared === null ? age !== null : declared;
  if (!present) return building ? AVAILABILITY.PENDING : AVAILABILITY.MISSING;
  if (verifying) return AVAILABILITY.UNVERIFIED;
  // 有载荷但时间戳不可核验：无法证明新鲜，只能按旧数据处理（不得当作 ready）。
  if (age === null) return AVAILABILITY.STALE;
  const state = freshnessState(age, ttlSeconds);
  return state === "fresh" ? AVAILABILITY.READY : AVAILABILITY.STALE;
}

/** 该可用性是否允许把数据画成「当前有效」（stale/unverified 需降级呈现）。 */
export function isCurrentAvailability(availability) {
  return availability === AVAILABILITY.READY;
}

// TTL→措辞映射（唯一口径，改动需同步 design-guidelines §7.7）：
//   fresh   → 「实时」（age < 60s）/ 「X 分钟前更新」
//   cached  → 「缓存数据 · X 前更新」
//   expired → 「旧快照 · X 前更新」
//   error   → 「数据源暂不可用，使用缓存」
//   missing → 「尚未更新」
export function freshnessLabel({ state = "missing", ageSeconds = null } = {}) {
  if (state === "error") return FRESHNESS_STATUS_TEXT.error;
  const age = formatAge(ageSeconds);
  if (state === "fresh") {
    const seconds = Number(ageSeconds);
    if (!Number.isFinite(seconds) || seconds < 60) return FRESHNESS_STATUS_TEXT.fresh;
    return `${age}更新`;
  }
  if (state === "cached") return age ? `${FRESHNESS_STATUS_TEXT.cached} · ${age}更新` : FRESHNESS_STATUS_TEXT.cached;
  if (state === "expired") return age ? `${FRESHNESS_STATUS_TEXT.expired} · ${age}更新` : FRESHNESS_STATUS_TEXT.expired;
  return FRESHNESS_STATUS_TEXT.missing;
}

export function ageSecondsFrom(timestamp) {
  const date = snapshotInstant(timestamp);
  if (!date) return null;
  const ms = Date.now() - date.getTime();
  return Number.isFinite(ms) && ms >= 0 ? ms / 1000 : null;
}

function snapshotInstant(value) {
  if (typeof value === "string") {
    // A date or timezone-free wall clock does not identify an instant. Do not
    // let the browser's locale turn either into an apparently precise UTC time.
    const parts = value.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.\d{1,9})?)?(?:Z|[+-]\d{2}:?\d{2})$/i);
    if (!parts) return null;
    const [, y, m, d, h, min, sec = "0"] = parts;
    const calendar = new Date(0);
    calendar.setUTCFullYear(Number(y), Number(m) - 1, Number(d));
    if (calendar.getUTCFullYear() !== Number(y) || calendar.getUTCMonth() !== Number(m) - 1
      || calendar.getUTCDate() !== Number(d) || Number(h) > 23 || Number(min) > 59 || Number(sec) > 59) return null;
  } else if (!(value instanceof Date) && !(typeof value === "number" && Number.isSafeInteger(value))) {
    return null;
  }
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date : null;
}

export function formatSnapshotTime(timestamp) {
  const date = snapshotInstant(timestamp);
  return date ? `${date.toISOString().slice(0, 16).replace("T", " ")} UTC` : "—";
}

// 治理栏「快照时间」的统一 detail 文案：时间戳本身留在 value，
// 新旧程度只说这一句（替换过去「UTC · 当前研究快照」之类的自造措辞）。
export function snapshotFreshnessDetail(timestamp, ttlSeconds = FRESHNESS_DEFAULT_TTL_SECONDS) {
  const age = ageSecondsFrom(timestamp);
  const state = freshnessState(age, ttlSeconds);
  return freshnessLabel({ state, ageSeconds: age });
}
