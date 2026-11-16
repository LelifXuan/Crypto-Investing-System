// Supplement identity is independent of the selected chart/display window.
import { number, priceView, utc } from "./model.js";

export function macroReading(state,compare) {
  const view=state.macroContext,cutoff=Date.parse(state.data?.generated_at),empty={summary:"",rows:[],ids:[]};
  if (!view || view.schema_version!=="research-macro-context-v1" || view.scope!=="GLOBAL"
    || view.decision_use!=="background_observations_no_surprise_or_direction"
    || !Number.isFinite(cutoff) || !Number.isFinite(Date.parse(view.as_of)) || Date.parse(view.as_of)>cutoff
    || !Array.isArray(view.sources) || view.sources.length!==2) return empty;
  const known=(values)=>values.every((v)=>Number.isFinite(Date.parse(v)) && Date.parse(v)<=cutoff);
  const sources=view.sources.filter((s)=>["fed_policy","ff_forecasts"].includes(s.source)
    && s.publication_attempt_id?.startsWith("research-attempt:") && known([s.published_at,s.checked_at]));
  const policy=sources.find((s)=>s.source==="fed_policy"),vendor=sources.find((s)=>s.source==="ff_forecasts");
  const record=policy?.facts?.[0],fact=record?.fact,ids=[],parts=[],details=[];
  const signals={policy:{availability:"missing"},forecasts:{availability:"missing"}};
  if (record?.fact_id && fact?.asset==="GLOBAL" && fact.family==="macro" && fact.source==="federal_reserve"
    && fact.metric==="fed_target_range" && fact.unit==="percentage_points" && fact.formula_version==="fed-policy-document-v1"
    && fact.metadata?.scope==="US_monetary_policy" && fact.metadata?.decision_use==="official_document_context_only_no_surprise_or_direction"
    && known([fact.event_time,fact.available_at,record.recorded_at])
    && Date.parse(fact.metadata.published_at)===Date.parse(fact.event_time)
    && compare(fact.values?.lower,fact.values?.upper)===-1
    && [0,1].includes(compare(fact.values?.lower,"0")) && [-1,0].includes(compare(fact.values?.upper,"100"))) {
    const stale=state.macroContextError || policy.status!=="ready" || Date.parse(view.as_of)!==cutoff;
    signals.policy={availability:stale ? "stale" : "current",state:"policy_document",recent:cutoff-Date.parse(fact.event_time)<=48*3600000};
    const text=`${stale ? "上次政策文档：" : "已核验政策文档："}${String(fact.event_time).slice(0,10)} 公布的联邦基金目标区间为 ${number(fact.values.lower,6)}% 至 ${number(fact.values.upper,6)}%；这份文档不单独解释当前 4H 涨跌。`;
    details.push(text);
    if(cutoff-Date.parse(fact.event_time)<=48*3600000) parts.push(text);
    ids.push(record.fact_id,policy.publication_attempt_id);
  }
  const metrics=new Set(["us_cpi_mom","us_cpi_yoy","us_core_cpi_mom","us_core_cpi_yoy","us_ppi_mom","us_ppi_yoy","us_core_ppi_mom","us_core_ppi_yoy","us_nfp_change","us_fed_funds_vendor_rate"]);
  const quotes=vendor?.forecasts?.filter((r)=>r.forecast_id?.startsWith("research-forecast:")
    && r.forecast?.schema_version==="vendor-forecast-observation-v1" && r.forecast.source==="forex_factory"
    && metrics.has(r.forecast.metric) && known([r.recorded_at,r.forecast.available_at])
    && Number.isFinite(Date.parse(r.forecast.scheduled_at))
    && r.forecast.unit===(r.forecast.metric==="us_nfp_change" ? "persons" : "percentage_points")
    && (r.forecast.value===null || compare(r.forecast.value,"0")!==null)) || [];
  if (vendor && Array.isArray(vendor.forecasts) && vendor.forecasts.length===quotes.length) {
    const values=quotes.filter((r)=>r.forecast.value!==null);
    const late=values.filter((r)=>Math.max(Date.parse(r.recorded_at),Date.parse(r.forecast.available_at))>=Date.parse(r.forecast.scheduled_at)).length;
    const stale=state.macroContextError || vendor.status!=="ready" || Date.parse(view.as_of)!==cutoff;
    details.push(`${stale ? "上次周导出：" : "本次周导出："}${values.length ? `已记录 ${values.length} 项目标事件的网站预期${late ? `，其中 ${late} 项在排期后首次观测，不能倒填为事前已知` : "，首次观测均早于所报排期，但实际公布时刻仍需独立核验"}` : "未含可用的目标事件预期"}；CPI/PPI 实值与调查共识仍未核验，不计算超预期或风险出清。`);
    const upcoming=values.filter((r)=>Date.parse(r.forecast.scheduled_at)>=cutoff && Date.parse(r.forecast.scheduled_at)-cutoff<=72*3600000);
    signals.forecasts={availability:stale ? "stale" : "current",state:"forecast_observations",count:values.length,lateCount:late,upcomingCount:upcoming.length};
    if(upcoming.length) parts.push(`${stale ? "上次周导出：" : "本次周导出："}未来 72 小时内已记录 ${upcoming.length} 项目标事件的网站预期；实际公布时刻仍需独立核验，不计算超预期或风险出清。`);
    ids.push(vendor.publication_attempt_id,...quotes.map((r)=>r.forecast_id));
  }
  const summary=parts.join(" ");
  return details.length ? {summary,signals,ids:[...new Set(ids)],rows:[{id:"macro_observations",label:"政策文档与预期时钟",text:details.join(" "),refs:[...new Set(ids)],time:policy?.checked_at || vendor?.checked_at}]} : empty;
}

