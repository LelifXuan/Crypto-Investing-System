import { indicatorPanelHTML } from "./participation_presentation.js";
import { chartPlaceholderHTML, chartReading, coldResearchRead, readingStatusHTML, skeletonLines, workbenchReading } from "./loading.js";
import { FRESHNESS_STATUS_TEXT } from "../../core/freshness.js";
import { readingReasonsHTML, horizonReadingHTML, readingText } from "./reading_presentation.js";
import { escapeHtml as escapeText } from "../../core/dom.js";
import { renderDisclosureToggle } from "../../ui/disclosure.js";
import { coverageRows, marketContext } from "./context.js";
import { researchReading } from "./reading_v28.js";
import { macroOverviewText } from "./fomc_presentation.js";
import { classifyPrimarySystems } from "./primary_context.js";
import { withdrawalETH } from "./observations.js";
import { ASSETS, PHASES, researchProfile, compact, number, priceView, stale, trendLabel, directionLabel, utc } from "./model.js";

const e = (value) => escapeText(readingText(value));

const row = (label, value) => `<div class="research-fact-row"><dt>${e(label)}</dt><dd>${value}</dd></div>`;
const disclosure = (name, label, open, body) => `<div class="research-${name}">${renderDisclosureToggle({ controls: `research-${name}-body`, expanded: Boolean(open), expandLabel: `展开${label}`, collapseLabel: `收起${label}`, variant: "inline", data: { researchDisclosure: name } })}<div id="research-${name}-body" ${open ? "" : "hidden"}>${body}</div></div>`;

export function shellHTML() {
  return `<div class="research-workbench" data-research-state="reading" data-research-view="current">
    <div class="research-overview">
      <div id="research-job-status" class="research-job-status" role="status" aria-live="polite">正在读取已发布证据</div>
      <div class="research-toolbar"><div class="research-controls"><div class="research-segment" role="group" aria-label="研究市场">
        <button type="button" data-product="SPOT" aria-pressed="true">SPOT</button><button type="button" data-product="SWAP" aria-pressed="false">SWAP</button>
      </div><a href="/monitoring-page" data-page-link="monitoring-overview">返回监控总览</a></div></div>
    <section id="research-context" class="research-context" aria-label="所选资产研究主线"></section>
    </div>
    <div id="research-matrix"></div><div class="research-main-grid"><section id="research-price-detail" class="research-price-detail"></section><aside class="research-rail" aria-label="研究辅助信息" tabindex="0"><div id="research-hypotheses" class="research-hypotheses"></div><div id="research-evidence" class="research-evidence-band"></div></aside></div>
    <section id="research-coverage" class="research-coverage" aria-label="研究证据覆盖"></section>
  </div>`;
}

export function matrixHTML(state) {
  return `<div class="research-asset-strip" role="group" aria-label="四资产研究矩阵">${ASSETS.map((asset)=>{
    const day = priceView(state,asset,"1d"), four = priceView(state,asset,"4h");
    const label = (view)=>{
      const system=view?.trend_systems;if (!system) return trendLabel(view);
      const current=researchProfile(system)?.arrangement;
      const context=classifyPrimarySystems(system);
      const direction=current ? context.known ? context.title : `EMA ${{up:"多头排列",down:"空头排列",mixed:"纠缠",unknown:"—"}[context.ema]}，VEGAS ${{up:"多头排列",down:"空头排列",mixed:"纠缠",unknown:"—"}[context.vegas]}` : directionLabel(system.combined_direction);
      // 2026-11-11：审查曾把「VEGAS — · VEGAS周期不足」记为 P2-1 措辞重复，
      // 但 tests/test_research_browser.py 与 test_research_dynamic_horizons_browser.py
      // 各有两处断言显式锁定该文案。前者表达「不可用」，后者给出「为什么」，
      // 属于刻意并列而非笔误；贸然去重会破坏既有契约，故保留原样。
      const suffix=current ? (system.confirmed ? " · 排列成立" : system.history_contiguous === false ? " · 窗口断档" : [system.ema_maturity,system.vegas_maturity].some((m)=>m !== "ready") ? ` · ${[["EMA",system.ema_maturity],["VEGAS",system.vegas_maturity]].filter(([,m])=>m!=="ready").map(([name])=>name).join("/")}周期不足` : "") : system.confirmed ? " · 双系统确认" : system.vegas_maturity === "warming" ? " · 旧口径预热中" : " · 待确认";
      return direction+suffix;
    };
    return `<button type="button" data-research-asset="${asset}" aria-pressed="${asset === state.asset}"><b>${asset}</b>${coldResearchRead(state) ? `<span class="research-matrix-wait" aria-label="日线与4H证据读取中">${skeletonLines()}</span>` : `<span>日线 ${e(label(day))}</span><span>4H ${e(label(four))}${stale(four) || stale(day) ? " · 使用上次证据" : ""}</span>`}</button>`;
  }).join("")}</div>`;
}

