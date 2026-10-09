import { findKnowledgeTerm } from "../core/knowledge.js";
import { readGuideExpanded, writeGuideExpanded } from "../core/state.js";
import { overlayAllowsTarget } from "./overlayCoordinator.js";

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function renderPanelBody(item) {
  const blocks = [];
  if (item.purpose) {
    blocks.push(`
      <section class="knowledge-guide-purpose">
        <h4>何时用</h4>
        <p>${escapeHtml(item.purpose)}</p>
      </section>
    `);
  }
  if (Array.isArray(item.when_to_use) && item.when_to_use.length) {
    blocks.push(`
      <section class="knowledge-guide-purpose knowledge-guide-when">
        <h4>典型场景</h4>
        <ul>${item.when_to_use.map((s) => `<li>${escapeHtml(s)}</li>`).join("")}</ul>
      </section>
    `);
  }
  if (Array.isArray(item.page_walkthrough) && item.page_walkthrough.length) {
    blocks.push(`
      <section class="knowledge-guide-walkthrough">
        <h4>看什么顺序</h4>
        <ol>${item.page_walkthrough.map((s) => `<li>${escapeHtml(s)}</li>`).join("")}</ol>
      </section>
    `);
  }
  if (Array.isArray(item.data_lineage) && item.data_lineage.length) {
    blocks.push(`
      <section class="knowledge-guide-lineage">
        <h4>数据链路</h4>
        <ul>${item.data_lineage.map((s) => `<li>${escapeHtml(s)}</li>`).join("")}</ul>
      </section>
    `);
  }
  if (Array.isArray(item.caveats) && item.caveats.length) {
    blocks.push(`
      <section class="knowledge-guide-caveats">
        <h4>注意事项</h4>
        <ul>${item.caveats.map((s) => `<li>${escapeHtml(s)}</li>`).join("")}</ul>
      </section>
    `);
  }
  return blocks.join("");
}

export function mountPageGuide(termId) {
  const item = termId ? findKnowledgeTerm(termId) : null;
  if (!item) {
    if (typeof console !== "undefined") {
      console.warn(`pageGuideFab: term not found: ${termId}`);
    }
    return { unmount() {} };
  }

  const fab = document.createElement("button");
  fab.type = "button";
  fab.className = "page-guide-fab";
  fab.setAttribute("aria-label", "页面使用指南");
  fab.setAttribute("aria-expanded", "false");
  const panelId = `page-guide-panel-${String(termId).replace(/[^a-zA-Z0-9_-]/g, "-")}`;
  fab.setAttribute("aria-controls", panelId);
  fab.title = "页面使用指南";
  fab.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 4h10a4 4 0 0 1 4 4v12H9a4 4 0 0 0-4-4zM5 4v12M9 8h6M9 12h6"/></svg><span>页面使用指南</span>';

  const panel = document.createElement("aside");
  panel.className = "page-guide-panel";
  panel.id = panelId;
  panel.setAttribute("role", "region");
  panel.setAttribute("aria-label", "页面使用指南");
  panel.hidden = true;
  panel.innerHTML = `
    <header class="page-guide-panel-head">
      <span class="knowledge-guide-tag">使用指南</span>
      <h3 class="page-guide-title">${escapeHtml(item.term || "")}</h3>
    </header>
    <div class="page-guide-scroll-body">
      <div class="knowledge-guide-body">${renderPanelBody(item)}</div>
    </div>
  `;

  function setExpanded(expanded) {
    panel.hidden = !expanded;
    fab.setAttribute("aria-expanded", expanded ? "true" : "false");
    writeGuideExpanded(termId, expanded);
  }

  function toggle() {
    setExpanded(panel.hidden);
  }

  // Space 手势的合成 click 偶发绕过 keydown 的 preventDefault 延迟到达
  // （焦点陷阱在 keyup 前后移动焦点时），造成一次按键 toggle 两次——面板被
  // 立即关回并把持久化偏好写成 false，reload 后自然无法恢复。历史 flaky
  // 「reload 后指南面板未恢复展开」的最可能机制就是这条双 toggle 链。
  // 给 Space 手势一个 350ms 的 click 抑制窗：窗内到达的合成 click 直接吞掉，
  // 保证一次按键恰好 toggle 一次（键入即开、再键即关的语义不变）。
  let suppressClickUntil = 0;
  function handleFabKeydown(event) {
    // Space's synthesized click can be lost when the mobile navigation focus
    // trap moves focus during keyup. Handle it on keydown and suppress the
    // browser's delayed click so a single keypress always toggles once.
    if (event.key === " " || event.code === "Space") {
      event.preventDefault();
      suppressClickUntil = performance.now() + 350;
      toggle();
    }
  }

  function handleFabClick() {
    if (performance.now() < suppressClickUntil) return;
    toggle();
  }

  function closeGuide({ restoreFocus = false } = {}) {
    if (panel.hidden) return;
    setExpanded(false);
    if (restoreFocus) fab.focus();
  }

  function handleOutsidePointer(event) {
    if (!overlayAllowsTarget(panel)) return;
    if (panel.hidden || panel.contains(event.target) || fab.contains(event.target)) return;
    closeGuide();
  }

  function handleKeydown(event) {
    if (!overlayAllowsTarget(panel)) return;
    if (event.key === "Escape") closeGuide({ restoreFocus: true });
  }

  fab.addEventListener("click", handleFabClick);
  fab.addEventListener("keydown", handleFabKeydown);
  document.addEventListener("pointerdown", handleOutsidePointer, true);
  document.addEventListener("keydown", handleKeydown);

  const sidebarHost = document.getElementById("app-sidebar-guide");
  (sidebarHost || document.body).appendChild(fab);
  document.body.appendChild(panel);

  // Honor persisted preference
  setExpanded(readGuideExpanded(termId));

  return {
    unmount() {
      fab.removeEventListener("click", handleFabClick);
      fab.removeEventListener("keydown", handleFabKeydown);
      document.removeEventListener("pointerdown", handleOutsidePointer, true);
      document.removeEventListener("keydown", handleKeydown);
      fab.remove();
      panel.remove();
    },
  };
}
