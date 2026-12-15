// Publication-bound RSI/MACD/BOLL descriptions. No fetching, scoring, execution
// authority, or independent directional votes from these price-derived series.
export const MOMENTUM_VERSION="research-momentum-classification-v1";
const unknown="unknown";
const fields={rsiZone:["low","lower","middle","upper","high","flat_undefined"],
  rsiChange:["rising","falling","unchanged","undefined_flat"],
  macdLine:["positive","negative","zero"],macdHistogram:["positive","negative","zero"],
  macdMotion:["expanding","contracting","unchanged","crossed_positive","crossed_negative",
    "turned_positive","turned_negative","returned_zero","zero_unchanged"],
  bollPosition:["above_upper","at_upper","upper_half","at_middle","lower_half","at_lower","below_lower","degenerate"],
  bandwidthMotion:["expanding","contracting","unchanged","expanding_from_zero","contracting_to_zero"]};
const empty=()=>Object.fromEntries(Object.keys(fields).map((key)=>[key,unknown]));
const clock=(value)=>typeof value === "string" && /(?:Z|[+-]\d{2}:\d{2})$/.test(value) ? Date.parse(value) : NaN;
const sign=(value,compare)=>({"1":"positive","-1":"negative","0":"zero"})[String(compare(value,"0"))] || unknown;
const normalize=(sample)=>Object.fromEntries(Object.entries(fields).map(([key,values])=>[key,values.includes(sample?.[key]) ? sample[key] : unknown]));
const known=(sample)=>Object.values(sample).some((value)=>value !== unknown);
const safeNumber=(value,compare)=>typeof value === "string" && compare(value,value) === 0;

function rsi(point,count,compare) {
  const value=point?.rsi;
  if (count<15 || !value) return null;
  if (value.status === "flat_undefined" && value.value == null) return {zone:"flat_undefined",value:null};
  if (value.status !== "ready" || !safeNumber(value.value,compare)
    || compare(value.value,"0")<0 || compare(value.value,"100")>0) return null;
  // Preserve the existing reference page's 30/45/60/75 zones. These are
  // descriptive bins, not calibrated entry or reversal thresholds.
  const zone=compare(value.value,"30")<=0 ? "low" : compare(value.value,"45")<=0 ? "lower"
    : compare(value.value,"75")>=0 ? "high" : compare(value.value,"60")>=0 ? "upper" : "middle";
  return {zone,value:value.value};
}

function macd(point,count,compare) {
  const value=point?.macd;
  if (count<34 || value?.status !== "ready" || ![value.line,value.signal,value.histogram].every((v)=>safeNumber(v,compare))) return null;
  if (compare(value.line,value.signal) !== compare(value.histogram,"0")) return null;
  return {line:sign(value.line,compare),histogram:sign(value.histogram,compare),value:value.histogram};
}

function bollinger(point,count,close,compare) {
  const value=point?.bollinger;
  if (count<20 || ![value?.lower,value?.middle,value?.upper,value?.bandwidth].every((v)=>safeNumber(v,compare))
    || compare(value.middle,"0")!==1 || compare(value.bandwidth,"0")<0
    || compare(value.lower,value.middle)>0 || compare(value.middle,value.upper)>0) return null;
  if (value.status === "degenerate_band") {
    return compare(value.lower,value.upper) === 0 && compare(value.bandwidth,"0") === 0
      && value.percent_b == null && compare(close,value.middle) === 0 ? {position:"degenerate",width:"0"} : null;
  }
  if (value.status !== "ready" || !safeNumber(value.percent_b,compare) || compare(value.upper,value.lower)!==1
    || compare(value.bandwidth,"0")!==1) return null;
  const hi=compare(close,value.upper),lo=compare(close,value.lower),mid=compare(close,value.middle);
  if ([hi,lo,mid].some((v)=>v == null)) return null;
  return {position:hi>0 ? "above_upper" : hi === 0 ? "at_upper" : lo<0 ? "below_lower" : lo === 0 ? "at_lower"
    : mid>0 ? "upper_half" : mid<0 ? "lower_half" : "at_middle",width:value.bandwidth};
}

