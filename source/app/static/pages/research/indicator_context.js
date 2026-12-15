// Strength and volume-price descriptions, not extra directional votes.
// KDJ/CCI remain folded context because they overlap price momentum already read.
export const INDICATOR_CONTEXT_VERSION="research-indicator-context-classification-v1";
const unknown="unknown";
const fields={adxZone:["weak","developing","strong"],adxChange:["rising","falling","unchanged"],
  diSide:["up","down","equal"],diMotion:["crossed_up","crossed_down","equalized","held"],
  vwap50Position:["above","at","below","zero_volume"],vwap100Position:["above","at","below","zero_volume"],
  vwap50Motion:["rising","falling","unchanged"],vwap100Motion:["rising","falling","unchanged"],
  obvBalance:["up_volume","down_volume","balanced","zero_volume"],obvPrice5:["rising","falling","unchanged"],
  kdjBand:["low","high","middle","flat_range"],kdRelation:["above","below","equal"],jRange:["below_zero","inside","above_hundred"],
  cciZone:["low","lower","zero","upper","high","flat_typical_price"]};
const empty=()=>Object.fromEntries(Object.keys(fields).map((key)=>[key,unknown]));
const normalize=(s)=>Object.fromEntries(Object.entries(fields).map(([key,values])=>[key,values.includes(s?.[key]) ? s[key] : unknown]));
const known=(s)=>Object.values(s).some((v)=>v!==unknown);
const clock=(v)=>typeof v === "string" && /(?:Z|[+-]\d{2}:\d{2})$/.test(v) ? Date.parse(v) : NaN;
const exact=(v,cmp)=>typeof v === "string" && cmp(v,v)===0;
const motion=(a,b,cmp)=>({"1":"rising","-1":"falling","0":"unchanged"})[String(cmp(a,b))] || unknown;
const nonnegative=(v,cmp)=>exact(v,cmp) && [0,1].includes(cmp(v,"0"));
const bounded=(v,cmp)=>nonnegative(v,cmp) && [-1,0].includes(cmp(v,"100"));

