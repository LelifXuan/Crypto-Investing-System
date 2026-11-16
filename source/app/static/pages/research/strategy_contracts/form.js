import {element, button} from './elements.js';
import {defaults, EXAMPLE, FAMILIES} from './model.js';

const BASIC = [
  ['buffer_atr','突破缓冲（ATR倍数）','breakout'], ['stop_atr','初始止损缓冲（ATR倍数）'],
  ['max_chase_atr','最大追价范围（ATR倍数）','breakout'], ['zone_fraction','边缘试探区域比例','trial'],
  ['first_target_r','首目标风险倍数 R'], ['final_target_r','末目标风险倍数 R'],
  ['first_exit_fraction','首目标退出比例'], ['trail_atr','分批后跟踪距离（ATR倍数）'],
];
const COUNTS = [
  ['window_days','形成区间天数（7、14或28）'], ['confirmation_closes','连续确认收盘数','compression'],
  ['wait_bars','等待入场期限（根）'], ['holding_bars','最长持有（根）'],
  ['cooldown_bars','退出后冷却（根）'], ['max_attempts','同一形成最大尝试次数'],
];
const FILTERS = [
  ['maximum_price_lag_bars','允许价格落后（根，0–2）','count'],
  ['range_midrank_max','区间宽度最高历史分位','compression'],
  ['true_range_midrank_max','真实波动最高历史分位','compression'],
  ['quote_volume_equal_window_ratio_min','成交金额最低等窗相对值','compression'],
];
const COSTS = [
  ['aggregate_cost_percent','综合成本（完整交易，%）'],
];

function radioGroup(name, title, choices, values) {
  return element('fieldset', {className:'research-strategy-options'}, element('legend', {text:title}),
    Object.entries(choices).map(([value, text]) => {
      const input = element('input', {type:'radio', name, value});
      input.checked = values[name] === value;
      return element('label', {}, input, document.createTextNode(text));
    }));
}

