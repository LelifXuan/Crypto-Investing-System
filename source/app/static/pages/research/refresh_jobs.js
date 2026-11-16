// Task availability is current; evidence stays at its existing known-time cutoff
// until a successful publication or an explicit/periodic read crosses the barrier.
export function createResearchJobTracker(state) {
  const completed = new Map();
  const terminal = new Set(["success", "failed", "missing"]);

  function syncRefreshing() {
    for (const source of ["liquidity", "onchain", "macro"]) {
      state[`${source}Refreshing`] = [...state.jobs.values()].some((job) =>
        job.contexts?.some((context) => context.source === source
          && (!context.asset || context.asset === state.asset)
          && (!context.product || context.product === state.product)));
    }
  }

  function retainFailedPrice(job) {
    if (!state.data?.prices) return;
    let changed = false;
    const prices = state.data.prices.map((view) => {
      if (view.refresh?.job_id !== job.job_id) return view;
      changed = true;
      return { ...view, refresh: null, status: view.snapshot ? "stale" : "source_unavailable" };
    });
    // No new generated_at, source checked_at, snapshot or market conclusion is
    // implied by a failed job. The separate task notice reports that failure.
    if (changed) state.data = { ...state.data, prices };
  }

  function register(job, context = null) {
    if (!job?.job_id || !["queued", "running"].includes(job.status || "queued")) return;
    const done = completed.get(job.job_id);
    if (done) {
      if (done.status !== "success") retainFailedPrice(done);
      syncRefreshing();
      return;
    }
    const previous = state.jobs.get(job.job_id);
    const contexts = previous?.contexts || [];
    state.jobs.set(job.job_id, { ...previous, ...job,
      contexts: context && !contexts.some((value) => JSON.stringify(value) === JSON.stringify(context))
        ? [...contexts, context] : contexts });
    syncRefreshing();
  }

  function settle(id, receipt) {
    if (receipt?.job_id !== id || !state.jobs.has(id)) return null;
    const previous = state.jobs.get(id);
    const job = { ...previous, ...receipt, contexts: previous.contexts };
    if (!terminal.has(job.status)) {
      if (["queued", "running"].includes(job.status)) state.jobs.set(id, job);
      return null;
    }
    state.jobs.delete(id);
    completed.set(id, job);
    // Only suppress late copies of recent terminal receipts; this page-local
    // memory cannot grow with a long-running terminal session.
    if (completed.size > 128) completed.delete(completed.keys().next().value);
    if (job.status !== "success") retainFailedPrice(job);
    syncRefreshing();
    return job.status;
  }

  function clear() {
    state.jobs.clear();
    completed.clear();
    syncRefreshing();
  }

  return { register, settle, clear };
}
