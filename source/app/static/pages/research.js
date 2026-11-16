import { readCompression, applyCompressionRead, pruneCompression, resetCompression } from "./research/compression_reads.js";
import { createCompressionRecorder } from "./research/compression_actions.js";
import { createResearchJobTracker } from "./research/refresh_jobs.js";
import { readParticipation, applyParticipationRead, pruneParticipation, resetParticipation } from "./research/participation_reads.js";
import { participationPanel } from "./research/participation_presentation.js";
import { drawParticipationChart } from "./research/participation_chart.js";
import { readDivergenceEvolution } from "./research/evolution_reads.js";
import { matchesEvolutionCurrent } from "./research/evolution_context.js";
import { validDivergenceTrace, matchesDivergencePrices } from "./research/divergence_reads.js";
import { selectedDivergence } from "./research/divergence_context.js";
import { drawDivergenceChart } from "./research/divergence_chart.js";
import { researchScopeFromSearch } from "../ui/researchDivergence.js";
import { readClassicModels } from "./research/model_reads.js";
import { readFomcHistory, applyFomcRead, pruneFomc, resetFomc } from "./research/fomc_reads.js";
import { readMacroReleases } from "./research/macro_reads.js";
import { requestJson } from "../core/api.js";
import { setRoot, updatePageContext, revealContentOnce } from "../core/dom.js";
import { setDisclosureState } from "../ui/disclosure.js";
import { createFibonacci } from "./research/fibonacci.js";
import { readChartDisplay, saveChartDisplay } from "./research/chart_scale.js";
import { drawResearchChart } from "./research/chart.js";
import { chartReading, coldResearchRead, workbenchReading } from "./research/loading.js";
import { priceView } from "./research/model.js";
import { compareDecimal } from "./research/reasoning.js";
import { classicFrames } from "./research/classic.js";
import { scopedObservations } from "./research/observations.js";
import { contextHTML, coverageHTML, evidenceHTML, hypothesesHTML, jobsHTML, matrixHTML, priceHTML, shellHTML } from "./research/view.js";

