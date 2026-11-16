// Financial inputs remain strings. Only counts, ages and decimal exponents use Number.
export const FAMILIES = {
  price_breakout: '价格突破基线', compression_breakout: '压缩后确认突破', left_trial: '关键位置试探',
};
const PRICE_ID = /^research-price:[0-9a-f]{64}$/;
const ATTEMPT_ID = /^research-attempt:[0-9a-f]{32}$/;
const clockKey=(value)=>typeof value==='string'?value.replace(/\+00:00$/,'Z')
  .replace(/(\.\d*?)0+Z$/,'$1Z').replace(/\.Z$/,'Z'):value;
export const sameClock=(left,right)=>clockKey(left)===clockKey(right);

export function scopeFromState(state) {
  const asset = state.asset, product = state.product, timeframe = state.timeframe;
  const matches = (series, period) => series && series.asset === asset && series.product === product
    && series.timeframe === period && series.provider === 'okx' && series.quote === 'USDT'
    && series.bar_timezone === 'UTC';
  const find = (period) => state.data?.prices?.find((view) =>
    matches(view.series, period) && matches(view.snapshot?.analysis?.series, period))?.snapshot;
  const trigger = find(timeframe), primary = find('1d');
  const liquidity = state.liquidity?.asset === asset && state.liquidity?.product === product ? state.liquidity : null;
  const attempts = [...new Set((liquidity?.sources || []).map((item) => item.attempt_id)
    .filter((identity) => ATTEMPT_ID.test(identity)))].slice(0, 2);
  const asOf = state.data?.generated_at;
  const series = {provider:'okx', asset, quote:'USDT', product, timeframe, bar_timezone:'UTC'};
  const ready = Boolean(PRICE_ID.test(trigger?.snapshot_id) && PRICE_ID.test(primary?.snapshot_id)
    && asOf && Number.isFinite(Date.parse(asOf)));
  return {series, asset, product, timeframe, asOf, snapshotId:trigger?.snapshot_id || null,
    primarySnapshotId:primary?.snapshot_id || null, attemptIds:attempts, ready,
    key:[asset, product, timeframe].join(':'),
    binding:JSON.stringify([asset, product, timeframe, trigger?.snapshot_id, primary?.snapshot_id, clockKey(asOf)])};
}

export function defaults() {
  return {family:'price_breakout', direction:'long', confirmation_closes:'1', cooldown_bars:'0',
    max_attempts:'1', require_trigger_alignment:true, maximum_price_lag_bars:'0',
    maximum_age_seconds:'3600', research_validity_seconds:'2592000',
    use_costs:true, aggregate_cost_percent:'1', allocation_cap_percent:'20', window_days:'14'};
}

export function scopeFromTerms(terms) {
  const source = terms.sources, series = structuredClone(source.series);
  const {asset, product, timeframe} = series;
  return {series, asset, product, timeframe, asOf:source.as_of, snapshotId:source.snapshot_id,
    primarySnapshotId:source.primary_snapshot_id, attemptIds:[terms.instrument.source_attempt_id], ready:true,
    key:[asset,product,timeframe].join(':'),
    binding:JSON.stringify([asset,product,timeframe,source.snapshot_id,source.primary_snapshot_id,clockKey(source.as_of)])};
}

// Only an explicit rejection of the first attempt proves that no record was
// accepted. Once an outcome is uncertain, later errors cannot erase its UUID.
export function explicitWriteRejection(error) {
  let detail;
  try { detail = JSON.parse(error.message).detail; } catch { return false; }
  if (Array.isArray(detail)) return true;
  return new Set(['insufficient role','missing bearer token','invalid bearer token','user inactive or not found',
    'strategy_idempotency_conflict','strategy_clock_regression','strategy_close_requires_existing_strategy',
    'strategy_not_found','strategy_revision_conflict','strategy_already_closed',
    'strategy_market_direction_or_family_cannot_change','strategy_source_archives_not_verifiable',
    'strategy_instrument_not_verifiable_at_registration']).has(detail);
}

export function verifyReceipt(receipt, pending) {
  if (!receipt?.revision_id?.match(/^research-strategy-revision:[0-9a-f]{64}$/)
    || !receipt?.strategy_id?.match(/^research-strategy:[0-9a-f]{64}$/)
    || receipt.request?.request_id !== pending.body.request_id
    || (pending.strategyId && receipt.strategy_id !== pending.strategyId)
    || (receipt.previous_revision_id || null) !== (pending.body.expected_revision_id || null)
    || (receipt.request.operation || 'write') !== pending.body.operation
    || receipt.request.reason !== pending.body.reason
    || !submittedMatches(receipt.request, pending.body)
    || (pending.body.operation === 'write' && JSON.stringify(receipt.proposal?.terms) !== JSON.stringify(receipt.request.terms))) {
    throw new Error('strategy_receipt_binding_mismatch');
  }
  return receipt;
}

