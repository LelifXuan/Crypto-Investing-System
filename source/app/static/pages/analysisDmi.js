// Display-only Number projection of the declared Wilder seed. Canonical saved
// research still uses Decimal; undefined slots stay null throughout the UI.
export const DMI_FORMULA_VERSION="wilder-dmi-pairs-v2";
export function calculateDmi(highs,lows,closes,period=14) {
  if(!Number.isSafeInteger(period) || period<1 || highs.length!==closes.length || lows.length!==closes.length)
    throw new Error("Invalid DMI input");
  const adxValues=Array(closes.length).fill(null),plusDi=adxValues.slice(),minusDi=adxValues.slice();
  let trSum=0,plusSum=0,minusSum=0,adx=null,seed=[];
  for(let i=1;i<closes.length;i++) {
    if(![highs[i],lows[i],closes[i],highs[i-1],lows[i-1],closes[i-1]].every(Number.isFinite)) {
      return {adxValues:Array(closes.length).fill(null),plusDi:Array(closes.length).fill(null),minusDi:Array(closes.length).fill(null)};
    }
    const up=highs[i]-highs[i-1],down=lows[i-1]-lows[i];
    const plus=up>0 && up>down ? up : 0,minus=down>0 && down>up ? down : 0;
    const tr=Math.max(highs[i]-lows[i],Math.abs(highs[i]-closes[i-1]),Math.abs(lows[i]-closes[i-1]));
    if(i<=period) {trSum+=tr;plusSum+=plus;minusSum+=minus;}
    else {trSum=trSum-trSum/period+tr;plusSum=plusSum-plusSum/period+plus;minusSum=minusSum-minusSum/period+minus;}
    if(i<period) continue;
    if(trSum===0) {adx=null;seed=[];continue;}
    plusDi[i]=100*plusSum/trSum;minusDi[i]=100*minusSum/trSum;
    const dx=plusSum+minusSum ? 100*Math.abs(plusSum-minusSum)/(plusSum+minusSum) : 0;
    if(adx===null) {seed.push(dx);if(seed.length===period) adx=seed.reduce((a,b)=>a+b,0)/period;}
    else adx=(adx*(period-1)+dx)/period;
    if(adx!==null && Number.isFinite(adx)) adxValues[i]=adx;
  }
  return {adxValues,plusDi,minusDi};
}