export function onchainReading(state,compare) {
  const v=state.onchain,cutoff=Date.parse(state.data?.generated_at),empty={summary:"",rows:[],ids:[]};
  if (!v || v.schema_version!=="research-onchain-view-v1" || v.asset!==state.asset
    || v.source!=="coinmetrics" || v.scope!=="asset_chain_background_independent_of_product"
    || v.decision_use!=="descriptive_daily_transfers_only_no_direction"
    || !["BTC","ETH"].includes(state.asset) || !Number.isFinite(cutoff)
    || !Number.isFinite(Date.parse(v.as_of)) || Date.parse(v.as_of)>cutoff) return empty;
  const record=v.records?.[0],fact=record?.fact;
  if (!fact || !record.fact_id || fact.asset!==state.asset || fact.source!=="coinmetrics"
    || fact.family!=="onchain" || fact.metric!=="exchange_transfers_daily" || fact.unit!==state.asset
    || fact.formula_version!=="coinmetrics-exchange-transfers-v1"
    || fact.metadata?.scope!=="coinmetrics_provider_exchange_labels"
    || fact.metadata?.label_basis!=="current_addresses_retrospective_from_first_balance_not_pit"
    || !Number.isFinite(Date.parse(fact.metadata?.provider_report_time))
    || Date.parse(fact.metadata.provider_report_time)!==Date.parse(fact.event_time)
    || [fact.available_at,fact.event_time,record.recorded_at].some((t)=>!Number.isFinite(Date.parse(t)) || Date.parse(t)>cutoff)) return empty;
  const direction=compare(fact.values?.inflow,fact.values?.outflow);
  const review=fact.metadata?.review;
  if (direction===null || [fact.values?.inflow,fact.values?.outflow].some((v)=>![0,1].includes(compare(v,"0"))) || ![review?.inflow?.status,review?.outflow?.status].every((s)=>["flash","reviewed","revised"].includes(s))) return empty;
  const current=!state.onchainError && v.status==="ready" && Date.parse(v.as_of)===cutoff
    && cutoff-Date.parse(fact.event_time)<=4*86400000;
  const provisional=[review.inflow.status,review.outflow.status].includes("flash");
  const date=String(fact.metadata.provider_report_time || "").slice(0,10);
  const observation=direction>0 ? "转入多于转出" : direction<0 ? "转出多于转入" : "转入与转出相等";
  const incomplete=Array.isArray(v.omitted_reports) ? v.omitted_reports.filter((g)=>Number.isFinite(Date.parse(g.report_time)) && Date.parse(g.report_time)<=cutoff) : [];
  const gapText=incomplete.length ? `另有 ${incomplete.length} 个报告日数据未齐，不计算这些日期的转入转出差。` : "";
  const summary=`${current ? "" : "上次链上证据："}${date} 供应商报告${observation}（${provisional ? "初值待复核" : "供应商已标记复核 / 修订"}）；按当前地址标签回溯，不能当作投资者净买卖，也不抵消 4H 结构失效${current ? "" : "；本次状态待更新"}。${gapText}`;
  const ids=[record.fact_id,...(v.publication_attempt_id ? [v.publication_attempt_id] : [])];
  return {summary,ids,signal:{availability:!v.publication_attempt_id?.startsWith("research-attempt:") ? "unverified" : current ? "current" : "stale",state:direction>0 ? "in_excess" : direction<0 ? "out_excess" : "balanced",provisional,retrospectiveLabels:true},rows:[{id:"onchain_transfers",label:"链上转移与交易分开核验",text:summary+" 报告日不与 4H 同窗相加；持币分层、实体身份和历史时点地址标签仍未覆盖。",refs:ids,time:fact.event_time}]};
}

