import { mountAutomaticRead } from "../ui/automaticRead.js";
import { api, requestJson } from "../core/api.js";
import { escapeHtml as e, formatNumber, setRoot, revealContentOnce } from "../core/dom.js";
import { waitForPrecomputeTask } from "../core/precompute.js";
import { mountPageGuide } from "../ui/pageGuideFab.js";
import { terminalSummaryFromDashboard } from "./strategy/adapter.js";

const GROUPS = [
  ["rates_policy", "利率与政策", ["effr", "us02y_yield", "us10y_yield"]],
  ["inflation", "通胀与价格", ["cpi_yoy", "core_cpi_yoy"]],
  ["growth_labor", "增长与就业", ["nfp", "unemployment_rate"]],
  ["liquidity_credit", "流动性与信用", ["fed_balance_sheet", "bank_reserves", "reverse_repo", "tga"]],
  ["cross_asset_confirmation", "跨资产环境", ["dxy", "gold", "vix"]],
];
const LABELS = {effr:"有效联邦基金利率",us02y_yield:"美国2年期国债",us10y_yield:"美国10年期国债",
  cpi_yoy:"CPI 同比",core_cpi_yoy:"核心 CPI 同比",nfp:"非农就业",unemployment_rate:"失业率",
  fed_balance_sheet:"联储资产负债表",bank_reserves:"银行准备金",reverse_repo:"隔夜逆回购",tga:"财政部账户 TGA",
  dxy:"美元指数 DXY",gold:"黄金",vix:"VIX 波动率",qqq:"纳指100代理",spy:"标普500代理"};
const ALIASES = {fed_funds_rate:"effr",us_2y_yield:"us02y_yield",us_10y_yield:"us10y_yield",ust_10y_yield:"us10y_yield",dollar_index:"dxy",on_rrp:"reverse_repo"};
const layerKey = key => ({growth:"growth_labor",growth_jobs:"growth_labor",liquidity:"liquidity_credit",fed_operations:"liquidity_credit",cross_asset:"cross_asset_confirmation"})[key] || key;
const keyOf = item => ALIASES[item.indicator_key] || item.indicator_key;
const utc = value => { const raw=typeof value==='string' && value.includes('T') && !/(Z|[+-]\d\d:\d\d)$/i.test(value) ? value+'Z' : value; const d = present(value) ? new Date(raw) : null; return d && Number.isFinite(d.getTime()) ? d.toISOString().slice(0,16).replace("T"," ")+" UTC" : "观测时间未提供"; };
const present = value => value !== null && value !== undefined && !(typeof value === "string" && !value.trim());
const unitLabel = value => ({'USD million':'百万美元','USD billion':'十亿美元','thousand persons':'千人',index:'指数',persons:'人'})[value] || value || '';
const providerLabel = value => ({fred:'FRED',gateio:'Gate.io',gateio_rwa:'Gate.io 指数代理',sina_forex:'新浪财经',alpha_vantage:'Alpha Vantage'})[String(value || '').split(':')[0]] || value || '来源待核验';
// These are source availability markers stored in value_text, not readings.
// Real zero and ordinary textual observations remain displayable.
const INVALID_READING_TEXT = new Set(["unavailable","source_error","pending_release","missing","none","null","nan","source_unavailable","auth_missing","disabled","not_configured","not_implemented","parser_error","pending","proxy_required_unavailable","rate_limited","unavailable_placeholder","web_cached","placeholder","suspect_zero","-","—"]);
const numericReading = value => present(value) && (typeof value === "string" || typeof value === "number") && Number.isFinite(Number(value));
const textReading = value => typeof value === "string" && present(value) && !INVALID_READING_TEXT.has(value.trim().toLowerCase());
const valueOf = item => numericReading(item?.value_num) ? formatNumber(item.value_num,2) : textReading(item?.value_text) ? item.value_text : "—";
const hasReading = item => Boolean(item && (numericReading(item.value_num) || textReading(item.value_text)));
const TONE_LABELS = {bullish:"偏多",bearish:"偏空",neutral:"中性",mixed:"分化",unknown:"—"};