export function renderPage({ commands } = {}) {
  const root = document.getElementById("page-root");
  const state = { ...readChartDisplay(), ethWithdrawals:null,ethWithdrawalsError:false,ethWithdrawalsVerification:"",ethWithdrawalsVerifying:false,asset: "BTC", timeframe: "4h", product: "SPOT", data: null,
    divergenceEvolution:null,divergenceEvolutionError:false,divergences:{current:null},divergenceErrors:{current:false},divergenceTrace:null,divergenceMode:"macd",divergencePane:true,chart: null, chartError: "", observations:null, observationsError:false, classicModels:null, classicModelsErrors:{fourHour:false,daily:false}, fibBusy: false, fibError: "", fibSelection: null, chartLimit:120, cursor:null, changes: null, changesError: false, changesDetails: false, priceReadError: false, coinglass: null, coinglassError: false, evidence: null, evidenceError: false, vegas: false, provenance: false, coverage: false,
    liquidity:null,liquidityError:false,liquidityVerification:"",liquidityVerifying:false,liquidityRefreshing:false,
    calendar:null,calendarError:false,
    ethStaking:null,ethStakingError:false,ethStakingVerifying:false,ethStakingVerification:"",
    onchain:null,onchainError:false,onchainRefreshing:false,onchainVerification:"",onchainVerifying:false,
    macroContext:null,macroContextError:false,macroRefreshing:false,macroVerification:"",macroVerifying:false,
    macroReleases:null,macroReleasesError:false,fomcContext:null,fomcContextError:false,fomcReading:false,fomcDetails:false,evidencePanel:false,
    jobs: new Map(), notice: "", active: false };
  const jobTracker = createResearchJobTracker(state);
  Object.assign(state, researchScopeFromSearch(location.search));
  resetCompression(state);state.compressionRecording=false;state.compressionReceipt=null;state.compressionRecordMessage="";
  resetParticipation(state);state.participationActive=false;state.participationMode='obv';state.participationRole=null;
  let lifetime = null, detailRequest = null, dataRequest = null, pollRequest = null;
  let pollTimer = null, periodicTimer = null, frame = null, observer = null;
  let detailGeneration = 0, dataGeneration = 0, pollGeneration = 0;
  let drawnSnapshot = null, matrixSignature = "", priceSignature = "", evidenceSignature = "";
  let strategies=null,liquidityVerifyRequest=null;
  let onchainVerifyRequest=null;
  let macroVerifyRequest=null,ethStakingVerifyRequest=null,ethWithdrawalsVerifyRequest=null;
  let flowBarrierAttempt=null,flowReadAhead=false;
  let audit = null, readings = null, fibonacci = null, fibRequest = null;
  let fibGeneration = 0;
  if (location.hash === "#plans") history.replaceState(history.state,"",location.pathname+location.search);
  let pendingSection = location.hash === "#coverage" ? "coverage" : null;
  const api = (path, options = {}) => requestJson(path, { force: true, ttl: 0, timeoutMs: 15000, ...options });
  const regionMarkup = new WeakMap();
  function syncScopeUrl() {
    const url = new URL(location.href);
    for (const key of ["asset", "product", "timeframe"]) url.searchParams.set(key, state[key]);
    history.replaceState(history.state, "", url.pathname + url.search + url.hash);
  }
  const compressionRecorder=createCompressionRecorder({getState:()=>state,api,refreshWorkbench:loadWorkbench,reloadDetails:loadDetail,render});
  const region = (selector, html) => {
    const element = root.querySelector(selector); if (!element) return;
    // Browser serialization normalizes boolean attributes (hidden -> hidden="").
    // Compare the renderer's last markup so unchanged polls keep DOM/focus intact.
    if (regionMarkup.get(element) === html) return;
    const template = document.createElement("template"); template.innerHTML = html;
    if (element.innerHTML === template.innerHTML) { regionMarkup.set(element, html); return; }
    const focused = document.activeElement?.closest("button");
    const focusedNode = document.activeElement;
    const focusId = element.contains(focusedNode) ? focusedNode?.id : null;
    const focusData = focused ? { ...focused.dataset } : {};
    // A late evidence response may update surrounding text after the price is
    // already drawn. Reuse that exact snapshot's canvas to avoid a blank frame
    // and keep its identity/focus until the next scheduled redraw.
    const drawnCanvas = selector === "#research-price-detail" ? element.querySelector("#research-candle-chart") : null;
    const keepCanvas = drawnCanvas?.dataset.snapshotId && drawnCanvas.dataset.snapshotId === state.chart?.snapshot_id;
    element.replaceChildren(template.content);
    regionMarkup.set(element, html);
    if (keepCanvas) element.querySelector("#research-candle-chart")?.replaceWith(drawnCanvas);
    const focusSelector = focusData.chartScale ? `[data-chart-scale="${focusData.chartScale}"]` : focusData.chartRange ? `[data-chart-range="${focusData.chartRange}"]` : focusData.researchAsset ? `[data-research-asset="${focusData.researchAsset}"]` : focusData.timeframe ? `[data-timeframe="${focusData.timeframe}"]` : focusData.researchDisclosure ? `[data-research-disclosure="${focusData.researchDisclosure}"]` : focusData.researchJump ? `[data-research-jump="${focusData.researchJump}"]` : null;
    if (focusId && document.activeElement?.id !== focusId) document.getElementById(focusId)?.focus({ preventScroll: true });
    if (focused && !focused.isConnected && focusSelector) root.querySelector(focusSelector)?.focus({ preventScroll: true });
  };
  function draw() {
    if (frame !== null) cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => {
      frame = null; if (!state.active) return;
      const frames=classicFrames(state,compareDecimal,scopedObservations(state,compareDecimal),{displayOnly:true});
      const classic=[frames.four,frames.daily].find((f)=>f?.snapshot_id===state.chart?.snapshot_id) || null;
      const participation=participationPanel(state),participationActive=participation.active&&state.divergencePane!==false;
      drawResearchChart(root.querySelector("#research-candle-chart"), state.chart,
        { divergence:participationActive?null:selectedDivergence(state),participation:participationActive?participation:null,classic,classicStale:state.priceReadError || state.observationsError || Date.parse(state.observations?.as_of)!==Date.parse(state.data?.generated_at) || priceView(state)?.status!=="ready",vegas: true, scale:state.chartScale, range:state.chartRange, cursor:state.cursor, levels: priceView(state)?.snapshot?.analysis?.key_levels || [] });
      drawDivergenceChart(root.querySelector("#research-divergence-chart"),state.divergenceTrace,state.chart,selectedDivergence(state),state.divergenceMode);
      drawParticipationChart(root.querySelector("#research-participation-chart"),state);
    });
  }
  function render({drawChart=true}={}) {
    if (!state.active) return;
    pruneParticipation(state);pruneFomc(state);
    const workbench = root.querySelector(".research-workbench");
    workbench.dataset.researchState = coldResearchRead(state) ? "reading" : "settled";
    workbench.dataset.researchActivity = workbenchReading(state) || chartReading(state, priceView(state)) ? "busy" : "idle";
    const matrixKey = JSON.stringify([state.asset, coldResearchRead(state), state.data?.prices?.map((item) => [item.series.key, item.snapshot?.snapshot_id, item.status])]);
    if (matrixKey !== matrixSignature) { region("#research-matrix", matrixHTML(state)); matrixSignature = matrixKey; }
    const view = priceView(state);
    const priceKey = JSON.stringify([state.changes,state.changesError,chartReading(state, view),state.participation,state.participationError,state.participationTrace,state.participationTraceError,state.participationMode,state.participationActive,state.participationRole,state.divergences,state.divergenceErrors,state.divergenceTrace?.frame?.snapshot_id,state.divergenceMode,state.divergencePane,state.asset, state.timeframe, state.product, view?.snapshot?.snapshot_id, view?.status, state.chart?.snapshot_id, state.chartError, state.chartLimit, state.chartScale, state.chartRange]);
    if (priceKey !== priceSignature) {
      region("#research-price-detail", priceHTML(state));
      priceSignature = priceKey;
      observer?.disconnect(); observer = new ResizeObserver(draw);
      const stage = root.querySelector(".research-chart-stage"); if (stage) observer.observe(stage);
    }
    const stage = root.querySelector(".research-chart-stage"); if (observer && stage) observer.observe(stage);
    const evidenceKey = JSON.stringify([state.ethWithdrawals,state.ethWithdrawalsError,state.ethWithdrawalsVerifying,state.ethWithdrawalsVerification,state.asset, state.coinglass, state.coinglassError, state.evidence, state.evidenceError, state.observations, state.observationsError,state.classicModels,state.classicModelsErrors, state.liquidity,state.liquidityError,state.liquidityVerification,state.liquidityVerifying,state.calendar,state.calendarError,state.onchain,state.onchainError,state.onchainVerification,state.onchainVerifying,state.ethStaking,state.ethStakingError,state.ethStakingVerifying,state.ethStakingVerification,state.macroContext,state.macroContextError,state.macroReleases,state.macroReleasesError,state.fomcContext,state.fomcContextError,state.fomcReading,state.macroVerification,state.macroVerifying,state.data?.generated_at, state.data?.prices?.map((item) => [item.snapshot?.snapshot_id, item.status])]);
    if (evidenceKey !== evidenceSignature) { region("#research-evidence", evidenceHTML(state)); evidenceSignature = evidenceKey; }
    region("#research-job-status", jobsHTML(state));
    region("#research-context", contextHTML(state));
    region("#research-hypotheses", hypothesesHTML(state));
    region("#research-coverage", coverageHTML(state));
    root.querySelectorAll("[data-product]").forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.product === state.product)));
    updatePageContext({ instrument: `${state.asset} · ${state.product}`, timeframe: state.timeframe === "4h" ? "4H" : "日线", status: view?.snapshot ? "已发布证据" : "等待证据" });
    if(drawChart)draw();
    if (state.chart?.points?.length) {
      revealContentOnce(root.querySelector("#research-price-detail"), { signal: lifetime?.signal,
        selector: ":scope > .research-chart-head, :scope > .research-chart-stage" });
    }
    strategies?.update();
    audit?.update();
    readings?.update();
    fibonacci?.update();
  }
  function registerJob(job, context = null) {
    jobTracker.register(job, context);
  }
  function ensurePolling() {
    if (!state.active || !state.jobs.size || pollRequest) return;
    const generation = ++pollGeneration;
    pollRequest = new AbortController();
    const signal = pollRequest.signal;
    const step = async () => {
      if (signal.aborted || !state.active || generation !== pollGeneration) return;
      const ids = [...state.jobs.keys()];
      const results = await Promise.allSettled(ids.map((id) => api(`/refresh-jobs/${encodeURIComponent(id)}`, { signal })));
      if (signal.aborted || !state.active || generation !== pollGeneration) return;
      let published = false;
      results.forEach((result, index) => {
        if (result.status !== "fulfilled") return;
        const status = jobTracker.settle(ids[index], result.value);
        if (status === "success") published = true;
        else if (status) state.notice = "部分来源更新未成功；保留原观察窗口内已发布的证据。";
      });
      // A failed task changes availability, not the evidence's known-time
      // cutoff. Keep an in-flight detail read and its exact bound inputs alive.
      if (published) {
        const loaded = await loadWorkbench();
        if (signal.aborted || !state.active || generation !== pollGeneration) return;
        if (loaded) await loadDetail();
      }
      if (signal.aborted || generation !== pollGeneration) return;
      render();
      if (state.jobs.size) pollTimer = setTimeout(step, 900);
      else { pollRequest = null; pollTimer = null; }
    };
    void step();
  }
  async function loadWorkbench() {
    const generation = ++dataGeneration, product = state.product;
    dataRequest?.abort(); dataRequest = new AbortController();
    state.workbenchReading = true; render();
    try {
      const data = await api("/research/workbench", { params: { product }, signal: dataRequest.signal });
      if (!state.active || generation !== dataGeneration || product !== state.product) return;
      if (data.product !== product) throw new Error("research product mismatch");
      state.data = data;pruneCompression(state);
      if(state.divergences.current&&!matchesDivergencePrices(state.divergences.current,{asset:state.asset,product:state.product,prices:data.prices})){
        state.divergenceEvolution=null;state.divergenceEvolutionError=false;state.divergences={current:null};state.divergenceErrors={current:false};
      }
      state.priceReadError = false;
      state.notice = "";
      data.prices?.forEach((item) => registerJob(item.refresh));
    render(); ensurePolling();return true;
    } catch (error) {
      if (error?.name === "AbortError" || !state.active || generation !== dataGeneration) return;
      if (state.data) state.data = { ...state.data, prices: state.data.prices.map((item) => item.snapshot ? { ...item, status: "stale" } : item) };
      state.priceReadError = true; state.notice = state.data ? "读取更新失败，保留上次完整证据。" : "研究证据暂不可读，系统将自动重读。"; render();return false;
    } finally {
      if (state.active && generation === dataGeneration) { state.workbenchReading = false; render(); }
    }
  }
  async function readLiquidity(asset,product,cutoff,signal,generation) {
    // Track a current targeted job, then read at the workbench's fixed cutoff.
    // A newly collected fact enters only after the next workbench read barrier.
    const current=await api(`/research/liquidity/${asset}`,{signal,params:{product}});
    if (!state.active || signal.aborted || generation!==detailGeneration || asset!==state.asset || product!==state.product) return null;
    state.liquidityRefreshing=Boolean(current.refresh_job_id);
    if (current.refresh_job_id) registerJob({job_id:current.refresh_job_id,status:"queued"}, {source:"liquidity",asset,product});
    return cutoff ? api(`/research/liquidity/${asset}`,{signal,params:{product,as_of:cutoff}}) : current;
  }
  async function readOnchain(asset,cutoff,signal,generation) {
    const current=await api(`/research/onchain/${asset}`,{signal});
    if (!state.active || signal.aborted || generation!==detailGeneration || asset!==state.asset) return null;
    state.onchainRefreshing=Boolean(current.refresh_job_id);
    if (current.refresh_job_id) registerJob({job_id:current.refresh_job_id,status:"queued"}, {source:"onchain",asset});
    return cutoff ? api(`/research/onchain/${asset}`,{signal,params:{as_of:cutoff}}) : current;
  }
  function cancelEthStakingVerification() {
    const changed=state.ethStakingVerifying;
    if(changed) state.ethStakingVerification="";
    ethStakingVerifyRequest?.abort();ethStakingVerifyRequest=null;state.ethStakingVerifying=false;
    return changed;
  }
  async function readEthStaking(asset,cutoff,signal,generation) {
    // Non-ETH assets are always not applicable and cannot enqueue a refresh.
    // Keep the cutoff-bound API projection for exact archive/replay inputs.
    if(asset!=="ETH" && cutoff) return api(`/research/eth-staking/${asset}`,{signal,params:{as_of:cutoff}});
    const current=await api(`/research/eth-staking/${asset}`,{signal});
    if(!state.active || signal.aborted || generation!==detailGeneration || asset!==state.asset) return null;
    if(current.refresh_job_id) registerJob({job_id:current.refresh_job_id,status:"queued"});
    return cutoff ? api(`/research/eth-staking/${asset}`,{signal,params:{as_of:cutoff}}) : current;
  }
  function cancelEthWithdrawalsVerification() {
    const changed=state.ethWithdrawalsVerifying;
    if(changed) state.ethWithdrawalsVerification="";
    ethWithdrawalsVerifyRequest?.abort();ethWithdrawalsVerifyRequest=null;state.ethWithdrawalsVerifying=false;
    return changed;
  }
  async function readEthWithdrawals(asset,cutoff,signal,generation) {
    // As above, the non-ETH endpoint has no current job to track.
    if(asset!=="ETH" && cutoff) return api(`/research/eth-withdrawals/${asset}`,{signal,params:{as_of:cutoff}});
    const current=await api(`/research/eth-withdrawals/${asset}`,{signal});
    if(!state.active || signal.aborted || generation!==detailGeneration || asset!==state.asset) return null;
    if(current.refresh_job_id) registerJob({job_id:current.refresh_job_id,status:"queued"});
    if(asset==="ETH" && current.publication_attempt_id && Date.parse(current.published_at)>Date.parse(cutoff) && flowBarrierAttempt!==current.publication_attempt_id) {flowBarrierAttempt=current.publication_attempt_id;flowReadAhead=true;}
    return cutoff ? api(`/research/eth-withdrawals/${asset}`,{signal,params:{as_of:cutoff}}) : current;
  }
  function cancelMacroVerification() {
    const changed=state.macroVerifying;
    if(state.macroVerifying) state.macroVerification="";
    macroVerifyRequest?.abort();macroVerifyRequest=null;state.macroVerifying=false;
    return changed;
  }
  async function readMacro(cutoff,signal,generation) {
    const current=await api("/research/macro-context",{signal});
    if (!state.active || signal.aborted || generation!==detailGeneration) return null;
    state.macroRefreshing=Boolean(current.sources?.some((s)=>s.refresh_job_id));
    current.sources?.forEach((s)=>{if(s.refresh_job_id)registerJob({job_id:s.refresh_job_id,status:"queued"}, {source:"macro"});});
    return cutoff ? api("/research/macro-context",{signal,params:{as_of:cutoff}}) : current;
  }
  async function readBoundSource(path,asset,cutoff,signal,generation) {
    const latest=await api(path,{signal});
    if (!state.active || signal.aborted || generation !== detailGeneration || asset !== state.asset) return null;
    if(latest.refresh_job_id) registerJob({job_id:latest.refresh_job_id,status:"queued"});
    const records=[...(latest.records || []),...(latest.sources || []).map((s)=>s.record).filter(Boolean)];
    if (cutoff && records.some((r)=>Math.max(Date.parse(r.recorded_at),Date.parse(r.fact?.available_at))>Date.parse(cutoff))) {
      const barrier=path+":"+records.map((r)=>r.fact_id).sort().join(",");
      if(flowBarrierAttempt !== barrier) {flowBarrierAttempt=barrier;flowReadAhead=true;}
    }
    return cutoff ? api(path,{signal,params:{as_of:cutoff}}) : latest;
  }
  async function loadDetail() {
    if(cancelEthStakingVerification()) render();
    if(cancelEthWithdrawalsVerification()) render();
    flowReadAhead=false;
    if(cancelMacroVerification()) render();
    onchainVerifyRequest?.abort();onchainVerifyRequest=null;state.onchainVerifying=false;
    liquidityVerifyRequest?.abort();liquidityVerifyRequest=null;
    if (state.liquidityVerifying) {state.liquidityVerifying=false;state.liquidityVerification="";}
    detailRequest?.abort(); detailRequest = new AbortController();
    const generation = ++detailGeneration, signal = detailRequest.signal;
    const asset = state.asset, view = priceView(state), snapshot = view?.snapshot;
    const product = state.product, four = priceView(state,asset,"4h")?.snapshot, cutoff = state.data?.generated_at;
    const boundPrices = state.data?.prices;
    const daily = priceView(state,asset,"1d")?.snapshot;
    const changesId = view?.change_attempt_id;
    const changed = drawnSnapshot !== snapshot?.snapshot_id;
    if (changed) { state.divergenceTrace=null; state.chart = null; state.chartError = ""; state.fibSelection = null; state.fibError = ""; fibRequest?.abort(); ++fibGeneration; state.fibBusy = false; drawnSnapshot = snapshot?.snapshot_id || null; render(); }
    const fibSeq = fibGeneration;
    const current = () => state.active && !signal.aborted && generation === detailGeneration && asset === state.asset && product === state.product;
    // Start the visible chart before optional evidence requests occupy browser
    // connections. Publish its own settled result without waiting for other APIs.
    const publishChart = (result) => {
      if (!current() || fibSeq !== fibGeneration) return;
      if (result.status === "fulfilled" && result.value?.snapshot_id === snapshot?.snapshot_id) {
        state.chart = result.value; state.chartError = "";
      } else if (snapshot && !state.chart) state.chartError = "该版本图表暂不可读，系统将自动重读；上方分析仍保留原始时点。";
      render();
    };
    const chartRead = (snapshot && !state.chart ? api(`/research/snapshots/${encodeURIComponent(snapshot.snapshot_id)}/chart`, { signal, params:{limit:state.chartLimit}, force:false, ttl:3600 }) : Promise.resolve(state.chart))
      .then((value) => { publishChart({status:"fulfilled",value}); return value; }, (reason) => { publishChart({status:"rejected",reason}); throw reason; });
    const publishObservations = (result) => {
      if (!current()) return;
      if (!four || !cutoff) { state.observations=null;state.observationsError=false;state.classicModels=null;state.classicModelsErrors={fourHour:false,daily:false}; }
      else if (result.status === "fulfilled" && result.value?.snapshot_id === four.snapshot_id
        && result.value.input_hash === four.analysis.input_hash
        && ["asset","product","timeframe"].every((key)=>result.value.series?.[key] === four.analysis.series[key])
        && Date.parse(result.value.as_of) === Date.parse(cutoff)) {
        state.observations=result.value;state.observationsError=false;
      } else state.observationsError=true;
      render();
    };
    const observedRead = (four && cutoff ? api(`/research/observations/${asset}`,{signal,params:{product,snapshot_id:four.snapshot_id,as_of:cutoff,
        include_context:true,include_historical:true,include_momentum:true,include_classic:true,include_indicator_context:true,include_horizons:true,...(daily ? {day_snapshot_id:daily.snapshot_id} : {})},force:false,ttl:3600}) : Promise.resolve(null)
    ).then((value) => { publishObservations({status:"fulfilled",value}); return value; }, (reason) => { publishObservations({status:"rejected",reason}); throw reason; });
    const modelRead = observedRead.catch(()=>null).then((observations)=>readClassicModels({api,asset,product,cutoff,prices:boundPrices,observations,signal,current}));
    const macroRead = observedRead.catch(()=>null).then((observations)=>readMacroReleases({api,asset,product,cutoff,prices:boundPrices,observations,signal,current}));
    state.fomcReading=Boolean(cutoff);render({drawChart:false});
    // Optional policy evidence publishes independently; never delay the chart
    // or the existing detail settlement barrier for this extra source.
    void observedRead.catch(()=>null).then((observations)=>readFomcHistory({api,asset,product,cutoff,prices:boundPrices,observations,signal,current}))
      .then((result)=>{if(!current())return;applyFomcRead(state,result);state.fomcReading=false;render({drawChart:false});})
      .catch(()=>{if(!current())return;applyFomcRead(state,{error:true});state.fomcReading=false;render({drawChart:false});});
    const divergenceRead=readDivergenceEvolution({api,asset,product,cutoff,prices:boundPrices,signal,current});
    pruneCompression(state);
    const compressionRead=readCompression({api,asset,product,cutoff,prices:boundPrices,signal,current});
    const participationRead=readParticipation({api,asset,product,cutoff,prices:boundPrices,signal,current});
    const traceRead=snapshot&&cutoff?api(`/research/divergence-series/${asset}`,{signal,params:{product,timeframe:state.timeframe,as_of:cutoff,snapshot_id:snapshot.snapshot_id,limit:480},force:false,ttl:3600}).catch(()=>null):Promise.resolve(null);
    const tasks = [
      readBoundSource(`/research/coinglass/${asset}`,asset,cutoff,signal,generation),
      readBoundSource(`/research/evidence/${asset}`,asset,cutoff,signal,generation),
      chartRead,
      changesId ? api(`/research/price-changes/${encodeURIComponent(changesId)}`, { signal, force: false, ttl: 3600 }) : Promise.resolve(null),
      observedRead,
      readLiquidity(asset,product,cutoff,signal,generation),
      cutoff ? api("/research/calendar",{signal,params:{as_of:cutoff}}) : Promise.resolve(null),
      readOnchain(asset,cutoff,signal,generation),
      readMacro(cutoff,signal,generation),
      readEthStaking(asset,cutoff,signal,generation),
      readEthWithdrawals(asset,cutoff,signal,generation),
      modelRead,
      macroRead,
      divergenceRead,
      traceRead,
      compressionRead,
      participationRead,
    ];
    const results = await Promise.allSettled(tasks);
    if (!state.active || signal.aborted || generation !== detailGeneration || asset !== state.asset) return;
    if (results[0].status === "fulfilled" && results[0].value?.asset === asset) {
      const previous = state.coinglass?.asset === asset ? state.coinglass : null;
      state.coinglass = {...results[0].value,sources:results[0].value.sources.map((source)=>{
        const prior=previous?.sources?.find((item)=>item.metric === source.metric);
        return !source.record && prior?.record ? {...source,record:prior.record,status:"stale"} : source;
      })};
      state.coinglassError = false;
      if (state.coinglass.refresh_job_id) registerJob({ job_id: state.coinglass.refresh_job_id, status: "queued" });
    } else {
      state.coinglassError = true;
      if (state.coinglass) state.coinglass = { ...state.coinglass, sources: state.coinglass.sources.map((source) => ({ ...source, status: source.record ? "stale" : "source_unavailable" })) };
      state.notice = "资金来源状态读取失败，保留上次同资产证据。";
    }
    if (results[1].status === "fulfilled" && results[1].value?.asset === asset) {
      state.evidence = results[1].value;
      state.evidenceError = false;
      if (state.evidence.refresh_job_id) registerJob({ job_id: state.evidence.refresh_job_id, status: "queued" });
    } else { state.evidenceError = true; if (state.evidence) state.evidence = { ...state.evidence, status: "stale" }; }
    const comparison = results[3];
    if (!changesId) { state.changes = null; state.changesError = false; }
    else if (comparison.status === "fulfilled" && comparison.value?.attempt_id === changesId
      && comparison.value?.to_snapshot_id === snapshot?.snapshot_id
      && ["asset","product","timeframe"].every((key)=>comparison.value.series?.[key] === snapshot.analysis.series[key])) {
      state.changes = comparison.value; state.changesError = false;
    } else state.changesError = true;
    const liquidity=results[5];
    if (liquidity.status === "fulfilled" && liquidity.value?.asset === asset && liquidity.value.product === product
      && (!cutoff || Date.parse(liquidity.value.as_of) === Date.parse(cutoff))) {
      const next=liquidity.value, previous=state.liquidity;
      if (next.sources.some((source)=>source.record) || !previous?.sources?.some((source)=>source.record)) {
        if (JSON.stringify(previous?.sources?.map((source)=>source.attempt_id))!==JSON.stringify(next.sources.map((source)=>source.attempt_id))) state.liquidityVerification="";
        state.liquidity=next;state.liquidityError=false;
      } else state.liquidityError=true;
    } else state.liquidityError=true;
    const calendar=results[6];
    if (calendar.status === "fulfilled" && calendar.value?.scope === "GLOBAL"
      && Date.parse(calendar.value.as_of) === Date.parse(cutoff)) {
      state.calendar=calendar.value;state.calendarError=false;
    } else state.calendarError=true;
    const onchain=results[7];
    if (onchain.status === "fulfilled" && onchain.value?.asset === asset && onchain.value.source === "coinmetrics"
      && onchain.value.schema_version === "research-onchain-view-v1"
      && Array.isArray(onchain.value.records) && onchain.value.records.length <= 14
      && onchain.value.records.every((r)=>r?.fact?.asset===asset && r.fact.source==="coinmetrics" && typeof r.fact_id==="string"
        && typeof r.fact.metadata?.provider_report_time==="string" && r.fact.values
        && r.fact.metadata.review?.inflow && r.fact.metadata.review?.outflow)
      && Date.parse(onchain.value.as_of) === Date.parse(cutoff)) {
      if (onchain.value.records.length || !state.onchain?.records?.length || onchain.value.status === "not_applicable") {
        if (state.onchain?.publication_attempt_id!==onchain.value.publication_attempt_id) state.onchainVerification="";
        state.onchain=onchain.value;state.onchainError=false;
      } else state.onchainError=true;
    } else state.onchainError=true;
    const macro=results[8];
    if (macro.status === "fulfilled" && macro.value?.schema_version === "research-macro-context-v1"
      && macro.value.scope === "GLOBAL" && Date.parse(macro.value.as_of) === Date.parse(cutoff)
      && Array.isArray(macro.value.sources) && macro.value.sources.length===2
      && new Set(macro.value.sources.map((s)=>s?.source)).size===2
      && macro.value.sources.every((s)=>["fed_policy","ff_forecasts"].includes(s?.source)
        && Array.isArray(s.facts) && s.facts.length<=1 && Array.isArray(s.forecasts) && s.forecasts.length<=40
        && s.facts.every((r)=>r?.fact?.asset==="GLOBAL" && r.fact.values && typeof r.fact_id==="string")
        && s.forecasts.every((r)=>r?.forecast?.source==="forex_factory" && typeof r.forecast_id==="string"
          && typeof r.forecast.title==="string" && typeof r.forecast.scheduled_at==="string"))) {
      if (macro.value.sources.some((s)=>s.publication_attempt_id) || !state.macroContext?.sources?.some((s)=>s.publication_attempt_id)) {
        if (JSON.stringify(state.macroContext?.sources?.map((s)=>s.publication_attempt_id))!==JSON.stringify(macro.value.sources.map((s)=>s.publication_attempt_id))) state.macroVerification="";
        state.macroContext=macro.value;state.macroContextError=false;
      } else state.macroContextError=true;
    } else state.macroContextError=true;
    const staking=results[9];
    if(staking.status==="fulfilled" && staking.value?.asset===asset && staking.value.schema_version==="research-eth-staking-state-v1"
      && staking.value.source==="publicnode" && Date.parse(staking.value.as_of)===Date.parse(cutoff)
      && Array.isArray(staking.value.records) && staking.value.records.length<=2
      && staking.value.records.every((r)=>r?.fact?.asset===asset && r.fact.source==="publicnode" && r.fact.values && typeof r.fact_id==="string")) {
      if(staking.value.records.length || !state.ethStaking?.records?.length || staking.value.status==="not_applicable") {
        if(state.ethStaking?.publication_attempt_id!==staking.value.publication_attempt_id) state.ethStakingVerification="";
        state.ethStaking=staking.value;state.ethStakingError=false;
      } else state.ethStakingError=true;
    } else state.ethStakingError=true;
    const withdrawals=results[10];
    if(withdrawals.status==="fulfilled" && withdrawals.value?.asset===asset && withdrawals.value.schema_version==="research-eth-withdrawals-v1"
      && withdrawals.value.source==="publicnode_blockscout" && Date.parse(withdrawals.value.as_of)===Date.parse(cutoff)
      && Array.isArray(withdrawals.value.records) && withdrawals.value.records.length<=1
      && withdrawals.value.records.every((r)=>r?.fact?.asset===asset && r.fact.source==="publicnode_blockscout" && r.fact.values && typeof r.fact_id==="string")) {
      if(withdrawals.value.records.length || !state.ethWithdrawals?.records?.length || withdrawals.value.status==="not_applicable") {
        if(state.ethWithdrawals?.publication_attempt_id!==withdrawals.value.publication_attempt_id) state.ethWithdrawalsVerification="";
        state.ethWithdrawals=withdrawals.value;state.ethWithdrawalsError=false;
      } else state.ethWithdrawalsError=true;
    } else state.ethWithdrawalsError=true;
    const models=results[11];
    if(models.status==="fulfilled"){state.classicModels=models.value.values;state.classicModelsErrors=models.value.errors;}
    else state.classicModelsErrors={fourHour:true,daily:true};
    const releases=results[12],value=releases.status==="fulfilled" ? releases.value.value : null;
    const hasObservations=(read)=>Boolean(read?.current?.events?.some((event)=>event.actual_head?.measures?.length || event.forecasts?.length));
    if(value && (hasObservations(value) || !hasObservations(state.macroReleases))) {
      state.macroReleases=value;state.macroReleasesError=false;
    } else state.macroReleasesError=releases.status!=="fulfilled" || releases.value.error || hasObservations(state.macroReleases);
      const divergent=results[13];
    if(divergent.status==='fulfilled'&&divergent.value.value){state.divergences={current:divergent.value.value};state.divergenceErrors={current:false};}
    else state.divergenceErrors={current:Boolean(divergent.status!=='fulfilled'||divergent.value.error)};
    if(divergent.status==='fulfilled'&&divergent.value.evolution){
      state.divergenceEvolution=divergent.value.evolution;state.divergenceEvolutionError=false;
    }else{
      state.divergenceEvolutionError=Boolean(divergent.status!=='fulfilled'||divergent.value.evolutionError);
      if(state.divergenceEvolution&&!matchesEvolutionCurrent(state.divergenceEvolution,state.divergences.current))state.divergenceEvolution=null;
    }
    applyCompressionRead(state,results[15].status==='fulfilled'?results[15].value:{error:true,episodeErrors:{fourHour:true,daily:true}});
    applyParticipationRead(state,results[16].status==='fulfilled'?results[16].value:{error:true,traceError:true});
    const trace=results[14];
    if(trace.status==='fulfilled'&&validDivergenceTrace(trace.value,snapshot))state.divergenceTrace=trace.value;
    render(); ensurePolling();
    if(flowReadAhead && !state.jobs.size && state.active && generation===detailGeneration) {
      flowReadAhead=false;await loadWorkbench();
      if(state.active && generation===detailGeneration) void loadDetail();
    }
  }
  async function applyFib(selection) {
    const snapshot = priceView(state)?.snapshot; if (!state.active || !snapshot) return;
    fibRequest?.abort(); fibRequest = new AbortController(); const seq = ++fibGeneration;
    const snapshotId = snapshot.snapshot_id;
    state.fibBusy = true; state.fibError = ""; render();
    const params = {limit:state.chartLimit};
    if (selection) ["fib_a","fib_b","fib_c"].forEach((name,i)=>{if(selection[i]) params[name] = selection[i];});
    try {
      const chart = await api(`/research/snapshots/${encodeURIComponent(snapshotId)}/chart`, {params,signal:fibRequest.signal,force:false,ttl:3600,retry:0});
      if (!state.active || seq !== fibGeneration || snapshotId !== priceView(state)?.snapshot?.snapshot_id) return;
      if (chart.snapshot_id !== snapshotId || chart.input_hash !== snapshot.analysis.input_hash) throw new Error("chart identity mismatch");
      state.chart = chart; state.fibSelection = selection; state.chartError = ""; state.cursor = null;
    } catch(error) {
      if (!state.active || seq !== fibGeneration || error.name === "AbortError") return;
      state.fibError = "所选锚点不符合已确认摆动顺序，或图表暂不可读；保留原有图表与价位。";
    }
    if (seq === fibGeneration) { state.fibBusy = false; render(); }
  }
  async function reload() { await loadWorkbench(); if (state.active) await loadDetail(); if (state.active && pendingSection) { const section = pendingSection; pendingSection = null; jump(section, false); } }
  function jump(section, writeHistory = true) {
    if (section !== "coverage" || !state.active) return;
    if (section === "coverage") { state.coverage = true; render(); }
    if (section === "readings") readings?.open();
    else readings?.close({restoreFocus:false});
    if (writeHistory && location.hash !== `#${section}`) history.pushState({ ...history.state }, "", `#${section}`);
    const target = root.querySelector(`#research-${section}`);
    const heading = target?.querySelector("h2"); heading?.setAttribute("tabindex", "-1");
    target?.scrollIntoView({ block: "start", behavior: "instant" }); heading?.focus({ preventScroll: true });
  }
  function stopPolling() {
    ++pollGeneration; pollRequest?.abort(); pollRequest = null;
    clearTimeout(pollTimer); pollTimer = null;
  }
  function schedulePeriodic() {
    clearTimeout(periodicTimer);
    if (!state.active) return;
    periodicTimer = setTimeout(async () => {
      if (state.active && !document.hidden) await reload();
      schedulePeriodic();
    }, 60000);
  }
  function selectDetail(asset, timeframe) {
    compressionRecorder.cancel();state.compressionRecordMessage="";state.compressionReceipt=null;
    if(asset!==state.asset){resetCompression(state);resetParticipation(state);state.participationRole=null;}
    if (asset !== state.asset) { resetFomc(state);state.divergenceEvolution=null;state.divergenceEvolutionError=false;state.divergences={current:null};state.divergenceErrors={current:false};state.divergenceTrace=null; state.macroReleases=null;state.macroReleasesError=false;state.ethWithdrawals=null;state.ethWithdrawalsError=false;state.ethWithdrawalsVerification="";state.ethWithdrawalsVerifying=false; state.ethStaking=null;state.ethStakingError=false;state.ethStakingVerification="";state.ethStakingVerifying=false; state.onchain=null;state.onchainError=false;state.onchainRefreshing=false;state.onchainVerification="";state.onchainVerifying=false; state.coinglass = null; state.coinglassError = false; state.evidence = null; state.evidenceError = false; state.observations=null;state.observationsError=false;state.classicModels=null;state.classicModelsErrors={fourHour:false,daily:false};state.liquidity=null;state.liquidityError=false;state.liquidityVerification="";state.liquidityVerifying=false;state.liquidityRefreshing=false; }
    fibRequest?.abort(); ++fibGeneration; state.fibBusy = false; state.fibError = ""; state.fibSelection = null; state.cursor = null;
    state.asset = asset; state.timeframe = timeframe;
    syncScopeUrl();
    state.changes = null; state.changesError = false;
    state.chart = null; drawnSnapshot = null; state.chartError = "";
    render(); void loadDetail();
  }
  function click(event) {
    const target = event.target.closest("button"); if (!target || !root.contains(target)) return;
    if(target.hasAttribute("data-compression-record"))void compressionRecorder.record();
    else if (target.dataset.researchJump) jump(target.dataset.researchJump);
    else if (target.hasAttribute("data-research-strategy")) strategies?.open(target);
    else if(target.dataset.divergenceMode){state.participationActive=false;state.divergenceMode=target.dataset.divergenceMode;state.divergencePane=true;render();}
    else if(target.dataset.participationMode&&['obv','spot_cvd','swap_cvd','quantity_oi'].includes(target.dataset.participationMode)){state.participationMode=target.dataset.participationMode;state.participationActive=true;state.divergencePane=true;render();}
    else if(target.dataset.participationRole&&['support','resistance'].includes(target.dataset.participationRole)){state.participationRole=target.dataset.participationRole;render();}
    else if(target.hasAttribute("data-divergence-pane")){state.divergencePane=!state.divergencePane;render();}
    else if (target.dataset.chartScale && ["linear", "log"].includes(target.dataset.chartScale)) { state.chartScale = target.dataset.chartScale; saveChartDisplay(state); render(); }
    else if (target.dataset.chartRange && ["price", "indicators"].includes(target.dataset.chartRange)) { state.chartRange = target.dataset.chartRange; saveChartDisplay(state); render(); }
    else if (target.dataset.chartLimit) { state.chartLimit = Number(target.dataset.chartLimit); void applyFib(state.fibSelection); }
    else if (target.hasAttribute("data-source-audit")) audit?.open();
    else if (target.dataset.ethStakingVerify) {
      if (state.ethStakingVerifying) return;
      const generation=detailGeneration;ethStakingVerifyRequest?.abort();ethStakingVerifyRequest=new AbortController();const signal=ethStakingVerifyRequest.signal;
      state.ethStakingVerifying=true;state.ethStakingVerification="正在离线核验ETH 协议状态原文。";render();
      void api(`/research/eth-staking-attempts/${encodeURIComponent(target.dataset.ethStakingVerify)}/verify`,{method:"POST",signal}).then((value)=>{
        if(!signal.aborted && state.active && generation===detailGeneration){state.ethStakingVerifying=false;state.ethStakingVerification=value.matched===true ? "原文与协议状态重算一致；不核准实际卖出或交易方向。" : "原文与观测不一致，需要复核。";render();}
      }).catch((error)=>{if(!signal.aborted && state.active && generation===detailGeneration){state.ethStakingVerifying=false;state.ethStakingVerification="质押原文暂不可核验，保留已展示观测。";render();}});
    }
    else if (target.dataset.ethWithdrawalsVerify) {
      if (state.ethWithdrawalsVerifying) return;
      const generation=detailGeneration;ethWithdrawalsVerifyRequest?.abort();ethWithdrawalsVerifyRequest=new AbortController();const signal=ethWithdrawalsVerifyRequest.signal;
      state.ethWithdrawalsVerifying=true;state.ethWithdrawalsVerification="正在离线核验完整提款原文。";render();
      void api(`/research/eth-withdrawals-attempts/${encodeURIComponent(target.dataset.ethWithdrawalsVerify)}/verify`,{method:"POST",signal}).then((value)=>{
        if(!signal.aborted && state.active && generation===detailGeneration){state.ethWithdrawalsVerifying=false;state.ethWithdrawalsVerification=value.matched===true ? "原文、执行头与提款根重算一致；最终性由节点报告，不核准实际卖出。" : "原文与观测不一致，需要复核。";render();}
      }).catch((error)=>{if(!signal.aborted && state.active && generation===detailGeneration){state.ethWithdrawalsVerifying=false;state.ethWithdrawalsVerification="提款原文暂不可核验，保留已展示观测。";render();}});
    }
    else if (target.dataset.macroVerify) {
      if (state.macroVerifying) return;
      const generation=detailGeneration;macroVerifyRequest?.abort();macroVerifyRequest=new AbortController();const signal=macroVerifyRequest.signal;
      state.macroVerifying=true;state.macroVerification="正在离线核验政策与预期原文。";render();
      void api(`/research/macro-attempts/${encodeURIComponent(target.dataset.macroVerify)}/verify`,{method:"POST",signal}).then((value)=>{
        if(!signal.aborted && state.active && generation===detailGeneration){state.macroVerifying=false;state.macroVerification=value.matched===true ? "原文与政策 / 预期观测重算一致。" : "原文与观测不一致，需要复核。";render();}
      }).catch((error)=>{if(!signal.aborted && state.active && generation===detailGeneration){state.macroVerifying=false;state.macroVerification="宏观原文暂不可核验，保留已展示观测。";render();}});
    }
    else if (target.dataset.onchainVerify) {
      if (state.onchainVerifying) return;
      const generation=detailGeneration;onchainVerifyRequest?.abort();onchainVerifyRequest=new AbortController();const signal=onchainVerifyRequest.signal;
      state.onchainVerifying=true;state.onchainVerification="正在核验本地链上转移原文。";render();
      void api(`/research/onchain-attempts/${encodeURIComponent(target.dataset.onchainVerify)}/verify`,{method:"POST",signal}).then((value)=>{
        if (state.active && generation===detailGeneration) {state.onchainVerifying=false;state.onchainVerification=value.matched === true ? "原文与转移数值重算一致；仍不代表投资者买卖。" : "原文与转移数值不一致，需要复核。";render();}
      }).catch((error)=>{if(state.active && generation===detailGeneration) {state.onchainVerifying=false;state.onchainVerification=error.name==="AbortError" ? "" : "链上原文暂不可核验，保留已展示证据。";render();}});
    }
    else if (target.dataset.liquidityVerify) {
      if (state.liquidityVerifying) return;
      const generation=detailGeneration;liquidityVerifyRequest?.abort();liquidityVerifyRequest=new AbortController();const signal=liquidityVerifyRequest.signal;
      target.disabled=true;state.liquidityVerifying=true;state.liquidityVerification="正在从本地归档核验采集原文。";render();
      void api(`/research/liquidity-attempts/${encodeURIComponent(target.dataset.liquidityVerify)}/verify`,{method:"POST",signal}).then((value)=>{
        if (state.active && generation===detailGeneration) {state.liquidityVerifying=false;state.liquidityVerification=value.matched ? "这次采集原文与观测数值重算一致。" : "这次采集原文与观测数值不一致，需要复核。";render();}
      }).catch((error)=>{if(state.active && generation===detailGeneration) {state.liquidityVerifying=false;state.liquidityVerification=error.name==="AbortError" ? "" : "这次采集归档暂不可核验，保留已展示证据。";render();}});
    }
    else if (target.dataset.researchDisclosure) {
      const name = target.dataset.researchDisclosure;
      state[name] = !state[name]; setDisclosureState(target, state[name]);
      if (["fundingDetails", "evidencePanel"].includes(name) && !state[name]) {cancelEthWithdrawalsVerification();cancelEthStakingVerification();cancelMacroVerification();onchainVerifyRequest?.abort();onchainVerifyRequest=null;state.onchainVerifying=false;liquidityVerifyRequest?.abort();liquidityVerifyRequest=null;state.liquidityVerifying=false;}
      root.querySelector(`#research-${name}-body`).hidden = !state[name];
      if (name === "fundingDetails") render();
      if (name === "evidencePanel") render({drawChart:false});
      if (name === "vegas") draw();
    } else if (target.dataset.researchAsset && target.dataset.researchAsset !== state.asset) selectDetail(target.dataset.researchAsset, state.timeframe);
    else if (target.dataset.timeframe && target.dataset.timeframe !== state.timeframe) selectDetail(state.asset, target.dataset.timeframe);
    else if (target.dataset.product && target.dataset.product !== state.product) {
      compressionRecorder.cancel();resetCompression(state);state.compressionRecordMessage="";state.compressionReceipt=null;
      resetParticipation(state);resetFomc(state);state.participationRole=null;
      detailRequest?.abort(); ++detailGeneration; fibRequest?.abort(); ++fibGeneration; state.fibBusy = false; state.fibError = ""; state.fibSelection = null; state.cursor = null;
      state.divergenceEvolution=null;state.divergenceEvolutionError=false;state.divergences={current:null};state.divergenceErrors={current:false};state.divergenceTrace=null;
      state.product = target.dataset.product; state.data = null; state.chart = null; state.chartError = ""; state.priceReadError = false;
      syncScopeUrl();
      state.macroReleases=null;state.macroReleasesError=false;state.observations=null;state.observationsError=false;state.classicModels=null;state.classicModelsErrors={fourHour:false,daily:false};
      state.liquidity=null;state.liquidityError=false;state.liquidityVerification="";state.liquidityVerifying=false;state.liquidityRefreshing=false;
      state.changes = null; state.changesError = false;
      drawnSnapshot = null; stopPolling(); jobTracker.clear(); render(); void reload();
    }
  }
  function suspend() {
    compressionRecorder.cancel();
    cancelEthStakingVerification();cancelEthWithdrawalsVerification();
    cancelMacroVerification();
    onchainVerifyRequest?.abort();onchainVerifyRequest=null;state.onchainVerifying=false;
    liquidityVerifyRequest?.abort();liquidityVerifyRequest=null;state.liquidityVerifying=false;
    state.active = false; state.workbenchReading = false;state.fomcReading=false; fibRequest?.abort(); ++fibGeneration; state.fibBusy = false; fibonacci?.pause(); ++detailGeneration; ++dataGeneration;
    detailRequest?.abort(); dataRequest?.abort(); stopPolling(); clearTimeout(periodicTimer);
    observer?.disconnect(); if (frame !== null) cancelAnimationFrame(frame); frame = null;
    strategies?.pause();
    audit?.pause();
    readings?.pause();
  }
  return {
    mount() {
      lifetime = new AbortController(); state.active = true;
      state.evidencePanel = false;
      setRoot(shellHTML(), { layout: "research" });
      fibonacci = createFibonacci(root, () => state, applyFib);
      root.addEventListener("click", click, { signal: lifetime.signal });
      window.addEventListener("online", () => { if (state.active && !state.workbenchReading) void reload(); }, {signal: lifetime.signal});
      root.addEventListener("pointermove", (event)=>{
        if (event.target.id !== "research-candle-chart" || !state.chart) return;
        const canvas = event.target, px = event.clientX - canvas.getBoundingClientRect().left;
        state.cursor = (px - Number(canvas.dataset.plotLeft)) / Number(canvas.dataset.plotWidth) * state.chart.points.length - .5; draw();
      },{signal:lifetime.signal});
      root.addEventListener("keydown", (event)=>{
        if (event.target.id !== "research-candle-chart" || !state.chart || !["ArrowLeft","ArrowRight","Home","End"].includes(event.key)) return;
        event.preventDefault(); const last = state.chart.points.length-1;
        state.cursor = event.key === "Home" ? 0 : event.key === "End" ? last : Math.max(0,Math.min(last,(state.cursor ?? last)+(event.key === "ArrowLeft" ? -1 : 1))); draw();
      },{signal:lifetime.signal});
      const hashChanged = () => { if(location.hash === "#plans") history.replaceState(history.state,"",location.pathname+location.search); if (location.hash === "#coverage") jump("coverage", false); else readings?.close({restoreFocus:false}); };
      window.addEventListener("hashchange", hashChanged, { signal: lifetime.signal });
      window.addEventListener("popstate", hashChanged, { signal: lifetime.signal });

      commands?.register({id:"research:coverage",label:"查看研究证据覆盖",keywords:["数据","来源","缺口"],enabled:()=>state.active,run:()=>jump("coverage")});
      render(); void reload(); schedulePeriodic();
    },
    unmount() { suspend(); strategies?.destroy(); audit?.destroy(); readings?.destroy(); fibonacci?.destroy(); lifetime?.abort(); jobTracker.clear(); },
    pause() { suspend(); },
    resume() { state.active = true; strategies?.resume(); audit?.resume(); readings?.resume(); fibonacci?.resume(); render(); void reload(); schedulePeriodic(); },
  };
}
