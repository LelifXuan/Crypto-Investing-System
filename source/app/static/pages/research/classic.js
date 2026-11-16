// Canonical, immutable-price geometry. No fetching or independent direction vote.
export const CLASSIC_READING_VERSION="research-classic-classification-v1";
const stamp=(v)=>typeof v === "string" ? Date.parse(v) : NaN;
const price=(v)=>Number(v).toLocaleString("en-US",{maximumSignificantDigits:7});
const empty=()=>({state:"unknown",direction:"unknown",phase:"unknown",label:"",lower:null,upper:null,boundaryCloseMs:0,text:""});

function validFrame(frame,view,asOf,compare,displayOnly=false) {
  const s=view?.snapshot,a=s?.analysis;
  const readable=view?.status==="ready" || displayOnly && ["stale","stale_revalidating"].includes(view?.status);
  if (!s || !frame || !readable || frame.snapshot_id!==s.snapshot_id
    || frame.input_hash!==a.input_hash || frame.event_time_ms!==a.event_time_ms
    || !["asset","product","timeframe","provider","quote","bar_timezone"].every((k)=>frame.series?.[k]===a.series?.[k])
    || frame.formula_version!=="closed-classic-180-v1" || frame.detector_version!=="structure-v11-parallel-span"
    || frame.geometry_version!=="classic-pattern-region-v2"
    || stamp(frame.source_available_at)!==stamp(a.available_at) || stamp(frame.source_published_at)!==stamp(s.published_at)
    || ![stamp(frame.source_available_at),stamp(frame.source_published_at),frame.event_time_ms].every((t)=>Number.isSafeInteger(t) && t<=asOf)) return null;
  if (frame.status!=="ready") return frame.primary==null ? frame : null;
  const m=frame.primary,duration=frame.series.timeframe==="4h" ? 14400000 : 86400000;
  if (!m || !Array.isArray(m.lines) || m.lines.length!==2 || !Array.isArray(m.polygon) || m.polygon.length!==4
    || m.lines[0].role!=="upper" || m.lines[1].role!=="lower"
    || !m.lines.every((line)=>Array.isArray(line.points) && line.points.length===2)
    || !["up","down","horizontal","converging"].includes(m.direction)
    || !["forming","breakout_confirmed","breakdown_confirmed","near_breakout"].includes(m.phase)) return null;
  const [a0,a1]=m.lines[0].points,[b0,b1]=m.lines[1].points;
  if (![a0,a1,b1,b0].every((p,i)=>Number.isSafeInteger(p.open_ms) && p.open_ms%duration===0
    && p.open_ms>=frame.window_first_open_ms && compare(p.price,"0")===1
    && p.open_ms===m.polygon[i]?.open_ms && compare(p.price,m.polygon[i]?.price)===0)
    || a0.open_ms!==b0.open_ms || a1.open_ms!==b1.open_ms || a0.open_ms>=a1.open_ms
    || compare(a0.price,b0.price)!==1 || compare(a1.price,b1.price)!==1
    || a1.open_ms+duration!==m.boundary_close_ms || m.boundary_close_ms>frame.event_time_ms
    || m.current!==(m.boundary_close_ms===frame.event_time_ms)
    || m.current && compare(m.boundary_close,a.close)!==0
    || frame.window_first_open_ms+frame.window_bars*duration!==frame.event_time_ms
    || !Number.isSafeInteger(frame.window_bars) || frame.window_bars<40 || frame.window_bars>180) return null;
  const hi=compare(m.boundary_close,a1.price),lo=compare(m.boundary_close,b1.price);
  const position=hi===1 ? "above" : hi===0 ? "at_upper" : lo===-1 ? "below" : lo===0 ? "at_lower" : hi===-1 && lo===1 ? "inside" : null;
  if (m.phase==="breakout_confirmed" && position!=="above"
    || m.phase==="breakdown_confirmed" && position!=="below") return null;
  return position===m.position ? frame : null;
}

