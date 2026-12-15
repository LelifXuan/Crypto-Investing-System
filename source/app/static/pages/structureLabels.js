// One bounded label layer per SVG. Price projection and pattern geometry stay
// untouched: only annotation positions move. Measure actual glyphs after mount.
export function measureStructureLabelGutter(svg) {
  const widths = [...svg.querySelectorAll("[data-structure-annotation]")]
    .map(label => label.getComputedTextLength());
  // Twenty pixels for leaders and eight for the outer edge. Long shape names
  // wrap in the existing label layout rather than reserving an empty quarter.
  return Math.min(176, Math.max(40, Math.ceil(Math.max(0, ...widths) + 28)));
}

export function layoutStructureLabels(svg, plot, { compact = false } = {}) {
  const labels = [...svg.querySelectorAll("[data-structure-annotation]")];
  if (!labels.length) return;
  const ns = "http://www.w3.org/2000/svg";
  const layer = document.createElementNS(ns, "g");
  layer.setAttribute("class", "structure-annotation-layer");
  svg.append(layer);
  labels.forEach((label) => layer.append(label));
  const width = svg.viewBox.baseVal.width;
  const height = svg.viewBox.baseVal.height;
  const x = compact ? 12 : plot.x + plot.width + 20;
  const available = width - x - 8;
  const entries = labels.map((label) => {
    const text = label.textContent;
    label.setAttribute("x", x);
    label.setAttribute("y", "0");
    label.setAttribute("text-anchor", "start");
    if (label.getComputedTextLength() > available) {
      label.textContent = "";
      let span = document.createElementNS(ns, "tspan");
      span.setAttribute("x", x);
      label.append(span);
      // A decimal price is one visual unit. Wrap its name separately,
      // never leave a final decimal digit on its own line.
      for (const ch of text.match(/[-+−]?\d[\d,.]*(?:%|[kKmMbB])?|[^\d]/gu) || []) {
        const before = span.textContent;
        span.textContent += ch;
        if (before && span.getComputedTextLength() > available) {
          span.textContent = before;
          span = document.createElementNS(ns, "tspan");
          span.setAttribute("x", x);
          span.setAttribute("dy", "18");
          span.textContent = ch;
          label.append(span);
        }
      }
    }
    const box = label.getBBox();
    return { label, height: Math.max(16, box.height), top: box.y,
      anchorX: Number.isFinite(Number(label.dataset.anchorX)) ? Number(label.dataset.anchorX) : plot.x + plot.width,
      anchorY: Number(label.dataset.anchorY), color: getComputedStyle(label).fill };
  }).filter((item) => Number.isFinite(item.anchorY)).sort((a, b) => a.anchorY - b.anchorY);
  let cursor = compact ? height + 12 : plot.y;
  entries.forEach((item) => {
    item.y = Math.max(cursor, compact ? 0 : item.anchorY - item.height / 2);
    cursor = item.y + item.height + 7;
  });
  if (!compact && entries.length) {
    // Pack backwards from the lower bound, then forwards once more. This
    // preserves price order even when all levels sit in a few price pixels.
    let bottom = plot.y + plot.height;
    for (let i = entries.length - 1; i >= 0; i -= 1) {
      entries[i].y = Math.min(entries[i].y, bottom - entries[i].height);
      bottom = entries[i].y - 7;
    }
    let top = plot.y;
    entries.forEach((item) => {
      item.y = Math.max(item.y, top);
      top = item.y + item.height + 7;
    });
  }
  entries.forEach(({ label, y, top, height: labelHeight, anchorX, anchorY, color }) => {
    label.setAttribute("y", y - top);
    if (!compact) {
      const leader = document.createElementNS(ns, "path");
      leader.setAttribute("d", `M ${anchorX} ${anchorY} L ${plot.x + plot.width + 2} ${anchorY} L ${x - 6} ${y + labelHeight / 2}`);
      leader.setAttribute("class", "structure-annotation-leader");
      leader.setAttribute("stroke", color);
      leader.setAttribute("vector-effect", "non-scaling-stroke");
      layer.append(leader);
    }
    layer.append(label);
  });
  // Narrow screens and the collapsed reading rail use a key below the time
  // axis so annotations never eat the available candle area. No leaders run across the price marks.
  const end = Math.max(height, ...entries.map(({ label }) => {
    const box = label.getBBox();
    return box.y + box.height + 12;
  }));
  svg.setAttribute("viewBox", `0 0 ${width} ${end}`);
  svg.style.height = `${end}px`;
}