function submittedMatches(actual, expected, key='') {
  if(expected===null||typeof expected==='boolean'||typeof expected==='number') return actual===expected;
  if(typeof expected==='string') {
    if(['as_of','observed_at'].includes(key)) return clockKey(actual)===clockKey(expected);
    // Exact Decimal wire values may use exponents or trailing zeros.
    const money=new Set(['buffer_atr','stop_atr','max_chase_atr','zone_fraction','first_target_r','final_target_r',
      'first_exit_fraction','trail_atr','range_midrank_max','true_range_midrank_max','quote_volume_equal_window_ratio_min',
      'entry_fee_rate','exit_fee_rate','entry_slippage_rate','stop_slippage_rate','holding_cost_rate_reserve',
      'equity','available_capital','risk_fraction','loss_limit','remaining_portfolio_risk','remaining_asset_risk','remaining_notional','leverage','round_trip_rate','cap_percent']);
    const normalized=(value)=>plainDecimal(value).replace(/^0+(?=[0-9])/,'').replace(/(\.[0-9]*?)0+$/,'$1').replace(/\.$/,'');
    return money.has(key)&&typeof actual==='string'?normalized(actual)===normalized(expected):actual===expected;
  }
  if(!actual||typeof actual!=='object') return false;
  return Object.entries(expected).every(([name,value])=>submittedMatches(actual[name],value,name));
}

export const EXAMPLE = Object.freeze({
  buffer_atr:'0.5', stop_atr:'1', max_chase_atr:'1', zone_fraction:'0.2', wait_bars:'3',
  holding_bars:'12', first_target_r:'1', final_target_r:'2', first_exit_fraction:'0.5', trail_atr:'1.5',
  confirmation_closes:'2', cooldown_bars:'1', max_attempts:'1', range_midrank_max:'0.2',
  true_range_midrank_max:'0.2', quote_volume_equal_window_ratio_min:'1',
});

export class FormIssue extends Error {
  constructor(field, message) { super(message); this.field = field; }
}
function decimal(values, name) {
  const value = typeof values[name] === 'string' ? values[name].trim() : '';
  if (!/^(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,3})?$/.test(value) || value.length > 360) {
    throw new FormIssue(name, '请填写十进制数值，不使用逗号或百分号。');
  }
  return value;
}

export function plainDecimal(value) {
  if (typeof value !== 'string') throw new FormIssue('thesis', '保存的金额不是精确字符串，请重新读取版本。');
  const match = /^([0-9]+)(?:\.([0-9]+))?[eE]([+-]?[0-9]{1,3})$/.exec(value);
  if (!match) return value;
  const digits = match[1] + (match[2] || '');
  const point = match[1].length + Number(match[3]);
  if (point <= 0) return '0.' + '0'.repeat(-point) + digits;
  if (point >= digits.length) return digits + '0'.repeat(point - digits.length);
  return digits.slice(0, point) + '.' + digits.slice(point);
}

export function valuesFromTerms(terms) {
  const countFields = new Set(['confirmation_closes','wait_bars','holding_bars','cooldown_bars','max_attempts',
    'maximum_price_lag_bars','max_age_seconds']);
  const values = {...defaults(), family:terms.parameters.family, direction:terms.direction,
    thesis:terms.thesis, window_days:String(terms.sources.window_days), reason:''};
  for (const group of [terms.parameters, terms.filters, terms.costs]) {
    for (const [key, value] of Object.entries(group || {})) {
      if (typeof value === 'boolean') values[key] = value;
      else if (typeof value === 'number' && countFields.has(key) && Number.isInteger(value)) values[key] = String(value);
      else if (typeof value === 'number') throw new FormIssue(key, '保存的金额不是精确字符串，请重新读取版本。');
      else if (typeof value === 'string') values[key] = plainDecimal(value);
    }
  }
  const bundled=terms.costs?.basis==='round_trip_entry_notional';
  values.aggregate_cost_percent=bundled?shiftDecimal(terms.costs.round_trip_rate,2):'1';
  values.use_costs=values.aggregate_cost_percent!=='0';
  values.legacy_costs=Boolean(terms.costs&&!bundled);
  values.allocation_cap_percent=plainDecimal(terms.allocation_policy?.cap_percent ?? '20');
  values.maximum_age_seconds = String(terms.instrument.maximum_age_seconds);
  values.research_validity_seconds = String(terms.instrument.research_validity_seconds);
  return values;
}
function count(values, name) {
  const value = String(values[name] ?? '').trim();
  if (!/^[0-9]{1,7}$/.test(value)) throw new FormIssue(name, '请填写整数。');
  return Number(value);
}

