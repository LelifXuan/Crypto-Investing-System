// One display deadline, independent of the network polling cadence.
export function scheduleExpiry(validUntil, onExpire) {
  const remaining = Date.parse(validUntil) - Date.now();
  if (!(remaining >= 0)) return null;
  const timer = setTimeout(onExpire, remaining + 1);
  return () => clearTimeout(timer);
}
