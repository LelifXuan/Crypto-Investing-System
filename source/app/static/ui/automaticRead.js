// One visible-page read at a time. Readers consume published data; this helper
// never forces source collection or turns a transport failure into market data.
export function mountAutomaticRead(read, {
  intervalMs = 60000, retryMs = 15000, maxRetryMs = 300000,
  signal, isBusy = () => false, onError = () => {},
} = {}) {
  let timer = null, request = null, stopped = false, paused = document.hidden;
  let failures = 0, wakeAfterRead = false;
  function clear() { if (timer !== null) clearTimeout(timer); timer = null; }
  function schedule(delay = intervalMs) {
    clear();
    if (!stopped && !paused && !signal?.aborted) timer = setTimeout(run, delay);
  }
  async function run() {
    clear();
    if (stopped || paused || signal?.aborted) return;
    if (request || isBusy()) { schedule(Math.min(intervalMs, retryMs)); return; }
    const current = new AbortController(); request = current;
    try {
      const result = await read({ signal: current.signal });
      if (!current.signal.aborted) failures = result === false ? failures + 1 : 0;
    } catch (error) {
      if (error?.name !== "AbortError") { failures += 1; onError(error); }
    } finally {
      if (request === current) request = null;
      const delay = wakeAfterRead ? 0 : failures ? Math.min(maxRetryMs, retryMs * 2 ** Math.min(failures - 1, 5)) : intervalMs;
      wakeAfterRead = false;
      schedule(delay);
    }
  }
  function pause() { paused = true; clear(); request?.abort(); }
  function resume() {
    if (stopped || document.hidden) return;
    const wasPaused = paused; paused = false;
    if (wasPaused || timer === null) { wakeAfterRead = Boolean(request); schedule(0); }
  }
  const visibility = () => document.hidden ? pause() : resume();
  const online = () => { if (!paused) { wakeAfterRead = Boolean(request); schedule(0); } };
  function stop() {
    stopped = true; pause();
    document.removeEventListener("visibilitychange", visibility);
    window.removeEventListener("online", online);
    signal?.removeEventListener("abort", stop);
  }
  document.addEventListener("visibilitychange", visibility);
  window.addEventListener("online", online);
  signal?.addEventListener("abort", stop, { once: true });
  if (signal?.aborted) stop(); else schedule();
  return { pause, resume, stop, readNow: () => { if (!paused) schedule(0); } };
}