function sample(frame,analysis,compare) {
  const current=frame?.current,n=frame?.closed_bars;
  if (frame?.status !== "ready" || !Number.isSafeInteger(n) || n<1 || n>5000
    || current?.closed_bars!==n || current.event_time_ms!==analysis.event_time_ms) return empty();
  const duration=frame.series.timeframe === "4h" ? 14400000 : 86400000;
  const previous=frame.previous?.closed_bars === n-1 && frame.previous.event_time_ms === current.event_time_ms-duration ? frame.previous : null;
  const r=rsi(current,n,compare),pr=previous ? rsi(previous,n-1,compare) : null;
  const m=macd(current,n,compare),pm=previous ? macd(previous,n-1,compare) : null;
  const b=bollinger(current,n,analysis.close,compare);
  // Previous band position is not needed to compare widths, and its close is
  // deliberately not borrowed from the current candle.
  const oldBand=previous?.bollinger;
  const oldWidth=n>20 && oldBand && ["ready","degenerate_band"].includes(oldBand.status)
    && [oldBand.lower,oldBand.middle,oldBand.upper,oldBand.bandwidth].every((v)=>safeNumber(v,compare))
    && compare(oldBand.middle,"0")===1 && compare(oldBand.bandwidth,"0")>=0
    && compare(oldBand.lower,oldBand.middle)<=0 && compare(oldBand.middle,oldBand.upper)<=0
    && (oldBand.status === "degenerate_band" ? compare(oldBand.lower,oldBand.upper)===0 && compare(oldBand.bandwidth,"0")===0 && oldBand.percent_b==null
      : compare(oldBand.upper,oldBand.lower)===1 && compare(oldBand.bandwidth,"0")===1 && safeNumber(oldBand.percent_b,compare)) ? oldBand.bandwidth : null;
  const result=empty();
  if (r) {
    result.rsiZone=r.zone;
    if (pr) result.rsiChange=r.value == null || pr.value == null ? "undefined_flat"
      : ({"1":"rising","-1":"falling","0":"unchanged"})[String(compare(r.value,pr.value))] || unknown;
  }
  if (m) {
    result.macdLine=m.line;result.macdHistogram=m.histogram;
    if (pm) {
      const delta=compare(m.value,pm.value);
      result.macdMotion=m.histogram === "zero" ? (pm.histogram === "zero" ? "zero_unchanged" : "returned_zero")
        : m.histogram !== pm.histogram ? (pm.histogram === "zero" ? `turned_${m.histogram}` : `crossed_${m.histogram}`)
          : delta === 0 ? "unchanged" : (m.histogram === "positive" ? delta>0 : delta<0) ? "expanding" : "contracting";
    }
  }
  if (b) {
    result.bollPosition=b.position;
    if (oldWidth != null) {
      const delta=compare(b.width,oldWidth);
      result.bandwidthMotion=delta === 0 ? "unchanged" : compare(oldWidth,"0") === 0 ? "expanding_from_zero"
        : compare(b.width,"0") === 0 ? "contracting_to_zero" : delta>0 ? "expanding" : "contracting";
    }
  }
  return result;
}

function matchesFrame(frame,view,cutoff) {
  const snapshot=view?.snapshot,a=snapshot?.analysis;
  if (!frame || !a || view.status !== "ready" || !["crypto-price-v2","crypto-price-v3"].includes(a.formula_version)
    || a.quality !== "closed_candles" || a.gaps?.length) return false;
  return ["provider","asset","quote","product","timeframe","bar_timezone"].every((key)=>frame.series?.[key]===view.series?.[key])
    && frame.snapshot_id===snapshot.snapshot_id && frame.input_hash===a.input_hash
    && frame.first_open_ms===a.first_open_ms && frame.event_time_ms===a.event_time_ms && frame.closed_bars===a.closed_bars
    && clock(frame.source_available_at)===clock(a.available_at) && clock(frame.source_published_at)===clock(snapshot.published_at)
    && Number.isFinite(clock(frame.source_available_at)) && Number.isFinite(clock(frame.source_published_at))
    && Math.max(clock(frame.source_available_at),clock(frame.source_published_at),a.event_time_ms)<=cutoff;
}

