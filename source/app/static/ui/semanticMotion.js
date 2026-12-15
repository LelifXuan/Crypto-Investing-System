const valuePulse = {
  className: "is-semantic-value-change",
  animationName: "semanticValueChange",
  active: new WeakMap(),
};
const statePulse = {
  className: "is-semantic-state-change",
  animationName: "semanticStateChange",
  active: new WeakMap(),
};

function normalized(value) {
  if (value === null || value === undefined) return "";
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  return String(value).trim();
}

function reducedMotion() {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches === true;
}

function pulse(element, { className, animationName, active }, signal) {
  if (!element) return false;
  if (signal?.aborted) return false;
  active.get(element)?.();
  if (reducedMotion()) {
    element.dataset.semanticChanged = "true";
    queueMicrotask(() => delete element.dataset.semanticChanged);
    return true;
  }
  void element.offsetWidth;
  element.classList.add(className);
  const animation = element.getAnimations().find((item) => item.animationName === animationName);
  const cleanup = () => {
    // A cancelled animation can settle after its replacement has started.
    if (active.get(element) !== cleanup) return;
    active.delete(element);
    element.classList.remove(className);
    signal?.removeEventListener("abort", cleanup);
  };
  active.set(element, cleanup);
  if (animation) {
    signal?.addEventListener("abort", cleanup, { once: true });
    animation.finished.then(cleanup, cleanup);
  } else {
    cleanup();
  }
  return true;
}

export function animateValueChange(element, previous, next, { signal } = {}) {
  if (normalized(previous) === normalized(next)) return false;
  return pulse(element, valuePulse, signal);
}

export function animateStateChange(element, previous, next, { signal } = {}) {
  if (normalized(previous) === normalized(next)) return false;
  return pulse(element, statePulse, signal);
}

export function clearRelated(root = document) {
  root.querySelectorAll?.("[data-workbench-related]").forEach((element) => {
    element.removeAttribute("data-workbench-related");
  });
}

export function markRelated(root, ids, mode = "preview") {
  clearRelated(root);
  const wanted = new Set((ids || []).map(String));
  if (!wanted.size) return;
  root.querySelectorAll?.("[data-workbench-id]").forEach((element) => {
    if (wanted.has(element.dataset.workbenchId)) {
      element.dataset.workbenchRelated = mode;
    }
  });
}

/** Keep committed and preview relationships distinct when content is pinned. */
export function markWorkbenchRelations(root, snapshot) {
  clearRelated(root);
  const selected = snapshot.selection;
  const preview = snapshot.previewSelection;
  const chosen = snapshot.isPinned ? selected : snapshot.activeSelection;
  const selectedIds = new Set(chosen ? [chosen.id, ...(chosen.relatedIds || [])] : []);
  const previewIds = new Set(preview ? [preview.id, ...(preview.relatedIds || [])] : []);
  root.querySelectorAll?.("[data-workbench-id]").forEach((element) => {
    const id = element.dataset.workbenchId;
    if (selectedIds.has(id)) element.dataset.workbenchRelated = snapshot.hasCommittedSelection ? "selected" : "preview";
    else if (snapshot.isPinned && previewIds.has(id)) element.dataset.workbenchRelated = "preview";
  });
}
