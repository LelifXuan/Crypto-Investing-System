// Display only: prices used for anchors, orders and archived rules stay exact.
const integers = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const decimals = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });

export function chartNumber(value) {
  if (value === null || value === undefined || value === "") return "待核验";
  const text = String(value).trim(), match = /^([+-]?)(\d+)(?:\.(\d*))?$/.exec(text);
  if (!match) {
    // Axis coordinates can use exponent notation. This never writes a value.
    if (!/^[+-]?\d+(?:\.\d+)?[eE][+-]?\d+$/.test(text)) return "待核验";
    const number = Number(text);
    if (!Number.isFinite(number)) return "待核验";
    if (number && Math.abs(number) < .005) return number < 0 ? ">-0.01" : "<0.01";
    return decimals.format(number);
  }
  const fraction = match[3] || "";
  let cents = BigInt(match[2]) * 100n + BigInt((fraction + "00").slice(0, 2));
  if (fraction.length > 2 && fraction[2] >= "5") cents += 1n;
  const negative = match[1] === "-";
  if (!cents && /[1-9]/.test(match[2] + fraction)) return negative ? ">-0.01" : "<0.01";
  const remainder = String(cents % 100n).padStart(2, "0").replace(/0+$/, "");
  return `${negative && cents ? "-" : ""}${integers.format(cents / 100n)}${remainder ? "." + remainder : ""}`;
}

// Ratios remain exact identifiers (0.618 is not relabelled 0.62). Color locates
// a level; it does not encode a direction, probability or strength ranking.
const fibColors = {
  "0": "#626878", "0.236": "#a34f65", "0.382": "#90651b",
  "0.5": "#34745f", "0.618": "#246f8c", "0.786": "#4667b0",
  "1": "#626878", "1.272": "#287786", "1.618": "#4e61ad",
  "2": "#79559b", "2.618": "#a34d79",
};
export const fibColor = (ratio) => fibColors[String(ratio)] || "#626878";
export const chartVolumeUnit = (series) => series?.product === "SWAP" ? "张" : series?.asset || "币";

// One unit for the entire visible window; zero is a valid measurement. These
// Numbers are canvas coordinates only, never stored facts or indicator inputs.
export function chartActivity(points, series) {
  const coordinate = (value) => {
    if (!["number", "string"].includes(typeof value) || String(value).trim() === "") return null;
    const number = Number(value);
    return Number.isFinite(number) && number >= 0 ? number : null;
  };
  const quantity = points.map((point) => coordinate(point.candle.volume));
  const turnover = points.map((point) => coordinate(point.candle.quote_volume));
  const fallback = quantity.some((value) => value === null) && turnover.some((value) => value !== null);
  return fallback
    ? {field:"quote_volume",label:"成交额",shortLabel:"额",basis:"quote_currency",unit:series?.quote || "USDT",values:turnover}
    : {field:"volume",label:"成交量",shortLabel:"量",basis:series?.product === "SWAP" ? "contracts" : "base_asset",unit:chartVolumeUnit(series),values:quantity};
}
