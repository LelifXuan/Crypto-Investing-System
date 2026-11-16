import {strategyConfiguration,buildTerms,valuesFromTerms,FormIssue,sameClock,plainDecimal} from '../strategy_contracts/model.js';

export const REGISTRATION=/^research-experiment:[0-9a-f]{64}$/;
export const OPPORTUNITY=/^research-experiment-opportunity:[0-9a-f]{64}$/;
export const families=['price_breakout','compression_breakout','left_trial'];
export const sameScope=(left,right)=>Boolean(left&&right&&['provider','asset','quote','product','timeframe','bar_timezone'].every(k=>left[k]===right[k]));
export function integer(values,key,max=5000) {
  const text=String(values[key]??'').trim();
  if(!/^\d{1,16}$/.test(text)||!Number.isSafeInteger(Number(text))||Number(text)>max) throw new FormIssue(key,'请填写范围内的整数。');
  return Number(text);
}
export function utcInput(value,key) {
  if(typeof value!=='string'||!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)$/.test(value)
    ||!Number.isFinite(Date.parse(value))||new Date(value).toISOString().slice(0,19)!==value.slice(0,19)) throw new FormIssue(key,'请填写有效的UTC时刻，如2026-10-24T00:00:00Z。');
  return value.replace(/\+00:00$/,'Z');
}
export function buildProtocol(values,extras,universe,{campaignId,previous=null,configuration=strategyConfiguration}={}) {
  if(!universe.length) throw new FormIssue('universe','至少选择一个研究市场。');
  const arms=families.map(family=>configuration({...values,family}));
  const windows=Object.fromEntries(['development','validation','test'].map(name=>[name,
    {start:utcInput(extras[`${name}_start`],`${name}_start`),end:utcInput(extras[`${name}_end`],`${name}_end`)}]));
  for(const name of Object.keys(windows)) if(Date.parse(windows[name].start)>=Date.parse(windows[name].end)) throw new FormIssue(`${name}_end`,'结束时刻必须晚于开始时刻。');
  if(Date.parse(windows.development.end)>Date.parse(windows.validation.start)||Date.parse(windows.validation.end)>Date.parse(windows.test.start)) throw new FormIssue('test_start','三个窗口必须依次排列且不重叠。');
  const maximum=integer(extras,'maximum_outcome_bars');
  if(!maximum||!integer(extras,'minimum_time_groups',1000000)) throw new FormIssue('maximum_outcome_bars','结果期限和最少时间组必须大于0。');
  for(const arm of arms) {
    const p=arm.parameters;
    if(maximum<p.wait_bars+p.max_attempts*(p.holding_bars+p.cooldown_bars+2)) throw new FormIssue('maximum_outcome_bars','结果期限不足以覆盖等待、持有、冷却和重入。');
  }
  const protocol={version:'opportunity-experiment-protocol-v1',campaign_id:campaignId,declared_previous_attempts:integer(extras,'declared_previous_attempts',1000000),
    cohort:'prospective_pit',universe:structuredClone(universe),...windows,
    arms:arms.map(({parameters,filters})=>({parameters,filters})),direction:arms[0].direction,
    costs:arms[0].costs,allocation_policy:arms[0].allocation_policy,formation_window_days:integer(values,'window_days',28),
    maximum_outcome_bars:maximum,embargo_bars:integer(extras,'embargo_bars'),minimum_time_groups:integer(extras,'minimum_time_groups',1000000)};
  if(![7,14,28].includes(protocol.formation_window_days)) throw new FormIssue('window_days','形成区间只支持7、14、28日。');
  if(previous) for(const key of ['universe','direction','development','validation','test']) {
    if(!submittedMatches(previous.protocol[key],protocol[key])) throw new FormIssue('test_start','同一实验不能更换范围、方向和窗口；请新建实验。');
    protocol[key]=structuredClone(previous.protocol[key]);
  }
  return protocol;
}
export function protocolValues(registration) {
  const p=registration.protocol;
  const base=p.arms.find(a=>a.parameters.family==='compression_breakout');
  const trial=p.arms.find(a=>a.parameters.family==='left_trial');
  const values=valuesFromTerms({parameters:base.parameters,filters:base.filters,costs:p.costs,direction:p.direction,
    allocation_policy:p.allocation_policy,thesis:'沿用已登记实验参数，在当前同源价格根比较三族',
    sources:{window_days:p.formation_window_days},instrument:{maximum_age_seconds:3600,research_validity_seconds:2592000}});
  values.zone_fraction=trial.parameters.zone_fraction;
  return values;
}
export function termsForProtocol(registration,scope,projection) {
  const p=registration.protocol;
  if(p.version!=='opportunity-experiment-protocol-v1'||p.cohort!=='prospective_pit'||!p.universe.some(s=>sameScope(s,scope.series))) throw new FormIssue('universe','当前市场不在该事前实验范围内。');
  const values=protocolValues(registration);
  return p.arms.map(arm=>({...buildTerms({...values,family:arm.parameters.family},scope,projection),
    parameters:structuredClone(arm.parameters),filters:structuredClone(arm.filters),costs:structuredClone(p.costs),allocation_policy:structuredClone(p.allocation_policy),thesis:registration.request.reason}));
}
export function checkRegistration(value,id=null) {
  if(!REGISTRATION.test(value?.registration_id)||(id&&value.registration_id!==id)||value?.version!=='research-experiment-registration-v2'
    ||value.protocol?.version!=='opportunity-experiment-protocol-v1'||value.protocol?.cohort!=='prospective_pit') throw new Error('experiment_registration_unavailable_or_legacy');
  return value;
}
const money=new Set(['buffer_atr','stop_atr','max_chase_atr','zone_fraction','first_target_r','final_target_r','first_exit_fraction','trail_atr',
  'range_midrank_max','true_range_midrank_max','quote_volume_equal_window_ratio_min','round_trip_rate','cap_percent']);
export function submittedMatches(actual,expected,key='') {
  if(typeof expected==='string') {
    if(['start','end','as_of'].includes(key)) return sameClock(actual,expected);
    if(money.has(key)) {
      if(typeof actual!=='string') return false;
      const normalized=value=>plainDecimal(value).replace(/^0+(?=\d)/,'').replace(/(\.\d*?)0+$/,'$1').replace(/\.$/,'');
      return normalized(actual)===normalized(expected);
    }
    return actual===expected;
  }
  if(expected===null||typeof expected!=='object') return actual===expected;
  if(!actual||typeof actual!=='object'||Array.isArray(expected)&&(!Array.isArray(actual)||actual.length!==expected.length)) return false;
  return Object.entries(expected).every(([name,value])=>submittedMatches(actual[name],value,name));
}
