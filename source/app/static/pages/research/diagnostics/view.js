import {element,utc} from '../strategy_contracts/elements.js';
import {percent,familyNames,splitNames} from '../experiments/report_model.js';
import {families,outcomeNames,gridCount} from './model.js';

export const action=(text,name,extra={})=>element('button',{type:'button',className:'secondary',text,'data-diagnostic-action':name,...extra});
const cell=(tag,text,extra={})=>element(tag,{text,...extra});
const number=(value,suffix='%')=>value===null||value===undefined?'—':percent(value,suffix);
const valueCell=(value,suffix='%')=>cell('td',number(value,suffix),{title:value===null?'缺少完整结果':String(value)+suffix});
const table=(headers,rows)=>element('div',{className:'diagnostic-table-scroll',tabindex:'0'},element('table',{},
  element('thead',{},element('tr',{},headers.map(v=>cell('th',v,{scope:'col'})))),element('tbody',{},rows)));
export const splitState={inventory_incomplete:'候选清单不完整',coverage_incomplete:'覆盖不完整',insufficient_sample:'时间组不足',insufficient_trades:'完成情景不足',descriptive_only:'描述性结果'};
export function previewView(value) {
  const p=value.protocol,needed=new Set(p.universe.map(s=>[s.asset,s.product,'1d'].join(':')));
  for(const s of p.universe)needed.add([s.asset,s.product,s.timeframe].join(':'));
  return element('section',{'data-diagnostic-preview':true},cell('h3','核验比较范围'),
    cell('p',`${p.universe.length} 个范围 · ${gridCount(p)} 个候选 · 三族共同比较`),
    cell('p',`已选择 ${value.sources.length}/${needed.size} 份价格版本；缺输入仍保留为未知。`),
    cell('p',`综合成本 ${percent(p.costs.round_trip_rate,'%',2)} · 建议投入上限 ${percent(p.allocation_policy.cap_percent)}。`));
}

export function registrationView(registration,execution) {
  const p=registration.request.protocol,available=registration.inputs.receipts.filter(v=>v.status==='verified').length;
  const scope=s=>`${s.asset} ${s.product==='SPOT'?'现货':'永续'} ${s.timeframe==='1d'?'日线':'4H'}`;
  const details=element('details',{},cell('summary',`第 ${registration.attempt_number} 次参数 · ${p.universe.length===1?scope(p.universe[0]):p.universe.length+' 个范围'}`),
    cell('p',`来源核验 ${available}/${registration.inputs.receipts.length}；来源截止 ${utc(registration.source_cutoff)}`),
    cell('p',p.universe.map(scope).join(' · ')),
    ...Object.entries(splitNames).map(([key,label])=>cell('p',`${label}：${utc(p[key].start)} 至 ${utc(p[key].end)}`)),
    element('dl',{className:'diagnostic-provenance'},cell('dt','参数记录'),cell('dd',registration.registration_id),
      cell('dt','来源清单'),cell('dd',registration.input_manifest_hash),
      ...(execution?[cell('dt','执行记录'),cell('dd',execution.attempt.execution_id)]:[])));
  return details;
}

export function progressView(execution) {
  const phases={verifying_frozen_sources:'核验冻结来源',publishing_candidate_batches:'计算并保存候选',
    rebuilding_published_candidates:'重建核对全部候选',publishing_verified_report:'发布核验报告',starting:'任务启动'};
  const status={queued:'排队中',running:phases[execution.job.phase]||'诊断进行中',published:'报告已发布',failed:'执行失败',interrupted:'执行中断'}[execution.status];
  const root=element('section',{'data-diagnostic-progress':execution.status,'aria-live':'polite'},cell('strong',status),
    cell('span',`已保存 ${execution.published_candidates} 个候选`));
  if(['queued','running'].includes(execution.status))root.append(element('progress',{max:'100',value:String(execution.job.progress),'aria-label':status}));
  if(['failed','interrupted'].includes(execution.status))root.append(cell('p','已保存的记录保持，可读取状态或显式重新运行。'));
  return root;
}