export function calendarReading(state) {
  const v=state.calendar,cutoff=Date.parse(state.data?.generated_at);
  const empty={rows:[],ids:[],summary:"宏观排期尚待读取；缺失不代表没有事件影响。",next:""};
  if (!v || v.schema_version!=="research-macro-calendar-v1" || v.scope!=="GLOBAL"
    || v.decision_use!=="event_context_only" || !Number.isFinite(cutoff)
    || !Number.isFinite(Date.parse(v.as_of)) || Date.parse(v.as_of)>cutoff) return empty;
  if (v.status!=="schedule_only" || !v.coverage?.length) return {...empty,summary:"当前时点尚无已核验的宏观排期；不使用后来获知的日期回填判断。"};
  if (!/^research-calendar:[0-9a-f]{64}$/.test(v.calendar_id)) return empty;
  const known=(e)=>Number.isFinite(Date.parse(e.available_at)) && Date.parse(e.available_at)<=Date.parse(v.as_of);
  const refs=[v.calendar_id],when=v.as_of;
  if (state.calendarError || Date.parse(v.as_of)!==cutoff) {
    const summary="保留上次宏观排期，本次事件窗口待重读；不把旧时间关系当作当前确认。";
    return {ids:refs,summary,next:"",signal:{availability:"stale",state:"schedule_only"},rows:[{id:"macro_calendar",label:"事件核验",text:summary,refs,time:when}]};
  }
  const events=(v.events || []).filter((e)=>known(e)
    && ["us_cpi","us_ppi","us_nfp","fomc"].includes(e.event_key)
    && e.release_status==="source_unavailable" && e.consensus_status==="source_unavailable"
    && e.surprise_status==="source_unavailable"
    && (e.time_precision==="minute" ? Number.isFinite(Date.parse(e.scheduled_at))
      : e.time_precision==="date" && e.scheduled_at===null
        && Date.parse(e.local_day_start)<Date.parse(e.local_day_end)));
  const labels={us_cpi:"美国 CPI",us_ppi:"美国 PPI",us_nfp:"美国非农",fomc:"FOMC"};
  const stamp=(e)=>e.time_precision==="minute" ? Date.parse(e.scheduled_at) : Date.parse(e.local_day_start);
  const ordered=[...events].sort((a,b)=>stamp(a)-stamp(b));
  const near=ordered.find((e)=>e.time_precision==="minute" && stamp(e)>=cutoff && stamp(e)<(Math.floor(cutoff/14400000)+1)*14400000);
  const today=ordered.find((e)=>e.time_precision==="date" && Date.parse(e.local_day_start)<=cutoff && cutoff<Date.parse(e.local_day_end));
  const pending=[...ordered].reverse().find((e)=>e.time_precision==="minute" && stamp(e)<=cutoff && cutoff-stamp(e)<=48*3600000);
  const future=ordered.find((e)=>(e.time_precision==="minute" ? stamp(e) : Date.parse(e.local_day_end))>=cutoff);
  const event=near || today || pending || future;
  let summary="当前有限排期窗口未列出可核验事件；这不代表没有宏观风险。",next="";
  if (event) {
    const name=labels[event.event_key];
    if (near) {summary=`当前进行中的 4H 窗口内计划公布${name}（${utc(event.scheduled_at)} UTC）；当前结构条件不能代替事件后的价格反应。实值与事前共识尚未接入，不能认定超预期或风险出清。`;next=`先核验 ${name} 公布后的实值来源与公布后首个 4H 收盘反应，再复核原结构条件。`;}
    else if (today) {summary=`${name} 列为纽约 ${event.local_date} 的会议结束日，仅确认日期，具体发布时间待核；不能将日期定位为某根 4H 的公告。`;next=`先核实今日 ${name} 的具体公布时刻，再核验原结构条件。`;}
    else if (pending) summary=`${name} 计划时刻 ${utc(event.scheduled_at)} UTC 已过，但系统尚无已核验实值与事前共识；时间经过不等于已经公布、超预期或风险出清。`;
    else summary=`下一已列事件：${name}，${event.time_precision==="minute" ? utc(event.scheduled_at)+" UTC" : event.local_date+"（纽约日期，具体时刻待核）"}；仅作计划背景，实值、事前共识与价格反应仍待核验。`;
  }
  const text=summary+" 官方排期可能修订；本排期只覆盖已列的 CPI、PPI、非农与 FOMC，不包含全部宏观事件；不改变多空过滤或交易许可。";
  return {ids:refs,summary,next,signal:{availability:"current",state:near ? "within_4h" : today ? "date_only_today" : pending ? "release_unverified" : future ? "upcoming" : "no_listed_event",eventName:event ? labels[event.event_key] : "",recent:Boolean(pending && cutoff-stamp(pending)<14400000),next},rows:[{id:"macro_calendar",label:"事件核验",text,refs,time:when}]};
}

function validBookValues(v,compare) {
  if (!v || !["best_bid","best_ask","bid_capture_edge","ask_capture_edge","large_bid_price","large_ask_price"].every((key)=>compare(v[key],"0") === 1)
    || !["large_bid_quote_usdt","large_ask_quote_usdt"].every((key)=>[0,1].includes(compare(v[key],"0")))) return false;
  return [0,-1].includes(compare(v.bid_capture_edge,v.best_bid)) && compare(v.best_bid,v.best_ask) === -1
    && [0,-1].includes(compare(v.best_ask,v.ask_capture_edge));
}

