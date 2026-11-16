import { mountAutomaticRead } from "../ui/automaticRead.js";
import { api, invalidateCache, requestJson } from "../core/api.js";
import { appState, persistState } from "../core/state.js";
import {
  escapeHtml,
  formatDateOnly,
  formatDateTime,
  revealStagger,
  setRoot,
  skeletonPhaseStyle,
} from "../core/dom.js";
import { mountDropdown } from "../ui/dropdown.js";
import { renderDisclosureToggle } from "../ui/disclosure.js";

let autoSyncedEvents = false;
let translationPollTimer = null;
let translationPollController = null;
const translatedEvents = new Map();
const TRANSLATION_POLL_INTERVAL_MS = 1000;

// 渲染去重:上一次渲染的指纹 + 缓存。无变化的刷新直接跳过 innerHTML 重建。
let lastFeedFingerprint = null;
let lastCalendarFingerprint = "";
let orderedItemsCache = [];
// 供给日历缓存(60s),避免每次 load 都重复请求同一批节点。
let calendarCachePayload = null;
let calendarCacheAt = 0;
let calendarCacheState = null;
const CALENDAR_TTL_MS = 60 * 1000;
// 当前供给日历筛选值(模块级,筛选切换时局部更新 list 容器)。
let currentCalendarFilter = "all";
let isSupplyCalendarCollapsed = true;
// 竞态防护:进行中的 load 请求统一走一个 AbortController。
let loadController = null;

const SUPPLY_FILTER_LABELS = {
  all: "全部解锁节点",
  scheduled_unlock: "计划解锁",
  committed_claim: "承诺领取",
  actual_claim: "实际领取",
  unstaking_maturity: "解质押到期",
  sellable_or_exchange_inflow: "可售 / 流入",
  restaked_or_absorbed: "重新质押 / 已吸收",
};

