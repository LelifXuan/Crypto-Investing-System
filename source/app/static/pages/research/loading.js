import { escapeHtml } from "../../core/dom.js";

export const coldResearchRead = (state) => !state.data && !state.priceReadError;
export const workbenchReading = (state) => coldResearchRead(state) || Boolean(state.workbenchReading || state.jobs?.size);
export const chartReading = (state, view) => !state.chart && !state.chartError && Boolean(coldResearchRead(state) || view?.snapshot || (state.jobs?.size && view?.status === "building"));

export function skeletonLines() {
  return '<span class="research-skeleton-line" aria-hidden="true"></span><span class="research-skeleton-line is-short" aria-hidden="true"></span>';
}

export function readingStatusHTML(text, busy) {
  if (!busy) return escapeHtml(text);
  return `<span class="research-reading-status"><span class="research-pending-dot" aria-hidden="true"></span><span>${escapeHtml(text)}</span><span class="research-progress-track" aria-hidden="true"><i></i></span></span>`;
}

export function chartPlaceholderHTML(state, view) {
  const busy = chartReading(state, view);
  const text = state.chartError || (busy ? view?.snapshot ? "正在读取该版本图表" : coldResearchRead(state) ? "正在读取研究证据" : "正在更新闭合行情" : "暂无可展示的已发布行情");
  if (!busy) return `<div class="research-chart-empty" role="status">${escapeHtml(text)}</div>`;
  // Decorative bars describe activity, never prices, market direction or fake progress.
  return `<div class="research-chart-empty research-chart-wait" role="status" data-research-chart-wait>
    <div class="research-wait-grid" aria-hidden="true"></div>
    <div class="research-wait-content"><span class="research-wait-glyph" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></span>
      <strong>${escapeHtml(text)}</strong><span>${view?.snapshot ? "研究结论仍保留原发布时点，图表正在读取" : "正在核对已发布价格、结构与来源"}</span>
      <span class="research-progress-track" aria-hidden="true"><i></i></span>
    </div></div>`;
}