export function liquidityReading(state, compare, levels) {
  const view=state.liquidity, cutoff=Date.parse(state.data?.generated_at);
  const empty={rows:[],records:[],summary:""};
  if (!view || view.asset !== state.asset || view.product !== state.product
    || view.instrument_id !== `${state.asset}-USDT${state.product === "SWAP" ? "-SWAP" : ""}`
    || !Number.isFinite(Date.parse(view.as_of)) || Date.parse(view.as_of)>cutoff
    || !Number.isFinite(cutoff)) return empty;
  const known=(record,kind)=>{
    const f=record?.fact, metric=`${state.product.toLowerCase()}_${kind === "book" ? "orderbook_snapshot" : "recent_public_trades"}`;
    return record?.fact_id && f?.source === "okx_liquidity" && f.asset === state.asset
      && f.family === "orderbook" && f.metric === metric && f.formula_version === "okx-liquidity-v1"
      && f.unit === "USDT_and_base_currency" && f.metadata?.market?.asset === state.asset
      && f.metadata?.market?.product === state.product && f.metadata?.instrument_id === view.instrument_id
      && f.metadata?.native_unit === (state.product === "SWAP" ? "contracts" : "base_currency")
      && (kind !== "book" || validBookValues(f.values,compare))
      && [f.event_time,f.available_at,record.recorded_at].every((time)=>Number.isFinite(Date.parse(time)) && Date.parse(time)<=cutoff);
  };
  const sources=Object.fromEntries((view.sources || []).map((source)=>[source.kind,source]));
  const four=priceView(state,state.asset,"4h");
  const structureCurrent=four?.status === "ready" && !state.priceReadError && four?.snapshot?.analysis?.quality === "closed_candles" && !four.snapshot.analysis.gaps?.length;
  const book=known(sources.book?.record,"book") ? sources.book.record : null;
  const tape=known(sources.trades?.record,"trades") ? sources.trades.record : null;
  const current=(source,record,ttl)=>record && !state.liquidityError && source?.status === "ready"
    && cutoff-Date.parse(record.fact.event_time)<=ttl;
  const freshBook=current(sources.book,book,90000), freshTape=current(sources.trades,tape,300000);
  const rows=[],records=[];
  const amount=(value)=>compare(value,"0")!==0 && /^-?0(?:[.]0+)?$/.test(number(value,2)) ? String(value) : number(value,2);
  let outside=false, visibility="";
  if (book) {
    records.push(book); const f=book.fact,v=f.values,m=f.metadata, prefix=freshBook ? "" : "上次盘口：";
    rows.push({id:"liquidity_book",label:"当前挂单采样",text:`${prefix}OKX ${state.product} 买盘 ${m.bid_levels} 档、卖盘 ${m.ask_levels} 档。最大买档 ${number(v.large_bid_price,8)}，金额 ${amount(v.large_bid_quote_usdt)} USDT；最大卖档 ${number(v.large_ask_price,8)}，金额 ${amount(v.large_ask_quote_usdt)} USDT。挂单可以撤回，价格档不自动成为支撑或阻力。`,refs:[book.fact_id],time:Date.parse(f.event_time)});
    const relation=[];
    for (const [name,level] of Object.entries(levels || {})) {
      if (!level?.price) continue;
      const covered=compare(level.price,v.bid_capture_edge)>=0 && compare(level.price,v.ask_capture_edge)<=0;
      outside ||= !covered;
      relation.push(`${structureCurrent ? "4H" : "上次 4H"} ${name === "support" ? "支撑" : "阻力"} ${number(level.price,8)} ${covered ? "在本次采样覆盖范围内；该价位的具体挂单和触及后表现仍需核验" : "超出本次采样价格范围，当前盘口无法为该价位提供证据"}`);
    }
    if (relation.length) rows.push({id:"liquidity_structure",label:"盘口与结构的关系",text:`${prefix}${relation.join("；")}。盘口覆盖 ${number(v.bid_capture_edge,8)} 至 ${number(v.ask_capture_edge,8)} USDT。`,refs:[book.fact_id,priceView(state,state.asset,"4h")?.snapshot?.snapshot_id].filter(Boolean),time:Date.parse(f.event_time)});
    const p=view.persistence, observed=p?.observations || [];
    if (p?.formula_version === "sampled_book_visibility_v1" && p.calculated_at === view.as_of
      && observed.length<=8 && p.sample_count === observed.length
      && observed.every((record)=>known(record,"book"))
      && JSON.stringify(p.sample_fact_ids) === JSON.stringify(observed.map((record)=>record.fact_id))) {
      records.push(...observed);
      visibility=p.status === "history_unavailable" ? "历史原文不可核验，暂不比较挂单的多次出现。"
        : p.status === "insufficient_samples" ? `只有 ${p.sample_count} 次有效采样，尚不能判断挂单是否反复出现。`
        : `${p.status === "gapped" ? "采样存在断档。" : ""}${p.levels.map((level)=>`${level.side === "bid" ? "买" : "卖"}档 ${number(level.price,8)}：${level.comparable_samples} 次样本覆盖该价，${level.visible_samples} 次可见`).join("；")}。这是价格档的多次可见记录，同一笔委托的持续时间与撤单身份仍未知。`;
      rows.push({id:"liquidity_samples",label:"挂单多次采样",text:visibility,refs:[...new Set([book.fact_id,...observed.map((record)=>record.fact_id)])],time:Date.parse(f.event_time)});
    }
  }
  if (tape) {
    records.push(tape);const f=tape.fact,v=f.values,m=f.metadata;
    if (["buy_quote_usdt","sell_quote_usdt"].every((key)=>[0,1].includes(compare(v[key],"0"))) && compare(v.signed_quote_usdt,"0")!==null
      && m.coverage === "last_up_to_500_messages_not_complete_time_window_not_cumulative_cvd"
      && Number.isSafeInteger(m.oldest_event_ms) && Number.isSafeInteger(m.latest_event_ms)
      && m.oldest_event_ms<=m.latest_event_ms && m.latest_event_ms<=cutoff) {
      rows.push({id:"liquidity_trades",label:"公开成交样本",text:`${freshTape ? "" : "上次成交样本："}${utc(m.oldest_event_ms)} 至 ${utc(m.latest_event_ms)} UTC，共 ${m.message_count} 条消息；所报买方向 ${amount(v.buy_quote_usdt)}、卖方向 ${amount(v.sell_quote_usdt)}，金额差 ${amount(v.signed_quote_usdt)} USDT。不同标的的样本时长不同，不把这批消息拼成完整 4H 成交、累计 CVD 或资金净流入。`,refs:[tape.fact_id],time:m.latest_event_ms});
    }
  }
  const hasLevels=Object.values(levels || {}).some((level)=>level?.price);
  const summary=freshBook ? !structureCurrent ? "盘口已更新，4H 价格与结构仍需刷新；更新后再核验对应关键位。"
    : !hasLevels ? "盘口样本已记录；尚无可比的已确认 4H 关键位，先按结构规则确认锚点。"
    : outside ? "部分 4H 关键位超出当前盘口采样范围；先按价格结构核验，短线挂单尚不能佐证该价位。"
    : view.persistence?.status === "history_unavailable" ? "当前盘口可读，历史原文尚无法核验；先核验采样，仍按价格条件确认关键位。"
    : view.persistence?.status === "gapped" ? "当前盘口可读，采样历史存在断档；仍按价格触发与失效条件核验关键位。"
    : `当前盘口可用于观察关键位附近的短线承接。${view.persistence?.status === "insufficient_samples" ? "多次采样尚不足，仍需价格触发与失效条件。" : "多次可见记录只补充背景，仍需价格确认。"}`
    : freshTape ? "近期成交样本可读；缺少当前盘口，关键位附近的挂单情况尚待核验。"
    : records.length ? "保留上次盘口与成交样本，更新后再核验关键位附近的短线情况。" : "";
  const validTape=rows.some((r)=>r.id === "liquidity_trades");
  const signal={availability:freshBook || freshTape && validTape ? "current" : records.length ? "stale" : "missing",
    book:freshBook ? !structureCurrent ? "structure_stale" : !hasLevels ? "no_levels" : outside ? "outside_capture" : "within_capture" : "unavailable",
    tape:freshTape && validTape ? "partial_messages" : "unavailable",
    persistence:rows.some((r)=>r.id === "liquidity_samples") ? view.persistence.status : "not_observed"};
  return {rows,records,summary,signal};
}

