// Period-plan prices are published with up to eight decimal places. Preserve
// that precision so distinct entry, stop and target prices do not collapse.
export function formatPlanPrice(value) {
  if (value === null || value === undefined || value === "") return "—";
  const number = Number(value);
  return Number.isFinite(number)
    ? number.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 8 })
    : "—";
}
