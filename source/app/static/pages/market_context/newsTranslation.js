// The server's stored translation always wins. Browser translations live only
// in this page instance, keyed by source text so revised stories cannot reuse them.
const languages = { sourceLanguage: "en", targetLanguage: "zh" };

export function missingSegments(item) {
  return ["title", "summary"].filter(field => {
    const text = item[field] || "";
    return !item.payload_json?.[`translated_${field}`] && /[a-z]/i.test(text) && !/\p{Script=Han}/u.test(text);
  }).map(field => item[field]);
}

export function createNewsTranslation(render) {
  const cache = new Map();
  let state = "idle";
  function update(next) {
    if (state !== next) { state = next; render(); }
  }
  async function run(items, signal, activated = false) {
    const segments = [...new Set(items.flatMap(missingSegments))].filter(text => !cache.has(text));
    if (!segments.length || signal.aborted) return;
    const api = globalThis.Translator;
    if (!api?.availability || !api.create) { update("unavailable"); return; }
    let translator;
    try {
      if (!activated) {
        const availability = await api.availability(languages);
        if (signal.aborted) return;
        if (availability === "unavailable") { update("unavailable"); return; }
        update(availability === "available" ? "working" : "preparing");
      } else {
        // Keep the initiating click's target alive until its default action completes.
        state = "preparing";
        requestAnimationFrame(() => {
          if (!signal.aborted && state === "preparing") render();
        });
      }
      translator = await api.create({ ...languages, signal });
      if (signal.aborted) return;
      update("working");
      for (const text of segments) {
        if (signal.aborted) return;
        try {
          const result = (await translator.translate(text, { signal })).trim();
          if (signal.aborted) return;
          if (result && result !== text) cache.set(text, result);
        } catch {
          // A rejected summary must not prevent the next headline from being translated.
          if (signal.aborted) return;
        }
      }
      update(segments.every(text => cache.has(text)) ? "idle" : "failed");
    } catch (error) {
      if (!signal.aborted) update(error.name === "NotAllowedError" && !activated ? "activate" : "failed");
    } finally { translator?.destroy(); }
  }
  return { cache, get state() { return state; }, run, reset() { state = "idle"; } };
}
