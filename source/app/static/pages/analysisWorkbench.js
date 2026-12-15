import { animateStateChange, animateValueChange, clearRelated } from '../ui/semanticMotion.js';
import { buildAnalysisInspections } from './analysisInspection.js';

/** Page adapter for context, scoped actions, and stable chart updates. */
export function mountAnalysisWorkbench({ root, signal, commands, refresh, busy }) {
  const primary = document.createElement('div');
  primary.className = 'workbench-primary';
  while (root.firstChild) primary.append(root.firstChild);
  // Technical indicators are already self-contained evidence cards and charts.
  // A second detail sidebar duplicated that content and reduced chart width.
  // The context rail that used to sit above this strip was removed for the same
  // reason: instrument / timeframe / regime / data / source were already carried
  // by the hero, the statusbar and the per-chart captions, so the rail cost a
  // full row of vertical space to repeat them.
  root.append(primary);
  const currentUrl = new URL(window.location.href);
  if (currentUrl.searchParams.has('inspect') || currentUrl.searchParams.has('keep')) {
    currentUrl.searchParams.delete('inspect');
    currentUrl.searchParams.delete('keep');
    window.history.replaceState(window.history.state, '', currentUrl);
  }

  let observer;
  let contextKey = null;
  let destroyed = false;
  let hasData = false;
  let previous = new Map();
  const chartSnapshots = new Map();
  const disposers = [];
  const focus = (selector) => () => {
    const element = primary.querySelector(selector);
    element?.scrollIntoView({ block: 'center' });
    element?.focus();
  };

  for (const command of [

    { id: 'analysis:focus-instrument', label: '聚焦分析品种', run: focus('.instrument-pill.is-active') },
    { id: 'analysis:focus-timeframe', label: '聚焦分析周期', run: focus('[data-dropdown-id="analysis-timeframe"]') },
    { id: 'analysis:focus-window', label: '聚焦分析窗口', run: focus('[data-dropdown-id="analysis-window"]') },
  ]) if (commands) disposers.push(commands.register(command));

  const note = (message) => {
    let element = primary.querySelector('.analysis-recovery-note');
    if (!element) {
      element = document.createElement('p');
      element.className = 'analysis-recovery-note';
      element.setAttribute('role', 'status');
      primary.prepend(element);
    }
    element.textContent = message;
  };

  return {
    observeCharts(observe) {
      if (!destroyed) observer ??= observe(primary, 'analysis-', { signal });
    },
    syncRelations() { clearRelated(primary); },
    hasData: () => hasData,
    beginContext(key, reset = false) {
      primary.querySelector('.analysis-recovery-note')?.remove();
      if (reset || (contextKey !== null && key !== contextKey)) {
        previous.clear();
        chartSnapshots.clear();
        hasData = false;
      }
      contextKey = key;
      root.dataset.analysisContext = key;
      root.dataset.analysisAvailability = hasData ? 'ready' : 'pending';
    },
    update(model) {
      if (destroyed) return;
      primary.querySelector('.analysis-recovery-note')?.remove();
      const items = buildAnalysisInspections(model);
      const current = new Map(items.map((item) => [item.id, item]));
      primary.querySelectorAll('[data-workbench-id]').forEach((element) => {
        const dto = current.get(element.dataset.workbenchId);
        const old = previous.get(dto?.id);
        // Cards remain readable content, not hidden triggers for another panel.
        element.removeAttribute('role');
        element.removeAttribute('aria-label');
        element.removeAttribute('tabindex');
        if (old && dto) {
          animateValueChange(
            element.querySelector('.signal-value') || element,
            JSON.stringify(old.current),
            JSON.stringify(dto.current),
            { signal },
          );
          animateStateChange(
            element.querySelector('.signal-copy') || element,
            old.interpretation,
            dto.interpretation,
            { signal },
          );
        }
      });
      previous = current;
      hasData = true;
      root.dataset.analysisAvailability = 'ready';
      clearRelated(primary);
    },
    failed() {
      if (destroyed) return;
      root.dataset.analysisAvailability = 'unavailable';
      note('分析暂不可用，稍后自动更新。');
    },
    chartConfig(key, config) {
      const signature = JSON.stringify(config.data);
      if (chartSnapshots.get(key) === signature) return null;
      // 图表动画只在**首次绘制**关闭（2026-11-22 性能审查）。
      //
      // 这里原本是反的：``if (chartSnapshots.has(key))`` 才关动画，即首屏开动画、
      // 后续刷新关。实测首屏因此产生一个 **1381ms 的长任务**（Chart.js 默认
      // 1000ms 动画 + 6 张图 3600 点逐帧重绘）；同一页面第二轮起只有 62ms。
      // 首屏恰恰是最需要快的时候，所以改为：首屏不animate，之后的刷新也不animate
      // ——数据变化时瞬时更新，不给"看起来在动"付主线程代价。
      config.options = { ...config.options, animation: false };
      chartSnapshots.set(key, signature);
      return config;
    },
    destroy() {
      destroyed = true;
      disposers.forEach((dispose) => dispose());
      delete root.dataset.analysisContext;
      delete root.dataset.analysisAvailability;
      observer?.disconnect();
      previous.clear();
      chartSnapshots.clear();
      clearRelated(primary);
    },
  };
}
