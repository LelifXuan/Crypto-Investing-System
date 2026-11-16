import {buildProtocol,submittedMatches} from '../experiments/model.js';
import {FormIssue,sameClock,strategyParametersConfiguration} from '../strategy_contracts/model.js';

export const families=['price_breakout','compression_breakout','left_trial'];
export const registrationPattern=/^research-diagnostic:[0-9a-f]{64}$/;
export const executionPattern=/^research-diagnostic-execution:[0-9a-f]{64}$/;
const reportPattern=/^research-diagnostic-report:[0-9a-f]{64}$/;
const hash=/^[0-9a-f]{64}$/;
const pricePattern=/^research-price:[0-9a-f]{64}$/;
const count=(value,max=250000)=>Number.isSafeInteger(value)&&value>=0&&value<=max;
const timestamp=value=>typeof value==='string'&&Number.isFinite(Date.parse(value));
const duration=series=>series.timeframe==='4h'?14400000:series.timeframe==='1d'?86400000:NaN;
const zero=value=>typeof value==='string'&&/^[+-]?0(?:\.0*)?(?:[eE][+-]?\d+)?$/.test(value);
const decimal=value=>value===null||typeof value==='string'&&value.length<=1200&&/^[+-]?\d+(?:\.\d*)?(?:[eE][+-]?\d{1,4})?$/.test(value);
export const outcomeNames={completed:'情景已结束',no_trade:'未触发',open:'持有中',waiting:'等待触发',source_unavailable:'缺输入',ambiguous:'顺序未知',coverage_gap:'行情缺柱',unexecutable:'不可执行',filtered:'未通过条件',purged:'窗口隔离'};
export const sameSeries=(a,b)=>a&&b&&['provider','asset','quote','product','timeframe','bar_timezone'].every(k=>a[k]===b[k]);

export function checkedInputIndex(value) {
  if(value?.version!=='historical-diagnostic-input-index-v1'||!timestamp(value.as_of)||value.items?.length!==16
    ||value.verification!=='references_only_archives_checked_on_registration') throw new Error('diagnostic_input_index_invalid');
  const keys=new Set();
  for(const item of value.items) {
    const series=item.series,key=series&&[series.asset,series.product,series.timeframe].join(':');
    if(!series||series.provider!=='okx'||series.quote!=='USDT'||series.bar_timezone!=='UTC'
      ||!['BTC','ETH','HYPE','OKB'].includes(series.asset)||!['SPOT','SWAP'].includes(series.product)
      ||!Number.isFinite(duration(series))||keys.has(key)||!['published','unavailable'].includes(item.status)) throw new Error('diagnostic_input_index_scope_invalid');
    keys.add(key);
    if(item.status==='published'&&(!pricePattern.test(item.snapshot_id)||!timestamp(item.published_at)||!timestamp(item.source_known_at)
      ||Date.parse(item.source_known_at)>Date.parse(value.as_of)||!count(item.closed_bars,5000)||item.closed_bars<1)) throw new Error('diagnostic_input_reference_invalid');
    if(item.status==='unavailable'&&(item.snapshot_id!==null||!item.reason))throw new Error('diagnostic_input_reference_invalid');
  }
  return value;
}

export function gridCount(protocol) {
  return protocol.universe.reduce((total,series)=>total+['development','validation','test'].reduce((n,name)=>
    n+(Date.parse(protocol[name].end)-Date.parse(protocol[name].start))/duration(series),0),0);
}

export function buildDiagnosticProtocol(values,extras,universe,{campaignId,previous=null,now=Date.now()}={}) {
  if(!count(now,Number.MAX_SAFE_INTEGER)) throw new FormIssue('test_end','无法核验当前UTC时钟。');
  const protocol=buildProtocol(values,extras,universe,{campaignId,previous,configuration:strategyParametersConfiguration});
  protocol.version='historical-price-diagnostic-protocol-v1';
  protocol.cohort='archive_prefix_diagnostic';
  protocol.point_in_time_claim=false;
  for(const series of protocol.universe) {
    if(series.provider!=='okx'||series.quote!=='USDT'||series.bar_timezone!=='UTC'
      ||!['BTC','ETH','HYPE','OKB'].includes(series.asset)||!['SPOT','SWAP'].includes(series.product)
      ||!Number.isFinite(duration(series))) throw new FormIssue('universe','请选择支持的现货/永续和日线/4H范围。');
    for(const name of ['development','validation','test']) for(const edge of ['start','end']) {
      const value=Date.parse(protocol[name][edge]);
      if(value% duration(series)!==0) throw new FormIssue(`${name}_${edge}`,'窗口需对齐原生UTC收盘：日线00:00，4H为00/04/08/12/16/20时。');
      if(value>now) throw new FormIssue(`${name}_${edge}`,'历史诊断窗口必须已经结束。');
    }
  }
  const keys=protocol.universe.map(s=>[s.asset,s.product,s.timeframe].join(':'));
  if(keys.length>16||new Set(keys).size!==keys.length) throw new FormIssue('universe','市场范围重复或超过16项。');
  const total=gridCount(protocol);
  if(!count(total)||total<1) throw new FormIssue('test_end','候选总数须在1–250000之间，请缩小时间或市场范围。');
  return protocol;
}

