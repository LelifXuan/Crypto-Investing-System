import { escapeHtml as e } from "../../core/dom.js";
import { requestJson } from "../../core/api.js";
import { renderDisclosureToggle, setDisclosureState } from "../../ui/disclosure.js";
import { MATURITY, number, priceView, utc } from "./model.js";
import { windowReading } from "./observations.js";
import { compareDecimal } from "./reasoning.js";

// Bounded by the eight asset/product contexts. Drafts survive SPA navigation in
// this tab, but are never presented as saved facts or persisted to localStorage.
const drafts = new Map();
const kinds = { close_above: "4H 收盘 ≥", close_below: "4H 收盘 ≤", touch_above: "4H 触及 ≥", touch_below: "4H 触及 ≤" };
const states = { awaiting_trigger: "尚未观察到触发", trigger_observed: "已观察到触发条件", invalidation_before_trigger: "触发前已失效", invalidation_after_trigger: "触发后已失效", expiry_observed: "已到计划期限", ambiguous: "同根 K 线顺序不明", insufficient_data: "历史不足，无法完整判断", version_ended: "本版本已结束" };
const families = { price: "价格", leverage: "杠杆", etf: "ETF", onchain: "链上", staking: "质押", supply: "供给", macro: "宏观", orderbook: "订单簿" };
const group = (name, title, choices, values) => `<fieldset><legend>${title}</legend><div class="research-plan-options">${Object.entries(choices).map(([value, label]) => `<label><input type="radio" name="${name}" value="${value}" ${values[name] === value ? "checked" : ""} required>${e(label)}</label>`).join("")}</div></fieldset>`;
const input = (name, label, values, money = false) => `<label>${label}<input name="${name}" value="${e(values[name] || "")}" type="${name === "expires_at" ? "datetime-local" : "text"}" ${money ? 'inputmode="decimal" pattern="[0-9]+([.][0-9]{1,18})?"' : ""} required></label>`;
const detail = (label, value) => `<div class="research-fact-row"><dt>${e(label)}</dt><dd>${value}</dd></div>`;
const originalSelection = (revision) => structuredClone(revision.request.evidence);
const warning = (value) => value.startsWith("not_frozen_family:") ? `未冻结${families[value.split(":")[1]] || "该类"}证据` : value.startsWith("stale_price:") ? "包含过期价格版本" : value === "closure_reuses_frozen_evidence" ? "结束版本沿用原证据，未重新核验行情" : value.startsWith("invalid_source_status:") ? "部分来源状态记录待核对" : "未选择辅助事实";
const sourceName = (key) => key.startsWith("okx:") ? `OKX ${key.includes(":1d:") ? "日线" : "4H"}` : key === "validatorqueue" ? "ETH 质押队列" : key === "hyperliquid" ? "HYPE 基金" : `CoinGlass ${({oi:"跨所 OI",funding:"OKX 费率",liquidation:"已发生清算",etf:"ETF 流量",vesting:"解锁计划"})[key.split(":").at(-1)] || "来源"}`;
const localTime = (value) => {
  const date = new Date(value);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};

function selection(state) {
  const prices = [priceView(state, state.asset, "1d"), priceView(state, state.asset, "4h")];
  const records = [...(state.evidence?.asset === state.asset ? state.evidence.records || [] : []), ...(state.coinglass?.asset === state.asset ? state.coinglass.sources.map((s) => s.record).filter(Boolean) : []),...windowReading(state,compareDecimal).records];
  return { price_snapshot_ids: prices.map((p) => p?.snapshot?.snapshot_id).filter(Boolean), fact_ids: [...new Set(records.map((r) => r.fact_id))] };
}

function formValues(revision) {
  if (!revision) return { status: "active", rule_version: "research-plan-conditions-v2" };
  const t = revision.request.terms;
  return { ...t, rule_version: t.rule_version || "research-plan-conditions-v1", trigger_kind: t.trigger.kind, trigger_price: t.trigger.price, invalidation_kind: t.invalidation.kind, invalidation_price: t.invalidation.price, expires_at: localTime(t.expires_at), status: revision.request.status, reason: "" };
}