// These are published macro interpretations, not price changes. Never infer
// impact from the size of a rate, a missing score, or the card's parent bias.
function macroTone(value) {
  const tones = {bullish:"bullish",bearish:"bearish",neutral:"neutral",偏多:"bullish",偏空:"bearish",中性:"neutral"};
  const key = String(value || "").trim().toLowerCase();
  return Object.hasOwn(tones,key) ? tones[key] : "unknown";
}

function readingTone(item) {
  return hasReading(item) && item.is_scored !== false
    && !/missing|unavailable|suspect|invalid/.test(item.status || "")
    ? macroTone(item.direction || item.direction_label) : "unknown";
}

function groupTone(layers) {
  const tones = [...new Set(layers.filter(layer=>layer.is_scored !== false && layer.indicators?.some(hasReading))
    .map(layer=>macroTone(layer.bias)).filter(tone=>tone !== "unknown"))];
  return tones.length > 1 ? "mixed" : tones[0] || "unknown";
}

function changePresentation(value) {
  const text = formatNumber(value,2);
  if (!/[0-9]/.test(text)) return {text,tone:"unknown"};
  const raw = String(value).trim();
  const nonzero = /[1-9]/.test(raw.split(/[eE]/)[0]);
  const tone = !nonzero ? "neutral" : raw.startsWith("-") ? "bearish" : "bullish";
  // A display-rounded zero is not a flat market. Preserve the source precision
  // for tiny returns, and distinguish it from an actual decimal zero.
  const display = nonzero && !/[1-9]/.test(text) ? raw.replace(/^\+/,'') : text;
  return {text:tone === "bullish" ? `+${display}` : tone === "neutral" ? display.replace(/^-/,'') : display,tone};
}

export function macroItems(macro) {
  const nested = (macro?.layers || []).flatMap(layer => (layer.indicators || []).map(item => ({...item, layer_key:layer.layer_key})));
  const items = nested.length ? nested : macro?.indicators || [];
  const byKey = new Map(items.map(item => [keyOf(item),item]));
  for (const quote of macro?.market_observations || []) {
    const key=keyOf(quote);
    if (!["dxy","gold"].includes(key)) continue;
    // A different publication supplies the price, not a cached directional vote.
    byKey.set(key,{...quote,layer_key:byKey.get(key)?.layer_key || "cross_asset_confirmation",
      is_scored:false,direction:null,direction_label:null});
  }
  return [...byKey.values()];
}

export function retainMarketObservations(previous, next) {
  if (!Array.isArray(next.market_observations)) return next;
  const old=new Map((previous?.market_observations || []).map(row=>[row.indicator_key,row]));
  return {...next,market_observations:next.market_observations.map(row=>{
    const prior=old.get(row.indicator_key);
    return row.status === 'missing' && !hasReading(row) && hasReading(prior)
      ? {...prior,status:'stale'} : row;
  })};
}

function observation(item, key, compact=false, macroImpact=true) {
  const valid = hasReading(item);
  const tone = macroImpact ? readingTone(item) : "unknown";
  const impact = tone !== "unknown" ? `宏观影响：${TONE_LABELS[tone]}` : "";
  const stale = valid && /stale|cache/.test(item.status || "");
  const numericSlot = valid && numericReading(item.value_num) ? unitLabel(item.unit) === "%" ? " reading-number--percent" : " reading-number--price" : "";
  return `<div class="macro-home-observation${valid ? "" : " is-missing"}${stale ? " is-stale" : ""}" data-macro-key="${e(key)}" data-tone="${tone}"><dt>${e(LABELS[key] || item?.display_label || item?.label || key)}</dt><dd><span class="reading-number${numericSlot}"${impact ? ` aria-label="${e(valueOf(item))}，${impact}"` : ""}>${e(valid ? valueOf(item) : "—")}</span>${valid && item.unit ? `<small class="reading-unit">${e(unitLabel(item.unit))}</small>` : ""}</dd><small class="reading-clock">${valid ? `${item.time_basis ? e(item.time_basis)+' ' : ''}${e(utc(item.observation_ts))}` : "尚无有效观测"}${stale ? " · 上次证据" : ""}</small>${valid && (!compact || item.source_product) ? `<small>${e(providerLabel(item.source_provider))}${item.source_product ? ` · ${e(item.source_product)}` : ""}</small>` : ""}</div>`;
}