export function contextHTML(state) {
  if (coldResearchRead(state)) return `<div class="research-context-main research-context-wait"><h2>正在读取研究证据</h2><span class="research-context-skeleton" aria-hidden="true">${skeletonLines()}</span></div>`;
  const r = marketContext(state);
  const participationFocus=r.participationContext&&(r.participationContext[state.timeframe==='1d'?'daily':'fourHour'].status!=='unknown'||state.participationError)?`<span data-participation-focus> · ${e(r.participationContext.focus)}</span>`:"";
  const toggle = renderDisclosureToggle({controls:"research-reasoning-body",expanded:Boolean(state.reasoning),expandLabel:"展开判断依据",collapseLabel:"收起判断依据",variant:"inline",data:{researchDisclosure:"reasoning"}});
  const delta=r.conditionChanges,scenario=r.scenarioChanges;
  const modelNotice=r.modelChanges?.notice;
  const evolutionNotice=r.divergenceEvolutionContext?.notice;
  const changeNotice=[modelNotice,evolutionNotice].filter(Boolean).join(" ");
  const deltaLine=changeNotice || scenario?.status !== "unavailable" && scenario?.summary
    ? `<p class="research-condition-change" data-scenario-change ${modelNotice ? "data-model-change" : ""} ${evolutionNotice ? "data-divergence-change" : ""}>${changeNotice ? e(changeNotice)+" " : "情景对照："}${scenario?.status !== "unavailable" && scenario?.summary ? e(scenario.summary) : ""}</p>`
    : delta?.status !== "unavailable" && delta?.text ? `<p class="research-condition-change" data-condition-change>${e(delta.status === "four_hour_only" ? "相邻4H（前序日线待核验）" : "相邻4H")}：${e(delta.text)}</p>` : "";
  const chain = `<p class="research-reading-clock">${e(r.evidenceClock)}</p>${readingReasonsHTML(r.reasons,{compression:r.compressionContext,participation:r.participationContext,policy:r.fomcPolicy})}`;
  return `<div class="research-context-main" data-availability="${r.availability}" data-context-tone="${r.tone}" data-reading-regime="${r.regime}" data-reading-version="${r.version}"><h2>${e(r.title)}</h2><p>${e(r.implication)}</p>${r.divergenceContext?.focus?`<p data-divergence-focus>${e(r.divergenceContext.focus)}</p>`:""}${r.divergenceEvolutionContext?.focus?`<p data-weekly-contact-focus>${e(r.divergenceEvolutionContext.focus)}</p>`:""}${r.compressionContext?.focus?`<p data-compression-focus>${e(r.compressionContext.focus)}${participationFocus}</p>`:""}${deltaLine}</div><div class="research-context-next"><b>下一次核验</b><p>${e(r.next)}</p><div class="research-context-actions"><button type="button" data-research-jump="coverage">查看证据覆盖</button>${toggle}</div></div><div id="research-reasoning-body" class="research-reading-details" ${state.reasoning ? "" : "hidden"}>${chain}</div>`;
}

