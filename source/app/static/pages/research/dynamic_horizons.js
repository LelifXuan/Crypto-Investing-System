// The largest known EMA direction is primary; movement and trigger path differ.
// Uses the original source/clock validation and preserves all local price anchors.
import { horizonHierarchy } from "./horizons.js";

const known = direction => ["up", "down"].includes(direction);
const side = direction => ({up:"long",down:"short"})[direction] || "unknown";
const period = {"1w":"周线","1d":"日线","4h":"4H"};
const name = direction => direction === "up" ? "多头" : "空头";
const blocked = (direction,vegas) => known(direction) && known(vegas) && direction !== vegas;

export function dynamicHorizonHierarchy(state, reading) {
  const base = horizonHierarchy(state,reading);
  const primaryIndex = base.rows.findIndex(row => known(row.direction));
  const primary = base.rows[primaryIndex];
  const tacticalIndex = primary ? base.rows.findIndex((row,index) => index > primaryIndex && known(row.direction) && row.direction !== primary.direction) : -1;
  const tactical = base.rows[tacticalIndex];
  const rows = base.rows.map((row,index) => {
    const motionBlocked = blocked(row.direction,row.vegas);
    const role = !known(row.direction) ? "unknown" : index === primaryIndex ? "primary"
      : index > primaryIndex && row.direction !== primary.direction ? "countertrend"
        : index === 2 ? "timing" : "aligned";
    const roleName = role === "primary" ? `${period[row.timeframe]}主线`
      : role === "countertrend" ? row.direction === "down" ? "逆主线回调" : "逆主线反弹"
        : role === "timing" ? "顺主线时机" : "顺主线波段";
    const pathLabel = index === 2 && row.pathSide !== "unknown" && row.pathSide !== side(row.direction)
      ? `${row.pathSide === "long" ? "多头" : "空头"}触发观察${row.blocked ? " · VEGAS过滤" : ""}` : "";
    return {...row,role,motionBlocked,pathLabel,
      title:role === "unknown" ? "—" : `${roleName} · ${row.direction === "up" ? "偏多" : "偏空"}${motionBlocked ? " · VEGAS过滤" : ""}`};
  });
  let title = "—";
  if(primary) {
    title = `${period[primary.timeframe]}${name(primary.direction)}主线`;
    if(blocked(primary.direction,primary.vegas)) title += "，受该周期VEGAS过滤";
    else if(tactical) title += blocked(tactical.direction,tactical.vegas)
      ? `；${period[tactical.timeframe]}${name(tactical.direction)}运动受该周期VEGAS过滤`
      : `，${period[tactical.timeframe]}${tactical.direction === "down" ? "回调" : "反弹"}；${primary.direction === "up" ? "主多辅空" : "主空辅多"}`;
  }
  return {...base,version:"horizon-hierarchy-v2",title,rows,
    regime:primary ? `primary_${primary.timeframe}_${primary.direction}${tactical ? `_counter_${tactical.timeframe}_${tactical.direction}` : ""}` : "unresolved",
    primaryTimeframe:primary?.timeframe || null,tacticalTimeframe:tactical?.timeframe || null,
    primarySide:primary && !blocked(primary.direction,primary.vegas) ? side(primary.direction) : "unknown",
    tacticalSide:tactical && !blocked(tactical.direction,tactical.vegas) ? side(tactical.direction) : "unknown"};
}

export function applyDynamicHorizonHierarchy(state,reading) {
  const context = dynamicHorizonHierarchy(state,reading);
  reading.horizonContext = context;
  if(reading.availability !== "published") return reading;
  const hard = ["structure_conflict","setup_invalidated","trend_structure_challenged"].includes(reading.situation?.id);
  if(context.title !== "—" && !hard) {
    const fourth = context.rows[2];
    reading.title = `${context.title}${context.primaryTimeframe === "4h" || context.tacticalTimeframe === "4h" || fourth.title === "—" ? "" : `；4H ${fourth.title}`}`;
    if(reading.situation) reading.situation.title = reading.title;
  }
  if(context.tacticalSide !== "unknown" || context.rows.some(row => row.role === "primary" && row.motionBlocked)) reading.tone="neutral";
  const old = reading.reasons.find(reason => reason.id === "horizon_hierarchy");
  if(old) old.text = `${context.title}。${context.rows.map(row => `${period[row.timeframe]} EMA${({up:"多头排列",down:"空头排列",mixed:"纠缠",unknown:"—"})[row.direction]}，VEGAS${({up:"多头排列",down:"空头排列",mixed:"纠缠",unknown:"—"})[row.vegas]}`).join("；")}。${context.rows[2].pathLabel ? `${context.rows[2].pathLabel}。` : ""}`;
  return reading;
}