export function catalogLookup(values, scope) {
  if (!scope.ready) throw new FormIssue('family', '需要同市场的日线与所选周期价格版本。');
  return {series:scope.series, source_attempt_ids:scope.attemptIds, as_of:scope.asOf,
    maximum_age_seconds:count(values, 'maximum_age_seconds'),
    research_validity_seconds:count(values, 'research_validity_seconds')};
}

export function strategyParametersConfiguration(values) {
  const family = values.family;
  if (!Object.hasOwn(FAMILIES, family)) throw new FormIssue('family', '请选择策略类型。');
  if (!['long', 'short'].includes(values.direction)) throw new FormIssue('direction', '请选择研究方向。');
  const trial = family === 'left_trial', compressed = family === 'compression_breakout';
  const parameters = {
    version:'liquid-strategy-parameters-v1', family,
    buffer_atr:trial ? '0' : decimal(values, 'buffer_atr'),
    stop_atr:decimal(values, 'stop_atr'),
    max_chase_atr:trial ? '0' : decimal(values, 'max_chase_atr'),
    zone_fraction:trial ? decimal(values, 'zone_fraction') : '0.5',
    confirmation_closes:compressed ? count(values, 'confirmation_closes') : 1,
  };
  for (const name of ['wait_bars', 'holding_bars', 'cooldown_bars', 'max_attempts']) parameters[name] = count(values, name);
  for (const name of ['first_target_r', 'final_target_r', 'first_exit_fraction', 'trail_atr']) parameters[name] = decimal(values, name);
  const filters = {version:'strategy-price-filters-v1', require_trigger_alignment:Boolean(values.require_trigger_alignment),
    maximum_price_lag_bars:count(values, 'maximum_price_lag_bars'),
    range_midrank_max:compressed ? decimal(values, 'range_midrank_max') : '0',
    true_range_midrank_max:compressed ? decimal(values, 'true_range_midrank_max') : '0',
    quote_volume_equal_window_ratio_min:compressed ? decimal(values, 'quote_volume_equal_window_ratio_min') : '0'};
  const costs={version:'aggregate-round-trip-cost-v1',basis:'round_trip_entry_notional',
    round_trip_rate:values.use_costs?shiftDecimal(decimal(values,'aggregate_cost_percent'),-2):'0'};
  return {filters, parameters, direction:values.direction, costs,
    allocation_policy:{version:'opportunity-allocation-policy-v1',cap_percent:decimal(values,'allocation_cap_percent')}};
}

export function strategyConfiguration(values) {
  const configuration = strategyParametersConfiguration(values);
  const thesis = String(values.thesis || '').trim();
  if (!thesis) throw new FormIssue('thesis', '请记录本次研究假设。');
  return {...configuration, thesis};
}

export function buildTerms(values, scope, projection) {
  if (!scope.ready || !projection || projection.status !== 'available') {
    throw new FormIssue('family', '规格或价格来源尚未核验，请先读取当前证据。');
  }
  const citation=projection.request;
  const same=Object.keys(scope.series).every(key=>citation.series?.[key]===scope.series[key]);
  if(!same||!sameClock(citation.as_of,scope.asOf)||!scope.attemptIds.includes(citation.source_attempt_id)) {
    throw new FormIssue('family','规格引用与当前选择不一致，请重新读取证据。');
  }
  return {version:'research-opportunity-terms-v1',sources:{series:scope.series, snapshot_id:scope.snapshotId, primary_snapshot_id:scope.primarySnapshotId,
    primary_timeframe:'1d', window_days:count(values, 'window_days'), as_of:scope.asOf},
    instrument:structuredClone(citation), ...strategyConfiguration(values)};
}

export function canRegister(proposal) {
  const price = proposal?.price_qualification;
  return Boolean(price?.checks?.published_roots === 'pass' && price?.checks?.archive_reconstruction === 'pass'
    && price?.formation && proposal?.instrument_projection?.status === 'available');
}

export function failureText(error) {
  try { const detail = JSON.parse(error.message).detail; return typeof detail === 'string' ? detail : '输入格式未通过校验，请核对表单。'; }
  catch { return error?.name === 'AbortError' ? '读取已取消。' : '本次请求未完成，请重试。'; }
}

export function shiftDecimal(value, places) {
  const plain=plainDecimal(value),match=/^([0-9]+)(?:\.([0-9]+))?$/.exec(plain);
  if(!match) throw new FormIssue('aggregate_cost_percent','请填写十进制综合成本百分比。');
  const digits=match[1]+(match[2]||''),point=match[1].length+places;
  const expanded=point<=0?'0.'+'0'.repeat(-point)+digits:point>=digits.length?digits+'0'.repeat(point-digits.length):digits.slice(0,point)+'.'+digits.slice(point);
  return expanded.replace(/^0+(?=[0-9])/,'').replace(/(\.[0-9]*?)0+$/,'$1').replace(/\.$/,'');
}
