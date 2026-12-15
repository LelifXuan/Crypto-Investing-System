// Reference charts only. Parameter counts are bars, not trade permissions.
export function referenceRsi(values, period=14) {
  const result=Array(values.length).fill(null);
  if (!Number.isInteger(period) || period<1 || values.length<=period || !values.every(Number.isFinite)) return result;
  let gain=0,loss=0;
  const value=()=>gain===0 && loss===0 ? null : loss===0 ? 100 : gain===0 ? 0 : 100-100/(1+gain/loss);
  for(let i=1;i<values.length;i++) {
    const delta=values[i]-values[i-1],up=Math.max(delta,0),down=Math.max(-delta,0);
    if(i<=period) {gain+=up;loss+=down;if(i===period){gain/=period;loss/=period;result[i]=value();}}
    else {gain=(gain*(period-1)+up)/period;loss=(loss*(period-1)+down)/period;result[i]=value();}
  }
  return result;
}

export function applyReferenceMaturity(analysis) {
  const mask=(values,count)=>Array.isArray(values) ? values.map((v,i)=>i+1<count ? null : v) : [];
  const m=analysis.macdValues || {},v=analysis.vwapValues || {};
  const k=analysis.kdjValues || {},b=analysis.boll || {};
  // Recursive EMA seeds remain part of the calculation. Only expose each
  // curve after its own lookback, before slicing to the viewport.
  const obv=analysis.obvValues || [];
  const baseline=obv.slice(-20);
  return {...analysis,
    ema6:mask(analysis.ema6,6),ema12:mask(analysis.ema12,12),
    ema24:mask(analysis.ema24,24),ema52:mask(analysis.ema52,52),
    vegasFastLow:mask(analysis.vegasFastLow,144),vegasFastHigh:mask(analysis.vegasFastHigh,169),
    vegasSlowLow:mask(analysis.vegasSlowLow,576),vegasSlowHigh:mask(analysis.vegasSlowHigh,676),
    // Keep the initial zero for deltas, but a lone candle has no prior close.
    obvValues:obv.length===1 ? [null] : obv,
    obvBaseline:baseline.length===20 && baseline.every(Number.isFinite)
      ? baseline.reduce((sum,value)=>sum+value,0)/20 : null,
    boll:{...b,upper:mask(b.upper,20),middle:mask(b.middle,20),lower:mask(b.lower,20),
      width:mask(b.width,20),percentB:mask(b.percentB,20)},
    rsiValues:mask(analysis.rsiValues,15),cciValues:mask(analysis.cciValues,20),
    kdjValues:{k:mask(k.k,9),d:mask(k.d,9),j:mask(k.j,9)},
    macdValues:{...m,line:mask(m.line,26),signal:mask(m.signal,34),hist:mask(m.hist,34)},
    vwapValues:{...v,vwap50:mask(v.vwap50,50),vwap100:mask(v.vwap100,100),spreadPct:mask(v.spreadPct,100),slope10:mask(v.slope10,60)}};
}

export function referenceKdj(highs,lows,closes,period=9) {
  const k=Array(closes.length).fill(null),d=[...k],j=[...k];let previousK=50,previousD=50;
  for(let i=period-1;i<closes.length;i++) {
    const top=Math.max(...highs.slice(i-period+1,i+1)),bottom=Math.min(...lows.slice(i-period+1,i+1));
    if(!Number.isFinite(top) || !Number.isFinite(bottom) || top<=bottom) continue;
    const rsv=100*(closes[i]-bottom)/(top-bottom);
    previousK=(2*previousK+rsv)/3;previousD=(2*previousD+previousK)/3;
    k[i]=previousK;d[i]=previousD;j[i]=3*previousK-2*previousD;
  }
  return {k,d,j};
}