export function classicFrames(state,compare,scoped,{displayOnly=false}={}) {
  const bundle=state.observations,c=bundle?.classic,asOf=stamp(state.data?.generated_at);
  const unknown={four:null,daily:null};
  const cutoff=stamp(c?.as_of);
  if (!scoped || scoped.bundle!==bundle || !Number.isSafeInteger(asOf) || !Number.isSafeInteger(cutoff)
    || c?.schema_version!=="research-classic-inputs-v1" || cutoff!==stamp(bundle?.as_of) || cutoff>asOf
    || !displayOnly && (!scoped.current || state.observationsError || state.priceReadError || cutoff!==asOf)) return unknown;
  const find=(period)=>state.data?.prices?.find((p)=>p.series?.asset===state.asset
    && p.series?.product===state.product && p.series?.timeframe===period);
  const four=validFrame(c.four_hour,find("4h"),cutoff,compare,displayOnly),day=find("1d");
  if (!four || four.snapshot_id!==bundle.snapshot_id || four.input_hash!==bundle.input_hash
    || four.event_time_ms!==bundle.price?.to_close_ms) return unknown;
  const daily=c.daily_status==="projected" && c.daily_snapshot_id===day?.snapshot?.snapshot_id
    ? validFrame(c.daily,day,cutoff,compare,displayOnly) : null;
  if (daily && daily.event_time_ms>four.event_time_ms) return unknown;
  return {four,daily};
}

export function buildClassicInput(state,compare,scoped) {
  const frames=classicFrames(state,compare,scoped);
  return {availability:frames.four ? "current" : "missing",...frames,
    references:[frames.four?.snapshot_id,frames.daily?.snapshot_id].filter(Boolean)};
}

function describeFrame(frame,period) {
  const result=empty();
  if (!frame) return result;
  if (frame.status==="no_qualified_pattern") return {...result,state:"no_model",text:`${period}暂未取得合格经典形态。`};
  if (frame.status!=="ready" || !frame.primary) return result;
  const m=frame.primary,lower=m.lines[1].points[1].price,upper=m.lines[0].points[1].price;
  const location=({above:"收盘在上边界上方",at_upper:"收盘位于上边界",inside:"收盘位于边界内部",at_lower:"收盘位于下边界",below:"收盘在下边界下方"})[m.position];
  const stage=({forming:"形态观察中",breakout_confirmed:"已闭合向上越界",breakdown_confirmed:"已闭合向下越界",near_breakout:"边界待确认"})[m.phase];
  const text=m.current ? `${period}${m.label}（${stage}），${location}；下边界 ${price(lower)}，上边界 ${price(upper)} USDT。`
    : `${period}${m.label}已在此前闭合越界后结束；图中保留观察段，不把结束时价位外推为当前撑压。`;
  return {state:m.current ? m.position : "ended",direction:m.direction,phase:m.phase,label:m.label,
    lower,upper,boundaryCloseMs:m.boundary_close_ms,text};
}

export function classifyClassic(input) {
  const fourHour=describeFrame(input?.availability==="current" ? input.four : null,"4H");
  const daily=describeFrame(input?.availability==="current" ? input.daily : null,"日线");
  return {version:CLASSIC_READING_VERSION,state:fourHour.state==="unknown" ? "unknown" : "observed",fourHour,daily,
    summary:[fourHour.text,daily.text].filter(Boolean).join(" ")};
}

export function classicConsequences(classic,situation) {
  const result={conflicts:[],alternatives:[],next:""},m=classic?.fourHour;
  if (!m || ["unknown","no_model","ended"].includes(m.state)
    || ["structure_conflict","setup_invalidated","trend_structure_challenged"].includes(situation.id)) return result;
  const trend=situation.groups?.trend;
  if (["up","down"].includes(m.direction) && ["up","down"].includes(trend?.fourHour) && m.direction!==trend.fourHour) {
    result.conflicts.push(`4H${m.label}方向与趋势排列相反；拟合边界与原确认锚点需分别核验，不能任选有利的一组。`);
  }
  if (["above","below"].includes(m.state)) {
    const confirmed=m.state==="above" ? m.phase==="breakout_confirmed" : m.phase==="breakdown_confirmed";
    result.alternatives.push(confirmed
      ? `模型记录收盘越过${m.state==="above" ? "上" : "下"}边界，经典形态的越界尚不能证明原锚点已复测或趋势反转。`
      : "收盘位于拟合边界外，但该模型尚未确认有效越界；边界估计与原锚点触发需分别核验。");
    result.next=`核验后续闭合4H能否保持在${m.state==="above" ? "上" : "下"}边界 ${price(m.state==="above" ? m.upper : m.lower)} USDT ${m.state==="above" ? "上" : "下"}方，并对照原结构复测与失效。`;
  } else {
    result.next=`观察4H在下边界 ${price(m.lower)} 与上边界 ${price(m.upper)} USDT 的收盘表现；边界内运动或触线本身不确认反向交易。`;
  }
  return result;
}
