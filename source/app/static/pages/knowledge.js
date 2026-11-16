import {
  findKnowledgeTerm,
  knowledgeCatalogVersion,
  knowledgeLevelFilters,
  knowledgeSections,
  normalizeKnowledgeQuery,
} from "../core/knowledge.js";
import { escapeHtml, knowledgeTooltip, setRoot } from "../core/dom.js";
import { mountDropdown } from "../ui/dropdown.js";
import { renderDisclosureToggle, setDisclosureState } from "../ui/disclosure.js";

// PERF 资产瘦身：词条正文长字段（定义之外的正文）在 knowledgeExtended.js
// 懒加载块，核心 knowledge.js 只保留检索 / tooltip 短字段（每页少载 ~85KB）。
// 本页渲染正文，启动时按需合并；其他页面不需要等这块。
const { knowledgeNotes } = await import("../core/knowledgeExtended.js");
const mergedSections = knowledgeSections.map((section) => ({
  ...section,
  items: section.items.map((item) => ({ ...item, ...(knowledgeNotes[item.id] || {}) })),
}));

const HIDDEN_KNOWLEDGE_TAGS = new Set([
  "technical",
  "ashare-etf",
  "intermediate",
  "basic",
  "advanced",
  "knowledge-base",
  "market-analysis",
  "market-structure",
]);

let isMounted = false;
let hashListenerInstalled = false;
let searchTimer = null;
let highlightTimer = null;
let highlightedCard = null;
// 挂载时保存的渲染上下文:unmount 时用于拆除。
let activeRoot = null;
let renderRevision = 0;
let sectionDropdown = null;
let levelDropdown = null;

function visibleKnowledgeTags(item) {
  // Reading level is useful beside the title; internal families such as
  // options-history and macro-liquidity are implementation metadata.
  const tags = [{ basic: "基础", intermediate: "进阶", advanced: "高级" }[item.level], ...(item.tags || [])].filter(Boolean);
  return [...new Set(tags.map((tag) => String(tag).trim()).filter(Boolean))]
    .filter((tag) => !HIDDEN_KNOWLEDGE_TAGS.has(String(tag).toLowerCase()))
    .slice(0, 3);
}

const state = {
  query: "",
  section: "all",
  level: "all",
  // 2026-08-18: 三层折叠状态。Set 持有"用户已展开"的 id — 默认首屏
  // Set 为空,所有章节与使用指南默认折叠,只显示标题 / 条目数 / chevron。
  // 点击章节 / 指南 → 加入 Set → 立即展开;再点击 → 移除 Set → 折叠。
  // 用"白名单展开"语义而不是"黑名单折叠",因为 80+ 术语卡片的首屏
  // 永远不参与折叠管理,只有 8 个章节 + 3 个指南需要维护状态 — Set
  // 体积天然小,不需要担心内存。
  collapsedSections: new Set(),
  collapsedGuides: new Set(),
};

// Catalog 是静态 import 的：摊平一次，后续筛选与术语索引直接复用，
// 避免每次渲染都重新摊平整个目录。
const ALL_ITEMS = mergedSections.flatMap((section) =>
  section.items.map((item) => ({ ...item, section_id: section.id, section_title: section.title })),
);
const ITEM_BY_ID = new Map(ALL_ITEMS.map((item) => [String(item.id), item]));

function normalize(value) {
  return normalizeKnowledgeQuery(value);
}

function allItems() {
  return ALL_ITEMS;
}

function matchesQuery(item, query) {
  if (!query) return true;
  const haystacks = [
    item.term,
    item.summary,
    item.definition,
    item.how_to_use,
    item.formula,
    ...(item.aliases || []),
    ...(item.tags || []),
    ...(item.related_terms || []),
  ]
    .filter(Boolean)
    .map((value) => normalize(value));
  return haystacks.some((value) => value.includes(query));
}

function matchesFilter(item) {
  if (state.level !== "all" && item.level !== state.level) return false;
  return item.display_mode !== "hidden";
}

function filteredSections() {
  const query = normalize(state.query);
  return mergedSections
    .filter((section) => state.section === "all" || state.section === section.id)
    .map((section) => {
      const items = section.items
        .map((item) => ({ ...item, section_title: section.title }))
        .filter((item) => matchesFilter(item) && matchesQuery(item, query));
      return { ...section, items };
    })
    .filter((section) => section.items.length);
}