export function decodePossiblyBrokenText(value) {
  if (typeof value !== "string" || !value) return value;
  return value
    .replace(/\uFFFDs/g, "'s")
    .replace(/\u25A1s/g, "'s")
    .replace(/\uFFFD([^']{2,80}?)\uFFFD/g, '"$1"')
    .replace(/\uFFFD/g, "'")
    .replace(new RegExp("\\u95b3\\u30e6\\u7368", "g"), "'s")
    .replace(new RegExp("\\u95b3\\?", "g"), "'")
    .replace(/\s{2,}/g, " ")
    .trim();
}

function text(value, fallback = "-") {
  if (value === null || value === undefined || value === "") return fallback;
  return decodePossiblyBrokenText(String(value));
}

function groupEvents(items) {
  const groups = { macro: [], exchange: [], other: [] };
  items.forEach((item) => {
    if (item.category === "macro" || item.category === "regulatory") {
      groups.macro.push(item);
    } else if (item.category === "exchange") {
      groups.exchange.push(item);
    } else {
      groups.other.push(item);
    }
  });
  return groups;
}

function eventCategoryLabel(value) {
  if (value === "macro") return "宏观";
  if (value === "regulatory") return "监管";
  if (value === "exchange") return "交易所";
  return "其他";
}

function eventCategoryKey(value) {
  return ["macro", "regulatory", "exchange"].includes(value) ? value : "other";
}

function translationStatusLabel(value) {
  const mapping = {
    translated: "",
    pending: "翻译中",
    queued: "翻译中",
    skipped: "无需翻译",
    disabled: "",
    error: "译文暂缺",
    failed: "译文暂缺",
  };
  return mapping[value] ?? "";
}

function translationChipMarkup(payload, item) {
  if (!appState.translateEvents) return "";
  const status = payload.translation_status || item.translation_status || "";
  const label = translationStatusLabel(status);
  if (!label) return "";
  const isBusy = status === "pending" || status === "queued";
  const isFailure = status === "error" || status === "failed";
  const dot = isBusy ? `<span class="translation-dot" aria-hidden="true"></span>` : "";
  const reason = payload.translation_error === "tencent_tmt_text_too_long"
    ? "长文译文暂缺，系统将自动重试；当前保留原文。"
    : "译文暂缺，系统将自动重试；当前保留原文。";
  return `<span class="status-chip chip-translating"${isFailure ? ` title="${escapeHtml(reason)}"` : ""}>${dot}${escapeHtml(label)}</span>`;
}

function relatedAssetNames(instrumentIds) {
  return [...new Set((instrumentIds || []).map(value => {
    const raw = String(value || "").trim();
    const known = appState.instruments.find(item => item.id.toLowerCase() === raw.toLowerCase());
    if (known) return known.code;
    const pair = raw.match(/^([a-z0-9]+)[-_/](?:usdt|usdc|usd|btc|eth)(?:[-_](?:perp|swap|spot|\d{6,8}))?$/i);
    return pair ? pair[1].toUpperCase() : /^[a-z0-9]{1,15}$/i.test(raw) ? raw.toUpperCase() : "";
  }).filter(Boolean))].join(" · ");
}

function feedRecordTime(item) {
  return item.payload_json?.source_published_at || item.ts_event;
}

function feedRecordOrder(item) {
  const value = Date.parse(feedRecordTime(item));
  return Number.isFinite(value) ? value : 0;
}

function feedAgeNotice(items) {
  if (!items.length) return "";
  // Older feed rows can contain a generated timestamp from before source-time
  // provenance was recorded. Keep the row but do not assert its time is known.
  const legacyTime = items.some((item) => item.payload_json?.feed_url &&
    !["published", "updated"].includes(item.payload_json?.source_event_time_kind));
  const legacyNotice = legacyTime ? "部分新闻的历史记录时间来源暂无法核验。" : "";
  const now = Date.now();
  const times = items.map((item) => {
    const sourceTime = feedRecordTime(item);
    return sourceTime ? Date.parse(sourceTime) : NaN;
  }).filter((value) => Number.isFinite(value) && value <= now);
  if (!times.length) return "新闻记录时间暂不可核验。";
  const latest = Math.max(...times);
  if (now - latest <= 7 * 24 * 60 * 60 * 1000) return legacyNotice;
  return `当前可识别的最新新闻记录于 ${formatDateOnly(new Date(latest))}，请留意时间。${legacyNotice}`;
}

function renderEventFeed(items, expandedSummaries = new Set()) {
  const ageNotice = feedAgeNotice(items);
  const cards = items.length
    ? items
        .map((item) => {
          const payload = item.payload_json || {};
          const useTranslation = appState.translateEvents;
          const title =
            useTranslation && (payload.translated_title || item.translated_title)
              ? payload.translated_title || item.translated_title
              : item.title;
          const summary = text(
            useTranslation && (payload.translated_summary || item.translated_summary)
              ? payload.translated_summary || item.translated_summary
              : item.summary,
            "",
          );
          const repeatsTitle = summary.replace(/\s+/g, " ").trim() === String(title || "").replace(/\s+/g, " ").trim();
          // 2026-08-11: 冻结状态标记 + 按钮
          const isFrozen = item.is_frozen === true;
          const frozenClass = isFrozen ? " is-frozen" : "";
          const expanded = expandedSummaries.has(item.event_id);
          const summaryId = `event-summary-${item.event_id}`;
          const relatedAssets = relatedAssetNames(item.instrument_ids);
          return `
            <article class="event-card event-feed-item${frozenClass}${expanded ? " is-summary-expanded" : ""}" data-event-id="${escapeHtml(item.event_id || "")}">
              <div class="event-feed-meta">
                <div class="event-feed-tags">
                  <span class="status-chip" data-event-category="${eventCategoryKey(item.category)}">${escapeHtml(eventCategoryLabel(item.category))}</span>
                  ${item.source ? `<span class="event-feed-source">${escapeHtml(text(item.source, ""))}</span>` : ""}
                  ${translationChipMarkup(payload, item)}

                </div>
                <div class="event-feed-meta-right">
                  <small title="${payload.source_published_at ? "发布时间" : "记录时间"}">${escapeHtml(formatDateOnly(feedRecordTime(item)))}</small>

                </div>
              </div>
              <strong>${escapeHtml(text(title, "-"))}</strong>
              ${summary && !repeatsTitle ? `<p id="${escapeHtml(summaryId)}" data-event-summary-text>${escapeHtml(summary)}</p><button type="button" class="ghost-button compact event-summary-toggle" data-event-summary="${escapeHtml(item.event_id || "")}" aria-controls="${escapeHtml(summaryId)}" aria-expanded="${expanded}" aria-label="${expanded ? "收起新闻摘要" : "展开新闻摘要"}" hidden>${expanded ? "收起" : "展开"}</button>` : ""}
              ${relatedAssets ? `<small class="event-feed-related">关联品种：${escapeHtml(relatedAssets)}</small>` : ""}
            </article>
          `;
        })
        .join("")
    : '<div class="compact-empty">当前信息流暂无内容。</div>';

  return `
    <article class="card events-feed-card">
      <div class="section-head">
        <div>
          <h2>新闻</h2>
        </div>
        <div class="events-feed-actions">
          <button id="events-translate-toggle" class="ghost-button compact" type="button">${appState.translateEvents ? "关闭中文翻译" : "开启中文翻译"}</button>

        </div>
      </div>
      ${ageNotice ? `<p class="events-age-notice muted" role="status">${escapeHtml(ageNotice)}</p>` : ""}
      <div class="event-feed">${cards}</div>
    </article>
  `;
}

function renderEventFeedLoading() {
  const rows = Array.from({ length: 6 }, (_, index) => `
    <div class="event-stream-skeleton-row" style="--event-row: ${index}" aria-hidden="true">
      <span class="event-stream-skeleton-dot"></span>
      <span class="event-stream-skeleton-copy">
        <i style="${skeletonPhaseStyle(index * 3)}"></i>
        <i style="${skeletonPhaseStyle(index * 3 + 1)}"></i>
        <i style="${skeletonPhaseStyle(index * 3 + 2)}"></i>
      </span>
    </div>
  `).join("");
  return `
    <article class="card events-feed-card events-feed-loading" role="status" aria-label="正在接入市场信息流">
      <div class="event-feed-loading-head">
        <div>
          <h2>正在接入信息流</h2>
        </div>
        <div class="events-feed-actions">
          <button id="events-translate-toggle" class="ghost-button compact" type="button">${appState.translateEvents ? "关闭中文翻译" : "开启中文翻译"}</button>

        </div>
      </div>
      <div class="event-stream-skeleton">${rows}</div>
    </article>
  `;
}

function setFeedBusy(isBusy) {
  const feed = document.getElementById("events-feed");
  if (!feed) return;
  feed.classList.toggle("is-syncing", isBusy);
  feed.setAttribute("aria-busy", String(isBusy));
}

function supplyNodeLabel(value) {
  const labels = {
    scheduled_unlock: "计划解锁",
    committed_claim: "承诺领取",
    actual_claim: "实际领取",
    unstaking_started: "发起解质押",
    unstaking_maturity: "解质押到期",
    sellable_or_exchange_inflow: "可售 / 交易所流入",
    restaked_or_absorbed: "重新质押 / 已吸收",
  };
  return labels[value] || value;
}

function supplyCalendarDateParts(value, precision = "timestamp") {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return { year: "未知年份", monthDay: "--/--", weekday: "日期待确认" };
  }
  const dayOnly = precision === "day";
  const year = String(dayOnly ? date.getUTCFullYear() : date.getFullYear());
  const month = String((dayOnly ? date.getUTCMonth() : date.getMonth()) + 1).padStart(2, "0");
  const day = String(dayOnly ? date.getUTCDate() : date.getDate()).padStart(2, "0");
  const weekday = new Intl.DateTimeFormat("zh-CN", { weekday: "short", ...(dayOnly ? {timeZone:"UTC"} : {}) }).format(date);
  return { year, monthDay: `${month}/${day}`, weekday };
}

function isUpcomingSupplyNode(item, now = Date.now()) {
  const event = new Date(item?.event_at);
  if (Number.isNaN(event.getTime())) return false;
  if (item.event_time_precision === "day") {
    // A day-only record is not an asserted midnight release time.
    return Date.UTC(event.getUTCFullYear(), event.getUTCMonth(), event.getUTCDate() + 1) > now;
  }
  return event.getTime() >= now;
}

function supplyCalendarCoverageDate(item) {
  if (!item) return "-";
  const parts = supplyCalendarDateParts(item.event_at, item.event_time_precision);
  return parts.year === "未知年份" ? "-" : `${parts.year}/${parts.monthDay}`;
}

function supplyInstrumentLabel(value) {
  const raw = text(value, "-");
  return raw
    .replace(/-usdt-perp$/i, " 永续")
    .replace(/-/g, " ")
    .replace(/\bperp\b/i, "永续");
}

function supplyEvidenceLabel(snapshotId) {
  const value = text(snapshotId, "");
  if (!value) return "证据待补充";
  if (value.toLowerCase().includes("whitepaper")) return "白皮书快照";
  return "研究快照";
}

function compactNumber(value, maximumFractionDigits = 2) {
  if (value === null || value === undefined || value === "") return "-";
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return "-";
  return new Intl.NumberFormat("zh-CN", {
    notation: "compact",
    maximumFractionDigits,
  }).format(numeric);
}

function supplyQuantityLabel(item) {
  if (item.unlock_quantity === null || item.unlock_quantity === undefined) return "数量待确认";
  return `${compactNumber(item.unlock_quantity)} ${item.asset || ""}`.trim();
}

function usdValueLabel(value) {
  if (value === null || value === undefined || value === "") return "价值待确认";
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return "价值待确认";
  return `US$${compactNumber(numeric)}`;
}

function markPriceLabel(value, priceAsOf) {
  if (value === null || value === undefined || value === "") return "现价待确认";
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return "现价待确认";
  const priceTime = formatDateTime(priceAsOf);
  return `按 US$${new Intl.NumberFormat("en-US", { maximumFractionDigits: 4 }).format(numeric)} · ${priceTime === "-" ? "价格时间未知" : `价格截至 ${priceTime}`}`;
}

function supplyCalendarListHtml(items, filter = "all") {
  const visible = filter === "all"
    ? items
    : items.filter((item) => item.node_type === filter);
  if (!visible.length) {
    return '<div class="compact-empty">当前筛选范围内没有未来供给事件。</div>';
  }
  const groups = new Map();
  visible.forEach((item) => {
    const parts = supplyCalendarDateParts(item.event_at, item.event_time_precision);
    if (!groups.has(parts.year)) groups.set(parts.year, []);
    groups.get(parts.year).push({ item, parts });
  });

  return [...groups.entries()].map(([year, entries], groupIndex) => `
    <section class="supply-calendar-year" aria-labelledby="supply-year-${escapeHtml(year)}">
      <header class="supply-calendar-year-head">
        <strong id="supply-year-${escapeHtml(year)}">${escapeHtml(year)}</strong>
        <span>${entries.length} 个节点</span>
      </header>
      <div class="supply-calendar-ledger">
        ${entries.map(({ item, parts }, index) => `
          <article class="supply-calendar-node ${groupIndex === 0 && index === 0 ? "is-next" : ""}"
                   data-node-type="${escapeHtml(item.node_type)}">
            <time datetime="${escapeHtml(item.event_at)}" class="supply-calendar-date">
              <strong>${escapeHtml(parts.monthDay)}</strong>
              <span>${escapeHtml(parts.weekday)}</span>
            </time>
            <span class="supply-calendar-track" aria-hidden="true">
              <span class="supply-node-dot is-${escapeHtml(item.node_type)}"></span>
            </span>
            <div class="supply-calendar-event">
              <span class="supply-calendar-kicker">${groupIndex === 0 && index === 0 ? "NEXT NODE" : "SUPPLY NODE"}</span>
              <strong>${escapeHtml(supplyNodeLabel(item.node_type))}</strong>
              <small>${escapeHtml(item.allocation || "分配对象待确认")}</small>
            </div>
            <div class="supply-calendar-asset">
              <span>${escapeHtml(item.asset || "-")}</span>
              <small>${escapeHtml(supplyInstrumentLabel(item.instrument_id))}</small>
            </div>
            <div class="supply-calendar-amount">
              <span>${escapeHtml(supplyQuantityLabel(item))}</span>
              <small>${item.release_pct === null || item.release_pct === undefined ? "占比待确认" : `释放进度 ${escapeHtml(String(item.release_pct))}%`}</small>
            </div>
            <div class="supply-calendar-value">
              <span>${escapeHtml(usdValueLabel(item.market_value))}</span>
              <small>${escapeHtml(markPriceLabel(item.mark_price, item.price_as_of))}</small>
            </div>
            <div class="supply-calendar-evidence" title="${escapeHtml(item.snapshot_id || "")}">
              <span>${escapeHtml(supplyEvidenceLabel(item.snapshot_id))}</span>
              <small>${escapeHtml(item.source || "事件证据")}</small>
            </div>
          </article>
        `).join("")}
      </div>
    </section>
  `).join("");
}

function supplyCoverageHtml(coverage) {
  if (!coverage.length) return "";
  return `
    <aside class="supply-calendar-coverage" aria-label="未排期资产">
      <div class="supply-coverage-intro">
        <span class="supply-calendar-kicker">UNSCHEDULED COVERAGE</span>
        <strong>无可核验日期</strong>
      </div>
      <div class="supply-coverage-assets">${coverage.map((item) => `
        <div class="supply-coverage-asset">
          <div><strong>${escapeHtml(item.asset)}</strong><small>${escapeHtml(supplyInstrumentLabel(item.instrument_id))}</small></div>
          <div><strong>${item.remaining_quantity === null || item.remaining_quantity === undefined ? "数量待核验" : `${escapeHtml(compactNumber(item.remaining_quantity))} ${escapeHtml(item.asset)}`}</strong><small>未排期余额</small></div>
          <div><strong>${escapeHtml(usdValueLabel(item.market_value))}</strong><small>${escapeHtml(markPriceLabel(item.mark_price, item.price_as_of))}</small></div>
          <div><strong>${item.schedule_status === "source_unavailable" ? "计划来源待补齐" : "暂无已核验排期"}</strong><small>${escapeHtml(item.note || item.source || "来源待确认")}</small></div>
        </div>
      `).join("")}</div>
    </aside>
  `;
}

function renderSupplyCalendarCard(items, coverage = [], filter = "all") {
  const filteredItems = filter === "all" ? items : items.filter((item) => item.node_type === filter);
  const assetCount = new Set([
    ...filteredItems.map((item) => item.asset),
    ...coverage.map((item) => item.asset),
  ].filter(Boolean)).size;
  const lastEvent = filteredItems.at(-1);
  const coverageEnd = supplyCalendarCoverageDate(lastEvent);
  return `
    <article class="card supply-calendar-card ${isSupplyCalendarCollapsed ? "is-collapsed" : ""}">
      <div class="section-head">
        <div>
          <h2>质押解锁日历</h2>
          <p class="section-summary">计划解锁与解质押到期 · 数量为代币，市值按本地价格估算。</p>
        </div>
        <div class="supply-calendar-actions">
          <button class="dropdown supply-calendar-filter"
                  data-dropdown-id="supply-calendar-filter"
                  data-dropdown-size="compact"
                  type="button"
                  aria-label="解锁事件类型"
                  aria-haspopup="listbox"
                  aria-expanded="false">
            <span class="dropdown-icon" data-slot="icon" hidden></span>
            <span class="dropdown-label">${escapeHtml(SUPPLY_FILTER_LABELS[filter] || SUPPLY_FILTER_LABELS.all)}</span>
            <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
          </button>
          ${renderDisclosureToggle({
            controls: "supply-calendar-body",
            expanded: !isSupplyCalendarCollapsed,
            expandLabel: "展开日历",
            collapseLabel: "收起日历",
            className: "supply-calendar-toggle",
          })}
        </div>
      </div>
      <div id="supply-calendar-body" class="supply-calendar-body" ${isSupplyCalendarCollapsed ? "hidden" : ""}>
        <div class="supply-calendar-summary" aria-label="日历摘要">
          <span><small>已排期节点</small><strong>${filteredItems.length}</strong><em>个节点</em></span>
          <span><small>覆盖资产</small><strong>${assetCount}</strong><em>个资产</em></span>
          <span><small>排期覆盖至</small><strong>${escapeHtml(coverageEnd)}</strong><em>日历日期</em></span>
        </div>
        ${supplyCoverageHtml(coverage)}
        <div class="supply-calendar-list">${supplyCalendarListHtml(items, filter)}</div>
      </div>
    </article>
  `;
}

function bindSupplyCalendarControls(root, items, coverage) {
  const filterRoot = root.querySelector('.dropdown[data-dropdown-id="supply-calendar-filter"]');
  if (filterRoot) {
    mountDropdown(filterRoot, {
      items: Object.entries(SUPPLY_FILTER_LABELS).map(([value, label]) => ({ value, label })),
      value: currentCalendarFilter,
      placeholder: "选择事件类型",
      density: "compact",
      maxVisibleItems: 7,
      onChange: (v) => {
        currentCalendarFilter = v;
        // 局部更新:只重建列表容器,保留 dropdown 实例与卡片外壳。
        const upcoming = items.filter((item) => isUpcomingSupplyNode(item));
        const list = root.querySelector(".supply-calendar-list");
        if (list) list.innerHTML = supplyCalendarListHtml(upcoming, v);
        const selected = v === "all" ? upcoming : upcoming.filter((item) => item.node_type === v);
        const summary = root.querySelector(".supply-calendar-summary");
        if (summary) {
          const assets = new Set([
            ...selected.map((item) => item.asset),
            ...coverage.map((item) => item.asset),
          ].filter(Boolean)).size;
          const end = supplyCalendarCoverageDate(selected.at(-1));
          summary.innerHTML = `
            <span><small>当前视图</small><strong>${selected.length}</strong><em>个节点</em></span>
            <span><small>涉及资产</small><strong>${assets}</strong><em>个资产</em></span>
            <span><small>覆盖至</small><strong>${escapeHtml(end)}</strong><em>日历日期</em></span>
          `;
        }
      },
    });
  }
  root.querySelector(".supply-calendar-toggle")?.addEventListener("click", () => {
    isSupplyCalendarCollapsed = !isSupplyCalendarCollapsed;
    const upcoming = items.filter((item) => isUpcomingSupplyNode(item));
    root.innerHTML = renderSupplyCalendarCard(upcoming, coverage, currentCalendarFilter);
    bindSupplyCalendarControls(root, upcoming, coverage);
    if (isSupplyCalendarCollapsed) {
      document.getElementById("events-feed")?.scrollIntoView({ block: "start", behavior: "smooth" });
    }
  });
}

function stopTranslationPolling() {
  translationPollController?.abort();
  translationPollController = null;
  if (translationPollTimer) {
    window.clearTimeout(translationPollTimer);
    translationPollTimer = null;
  }
}

function abortInFlightLoad() {
  if (loadController) {
    loadController.abort();
    loadController = null;
  }
}

function fingerprintFeed(items) {
  // 渲染指纹:事件正文 + 翻译状态任一变化都会产生新指纹,否则跳过重建。
  return `${appState.translateEvents}:${feedAgeNotice(items)}:` + items
    .map((it) => {
      const p = it.payload_json || {};
      return [
        it.event_id || "",
        it.ts_event || "",
        it.title || "",
        it.summary || "",
        it.is_frozen === true,
        p.source_event_time_kind || "",
        p.source_published_at || "",
        p.translated_title || "",
        p.translated_summary || "",
        p.translation_status || "",
      ].join("|");
    })
    .join("\n");
}

function mergeFeedItems(items) {
  return items.map((item) => {
    const sourceKey = JSON.stringify([item.title || "", item.summary || ""]);
    const previous = translatedEvents.get(item.event_id);
    const payload = { ...(item.payload_json || {}) };
    const sameLanguage = !payload.translation_target_language || !previous?.payload.translation_target_language
      || payload.translation_target_language === previous.payload.translation_target_language;
    const previousComplete = previous?.payload.translation_status === "translated"
      && ["title", "summary"].every((field) => {
        const source = item[field] || "";
        const value = previous.payload[`translated_${field}`];
        return !(/[A-Za-z]{3,}/.test(source) && !/[\u3400-\u9fff]/.test(source))
          || Boolean(value && value !== source);
      });
    if (previous?.sourceKey === sourceKey && sameLanguage && previousComplete) {
      for (const field of ["translated_title", "translated_summary", "translation_provider", "translation_target_language"]) {
        if (!payload[field] && previous.payload[field]) payload[field] = previous.payload[field];
      }
      if (previous.payload.translation_status === "translated") payload.translation_status = "translated";
    }
    // Keep a content-bound record even while the view is showing originals.
    translatedEvents.set(item.event_id, { sourceKey, payload });
    while (translatedEvents.size > 500) translatedEvents.delete(translatedEvents.keys().next().value);
    return { ...item, payload_json: payload };
  });
}

function hasPendingTranslations(includeTerminal = false) {
  return orderedItemsCache.some((item) => {
    const payload = item.payload_json || {};
    // 'disabled' also describes an originals-only API projection. On first
    // enabling, read stored translations before deciding whether work remains.
    if (!includeTerminal && ["error", "failed", "skipped"].includes(payload.translation_status)) return false;
    if (["pending", "queued"].includes(payload.translation_status)) return true;
    return ["title", "summary"].some((field) => {
      const source = item[field] || "";
      return /[A-Za-z]{3,}/.test(source) && !/[\u3400-\u9fff]/.test(source)
        && (!payload[`translated_${field}`] || payload[`translated_${field}`] === source);
    });
  });
}

async function ensureCalendar(force = false, signal) {
  const now = Date.now();
  if (!force && !calendarCacheState && calendarCachePayload && now - calendarCacheAt < CALENDAR_TTL_MS) return calendarCachePayload;
  try {
    const payload = await api.getSupplyEventCalendar({ force: force || Boolean(calendarCacheState), signal });
    if (signal?.aborted) throw signal.reason;
    calendarCachePayload = payload;
    calendarCacheAt = Date.now();
    calendarCacheState = null;
    return payload;
  } catch (error) {
    if (error?.name === "AbortError") throw error;
    // An outage must not turn the last known calendar into a cached empty list.
    calendarCacheState = calendarCachePayload ? "stale" : "unavailable";
    return { ...(calendarCachePayload || { items: [] }), availability: calendarCacheState };
  }
}

export async function renderMarketEvents({ commands } = {}) {
  const pageLifetime = new AbortController();
  const expandedSummaries = new Set();

  let feedController = null;
  let feedRevision = 0;

  commands?.register({ id: "events:focus-feed", label: "聚焦事件列表", run: () => { const feed = document.getElementById("events-feed"); feed?.setAttribute("tabindex", "-1"); feed?.focus(); } });
  stopTranslationPolling();
  abortInFlightLoad();
  // The page DOM is rebuilt on every SPA entry, while module-level fingerprints
  // survive. Reset them so an unchanged cached payload still repaints the new
  // page instead of leaving the feed shell blank.
  lastFeedFingerprint = null;
  lastCalendarFingerprint = "";
  setRoot(`
    <section id="events-supply-calendar"></section>
    <!-- Recoverable notices live here; all feed actions stay in its header. -->
    <div class="events-actions-bar" id="events-actions-bar"></div>
    <div class="events-workbench-layout">
      <section class="events-feed-shell" id="events-feed" aria-busy="true">${renderEventFeedLoading()}</section>
    </div>
  `);

  function syncSummaryToggles() {
    // Measure the whole feed before changing visibility, so long feeds incur
    // one layout pass. Explicit expansion keeps hover and keyboard focus still.
    const rows = [...document.querySelectorAll("#events-feed .event-feed-item")].map((card) => {
      const summary = card.querySelector("[data-event-summary-text]");
      return { button: card.querySelector("[data-event-summary]"), show: summary
        && (expandedSummaries.has(card.dataset.eventId) || summary.scrollHeight > summary.clientHeight + 1) };
    });
    rows.forEach(({ button, show }) => { if (button) button.hidden = !show; });
  }
  let feedWidth = 0;
  const feedObserver = new ResizeObserver(() => {
    const width = document.getElementById("events-feed")?.clientWidth;
    if (!width || width === feedWidth || pageLifetime.signal.aborted) return;
    feedWidth = width;
    syncSummaryToggles();
  });
  feedObserver.observe(document.getElementById("events-feed"));
  pageLifetime.signal.addEventListener("abort", () => feedObserver.disconnect(), { once: true });

  function paintFeed() {
    const feed = document.getElementById("events-feed");
    if (!feed || pageLifetime.signal.aborted) return;
    const currentIds = new Set(orderedItemsCache.map((item) => item.event_id));
    for (const id of expandedSummaries) if (!currentIds.has(id)) expandedSummaries.delete(id);
    feed.innerHTML = renderEventFeed(orderedItemsCache, expandedSummaries);
    syncSummaryToggles();
  }

  const renderStatus = (message, tone = "neutral") => {
    const anchor = document.getElementById("events-actions-bar");
    anchor?.querySelector(".events-cache-notice")?.remove();
    if (anchor && (tone === "warning" || tone === "error")) {
      const note = document.createElement("p");
      note.className = "events-cache-notice muted";
      note.setAttribute("role", "status");
      note.textContent = message;
      anchor.appendChild(note);
    }
  };

  const clearStatus = () => {
    // No-op — status bar removed.
  };

  async function load(force = false, outerSignal = pageLifetime.signal) {
    const revision = ++feedRevision;
    feedController?.abort();
    const controller = new AbortController();
    abortInFlightLoad();
    loadController = controller;
    const signal = AbortSignal.any([controller.signal, pageLifetime.signal, outerSignal]);
    if (force) invalidateCache("/marketevents");

    // Calendar availability must not delay the independent news feed.
    const calendarTask = ensureCalendar(force, signal).catch(() => null);
    const response = await api.getMarketEvents(50, appState.translateEvents, { force, signal });
    if (signal.aborted || loadController !== controller) return orderedItemsCache;
    const items = revision === feedRevision ? mergeFeedItems(response.items || response || []) : [];

    // Feed:无变化跳过重建(避免 ttl 过期但数据相同时的重复 innerHTML)。
    const feedFingerprint = fingerprintFeed(items);
    if (revision === feedRevision && feedFingerprint !== lastFeedFingerprint) {
      lastFeedFingerprint = feedFingerprint;
      orderedItemsCache = [...items].sort((left, right) => feedRecordOrder(right) - feedRecordOrder(left));
      paintFeed();
      revealStagger(document.getElementById("events-feed"), { selector: ".event-card" });
      setFeedBusy(false);
    }
    syncTranslationRetry();
    if (revision === feedRevision && appState.translateEvents && hasPendingTranslations()) pollTranslations();

    const calendarPayload = await calendarTask;
    if (signal.aborted || loadController !== controller) return orderedItemsCache;
    // 供给日历:单独指纹,变化时只重建日历卡。
    // Cached calendars can cross an event boundary while the user is away.
    const calendarItems = (calendarPayload?.items || []).filter((item) => isUpcomingSupplyNode(item));
    const calendarCoverage = calendarPayload?.coverage || [];
    const calFingerprint = JSON.stringify({ items: calendarItems, coverage: calendarCoverage, availability: calendarPayload?.availability });
    if (calFingerprint !== lastCalendarFingerprint) {
      lastCalendarFingerprint = calFingerprint;
      const calendarRoot = document.getElementById("events-supply-calendar");
      calendarRoot.innerHTML = renderSupplyCalendarCard(calendarItems, calendarCoverage, currentCalendarFilter);
      if (calendarPayload?.availability) calendarRoot.insertAdjacentHTML("beforeend", `<p role="status" class="muted">${calendarPayload.availability === "stale" ? "解锁日历更新未完成，已保留上次数据。" : "解锁日历暂不可用，系统将自动重读。"}</p>`);
      bindSupplyCalendarControls(calendarRoot, calendarItems, calendarCoverage);
    }
    renderStatus("数据已就绪", "success");
    return orderedItemsCache;
  }

  // 只更新信息流容器(翻译开关切换时用,不重建 metrics/日历)。
  function repaintFeed() {
    lastFeedFingerprint = fingerprintFeed(orderedItemsCache);
    const feed = document.getElementById("events-feed");
    if (feed && !pageLifetime.signal.aborted) paintFeed();
    syncTranslationRetry();
  }

  async function loadFeed(force = false, signal = pageLifetime.signal) {
    const revision = ++feedRevision;
    feedController?.abort();
    const controller = new AbortController();
    feedController = controller;
    const abort = () => controller.abort();
    signal.addEventListener("abort", abort, { once: true });
    if (signal.aborted) controller.abort();
    try {
      const response = await api.getMarketEvents(50, appState.translateEvents, { force, signal: controller.signal });
      if (controller.signal.aborted || pageLifetime.signal.aborted || revision !== feedRevision) return;
      const items = mergeFeedItems(response.items || response || []);
      const firstContent = !orderedItemsCache.length;
      orderedItemsCache = [...items].sort((a, b) => feedRecordOrder(b) - feedRecordOrder(a));
      repaintFeed();
      if (firstContent) revealStagger(document.getElementById("events-feed"), { selector: ".event-card" });
    } finally {
      signal.removeEventListener("abort", abort);
    }
  }

  function pollTranslations() {
    stopTranslationPolling();
    renderStatus("翻译中", "loading");
    const controller = new AbortController();
    translationPollController = controller;
    let pollCount = 0;
    const tick = async () => {
      if (controller.signal.aborted || pageLifetime.signal.aborted || !appState.translateEvents) return;
      try {
        // Refresh visible records each tick; unrelated jobs must not hold all
        // completed translations behind a global 'pending == 0' gate.
        await loadFeed(true, controller.signal);
        if (controller.signal.aborted || !hasPendingTranslations()) return;
        const status = await api.getMarketEventTranslationStatus({ signal: controller.signal });
        if (controller.signal.aborted || status.disabled) return;
        if (++pollCount >= 120) { queueTranslationRecovery(); return; }
        translationPollTimer = window.setTimeout(tick, TRANSLATION_POLL_INTERVAL_MS);
      } catch (error) {
        if (error?.name !== "AbortError" && !pageLifetime.signal.aborted) queueTranslationRecovery();
      }
    };
    translationPollTimer = window.setTimeout(tick, TRANSLATION_POLL_INTERVAL_MS);
  }

  function syncTranslationRetry() {
    const failed = appState.translateEvents && orderedItemsCache.some((item) =>
      ["error", "failed"].includes(item.payload_json?.translation_status));
    if (failed) queueTranslationRecovery();
    else document.getElementById("events-continue-translate")?.remove();
  }

  let translationRecoveryQueued = false, lastTranslationRecovery = 0;
  function queueTranslationRecovery() { translationRecoveryQueued = true; }

  // 2026-09-04: 刷新/翻译按钮由 renderEventFeed 生成,feed 指纹重建会替换
  // 按钮 DOM。直接绑定会在第一次重建后失效(点击静默无响应),改为挂在
  // #events-feed 外层 shell 的一次性事件委托;委托监听器随 pageLifetime
  // signal 一并清理。
  document.getElementById("events-feed")?.addEventListener("click", (ev) => {
    const summaryToggle = ev.target.closest("[data-event-summary]");
    if (summaryToggle) {
      const id = summaryToggle.dataset.eventSummary;
      const expanded = !expandedSummaries.has(id);
      if (expanded) expandedSummaries.add(id); else expandedSummaries.delete(id);
      summaryToggle.closest(".event-feed-item")?.classList.toggle("is-summary-expanded", expanded);
      summaryToggle.setAttribute("aria-expanded", String(expanded));
      summaryToggle.setAttribute("aria-label", expanded ? "收起新闻摘要" : "展开新闻摘要");
      summaryToggle.textContent = expanded ? "收起" : "展开";
      return;
    }
    if (ev.target.closest("#events-translate-toggle")) {
      void (async () => {
        appState.translateEvents = !appState.translateEvents;
        persistState();
        const toggleBtn = document.getElementById("events-translate-toggle");
        if (toggleBtn) toggleBtn.textContent = appState.translateEvents ? "关闭中文翻译" : "开启中文翻译";
        stopTranslationPolling();
        feedController?.abort();
        // The switch changes presentation only. Never erase a completed
        // translation or invalidate the entire feed cache on a view toggle.
        repaintFeed();
        ++feedRevision;
        if (!orderedItemsCache.length || (appState.translateEvents && hasPendingTranslations(true))) {
          await loadFeed(true);
          if (appState.translateEvents && hasPendingTranslations()) pollTranslations();
        }

      })().catch((error) => {
        if (error?.name !== "AbortError" && !pageLifetime.signal.aborted) queueTranslationRecovery();
      });
    }
  }, { signal: pageLifetime.signal });

  if (orderedItemsCache.length) { repaintFeed(); setFeedBusy(false); }
  const loadPromise = load().catch((error) => {
    if (error?.name === "AbortError") return; // 页面切换/卸载,静默。
    console.warn("market-events:initial-load:error", error);
    const feed = document.getElementById("events-feed");
    if (orderedItemsCache.length) repaintFeed();
    else if (feed) feed.innerHTML = '<div class="compact-empty">信息流暂时无法连接，系统将自动重读。</div>';
    renderStatus("信息流更新未完成，已保留上次数据。", "warning");
  }).finally(() => {
    setFeedBusy(false);
  });
  const automatic = mountAutomaticRead(async ({signal}) => {
    await load(true, signal);
    if (translationRecoveryQueued && appState.translateEvents && Date.now() - lastTranslationRecovery >= 300000) {
      translationRecoveryQueued = false; lastTranslationRecovery = Date.now();
      await api.refreshMarketEventTranslations({force:false, signal});
      if (!signal.aborted) await loadFeed(true, signal);
    }
  }, {signal: pageLifetime.signal});
  return {
    async unmount() {
      pageLifetime.abort();
      feedController?.abort();
      stopTranslationPolling();
      abortInFlightLoad();
      void loadPromise.catch(() => null);
    },
    async pause() {
      automatic.pause();
      feedObserver.disconnect();
      feedController?.abort();
      // 页面隐藏:停轮询并中止在途请求,避免后台空转。
      stopTranslationPolling();
      abortInFlightLoad();
    },
    async resume() {
      const feed = document.getElementById("events-feed");
      if (feed) { feedObserver.observe(feed); syncSummaryToggles(); }
      // 回到前台:重新拉一次最新数据(指纹 diff 会挡掉无变化的重建)。
      if (typeof load !== "function") return;
      try {
        automatic.resume();
      } catch (error) {
        if (error?.name === "AbortError") return;
        console.error("market-events:resume:load:error", error);
      }
    },
  };
}
