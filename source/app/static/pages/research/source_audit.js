import { escapeHtml as e } from "../../core/dom.js";
import { requestJson } from "../../core/api.js";
import { renderDisclosureToggle, setDisclosureState } from "../../ui/disclosure.js";
import { utc } from "./model.js";

export function createSourceAudit(root, getState) {
  let key = "", id = null, source = null, opened = false, expanded = true, loading = false, active = true, generation = 0;
  let record = null, verification = null, message = "", busy = false;
  const previews = new Map(), previewBusy = new Set();
  let requests = new AbortController();
  const events = new AbortController();
  const api = (path, options={}) => requestJson(path,{force:true,ttl:0,retry:0,timeoutMs:15000,signal:requests.signal,...options});
  function render() {
    root.hidden = !opened;
    if (!opened) { root.innerHTML = ""; return; }
    const focused = root.contains(document.activeElement) ? document.activeElement.id : null;
    root.innerHTML = `<header class="research-audit-head"><h2 id="research-audit-title" tabindex="-1">${e(getState().asset)} 本次采集核对</h2>${renderDisclosureToggle({id:"research-audit-disclosure",controls:"research-source-audit-body",expanded,expandLabel:"展开采集核对",collapseLabel:"收起采集核对",variant:"section-compact",data:{auditDisclosure:"body"}})}</header><div id="research-source-audit-body" ${expanded ? "" : "hidden"}><p role="status">${e(message)}</p>${record ? `<p>读取${record.status === "ready" ? "成功" : "未成功"}；核验 ${e(utc(record.checked_at))} UTC，入库 ${e(utc(record.recorded_at))} UTC。本次解析 ${record.fact_ids.length} 条事实，原文 ${record.documents.length} 份。</p><p>这是本次采集的输入范围；再次读到相同事实不会改写其首次可知时间，也不证明过去已经拥有这份原文。</p>${record.documents.map((doc)=>`<div class="research-audit-document"><b>${doc.request_body.type ? e(doc.request_body.type) : "公开队列页面"}</b><p>收到 ${e(utc(doc.received_at))} UTC；${doc.status_code === 200 ? "正文已取得" : "来源返回异常响应"}</p><button type="button" id="research-audit-document-${e(doc.body_sha256)}" data-audit-document="${e(doc.body_sha256)}" ${previewBusy.has(doc.body_sha256) ? "disabled" : ""}>查看归档正文</button><code>${e(doc.body_sha256)}</code>${previewHTML(doc.body_sha256)}</div>`).join("")}<p>${record.input_document ? "本次解析输入已归档，可离线核对。" : "此记录没有完整解析归档，保留已知事实与来源状态。"}</p><button id="research-audit-verify" type="button" data-audit-verify ${busy || !record.input_document ? "disabled" : ""}>${busy ? "正在离线核对" : "离线重算核对"}</button>${verification ? `<p data-audit-result>${verification.matched ? "离线重算一致" : "离线重算不同，请重新核对原始依据"}；原文 ${verification.referenced_documents} 份，解析 ${verification.parsed_facts} 条。没有重新抓取外部数据。</p>` : ""}` : ""}</div>`;
    if (focused) document.getElementById(focused)?.focus({preventScroll:true});
  }
  function previewHTML(digest) { const body = previews.get(digest); return body ? `<p>正文预览；原文 ${body.byte_length} bytes，字符位置 ${body.character_offset}。</p><pre class="research-audit-preview">${e(body.text)}</pre>${body.next_offset !== null ? `<button type="button" id="research-audit-next-${e(digest)}" data-audit-next="${e(digest)}" ${previewBusy.has(digest) ? "disabled" : ""}>下一段正文</button>` : ""}` : ""; }
  async function preview(digest, next = false) {
    if (!active || !record?.documents.some((d)=>d.body_sha256 === digest)) return;
    if (previewBusy.has(digest) || next && previews.get(digest)?.next_offset == null) return;
    if (!next && previews.has(digest)) return;
    previewBusy.add(digest); render();
    const seq = generation, expected = id;
    try { const body = await api(`/research/source-attempts/${encodeURIComponent(expected)}/documents/${encodeURIComponent(digest)}`,{params:next ? {offset:previews.get(digest)?.next_offset} : {}});
      if (!active || seq !== generation) return;
      if (body.attempt_id !== expected || body.body_sha256 !== digest || typeof body.text !== "string" || Array.from(body.text).length > 12000) throw new Error("document identity mismatch");
      previews.set(digest,body); message = "已读取归档正文预览，未执行原文脚本。";
    } catch (error) { if (!active || seq !== generation || error.name === "AbortError") return; message = "原文暂不可读，未替换已存事实。"; }
    if (seq === generation) { previewBusy.delete(digest); render(); }
  }
  async function load() {
    if (loading) return; loading = true;
    const seq = generation, expected = id;
    message = "正在读取该次采集的归档清单"; render();
    try {
      const value = await api(`/research/source-attempts/${encodeURIComponent(expected)}`);
      if (!active || seq !== generation) return;
      if (value.attempt_id !== expected || value.source !== source || !Array.isArray(value.documents) || !Array.isArray(value.fact_ids)) throw new Error("audit identity mismatch");
      record = value; message = "归档清单已读取";
    } catch (error) { if (!active || seq !== generation || error.name === "AbortError") return; message = "采集清单暂不可读，原有行情和事实仍保留。"; }
    loading = false; render();
  }
  async function verify() {
    if (!active || !record?.input_document || busy) return;
    const seq = generation, expected = id;
    busy = true; verification = null; message = "使用已归档正文离线重算"; render();
    try {
      const value = await api(`/research/source-attempts/${encodeURIComponent(expected)}/verify`,{method:"POST"});
      if (!active || seq !== generation) return;
      if (value.attempt_id !== expected || value.network_used !== false || typeof value.matched !== "boolean") throw new Error("audit verification mismatch");
      verification = value; message = value.matched ? "本次原文与解析输入一致" : "原文重算结果有差异，不改写已存事实。";
    } catch (error) { if (!active || seq !== generation || error.name === "AbortError") return; message = "归档缺失或暂不可读，未完成离线核对；已知事实仍保留。"; }
    busy = false; render();
  }
  root.addEventListener("click",(event)=>{
    const button = event.target.closest("button"); if (!button) return;
    if (button.dataset.auditDocument) void preview(button.dataset.auditDocument);
    else if (button.dataset.auditNext) void preview(button.dataset.auditNext,true);
    else if (button.hasAttribute("data-audit-verify")) void verify();
    else if (button.dataset.auditDisclosure) {
      expanded = button.getAttribute("aria-expanded") !== "true";
      setDisclosureState(button,expanded); root.querySelector("#research-source-audit-body").hidden = !expanded;
    }
  },{signal:events.signal});
  return {
    update() {
      if (!active) return;
      const state = getState(), next = `${state.asset}:${state.product}:${state.evidence?.source_attempt_id || ""}`;
      if (next === key) return;
      ++generation; requests.abort(); requests = new AbortController(); key = next;
      id = state.evidence?.asset === state.asset ? state.evidence.source_attempt_id : null;
      source = {ETH:"validatorqueue",HYPE:"hyperliquid"}[state.asset];
      record = null; verification = null; previews.clear(); previewBusy.clear(); busy = false; loading = false; expanded = true; opened = false; message = ""; render();
    },
    open() { if (!active || !id || !source) return; opened = true; expanded = true; render(); if (!record) void load(); root.scrollIntoView({block:"start"}); document.getElementById("research-audit-title")?.focus({preventScroll:true}); },
    pause() { active = false; ++generation; requests.abort(); previewBusy.clear(); busy = false; loading = false; },
    resume() { active = true; requests = new AbortController(); if (opened && !record) void load(); },
    destroy() { this.pause(); events.abort(); },
  };
}
