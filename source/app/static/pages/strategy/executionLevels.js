// A tradeable scan cell needs all three levels on the correct sides of its
// entry zone. Missing values must never be converted to a zero price.
function positivePrice(value) {
  if ((typeof value !== "number" && typeof value !== "string") || value === "") return null;
  if (typeof value === "string" && !value.trim()) return null;
  const price = Number(value);
  return Number.isFinite(price) && price > 0 ? price : null;
}

export function hasValidExecutionLevels(item) {
  const rawZone = item?.entry_zone;
  if (!Array.isArray(rawZone) || !rawZone.length) return false;
  const zone = rawZone.map(positivePrice);
  if (zone.some((value) => value === null)) return false;
  const stop = positivePrice(item?.stop_loss);
  const firstTarget = positivePrice(item?.take_profit_1);
  const horizonTarget = positivePrice(item?.horizon_target);
  if (stop === null || firstTarget === null || horizonTarget === null) return false;
  if (item.direction === "LONG") {
    return stop < Math.min(...zone) && Math.max(...zone) < firstTarget && firstTarget < horizonTarget;
  }
  if (item.direction === "SHORT") {
    return stop > Math.max(...zone) && Math.min(...zone) > firstTarget && firstTarget > horizonTarget;
  }
  return false;
}