const millis = (value) => Date.parse(value);
export function scopedObservations(state, compare) {
  const view = priceView(state, state.asset, "4h"), snapshot = view?.snapshot;
  const b = state.observations, cutoff = millis(state.data?.generated_at);
  if (!b || !snapshot || b.schema_version !== "research-snapshot-observations-v1"
    || b.snapshot_id !== snapshot.snapshot_id || b.input_hash !== snapshot.analysis.input_hash
    || !["asset","product","timeframe"].every((k)=>b.series?.[k] === view.series[k])
    || b.series.timeframe !== "4h" || !Number.isFinite(millis(b.as_of)) || millis(b.as_of) > cutoff
    || millis(b.as_of) < millis(snapshot.analysis.available_at)
    || !Number.isFinite(cutoff) || b.price?.to_close_ms !== snapshot.analysis.event_time_ms
    || compare(b.price?.after_close,snapshot.analysis.close) !== 0) return null;
  return {bundle:b,current:!state.observationsError && millis(b.as_of) === cutoff};
}

export function retestObservation(state, compare, side, trigger) {
  const scoped = scopedObservations(state, compare);
  const r = scoped?.bundle.retests?.find((item)=>item.side === side);
  if (!r || !trigger || r.formula_version !== "confirmed-anchor-close-retest-v1"
    || !["role","anchor_open_ms","confirmed_at_ms","formula"].every((key)=>r.anchor?.[key] === trigger[key])
    || compare(r.anchor?.price,trigger.price) !== 0) return null;
  const end = scoped.bundle.price.to_close_ms;
  if (r.retest_close_ms !== null && r.retest_close_ms !== undefined
    && (!Number.isSafeInteger(r.retest_close_ms) || r.retest_close_ms > end
    || r.retest_close_ms <= r.breakout_close_ms || r.breakout_close_ms < trigger.confirmed_at_ms+14400000)) return null;
  if (r.status === "retest_latest" && (r.retest_close_ms !== end || r.bars_since_retest !== 0)) return null;
  return {...r,current:scoped.current};
}

export function windowReading(state, compare) {
  const scoped = scopedObservations(state,compare);
  if (!scoped) return {rows:[],records:[],summary:"",status:state.observationsError ? "read_failed" : "pending"};
  const {bundle:b,current} = scoped, rows=[],records=[];
  const percent=(value,sign)=>value === null ? "前值为零" : compare(value,"0") === 0 && sign !== 0 ? `${sign>0 ? "增幅" : "降幅"}不足 0.000001%` : `${number(value,6)}%`;
  const amount=(value)=>compare(value,"0") !== 0 && /^-?0$/.test(number(value,2)) ? String(value) : number(value,2);
  const p=b.price, end=p.to_close_ms, start=p.from_close_ms;
  const paired = p.status === "paired" && end-start === 14400000 && compare(p.before_close,"0") === 1;
  const slots={};
  for (const slot of ["oi","funding","liquidation"]) {
    const m=b.metrics?.find((item)=>item.slot === slot);
    if (!paired || m?.status !== "paired") {
      rows.push({id:`window_${slot}_gap`,label:"同窗对照缺口",text:`${({oi:"OI",funding:"费率",liquidation:"清算"})[slot]}：${m?.status === "scope_mismatch" ? "来源范围或单位不同，不做差分" : m?.status === "invalid_fact" ? "存档事实待核对，不做差分" : m?.status === "publication_unavailable" ? "缺少可核验的发布引用，不能确定当前修订" : "当前或前一根闭合窗口缺少匹配事实，不填零、不跨缺口拼接"}。`,refs:[],time:end});
      continue;
    }
    const contract={oi:["aggregate_oi_usd_4h","USD","provider_aggregate"],funding:["okx_funding_rate_4h","percentage_points","OKX_USDT_SWAP"],liquidation:["selected_venues_liquidation_usd_4h","USD","Binance,OKX,Bybit"]}[slot];
    const valid=m.publication_attempt_id?.startsWith("research-attempt:") && millis(m.observed_at) <= millis(b.as_of) && [m.before,m.after].every((r,i)=>r?.fact_id && r.fact?.asset === state.asset
      && r.fact.source === "coinglass" && r.fact.metric === contract[0] && r.fact.unit === contract[1]
      && r.fact.metadata?.scope === contract[2] && r.fact.metadata?.interval === "4h"
      && r.fact.formula_version === "coinglass-v4-reported-v1"
      && millis(r.fact.event_time) === (i ? end:start)
      && millis(r.fact.available_at) <= millis(m.observed_at) && millis(r.recorded_at) <= millis(m.observed_at));
    if (!valid || (slot === "funding" && m.change_unit !== "percentage_points")) continue;
    slots[slot]=m;records.push(m.before,m.after);
    const prefix=current && m.availability === "ready" ? "" : "上次窗口核验：";
    let text="";
    if (slot === "oi") text=`${prefix}跨所 OI 名义金额从 ${number(m.before.fact.values.close,2)} 到 ${number(m.after.fact.values.close,2)} USD，变化 ${amount(m.delta)} USD${m.percent_change !== null ? `（${percent(m.percent_change,compare(m.after.fact.values.close,m.before.fact.values.close))}）` : "；前值为零，不计算相对增幅"}。USD 金额含估值影响，不等于实际合约数量变化，也不区分新增多空。`;
    if (slot === "funding") text=`${prefix}OKX USDT 永续费率收盘值从 ${number(m.before.fact.values.close,8)}% 到 ${number(m.after.fact.values.close,8)}%，变化 ${number(m.delta,8)} 个百分点；这是同窗费率变化，不是已结算费用。`;
    if (slot === "liquidation") text=`${prefix}样本交易所已发生清算总额比前窗变化 ${number(m.delta,2)} USD；两个独立 4H 区间，不是未来清算点位，也不能证明风险出清。`;
    rows.push({id:`window_${slot}`,label:slot === "oi" ? "持仓金额变化" : slot === "funding" ? "费率变化" : "清算变化",text,refs:[m.before.fact_id,m.after.fact_id,m.publication_attempt_id],time:end});
  }
  let summary="";
  const oi=slots.oi, rate=slots.funding;
  if (paired && current && oi?.availability === "ready") {
    const price=compare(p.after_close,p.before_close), interest=compare(oi.after.fact.values.close,oi.before.fact.values.close);
    if (price !== null && interest !== null) {
      const movement=price>0 ? "上行" : price<0 ? "下行" : "持平";
      const participation=interest>0 ? "扩张" : interest<0 ? "收缩" : "未变";
      summary=`同一 4H：OKX ${state.product === "SPOT" ? "现货" : "永续"}价格${movement}（${percent(p.percent_change,price)}），跨所 OI 名义金额${participation}（${percent(oi.percent_change,interest)}）。`;
      if (price>0 && interest<0) summary+="本窗上涨没有伴随 OI 金额扩张，不能直接当作新增杠杆趋势启动。";
      else if (price<0 && interest>0) summary+="下行中持仓名义金额仍在扩张，不把一次清算当作风险已出清。";
      else summary+="OI 为 USD 口径，含估值影响；不能单凭这组变化确认新增多头或空头。";
      if (rate?.availability === "ready" && compare(rate.delta,"0") === 1) summary+="同时费率上升，多头成本口径也在提高。";
    }
  }
  if (!summary && current && slots.funding?.availability === "ready") summary=rows.find((r)=>r.id === "window_funding")?.text || "";
  const flow=flowReading(state,compare,scoped);
  if(flow.record) {records.push(flow.record);rows.unshift(flow.row);}
  if(flow.summary) summary=flow.summary;
  return {rows,records,sources:Object.values(slots),summary,status:state.observationsError ? "last_known_error" : current ? "ready" : "last_known",time:end,asOf:b.as_of,
    span:`${utc(start)} 至 ${utc(end)} UTC`};
}