export function sourceSelections(scope) {
  const sources=[];
  if(pricePattern.test(scope.snapshotId)) sources.push({series:structuredClone(scope.series),snapshot_id:scope.snapshotId});
  if(scope.timeframe!=='1d'&&pricePattern.test(scope.primarySnapshotId)) sources.push({
    series:{...scope.series,timeframe:'1d'},snapshot_id:scope.primarySnapshotId});
  return sources;
}

export function checkedRegistration(value,expected=null) {
  if(value?.version!=='historical-diagnostic-registration-v1'||!registrationPattern.test(value.registration_id)
    ||value.request?.protocol?.version!=='historical-price-diagnostic-protocol-v1'
    ||value.request?.protocol?.cohort!=='archive_prefix_diagnostic'||value.point_in_time_claim!==false
    ||value.authority!=='none'||!hash.test(value.protocol_hash)||!hash.test(value.input_manifest_hash)
    ||!timestamp(value.source_cutoff)||!timestamp(value.recorded_at)
    ||Date.parse(value.recorded_at)<Date.parse(value.source_cutoff)
    ||!Array.isArray(value.inputs?.receipts)||!value.inputs?.source_hashes
    ||(expected&&!submittedMatches(value.request,expected))) throw new Error('diagnostic_registration_binding_invalid');
  return value;
}

export function checkedExecution(value,registration,expected=null) {
  const attempt=value?.attempt;
  if(value?.version!=='historical-diagnostic-execution-view-v1'||!executionPattern.test(attempt?.execution_id)
    ||attempt.registration_id!==registration.registration_id||attempt.protocol_hash!==registration.protocol_hash
    ||attempt.input_manifest_hash!==registration.input_manifest_hash||!sameClock(attempt.source_cutoff,registration.source_cutoff)
    ||!hash.test(attempt.implementation_document)||!timestamp(attempt.recorded_at)
    ||Date.parse(attempt.recorded_at)<Date.parse(registration.recorded_at)
    ||attempt.point_in_time_claim!==false||attempt.authority!=='none'
    ||!/^[0-9a-f]{32}$/.test(attempt.job_id)||value.job?.job_id!==attempt.job_id
    ||!['queued','running','published','failed','interrupted'].includes(value.status)
    ||!count(value.published_candidates)||!count(value.published_batches,50000)
    ||!count(value.job.progress,100)||!timestamp(value.checked_at)
    ||(expected&&!submittedMatches(attempt.request,expected))) throw new Error('diagnostic_execution_binding_invalid');
  const terminal=value.terminal;
  if(terminal&&(terminal.execution_id!==attempt.execution_id||terminal.registration_id!==registration.registration_id
    ||terminal.status!==value.status||!sameClock(terminal.source_cutoff,registration.source_cutoff)
    ||terminal.protocol_hash!==attempt.protocol_hash||terminal.input_manifest_hash!==attempt.input_manifest_hash
    ||terminal.implementation_document!==attempt.implementation_document||!timestamp(terminal.recorded_at))) throw new Error('diagnostic_terminal_binding_invalid');
  if(value.status==='published'&&(!terminal||!reportPattern.test(terminal.report_id))) throw new Error('diagnostic_publication_binding_invalid');
  return value;
}

