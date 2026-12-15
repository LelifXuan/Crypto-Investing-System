import { dataQualityTracker } from "../core/api.js";

// A single request owns all reads, including a forced refresh. Unlike
// requestJson, this consumes verified intermediate snapshots before EOF.
async function consume(response, signal, preview) {
  if (!response.ok) throw new Error("equity_read_failed");
  const type = response.headers.get("content-type")?.split(";")[0].trim();
  if (type === "application/json") return response.json(); // previous server
  if (type !== "application/x-ndjson" || !response.body) throw new Error("equity_stream_expected");

  const reader = response.body.pipeThrough(new TextDecoderStream("utf-8", {fatal:true})).getReader();
  let buffer = "", terminal;
  try {
    for (;;) {
      const {done, value} = await reader.read();
      signal.throwIfAborted();
      if (done) {
        if (!terminal || buffer.trim()) throw new Error("equity_stream_incomplete");
        return terminal;
      }
      // A network chunk may split a Unicode character or contain several lines.
      buffer += value;
      for (let end; (end = buffer.indexOf("\n")) >= 0;) {
        const line = buffer.slice(0,end).trim();
        buffer = buffer.slice(end+1);
        if (!line) continue;
        const {complete, snapshot, primary_only = false} = JSON.parse(line);
        if (terminal || !snapshot || typeof complete !== "boolean") throw new Error("equity_frame_invalid");
        if (typeof primary_only !== "boolean" || (complete && primary_only)) throw new Error("invalid_stage");
        if (complete) terminal = snapshot;
        else preview(snapshot, primary_only);
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export function readEquityProgress(instrument, force, signal, preview) {
  return readProgress("/api/v1/analysis/equity-flows",instrument,force,signal,preview,23000);
}

export function readSessionProgress(instrument, signal, preview) {
  return readProgress("/api/v1/analysis/equity-flows/sessions",instrument,false,signal,preview,48000);
}

export function readOrderProgress(instrument, timeframe, signal, preview) {
  return readProgress("/api/v1/analysis/order-flow",instrument,false,signal,preview,75000,{timeframe});
}

async function readProgress(path, instrument, force, signal, preview, timeout, params = {}) {
  const query = new URLSearchParams({instrument_id:instrument,...params,stream:"true"});
  if (force) query.set("force","true");
  const deadline = AbortSignal.any([signal, AbortSignal.timeout(timeout)]);
  try {
    const response = await fetch(path + "?" + query, {
      signal:deadline, cache:"no-store",
    });
    const snapshot = await consume(response, deadline, preview);
    deadline.throwIfAborted();
    dataQualityTracker.successCount++;
    dataQualityTracker.lastSuccessAt = Date.now();
    return snapshot;
  } catch (error) {
    if (!deadline.aborted) {
      dataQualityTracker.failureCount++;
      dataQualityTracker.lastFailureAt = Date.now();
    }
    throw error;
  }
}