function sample(frame,analysis,cmp) {
  const n=frame?.closed_bars,c=frame?.current;
  if (frame?.status!=="ready" || !Number.isSafeInteger(n) || n<1 || n>5000
    || c?.closed_bars!==n || c.event_time_ms!==analysis.event_time_ms) return empty();
  const duration=frame.series.timeframe === "4h" ? 14400000 : 86400000;
  const p=frame.previous?.closed_bars===n-1 && frame.previous.event_time_ms===c.event_time_ms-duration ? frame.previous : null;
  const result=empty(),d=c.dmi,old=p?.dmi;
  if (n>=15 && d?.status === "ready" && [d.plus_di,d.minus_di,d.dx].every((v)=>bounded(v,cmp))) {
    result.diSide=({"1":"up","-1":"down","0":"equal"})[String(cmp(d.plus_di,d.minus_di))] || unknown;
    if (n>=28 && d.adx_status === "ready" && bounded(d.adx,cmp)) {
      result.adxZone=cmp(d.adx,"20")<0 ? "weak" : cmp(d.adx,"25")<0 ? "developing" : "strong";
      if (n>28 && old?.status === "ready" && old.adx_status === "ready" && bounded(old.adx,cmp)) result.adxChange=motion(d.adx,old.adx,cmp);
    }
    if(n>15 && old?.status === "ready" && [old.plus_di,old.minus_di].every((v)=>bounded(v,cmp))) {
      const before=cmp(old.plus_di,old.minus_di),after=cmp(d.plus_di,d.minus_di);
      result.diMotion=after===before ? "held" : after===0 ? "equalized" : after>0 ? "crossed_up" : "crossed_down";
    }
  }
  for(const window of [50,100]) {
    const key=`vwap${window}`,v=c[key],prior=p?.[key];
    if(n<window || v?.window!==window) continue;
    if(v.status === "zero_volume" && v.value==null && cmp(v.volume_sum,"0")===0) {result[`${key}Position`]="zero_volume";continue;}
    if(v.status!=="ready" || !exact(v.value,cmp) || cmp(v.value,"0")!==1 || cmp(v.volume_sum,"0")!==1) continue;
    result[`${key}Position`]=({"1":"above","-1":"below","0":"at"})[String(cmp(analysis.close,v.value))] || unknown;
    if(n>window && prior?.window===window && prior.status === "ready" && exact(prior.value,cmp)
      && cmp(prior.value,"0")===1 && cmp(prior.volume_sum,"0")===1) result[`${key}Motion`]=motion(v.value,prior.value,cmp);
  }
  const obv=c.obv;
  if(n>=6 && obv && exact(obv.price_change5,cmp)) {
    if(obv.status === "zero_volume" && obv.ratio5==null && cmp(obv.volume_sum5,"0")===0 && cmp(obv.delta5,"0")===0) result.obvBalance="zero_volume";
    else if(obv.status === "ready" && nonnegative(obv.volume_sum5,cmp) && cmp(obv.volume_sum5,"0")===1
      && exact(obv.ratio5,cmp) && cmp(obv.ratio5,"-1")>=0 && cmp(obv.ratio5,"1")<=0
      && cmp(obv.delta5,"0")===cmp(obv.ratio5,"0")) result.obvBalance=({"1":"up_volume","-1":"down_volume","0":"balanced"})[String(cmp(obv.ratio5,"0"))] || unknown;
    if(result.obvBalance!==unknown) result.obvPrice5=motion(obv.price_change5,"0",cmp);
  }
  const k=c.kdj;
  if(n>=9 && k?.status === "flat_range" && [k.k,k.d,k.j,k.rsv].every((v)=>v==null)) result.kdjBand="flat_range";
  if(n>=9 && k?.status === "ready" && [k.k,k.d,k.rsv].every((v)=>bounded(v,cmp)) && exact(k.j,cmp)) {
    result.kdjBand=cmp(k.k,"20")<=0 && cmp(k.d,"20")<=0 ? "low" : cmp(k.k,"80")>=0 && cmp(k.d,"80")>=0 ? "high" : "middle";
    result.kdRelation=({"1":"above","-1":"below","0":"equal"})[String(cmp(k.k,k.d))];
    result.jRange=cmp(k.j,"0")<0 ? "below_zero" : cmp(k.j,"100")>0 ? "above_hundred" : "inside";
  }
  const cci=c.cci;
  if(n>=20 && cci?.status === "flat_typical_price" && cci.value==null) result.cciZone="flat_typical_price";
  if(n>=20 && cci?.status === "ready" && exact(cci.value,cmp)) result.cciZone=cmp(cci.value,"-100")<=0 ? "low"
    : cmp(cci.value,"100")>=0 ? "high" : cmp(cci.value,"0")<0 ? "lower" : cmp(cci.value,"0")>0 ? "upper" : "zero";
  return result;
}

function matches(frame,view,cutoff) {
  const s=view?.snapshot,a=s?.analysis;
  return frame && a && view.status === "ready" && ["crypto-price-v2","crypto-price-v3"].includes(a.formula_version)
    && a.quality === "closed_candles" && !a.gaps?.length
    && ["provider","asset","quote","product","timeframe","bar_timezone"].every((k)=>frame.series?.[k]===view.series?.[k])
    && frame.snapshot_id===s.snapshot_id && frame.input_hash===a.input_hash && frame.first_open_ms===a.first_open_ms
    && frame.event_time_ms===a.event_time_ms && frame.closed_bars===a.closed_bars
    && clock(frame.source_available_at)===clock(a.available_at) && clock(frame.source_published_at)===clock(s.published_at)
    && Number.isFinite(clock(frame.source_available_at)) && Number.isFinite(clock(frame.source_published_at))
    && Math.max(clock(frame.source_available_at),clock(frame.source_published_at),a.event_time_ms)<=cutoff;
}