export function coverageHTML(state) {
  const labels = {published:"已有发布 / 事实",last_known:"上次证据，待更新",building:"正在获取",missing:"缺少观测",read_failed:"读取状态失败",permission:"当前套餐未开放",not_included:"未纳入本研究发布",not_applicable:"不适用"};
  const rows = coverageRows(state);
  const available = rows.filter(item=>item.displayable).length;
  const previous = rows.filter(item=>item.state === "last_known").length;
  const summary = `${available}/${rows.filter(item=>item.state !== "not_applicable").length} 项可展示${previous ? ` · ${previous} 项上次证据` : ""}`;
  const cards = rows.map(item=>`<article class="research-coverage-row" role="listitem" data-coverage="${item.id}" data-source-state="${item.state}"><header><b>${e(item.label)}</b><span class="research-coverage-state">${e(labels[item.state])}</span></header><small>${e(item.scope)}${item.compressionNote?`<span data-compression-coverage="${item.id}"> · ${e(item.compressionNote)}</span>`:''}${item.participationNote?`<span data-participation-coverage="${item.id}"> · ${e(item.participationNote)}</span>`:''}</small>${item.eventTime || item.checkedAt ? `<p class="research-coverage-clocks">${item.eventTime ? `<span>事实 ${e(utc(item.eventTime))}</span><span>首次可知 ${e(utc(item.knownAt))}</span>` : ""}${item.checkedAt ? `<span>核验 ${e(utc(item.checkedAt))}</span>` : ""}</p>` : ""}<p class="research-coverage-note">${e(item.note)}</p></article>`).join("");
  return `<header class="research-coverage-head"><div class="research-coverage-heading"><h2 id="research-coverage-title" tabindex="-1">${state.asset} 数据详情</h2><span class="research-coverage-summary">${e(summary)}</span></div>${renderDisclosureToggle({controls:"research-coverage-body",expanded:state.coverage,expandLabel:"展开覆盖明细",collapseLabel:"收起覆盖明细",variant:"section-compact",data:{researchDisclosure:"coverage"}})}</header><div id="research-coverage-body" ${state.coverage ? "" : "hidden"}><div class="research-coverage-grid" role="list" aria-label="${state.asset} 研究数据覆盖">${cards}</div>${evidenceHTML(state,{detailsOnly:true})}${scheduleTableHTML(state)}<p class="research-coverage-footer">UTC · 官方排期见<a href="/macro-calendar-page" data-page-link="macro-calendar">宏观日历</a>。</p></div>`;
}

function scheduleTableHTML(state) {
  const schedule = state.asset === "HYPE" && state.evidence?.asset === "HYPE" ? state.evidence.supply_schedule : null;
  if (!schedule) return "";
  return `<section class="research-supply-schedule" aria-label="HYPE 计划解锁节点"><header><h3>HYPE 固定解锁计划</h3><span>核心贡献者 · ${schedule.nodes.length} 个节点</span></header><p>来源：<a href="https://tokenomist.ai/hyperliquid/supply-analytics" target="_blank" rel="noopener noreferrer">Tokenomist 计划表</a>。</p><dl class="research-schedule-grid">${schedule.nodes.map(n=>`<div class="research-schedule-node"><dt>${e(n.scheduled_date)}</dt><dd>${e(number(n.quantity))} HYPE</dd></div>`).join("")}</dl></section>`;
}

export function priceHTML(state) {
  const view = priceView(state), snapshot = view?.snapshot, analysis = snapshot?.analysis;
  const system = state.chart?.technical?.systems || view?.trend_systems;
  const profile = researchProfile(system);
  const primary = profile?.periods || [];
  const legacy = profile?.price === "crypto-price-v1";
  return `<header class="research-chart-head"><h2>${state.asset} · ${state.timeframe === "4h" ? "4H" : "日线"}</h2><div class="research-segment" role="group" aria-label="研究周期"><button type="button" data-timeframe="1d" aria-pressed="${state.timeframe === "1d"}">日线</button><button type="button" data-timeframe="4h" aria-pressed="${state.timeframe === "4h"}">4H</button></div><div class="research-chart-range" role="group" aria-label="图表显示根数">${[60,120,240,480].map((n)=>`<button type="button" data-chart-limit="${n}" aria-pressed="${(state.chartLimit || 120) === n}">${n} 根</button>`).join("")}</div><div class="research-chart-display" role="group" aria-label="价格坐标" title="只改变坐标显示，斐波那契锚点和价位保持不变"><button type="button" data-chart-scale="linear" aria-pressed="${state.chartScale !== "log"}">线性</button><button type="button" data-chart-scale="log" aria-pressed="${state.chartScale === "log"}">对数</button></div><div class="research-chart-display" role="group" aria-label="纵轴范围"><button type="button" data-chart-range="price" aria-pressed="${state.chartRange !== "indicators"}">价格聚焦</button><button type="button" data-chart-range="indicators" aria-pressed="${state.chartRange === "indicators"}">全部指标</button></div><div class="research-chart-legend">${primary.map(period => `<span data-ema="${period}">EMA${period}</span>`).join("")}${legacy ? "" : '<span data-ema="12">EMA12 判定线</span>'}<span data-tunnel="fast">VEGAS 144/169</span><span data-tunnel="slow">VEGAS 576/676</span></div></header>
    <div class="research-source-line">OKX · ${state.product} · UTC · USDT${profile && profile.price !== "crypto-price-v3" ? ` <span>历史 EMA ${primary.join("/")}</span>` : ""}${stale(view) ? ` <span class="research-availability-note">${e(FRESHNESS_STATUS_TEXT.expired)}，待更新</span>` : ""}<span id="research-chart-scale-note" class="research-chart-scale-note" role="status"></span>${analysis ? ` <span>最新收盘 ${e(utc(analysis.event_time_ms))}</span>` : ""}</div>
    <div id="research-chart-readout" class="research-chart-readout" aria-live="off">移动指针或使用左右方向键查看 K 线</div>
    <div class="research-chart-stage" aria-busy="${chartReading(state, view)}"><canvas id="research-candle-chart" aria-label="${state.asset} ${state.timeframe} 已收盘 K 线、EMA、VEGAS 与斐波那契参考位；左右方向键查看 K 线" tabindex="0" role="img"></canvas>${!state.chart ? chartPlaceholderHTML(state, view) : ""}</div>
    ${indicatorPanelHTML(state)}
    <div id="research-fibonacci"></div>`;
}