// 单一渲染源:首次挂载与筛选更新共用,避免两处几乎相同的 HTML 生成逻辑漂移。
function renderSectionsHtml(sections) {
  if (!sections.length) {
    return '<section class="card empty-state"><h3>没有匹配的术语</h3><p>请更换关键词，或放宽分区、等级过滤。</p></section>';
  }
  return sections
    .map((section) => {
      // collapsedSections 持有"用户已展开过的章节 id" — 默认 Set 为空,所以
      // 所有章节首屏默认折叠。
      const isOpen = Boolean(normalize(state.query)) || state.collapsedSections.has(section.id);
      return `
      <section class="knowledge-section-card ${isOpen ? "is-open" : "is-collapsed"}" id="section-${escapeHtml(section.id)}">
        <header class="knowledge-section-header">
          <div class="knowledge-section-heading">
            <h2>${escapeHtml(section.title)}</h2>
          </div>
          <div class="knowledge-section-controls">
            <div class="knowledge-section-count"><strong>${section.items.length}</strong><span>条目</span></div>
            ${renderDisclosureToggle({
              controls: `section-body-${section.id}`,
              expanded: isOpen,
              expandLabel: "展开",
              collapseLabel: "收起",
              variant: "section-compact",
              className: "knowledge-section-toggle",
              data: { toggleSection: section.id },
            })}
          </div>
        </header>
        <div class="knowledge-entry-list knowledge-card-grid" id="section-body-${escapeHtml(section.id)}" ${isOpen ? "" : "hidden"}>
          ${section.items.map((item) => (item.type === "guide" ? renderGuideCard(item) : renderTermCard(item))).join("")}
        </div>
      </section>
    `;
    })
    .join("");
}

