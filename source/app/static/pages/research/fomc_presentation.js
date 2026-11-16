// Structured presentation only: the archived projection and verdict stay intact.
import {escapeHtml as e} from '../../core/dom.js';
import {renderDisclosureToggle} from '../../ui/disclosure.js';
import {macroContextText} from './macro_release_context.js';
import {utc} from './model.js';

const statuses={awaiting_close:'等待收盘',coverage_gap:'收盘缺口',source_unavailable:'价格未取得',
  outside_history:'价格覆盖外',history_gap:'历史缺口',invalid_prices:'价格待核验',
  not_known_at_cutoff:'该时点未知',unavailable:'—'};
const changes={coverage_changed:'覆盖范围变化',history_observation_added:'补入历史记录',
  new_policy_observed:'新增政策决定',policy_evidence_revised:'政策证据修订',price_input_revised:'价格输入修订'};
const sourceLink=(event)=>/^https:\/\/www\.federalreserve\.gov\/newsevents\/pressreleases\/monetary\d{8}[a-z]\.htm$/.test(event.sourceUrl)
  ? `<a href="${e(event.sourceUrl)}" target="_blank" rel="noopener noreferrer">${e(event.localDate)}</a>`:e(event.localDate);
function windowHTML(window){
  const observed=window.status==='observed';
  return `<td data-fomc-window="${e(window.timeframe)}" data-window-status="${e(window.status)}"><b>${e(observed?window.text:statuses[window.status]||'—')}</b></td>`;
}
export function fomcHistoryHTML(policy){
  if(!policy?.events?.length)return '';
  return `<div class="research-fomc-history" data-fomc-history><div class="research-fomc-table-wrap"><table><caption>政策决定与公告前后收盘窗口</caption><thead><tr><th scope="col">决定（纽约日期）</th><th scope="col">4H 收盘</th><th scope="col">日线收盘</th></tr></thead><tbody>${policy.events.map(event=>`<tr data-fomc-event="${e(event.id)}"><th scope="row">${sourceLink(event)}<span>${e(event.label)}</span></th>${event.windows.map(windowHTML).join('')}</tr>`).join('')}</tbody></table></div>${policy.nativeComparison==='conflict'?'<p class="research-fomc-notice" data-fomc-conflict>同次声明的政策记录不一致，待复核。</p>':''}${changes[policy.changeKind]?`<p class="research-fomc-change">${e(changes[policy.changeKind])}</p>`:''}<details class="research-fomc-clocks"><summary>公布、首次记录与价格窗口时点</summary><dl>${policy.events.map(event=>`<div><dt>${e(event.localDate)}</dt><dd>公布 ${e(utc(event.publishedAt))} UTC<br>首次记录 ${e(utc(event.knownAt))} UTC${event.windows.filter(w=>w.status==='observed'&&w.beforeAt!==null&&w.afterAt!==null).map(w=>`<br>${w.timeframe==='4h'?'4H':'日线'} ${e(utc(w.beforeAt))} 至 ${e(utc(w.afterAt))} UTC`).join('')}</dd></div>`).join('')}</dl><p>核验截止 ${e(utc(policy.asOf))} UTC</p></details></div>`;
}
export function fomcSummaryHTML(policy){
  if(!policy?.events?.length)return '';
  return `<p class="research-fomc-summary" data-fomc-summary>${policy.status==='last_known'?'<small>上次证据</small>':''}<b>${e(policy.events[0].localDate)} FOMC</b><span>${e(policy.events[0].label)}</span>${policy.nativeComparison==='conflict'?'<small data-fomc-conflict>同次声明记录不一致</small>':''}</p>`;
}
export function fomcPanelHTML(policy,{open=false,reading=false,error=false}={}){
  if(!policy?.events?.length)return reading?'<p class="research-fomc-status" data-fomc-status role="status">正在读取政策记录</p>':error?'<p class="research-fomc-status" data-fomc-status role="status">政策记录暂不可读，系统将自动重读。</p>':policy?.status==='partial'?'<p class="research-fomc-status" data-fomc-status>政策原档不完整，待核验。</p>':'';
  const toggle=renderDisclosureToggle({controls:'research-fomcDetails-body',expanded:open,
    expandLabel:'展开政策与价格窗口',collapseLabel:'收起政策与价格窗口',variant:'inline',data:{researchDisclosure:'fomcDetails'}});
  return `<div class="research-fomc-panel" data-fomc-panel>${fomcSummaryHTML(policy)}${toggle}<div id="research-fomcDetails-body" ${open?'':'hidden'}>${fomcHistoryHTML(policy)}</div></div>`;
}
export function macroOverviewText(state,reading){
  // Suppress only an exact same-statement duplicate. A newer native policy or
  // a conflicting record remains visible alongside the dated historical row.
  return reading.fomcPolicy?.nativeComparison==='match'
    ? macroContextText({...state,macroContext:null},reading.macroReleases).summary:reading.macroTakeaway;
}