export function createResearchPlans(root, getState, {onOpenReading,onOpenStrategy}={}) {
  let key = "", generation = 0, action = 0, active = true, needsRead = true;
  let requests = new AbortController(), events = new AbortController();
  let items = [], cursor = null, selected = null, history = [], replay = null, message = "", editorOpen = false;
  let replayAsOf = "", replayAsOfRevision = null;
  const api = (path, options = {}) => requestJson(path, { force: true, ttl: 0, retry: 0, signal: requests.signal, timeoutMs: 15000, ...options });
  const draft = () => drafts.get(key);
  const status = (text) => { message = text; const target = root.querySelector("[data-plan-status]"); if (target) target.textContent = text; };
  function remember() {
    const form = root.querySelector(".research-plan-form");
    const d = draft();
    if (form && d && !d.pending) {
      const values = Object.fromEntries(new FormData(form));
      d.evidence.level_references = (d.evidence.level_references || []).filter((r)=>values[`${r.target}_price`] === d.values[`${r.target}_price`]);
      d.values = {...d.values,...values}; renderReferenceNotice();
    }
  }
  function referenceHTML(references, hints=[]) {
    return references.map((reference)=>{
      const hint = hints.find((h)=>h.reference.target === reference.target);
      return `<div class="research-plan-reference-detail"><p><b>${reference.target === "trigger" ? "触发价" : "失效价"}来源</b> · ${hint?.source_timeframe === "1d" ? "日线" : "4H"} ${reference.kind === "retracement" ? "回撤" : "拓展"} ${e(reference.ratio)}${hint?.price ? ` · ${e(hint.price)} USDT` : ""} · ${reference.selection === "manual" ? "手选" : "自动"}锚点${hint?.verified_at ? ` · 保存时核验 ${e(utc(hint.verified_at))} UTC` : ""}</p>${hint?.anchors?.map((a,i)=>`<small>${"ABC"[i]} ${e(a.price)} · ${e(utc(a.anchor_open_ms))} · 确认 ${e(utc(a.confirmed_at_ms))} UTC</small>`).join("") || ""}<code>${e(reference.snapshot_id)} · ${e(reference.formula_version)}</code></div>`;
    }).join("");
  }
  function renderReferenceNotice() {
    const target = root.querySelector("[data-plan-reference-notice]"), d = draft(); if (!target || !d) return;
    const refs = d.evidence.level_references || [];
    target.innerHTML = refs.length ? `${referenceHTML(refs,d.reference_hints || d.base?.frozen.level_references || [])}<p>引用保留当前所选行情版本；手改对应价格会解除该引用。保存时再次离线核验。</p>` : "";
    target.hidden = !refs.length;
  }
  function readingHTML(reading, editable=false) {
    return reading ? `<div class="research-plan-reference" data-plan-reading-link><b>关联判断 · ${e(reading.title)}</b><p>证据截止 ${e(utc(reading.as_of))} UTC；判断保存 ${e(utc(reading.recorded_at))} UTC。计划版本另按自己的保存时刻冻结，资金与执行条件由你确定。</p>${editable ? '<button type="button" data-plan-unlink-reading>解除判断关联</button>' : '<button type="button" data-plan-open-reading>回看关联判断</button>'}</div>` : "";
  }
  function shell() {
    root.innerHTML = `<header class="research-plan-header"><div><h2>个人研究计划</h2><p>${getState().asset} · ${getState().product} 价格证据；实际执行产品须单独注明。</p></div><div class="research-plan-actions">${onOpenStrategy ? '<button type="button" data-plan-strategy>条件策略</button>' : ''}<button type="button" data-plan-reload>刷新计划</button><button type="button" data-plan-new>创建计划</button></div></header><p data-plan-status role="status" aria-live="polite">${e(message || "正在读取计划")}</p><div class="research-plan-workspace"><div data-plan-list></div><div data-plan-detail></div></div><div data-plan-editor></div>`;
    renderList(); renderDetail(); renderEditor();
  }
  function renderList() {
    const target = root.querySelector("[data-plan-list]"); if (!target) return;
    target.innerHTML = `${items.length ? items.map((r) => `<button class="research-plan-item" type="button" data-plan-open="${e(r.plan_id)}" aria-pressed="${selected?.plan_id === r.plan_id}"><b>${r.request.terms.hypothesis === "trend_follow" ? "趋势跟随" : "反转"} · ${r.request.terms.direction === "long" ? "多" : "空"}</b><span>版本 ${r.revision_number} · ${r.request.status === "closed" ? "手动结束" : "已记录"}</span><small>${e(utc(r.recorded_at))} UTC</small></button>`).join("") : '<p class="research-empty-copy">尚无已保存计划。</p>'}${cursor ? '<button type="button" data-plan-more>更多计划</button>' : ""}`;
  }
  function frozenHTML(r) {
    return `<p>保存时已知的证据，不随当前行情覆盖。${r.frozen.captured_at ? `冻结于 ${e(utc(r.frozen.captured_at))} UTC。` : "旧版本未单独记录证据冻结时刻。"}</p>${r.frozen.prices.map((p) => `<div class="research-plan-frozen"><b>${p.analysis.series.timeframe === "1d" ? "日线" : "4H"} · 收盘 ${e(number(p.analysis.close, 6))} USDT</b><p>首次获得 ${e(utc(p.analysis.available_at))} UTC · ${p.analysis.closed_bars} 根 · ${e(p.analysis.formula_version)}</p><p>${Object.entries(p.analysis.ema).map(([n, v]) => `EMA${e(n)} ${e(number(v.value, 6))} (${e(MATURITY[v.status] || "待核验")})`).join(" · ")}</p>${p.analysis.key_levels?.length ? p.analysis.key_levels.map((level) => `<p>${level.role === "support" ? "支撑锚点" : "阻力锚点"} ${e(number(level.price, 8))} USDT · 锚点 ${e(utc(level.anchor_open_ms))} · 确认 ${e(utc(level.confirmed_at_ms))} UTC · ${level.state === "closed_breach" ? "当时收盘已越过" : "当时收盘尚未越过"}</p>`).join("") : "<p>当时尚无已确认结构锚点。</p>"}<code>${e(p.snapshot_id)}</code></div>`).join("")}${referenceHTML((r.frozen.level_references || []).map((h)=>h.reference),r.frozen.level_references || [])}${r.frozen.facts.map((record) => `<div class="research-plan-frozen"><b>${e(families[record.fact.family] || record.fact.family)} · ${e(record.fact.metric)}</b><p>${e(record.fact.source)} · 事实 ${e(utc(record.fact.event_time))} UTC · 首次可知 ${e(utc(record.fact.available_at))} UTC</p><p>${Object.entries(record.fact.values).map(([name, value]) => `${e(name)} ${e(number(value, 8))} ${e(record.fact.unit)}`).join(" · ")}</p></div>`).join("")}<h4>冻结时的来源读取状态</h4>${r.frozen.sources?.length ? r.frozen.sources.map((source) => `<p>${e(sourceName(source.source_key))}：${source.status === "ready" ? "最近读取成功" : source.status === "source_unavailable" ? "最近读取失败" : "没有可核验读取记录"}${source.checked_at ? ` · ${e(utc(source.checked_at))} UTC` : ""}${source.error_code === "coinglass_endpoint_not_entitled" ? " · 当前套餐未开放" : source.error_code ? " · 有来源异常记录" : ""}</p>`).join("") : "<p>该旧版本未保存额外来源状态，不倒填当前状态。</p>"}${r.frozen.warnings.length ? `<p>冻结范围说明：${r.frozen.warnings.map(warning).map(e).join("；")}</p>` : ""}`;
  }
  function renderDetail() {
    const target = root.querySelector("[data-plan-detail]"); if (!target) return;
    if (!selected) { replayAsOf = ""; replayAsOfRevision = null; target.innerHTML = '<p class="research-empty-copy">选择计划查看依据与条件回看。</p>'; return; }
    const r = selected, t = r.request.terms;
    if (replayAsOfRevision !== r.revision_id) { replayAsOf = ""; replayAsOfRevision = r.revision_id; }
    const isHead = items.find((item) => item.plan_id === r.plan_id)?.revision_id === r.revision_id;
    target.innerHTML = `<h3>版本 ${r.revision_number} · ${t.hypothesis === "trend_follow" ? "趋势跟随" : "反转"} · ${t.direction === "long" ? "多" : "空"}</h3><p>${e(t.thesis)}</p>${readingHTML(r.frozen.reading)}<dl>${detail("实际执行", e(t.execution_context))}${detail("触发", `${e(kinds[t.trigger.kind])} ${e(number(t.trigger.price, 8))} USDT`)}${detail("结构失效", `${e(kinds[t.invalidation.kind])} ${e(number(t.invalidation.price, 8))} USDT`)}${detail("投入 / 追加上限", `${e(t.initial_capital)} / ${e(t.additional_capital_limit)} ${e(t.budget_currency)}`)}${detail("损失边界", `${e(t.loss_limit)} ${e(t.budget_currency)}（未关联真实持仓，未自动计算是否触及）`)}${detail("期限", `${e(utc(t.expires_at))} UTC`)}${detail("记录原因", e(r.request.reason))}</dl>
      <div class="research-plan-actions"><button type="button" data-plan-edit ${isHead ? "" : "disabled"}>${r.request.status === "closed" ? "重新观察（追加版本）" : "修订当前版本"}</button>${isHead && r.request.status === "active" ? '<button type="button" data-plan-close>手动结束计划</button>' : ""}${renderDisclosureToggle({controls:"research-plan-frozen",variant:"inline",expandLabel:"展开冻结证据",collapseLabel:"收起冻结证据",data:{planDisclosure:"frozen"}})}</div><div id="research-plan-frozen" hidden>${frozenHTML(r)}</div>
      <div class="research-plan-history" aria-label="计划版本">${historyHTML()}</div>
      <div class="research-plan-replay"><label>回看截止时间（本机时区；留空为现在）<input type="datetime-local" data-plan-asof value="${e(replayAsOf)}"></label><button type="button" data-plan-replay>检查本版本条件</button><p>自动选择该时点系统已经获得的 4H 发布；只检查价格条件，不自动确认复杂形态或实际盈亏。</p><div data-plan-replay-result>${replayHTML()}</div></div>`;
  }
  function historyHTML() {
    return history.map((v) => `<button type="button" data-plan-version="${e(v.revision_id)}" aria-pressed="${v.revision_id === selected?.revision_id}">版本 ${v.revision_number}</button>`).join("");
  }
  function renderHistory() {
    const target = root.querySelector(".research-plan-history"); if (target) target.innerHTML = historyHTML();
  }
  function replayHTML() {
    if (!replay) return "";
    const initialUnknown = replay.events.some((event)=>event.kind === "initial_partial_bar_uncertain");
    const labels = {trigger:"触发条件",invalidation:"失效条件",ambiguous_trigger_and_invalidation:"触发/失效顺序不明",initial_partial_bar_uncertain:"起始 K 线触价可能发生在计划保存之前"};
    const boundary = replay.rule_version === "research-plan-conditions-v2"
      ? "保存时所在 K 线只使用保存后可证明的条件；高低点无法确认触价发生在保存后时，保留不确定。截止时尚未收盘的 K 线不参与判断。"
      : "沿用本版本旧规则：跳过保存时正在形成的 K 线，末端未收盘 K 线也不参与判断。";
    return `<h4>${e(initialUnknown ? "起始 K 线触价时刻无法确认" : states[replay.state] || "条件待核验")}</h4><p>连续已评估 ${replay.evaluated_bars} / 预期 ${replay.expected_bars} 根；${replay.data_status === "history_gap" ? "存在历史缺口" : replay.data_status === "no_complete_bar" ? "没有可评估的完整 K 线" : "闭合 K 线已覆盖评估窗口"}。${replay.expiry_reached ? "计划期限已到。" : ""}</p>${replay.events.map((event) => `<p>${e(labels[event.kind] || "条件待核验")} · ${e(utc(event.observed_at_ms))} UTC 收盘后可知</p>`).join("")}<p>检查至 ${e(utc(replay.condition_cutoff))} UTC${replay.superseded_at ? "（后续修订终止了本版本）" : ""}。${boundary}费用、资金费用、滑点及成交均未评估。</p><code>${e(replay.evaluation_snapshot_id)}</code>`;
  }
  function renderEditor() {
    const target = root.querySelector("[data-plan-editor]"); if (!target) return;
    const d = draft();
    const newButton = root.querySelector("[data-plan-new]"); if (newButton) newButton.textContent = d ? "继续草稿" : "创建计划";
    if (!editorOpen || !d) { target.innerHTML = ""; return; }
    const v = d.values;
    if (d.closing) {
      target.innerHTML = `<form class="research-plan-form"><h3>记录计划结束</h3><p>只结束研究计划，不表示已平仓。沿用原版条件和冻结证据，无需等待当前行情；结束原因将另存为新版本。</p><label>结束原因<textarea name="reason" maxlength="1000" required ${d.pending ? "disabled" : ""}>${e(v.reason || "")}</textarea></label><div class="research-plan-actions"><button type="submit" ${d.busy ? "disabled" : ""}>${d.busy ? "正在记录" : d.pending ? "重试确认结束" : "保存结束版本"}</button><button type="button" data-plan-cancel>收起草稿</button></div></form>`;
      return;
    }
    target.innerHTML = `<form class="research-plan-form"><h3>${d.base ? "追加修订版本" : "记录新计划"}</h3><p>草稿只保留于当前标签会话。价格规则使用所选 OKX USDT 4H；实际交易品种和账户边界单独记录。</p><p data-plan-rule-notice>${v.rule_version === "research-plan-conditions-v1" ? "修订沿用原完整区间规则：保存时正在形成的 K 线不参与回看。" : "回看包含保存后的首次 4H 收盘；盘中触价若无法证明发生在保存后，将保留不确定。"}</p><div class="research-plan-form-grid"><fieldset class="research-plan-fields" ${d.pending ? "disabled" : ""}>
      ${group("hypothesis","假设类型",{trend_follow:"趋势跟随",reversal:"反转"},v)}${group("direction","研究方向",{long:"多",short:"空"},v)}
      ${group("trigger_kind","触发方式",kinds,v)}${input("trigger_price","触发价格（USDT）",v,true)}${group("invalidation_kind","结构失效方式",kinds,v)}${input("invalidation_price","失效价格（USDT）",v,true)}
      ${input("initial_capital","本计划初始投入上限",v,true)}${input("additional_capital_limit","允许追加上限（不追加填 0）",v,true)}${input("loss_limit","本计划损失上限",v,true)}
      ${group("budget_currency","三个资金边界的计价币种",{USDT:"USDT",USD:"USD",BTC:"BTC",ETH:"ETH",HYPE:"HYPE",OKB:"OKB"},v)}${input("expires_at",`到期时间（${e(Intl.DateTimeFormat().resolvedOptions().timeZone)}）`,v)}
      <label>实际执行品种 / 方式<input name="execution_context" maxlength="300" value="${e(v.execution_context || "")}" required placeholder="例如现货或币本位网格；只记录，不下单"></label><label>假设与反证<textarea name="thesis" maxlength="2000" required>${e(v.thesis || "")}</textarea></label><label>本次记录或修订的原因<textarea name="reason" maxlength="1000" required>${e(v.reason || "")}</textarea></label></fieldset></div>
      <div data-plan-reference-notice class="research-plan-reference" hidden></div><p>已选依据：${d.evidence.price_snapshot_ids.length}/2 价格版本，${d.evidence.fact_ids.length} 条辅助事实。${d.pending ? "保存结果待确认，请重试确认保存。" : ""}</p><div class="research-plan-actions"><button type="button" data-plan-evidence ${d.pending ? "disabled" : ""}>换用当前证据</button><button type="submit" ${d.busy ? "disabled" : ""}>${d.busy ? "正在保存" : d.pending ? "重试确认保存" : "保存不可变版本"}</button><button type="button" data-plan-cancel>收起草稿</button></div></form>`;
    renderReferenceNotice();
    const notice=document.createElement("div");notice.innerHTML=readingHTML(d.reading_hint || d.base?.frozen.reading,true);
    if (d.evidence.reading_id) target.querySelector(".research-plan-form")?.prepend(notice);
    notice.querySelectorAll("button").forEach((button)=>{button.disabled=Boolean(d.pending);});
  }
  async function load(more = false) {
    const gen = generation, state = getState();
    try {
      const result = await api("/research/plans", { params: {asset: state.asset, product: state.product, ...(more && cursor ? { cursor } : {})} });
      if (!active || gen !== generation) return;
      const all = more ? [...items, ...result.items] : result.items;
      items = [...new Map(all.map((r) => [r.plan_id, r])).values()]; cursor = result.next_cursor;
      status("计划已加载。"); renderList(); if (selected) renderDetail();
    } catch (error) { if (active && gen === generation && error.name !== "AbortError") status("计划读取失败，保留当前已读记录和草稿。"); }
  }
  function begin(base = null, closing = false) {
    remember();
    const current = draft();
    if (!current || base && !current.pending) {
      const currentEvidence = selection(getState());
      drafts.set(key, { values: { ...formValues(base), status: closing ? "closed" : "active" }, base, closing,
        evidence: base && (closing || base.request.evidence.level_references?.length || base.request.evidence.reading_id || currentEvidence.price_snapshot_ids.length !== 2) ? originalSelection(base) : currentEvidence,
        reading_hint:base?.frozen.reading || null });
    }
    editorOpen = true; renderEditor(); root.querySelector("form")?.scrollIntoView({block:"start"});
  }
  async function save(event) {
    event.preventDefault(); remember();
    const d = draft(); if (!d || d.busy) return;
    const gen = generation, savedKey = key;
    if (!d.pending) {
      if (d.evidence.price_snapshot_ids.length !== 2) { status("需要日线和 4H 两个已发布价格版本；请等待行情后换用当前证据。"); return; }
      const v = d.values;
      d.pending = {request_id: crypto.randomUUID(), expected_revision_id: d.base?.revision_id || null, status: v.status || "active", reason: v.reason,
        terms: d.closing ? d.base.request.terms : {asset:getState().asset, product:getState().product, hypothesis:v.hypothesis,direction:v.direction,thesis:v.thesis,execution_context:v.execution_context,
          trigger:{kind:v.trigger_kind,price:v.trigger_price},invalidation:{kind:v.invalidation_kind,price:v.invalidation_price}, initial_capital:v.initial_capital,additional_capital_limit:v.additional_capital_limit,loss_limit:v.loss_limit,budget_currency:v.budget_currency,expires_at:new Date(v.expires_at).toISOString(),rule_version:v.rule_version}, evidence:d.evidence};
    }
    d.busy = true; renderEditor(); status("正在保存计划版本");
    try {
      const record = await api(d.base ? `/research/plans/${encodeURIComponent(d.base.plan_id)}/revisions` : "/research/plans", {method:"POST",body:d.pending});
      d.pending = null; d.busy = false;
      drafts.delete(savedKey);
      if (!active || gen !== generation) return;
      drafts.delete(key); editorOpen = false; selected = record; history = [record]; replay = null;
      renderEditor(); renderDetail(); await load();
      if (active && gen === generation && selected?.revision_id === record.revision_id) {
        try { const versions = await api(`/research/plans/${encodeURIComponent(record.plan_id)}/revisions`); if (active && gen === generation && selected?.revision_id === record.revision_id) { history = versions; renderHistory(); } } catch { /* The successful write receipt remains authoritative even if history refresh fails. */ }
        status("版本已保存，旧版本和冻结证据保留。");
      }
    } catch (error) {
      d.busy = false;
      if (!active || gen !== generation || error.name === "AbortError") return;
      let code; try { code = JSON.parse(error.message).detail; } catch { /* Response unknown: keep the exact pending identity for retry. */ }
      if (typeof code === "string" && code.startsWith("research_plan_") || Array.isArray(code)) d.pending = null;
      status(code === "research_plan_revision_conflict" ? "已有新修订，请重新读取当前版本后再编辑。草稿仍保留。" : d.pending ? "保存结果未确认，请重试确认；请求身份保持不变。" : "未保存：请核对价格方向、金额边界、期限与证据；原记录未被覆盖。"); renderEditor();
    }
  }
  async function click(event) {
    const button = event.target.closest("button"); if (!button || !root.contains(button)) return;
    if (button.hasAttribute("data-plan-new")) begin();
    else if (button.hasAttribute("data-plan-strategy")) onOpenStrategy?.(button);
    else if (button.hasAttribute("data-plan-open-reading") && selected?.frozen.reading) onOpenReading?.(selected.frozen.reading.reading_id);
    else if (button.hasAttribute("data-plan-unlink-reading")) {
      remember();const d=draft();if(!d || d.pending || d.closing) return;
      delete d.evidence.reading_id;d.reading_hint=null;renderEditor();status("已解除本草稿的判断关联；旧计划版本保留原关联。");
    }
    else if (button.hasAttribute("data-plan-reload")) void load();
    else if (button.hasAttribute("data-plan-cancel")) { remember(); editorOpen = false; renderEditor(); }
    else if (button.hasAttribute("data-plan-evidence")) {
      remember(); const d = draft(), next = selection(getState()); if (!d || d.pending) return;
      if (JSON.stringify([...d.evidence.price_snapshot_ids].sort()) === JSON.stringify([...next.price_snapshot_ids].sort())) next.level_references = d.evidence.level_references || [];
      else { d.reference_hints = []; status("已换用当前证据；原价位保留为手填值，旧锚点引用已解除。"); }
      if (d.evidence.reading_id) status("已换用当前证据并解除草稿判断关联；旧计划版本保持不变。");
      d.evidence = next; d.reading_hint=null; renderEditor();
    }
    else if (button.hasAttribute("data-plan-more")) void load(true);
    else if (button.dataset.planOpen) {
      const seq = ++action, gen = generation;
      selected = items.find((r) => r.plan_id === button.dataset.planOpen); replay = null; history = []; renderDetail(); renderList();
      try { const versions = await api(`/research/plans/${encodeURIComponent(selected.plan_id)}/revisions`); if (active && gen === generation && seq === action) { history = versions; renderHistory(); } }
      catch (error) { if (active && gen === generation && error.name !== "AbortError") status("版本历史暂不可读，当前记录仍保留。"); }
    } else if (button.dataset.planVersion) { ++action; selected = history.find((r) => r.revision_id === button.dataset.planVersion); replay = null; renderDetail(); }
    else if (button.hasAttribute("data-plan-edit")) begin(selected);
    else if (button.hasAttribute("data-plan-close")) begin(selected, true);
    else if (button.dataset.planDisclosure) { const open = button.getAttribute("aria-expanded") !== "true"; setDisclosureState(button, open); root.querySelector("#research-plan-frozen").hidden = !open; }
    else if (button.hasAttribute("data-plan-replay") && selected) {
      const gen = generation, seq = ++action, rid = selected.revision_id, value = root.querySelector("[data-plan-asof]").value;
      button.disabled = true;
      try { const result = await api(`/research/plan-revisions/${encodeURIComponent(rid)}/replay`, {method:"POST",body:value ? {as_of:new Date(value).toISOString()} : {}}); if (active && gen === generation && seq === action) { replay = result; root.querySelector("[data-plan-replay-result]").innerHTML = replayHTML(); } }
      catch (error) { if (active && gen === generation && seq === action && error.name !== "AbortError") status("该时点没有可用的已知发布或完整归档，未生成回看结论。"); }
      finally { if (button.isConnected) button.disabled = false; }
    }
  }
  root.addEventListener("click", click, {signal:events.signal});
  root.addEventListener("submit", save, {signal:events.signal});
  root.addEventListener("input", (event)=>{
    if (event.target.matches("[data-plan-asof]")) { replayAsOf = event.target.value; replayAsOfRevision = selected?.revision_id || null; }
    else remember();
  }, {signal:events.signal});
  return {
    seedReading(capture) {
      if (!active) return "计划面板尚未就绪。";
      const state=getState(),receipt=capture?.receipt,output=capture?.artifact?.request?.output;
      if (!receipt || !output || receipt.asset !== state.asset || receipt.product !== state.product || receipt.price_snapshot_ids?.length !== 2) return "这份判断需要同市场日线与 4H 两个价格版本，暂未改写草稿。";
      remember();let d=draft();
      if (d?.pending || d?.busy || d?.closing) return "当前草稿正在保存或结束，请先完成该记录；已有内容保持不变。";
      const evidence={reading_id:receipt.reading_id,price_snapshot_ids:[...receipt.price_snapshot_ids],fact_ids:[...new Set(output.inputIds.filter((id)=>receipt.fact_ids.includes(id)))]};
      const same=d && JSON.stringify([...d.evidence.price_snapshot_ids].sort()) === JSON.stringify([...evidence.price_snapshot_ids].sort());
      if (!d) {d={values:formValues(null),evidence,base:null,closing:false};drafts.set(key,d);}
      if (same) evidence.level_references=d.evidence.level_references || [];
      else d.reference_hints=[];
      d.evidence=evidence;d.reading_hint=structuredClone(receipt);
      if (!d.values.thesis) d.values.thesis=[output.title,output.implication,`下一次验证：${output.next}`].join("\n").slice(0,2000);
      editorOpen=true;renderEditor();status("已将这份判断及其证据带入草稿；原价位保留为手填值，资金、触发和期限需核对。尚未保存。");
      return "";
    },
    seedReference(reference, price, hint, series) {
      if (!active) return "计划面板尚未就绪。";
      const state = getState(), source = priceView(state,state.asset,series.timeframe)?.snapshot;
      if (series.asset !== state.asset || series.product !== state.product || source?.snapshot_id !== reference.snapshot_id || source?.analysis.input_hash !== hint.input_hash) return "图表版本正在更新，请等待所选版本稳定后再带入。";
      // Exact decimal text only. Strip insignificant trailing zeros without a
      // Number round-trip; values outside the plan precision need manual review.
      price = String(price); if (price.includes(".") && !/[eE]/.test(price)) price = price.replace(/0+$/,"").replace(/[.]$/,"");
      if (!/^[0-9]+([.][0-9]{1,18})?$/.test(price) || price.replace(/[.]/,"").replace(/^0+/,"").length > 38) return "价位精度超出计划输入范围，请手动核对；未改写草稿。";
      remember(); let d = draft();
      if (d?.pending || d?.busy || d?.closing) return "当前草稿正在保存或结束，请先完成该记录；已有内容保持不变。";
      const current = selection(state);
      if (current.price_snapshot_ids.length !== 2) return "需要同市场日线和 4H 两个已发布版本，暂未改写草稿。";
      if (d && JSON.stringify([...d.evidence.price_snapshot_ids].sort()) !== JSON.stringify([...current.price_snapshot_ids].sort())) return "草稿已有不同版本证据；请先在计划中显式换用当前证据，再带入价位。";
      if (!d) { d = {values:formValues(null),evidence:current,base:null,closing:false}; drafts.set(key,d); }
      const copy = structuredClone(reference); d.values[`${copy.target}_price`] = price;
      d.evidence.level_references = [...(d.evidence.level_references || []).filter((r)=>r.target !== copy.target),copy];
      d.reference_hints = [...(d.reference_hints || d.base?.frozen.level_references || []).filter((h)=>h.reference.target !== copy.target),{reference:copy,price,...structuredClone(hint)}];
      editorOpen = true; renderEditor(); status("已带入价位与锚点来源；方向、触发方式、资金和期限仍需你填写。尚未保存。");
      const field = root.querySelector(`[name="${copy.target}_price"]`); field?.scrollIntoView({block:"center"}); field?.focus({preventScroll:true});
      return "";
    },
    update() { if (!active) return; const next = `${getState().asset}:${getState().product}`; if (next !== key) { remember(); requests.abort(); requests = new AbortController(); ++generation; ++action; key = next; items = []; cursor = null; selected = null; history = []; replay = null; editorOpen = Boolean(draft()); message = ""; shell(); needsRead = true; } if (needsRead) { needsRead = false; void load(); } },
    pause() { remember(); active = false; ++generation; ++action; requests.abort(); needsRead = true; },
    resume() { active = true; requests = new AbortController(); renderEditor(); },
    destroy() { this.pause(); events.abort(); },
  };
}
