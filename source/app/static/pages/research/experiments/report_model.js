// Financial values stay Decimal strings/BigInt;
// Number is used only for bounded decimal exponents and counters.
const ID=/^research-experiment-report:[0-9a-f]{64}$/;
export const families=['price_breakout','compression_breakout','left_trial'];
export const familyNames={price_breakout:'价格突破基线',compression_breakout:'压缩后确认突破',left_trial:'关键位置试探'};
export const splitNames={development:'开发窗',validation:'验证窗',test:'留出窗'};
export const splitStates={incomplete_window:'登记窗口尚未结束',insufficient_sample:'时间组样本不足',coverage_incomplete:'结果覆盖不完整',descriptive_only:'仅供描述性比较'};
export const outcomeNames={completed:'已结束情景',no_trade:'已确认未交易',open:'尚未退出',waiting:'等待触发',source_unavailable:'来源不可用',ambiguous:'路径顺序未知',coverage_gap:'行情覆盖不足',unexecutable:'不可执行情景',missing_arm:'尚无评估'};
export function percent(value, suffix='%', decimalShift=0) {
  if(value===null||value===undefined) return '未评估';
  if(typeof value!=='string'||value.length>1200) throw new Error('experiment_report_decimal_invalid');
  const m=/^([+-]?)(\d+)(?:\.(\d*))?(?:[eE]([+-]?\d+))?$/.exec(value);
  if(!m) throw new Error('experiment_report_decimal_invalid');
  const exponent=Number(m[4]||0)-(m[3]||'').length+2+decimalShift;
  if(!Number.isSafeInteger(exponent)||Math.abs(exponent)>1600) throw new Error('experiment_report_decimal_invalid');
  const n=BigInt(m[2]+(m[3]||''));
  const divisor=exponent<0?10n**BigInt(-exponent):1n;
  const cents=exponent<0?(n+divisor/2n)/divisor:n*10n**BigInt(exponent);
  const digits=cents.toString().padStart(3,'0');
  return `${m[1]==='-'&&(cents>0n||n>0n)?'-':''}${digits.slice(0,-2)}.${digits.slice(-2)}${suffix}`;
}
export function checkedReport(report, registrationId) {
  if(report?.version!=='research-experiment-report-v1'||!ID.test(report.report_id)
    ||report.registration_id!==registrationId||report.metrics?.authority!=='none'
    ||report.metrics?.version!=='registered-opportunity-descriptive-metrics-v1'
    ||report.metrics?.cohort_inventory!=='immutable_registered_opportunities'
    ||report.metrics?.weighting!=='each_opportunity_equal_not_allocation_weighted'
    ||report.metrics?.return_unit!=='percent_of_total_modeled_entry_notional_without_leverage'
    ||report.metrics?.probability_evaluation!=='not_calibrated'
    ||report.metrics?.actual_pnl_evaluation!=='not_evaluated'
    ||report.metrics?.portfolio_pnl_evaluation!=='not_evaluated'
    ||report.market_universe_completeness!=='not_established'
    ||!Number.isSafeInteger(report.report_number)||report.report_number<1
    ||!Number.isSafeInteger(report.total_registered_opportunities)
    ||report.total_registered_opportunities!==report.bindings?.length
    ||!Number.isSafeInteger(report.evaluated_opportunities)
    ||report.evaluated_opportunities<0||report.evaluated_opportunities>report.total_registered_opportunities
    ||!Number.isFinite(Date.parse(report.recorded_at))) throw new Error('experiment_report_binding_invalid');
  for(const name of Object.keys(splitNames)) {
    const split=report.metrics.splits?.[name];
    if(!split||!Object.hasOwn(splitStates,split.status)) throw new Error('experiment_report_split_invalid');
    for(const family of families) {
      const arm=split.arms?.[family];
      if(!arm||arm.known+arm.unknown!==split.episodes||arm.known!==arm.trades+arm.no_trade
        ||(arm.all_opportunity_mean_net_return_percent!==null&&arm.unknown>0)) throw new Error('experiment_report_coverage_invalid');
      percent(arm.known_mean_net_return_percent);percent(arm.all_opportunity_mean_net_return_percent);
    }
  }
  return report;
}