function macroHTML(macro) {
  const items = macroItems(macro), byKey = new Map(items.map(item=>[keyOf(item),item]));
  const sections = GROUPS.map(([key,label,priority]) => {
    const layers = (macro?.layers || []).filter(layer=>layerKey(layer.layer_key)===key);
    const tone = groupTone(layers);
    const details = items.filter(item=>layerKey(item.layer_key || item.layer || "")===key || priority.includes(keyOf(item)));
    return `<article class="card macro-home-card macro-layer-card" data-home-group="${key}" data-tone="${tone}" aria-label="${label}，宏观背景：${tone === "unknown" ? "暂无可核验倾向" : TONE_LABELS[tone]}"><header><h3>${label}</h3></header><div class="macro-home-card-body" role="region" aria-label="${label}指标" tabindex="0"><dl>${priority.map(id=>observation(byKey.get(id),id,true)).join("")}</dl><details data-macro-details="group"><summary>详情</summary><dl>${details.map(item=>observation(item,keyOf(item))).join("") || "尚无更多有效观测"}</dl></details></div></article>`;
  }).join("");
  const others = items.filter(item=>!GROUPS.some(([key,,priority])=>layerKey(item.layer_key || item.layer || "")===key || priority.includes(keyOf(item))));
  return `<div class="macro-home-groups">${sections}</div>${others.length ? `<details class="macro-home-extra"><summary>其他宏观观测</summary><dl>${others.map(item=>observation(item,keyOf(item))).join("")}</dl></details>` : ""}`;
}

function marketHTML(macro) {
  const items=macroItems(macro), byKey=new Map(items.map(item=>[keyOf(item),item]));
  return `<dl class="macro-home-market">${["dxy","us10y_yield","gold","vix","qqq","spy"].map(key=>observation(byKey.get(key),key,false,false)).join("")}</dl>`;
}

// Keep a previously verified row as a whole; never mix prices and clocks
// from different publications when one asset read returns an availability gap.
export function retainAssetObservations(previous, next) {
  const oldRows=new Map((previous?.observations || []).map(row=>[row.asset,row]));
  const newRows=new Map((next.observations || []).map(row=>[row.asset,row]));
  const sameScope=row=>row?.provider==='okx' && row.product==='SPOT' && row.timeframe==='1d' && row.quote==='USDT';
  return {...next,observations:["BTC","ETH","HYPE","OKB"].map(asset=>{
    const row=newRows.get(asset),old=oldRows.get(asset);
    if(sameScope(old) && present(old.close) && (!row || sameScope(row) && ["missing","unavailable"].includes(row.status) && !present(row.close))) {
      return {...old,status:"stale",retained_after_failure:true};
    }
    return row || {asset,status:"missing"};
  })};
}

