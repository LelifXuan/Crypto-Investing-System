import { escapeHtml as escapeText } from "../../core/dom.js";
import { requestJson } from "../../core/api.js";
import { priceView, utc } from "./model.js";
import { researchReading } from "./reading_v28.js";
import { fomcSummaryHTML } from "./fomc_presentation.js";
import { compactReadingInputs } from "./capture_v5.js";
import { readingReasonsHTML, horizonReadingHTML, readingText } from "./reading_presentation.js";
import { canonical, replayReading } from "./reading_replay.js";

const e = (value) => escapeText(readingText(value));

export function captureReadingInputs(state) {
  const prices=["1d","4h"].map((timeframe)=>{
    const v=priceView(state,state.asset,timeframe);
    return v ? {series:v.series,status:v.status,snapshot:v.snapshot ?? null,trend_systems:v.trend_systems ?? null} : null;
  });
  if (!state.data?.generated_at || prices.some((p)=>!p)) throw new Error("Workbench not ready");
  const four=prices[1].snapshot, chart=state.chart;
  const matched=chart && four && chart.snapshot_id === four.snapshot_id && chart.input_hash === four.analysis.input_hash && chart.series.timeframe === "4h" && chart.series.asset === state.asset && chart.series.product === state.product;
  // JSON cloning keeps exactly the wire representation, omitting undefined
  // output fields and preserving decimal strings and the captured error flags.
  return compactReadingInputs(JSON.parse(JSON.stringify({asset:state.asset,product:state.product,timeframe:state.timeframe,
    data:{product:state.product,generated_at:state.data.generated_at,prices},
    chart:matched ? {snapshot_id:chart.snapshot_id,input_hash:chart.input_hash,series:chart.series,technical:chart.technical} : null,
    coinglass:state.coinglass?.asset === state.asset ? state.coinglass : null,
    evidence:state.evidence?.asset === state.asset ? state.evidence : null,
    observations:state.observations ?? null,
    participation:state.participation ?? null,participationError:Boolean(state.participationError),
    compression:state.compression ?? null,compressionError:Boolean(state.compressionError),
    compressionEpisodes:state.compressionEpisodes ?? {fourHour:null,daily:null},
    compressionEpisodeErrors:state.compressionEpisodeErrors ?? {fourHour:false,daily:false},
    divergences:state.divergences ?? {current:null},
    divergenceErrors:state.divergenceErrors ?? {current:false},
    divergenceEvolution:state.divergenceEvolution ? {...Object.fromEntries(Object.entries(state.divergenceEvolution).filter(([key])=>key!=="current")),schema_version:"research-divergence-evolution-attachment-v1"} : null,
    divergenceEvolutionError:Boolean(state.divergenceEvolutionError),
    classicModels:state.classicModels ?? null,
    classicModelsErrors:state.classicModelsErrors ?? {fourHour:false,daily:false},
    calendar:state.calendar ?? null,
    onchain:state.onchain?.asset === state.asset ? state.onchain : null,
    ethStaking:state.ethStaking?.asset === state.asset ? state.ethStaking : null,
    ethWithdrawals:state.ethWithdrawals?.asset === state.asset ? state.ethWithdrawals : null,
    macroContext:state.macroContext?.scope === "GLOBAL" ? state.macroContext : null,
    fomcContext:state.fomcContext?.asset===state.asset&&state.fomcContext.product===state.product?state.fomcContext:null,
    fomcContextError:Boolean(state.fomcContextError),
    macroReleases:state.macroReleases?.asset === state.asset && state.macroReleases?.product === state.product ? state.macroReleases : null,
    liquidity:state.liquidity?.asset === state.asset && state.liquidity?.product === state.product ? state.liquidity : null,
    ...Object.fromEntries(["priceReadError","coinglassError","evidenceError","observationsError","liquidityError","calendarError","onchainError","macroContextError","macroReleasesError","ethStakingError","ethWithdrawalsError"].map((key)=>[key,Boolean(state[key])]))})));
}

