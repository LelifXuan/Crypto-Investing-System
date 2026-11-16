import { escapeHtml as e } from "../../core/dom.js";
import { mountDropdown } from "../../ui/dropdown.js";
import { utc } from "./model.js";
import { chartNumber, fibColor } from "./chart_presentation.js";

export function createFibonacci(root, getState, apply) {
  let element = null, key = "", value = null, open = false, draft = [], controls = [];
  const events = new AbortController();
  const clear = () => { controls.forEach((control)=>control.destroy()); controls = []; };
  function render() {
    clear(); if (!element) return;
    const state = getState(), f = value;
    if (!f) { element.innerHTML = ""; return; }
    const invalid = f.status === "invalidated", labels = {retracement:"回撤",extension:"拓展"};
    element.innerHTML = `<header class="research-fib-head"><b>斐波那契${f.direction ? (f.direction === "up" ? " · 上行段" : " · 下行段") : ""}</b><span>${f.status === "insufficient_structure" ? "等待已确认摆动" : invalid ? "回撤结构已失效" : f.selection === "manual" ? "手选已确认锚点" : "自动已确认锚点"}${f.extension_status === "insufficient_structure" ? " · 三点未齐，不生成拓展" : f.extension_status === "invalidated" ? " · 拓展结构已失效" : ""}</span><button type="button" data-fib-edit aria-expanded="${open}">${open ? "收起锚点" : "查看 / 调整锚点"}</button></header>${state.fibError ? `<p role="status">${e(state.fibError)}</p>` : ""}<div class="research-fib-editor" ${open ? "" : "hidden"}><div class="research-fib-prices">${f.levels.map((level)=>`<span data-fib-kind="${level.kind}" ${invalid || level.kind === "extension" && f.extension_status === "invalidated" ? 'data-invalid="true"' : ""}><i style="color:${fibColor(level.ratio)}">${labels[level.kind]} ${e(level.ratio)}</i> <b>${e(chartNumber(level.price))}</b></span>`).join("")}</div><p>A/B 是摆动起终点；C 必须在 A/B 内，且晚于 B。价位用于核对当前价格结构。</p><div class="research-fib-anchors">${f.anchors.map((anchor,i)=>`<span><b>${"ABC"[i]} ${e(chartNumber(anchor.price))}</b> · ${e(utc(anchor.anchor_open_ms))} · 确认 ${e(utc(anchor.confirmed_at_ms))} UTC</span>`).join("")}</div><div class="research-fib-inputs">${["A","B","C（可选）"].map((label,i)=>`<label>${label}<button type="button" id="research-fib-${i}" class="dropdown-trigger" aria-label="斐波那契锚点 ${label}"><span class="dropdown-label"></span><svg class="dropdown-chevron" viewBox="0 0 20 20" width="16" height="16" aria-hidden="true"><path d="m5 7 5 5 5-5" fill="none" stroke="currentColor"/></svg></button></label>`).join("")}</div><div class="research-fib-actions"><button type="button" data-fib-apply ${state.fibBusy ? "disabled" : ""}>${state.fibBusy ? "正在核对锚点" : "应用锚点"}</button><button type="button" data-fib-auto ${state.fibBusy ? "disabled" : ""}>恢复自动锚点</button></div><p>${e(f.note)}</p></div>`;
    if (open) [0,1,2].forEach((i)=>{
      element.querySelector(`#research-fib-${i}`).disabled = state.fibBusy;
      controls.push(mountDropdown(element.querySelector(`#research-fib-${i}`), {
        items:[{value:"",label:i === 2 ? "不使用第三点" : "选择已确认摆动"},...f.available_anchors.map((anchor)=>({value:anchor.key,label:`${anchor.role === "support" ? "低点" : "高点"} ${chartNumber(anchor.price)} · ${utc(anchor.anchor_open_ms)}`}))],
        value:draft[i] || "", density:"compact", minTriggerWidth:180, maxTriggerWidth:480,
        onChange:(selected)=>{ draft[i] = selected; },
      }));
    });

  }
  root.addEventListener("click",(event)=>{
    const button = event.target.closest("button"); if (!button || !element?.contains(button)) return;
    if (button.hasAttribute("data-fib-edit")) { open = !open; render(); }
    else if (button.hasAttribute("data-fib-auto")) void apply(null);
    else if (button.hasAttribute("data-fib-apply")) {
      if (!draft[0] || !draft[1]) { element.querySelector(".research-fib-editor p").textContent = "请先选择 A 和 B 两个已确认锚点。"; return; }
      void apply(draft.filter(Boolean));
    }
  },{signal:events.signal});
  return {
    update() {
      const state = getState(), next = root.querySelector("#research-fibonacci"), f = state.chart?.technical?.fibonacci;
      const newKey = state.chart?.snapshot_id || "";
      if (key !== newKey) { open = false; draft = []; key = newKey; }
      if (value !== f) { draft = f?.anchors?.map((anchor)=>anchor.key) || []; }
      const changed = element !== next || value !== f || element?.dataset.busy !== String(state.fibBusy) || element?.dataset.error !== (state.fibError || "");
      element = next; value = f;
      if (changed && element) { render(); element.dataset.busy = String(state.fibBusy); element.dataset.error = state.fibError || ""; }
    },
    pause() { clear(); },
    resume() { render(); },
    destroy() { clear(); events.abort(); },
  };
}
