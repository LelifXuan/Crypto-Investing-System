import {element, button, pair, utc} from './elements.js';
import {FAMILIES,shiftDecimal} from './model.js';

const reasons = {
  signal_close_outside_entry_or_chase_zone:'确认收盘参考价超出入场区或追价上限',
  spot_short_instrument_not_supported:'现货范围不提供做空配置建议',
  costs_or_risk_budget_missing:'尚未填写完整费用或风险预算情景',
  risk_budget_missing:'尚未填写风险预算情景',cost_scenario_missing:'尚未填写费用与滑点情景',
  primary_ema_vegas_not_confirmed:'日线 EMA / VEGAS 未完整确认',trigger_ema_vegas_not_confirmed:'触发周期 EMA / VEGAS 未完整确认',
  primary_ema_vegas_direction_mismatch:'日线方向不支持本次假设',trigger_ema_vegas_direction_mismatch:'触发周期方向不支持本次假设',
  primary_price_gapped:'日线历史存在缺口',trigger_price_gapped:'触发周期历史存在缺口',
  price_root_invalid_or_unreadable:'价格版本不存在或暂不可读',price_root_not_known_at_cutoff:'价格版本晚于证据截止',
  price_root_scope_mismatch:'价格版本与所选市场不一致',price_archive_unreadable_or_analysis_mismatch:'原始归档不可读或重建不一致',
  formation_window_or_atr_missing:'形成窗口或 ATR 覆盖不足',publication_receipt_unavailable:'原始发布回执不可读',
  compression_range_width_unavailable:'区间宽度历史参照不足',compression_mean_relative_tr_unavailable:'真实波动历史参照不足',
  compression_quote_volume_unavailable:'成交金额等窗参照不足',compression_range_width_failed:'区间宽度未达到登记的压缩阈值',
  compression_mean_relative_tr_failed:'真实波动未达到登记的压缩阈值',compression_quote_volume_failed:'成交金额未达到登记的相对活跃阈值',
  strategy_qualification_blocked:'价格资格未通过，未计算仓位',
  strategy_catalog_source_attempts_missing:'当前证据没有可核验的规格来源回执',
  strategy_catalog_stale:'规格来源已过期，需要刷新研究证据后显式换用',
  strategy_catalog_research_window_expired:'规格研究窗口已结束',
  primary_price_stale:'日线价格证据已过期',trigger_price_stale:'触发周期价格证据已过期',
  risk_budget_stale:'风险预算核验时间已过期',risk_budget_not_known_at_cutoff:'风险预算晚于核验时点',
  spot_short_inventory_and_financing_not_modeled:'现货做空的借币与融资条件尚未建模',
  strategy_source_archives_not_verifiable:'原始价格归档暂不可核验',
  strategy_revision_conflict:'已有新版本，请刷新并核对后再修订',
  strategy_instrument_not_verifiable_at_registration:'登记时规格来源未通过核验',
  'insufficient role':'当前账户没有登记或修订权限',
};
export const reasonText = (code) => reasons[code] || '该条件尚未通过，具体原因见核验明细';
const status = {ready_for_opportunity_decision:'机会规则已核验',ready_for_market_scenario:'可运行已登记的市价情景',blocked:'研究条件未齐备',source_unavailable:'来源暂不可核验'};
const availability = {ready:'来源可读',stale:'包含过期输入',unavailable:'来源不可用'};
const simulationStates = {waiting:'等待触发',pending_entry:'等待下一完整开盘',open:'情景仓位尚未退出',
  cooldown:'处于冷却期',completed:'情景已结束',expired:'入场期限已过',cancelled:'入场已取消',
  invalidated:'触发前失效',ambiguous:'路径或成交顺序不明',insufficient_coverage:'历史覆盖不足',
  blocked:'情景条件未通过',version_ended:'本版本已停止新入场'};
const eventKinds = {signal:'观察到信号',entry:'情景入场',partial_target:'首目标分批退出',final_target:'末目标退出',
  protective_stop:'保护止损',time_exit:'持有期限退出',trailing_update:'跟踪位更新',small_partial_retained:'过小分批保留',
  entry_cancelled:'追价或期限取消',preentry_invalidated:'入场前失效',ambiguous_exit:'退出顺序不明',
  coverage_gap:'历史存在缺口',unexecutable_exit:'退出数量无法核验可交易性'};