// 事件委托:整个 .knowledge-sections 容器只挂一个 click 监听器,innerHTML
// 重建卡片后监听器依然有效,无需每次重绑 146 个按钮。防御性:渲染 HTML 是
// 主职责,监听器只在真实 DOM 元素上挂载(stub/测试环境无 addEventListener
// 或 dataset 时静默跳过,不影响 HTML 输出)。
//
// 2026-08-18: 新增三层折叠委托 — 章节 (data-toggle-section) / 使用指南
// (data-toggle-guide) / 术语 (data-toggle-knowledge)。点击顺序不分先后,
// 任何折叠态都独立维护在 state.collapsedSections / state.collapsedGuides
// 与卡片自身的 is-open class 上。
function bindKnowledgeDelegates(root) {
  if (!root || typeof root.querySelector !== "function") return;
  const sectionsEl = root.querySelector(".knowledge-sections");
  if (!sectionsEl || typeof sectionsEl.addEventListener !== "function") return;
  if (sectionsEl.dataset && sectionsEl.dataset.knowledgeDelegates === "1") return;
  sectionsEl.addEventListener("click", (event) => {
    const target = event.target;
    if (!target || !target.closest) return;

    // 章节只由标题栏右侧的唯一按钮切换。直接更新当前卡片,避免重建全部
    // 章节导致焦点丢失,也让连续展开/收起可以立即响应。
    // collapsedSections 持有"用户已展开的 id",因此:
    //   - 当前未展开 → 点击后展开 → 把 id 加入 Set
    //   - 当前已展开 → 点击后折叠 → 从 Set 删除
    const sectionButton = target.closest("[data-toggle-section]");
    if (sectionButton && sectionsEl.contains(sectionButton)) {
      const sectionId = String(sectionButton.dataset.toggleSection || "");
      if (sectionId) {
        const currentlyOpen = state.collapsedSections.has(sectionId);
        const nextOpen = !currentlyOpen;
        setSectionExpanded(sectionId, nextOpen);
      }
      return;
    }

    // 使用指南 (type=guide) 卡片折叠:只切 .knowledge-guide-body 的可见性
    // 与卡片自身的 className,不重渲整个章节列表 — 指南内容已经在 DOM 里。
    // collapsedGuides 持有"用户已展开的 id",因此点击语义与章节一致。
    const guideButton = target.closest("[data-toggle-guide]");
    if (guideButton && sectionsEl.contains(guideButton)) {
      const guideId = String(guideButton.dataset.toggleGuide || "");
      const card = document.getElementById(guideId);
      if (!card) return;
      const currentlyOpen = card.classList.contains("is-open");
      const nextOpen = !currentlyOpen;
      card.classList.toggle("is-open", nextOpen);
      card.classList.toggle("is-collapsed", !nextOpen);
      guideButton.setAttribute("aria-expanded", String(nextOpen));
      const body = card.querySelector(".knowledge-guide-body");
      if (body) {
        if (nextOpen) body.removeAttribute("hidden");
        else body.setAttribute("hidden", "");
      }
      if (nextOpen) state.collapsedGuides.add(guideId);
      else state.collapsedGuides.delete(guideId);
      return;
    }

    // 术语卡片 (data-toggle-knowledge):旧行为保持不变 — 第一次展开时
    // 才 inject 完整 body,避免 80+ 术语卡一次性渲染 600+ .knowledge-field。
    const button = target.closest("[data-toggle-knowledge]");
    if (!button || !sectionsEl.contains(button)) return;
    const id = String(button.dataset.toggleKnowledge || "").replace(/^#/, "");
    const card = document.getElementById(id);
    if (!card) return;
    if (!card.querySelector(".knowledge-body")) {
      const item = ITEM_BY_ID.get(id);
      if (item) card.insertAdjacentHTML("beforeend", renderTermBody(item));
    }
    const isOpen = card.classList.toggle("is-open");
    button.setAttribute("aria-expanded", String(isOpen));
    const label = button.querySelector("[data-toggle-label]");
    if (label) label.textContent = isOpen ? "收起" : "阅读";
  });
  if (sectionsEl.dataset) sectionsEl.dataset.knowledgeDelegates = "1";
}

// CSS.escape 替代品:章节 id 可能含 - 等字符,querySelector 需要转义。
// 这里只需要支持 ASCII 字母/数字/连字符/下划线 — 我们的 section id 都是
// kebab-case,所以手工实现一个最小版本足够,避免 polyfill 引入额外依赖。
function cssEscape(value) {
  if (typeof CSS !== "undefined" && typeof CSS.escape === "function") return CSS.escape(value);
  return String(value).replace(/([^a-zA-Z0-9_-])/g, "\\$1");
}

function setSectionExpanded(sectionId, nextOpen) {
  if (!sectionId) return null;
  if (nextOpen) state.collapsedSections.add(sectionId);
  else state.collapsedSections.delete(sectionId);

  const button = document.querySelector(`[data-toggle-section="${cssEscape(sectionId)}"]`);
  const card = button?.closest(".knowledge-section-card")
    || document.getElementById(`section-${sectionId}`);
  if (!card) return null;

  card.classList.toggle("is-open", nextOpen);
  card.classList.toggle("is-collapsed", !nextOpen);
  if (button) {
    setDisclosureState(button, nextOpen);
  }
  const body = card.querySelector(".knowledge-entry-list");
  if (body) {
    if (nextOpen) body.removeAttribute("hidden");
    else body.setAttribute("hidden", "");
  }
  return card;
}

function updateMetrics() {
  const metricsEl = document.querySelector(".knowledge-catalog-stats")
    || document.querySelector(".knowledge-metrics");
  if (!metricsEl) return;
  const sections = filteredSections();
  const visibleTerms = sections.reduce((sum, s) => sum + s.items.length, 0);
  // 快照去重:数值/查询没变就不重建 metrics。
  const key = [knowledgeCatalogVersion, ALL_ITEMS.length, visibleTerms, state.query].join("|");
  if (metricsEl.dataset.metricsKey === key) return;
  metricsEl.dataset.metricsKey = key;
  metricsEl.textContent = `${visibleTerms} 项`;
}

function updateKnowledgeContent({ immediate = false } = {}) {
  const sections = filteredSections();
  updateMetrics();

  const contentEl = document.querySelector(".knowledge-sections");
  if (contentEl) {
    // rAF:同步 146 卡重渲染不阻塞触发的 input/change 事件。
    const html = renderSectionsHtml(sections);
    const revision = ++renderRevision;
    const apply = () => {
      // A delayed filter render must not overwrite newer hash navigation or a
      // different SPA page after unmount.
      if (revision !== renderRevision || !isMounted) return;
      contentEl.innerHTML = html;
    };
    if (!immediate && typeof window.requestAnimationFrame === "function") {
      window.requestAnimationFrame(apply);
    } else {
      apply();
    }
  }
}

const helpers = { escapeHtml };

function renderTags(values, className = "status-chip chip-neutral") {
  if (!values?.length) return "";
  return `<div class="knowledge-chip-row">${values.map((value) => `<span class="${className}">${escapeHtml(value)}</span>`).join("")}</div>`;
}

function renderField(label, value) {
  if (!value || (Array.isArray(value) && !value.length)) return "";
  if (Array.isArray(value)) {
    return `<div class="knowledge-field"><strong>${escapeHtml(label)}</strong><ul>${value.map((entry) => `<li>${escapeHtml(entry)}</li>`).join("")}</ul></div>`;
  }
  return `<p class="knowledge-field"><strong>${escapeHtml(label)}：</strong>${escapeHtml(value)}</p>`;
}

function renderGuideCard(item) {
  const { escapeHtml: esc } = helpers;
  const guideBadge = `<span class="knowledge-guide-tag">使用指南</span>`;
  const purposeBlock = item.purpose
    ? `<section class="knowledge-guide-purpose">
         <h4>何时用</h4>
         <p>${esc(item.purpose)}</p>
       </section>`
    : "";
  const whenBlock = item.when_to_use && item.when_to_use.length
    ? `<section class="knowledge-guide-purpose knowledge-guide-when">
         <h4>典型场景</h4>
         <ul>${item.when_to_use.map((s) => `<li>${esc(s)}</li>`).join("")}</ul>
       </section>`
    : "";
  const walkthroughBlock = item.page_walkthrough && item.page_walkthrough.length
    ? `<section class="knowledge-guide-walkthrough">
         <h4>看什么顺序</h4>
         <ol>${item.page_walkthrough.map((s) => `<li>${esc(s)}</li>`).join("")}</ol>
       </section>`
    : "";

  // 2026-08-18: 默认折叠 — 与术语卡片一致,先看标题与"使用指南"标签,
  // 用户主动点击后才展开 purpose / when / walkthrough 三个段落。
  // collapsedGuides 持有"用户已展开过的指南 id",默认空 Set,所以全部折叠。
  const isOpen = state.collapsedGuides.has(item.id);
  const chevronIcon = `<svg viewBox="0 0 16 16" aria-hidden="true"><path d="m5 6 3 3 3-3"/></svg>`;
  const ariaExpanded = isOpen ? "true" : "false";

  return `
    <article class="knowledge-guide-card ${isOpen ? "is-open" : "is-collapsed"}" id="${esc(item.id)}">
      <button
        type="button"
        class="knowledge-guide-toggle"
        data-toggle-guide="${esc(item.id)}"
        aria-expanded="${ariaExpanded}"
        aria-controls="guide-body-${esc(item.id)}">
        <header class="knowledge-guide-header">
          ${guideBadge}
          <h3>${esc(item.term)}</h3>
        </header>
        <span class="knowledge-guide-chevron" aria-hidden="true">${chevronIcon}</span>
      </button>
      <div class="knowledge-guide-body" id="guide-body-${esc(item.id)}" ${isOpen ? "" : "hidden"}>
        ${purposeBlock}
        ${whenBlock}
        ${walkthroughBlock}
      </div>
    </article>
  `;
}

// Map page_refs keys (the catalog uses these) to human-readable labels
// shown in the term card's "appears on" badge. We intentionally do NOT
// link these labels to SPA routes: doing so would break the long-standing
// "knowledge-page replaces its parent page" contract (other pages' URLs
// must not appear in the rendered knowledge-page DOM, as enforced by
// tests/test_knowledge_catalog.py::test_knowledge_page_remounts_when_spa_dom_belongs_to_previous_page).
const KNOWLEDGE_PAGE_LABEL = {
  "research-workbench": "研究工作台",
  "market-analysis": "技术指标",
  "market-structure": "形态结构",
  "ai-strategy": "AI 策略",
  "monitoring-overview": "监控总览",
  "macro-calendar": "宏观日历",
  "market-events": "市场事件",
  "knowledge-base": "知识百科",
  "risk": "风险管理",
  "ashare-etf": "A股ETF",
  "btc-derivatives": "BTC 衍生品",
};
const KNOWLEDGE_PAGE_NOTE = {
  "research-workbench": "主次周期 / 触发与失效 / 研究证据",
  "market-analysis": "技术指标页",
  "market-structure": "摆动 / 突破 / 回踩",
  "ai-strategy": "信号 / 风险 / 决策",
  "monitoring-overview": "终端摘要 / 宏观 + 技术汇总",
  "macro-calendar": "宏观日历与观察项",
  "market-events": "新闻 / 事件流",
  "knowledge-base": "知识百科（本页）",
  "risk": "风险 / 仓位 / 失效位",
  "ashare-etf": "A 股 ETF 行情",
  "btc-derivatives": "期货 / 期权 / 资金费率",
};

function renderPageRefsBadge(item) {
  // Skip self-reference (the term's own knowledge-base page) and unknown
  // page keys (only well-known SPA pages get a label).
  const pageRefs = (item.page_refs || []).filter(
    (key) => key !== "knowledge-base" && KNOWLEDGE_PAGE_LABEL[key],
  );
  if (!pageRefs.length) return "";
  // Popover is rendered eagerly but hidden via CSS until the trigger is
  // hovered or focused. No JS state, no <a> links, no data-page-link —
  // V1.5.x contract: the knowledge page must not surface other SPA routes
  // in its DOM.
  const items = pageRefs
    .map((key) => {
      const label = KNOWLEDGE_PAGE_LABEL[key];
      const note = KNOWLEDGE_PAGE_NOTE[key] || "";
      return `<li><strong>${escapeHtml(label)}</strong><span> — ${escapeHtml(note)}</span></li>`;
    })
    .join("");
  return `
    <div class="knowledge-page-refs" data-test="page-refs">
      <button type="button"
              class="knowledge-page-refs-trigger"
              aria-haspopup="dialog"
              aria-expanded="false"
              data-page-refs-popover>
        <span class="knowledge-page-refs-icon" aria-hidden="true">i</span>
        <span class="knowledge-page-refs-text">${pageRefs.length} 页可用</span>
        <span class="knowledge-page-refs-caret" aria-hidden="true">▾</span>
      </button>
      <div class="knowledge-page-refs-popover" role="dialog" aria-label="术语被引用的页面">
        <p class="knowledge-page-refs-popover-title">该术语被引用：</p>
        <ul class="knowledge-page-refs-popover-list">${items}</ul>
      </div>
    </div>
  `;
}

function renderTermBody(item) {
  const references = (item.references || [])
    .filter((reference) => /^https:\/\//.test(reference.url))
    .map((reference) => `<a href="${escapeHtml(reference.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(reference.title)}</a>`)
    .join(" · ");
  const related = (item.related_terms || [])
    .slice(0, 5)
    .map((term) => {
      const target = findKnowledgeTerm(term);
      return target
        ? `<a class="status-chip chip-neutral" href="#${escapeHtml(target.id)}">${escapeHtml(target.term)}</a>`
        : "";
    })
    .filter(Boolean)
    .join("");
  return `<div class="knowledge-body">
        ${item.definition === item.summary ? "" : renderField("含义", item.definition)}
        ${renderField("为什么重要", item.why_it_matters)}
        ${renderField("公式 / 口径", item.formula)}
        ${renderField("怎么看", item.how_to_use)}
        ${Array.isArray(item.useful_when) && item.useful_when.length === 1 && item.useful_when[0] === item.how_to_use ? "" : renderField("适用场景", item.useful_when)}
        ${renderField("关键阈值", item.thresholds)}
        ${renderField("容易误读", item.risk_note)}
        ${renderField("示例", item.example)}
        ${related ? `<div class="knowledge-field"><strong>相关术语</strong><div class="knowledge-chip-row">${related}</div></div>` : ""}
        ${references ? `<div class="knowledge-field"><strong>参考来源</strong><p>${references}</p></div>` : ""}
      </div>`;
}

function renderTermCard(item) {
  const tags = visibleKnowledgeTags(item);
  const isCompact = item.display_mode === "compact";
  return `
    <article class="knowledge-item-card ${isCompact ? "is-compact" : ""}" id="${escapeHtml(item.id)}">
      <div class="list-card-head">
        <div class="knowledge-entry-copy">
          <div class="knowledge-entry-heading">
            <strong>${escapeHtml(item.term)}</strong>
            <div class="knowledge-card-actions">
              ${renderPageRefsBadge(item)}
              ${isCompact ? "" : `<button class="ghost-button knowledge-toggle-button" data-toggle-knowledge="#${escapeHtml(item.id)}" aria-expanded="false">
                <span data-toggle-label>阅读</span>
                <svg viewBox="0 0 16 16" aria-hidden="true"><path d="m5 6 3 3 3-3"/></svg>
              </button>`}
            </div>
          </div>
          ${item.summary ? `<p class="knowledge-card-summary">${escapeHtml(item.summary)}</p>` : ""}
          <div class="knowledge-meta-row">
            ${renderTags(tags)}
          </div>
        </div>
      </div>
    </article>
  `;
}

function openTermCard(card) {
  if (!card || card.classList.contains("is-compact")) return;
  if (!card.querySelector(".knowledge-body")) {
    const item = ITEM_BY_ID.get(String(card.id || ""));
    if (item) card.insertAdjacentHTML("beforeend", renderTermBody(item));
  }
  card.classList.add("is-open");
  const button = card.querySelector("[data-toggle-knowledge]");
  if (button) {
    button.setAttribute("aria-expanded", "true");
    const label = button.querySelector("[data-toggle-label]");
    if (label) label.textContent = "收起";
  }
}

function focusHashTarget() {
  let rawHash;
  try {
    rawHash = decodeURIComponent(window.location.hash || "").replace(/^#/, "");
  } catch {
    return; // A malformed pasted URL must not break the reference page.
  }
  if (!rawHash) return;
  window.clearTimeout(searchTimer);
  searchTimer = null;
  // 章节跳转(#section-xxx 来自左侧导航):直接展开该章节并滚动到标题,
  // 不进入 openTermCard() 流程(那个是术语卡片用的)。
  if (rawHash.startsWith("section-")) {
    const sectionId = rawHash.slice("section-".length);
    if (!mergedSections.some((section) => section.id === sectionId)) return;
    ensureTargetVisible(rawHash);
    expandSection(sectionId);
    const sectionEl = document.getElementById(rawHash);
    if (sectionEl) {
      window.requestAnimationFrame(() => {
        if (isMounted && document.getElementById(rawHash) === sectionEl) sectionEl.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    }
    return;
  }
  const target = findKnowledgeTerm(rawHash);
  if (!target) return;
  if (rawHash !== target.id) {
    rawHash = target.id;
    window.history?.replaceState(null, "", `#${encodeURIComponent(rawHash)}`);
  }
  // If the target card is not in the DOM (filter hid it), clear
  // the filter so the card becomes visible. Without this, related-
  // term clicks from a filtered view silently do nothing.
  if (!ensureTargetVisible(rawHash)) return;
  const card = document.getElementById(rawHash);
  if (!card) return;
  // 2026-08-18: 章节与使用指南默认折叠,跳转到术语卡片时必须先把祖先
  // 章节 + (如果是 guide) 祖先指南展开,否则点击 hash 跳转后卡片仍在
  // DOM 但视觉上不可见。术语卡片本身由 openTermCard() 负责展开。
  expandAncestorsForCard(card);
  openTermCard(card);
  card.classList.remove("knowledge-highlight");
  window.requestAnimationFrame(() => {
    if (!isMounted || document.getElementById(rawHash) !== card) return;
    card.scrollIntoView({ behavior: "smooth", block: "start" });
    highlightedCard?.classList.remove("knowledge-highlight");
    highlightedCard = card;
    card.classList.add("knowledge-highlight");
    window.clearTimeout(highlightTimer);
    highlightTimer = window.setTimeout(() => {
      card.classList.remove("knowledge-highlight");
      if (highlightedCard === card) highlightedCard = null;
    }, 1800);
  });
}

// 单个章节的展开:同步状态与当前 DOM,若已展开也会校正 aria / hidden。
// 给章节导航链接用,与 expandAncestorsForCard 的差别是这里不关心指南/术语。
function expandSection(sectionId) {
  if (!sectionId) return;
  setSectionExpanded(sectionId, true);
}

// 2026-08-18: 三层折叠体系下的"祖先展开" — 跳转到术语时:
//   1. 直接展开术语所在章节并同步 aria / hidden
//   2. 如果术语是 type=guide,再展开指南正文
function expandAncestorsForCard(card) {
  const section = card.closest(".knowledge-section-card");
  const sectionId = section?.id?.replace(/^section-/, "");
  if (sectionId) setSectionExpanded(sectionId, true);
  if (card.classList.contains("knowledge-guide-card")) {
    const guideId = card.id;
    if (guideId && !state.collapsedGuides.has(guideId)) {
      state.collapsedGuides.add(guideId);
    }
    card.classList.add("is-open");
    card.classList.remove("is-collapsed");
    const body = card.querySelector(".knowledge-guide-body");
    if (body) body.removeAttribute("hidden");
    const toggleBtn = card.querySelector("[data-toggle-guide]");
    if (toggleBtn) toggleBtn.setAttribute("aria-expanded", "true");
  }
}

// V1.5.x: ensure the URL hash resolves to a visible card. If the
// active filter (section / level / search) hides
// the target term, reset all filters so the term becomes visible
// again. Without this, navigating from a filtered view to a
// related-term anchor silently does nothing because the card is
// not in the DOM.
function ensureTargetVisible(hashId) {
  if (!hashId) return false;
  const item = ITEM_BY_ID.get(hashId);
  const allowed = item && matchesFilter(item) && matchesQuery(item, normalize(state.query))
    && (state.section === "all" || state.section === item.section_id);
  const sectionAllowed = hashId.startsWith("section-") && !state.query && state.section === "all" && state.level === "all";
  if (document.getElementById(hashId) && (allowed || sectionAllowed)) return true;
  let mutated = false;
  if (state.query) { state.query = ""; mutated = true; }
  if (state.section !== "all") { state.section = "all"; mutated = true; }
  if (state.level !== "all") { state.level = "all"; mutated = true; }
  if (mutated) {
    window.clearTimeout(searchTimer);
    searchTimer = null;
    updateKnowledgeContent({ immediate: true });
    syncFilterControls();
  }
  return Boolean(document.getElementById(hashId));
}

function syncFilterControls() {
  const search = document.getElementById("knowledge-search");
  if (search) search.value = state.query;
  const section = document.getElementById("knowledge-section-filter");
  if (section) section.value = state.section;
  sectionDropdown?.setValue(state.section, { silent: true });
  const level = document.getElementById("knowledge-level-filter");
  if (level) level.value = state.level;
  levelDropdown?.setValue(state.level, { silent: true });
}

function resetState() {
  state.query = "";
  state.section = "all";
  state.level = "all";
  // 2026-08-18: 三层折叠态也跟随 SPA 切换重置 — 切走后回来,默认全
  // 折叠(用户的"再次进入页面")。如果想做"记忆折叠",需要把 Set 持久化
  // 到 sessionStorage,这一轮不做,避免与 unmount 的清理语义冲突。
  state.collapsedSections.clear();
  state.collapsedGuides.clear();
}

function renderKnowledgeLayout() {
  sectionDropdown?.destroy();
  levelDropdown?.destroy();
  sectionDropdown = levelDropdown = null;
  const sections = filteredSections();
  const visibleTerms = sections.reduce((sum, section) => sum + section.items.length, 0);
  setRoot(`
    <div class="knowledge-workspace">
      <aside class="knowledge-index-rail" aria-label="研究参考手册目录与筛选">
        <label id="knowledge-top" class="field knowledge-hero knowledge-top-anchor">
          <span class="knowledge-search-heading"><span>搜索</span><small class="knowledge-catalog-stats knowledge-metrics" role="status" aria-live="polite">${visibleTerms} 项</small></span>
          <input id="knowledge-search" type="search" aria-label="搜索术语或口径" placeholder="搜索术语或口径" value="${escapeHtml(state.query)}" />
        </label>
        <nav class="knowledge-section-nav" aria-label="章节目录">
          <span class="knowledge-rail-label">章节</span>
          ${mergedSections.map((section) => `<a href="#section-${escapeHtml(section.id)}"><span>${escapeHtml(section.title)}</span><small>${section.items.filter((item) => item.display_mode !== "hidden").length}</small></a>`).join("")}
        </nav>
        <div class="knowledge-toolbar knowledge-toolbar-extended">
        <label class="field">
          <span>分区</span>
          <button class="dropdown"
                  data-dropdown-id="knowledge-section-filter"
                  data-dropdown-size="default"
                  type="button"
                  aria-haspopup="listbox"
                  aria-expanded="false">
            <span class="dropdown-icon" data-slot="icon" hidden></span>
            <span class="dropdown-label">${escapeHtml(((mergedSections.find(i => i.id === state.section)) || {}).title || "全部分区")}</span>
            <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
          </button>
        </label>
        <label class="field">
          <span>等级</span>
          <button class="dropdown"
                  data-dropdown-id="knowledge-level-filter"
                  data-dropdown-size="default"
                  type="button"
                  aria-haspopup="listbox"
                  aria-expanded="false">
            <span class="dropdown-icon" data-slot="icon" hidden></span>
            <span class="dropdown-label">${escapeHtml(((knowledgeLevelFilters.find(i => i.key === state.level)) || {}).label || "")}</span>
            <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
          </button>
        </label>
        </div>
        <small class="knowledge-catalog-version">更新 ${escapeHtml(knowledgeCatalogVersion)}</small>
      </aside>
      <main class="knowledge-content-column">
        <div class="knowledge-sections">
        ${renderSectionsHtml(sections)}
        </div>
      </main>
    </div>
  `);
  activeRoot = document;
  bindKnowledgeDelegates(document);

  document.getElementById("knowledge-search")?.addEventListener("input", (event) => {
    state.query = event.target.value || "";
    window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(() => renderKnowledge(), 300);
  });
  const sectionRoot = document.querySelector('.dropdown[data-dropdown-id="knowledge-section-filter"]');
  if (sectionRoot) {
    sectionDropdown = mountDropdown(sectionRoot, {
      items: [{ value: "all", label: "全部分区" }, ...mergedSections.filter((section) => section.items.some((item) => item.display_mode !== "hidden")).map((i) => ({ value: i.id, label: i.title }))],
      value: state.section,
      placeholder: "选择分区",
      onChange: (v) => {
        state.section = v || "all";
        renderKnowledge();
      },
    });
  }
  const levelRoot = document.querySelector('.dropdown[data-dropdown-id="knowledge-level-filter"]');
  if (levelRoot) {
    levelDropdown = mountDropdown(levelRoot, {
      items: knowledgeLevelFilters.map((i) => ({ value: i.key, label: i.label })),
      value: state.level,
      placeholder: "选择等级",
      onChange: (v) => {
        state.level = v || "all";
        renderKnowledge();
      },
    });
  }

  focusHashTarget();
}

export async function renderKnowledge() {
  const hasKnowledgeRoot = Boolean(document.getElementById("knowledge-top"));
  if (!isMounted || !hasKnowledgeRoot) {
    renderKnowledgeLayout();
    isMounted = true;
    if (!hashListenerInstalled) {
      window.addEventListener("hashchange", focusHashTarget);
      hashListenerInstalled = true;
    }
  } else {
    updateKnowledgeContent();
  }
  return {
    async unmount() {
      // 拆除:移除 hashchange 监听、清防抖 timer、重置状态与挂载标记,
      // 避免 SPA 切走后监听器泄漏 / 悬空 timer 触发脏渲染。
      if (hashListenerInstalled) {
        const remove = window.removeEventListener?.bind(window);
        if (typeof remove === "function") {
          remove("hashchange", focusHashTarget);
        }
        hashListenerInstalled = false;
      }
      if (searchTimer) {
        window.clearTimeout(searchTimer);
        searchTimer = null;
      }
      window.clearTimeout(highlightTimer);
      highlightTimer = null;
      highlightedCard?.classList.remove("knowledge-highlight");
      highlightedCard = null;
      sectionDropdown?.destroy();
      levelDropdown?.destroy();
      sectionDropdown = levelDropdown = null;
      isMounted = false;
      renderRevision += 1;
      activeRoot = null;
      resetState();
    },
    async pause() {
      // 页面隐藏:不触发防抖渲染。
      if (searchTimer) {
        window.clearTimeout(searchTimer);
        searchTimer = null;
      }
    },
    async resume() {
      // 知识百科无轮询;回到前台时若有 hash 需重新定位(挂载状态保留)。
      if (window.location.hash) {
        window.requestAnimationFrame(() => focusHashTarget());
      }
    },
  };
}