export function checkedReport(value,execution,registration) {
  const report=value?.report,attempt=execution.attempt;
  if(value?.version!=='historical-diagnostic-report-read-v1'||execution.status!=='published'
    ||value.execution_id!==attempt.execution_id||value.registration_id!==registration.registration_id
    ||value.report_id!==execution.terminal.report_id||value.implementation_document!==attempt.implementation_document
    ||!sameClock(value.published_at,execution.terminal.recorded_at)
    ||report?.version!=='historical-price-diagnostic-report-v1'||report.protocol_hash!==registration.protocol_hash
    ||!hash.test(report.dataset_hash)||!sameClock(report.evaluated_at,registration.source_cutoff)
    ||report.grid_candidates!==gridCount(registration.request.protocol)||report.received_candidates!==report.grid_candidates
    ||report.cohort!=='retrospective_archive_prefix_not_pit'||report.authority!=='none'
    ||report.probability_evaluation!=='not_calibrated'||report.actual_pnl_evaluation!=='not_evaluated'
    ||report.portfolio_pnl_evaluation!=='not_evaluated') throw new Error('diagnostic_report_binding_invalid');
  let grid=0;
  for(const name of ['development','validation','test']) {
    const window=report.splits?.[name];
    if(!window||!count(window.grid_candidates)||!count(window.received_candidates)||window.received_candidates>window.grid_candidates
      ||window.missing_candidates!==window.grid_candidates-window.received_candidates||!count(window.purged_candidates)
      ||window.purged_candidates>window.grid_candidates)throw new Error('diagnostic_report_inventory_invalid');
    grid+=window.grid_candidates;
    for(const key of ['primary_subsample','all_nonpurged']) {
      const sample=window[key];
      if(!sample||!count(sample.expected_candidates)||!count(sample.received_candidates)||sample.received_candidates>sample.expected_candidates
        ||!count(sample.price_outcomes?.known)||!count(sample.price_outcomes?.unknown)
        ||sample.price_outcomes.known+sample.price_outcomes.unknown!==sample.expected_candidates)throw new Error('diagnostic_report_coverage_invalid');
      for(const family of families) {
        const arm=sample.arms?.[family];
        if(!arm||arm.opportunities!==sample.expected_candidates||!count(arm.known)||!count(arm.unknown)
          ||arm.known+arm.unknown!==sample.expected_candidates||!count(arm.trades)||arm.trades>arm.known
          ||arm.trade_count_basis!=='completed_candidate_paths_not_entry_attempts'
          ||!decimal(arm.known_mean_net_return_percent)||!decimal(arm.all_opportunity_mean_net_return_percent)
          ||arm.unknown>0&&arm.all_opportunity_mean_net_return_percent!==null)throw new Error('diagnostic_report_unknown_cannot_be_profit');
      }
      for(const family of families.slice(1)) {
        const pair=sample.comparisons?.[family];
        if(!pair||!count(pair.complete_pairs)||!count(pair.unknown_pairs)||pair.complete_pairs+pair.unknown_pairs!==sample.expected_candidates
          ||!decimal(pair.known_mean_delta_percentage_points)||!decimal(pair.all_opportunity_mean_delta_percentage_points)
          ||pair.unknown_pairs>0&&pair.all_opportunity_mean_delta_percentage_points!==null)throw new Error('diagnostic_report_pair_coverage_invalid');
      }
    }
  }
  if(grid!==report.grid_candidates)throw new Error('diagnostic_report_inventory_invalid');
  return value;
}

function checkedCandidate(candidate,registration) {
  if(!/^diagnostic-candidate:[0-9a-f]{64}$/.test(candidate?.candidate_id)||!count(candidate.offset)
    ||!registration.request.protocol.universe.some(s=>sameSeries(s,candidate.series))
    ||!timestamp(candidate.decision_at)||!timestamp(candidate.outcome_horizon_at)
    ||candidate.cohort!=='retrospective_archive_prefix_not_pit'||candidate.arms?.length!==3
    ||new Set(candidate.arms.map(a=>a.family)).size!==3)throw new Error('diagnostic_candidate_binding_invalid');
  for(const arm of candidate.arms) {
    if(!families.includes(arm.family)||!Object.hasOwn(outcomeNames,arm.status)||!decimal(arm.net_return_percent))throw new Error('diagnostic_candidate_outcome_invalid');
    if(['filtered','no_trade'].includes(arm.status)?!zero(arm.net_return_percent)
      :arm.status==='completed'?arm.net_return_percent===null:arm.net_return_percent!==null)throw new Error('diagnostic_candidate_unknown_cannot_be_profit');
  }
  return candidate;
}

export function checkedCandidatePage(value,execution,registration,report,offset,limit) {
  if(value?.version!=='historical-diagnostic-candidate-page-v1'||value.execution_id!==execution.attempt.execution_id
    ||value.registration_id!==registration.registration_id||value.report_id!==report.report_id
    ||value.dataset_hash!==report.report.dataset_hash||!sameClock(value.published_at,report.published_at)
    ||!sameClock(value.source_cutoff,registration.source_cutoff)||value.offset!==offset
    ||value.total_candidates!==report.report.grid_candidates||!Array.isArray(value.items)||value.items.length>limit
    ||value.items.length!==Math.min(limit,value.total_candidates-offset)
    ||value.next_offset!==(offset+value.items.length<value.total_candidates?offset+value.items.length:null))throw new Error('diagnostic_candidate_page_binding_invalid');
  value.items.forEach((item,i)=>{checkedCandidate(item,registration);if(item.offset!==offset+i)throw new Error('diagnostic_candidate_page_not_contiguous');});
  return value;
}

export function checkedDetail(value,execution,registration,report,offset) {
  if(value?.version!=='historical-diagnostic-candidate-detail-v1'||value.execution_id!==execution.attempt.execution_id
    ||value.registration_id!==registration.registration_id||value.report_id!==report.report_id
    ||value.dataset_hash!==report.report.dataset_hash||!sameClock(value.published_at,report.published_at)
    ||value.candidate?.offset!==offset)throw new Error('diagnostic_candidate_detail_binding_invalid');
  checkedCandidate(value.candidate,registration);
  if(value.candidate.arms.some(a=>!Array.isArray(a.events)||a.events.length>4000))throw new Error('diagnostic_candidate_events_invalid');
  return value;
}
