// Price/time-to-canvas projection only. The frame already owns model selection.
import { freshnessLabel, freshnessState } from "../../core/freshness.js";
export function drawClassic(ctx,frame,points,{xForTime,y,left,right,top,stale=false}) {
  const m=frame?.status==="ready" ? frame.primary : null;
  if (!m || points.length<2) return null;
  const first=points[0].candle.ts_open,last=points.at(-1).candle.ts_open;
  const start=Math.max(first,m.lines[0].points[0].open_ms);
  const end=Math.min(last,m.lines[0].points[1].open_ms);
  if (start>=end) return null;
  // Sample the price-space fitted line before applying y(). A logarithmic
  // axis must not replace a linear-price fit with a different log-space fit.
  const samples=(line)=>{
    const [a,b]=line.points,low=Number(a.price),high=Number(b.price);
    return Array.from({length:33},(_,i)=>{
      const t=start+(end-start)*i/32,value=low+(high-low)*(t-a.open_ms)/(b.open_ms-a.open_ms);
      return {x:xForTime(t),y:y(value)};
    });
  };
  const upper=samples(m.lines[0]),lower=samples(m.lines[1]),polygon=[...upper,...[...lower].reverse()];
  ctx.save();ctx.setLineDash([]);ctx.beginPath();
  polygon.forEach((p,i)=>i ? ctx.lineTo(p.x,p.y) : ctx.moveTo(p.x,p.y));
  ctx.closePath();ctx.fillStyle="rgba(113,91,147,.08)";ctx.fill();
  for (const [line,color] of [[upper,"#9a666b"],[lower,"#4e8275"]]) {
    ctx.beginPath();line.forEach((p,i)=>i ? ctx.lineTo(p.x,p.y) : ctx.moveTo(p.x,p.y));
    ctx.strokeStyle=color;ctx.lineWidth=1.15;ctx.setLineDash(m.current ? [] : [4,4]);ctx.stroke();
  }
  ctx.setLineDash([]);ctx.fillStyle="#725b85";ctx.font="12px 'Segoe UI',sans-serif";
  const age=(Date.now()-frame.event_time_ms)/1000;
  // This path represents a known fallback; even a zero-age fallback is not live.
  const ageState=Number.isFinite(age) && age>=0 ? freshnessState(age,0) : "cached";
  const freshness=stale ? freshnessLabel({state:ageState==="fresh" ? "cached" : ageState,ageSeconds:age}) : "";
  ctx.fillText(`${m.label}${freshness ? " · "+freshness : ""}${m.current ? " · 观察边界" : " · 已结束观察段"}`,left+8,top+15,Math.max(40,right-left-16));
  ctx.restore();
  return {pattern:m.pattern,current:m.current,stale,start,end,upper,lower,polygon,snapshotId:frame.snapshot_id};
}