export function createStrategyForm(initial = {}, {onPreview, onChange, onExample, experimentMode=false, diagnosticMode=false} = {}) {
  let values = {...defaults(), ...initial}, busy = false, locked = false;
  const lifetime = new AbortController();
  const form = element('form', {className:'research-strategy-form', 'data-strategy-form':true});
  form.noValidate = true;
  const controls = new Map();
  const families = radioGroup('family', '研究类型', FAMILIES, values);
  families.hidden=experimentMode;
  const directions = radioGroup('direction', '研究方向', {long:'多头情景', short:'空头情景'}, values);
  const basics = element('div', {className:'research-strategy-field-grid'});
  const counts = element('details', {}, element('summary', {text:'形成窗口、期限与重入规则'}));
  const countGrid = element('div', {className:'research-strategy-field-grid'});
  const filters = element('details', {}, element('summary', {text:'方向过滤与压缩条件'}));
  const filterGrid = element('div', {className:'research-strategy-field-grid'});

  function field(parent, name, text, condition = '', kind = 'decimal') {
    const input = element('input', {name, type:kind === 'time' ? 'datetime-local' : 'text',
      inputmode:kind === 'time' ? null : kind === 'count' ? 'numeric' : 'decimal', autocomplete:'off'});
    input.value = values[name] ?? '';
    const label = element('label', {}, document.createTextNode(text), input);
    parent.append(label);
    controls.set(name, {input, label, condition, kind});
    return input;
  }
  BASIC.forEach(([name, text, condition]) => field(basics, name, text, condition));
  COUNTS.forEach(([name, text, condition]) => field(countGrid, name, text, condition, 'count'));
  FILTERS.forEach(([name, text, condition]) => field(filterGrid, name, text,
    condition === 'count' ? '' : condition, condition === 'count' ? 'count' : 'decimal'));
  counts.append(countGrid);

  const align = element('input', {type:'checkbox', name:'require_trigger_alignment'});
  align.checked = Boolean(values.require_trigger_alignment);
  filters.append(element('label', {className:'research-strategy-check'}, align,
    document.createTextNode('同时要求触发周期 EMA / VEGAS 同向')), filterGrid,
    element('p', {text:'主周期固定为日线；压缩阈值仅用于压缩后确认方案。'}));

  const metadata = element('details', {}, element('summary', {text:experimentMode?'配置政策':'规格读取与研究情景窗口'}));
  const metadataGrid = element('div', {className:'research-strategy-field-grid'});
  field(metadataGrid, 'maximum_age_seconds', '目录最大年龄（秒）', '', 'count');
  field(metadataGrid, 'research_validity_seconds', '规格研究情景有效期（秒）', '', 'count');
  field(metadataGrid, 'allocation_cap_percent', '单次建议上限（%，不高于20）');
  metadata.append(metadataGrid);
  if(!diagnosticMode) metadata.append(element('p', {text:'有效期限以已公告的合约规格变更为限。'}));

  function optional(name, title, entries) {
    const checkbox = element('input', {type:'checkbox', name});
    checkbox.checked = Boolean(values[name]);
    const group = element('fieldset', {className:'research-strategy-optional'},
      element('legend', {}, element('label', {className:'research-strategy-check'}, checkbox, document.createTextNode(title))));
    const grid = element('div', {className:'research-strategy-field-grid'});
    entries.forEach(([key, text]) => field(grid, key, text, name));
    group.append(grid);
    return {group, checkbox, grid};
  }
  const costs = optional('use_costs', '计入综合成本预留', COSTS);
  costs.group.append(element('p', {text:'默认合计 1%，包含手续费、资金费与滑点，按完整一笔交易的入场名义金额统一预留一次；分批退出不重复扣除。可调整比例，取消勾选表示显式采用零成本假设。'}));
  if(values.legacy_costs) costs.group.append(element('p',{text:'本次新修订采用综合成本假设；旧版本仍按原逐项口径回放。'}));
  const thesis = element('textarea', {name:'thesis', maxlength:'2000', rows:'3'});
  thesis.value = values.thesis || '';
  const reason = element('textarea', {name:'reason', maxlength:'500', rows:'2'});
  reason.value = values.reason || '';
  const preview = button(experimentMode?'核验三族共同参数':'生成价量研究候选', 'preview', {className:'primary-button'});
  if(diagnosticMode) {
    form.append(directions,element('details',{},element('summary',{text:'三族参数、退出规则与成本'}),
      element('div',{className:'research-strategy-form-tools'},button('填入演示参数','example')),
      families,basics,counts,filters,metadata,costs.group),preview);
  } else form.append(families, directions, element('div', {className:'research-strategy-form-tools'},
    button('填入演示参数', 'example'), element('span', {text:'只评估单个机会，输出建议配置比例；单次上限20%，由你决定是否执行。'})),
    basics, counts, filters, metadata, costs.group,
    element('p',{text:'默认计划数量完整成交，不单独建模部分成交、跳空和深度；分批止盈仍按策略执行。'}),
    element('label', {}, document.createTextNode('本次研究假设'), thesis),
    element('label', {}, document.createTextNode('登记或修订原因（保存时必填）'), reason), preview);

  function collect() {
    const found = Object.fromEntries(new FormData(form));
    for (const name of ['use_costs','require_trigger_alignment']) found[name] = form.elements.namedItem(name).checked;
    return {...values, ...found};
  }
  function condition(entry) {
    if(experimentMode&&['maximum_age_seconds','research_validity_seconds'].includes(entry.input.name)) return false;
    if(experimentMode&&['breakout','trial','compression'].includes(entry.condition)) return true;
    const family = form.elements.namedItem('family').value;
    return !entry.condition || entry.condition === 'breakout' && family !== 'left_trial'
      || entry.condition === 'trial' && family === 'left_trial'
      || entry.condition === 'compression' && family === 'compression_breakout'
      || entry.condition === 'use_costs' && costs.checkbox.checked;
  }
  function visibility() {
    for (const entry of controls.values()) {
      const used = condition(entry);
      entry.label.hidden = !used;
      entry.input.disabled = busy || !used;
    }
    for (const node of form.querySelectorAll('button, input[type=radio], input[type=checkbox], textarea')) {
      node.disabled = busy || locked && ['family','direction'].includes(node.name);
    }
  }
  form.addEventListener('input', (event) => {
    event.target.setCustomValidity?.('');
    if (!busy) { values = collect(); onChange?.(values); }
  }, {signal:lifetime.signal});
  form.addEventListener('change', () => {
    if (!busy) { values = collect(); visibility(); onChange?.(values); }
  }, {signal:lifetime.signal});
  form.addEventListener('click', (event) => {
    const action = event.target.closest('button')?.dataset.strategyAction;
    if (busy) return;
    if (action === 'preview') { values = collect(); onPreview?.(values); }
    if (action === 'example') {
      for (const [name, value] of Object.entries(EXAMPLE)) {
        const input = form.elements.namedItem(name); if (input) input.value = value;
      }
      values = collect(); visibility(); onChange?.(values); onExample?.();
    }
  }, {signal:lifetime.signal});
  form.addEventListener('submit', (event) => {event.preventDefault(); if (!busy) onPreview?.(collect());}, {signal:lifetime.signal});
  visibility();
  return {element:form, values:collect,
    busy(value) { if (value && !busy) values = collect(); busy = value; visibility(); },
    lockIdentity(value) {locked = value; visibility();},
    clearErrors() {for (const input of form.elements) input.setCustomValidity?.('');},
    issue(error) {
      for (const input of form.elements) input.setCustomValidity?.('');
      const input = form.querySelector('[name="' + String(error.field || '').replace(/[^a-z_]/g, '') + '"]');
      if (input) {const details = input.closest('details'); if (details) details.open = true;
        input.setCustomValidity?.(error.message); input.focus(); input.reportValidity?.();}
    },
    destroy() {lifetime.abort();},
  };
}