export function reportView(envelope,{split='test',cohort='primary_subsample',universe=[]}={}) {
  const report=envelope.report,window=report.splits[split],sample=window[cohort];
  const root=element('article',{'data-diagnostic-report':envelope.report_id},
    element('header',{},cell('h3',`${splitNames[split]} · ${splitState[window.status]}`),cell('span','历史归档诊断 · 非实盘收益')),
    cell('p',`${universe.length===1?`${universe[0].asset} ${universe[0].product==='SPOT'?'现货':'永续'} ${universe[0].timeframe==='1d'?'日线':'4H'}`:universe.length+' 个范围'} · 发布于 ${utc(envelope.published_at)}`),
    cell('p',`${sample.received_candidates}/${sample.expected_candidates} 个候选 · ${window.primary_time_groups} 个固定时间组 · 隔离 ${window.purged_candidates} 个`),
    element('nav',{'aria-label':'诊断分窗'},...Object.entries(splitNames).map(([key,label])=>action(label,'split',{'data-split':key,'aria-pressed':key===split}))),
    element('nav',{'aria-label':'诊断样本'},action('固定期限子样本','cohort',{'data-cohort':'primary_subsample','aria-pressed':cohort==='primary_subsample'}),
      action('完整重叠清单','cohort',{'data-cohort':'all_nonpurged','aria-pressed':cohort==='all_nonpurged'})));
  root.append(table(['方案','已知 / 未知','完成情景','已知均值','全清单均值'],families.map(f=>{
    const v=sample.arms[f];return element('tr',{'data-diagnostic-family':f},cell('th',familyNames[f],{scope:'row'}),
      cell('td',`${v.known} / ${v.unknown}`),cell('td',v.trades),valueCell(v.known_mean_net_return_percent),valueCell(v.all_opportunity_mean_net_return_percent));
  })));
  const observations=sample.price_outcomes;
  root.append(element('details',{},cell('summary','价格扩张与持续性'),cell('p',`完整观察 ${observations.known}，缺覆盖 ${observations.unknown}`),
    table(['区间 / ATR','最大收盘变化 / ATR','最长箱上收盘','最长箱下收盘'],[element('tr',{},
      valueCell(observations.known_mean_high_low_range_over_frozen_atr,' 倍'),
      valueCell(observations.known_mean_maximum_absolute_close_change_over_frozen_atr,' 倍'),
      valueCell(observations.known_mean_longest_upper_close_run,' 根'),valueCell(observations.known_mean_longest_lower_close_run,' 根'))])));
  root.append(element('details',{},cell('summary','三族配对增量与持仓偏离'),
    table(['相对基线','完整 / 未知配对','已知均差','全清单均差'],families.slice(1).map(f=>{
      const v=sample.comparisons[f];return element('tr',{},cell('th',familyNames[f]),cell('td',`${v.complete_pairs} / ${v.unknown_pairs}`),
        valueCell(v.known_mean_delta_percentage_points,' 个百分点'),valueCell(v.all_opportunity_mean_delta_percentage_points,' 个百分点'));
    })),table(['方案','有效 / 缺失持仓段','平均 MAE 边界','平均 MFE 边界'],families.map(f=>{
      const v=sample.arms[f],bounds=value=>value?value.map(x=>number(x)).join(' 至 '):'—';
      return element('tr',{},cell('th',familyNames[f]),cell('td',`${v.excursion_attempts} / ${v.unavailable_excursion_attempts}`),
        cell('td',bounds(v.known_mean_adverse_bounds_percent)),cell('td',bounds(v.known_mean_favorable_bounds_percent)));
    }))));
  return root;
}

export function candidatePageView(page,selected) {
  const root=element('section',{'data-diagnostic-candidates':true},cell('h3','逐候选核对'),
    table(['UTC / 范围',...families.map(f=>familyNames[f])],page.items.map(v=>element('tr',{},
      element('th',{scope:'row'},action(`${utc(v.decision_at)} · ${v.series.asset} ${v.series.product} ${v.series.timeframe}`,'candidate',
        {'data-offset':v.offset,'aria-pressed':selected===v.offset})),...families.map(f=>{
          const arm=v.arms.find(a=>a.family===f);return cell('td',arm.status==='completed'?number(arm.net_return_percent):outcomeNames[arm.status]);
        })))),element('nav',{},action('上一页','prev',{disabled:page.offset===0}),
      cell('span',`${page.offset+1}–${page.offset+page.items.length} / ${page.total_candidates}`),action('下一页','next',{disabled:page.next_offset===null})));
  return root;
}

const eventNames={signal:'收盘触发',entry:'计划入场',partial_target:'分批止盈',final_target:'末目标',protective_stop:'保护止损',
  time_exit:'到期退出',trailing_update:'更新跟踪位',ambiguous_exit:'同柱顺序未知',coverage_gap:'缺柱',preentry_invalidated:'入场前收盘失效',
  entry_cancelled:'取消入场',small_partial_retained:'保留尾仓',unexecutable_exit:'退出不可核验'};
export function detailView(envelope,{family='price_breakout',eventPage=0}={}) {
  const value=envelope.candidate,arm=value.arms.find(a=>a.family===family),root=element('section',{'data-diagnostic-detail':true},
    cell('h3',`${value.series.asset} · ${utc(value.decision_at)}`),element('nav',{},...families.map(f=>action(familyNames[f],'detail-family',{'data-family':f,'aria-pressed':family===f}))),
    cell('p',`${outcomeNames[arm.status]}${arm.status==='completed'?` · 情景净收益 ${number(arm.net_return_percent)}`:''}`));
  if(arm.geometry)root.append(table(['触发','初始保护','首目标','末目标'],[element('tr',{},...['trigger_price','stop_price','first_target','final_target'].map(k=>valueCell(arm.geometry[k],' USDT')))]));
  const events=arm.events.slice(eventPage*30,(eventPage+1)*30);
  if(events.length)root.append(table(['UTC','事件','计划成交价','归一化数量'],events.map(e=>element('tr',{},cell('td',utc(new Date(e.observed_at_ms).toISOString())),
    cell('td',eventNames[e.kind]||'路径事件'),valueCell(e.model_fill_price,' USDT'),cell('td',e.quantity??'—')))),
    element('nav',{},action('前30条','events-prev',{disabled:eventPage===0}),cell('span',`${eventPage*30+1}–${eventPage*30+events.length} / ${arm.events.length}`),
      action('后30条','events-next',{disabled:(eventPage+1)*30>=arm.events.length})));
  else root.append(cell('p','该方案没有已记录的入场或退出事件。'));
  return root;
}