export function createReadingArchive(root,getState,{onVisibilityChange}={}) {
  let active=true,opened=false,key="",generation=0,busy=false,loading=false,needsRead=true;
  let requests=new AbortController(),events=new AbortController();
  let items=[],cursor=null,selected=null,message="",verification="",pending=null,selectionGeneration=0;
  const api=(path,options={})=>requestJson(path,{force:true,ttl:0,retry:0,timeoutMs:20000,signal:requests.signal,...options});
  const context=()=>`${getState().asset}:${getState().product}`;
  const market=()=>getState().product === "SPOT" ? "现货" : "永续合约";
  function render() {
    root.hidden=!opened;if (!opened) {root.innerHTML="";return;}
    const focus=root.contains(document.activeElement) ? document.activeElement.id : null;
    const focusedReading=root.contains(document.activeElement) ? document.activeElement.dataset.readingOpen : null;
    const d=selected?.artifact.request.output,r=selected?.receipt;
    root.innerHTML=`<header class="research-plan-header"><div><h2 id="research-reading-title" tabindex="-1">${e(getState().asset)} 判断留档</h2><p>${e(market())} · 回看已保存的判断，选择记录后查看当时的依据。</p></div><div class="research-plan-actions"><button type="button" id="reading-capture" data-reading-save ${busy ? "disabled" : ""}>${busy ? "正在保存" : pending ? "重试保存同一判断" : "保存当前判断"}</button><button type="button" data-reading-close>返回当前研究</button></div></header><p data-reading-status role="status" aria-live="polite">${e(message)}</p><div class="research-plan-workspace research-reading-workspace" data-has-selection="${Boolean(d)}"><div aria-label="历史判断列表">${items.map((item)=>`<button type="button" class="research-plan-item" data-reading-open="${e(item.reading_id)}" aria-pressed="${item.reading_id === r?.reading_id}"><b>${e(item.title)}</b><small>${e(market())} · 保存 ${e(utc(item.recorded_at))} UTC</small></button>`).join("") || (loading ? "正在读取判断留档" : "尚无判断留档；可保存当前研究，供日后回看。")}${cursor ? '<button type="button" data-reading-more>更多留档</button>' : ""}</div><div ${d ? "" : "hidden"}>${d ? `<article class="research-reading-capture"><p class="research-reading-history-label">历史判断 · ${e(r.asset)} ${e(market())}</p><h3>${e(d.title)}</h3><p>${e(d.implication)}</p>${d.divergenceContext?.focus ? `<p data-captured-divergence>${e(d.divergenceContext.focus)}</p>` : ""}<p><b>当时下一步</b> ${e(d.next)}</p><p>证据截止 ${e(utc(r.as_of))} UTC；保存 ${e(utc(r.recorded_at))} UTC。</p><p>以下保留保存时的判断，不随当前行情更新。</p>${d.horizonContext ? horizonReadingHTML(d.horizonContext,{archived:true}) : `<div class="research-plan-options">${d.scenarios.map((s)=>`<div><b>${s.side === "long" ? "多头路径" : "空头路径"} · ${e(s.label)}</b><p>${e(s.next)}</p><p>${e(s.invalidationText)}</p></div>`).join("")}</div>`}${d.divergenceEvolutionContext?.focus?`<p data-captured-weekly-contact>${e(d.divergenceEvolutionContext.focus)}</p>`:""}${d.divergenceEvolutionContext?.notice?`<p data-captured-divergence-change>${e(d.divergenceEvolutionContext.notice)}</p>`:""}${d.compressionContext?.focus?`<p data-captured-compression>${e(d.compressionContext.focus)}</p>`:""}${d.participationContext?.focus?`<p data-captured-participation>${e(d.participationContext.focus)}</p>`:""}${d.modelChanges?.notice ? `<p data-captured-model-change>${e(d.modelChanges.notice)}</p>` : ""}<p>${e(d.fundingTakeaway)}</p>${d.liquidityTakeaway ? `<p>${e(d.liquidityTakeaway)}</p>` : ""}${d.macroTakeaway ? `<p data-captured-macro>${e(d.macroTakeaway)}</p>` : ""}${fomcSummaryHTML(d.fomcPolicy)}<details><summary>当时判断依据</summary>${readingReasonsHTML(d.reasons,{compression:d.compressionContext,participation:d.participationContext,policy:d.fomcPolicy})}</details><button type="button" id="reading-replay" data-reading-replay ${busy ? "disabled" : ""}>按留档规则离线重算</button><p data-reading-verification>${e(verification)}</p></article>` : "选择一份留档，可核对当时的主线、矛盾和下一次验证条件。"}</div></div>`;
    if (focus) document.getElementById(focus)?.focus({preventScroll:true});
    else if (focusedReading) [...root.querySelectorAll("[data-reading-open]")].find((button)=>button.dataset.readingOpen === focusedReading)?.focus({preventScroll:true});
    if (pending) {
      const button=document.createElement("button");button.type="button";button.dataset.readingNew="";button.textContent="另存此刻的新判断";button.disabled=busy;
      root.querySelector(".research-plan-actions")?.append(button);
    }
  }
  async function list(more=false) {
    if (!active || loading) return;loading=true;const seq=generation;
    try {
      const state=getState(),value=await api("/research/readings",{params:{asset:state.asset,product:state.product,...(more ? {cursor} : {})}});
      if (!active || seq !== generation) return;
      if (!Array.isArray(value.items) || value.items.some((i)=>`${i.asset}:${i.product}` !== key)) throw new Error("Reading page scope mismatch");
      items=more ? [...items,...value.items] : value.items;cursor=value.next_cursor;needsRead=false;
    } catch(error) {if (active && seq === generation && error.name !== "AbortError") message="留档列表读取失败，请重试。";}
    finally {if (seq === generation) {loading=false;render();}}
  }
  async function select(id) {
    const seq=generation,selection=++selectionGeneration;verification="";
    try {
      const value=await api(`/research/readings/${encodeURIComponent(id)}`);
      if (!active || seq !== generation || selection !== selectionGeneration) return;
      if (value.receipt.reading_id !== id || `${value.receipt.asset}:${value.receipt.product}` !== key) throw new Error("Reading identity mismatch");
      selected=value;message="已读取当时留档，未用当前规则替换。";render();
    } catch(error) {if (active && seq === generation && selection === selectionGeneration && error.name !== "AbortError") {message="这份留档的归档内容暂不可核验，保留当前已展示版本。";render();}}
  }
  async function save() {
    if (!active || busy) return;const seq=generation;busy=true;verification="";
    try {
      if (!pending) {
        const inputs=captureReadingInputs(getState());
        const output=JSON.parse(JSON.stringify(researchReading(inputs)));
        const rules=await api("/research/reading-rules");
        if (!active || seq !== generation) return;
        const checked=await replayReading(rules,inputs,{signal:requests.signal});
        if (canonical(checked) !== canonical(output)) throw new Error("Reading rules changed");
        pending={request_id:crypto.randomUUID(),rule_digest:rules.rule_digest,inputs,output};
      }
      message="正在保存这一版判断；重试沿用相同版本。";render();
      const receipt=await api("/research/readings",{method:"POST",body:pending});
      if (!active || seq !== generation) return;
      if (`${receipt.asset}:${receipt.product}` !== key) throw new Error("Reading receipt scope mismatch");
      pending=null;selected=null;++selectionGeneration;message="已保存当前判断，可从历史记录中回看。";needsRead=true;
      await list();
    } catch(error) {if (active && seq === generation && error.name !== "AbortError") message=pending ? "保存回执未确认；可重试同一判断，避免重复留档。" : "尚未保存；等待完整读取，或刷新页面使规则与输入一致。";}
    finally {if (seq === generation) {busy=false;render();}}
  }
  async function replay() {
    if (!active || !selected || busy) return;
    const seq=generation,detail=selected;busy=true;verification="正在使用留档输入与原规则重算，不读取当前行情。";render();
    try {
      const result=await replayReading(detail.artifact.rules,detail.artifact.request.inputs,{signal:requests.signal});
      if (!active || seq !== generation || selected?.receipt.reading_id !== detail.receipt.reading_id
        || selected?.receipt.reading_document !== detail.receipt.reading_document) return;
      verification=canonical(result) === canonical(detail.artifact.request.output) ? "本浏览器按留档规则重算一致；未调用当前行情或替换旧判断。" : "重算与留档文字不同，请核对原版本；未改写留档或当前判断。";
    } catch(error) {if (active && seq === generation && error.name !== "AbortError") verification="离线重算未完成；仍保留原判断，未用当前规则代替。";}
    finally {if (seq === generation) {busy=false;render();}}
  }
  const update=()=>{
    if (!active) return;
    if (key !== context()) {
      ++generation;requests.abort();requests=new AbortController();key=context();items=[];cursor=null;selected=null;pending=null;busy=false;loading=false;needsRead=true;message="";verification="";
      if (opened) void list();render();
    }
  };
  root.addEventListener("click",(event)=>{
    const button=event.target.closest("button");if (!button) return;
    if (button.hasAttribute("data-reading-save")) void save();
    else if (button.hasAttribute("data-reading-new")) {pending=null;void save();}
    else if (button.dataset.readingOpen) void select(button.dataset.readingOpen);
    else if (button.hasAttribute("data-reading-more")) void list(true);
    else if (button.hasAttribute("data-reading-replay")) void replay();
    else if (button.hasAttribute("data-reading-close")) {
      close();
    }
  },{signal:events.signal});
  function close({restoreFocus=true}={}) {
    if (!opened) return;
    opened=false;++generation;++selectionGeneration;requests.abort();requests=new AbortController();busy=false;loading=false;needsRead=true;
    selected=null;verification="";if(!pending) message="";render();onVisibilityChange?.(false);
    if(restoreFocus) document.querySelector('[data-research-jump="readings"]')?.focus({preventScroll:true});
  }
  return {update,close,open(){update();opened=true;render();onVisibilityChange?.(true);if(needsRead) void list();},
    openReading(id){this.open();if(selected?.receipt.reading_id !== id){selected=null;verification="";message="正在读取此计划关联的判断";render();}void select(id);},
    pause(){active=false;++generation;requests.abort();busy=false;loading=false;},
    resume(){active=true;requests=new AbortController();update();if(opened && needsRead) void list();render();},
    destroy(){active=false;++generation;requests.abort();events.abort();root.innerHTML="";}};
}
