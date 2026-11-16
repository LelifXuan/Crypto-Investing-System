import {element,utc} from '../strategy_contracts/elements.js';
import {families,familyNames,splitNames,splitStates,outcomeNames,percent,checkedReport} from './report_model.js';

const cell=(tag,text,attributes={})=>element(tag,{text,...attributes});
function value(value,suffix='%') {
  return cell('td',percent(value,suffix),{title:value===null?'没有完整评估值':`完整值：${value}${suffix}`});
}
function table(headers,rows) {
  return element('div',{className:'experiment-table-scroll',tabindex:'0','aria-label':'实验结果比较表'},
    element('table',{},element('thead',{},element('tr',{},headers.map(h=>cell('th',h,{scope:'col'})))),element('tbody',{},rows)));
}
export function reportView(report,{registration=null}={}) {
  checkedReport(report,report.registration_id);
  const root=element('article',{'data-experiment-report':report.report_id});
  const parameters=registration?.registration_id===report.registration_id&&registration.protocol_hash===report.protocol_hash?registration.protocol:null;
  root.append(element('header',{},cell('h3',`实验报告 · 第${report.report_number}版`),
    cell('p',`冻结于 ${utc(report.recorded_at)}。已登记 ${report.total_registered_opportunities} 个机会，已有评估 ${report.evaluated_opportunities} 个。`)),
    cell('p','已登记机会 · 未加杠杆情景收益。'),
    cell('p',`综合成本 ${percent(report.metrics.costs.round_trip_rate,'%',2)}，按每次入场名义金额预留一次，分批退出不重复计费；配置比例不参与收益加权。`),
    cell('p','表格可左右滑动查看完整列。',{className:'experiment-mobile-hint'}));
  if(!parameters)root.append(cell('p','参数详情暂不可读；以下仍保留这份独立冻结报告，时间分窗边界待参数回读后核对。'));
  else {
    const p=parameters.arms[0].parameters;
    root.append(element('details',{},cell('summary','三族共用的退出、期限与成本口径'),
      cell('p',`等待${p.wait_bars}根，最长持有${p.holding_bars}根，冷却${p.cooldown_bars}根，最多${p.max_attempts}次尝试。初始止损缓冲${p.stop_atr} ATR，首目标${p.first_target_r} R，末目标${p.final_target_r} R，首目标退出比例${p.first_exit_fraction}，分批后跟踪${p.trail_atr} ATR。`),
      cell('p',`最长结果期限${parameters.maximum_outcome_bars}根；窗口边缘隔离${parameters.embargo_bars}根；最少非重叠时间组${parameters.minimum_time_groups}个。`)));
  }
  for(const name of Object.keys(splitNames)) {
    const split=report.metrics.splits[name];
    const section=element('section',{'data-experiment-split':name});
    section.append(cell('h4',`${splitNames[name]} · ${splitStates[split.status]}`),
      cell('p',`纳入 ${split.episodes} 个机会；按登记时钟隔离 ${split.purged_by_registered_clock} 个；非重叠时间组 ${split.non_overlapping_time_groups} 个。`));
    if(parameters)section.append(cell('p',`UTC ${utc(parameters[name].start)} 至 ${utc(parameters[name].end)}，不含结束时刻。`));
    section.append(table(['方案','已知 / 未知','交易 / 未交易','已知子集均值','全清单均值'],families.map(family=>{
      const arm=split.arms[family];
      return element('tr',{'data-experiment-arm':family},cell('th',familyNames[family],{scope:'row'}),
        cell('td',`${arm.known} / ${arm.unknown}`),cell('td',`${arm.trades} / ${arm.no_trade}`),
        value(arm.known_mean_net_return_percent),value(arm.all_opportunity_mean_net_return_percent));
    })));
    section.append(table(['相对价格突破基线','完整配对 / 未知','完整配对均差','全清单均差'],families.slice(1).map(family=>{
      const pair=split.paired_comparisons[family];
      return element('tr',{},cell('th',familyNames[family],{scope:'row'}),cell('td',`${pair.complete_pairs} / ${pair.unknown_pairs}`),
        value(pair.mean_delta_on_complete_pairs_percentage_points,'个百分点'),value(pair.all_opportunity_mean_delta_percentage_points,'个百分点'));
    })));
    section.append(element('details',{},cell('summary','结果覆盖明细'),...families.map(family=>
      cell('p',`${familyNames[family]}：${Object.entries(outcomeNames).map(([status,label])=>`${label} ${split.arms[family].outcome_status_counts[status]}`).join('；')}`))));
    root.append(section);
  }
  root.append(cell('p',`已知本地参数尝试 ${report.local_attempts_known} 次；本方案是第${report.parameter_attempt_number}次，申报此前尝试 ${report.declared_previous_attempts} 次。站外尝试数未经独立核验。`),
    cell('p','压缩方案与基线的差别同时包含压缩和确认条件，不能把差值全部归因于单一指标。'),
    element('details',{},cell('summary','报告与输入版本'),element('pre',{text:JSON.stringify({report_id:report.report_id,registration_id:report.registration_id,protocol_hash:report.protocol_hash,input_manifest_hash:report.input_manifest_hash,report_hash:report.report_hash},null,2)})));
  return root;
}