function assetsHTML(payload) {
  const byAsset=new Map((payload?.observations || []).map(item=>[item.asset,item]));
  return `<div class="macro-home-assets">${["BTC","ETH","HYPE","OKB"].map(asset=>{
    const row=byAsset.get(asset), valid=present(row?.close), change=present(row?.change_percent);
    const movement = change ? changePresentation(row.change_percent) : null;
    return `<a class="macro-home-asset" data-page-link="research-workbench" href="/research-page?asset=${asset}&product=SPOT&timeframe=1d"><header><b>${asset}</b></header><strong>${valid ? `<span class="reading-number reading-number--price">${e(formatNumber(row.close,2))}</span> <small class="reading-unit">USDT</small>` : "日线观测待更新"}</strong>${movement ? `<p class="macro-home-change" data-tone="${movement.tone}"><span class="reading-number reading-number--percent">${e(movement.text)}</span><span class="reading-unit">%</span></p>` : ""}<small class="reading-clock">${valid ? e(utc(row.bar_close_ms)) : ""}${row?.status === "stale" ? " · 上次发布" : ""}${row?.retained_after_failure ? " · 本轮读取未完成" : ""}</small></a>`;
  }).join("")}</div><p class="macro-home-footnote">OKX 现货 · 完整 UTC 日K开收盘变化</p>`;
}

// FIX-2 / P1-2（2026-11-16，跨页闭环）：cross_page_check 核验注记与全局方向
// canonical 摘要的渲染入口迁入本页（此前只在未挂载的 pages/monitoring.js）。
// 数据取自 /monitoring/dashboard 的 terminal_summary——后端
// cross_page_consistency.apply_check_to_monitoring_summary 已保证 canonical
// 方向永远以统一策略为准、rival verdict 不进 headline；前端只负责如实呈现。
const SUMMARY_INSTRUMENT_ID = "btc-usdt-perp";
const SUMMARY_TIMEFRAME = "1d";
const CROSS_PAGE_NOTE_STATES = ["conflict", "timeframe_divergence", "unconfirmed", "stale_sources"];
const TIMEFRAME_LABELS = {"1d": "日线", "4h": "4H", "1w": "周线"};

// 四态注记：conflict / timeframe_divergence / unconfirmed / stale_sources 各自
// 携带独立状态与消息，显性渲染为跨页核验注记；aligned 无新信息不渲染注记；
// unavailable 属冷启动缺态，由读取状态行表达。注记只使用 cross_page_check
// 自己的 message，与结论行严格分行——冲突措辞、rival verdict 与核验结论都
// 不得并入结论行。
export function crossPageCheckNote(summary) {
  const check = summary && typeof summary === "object"
    && summary.cross_page_check && typeof summary.cross_page_check === "object"
    ? summary.cross_page_check : null;
  const status = String(check?.status || "");
  const message = typeof check?.message === "string" ? check.message.trim() : "";
  if (!CROSS_PAGE_NOTE_STATES.includes(status) || !message) return "";
  return `<p class="terminal-summary-cross-check" data-check-status="${e(status)}" role="status">${e(message)}</p>`;
}

export function canonicalSummaryHeadline(summary) {
  // 结论行只承载 canonical 短句（由后端按统一策略生成），绝不引用跨页核验
  // 或冲突字段。缺省文案是可读性状态，不是市场结论，也不允许用核验消息顶替。
  const value = summary && typeof summary === "object" ? summary.headline : null;
  return typeof value === "string" && value.trim()
    ? value.trim()
    : "全局摘要正在等待关键输入。";
}

function summaryHTML(summary, readFailed = false) {
  if (!summary || typeof summary !== "object") {
    return `<p class="macro-home-summary-status" role="status">${readFailed ? "全局方向核验摘要暂不可读，系统将自动重读。" : "正在读取全局方向核验摘要"}</p>`;
  }
  const timeframeKey = String(summary.canonical_timeframe || "");
  const timeframeLabel = (typeof summary.canonical_timeframe_label === "string" && summary.canonical_timeframe_label.trim())
    || TIMEFRAME_LABELS[timeframeKey] || "";
  const timeframeBadge = timeframeLabel
    ? `<span class="terminal-summary-timeframe" title="全局方向结论所依据的周期投影"><span class="status-chip chip-info">${e(timeframeLabel)}投影</span></span>`
    : "";
  const implication = typeof summary.strategy_implication === "string" && summary.strategy_implication.trim()
    ? `<p class="terminal-summary-implication">${e(summary.strategy_implication.trim())}</p>`
    : "";
  const guidance = summary.pending_strategy === true
    ? '<p class="terminal-summary-guidance">下一步：<a data-page-link="ai-strategy" href="/strategy-page">查看策略页扫描状态</a>。</p>'
    : "";
  return `${timeframeBadge}<p class="terminal-summary-headline">${e(canonicalSummaryHeadline(summary))}</p>${implication}${crossPageCheckNote(summary)}${guidance}`;
}

