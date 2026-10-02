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

export function formatAge(ageSeconds) {
  const value = Number(ageSeconds);
  if (!Number.isFinite(value) || value < 0) return "";
  if (value < 60) return `${Math.round(value)} 秒前`;
  if (value < 3600) return `${Math.round(value / 60)} 分钟前`;
  if (value < 86400) return `${Math.round(value / 3600)} 小时前`;
  return `${Math.round(value / 86400)} 天前`;
}

export function freshnessState(ageSeconds, ttlSeconds = FRESHNESS_DEFAULT_TTL_SECONDS) {
  const age = Number(ageSeconds);
  const ttl = Number(ttlSeconds);
  if (!Number.isFinite(age) || age < 0) return "missing";
  if (Number.isFinite(ttl) && age <= ttl) return "fresh";
  if (age <= EXPIRED_AFTER_SECONDS) return "cached";
  return "expired";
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
  const ms = Date.now() - new Date(timestamp).getTime();
  return Number.isFinite(ms) && ms >= 0 ? ms / 1000 : null;
}

// 治理栏「快照时间」的统一 detail 文案：时间戳本身留在 value，
// 新旧程度只说这一句（替换过去「UTC · 当前研究快照」之类的自造措辞）。
export function snapshotFreshnessDetail(timestamp, ttlSeconds = FRESHNESS_DEFAULT_TTL_SECONDS) {
  const age = ageSecondsFrom(timestamp);
  const state = freshnessState(age, ttlSeconds);
  return `${freshnessLabel({ state, ageSeconds: age })} · UTC`;
}