export function buildMomentumInput(state,compare,scoped) {
  const blank={availability:"missing",fourHour:empty(),daily:empty(),priceChange:unknown,references:[]};
  const bundle=state.observations,m=bundle?.momentum;
  const cutoff=clock(state.data?.generated_at);
  if (!scoped?.current || scoped.bundle !== bundle || state.observationsError || state.priceReadError
    || !Number.isFinite(cutoff) || clock(bundle?.as_of)!==cutoff || clock(m?.as_of)!==cutoff
    || m.schema_version!=="research-momentum-inputs-v1" || m.formula_version!=="crypto-momentum-v1"
    || m.precision_digits!==64 || m.rounding!=="ROUND_HALF_EVEN"
    || m.initialization!=="rsi_sma14_macd_first_close_boll_population") return blank;
  const view=(timeframe)=>state.data?.prices?.find((p)=>p.series?.asset===state.asset && p.series?.product===state.product && p.series?.timeframe===timeframe);
  const four=view("4h"),day=view("1d");
  if (m.four_hour?.snapshot_id!==bundle.snapshot_id || m.four_hour.input_hash!==bundle.input_hash
    || m.four_hour.event_time_ms!==bundle.price?.to_close_ms || !matchesFrame(m.four_hour,four,cutoff)) return blank;
  const fourHour=sample(m.four_hour,four.snapshot.analysis,compare);
  const daily=m.daily_status === "projected" && m.daily_snapshot_id===day?.snapshot?.snapshot_id
    && m.daily?.event_time_ms<=m.four_hour.event_time_ms && matchesFrame(m.daily,day,cutoff) ? sample(m.daily,day.snapshot.analysis,compare) : empty();
  const references=[...(known(fourHour) ? [four.snapshot.snapshot_id] : []),...(known(daily) ? [day.snapshot.snapshot_id] : [])];
  const price=bundle.price;
  return {availability:"current",fourHour,daily,references,
    priceChange:price?.status === "paired" ? ({"1":"up","-1":"down","0":"flat"})[String(compare(price.after_close,price.before_close))] || unknown : unknown};
}

const rsiLabels={low:"低区间（不高于30）",lower:"偏低区间（30至45）",middle:"中段（45至60）",upper:"偏高区间（60至75）",high:"高区间（不低于75）",flat_undefined:"平盘段未定义"};
const motionLabels={expanding:"扩大",contracting:"收缩",unchanged:"未变",crossed_positive:"由负转正",crossed_negative:"由正转负",turned_positive:"从零转正",turned_negative:"从零转负",returned_zero:"回到零",zero_unchanged:"保持为零"};
const bandLabels={above_upper:"上轨外",at_upper:"上轨",upper_half:"上半带",at_middle:"中轨",lower_half:"下半带",at_lower:"下轨",below_lower:"下轨外",degenerate:"收盘价零带宽"};
const widthLabels={expanding:"扩大",contracting:"收缩",unchanged:"未变",expanding_from_zero:"由零扩大",contracting_to_zero:"收缩至零"};

export function describeMomentumChange(before,after,label,changed) {
  const axis={positive:"正",negative:"负",zero:"零"};
  const maps={macdLine:["MACD零轴位置",axis],macdHistogram:["MACD柱",axis],macdMotion:["MACD柱变化",motionLabels],
    rsiZone:["RSI区间",rsiLabels],rsiChange:["RSI变化",{rising:"上升",falling:"下降",unchanged:"未变",undefined_flat:"平盘段无可比差值"}],
    bollPosition:["BOLL位置",bandLabels],bandwidthMotion:["BOLL带宽变化",widthLabels]};
  const rows=[];
  for(const [key,[name,values]]of Object.entries(maps)) {
    if(changed.includes(key) && values[before?.[key]] && values[after?.[key]]) rows.push(`${name}由${values[before[key]]}变为${values[after[key]]}`);
  }
  return `${label}：${rows.slice(0,2).join("；") || "已知分类发生改变"}。这些仍是价格衍生信息，下一步以原结构触发和失效为准。`;
}

function summary(sample,label) {
  const rows=[];
  if (rsiLabels[sample.rsiZone]) rows.push(sample.rsiZone === "flat_undefined" ? "RSI在平盘段未定义" : `RSI处于${rsiLabels[sample.rsiZone]}`);
  if (sample.macdLine!==unknown && sample.macdHistogram!==unknown) rows.push(`MACD${({positive:"正轴",negative:"负轴",zero:"零轴"})[sample.macdLine]}，${({positive:"正柱",negative:"负柱",zero:"柱值为零"})[sample.macdHistogram]}${motionLabels[sample.macdMotion] || "（前值尚未对照）"}`);
  if (bandLabels[sample.bollPosition]) rows.push(`BOLL${bandLabels[sample.bollPosition]}，带宽${widthLabels[sample.bandwidthMotion] || "变化待对照"}`);
  return rows.length ? `${label}：${rows.join("；")}。` : "";
}