export async function renderMonitoring({commands}={}) {
  const url=new URL(location.href);
  if(url.searchParams.has("inspect")){url.searchParams.delete("inspect");history.replaceState(history.state,"",url.pathname+url.search+url.hash);}
  const lifetime=new AbortController(), signal=lifetime.signal;
  let requests=new AbortController(), generation=0, active=true, refreshing=false;
  const followed=new Set(), data={macro:null,assets:null,summary:null};
  let macroRevealed=false;
  setRoot(`<div class="macro-home-page"><section class="monitoring-summary-surface macro-home-section"><header class="macro-home-heading"><h2>宏观环境</h2></header><p id="macro-home-status" role="status" aria-live="polite">正在读取宏观观测</p><div id="macro-home-macro"></div></section><section class="card macro-home-section"><header><h2>市场表现</h2></header><div id="macro-home-market"></div></section><section class="card macro-home-section"><header><h2>全局市场摘要</h2></header><div id="macro-home-summary">${summaryHTML(null)}</div></section><section class="card macro-home-section"><header><h2>资产研究</h2></header><div id="macro-home-assets">${assetsHTML(null)}</div></section><footer id="monitoring-topbar" class="macro-home-footnote"></footer></div>`,{layout:"overview"});
  const root=document.getElementById("page-root");
  const written=new Map();
  const write=(id,html)=>{const el=root.querySelector(id);if(active&&el&&written.get(id)!==html){el.innerHTML=html;written.set(id,html);}};
  const status=text=>{if(active){const el=root.querySelector("#macro-home-status");el.textContent=text;el.hidden=!text;}};
  const paintMacro=()=>{
    const cardState=[...root.querySelectorAll('[data-home-group]')].map(card=>{
      const body=card.querySelector('.macro-home-card-body'),focus=document.activeElement;
      return {key:card.dataset.homeGroup,scroll:body?.scrollTop || 0,
        open:[...card.querySelectorAll('details[open]')].map(el=>el.dataset.macroDetails),
        focus:focus===body ? 'body' : body?.contains(focus) && focus?.tagName==='SUMMARY' ? focus.parentElement.dataset.macroDetails : null};
    });
    write("#macro-home-macro",macroHTML(data.macro));write("#macro-home-market",marketHTML(data.macro));
    for(const saved of cardState){
      const card=root.querySelector(`[data-home-group="${saved.key}"]`);if(!card)continue;
      const body=card.querySelector('.macro-home-card-body');
      for(const detail of card.querySelectorAll('details'))if(saved.open.includes(detail.dataset.macroDetails))detail.open=true;
      const focus=saved.focus==='body' ? body : [...card.querySelectorAll('details')].find(el=>el.dataset.macroDetails===saved.focus)?.querySelector('summary');
      focus?.focus({preventScroll:true});if(body)body.scrollTop=saved.scroll;
    }
    write("#monitoring-topbar",data.macro?.snapshot_at ? `宏观快照发布 ${e(utc(data.macro.snapshot_at))}` : "");
    if(data.macro && !macroRevealed){revealContentOnce(root.querySelector(".macro-home-groups"),{signal});macroRevealed=true;}
  };
  paintMacro();
  async function readMacro(force,token,requestSignal) {
    try {
      const value=await api.getMacroOverview({force,signal:requestSignal,timeoutMs:15000});
      if(!active||token!==generation||requestSignal.aborted)return;
      if(!value || !Array.isArray(value.layers))throw new Error('invalid macro response');
      data.macro=retainMarketObservations(data.macro,value);paintMacro();
      status(value.freshness_state === "stale" ? "保留上次宏观快照，正在更新" : value.freshness_state === "missing" ? value.refresh_task_key ? "宏观快照待补齐，正在更新" : "宏观快照待补齐，系统将自动重读" : value.layers?.length ? "" : "宏观观测待补齐");
      const task=value.refresh_task_key, identity=`${task}:${value.snapshot_at || "missing"}`;
      if(task && !followed.has(identity)) {
        followed.add(identity);
        try {await waitForPrecomputeTask(task,{signal:requestSignal,maxAttempts:90});
          if(active && token===generation && !requestSignal.aborted)await readMacro(true,token,requestSignal);
        } catch(error) {if(error.name!=="AbortError" && active && token===generation)status("本轮宏观更新未完成，保留已读取观测，系统将自动重读");}
      }
    } catch(error) {if(error.name!=="AbortError" && active && token===generation)status(data.macro ? "宏观读取失败，保留上次观测" : "宏观观测暂不可读，系统将自动重读");}
  }
  function load(force=false, outerSignal=null) {
    if(!active || signal.aborted)return Promise.resolve();
    requests.abort();requests=new AbortController();const requestSignal=AbortSignal.any([requests.signal,signal,...(outerSignal?[outerSignal]:[])]),token=++generation;
    const macro=readMacro(force,token,requestSignal);
    const readAssets=async()=>{
      try {const value=await requestJson("/research/market-overview",{force,ttl:force?0:60,signal:requestSignal,timeoutMs:15000});
        if(!active||token!==generation||requestSignal.aborted)return;
        if(!Array.isArray(value?.observations))throw new Error('invalid observation response');
        root.querySelector("#macro-home-assets > .macro-home-read-notice")?.remove();
        data.assets=retainAssetObservations(data.assets,value);write("#macro-home-assets",assetsHTML(data.assets));
      } catch(error) {if(error.name!=="AbortError"&&active&&token===generation){
        if(data.assets){write("#macro-home-assets",assetsHTML(data.assets));const region=root.querySelector("#macro-home-assets");region.querySelector(".macro-home-read-notice")?.remove();region.insertAdjacentHTML("afterbegin",'<p class="macro-home-read-notice" role="status">本轮读取未完成，保留上次数据。</p>');}
        else write("#macro-home-assets",'<p role="status">数据暂不可读，系统将自动重读。</p>'+assetsHTML(null));
      }}
    };
    const readSummary=async()=>{
      try {
        const value=await api.getMonitoringDashboard(SUMMARY_INSTRUMENT_ID,SUMMARY_TIMEFRAME,{force,signal:requestSignal,timeoutMs:15000});
        if(!active||token!==generation||requestSignal.aborted)return;
        const summary=terminalSummaryFromDashboard(value);
        if(!summary)throw new Error("invalid summary response");
        data.summary=summary;write("#macro-home-summary",summaryHTML(data.summary));
      } catch(error) {
        if(error.name!=="AbortError"&&active&&token===generation){
          // 失败保留上次摘要（last-known-good），不回退成空壳；从未读取成功时
          // 只显示可读性状态，不补造方向结论。
          write("#macro-home-summary",summaryHTML(data.summary,true));
        }
      }
    };
    return Promise.allSettled([macro,readAssets(),readSummary()]);
  }
  const guide=mountPageGuide("monitoring-overview");void load();
  const automatic=mountAutomaticRead(({signal})=>load(true,signal),{signal});
  return {unmount(){active=false;requests.abort();lifetime.abort();guide.unmount();},pause(){automatic.pause();requests.abort();},resume(){automatic.resume();}};
}
