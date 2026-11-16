// Reference-page presentation only. Frozen research readers retain their rules.
export function referenceVegas(analysis, candle) {
  if ((analysis.trendSampleCount ?? 0) < 676) return "VEGAS 慢轨周期不足，排列待确认。";
  const last=(values)=>values?.at(-1);
  const previous=(values)=>values?.at(-2);
  const fast=[last(analysis.vegasFastLow),last(analysis.vegasFastHigh)].sort((a,b)=>a-b);
  const slow=[last(analysis.vegasSlowLow),last(analysis.vegasSlowHigh)].sort((a,b)=>a-b);
  const signal=last(analysis.ema12),price=Number(candle?.close);
  if (![...fast,...slow,signal,price].every(v=>Number.isFinite(v) && v>0)) return "VEGAS 当前读数待确认。";
  const arrangement=signal>fast[1] && fast[0]>slow[1]
    ? "EMA12 在快轨上方，快轨整体在慢轨上方：多头排列，不看空。"
    : signal<fast[0] && fast[1]<slow[0]
      ? "EMA12 在快轨下方，快轨整体在慢轨下方：空头排列，不看多。"
      : "VEGAS 通道纠缠／过渡，排列尚未形成一致。";
  const low=Number(candle?.low),high=Number(candle?.high),before=previous(analysis.ema12);
  const touched=(band,first,second)=>{
    const prior=[previous(first),previous(second)].sort((a,b)=>a-b);
    const inBand=signal>=band[0] && signal<=band[1];
    const priceTouch=Number.isFinite(low) && Number.isFinite(high) && low<=high && high>=band[0] && low<=band[1];
    // Compare each sample to its own band: moving bands are not fixed prices.
    const crossed=[before,...prior].every(Number.isFinite) &&
      ((before>prior[1] && signal<band[0]) || (before<prior[0] && signal>band[1]));
    return inBand || priceTouch || crossed;
  };
  const contacts=[];
  if(touched(fast,analysis.vegasFastLow,analysis.vegasFastHigh)) contacts.push("快轨");
  if(touched(slow,analysis.vegasSlowLow,analysis.vegasSlowHigh)) contacts.push("慢轨");
  return arrangement+(contacts.length ? `价格或 EMA12 触及${contacts.join("、")}，原趋势可能停滞或反向，仍需结构确认。` : "");
}
