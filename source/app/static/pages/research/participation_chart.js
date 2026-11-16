// Coordinates only use Number. Comparisons and saved amounts retain exact strings.
import { chartNumber } from "./chart_presentation.js";
import { utc } from "./model.js";
import { participationPanel } from "./participation_presentation.js";

function pairKind(pair,mode){return mode==='quantity_oi'?'none':pair?.metrics.find(m=>m.name===mode)?.kind||'none';}
export function drawParticipationAnchors(ctx,pair,points,{x,y,mode='obv',values=null}){
  if(!pair)return;
  const anchors=[pair.first,pair.second],indices=anchors.map(a=>points.findIndex(p=>(p?.candle?.ts_open??p?.open_ms)===a.open_ms));
  const prices=values?indices.map(i=>i<0?null:values[i]?.value):anchors.map(a=>a.price);
  const shade=pairKind(pair,mode)==='none'?'#98a4ad':'#78539b';
  ctx.save();ctx.strokeStyle=shade;ctx.fillStyle=shade;ctx.lineWidth=2;
  ctx.setLineDash(pair.lifecycle==='candidate'?[4,4]:pairKind(pair,mode)==='none'?[2,3]:[]);
  const span=indices.every(i=>i>=0)?values?.slice(indices[0],indices[1]+1):null;
  const continuous=!values||span?.every(v=>v&&(!v.segment||v.segment===span[0]?.segment));
  if(indices.every(i=>i>=0)&&prices.every(v=>v!==null)&&continuous){ctx.beginPath();ctx.moveTo(x(indices[0]),y(Number(prices[0])));ctx.lineTo(x(indices[1]),y(Number(prices[1])));ctx.stroke();}
  indices.forEach((i,j)=>{
    if(i<0||prices[j]===null||prices[j]===undefined)return;
    ctx.beginPath();ctx.arc(x(i),y(Number(prices[j])),4,0,Math.PI*2);
    if(j===1&&pair.lifecycle==='candidate'){ctx.fillStyle='#fafcfd';ctx.fill();ctx.stroke();}else{ctx.fillStyle=shade;ctx.fill();}
  });
  ctx.restore();
}
export function drawParticipationChart(canvas,state){
  const p=participationPanel(state),chart=state.chart;
  if(!canvas||!p.active||!p.frame?.points.length||!chart?.points?.length)return;
  const width=canvas.clientWidth,height=canvas.clientHeight;if(!width||!height)return;
  const dpr=Math.min(window.devicePixelRatio||1,2);canvas.width=Math.round(width*dpr);canvas.height=Math.round(height*dpr);
  const ctx=canvas.getContext('2d');if(!ctx)return;ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,width,height);
  const duration=state.timeframe==='4h'?14400000:86400000;
  const byClose=new Map(p.frame.points.map(point=>[point.close_ms,{value:p.mode==='quantity_oi'?point.quantity:point.value,segment:point.segment_id||null}]));
  const values=chart.points.map(point=>byClose.get(point.candle.ts_open+duration)||null);
  const samples=values.filter(Boolean).map(v=>Number(v.value));
  if(!samples.length)return;
  let min=Math.min(...samples),max=Math.max(...samples);
  if(max===min){const margin=Math.abs(max)*.01||1;min-=margin;max+=margin;}
  const left=10,right=width<700?108:184,top=18,bottom=height-20,step=(width-left-right)/values.length;
  const x=i=>left+(i+.5)*step,y=v=>top+(max-v)/(max-min)*(bottom-top);
  ctx.font="12px 'Segoe UI',sans-serif";ctx.lineWidth=.6;ctx.strokeStyle='#d5dae2';ctx.fillStyle='#5f5968';
  for(const value of [min,(min+max)/2,max]){ctx.beginPath();ctx.moveTo(left,y(value));ctx.lineTo(width-right,y(value));ctx.stroke();ctx.fillText(chartNumber(value),width-right+8,y(value)+4);}
  ctx.save();ctx.beginPath();ctx.rect(left,top,width-left-right,bottom-top);ctx.clip();
  ctx.strokeStyle='#287c78';ctx.lineWidth=1.3;ctx.beginPath();let previous=null,segments=0;
  values.forEach((v,i)=>{
    if(!v){previous=null;return;}
    if(previous&&v.segment===previous.segment)ctx.lineTo(x(i),y(Number(v.value)));
    else{ctx.moveTo(x(i),y(Number(v.value)));segments++;}
    previous=v;
  });ctx.stroke();
  // Single available OI buckets remain visible without inventing continuity.
  values.forEach((v,i)=>{if(v&&(!values[i-1]||v.segment!==values[i-1].segment)&&(!values[i+1]||v.segment!==values[i+1].segment)){ctx.beginPath();ctx.arc(x(i),y(Number(v.value)),2,0,Math.PI*2);ctx.fillStyle='#287c78';ctx.fill();}});
  drawParticipationAnchors(ctx,p.pair,chart.points,{x,y,values,mode:p.mode});
  const index=Number.isInteger(state.cursor)?Math.max(0,Math.min(values.length-1,state.cursor)):values.length-1;
  ctx.strokeStyle='#a5a0ae';ctx.setLineDash([3,4]);ctx.beginPath();ctx.moveTo(x(index),top);ctx.lineTo(x(index),bottom);ctx.stroke();ctx.restore();
  const point=values[index],readout=canvas.closest('.research-price-detail')?.querySelector('#research-participation-readout');
  if(readout)readout.textContent=`${utc(chart.points[index].candle.ts_open+duration)} UTC · 收盘采样 ${point?chartNumber(point.value):'—（该根缺失）'} ${p.mode==='obv'?p.frame.unit:p.mode==='quantity_oi'?state.asset:'USD（供应方金额口径）'}${p.stale?' · 上次曲线':''}`;
  canvas.dataset.snapshotId=chart.snapshot_id;canvas.dataset.inputHash=chart.input_hash;
  canvas.dataset.mode=p.mode;canvas.dataset.traceCount=String(samples.length);canvas.dataset.segmentCount=String(segments);
  canvas.dataset.anchorTimes=JSON.stringify(p.pair?[p.pair.first.open_ms,p.pair.second.open_ms]:[]);
}