export function flowReading(state,compare,scoped=scopedObservations(state,compare)) {
  const empty={summary:"",record:null},b=scoped?.bundle,p=b?.price,w=b?.flow,r=w?.record,f=r?.fact,m=f?.metadata;
  if(!b || p?.status!=="paired" || p.to_close_ms-p.from_close_ms!==14400000
    || !["ready","stale"].includes(w?.status) || !r?.fact_id
    || w.from_close_ms!==p.from_close_ms || w.to_close_ms!==p.to_close_ms
    || !w.publication_attempt_id?.startsWith("research-attempt:")
    || ![w.observed_at,r.recorded_at,f?.available_at,f?.event_time].every((t)=>Number.isFinite(millis(t)) && millis(t)<=millis(b.as_of))
    || millis(f.available_at)>millis(r.recorded_at) || millis(r.recorded_at)>millis(w.observed_at)
    || f.asset!==state.asset || f.source!=="coinglass" || f.family!=="leverage"
    || f.metric!=="okx_spot_swap_flow_4h" || f.formula_version!=="coinglass-okx-flow-window-v1"
    || f.unit!=="USD_and_base_coin" || f.quality!=="reported"
    || m?.scope!=="OKX_SPOT_USDT_SWAP" || m.interval!=="4h"
    || m.spot_instrument!==`${state.asset}-USDT` || m.swap_instrument!==`${state.asset}-USDT-SWAP`
    || m.oi_unit!==state.asset || m.volume_unit!=="USD"
    || m.coverage!=="provider_reported_closed_bucket"
    || m.cvd_basis!=="window_taker_buy_minus_sell_not_net_capital_flow"
    || m.bar_open_ms!==p.from_close_ms || m.bar_close_ms!==p.to_close_ms || millis(f.event_time)!==p.to_close_ms) return empty;
  const v=f.values;
  if(!["spot_buy_usd","spot_sell_usd","swap_buy_usd","swap_sell_usd","oi_before_coin","oi_after_coin"].every((k)=>[0,1].includes(compare(v?.[k],"0")))
    || ![w.spot_delta_usd,w.swap_delta_usd,w.oi_delta_coin].every((n)=>compare(n,"0")!==null)) return empty;
  const price=compare(p.after_close,p.before_close),spot=compare(v.spot_buy_usd,v.spot_sell_usd),swap=compare(v.swap_buy_usd,v.swap_sell_usd),oi=compare(v.oi_after_coin,v.oi_before_coin);
  if([price,spot,swap,oi].includes(null)) return empty;
  const current=scoped.current && w.status==="ready" && priceView(state,state.asset,"4h")?.status==="ready" && !state.priceReadError;
  const move=(s)=>s>0 ? "上升" : s<0 ? "下降" : "持平";
  const facts=`同一 4H · OKX（CVD 为 USD 差额）：${state.product==="SPOT" ? "现货" : "永续"}价格${move(price)}，现货 CVD ${move(spot)}，合约 CVD ${move(swap)}，永续 OI 币数量${move(oi)}。`;
  let meaning="这组变化尚不足以区分开仓与平仓，不据此指定多空资金身份。",next="继续观察价格是否完成已确认结构的突破与复测。";
  if(price>0 && swap>0 && oi<0) {
    meaning="上涨伴随合约主动买入占优、持仓收缩，与空头回补参与上涨的解释一致；还不能确认新多头趋势。";
    next="下一步看上涨能否延续，以及 OI 是否由收缩转为扩张、价格能否守住结构位。";
  } else if(price<0 && swap<0 && oi>0) {
    meaning="下跌伴随合约主动卖出占优、持仓扩张，符合新增空头主动参与下行的解释；不能据此确认交易者身份。";
    next="下一步看价格是否跌破并反抽受阻，或卖出持续时价格开始企稳。";
  } else if(price>=0 && swap<0 && oi>0) {
    meaning="合约主动卖出、持仓扩张，但价格没有下跌；存在被动买盘吸收主动卖单或对冲的可能，不能直接解读为下跌趋势确认。";
    next="下一步看主动卖出延续后，价格能否守住结构支撑；承接仍需后续价格验证。";
  } else if(price<=0 && swap>0 && oi>0) {
    meaning="合约主动买入、持仓扩张，但价格没有上涨；存在被动卖盘吸收主动买单或对冲的可能，不能直接解读为上涨趋势确认。";
    next="下一步看主动买入延续后，价格能否收复结构阻力。";
  } else if(price>0 && swap>0 && oi>0) {
    meaning="上涨伴随合约主动买入占优和持仓扩张，符合主动买方增仓参与的解释；不能仅凭这一窗认定趋势启动。";
  } else if(price<0 && swap<0 && oi<0) {
    meaning="下跌伴随合约主动卖出占优和持仓收缩，与多头退出参与下跌的解释一致；不能认定卖压已经出清。";
  }
  const relation=spot===1 && swap===1 ? "现货与合约均为主动买入占优。" : spot===-1 && swap===-1 ? "现货与合约均为主动卖出占优。" : spot*swap<0 ? "现货与合约主动成交方向分歧，不视为共同推动。" : "至少一侧主动买卖额相等，尚无双市场同向证据。";
  const text=`${current ? "" : "上次窗口分析："}${facts}${meaning}${relation}${next}${current ? "" : "当前窗口待更新。"}`;
  const values=`窗口 ${utc(p.from_close_ms)} 至 ${utc(p.to_close_ms)} UTC；现货 CVD 变化 ${number(w.spot_delta_usd,2)} USD，合约 CVD 变化 ${number(w.swap_delta_usd,2)} USD；OI 从 ${number(v.oi_before_coin,8)} 至 ${number(v.oi_after_coin,8)} ${state.asset}。CVD 这里指供应商报告的完整闭合桶内主动买额减主动卖额，不是资金净流入；不推断开平仓身份或因果贡献。`;
  return {summary:text,record:r,row:{id:"window_flow",label:"价格、主动成交与持仓联合分析",text:text+" "+values,refs:[r.fact_id,w.publication_attempt_id],time:p.to_close_ms}};
}