export function hypothesesHTML(state) {
  const r = researchReading(state);
  const snapshot = priceView(state)?.snapshot;
  const notice = coldResearchRead(state) ? "正在读取主次判断所需的价格与结构证据。"
    : r.availability === "last_known" ? `上次行情截至 ${utc(snapshot?.analysis?.event_time_ms)} UTC。当前价格待核验，暂不生成本轮主次验证与失效。`
    : r.availability === "missing" ? "价格证据尚未齐备，主次判断暂不可用；可在证据覆盖中查看缺口。"
    : r.availability !== "published" ? "价格版本、连续性或知识时点尚未通过核验，暂不生成当前主次条件。"
    : state.observationsError ? "周线与结构依据读取失败；保留已核验的价格，缺失条件不补猜。"
    : !state.observations ? "正在读取周线与结构依据；已核验的周期先行展示。"
    : r.horizonContext.rows.some((row)=>row.direction === "unknown") ? "部分周期历史或方向条件不足，缺失项保留未知；可展开证据覆盖核对。" : "";
  return `${horizonReadingHTML(r.horizonContext, {notice})}<p class="research-horizon-notice" data-research-exit-gap>当前研究证据未提供独立目标位或完整退出方案。</p>`;
}


export function evidenceHTML(state, {detailsOnly=false}={}) {
  const records = state.evidence?.asset === state.asset ? state.evidence.records || [] : [];
  const sources = state.coinglass?.asset === state.asset ? state.coinglass.sources.filter((source)=>source.record) : [];
  const labels = {oi:"跨所 OI",funding:"OKX 资金费率",liquidation:"已发生清算",etf:"ETF 净流量"};
  const format = (kind,fact)=>kind === "funding" ? `${number(fact.values.close,8)}%` : kind === "liquidation" ? `多 ${compact(fact.values.aggregated_long_liquidation_usd)} / 空 ${compact(fact.values.aggregated_short_liquidation_usd)} USD` : `${compact(fact.values.close ?? fact.values.net_flow_usd)} ${fact.unit || "USD"}`;
  const leverage = sources.filter((source)=>labels[source.metric]).map((source)=>row(labels[source.metric],`<b>${e(format(source.metric,source.record.fact))}</b><small>${e(utc(source.record.fact.event_time))} UTC${source.status === "ready" ? "" : " · 上次证据"}</small>`)).join("");
  const publicLabels = {validator_queue_eth:"ETH 队列（进 / 出）",assistance_buyback_gross:"最近一笔回购",assistance_fund_burned_stock:"基金存量"};
  const supply = records.filter((r)=>publicLabels[r.fact.metric]).map(({fact})=>row(publicLabels[fact.metric],fact.metric === "validator_queue_eth" ? `${e(compact(fact.values.entry))} / ${e(compact(fact.values.exit))} ETH` : `${e(compact(fact.values.gross_quantity ?? fact.values.stock))} HYPE`)).join("");
  const schedule = state.asset === "HYPE" && state.evidence?.asset === "HYPE" ? state.evidence.supply_schedule : null;
  const next = schedule?.nodes?.find(n=>n.scheduled_date >= new Date().toISOString().slice(0,10));
  const plan = next ? row("下一计划解锁",`${e(next.scheduled_date)}<br>${e(compact(next.quantity))} HYPE`) : "";
  const r = researchReading(state);
  const onchain=state.onchain?.asset===state.asset ? state.onchain : null;
  const chainValues=onchain?.records?.length ? `<div class="research-audit-document" data-onchain-details><b>交易所链上转移报告</b><p>日度链上转移 · 原生单位 · 供应商当前地址标签。</p>${onchain.omitted_reports?.length ? `<p data-onchain-gaps>未齐报告：${onchain.omitted_reports.map((g)=>`${e(g.report_time.slice(0,10))} ${g.missing_metrics.map((m)=>m === "inflow" ? "转入" : "转出").join("、")}尚未发布`).join("；")}。这些日期不参与差值。</p>` : ""}<dl>${onchain.records.map(({fact})=>row(`报告日 ${fact.metadata.provider_report_time.slice(0,10)}`,`转入 ${e(number(fact.values.inflow,8))} / 转出 ${e(number(fact.values.outflow,8))} ${e(fact.unit)}<small>转入 ${({flash:"初值",reviewed:"已复核",revised:"已修订"})[fact.metadata.review.inflow.status]} · 转出 ${({flash:"初值",reviewed:"已复核",revised:"已修订"})[fact.metadata.review.outflow.status]} · 首次可知 ${e(utc(fact.available_at))} UTC</small>`)).join("")}</dl>${onchain.publication_attempt_id ? `` : ""}<p data-onchain-verification role="status">${e(state.onchainVerification || "")}</p></div>` : "";
  const latestIds=new Set(sources.map((s)=>s.record.fact_id));
  const windowValues=r.windowRecords.filter((record)=>!latestIds.has(record.fact_id)).map(({fact})=>{
    const slot=({aggregate_oi_usd_4h:"oi",okx_funding_rate_4h:"funding",selected_venues_liquidation_usd_4h:"liquidation"})[fact.metric];
    return slot ? row(`${labels[slot]}对照`,`<b>${e(format(slot,fact))}</b><small>${e(utc(fact.event_time))} UTC · 同窗核验值</small>`) : "";
  }).join("");
  const flow=r.windowRecords.find((record)=>record.fact.metric==="okx_spot_swap_flow_4h")?.fact;
  const flowValues=flow ? `<div class="research-audit-document" data-flow-values><b>OKX 现货与永续 · 同一 4H</b><p>${e(utc(flow.metadata.bar_open_ms))} 至 ${e(utc(flow.metadata.bar_close_ms))} UTC；主动买卖额为 USD，OI 为 ${e(state.asset)} 数量。</p><dl>${Object.entries(flow.values).map(([key,value])=>row(({spot_buy_usd:"现货主动买入额",spot_sell_usd:"现货主动卖出额",swap_buy_usd:"永续主动买入额",swap_sell_usd:"永续主动卖出额",oi_before_coin:"起点 OI",oi_after_coin:"终点 OI"})[key] || "观测值",`${e(number(value,8))} ${key.endsWith("coin") ? e(state.asset) : "USD"}`)).join("")}</dl><p>CVD：本窗主动买额减主动卖额。</p></div>` : "";
  const macro=state.macroContext?.scope === "GLOBAL" ? state.macroContext : null;
  const macroValues=macro?.sources?.some((s)=>s.publication_attempt_id) ? `<div class="research-audit-document" data-macro-context-details><b>政策公布与网站预期原值</b><p>CPI/PPI公布与预期对照见判断依据。</p>${macro.sources.map((source)=>{
    const facts=source.facts.map(({fact})=>`<p>已核验 ${e(String(fact.event_time).slice(0,10))} 政策文档：目标区间 ${e(number(fact.values.lower,6))}% 至 ${e(number(fact.values.upper,6))}%；首次可知 ${e(utc(fact.available_at))} UTC。修订版本待核验。</p>`).join("");
    const quotes=source.forecasts.map(({forecast:f,recorded_at})=>row(f.title,`${f.value===null ? "网站未报预期" : `${e(f.value)}${f.unit==="persons" ? " 人" : "%"}`}<small>网站所报排期 ${e(utc(f.scheduled_at))} UTC · 首次可知 ${e(utc(f.available_at))} UTC；${Math.max(Date.parse(recorded_at),Date.parse(f.available_at))<Date.parse(f.scheduled_at) ? "排期前观测，实际发布时刻仍待核验" : "排期后首次观测，不倒填为事前预期"}。同时所报前值 ${f.previous===null ? "未提供" : e(f.previous)}${f.previous!==null ? f.unit==="persons" ? " 人" : "%" : ""}，可能已修订。</small>`)).join("");
    const empty=source.source==="ff_forecasts" && !source.forecasts.length && source.publication_attempt_id ? `<p>本次周导出有 ${e(source.reported_feed_rows)} 条事件，未含目标预期。</p>` : "";
    const button=source.publication_attempt_id ? `` : "";
    return `${facts}${quotes ? `<dl>${quotes}</dl>` : ""}${empty}${button}`;
  }).join("")}<p data-macro-verification role="status">${e(state.macroVerification || "")}</p></div>` : "";
  const staking=state.asset==="ETH" && state.ethStaking?.asset==="ETH" ? state.ethStaking : null;
  const stakingValues=staking?.records?.length===2 ? `<div class="research-audit-document" data-eth-staking-values><b>ETH 协议提款阶段</b><p>节点报告的最终确认状态；这是等待余额；${r.ethWithdrawalTakeaway ? "实际提款另列于独立窗口，交易所去向仍未观察" : "尚未取得可核验的实际提款窗口或交易所去向"}。</p>${staking.records.map(({fact:f,recorded_at})=>`<p>${e(utc(f.event_time))} UTC 状态；首次可知 ${e(utc(f.available_at))} UTC，发布 ${e(utc(recorded_at))} UTC。</p><dl>${Object.entries(f.values).map(([key,value])=>row(({requested:"部分提款申请额",epoch_reached_requested:"已达协议排期的申请额",execution_nonzero_address:"具备执行层非零收款地址凭证的可提款余额",execution_zero_address:"执行层零地址凭证余额（不计可售）",awaiting_execution_credentials:"仍待执行层收款凭证的余额"})[key] || key,`${e(withdrawalETH(value))} ETH`)).join("")}</dl>`).join("")}<p role="status" data-eth-staking-verification>${e(state.ethStakingVerification || "")}</p></div>` : "";
  const withdrawals=state.asset==="ETH" && state.ethWithdrawals?.asset==="ETH" ? state.ethWithdrawals : null;
  const withdrawalRecord=withdrawals?.records?.[0],withdrawal=withdrawalRecord?.fact;
  const withdrawalValues=withdrawal && r.ethWithdrawalTakeaway ? `<div class="research-audit-document" data-eth-withdrawals-values><b>ETH 已执行提款 · 完整 4H</b><p>${e(utc(withdrawal.metadata.window_start))} 至 ${e(utc(withdrawal.metadata.window_end))} UTC · ${e(String(withdrawal.metadata.block_count))} 个区块 · ${e(String(withdrawal.metadata.withdrawal_count))} 条记录</p><dl>${row("执行提款合计",e(withdrawalETH(withdrawal.values.total))+" ETH")}${row("非零地址记录",e(withdrawalETH(withdrawal.values.nonzero_address))+" ETH")}${row("零地址记录",e(withdrawalETH(withdrawal.values.zero_address))+" ETH")}</dl><p>首次可知 ${e(utc(withdrawal.available_at))} UTC；发布 ${e(utc(withdrawals.published_at))} UTC。奖励与本金未拆分；交易所去向未知。</p><p role="status" data-eth-withdrawals-verification>${e(state.ethWithdrawalsVerification || "")}</p></div>` : "";
  const macroOverview=macroOverviewText(state,r);
  const interpretation = `<p class="research-funding-takeaway" ${flow ? "data-flow-reading" : ""} ${r.onchainTakeaway ? "data-onchain-reading" : ""} ${r.ethStakingTakeaway ? "data-eth-staking-reading" : ""} ${r.ethWithdrawalTakeaway ? "data-eth-withdrawals-reading" : ""}>${e(r.fundingTakeaway)}${r.fundingTakeawayTime ? `<small>${e(utc(r.fundingTakeawayTime))} UTC</small>` : ""}</p>${r.liquidityTakeaway ? `<p class="research-funding-takeaway" data-liquidity-reading>${e(r.liquidityTakeaway)}</p>` : ""}<p class="research-event-takeaway" data-macro-reading ${r.macroContextTakeaway ? "data-macro-context-reading" : ""} ${!macroOverview||macroOverview==="—"?"hidden":""}>${e(macroOverview||"—")}</p>`;
  const calendarValues=state.calendar?.status === "schedule_only" ? `<div class="research-audit-document" data-macro-calendar-details><b>已列官方排期</b><p>核验截止 ${e(utc(state.calendar.as_of))} UTC。</p>${state.calendar.events.map((event)=>`<p>${e(({us_cpi:"美国 CPI",us_ppi:"美国 PPI",us_nfp:"美国非农",fomc:"FOMC 会议结束日"})[event.event_key] || event.title)} · ${event.time_precision === "minute" ? e(utc(event.scheduled_at))+" UTC" : e(event.local_date)+" 纽约日期"}</p>`).join("")}${state.calendar.coverage.map((source)=>`<p><a href="${e(source.source_url)}" target="_blank" rel="noopener noreferrer">${e(source.event_key)} 官方排期</a> · ${e(source.first_local_date)}—${e(source.last_local_date)} · ${source.scheduled_count} 个节点 · 核验 ${e(utc(source.available_at))} UTC</p>`).join("")}</div>` : "";
  const liquidityValues=r.reasons.filter((reason)=>reason.id.startsWith("liquidity_")).map((reason)=>`<div class="research-audit-document"><b>${e(reason.label)}</b><p>${e(reason.text)}</p><small>${e(utc(reason.time))} UTC</small></div>`).join("");
  const liquidityVerify=state.liquidity?.sources.filter((source)=>source.record && source.attempt_id).map((source)=>``).join("") || "";
  const values = leverage || supply || plan || windowValues || flowValues || liquidityValues || calendarValues || chainValues || macroValues || stakingValues || withdrawalValues ? disclosure("fundingDetails", "资金与供需原值", state.fundingDetails, `<dl>${leverage}${windowValues}${supply}${plan}</dl>${flowValues}${liquidityValues}${chainValues}${macroValues}${stakingValues}${withdrawalValues}${calendarValues}<div class="research-plan-actions"></div><p data-liquidity-verification role="status">${e(state.liquidityVerification || "")}</p>`) : `<p>${state.coinglassError || state.evidenceError ? "来源暂不可读" : "暂无可展示的资金与供需观测"}。</p>`;
  if(detailsOnly) return values;
  return `<section class="research-evidence-section research-evidence-card">
    <header><h2 id="research-evidence-title">资金、盘口与事件的影响</h2>${renderDisclosureToggle({id:"research-evidence-toggle",controls:"research-evidencePanel-body",expanded:Boolean(state.evidencePanel),expandLabel:"展开",collapseLabel:"收起",variant:"inline",data:{researchDisclosure:"evidencePanel"}})}<span>${state.asset} 相关证据 · ${state.coinglassError || state.evidenceError ? "部分来源暂不可读" : "全市场背景"}</span></header>
    ${next ? `<p class="research-event-window" data-next-supply>下一计划解锁 ${e(next.scheduled_date)} · 仅计划</p>` : ""}
    <div id="research-evidencePanel-body" role="region" aria-labelledby="research-evidence-title" ${state.evidencePanel ? "" : "hidden"}>${interpretation}<button type="button" data-research-jump="coverage">查看相关数据</button>${schedule ? `<p>计划解锁 · ${schedule.nodes.length} 个节点。</p>` : ""}</div>
  </section>`;
}

export function jobsHTML(state) {
  const active = [...state.jobs.values()];
  if (!active.length) {
    const busy = workbenchReading(state) || chartReading(state, priceView(state));
    const text = coldResearchRead(state) ? "正在读取已发布证据" : state.workbenchReading ? "正在核对研究更新，保留已有证据" : chartReading(state, priceView(state)) ? "正在读取所选版本图表" : state.notice || "";
    return readingStatusHTML(text, busy);
  }
  const phases = [...new Set(active.map((job) => PHASES[job.phase] || "正在更新证据"))];
  return readingStatusHTML(`${active.length} 项更新 · ${phases.join(" / ")}`, true);
}