export function classifyMomentum(input) {
  const current=input?.availability === "current";
  const fourHour=current ? normalize(input.fourHour) : empty(),daily=current ? normalize(input.daily) : empty();
  return {version:MOMENTUM_VERSION,state:known(fourHour) || known(daily) ? "observed" : unknown,fourHour,daily,
    priceChange:["up","down","flat"].includes(input?.priceChange) && current ? input.priceChange : unknown,
    summary:[summary(fourHour,"4H"),summary(daily,"日线")].filter(Boolean).join(" ")};
}

export function momentumConsequences(momentum,situation) {
  const result={conflicts:[],alternatives:[]};
  if (momentum?.state!=="observed" || ["structure_conflict","setup_invalidated","trend_structure_challenged"].includes(situation.id)) return result;
  const m=momentum.fourHour,trend=situation.groups?.trend;
  if (trend?.fourHour === "up" && m.macdLine === "negative") result.conflicts.push("4H趋势组偏多，但MACD仍在负轴；当前动量与排列背景不一致，继续核验结构能否保持。");
  if (trend?.fourHour === "down" && m.macdLine === "positive") result.conflicts.push("4H趋势组偏空，但MACD仍在正轴；当前动量与排列背景不一致，继续核验结构能否保持。");
  const priceText=({up:"本根价格上行；",down:"本根价格下行；",flat:"本根收盘与前根相同；"})[momentum.priceChange] || "";
  if (m.macdLine === "negative" && m.macdHistogram === "positive") {
    const stage=m.macdMotion === "contracting" ? "正柱收缩，符合负轴内修复放缓的解释"
      : m.macdMotion === "expanding" ? "正柱扩大，符合负轴内修复推进的解释"
        : ["crossed_positive","turned_positive"].includes(m.macdMotion) ? "柱刚转正，出现负轴内修复迹象"
          : m.macdMotion === "unchanged" ? "正柱未变，修复尚未出现新的柱状推进" : "当前为正柱，前后变化尚待核验";
    result.alternatives.push(`${priceText}MACD仍在负轴，${stage}；修复不等于原趋势已经反转。`);
  }
  if (m.macdLine === "positive" && m.macdHistogram === "negative") {
    const stage=m.macdMotion === "contracting" ? "负柱收缩，符合正轴内回落动量缓和的解释"
      : m.macdMotion === "expanding" ? "负柱扩大，符合正轴内回落动量增加的解释"
        : ["crossed_negative","turned_negative"].includes(m.macdMotion) ? "柱刚转负，出现正轴内回落迹象"
          : m.macdMotion === "unchanged" ? "负柱未变，回落尚未出现新的柱状推进" : "当前为负柱，前后变化尚待核验";
    result.alternatives.push(`${priceText}MACD仍在正轴，${stage}；回落不等于原趋势已经反转。`);
  }
  if (m.rsiZone === "low" && m.macdHistogram === "negative" && m.macdMotion === "expanding") result.alternatives.push("RSI在低区间，负柱仍在扩大；低读数尚未伴随柱状动量修复，不能单凭低位认定见底。");
  if (m.rsiZone === "high" && m.macdHistogram === "positive" && m.macdMotion === "expanding") result.alternatives.push("RSI在高区间，正柱仍在扩大；高读数可以伴随趋势延伸，不能单凭高位认定见顶。");
  if (["above_upper","below_lower"].includes(m.bollPosition) && ["expanding","expanding_from_zero"].includes(m.bandwidthMotion)) result.alternatives.push(`收盘位于BOLL${m.bollPosition === "above_upper" ? "上" : "下"}轨外且带宽扩大，符合波动扩展；能否延续仍看收盘突破与复测。`);
  if (["contracting","contracting_to_zero"].includes(m.bandwidthMotion)) result.alternatives.push("BOLL带宽收缩描述的是收盘价波动变化，不能据此认定已经形成箱体或收敛三角形。");
  return result;
}