function audit(value, title='核验明细') {
  return element('details', {className:'research-strategy-audit'}, element('summary',{text:title}),
    element('pre',{text:JSON.stringify(value,null,2)}));
}
export function proposalView(proposal, {saved=false}={}) {
  const levels = proposal.levels, size = proposal.sizing;
  const node = element('section', {className:'research-strategy-result','data-strategy-proposal':true},
    element('h3',{text:saved ? '登记时冻结的候选' : '候选预览'}),
    element('p',{text:`${status[proposal.status] || '等待核验'}；${availability[proposal.system_availability] || '来源待核验'}。核验 ${utc(proposal.generated_at)}`}));
  if(proposal.allocation) {
    const a=proposal.allocation;
    node.append(element('dl',{className:'research-strategy-values','data-strategy-allocation':true},
      pair('建议配置（占总资产）',a.recommended_percent==null?null:`${a.recommended_percent}%`)),
      element('p',{text:'投入本金／合约保证金占总资产的比例。按配置上限的1/4、1/2、全部分档；默认对应5%试探、10%常规、20%压缩确认。'}));
  }
  if(proposal.terms.costs?.basis==='round_trip_entry_notional') node.append(element('p',{text:`综合成本按完整一笔交易入场名义金额的 ${shiftDecimal(proposal.terms.costs.round_trip_rate,2)}% 统一预留一次，包含手续费、资金费与滑点。`}));
  node.append(element('p',{text:'结构破坏以对应周期完整收盘价实质越界为准；影线越界并收回不算破坏。保护止损独立执行。'}));
  if (levels) node.append(element('dl',{className:'research-strategy-values'},
    pair('入场区域（USDT）',`${levels.entry_low} 至 ${levels.entry_high}`),pair('收盘触发价（USDT）',levels.trigger_price ?? '在冻结试探区域内收盘确认'),
    pair('初始保护止损（USDT）',levels.stop_price),pair('首目标（USDT）',levels.first_target),pair('末目标（USDT）',levels.final_target),
    pair('最早观察开盘',utc(levels.activation_open_ms)),pair('最后入场观察收盘',utc(levels.expires_close_ms))));
  else node.append(element('p',{text:'必要来源或几何尚未完整，未生成价位。'}));
  if(size) node.append(element('dl',{className:'research-strategy-values'},pair('情景数量（原生交易单位）',size.quantity),
    pair('本币数量',size.base_quantity),pair('止损与成本预留（USDT）',size.reserved_loss),
    pair('所需资金情景（USDT）',size.capital_required)));
  if (proposal.blockers?.length) node.append(element('ul',{},proposal.blockers.map((code)=>element('li',{text:reasonText(code)}))));
  const p = proposal.terms.parameters;
  const execution=proposal.allocation?'确认收盘参考价须在入场区内，下一完整周期按该参考价完整成交；止损和目标按计划价执行。':'下一完整开盘进入；超出入场区域取消。止损不保证成交价。';
  node.append(element('p',{text:`${p.confirmation_closes} 次完整收盘确认后，${execution}首目标退出比例 ${p.first_exit_fraction}，其后按上一收盘与冻结 ATR 跟踪 ${p.trail_atr} 倍。最长持有 ${p.holding_bars} 根；冷却 ${p.cooldown_bars} 根，最多尝试 ${p.max_attempts} 次。`}),audit(proposal));
  return node;
}
export function revisionView(revision) {
  const terms = revision.proposal.terms;
  return element('section',{'data-strategy-revision':revision.revision_id},
    element('h3',{text:`${FAMILIES[terms.parameters.family]} · ${terms.direction==='long'?'多头':'空头'} · 版本 ${revision.revision_number}`}),
    element('p',{text:`${revision.status==='closed'?'已关闭新入场资格':'已登记研究合同'} · ${utc(revision.recorded_at)}`}),
    element('p',{text:terms.thesis}),element('p',{text:`记录原因：${revision.request.reason}`}),
    proposalView(revision.proposal,{saved:true}),audit({revision_id:revision.revision_id,strategy_id:revision.strategy_id,
      previous_revision_id:revision.previous_revision_id,request_id:revision.request.request_id,
      request_hash:revision.request_hash,proposal_hash:revision.proposal_hash},'版本与原始引用'));
}
export function replayView(result, page=0) {
  const sim=result.simulation, start=page*40, events=sim.events.slice(start,start+40);
  const normalized=sim.version==='liquid-aggregate-strategy-simulation-v1';
  const node=element('section',{'data-strategy-replay-result':true},element('h3',{text:'市价情景回放'}),
    element('p',{text:`${simulationStates[sim.state] || '等待核验'} · 截止 ${utc(sim.as_of)} · ${sim.evaluated_bars} 根已评估`}),
    element('dl',{className:'research-strategy-values'},...(normalized?[
      pair('模型净收益（入场名义金额口径，未加杠杆）',sim.net_return_percent==null?null:`${sim.net_return_percent}%`)
    ]:[pair('模型成交毛结果（USDT）',sim.gross_pnl_at_model_fills),
      ...(sim.cost_basis==='round_trip_entry_notional'?[pair('综合成本预留（USDT）',sim.aggregate_cost_scenario)]:[
        pair('费用情景（USDT）',sim.fees_scenario),pair('固定持有成本情景（USDT）',sim.holding_cost_scenario),
        pair('滑点归因，已含在成交价（USDT）',sim.slippage_cost_attribution)]),pair('净结果情景（USDT）',sim.net_pnl_scenario),
      pair('剩余情景数量',sim.remaining_quantity)])));
  if(normalized) node.append(element('p',{text:`完整计划成交、综合成本 ${shiftDecimal(sim.round_trip_rate,2)}%；每单位入场名义金额，未加杠杆。`}));
  if(result.entry_end_at) node.append(element('p',{text:`本版本自 ${utc(result.entry_end_at)} 停止新入场；此前已模拟入场的仓位继续按原退出规则推进。` }));
  if(sim.reason) node.append(element('p',{text:reasonText(sim.reason)}));
  node.append(element('ol',{className:'research-strategy-events',start:String(start+1)},events.map((event)=>
    element('li',{},element('b',{text:eventKinds[event.kind] || '情景事件'}),
      element('p',{text:`观察 ${utc(event.observed_at_ms)} · 尝试 ${event.attempt}；模型价 ${event.model_fill_price ?? '未知'}${normalized?'':`；数量 ${event.quantity ?? '未知'}`}`})))));
  if(sim.events.length>40) node.append(element('div',{className:'research-strategy-actions'},
    button('上一组事件','events-prev',{disabled:page===0}),element('span',{text:`${start+1}–${start+events.length} / ${sim.events.length}`}),
    button('下一组事件','events-next',{disabled:start+40>=sim.events.length})));
  node.append(audit({version:sim.version,levels_hash:sim.levels_hash,scenario_hash:sim.scenario_hash,history_hash:sim.history_hash,
    evaluation_snapshot_id:result.evaluation_snapshot_id,reason:sim.reason},'情景口径与来源'));
  return node;
}