export function ethStakingReading(state,compare,executedKnown=false) {
  const view=state.ethStaking,cutoff=Date.parse(state.data?.generated_at),empty={summary:"",rows:[],ids:[]};
  if(state.asset!=="ETH" || view?.asset!=="ETH" || view.schema_version!=="research-eth-staking-state-v1"
    || view.source!=="publicnode" || view.scope!=="asset_chain_background_independent_of_product"
    || view.decision_use!=="staking_stage_context_only_no_direction" || view.actual_withdrawals!=="not_integrated"
    || view.subsequent_transfers!=="not_observed" || !Number.isFinite(cutoff) || !Number.isFinite(Date.parse(view.as_of))
    || Date.parse(view.as_of)>cutoff || !view.publication_attempt_id?.startsWith("research-attempt:")
    || !Array.isArray(view.records) || view.records.length!==2) return empty;
  const records=view.records;
  if(!records.every((r)=>r?.fact_id && r.fact?.asset==="ETH" && r.fact.family==="staking" && r.fact.source==="publicnode"
    && r.fact.unit==="ETH" && r.fact.formula_version==="eth-staking-stages-v1"
    && r.fact.metadata?.scope==="finalized_state_stock_not_4h_flow" && r.fact.metadata.market_direction==="not_inferred"
    && r.fact.metadata.finality==="provider_reported_not_light_client_verified"
    && [r.recorded_at,r.fact.available_at,r.fact.event_time,view.published_at,view.checked_at].every((t)=>Number.isFinite(Date.parse(t)) && Date.parse(t)<=cutoff))) return empty;
  const pending=records.find((r)=>r.fact.metric==="pending_partial_withdrawal_requests"),full=records.find((r)=>r.fact.metric==="full_withdrawal_eligible_balances");
  if(!pending || !full || pending.fact.metadata.state_root!==full.fact.metadata.state_root || pending.fact.event_time!==full.fact.event_time
    || ![pending.fact.values.requested,pending.fact.values.epoch_reached_requested,full.fact.values.execution_nonzero_address,full.fact.values.execution_zero_address,full.fact.values.awaiting_execution_credentials].every((v)=>[0,1].includes(compare(v,"0")))) return empty;
  const old=state.ethStakingError || view.status!=="ready" || Date.parse(view.as_of)!==cutoff || cutoff-Date.parse(full.fact.event_time)>2*3600000;
  const summary=`${old ? "上次质押状态：" : "ETH 供需边界："}退出队列和部分提款申请都不是已发生卖出；${executedKnown ? "已执行提款的独立窗口另列，交易所去向与卖出仍缺证据" : "已核验协议等待状态，实际到账与交易所去向仍缺证据"}，不能据此给当前空头条件加确认。${old ? "本次状态待更新。" : ""}`;
  const detail=`部分申请 ${number(pending.fact.values.requested,4)} ETH，具备执行层非零收款地址凭证的可提款余额 ${number(full.fact.values.execution_nonzero_address,4)} ETH；等待补充执行层凭证的余额 ${number(full.fact.values.awaiting_execution_credentials,4)} ETH 单列。协议状态不等于已到账，申请额不保证按原额支付；这些余额不与日度队列或 4H 流量相加，也不抵消结构失效。`;
  const ids=[...records.map((r)=>r.fact_id),view.publication_attempt_id];
  return {summary,ids,signal:{availability:old ? "stale" : "current",state:"protocol_waiting_stages",sale:"not_observed"},rows:[{id:"eth_staking_stages",label:"退出、可提款与卖出分开核验",text:summary+" "+detail,refs:ids,time:full.fact.event_time}]};
}