export function buildIndicatorContextInput(state,compare,scoped) {
  const blank={availability:"missing",fourHour:empty(),daily:empty(),references:[]};
  const bundle=state.observations,m=bundle?.indicator_context,cutoff=clock(state.data?.generated_at);
  if(!scoped?.current || scoped.bundle!==bundle || state.observationsError || state.priceReadError
    || !Number.isFinite(cutoff) || clock(bundle?.as_of)!==cutoff || clock(m?.as_of)!==cutoff
    || m.schema_version!=="research-indicator-context-v1" || m.formula_version!=="crypto-indicator-context-v1"
    || m.precision_digits!==64 || m.working_precision_digits!==416 || m.rounding!=="ROUND_HALF_EVEN" || m.vwap_basis!=="rolling_hlc3_raw_volume"
    || m.initialization!=="dmi14_pairs_adx14_valid_kdj50_partial_rsv50_obv_zero"
    || m.volume_unit!==(state.product === "SWAP" ? "contracts" : "base_asset")) return blank;
  const view=(tf)=>state.data?.prices?.find((v)=>v.series?.asset===state.asset && v.series?.product===state.product && v.series?.timeframe===tf);
  const four=view("4h"),day=view("1d");
  if(m.four_hour?.snapshot_id!==bundle.snapshot_id || m.four_hour.input_hash!==bundle.input_hash
    || m.four_hour.event_time_ms!==bundle.price?.to_close_ms || !matches(m.four_hour,four,cutoff)) return blank;
  const fourHour=sample(m.four_hour,four.snapshot.analysis,compare);
  const daily=m.daily_status === "projected" && m.daily_snapshot_id===day?.snapshot?.snapshot_id
    && m.daily?.event_time_ms<=m.four_hour.event_time_ms && matches(m.daily,day,cutoff) ? sample(m.daily,day.snapshot.analysis,compare) : empty();
  return {availability:"current",fourHour,daily,references:[...(known(fourHour) ? [four.snapshot.snapshot_id] : []),...(known(daily) ? [day.snapshot.snapshot_id] : [])]};
}

const labels={adxZone:{weak:"低于20",developing:"20至25之间",strong:"不低于25"},
  adxChange:{rising:"上升",falling:"下降",unchanged:"未变"},diSide:{up:"正向DI高于负向DI",down:"负向DI高于正向DI",equal:"正负DI相同"},
  diMotion:{crossed_up:"正向DI转到上方",crossed_down:"负向DI转到上方",equalized:"正负DI变为相同",held:"侧别未变"},
  vwap50Position:{above:"高于滚动50根VWAP",at:"位于滚动50根VWAP",below:"低于滚动50根VWAP",zero_volume:"50根总量为零、均价未定义"},
  vwap100Position:{above:"高于滚动100根VWAP",at:"位于滚动100根VWAP",below:"低于滚动100根VWAP",zero_volume:"100根总量为零、均价未定义"},
  obvBalance:{up_volume:"上涨收盘根的量较多",down_volume:"下跌收盘根的量较多",balanced:"上涨与下跌收盘根的量相同",zero_volume:"5根总量为零"},
  obvPrice5:{rising:"上涨",falling:"下跌",unchanged:"未变"},
  kdjBand:{low:"K与D均不高于20",high:"K与D均不低于80",middle:"K/D未同时进入高低区间",flat_range:"9根价格区间为零、读数不作中性解释"},
  kdRelation:{above:"K在D上方",below:"K在D下方",equal:"K与D相同"},jRange:{below_zero:"J低于零",inside:"J在零至100内",above_hundred:"J高于100"},
  cciZone:{low:"不高于负100",lower:"负100至零之间",zero:"为零",upper:"零至100之间",high:"不低于100",flat_typical_price:"典型价无偏差、读数未定义"}};
