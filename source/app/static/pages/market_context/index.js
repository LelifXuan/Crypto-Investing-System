/**
 * 环境与事件页（P06）：监控总览/宏观日历/市场事件引用相关摘要，工作区引用。
 *
 * 只读 /api/v1/market-context/snapshot（cache_only 默认 true，不触发抓源）。
 * 无数据按 availability=missing 渲染缺口，不冒充中性。
 */

const SNAPSHOT_PATH = "/api/v1/market-context/snapshot";

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function groupHtml(title, group) {
  const availability = group?.availability || "missing";
  const items = Array.isArray(group?.core_values) ? group.core_values : [];
  const rows = items
    .slice(0, 3)
    .map(
      (item) =>
        `<li><span class="mc-key">${esc(item.key || item.indicator_key || "")}</span>` +
        `<span class="mc-val">${esc(item.value ?? item.value_num ?? "—")}</span>` +
        (item.missing_reason ? `<span class="mc-miss">${esc(item.missing_reason)}</span>` : "") +
        `</li>`
    )
    .join("");
  return (
    `<section class="mc-group" data-mc-group="${esc(title)}">` +
    `<h3>${esc(title)}<span class="mc-avail">${esc(availability)}</span></h3>` +
    (rows ? `<ul>${rows}</ul>` : `<p class="mc-empty">暂无可用数据（${esc(availability)}）</p>`) +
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
    const timeframe = url.searchParams.get("timeframe") || "1d";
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
      body =
        `<div class="mc-root">` +
        `<p class="mc-meta">${esc(instrument)} / ${esc(timeframe)}` +
        (payload.cache_meta ? ` · ${esc(JSON.stringify(payload.cache_meta))}` : "") +
        `</p>` +
        groupHtml("宏观", payload.macro_overview) +
        groupHtml("市场数据", payload.market_data) +
        groupHtml("事件", payload.event_features) +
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
    const timeframe = url.searchParams.get("timeframe") || "1d";
    try {
      const response = await fetch(
        `${SNAPSHOT_PATH}?instrument_id=${encodeURIComponent(instrument)}` +
          `&timeframe=${encodeURIComponent(timeframe)}`,
        { signal: controller.signal, cache: "no-store" }
      );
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