function withdrawalGwei(value) {
  if(typeof value!=="string" || value.length>160) return null;
  const m=/^(\d+)(?:\.(\d+))?(?:[eE]([+-]?\d{1,3}))?$/.exec(value);
  if(!m) return null;
  const power=Number(m[3]||0)-(m[2]||"").length+9;
  if(Math.abs(power)>160) return null;
  const coefficient=BigInt(m[1]+(m[2]||""));
  if(power>=0) return coefficient*10n**BigInt(power);
  const scale=10n**BigInt(-power);
  return coefficient%scale===0n ? coefficient/scale : null;
}

export function withdrawalETH(value) {
  const units=withdrawalGwei(value);
  if(units===null) return "—";
  const whole=(units/1000000000n).toString().replace(/\B(?=(\d{3})+(?!\d))/g,",");
  return `${whole}.${(units%1000000000n).toString().padStart(9,"0")}`;
}

export function ethWithdrawalReading(state) {
  const view=state.ethWithdrawals,cutoff=Date.parse(state.data?.generated_at),empty={summary:"",rows:[],ids:[],hasEvidence:false};
  if(state.asset!=="ETH" || view?.asset!=="ETH" || view.schema_version!=="research-eth-withdrawals-v1"
    || view.source!=="publicnode_blockscout" || view.scope!=="asset_chain_background_independent_of_product"
    || view.decision_use!=="execution_credit_context_only_no_direction" || view.subsequent_transfers!=="not_observed"
    || !Number.isFinite(cutoff) || !Number.isFinite(Date.parse(view.as_of)) || Date.parse(view.as_of)>cutoff
    || !view.publication_attempt_id?.startsWith("research-attempt:") || !Array.isArray(view.records) || view.records.length!==1) return empty;
  const record=view.records[0],fact=record?.fact,m=fact?.metadata;
  if(!record?.fact_id || fact?.asset!=="ETH" || fact.family!=="staking" || fact.metric!=="actual_withdrawals_4h"
    || fact.source!=="publicnode_blockscout" || fact.unit!=="ETH" || fact.quality!=="reported" || fact.formula_version!=="eth-withdrawal-commitments-v1"
    || m?.scope!=="complete_closed_4h_withdrawals" || m.integrity!=="execution_header_keccak_and_withdrawal_trie_verified"
    || m.finality!=="provider_reported_not_light_client_verified" || m.amount_basis!=="rewards_and_principal_not_separated"
    || m.market_direction!=="not_inferred" || m.exchange_destination!=="not_observed" || m.sale!=="not_observed"
    || ![record.recorded_at,fact.event_time,fact.available_at,view.published_at,view.checked_at,view.target_window_end].every((t)=>Number.isFinite(Date.parse(t)) && Date.parse(t)<=cutoff)) return empty;
  const start=Date.parse(m.window_start),end=Date.parse(m.window_end);
  const total=withdrawalGwei(fact.values?.total),zero=withdrawalGwei(fact.values?.zero_address),nonzero=withdrawalGwei(fact.values?.nonzero_address);
  if(!Number.isFinite(start) || end-start!==14400000 || end%14400000!==0 || end!==Date.parse(fact.event_time)
    || [total,zero,nonzero].includes(null) || total!==zero+nonzero
    || !Number.isSafeInteger(m.block_count) || m.block_count<0 || m.block_count>1200
    || !Number.isSafeInteger(m.withdrawal_count) || m.withdrawal_count<0 || m.withdrawal_count>16*m.block_count
    || total>BigInt(m.withdrawal_count)*(2n**64n-1n) || m.withdrawal_count===0 && total!==0n) return empty;
  const old=state.ethWithdrawalsError || view.status!=="ready" || Date.parse(view.as_of)!==cutoff || end<Date.parse(view.target_window_end);
  const summary=`${old ? "上次已核验提款窗：" : "ETH 已执行提款："}${withdrawalETH(fact.values.total)} ETH，含奖励与本金；申请、可提款余额与已执行量分开看。提款记录尚不能证明交易所流入或卖出，不能据此增加空头确认。${old ? "最新窗口待更新。" : ""}`;
  const ids=[record.fact_id,view.publication_attempt_id];
  return {summary,ids,hasEvidence:true,signal:{availability:old ? "stale" : "current",state:total===0n ? "zero_window" : "executed_withdrawals",windowEnd:end,sale:"not_observed"},rows:[{id:"eth_executed_withdrawals",label:"已执行提款与卖出分开核验",text:`${summary} 窗口 ${utc(start)} 至 ${utc(end)} UTC，${m.block_count} 个区块、${m.withdrawal_count} 条记录；头哈希和提款根已重算，最终性仍由节点报告。`,refs:ids,time:end}]};
}
