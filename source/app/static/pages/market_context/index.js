/**
 * 环境与事件页（P06/R3）：调 /api/v1/trading-workspace/context（三组摘要 + 时间线）。
 *
 * 不调 market-context snapshot（那是原始特征块，无摘要口径）；
 * 不渲染 cache_meta JSON（R3：内部诊断不外露，缺口走 data_quality/availability）。
 */

const CONTEXT_PATH = "/api/v1/trading-workspace/context";

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function coreValues(group) {
  if (!group || typeof group !== "object") return [];
  if (Array.isArray(group.core_values)) return group.core_values.slice(0, 3);
  return [];
}

function groupHtml(group) {
  const title = group?.label || group?.title || group?.group_id || group?.key || "";
  const availability = group?.availability || "missing";
  const items = coreValues(group);
  const rows = items
    .map(
      (item) =>
        `<li><span class="mc-key">${esc(item.label || item.key || "")}</span>` +
        `<span class="mc-val">${esc(item.display_value ?? item.value ?? "—")}</span>` +
        `<span class="mc-src">${esc(item.source || "")}</span>` +
        (item.missing_reason ? `<span class="mc-miss">${esc(item.missing_reason)}</span>` : "") +
        `</li>`
    )
    .join("");
  return (
    `<section class="mc-group" data-mc-group="${esc(group?.group_id || title)}">` +
    `<h3>${esc(title)}<span class="mc-avail">${esc(availability)}</span></h3>` +
    (rows ? `<ul>${rows}</ul>` : `<p class="mc-empty">暂无可用数据（${esc(availability)}）</p>`) +
    `</section>`
  );
}

function timelineHtml(timeline) {
  const events = Array.isArray(timeline?.summary_events) ? timeline.summary_events.slice(0, 3) : [];
  const rows = events
    .map(
      (event) =>
        `<li><span class="mc-key">${esc(event.event_key || event.title || "")}</span>` +
        `<span class="mc-val">${esc(event.event_time || "")}</span>` +
        `<span class="mc-src">${esc(event.source || "")}</span></li>`
    )
    .join("");
  return (
    `<section class="mc-group" data-mc-group="timeline">` +
    `<h3>事件时间线</h3>` +
    (rows ? `<ul>${rows}</ul>` : `<p class="mc-empty">暂无相关事件</p>`) +
    `</section>`
  );
}

export async function renderPage() {
  let destroyed = false;
  let controller = null;

  const render = (state) => {
    const root = document.getElementById("page-root");
    if (!root || destroyed) return null;
    const url = new URL(window.location.href);
    const instrument = url.searchParams.get("instrument") || "btc-usdt-perp";
    const horizon = url.searchParams.get("horizon") || "daily";
    let body = "";
    if (state.phase === "loading") {
      body = `<div class="mc-root"><p>数据准备中</p></div>`;
    } else if (state.phase === "error") {
      body =
        `<div class="mc-root"><div class="error-state">` +
        `<p>数据源暂不可用：${esc(state.reason || "unknown")}</p>` +
        `<button data-mc-retry>重试</button></div></div>`;
    } else {
      const payload = state.payload || {};
      const env = payload.environment || {};
      const groups = Array.isArray(env.groups) ? env.groups : [];
      body =
        `<div class="mc-root">` +
        `<p class="mc-meta">${esc(instrument)} / ${esc(horizon)}` +
        (payload.as_of ? ` · ${esc(payload.as_of)}` : "") +
        `</p>` +
        groups.map((group) => groupHtml(group)).join("") +
        timelineHtml(payload.event_timeline) +
        `</div>`;
    }
    root.innerHTML = body;
    const retry = root.querySelector("[data-mc-retry]");
    if (retry) retry.addEventListener("click", () => void load());
    return root;
  };

  const load = async () => {
    if (destroyed) return false;
    if (controller) controller.abort();
    controller = new AbortController();
    render({ phase: "loading" });
    const url = new URL(window.location.href);
    const instrument = url.searchParams.get("instrument") || "btc-usdt-perp";
    const query =
      `?instrument_id=${encodeURIComponent(instrument)}` +
      `&horizon=${encodeURIComponent(url.searchParams.get("horizon") || "daily")}`;
    try {
      const response = await fetch(`${CONTEXT_PATH}${query}`, {
        signal: controller.signal,
        cache: "no-store",
      });
      if (!response || !response.ok) throw new Error(`http_${response ? response.status : "noresponse"}`);
      const payload = await response.json();
      if (destroyed) return false;
      render({ phase: "ready", payload });
      return true;
    } catch (error) {
      if (destroyed) return false;
      if (error && (error.name === "AbortError" || controller.signal.aborted)) return false;
      render({ phase: "error", reason: (error && error.message) || "unknown" });
      return false;
    }
  };

  return {
    async mount() {
      await load();
    },
    async unmount() {
      destroyed = true;
      controller?.abort();
      controller = null;
    },
    pause() {},
    resume() {},
  };
}
