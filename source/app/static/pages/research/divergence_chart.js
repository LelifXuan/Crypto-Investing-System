// Presentation only: Number is used for canvas coordinates, never stored facts.
import { chartNumber } from "./chart_presentation.js";
export function drawDivergenceAnchors(ctx,event,points,{x,y,metric=null}){
  if(!event)return;
  const anchors=[event.first,event.second],indices=anchors.map(a=>points.findIndex(p=>(p.candle?.ts_open??p.open_ms)===a.open_ms));
  const values=metric?event.metrics.find(m=>m.name===metric):null;
  if(metric&&(!values||values.first===null||values.second===null))return;
  const prices=metric?[values.first,values.second]:anchors.map(a=>a.price);
  const areaOnly=event.metrics.every(m=>m.kind==='none')&&event.histogram.peak_kind==='none';
  const shade=metric&&values.kind==='none'?'#98a4ad':areaOnly?'#a66f30':'#78539b';
  ctx.save();ctx.strokeStyle=shade;ctx.fillStyle=shade;ctx.lineWidth=2;
  ctx.setLineDash(event.lifecycle==='candidate'?[4,4]:metric&&values.kind==='none'?[2,3]:[]);
  if(indices.every(i=>i>=0)){ctx.beginPath();ctx.moveTo(x(indices[0]),y(Number(prices[0])));ctx.lineTo(x(indices[1]),y(Number(prices[1])));ctx.stroke();}
  indices.forEach((i,j)=>{if(i<0)return;ctx.beginPath();ctx.arc(x(i),y(Number(prices[j])),4,0,Math.PI*2);if(j===1&&event.lifecycle==='candidate'){ctx.fillStyle='#fafcfd';ctx.fill();ctx.stroke();}else ctx.fill();});
  ctx.restore();
}
export function drawDivergenceChart(canvas,trace,chart,event,mode='macd'){
  if(!canvas||!trace||!chart||trace.frame?.status!=='ready'||trace.frame.snapshot_id!==chart.snapshot_id||trace.frame.input_hash!==chart.input_hash)return;
  const width=canvas.clientWidth,height=canvas.clientHeight;if(!width||!height)return;
  const byTime=new Map(trace.points.map(p=>[p.open_ms,p])),points=chart.points.map(p=>byTime.get(p.candle.ts_open));
  if(points.some(p=>!p))return;
  const dpr=Math.min(window.devicePixelRatio||1,2);canvas.width=Math.round(width*dpr);canvas.height=Math.round(height*dpr);
  const ctx=canvas.getContext('2d');if(!ctx)return;ctx.scale(dpr,dpr);ctx.clearRect(0,0,width,height);
  const left=10,right=width<700?108:184,top=18,bottom=height-20,step=(width-left-right)/points.length;
  const x=i=>left+(i+.5)*step;
  const samples=points.flatMap(p=>mode==='rsi'?[p.rsi]:[p.dif,p.histogram]).filter(v=>v!==null).map(Number).filter(Number.isFinite);
  let min=mode==='rsi'?0:Math.min(0,...samples),max=mode==='rsi'?100:Math.max(0,...samples);
  if(max===min){min-=1;max+=1;}
  const y=v=>top+(max-v)/(max-min)*(bottom-top);
  ctx.font="12px 'Segoe UI',sans-serif";ctx.lineWidth=.6;ctx.strokeStyle='#d5dae2';ctx.fillStyle='#5f5968';
  for(const value of mode==='rsi'?[30,50,70]:[min,0,max]){ctx.beginPath();ctx.moveTo(left,y(value));ctx.lineTo(width-right,y(value));ctx.stroke();ctx.fillText(chartNumber(value),width-right+8,y(value)+4);}
  ctx.save();ctx.beginPath();ctx.rect(left,top,width-left-right,bottom-top);ctx.clip();
  if(mode==='macd')points.forEach((p,i)=>{if(p.histogram===null)return;const value=Number(p.histogram);ctx.fillStyle=value>=0?'#86b3a0':'#cc919e';ctx.fillRect(x(i)-Math.max(1,step*.55)/2,Math.min(y(0),y(value)),Math.max(1,step*.55),Math.max(1,Math.abs(y(value)-y(0))));});
  ctx.strokeStyle=mode==='rsi'?'#287c78':'#667e93';ctx.lineWidth=1.3;ctx.beginPath();let started=false;
  for(let i=0;i<points.length;i++){const value=points[i][mode==='rsi'?'rsi':'dif'];if(value===null){started=false;continue;}if(started)ctx.lineTo(x(i),y(Number(value)));else{ctx.moveTo(x(i),y(Number(value)));started=true;}}ctx.stroke();
  drawDivergenceAnchors(ctx,event,points,{x,y,metric:mode==='rsi'?'rsi14':'macd_dif'});
  if(mode==='macd'&&event?.metrics.find(m=>m.name==='macd_histogram')?.kind!=='none')drawDivergenceAnchors(ctx,event,points,{x,y,metric:'macd_histogram'});
  if(mode==='macd'&&event?.histogram&&event.histogram.peak_kind!=='none'){
    const waves=[event.histogram.first_wave,event.histogram.second_wave];
    const indices=waves.map(w=>points.findIndex(p=>p.open_ms===w?.peak_open_ms));
    if(indices.every(i=>i>=0)){
      ctx.strokeStyle='#a66f30';ctx.lineWidth=1.5;ctx.setLineDash([3,3]);ctx.beginPath();
      indices.forEach((i,j)=>{const v=Number(points[i].histogram);if(j)ctx.lineTo(x(i),y(v));else ctx.moveTo(x(i),y(v));});ctx.stroke();
      indices.forEach(i=>{ctx.beginPath();ctx.arc(x(i),y(Number(points[i].histogram)),3,0,Math.PI*2);ctx.fillStyle='#a66f30';ctx.fill();});
    }
  }
  ctx.restore();canvas.dataset.snapshotId=chart.snapshot_id;canvas.dataset.eventId=event?.event_id||'';canvas.dataset.anchorTimes=JSON.stringify(event?[event.first.open_ms,event.second.open_ms]:[]);canvas.dataset.traceCount=String(points.length);
}
