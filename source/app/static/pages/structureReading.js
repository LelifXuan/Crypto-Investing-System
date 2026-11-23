// Shared selection of the server-screened primary shape. No detector runs here.
export function classicPatternCandidates(classicPatterns) {
  if (!classicPatterns || !["classic-pattern-region-v1", "classic-pattern-region-v2"].includes(classicPatterns.version)) return [];
  return [classicPatterns.primary, ...(classicPatterns.candidates || [])].filter(Boolean);
}

export function primaryStructure(snapshot) {
  return classicPatternCandidates(snapshot?.classic_patterns)
    .find((item) => item.display_role === "primary" && item.renderable !== false) || null;
}

export function referenceScopeFromUrl(search, instruments, timeframes) {
  const query = new URLSearchParams(search);
  const instrument = query.get("instrument");
  const timeframe = query.get("timeframe");
  return {
    ...(instruments.some((item) => (item.instrument_id || item.id) === instrument) ? { selectedInstrumentId: instrument } : {}),
    ...(timeframes.includes(timeframe) ? { selectedTimeframe: timeframe } : {}),
  };
}