export function referenceCci(highs,lows,closes,period=20) {
  const typical=closes.map((c,i)=>highs[i]+lows[i]+c),result=Array(closes.length).fill(null);
  for(let i=period-1;i<closes.length;i++) {
    const sample=typical.slice(i-period+1,i+1);
    if(sample.every(v=>v===sample[0])) continue;
    const mean=sample.reduce((a,b)=>a+b,0)/period,deviation=sample.reduce((a,b)=>a+Math.abs(b-mean),0)/period;
    if(deviation>0 && Number.isFinite(deviation)) result[i]=(typical[i]-mean)/(.015*deviation);
  }
  return result;
}

export function describeReferenceMacd(hist,line,signal,previous=null) {
  if(![hist,line,signal].every(Number.isFinite)) return "MACD 读数待确认，需完整且有效的计算窗口。";
  const motion=Number.isFinite(previous) ? hist-previous : null;
  if(line>0 && hist>0) return motion===null ? "MACD 零轴上方为正柱；缺少可比前值，变化待确认。"
    : `偏多，MACD 零轴上方正柱${motion>0 ? "增强" : motion<0 ? "收敛" : "持平"}。`;
  if(line<0 && hist<0) return motion===null ? "MACD 零轴下方为负柱；缺少可比前值，变化待确认。"
    : `偏空，MACD 零轴下方负柱${motion<0 ? "扩大" : motion>0 ? "收敛" : "持平"}。`;
  if(line<0 && hist>0) return "MACD 零轴下方出现正柱，反弹动量改善。";
  if(line>0 && hist<0) return "MACD 零轴上方出现负柱，上行动能回落。";
  return "MACD 位于零轴或柱状转换边界。";
}

// OBV is signed by close-to-close direction, not aggressor side or capital flow.
// Compare five closed-bar changes; a genuine zero anchor must not become missing.
export function describeReferenceObv(obvValues, closes) {
  if (!Array.isArray(obvValues) || !Array.isArray(closes)
    || obvValues.length !== closes.length || closes.length < 6) return "—";
  const signed=obvValues.slice(-6), prices=closes.slice(-6);
  if (![...signed,...prices].every(Number.isFinite)) return "—";
  const volumeChange=signed[5]-signed[0], priceChange=prices[5]-prices[0];
  if (![volumeChange,priceChange].every(Number.isFinite)) return "—";
  if (volumeChange>0 && priceChange>0) return "近5根价格与OBV同步上升，上涨收盘根的成交量占优。";
  if (volumeChange<0 && priceChange<0) return "近5根价格与OBV同步下降，下跌收盘根的成交量占优。";
  if (volumeChange<0 && priceChange>0) return "近5根价格上涨、OBV下降，量价分歧；上涨未获收盘方向量配合。";
  if (volumeChange>0 && priceChange<0) return "近5根价格下跌、OBV上升，量价分歧；下跌未获收盘方向量配合。";
  if (volumeChange>0) return "近5根价格净变化为零，OBV上升；上涨收盘根的成交量占优。";
  if (volumeChange<0) return "近5根价格净变化为零，OBV下降；下跌收盘根的成交量占优。";
  return priceChange===0 ? "近5根价格与OBV净变化均为零。" : "近5根OBV净变化为零，收盘方向量未配合价格净变化。";
}

// CCI is an unbounded price-deviation oscillator; extremes do not imply reversal.
export function describeReferenceCci(value) {
  if (!Number.isFinite(value)) return "—";
  if (value>=200) return "正向偏离较大，CCI不低于200；区分强势延续与结构转弱。";
  if (value>=100) return "正向偏离，CCI不低于100；强趋势中可持续处于高位。";
  if (value<=-200) return "负向偏离较大，CCI不高于负200；区分弱势延续与结构修复。";
  if (value<=-100) return "负向偏离，CCI不高于负100；弱趋势中可持续处于低位。";
  if (value>0) return "典型价高于20根均值，CCI处于零至100之间。";
  if (value<0) return "典型价低于20根均值，CCI处于负100至零之间。";
  return "典型价等于20根均值，CCI为零。";
}
