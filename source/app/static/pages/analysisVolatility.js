// Both published bbands_width and the display fallback use a dimensionless
// (upper-lower)/middle ratio. Only the final presentation converts to percent.
export function bandwidthPercent(ratio) {
  return typeof ratio === "number" && Number.isFinite(ratio) && ratio>=0 ? ratio*100 : null;
}

export function volatilityLevel(widthPercent, atr, close) {
  if (![widthPercent,atr,close].every(v=>typeof v === "number" && Number.isFinite(v))
      || widthPercent<0 || atr<0 || close<=0) {
    return {label:"读数不全",text:"当前波动读数不完整。"};
  }
  const natr=atr/close*100;
  const label=widthPercent>=12 || natr>=3.5 ? "水平较高"
    : widthPercent>=9 || natr>=2.5 ? "水平偏高"
      : widthPercent<=6 && natr<=1.5 ? "水平较低" : "水平居中";
  return {label,text:`波动${label}。`};
}