labels.vwap50Motion=labels.vwap100Motion=labels.adxChange;
function summary(s,label) {
  const rows=[];
  if(labels.adxZone[s.adxZone]) rows.push(`ADX${labels.adxZone[s.adxZone]}${labels.adxChange[s.adxChange] ? `且${labels.adxChange[s.adxChange]}` : ""}`);
  if(labels.diSide[s.diSide]) rows.push(labels.diSide[s.diSide]);
  if(labels.vwap50Position[s.vwap50Position]) rows.push(`收盘${labels.vwap50Position[s.vwap50Position]}`);
  if(labels.vwap100Position[s.vwap100Position]) rows.push(`收盘${labels.vwap100Position[s.vwap100Position]}`);
  if(labels.obvBalance[s.obvBalance]) rows.push(`近5根${labels.obvBalance[s.obvBalance]}，收盘${labels.obvPrice5[s.obvPrice5] || "变化未知"}`);
  if(labels.kdjBand[s.kdjBand]) rows.push(`KDJ：${labels.kdjBand[s.kdjBand]}${labels.jRange[s.jRange] ? `，${labels.jRange[s.jRange]}` : ""}`);
  if(labels.cciZone[s.cciZone]) rows.push(`CCI${labels.cciZone[s.cciZone]}`);
  return rows.length ? `${label}：${rows.join("；")}。` : "";
}
export function classifyIndicatorContext(input) {
  const valid=input?.availability === "current",fourHour=valid ? normalize(input.fourHour) : empty(),daily=valid ? normalize(input.daily) : empty();
  return {version:INDICATOR_CONTEXT_VERSION,state:known(fourHour) || known(daily) ? "observed" : unknown,fourHour,daily,
    summary:[summary(fourHour,"4H"),summary(daily,"日线")].filter(Boolean).join(" ")};
}

export function indicatorContextConsequences(context,situation) {
  const result={conflicts:[],alternatives:[]};
  if(context?.state!=="observed" || ["structure_conflict","setup_invalidated","trend_structure_challenged"].includes(situation.id)) return result;
  const c=context.fourHour,trend=situation.groups?.trend?.fourHour;
  if(["up","down"].includes(trend) && ["up","down"].includes(c.diSide) && trend!==c.diSide) result.conflicts.push("4H排列方向与正负DI侧别相反；先核验结构能否保持，不把趋势强度读数当作新的方向确认。");
  else if(["up","down"].includes(trend) && c.adxZone === "weak") result.alternatives.push("4H已有方向排列，但ADX低于20，单向运动强度读数尚弱；排列存在与趋势强度分开核验，不能据此认定已经反转。");
  else if(c.adxZone === "strong" && c.adxChange === "falling") result.alternatives.push("ADX仍不低于25但正在下降，强度水平与本根变化不同；不把强度回落直接解释为反转。");
  if(trend === "up" && c.vwap50Position === "below" && c.vwap100Position === "below"
    || trend === "down" && c.vwap50Position === "above" && c.vwap100Position === "above") result.alternatives.push("4H收盘已处于两条滚动量价均值的排列反侧，量价位置与趋势背景分离；这是HLC3加权参考，不是实际持仓成本或新的趋势票。");
  if(c.obvPrice5 === "rising" && c.obvBalance === "down_volume" || c.obvPrice5 === "falling" && c.obvBalance === "up_volume") result.alternatives.push("近5根价格净变化与收盘方向量相反，量价代理未配合；OBV不识别主动买卖，不能覆盖同窗现货/合约主动成交证据。");
  return result;
}

export function describeIndicatorContextChange(before,after,label,changed) {
  const names={adxZone:"ADX区间",adxChange:"ADX变化",diSide:"DI侧别",diMotion:"DI交叉状态",
    vwap50Position:"50根量价位置",vwap100Position:"100根量价位置",vwap50Motion:"50根量价均值变化",vwap100Motion:"100根量价均值变化",
    obvBalance:"5根收盘方向量",obvPrice5:"5根价格变化",kdjBand:"KDJ区间",kdRelation:"K/D关系",jRange:"J范围",cciZone:"CCI区间"};
  const rows=changed.filter((k)=>labels[k]?.[before?.[k]] && labels[k]?.[after?.[k]])
    .map((k)=>`${names[k]}由${labels[k][before[k]]}变为${labels[k][after[k]]}`);
  return `${label}：${rows.slice(0,2).join("；") || "可比分类改变"}。均为同源价格/量的背景，具体触发与失效继续由原结构核验。`;
}
