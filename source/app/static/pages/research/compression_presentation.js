import { escapeHtml } from "../../core/dom.js";
import { utc } from "./model.js";
import { compressionCandidate } from "./compression_actions.js";

export function compressionReadingHTML(context){
  const fields=['widthText','volatilityText','volumeText','durationText','episodeText'];
  return `<div class="research-compression-periods">${['fourHour','daily'].map(key=>`<div class="research-compression-period">${fields.map(name=>context[key][name]?`<p>${escapeHtml(context[key][name])}</p>`:'').join('')}</div>`).join('')}</div><p>${escapeHtml(context.alignmentText)}</p>`;
}

export function compressionActionsHTML(state){
  const frame=compressionCandidate(state),receipt=state.compressionReceipt;
  const same=receipt?.episode?.request?.asset===state.asset&&receipt.episode.request.product===state.product&&receipt.episode.request.timeframe===state.timeframe;
  const note=frame?`当前${frame.window_days}日区间达到历史P20。固定原边界，连续两根外侧收盘确认，观察12根；从记录后的完整K线开始。`:'暂无具备完整历史P20参照的非零区间候选。';
  return `<div class="research-audit-document" data-compression-actions><b>固定箱体观察</b><p>${escapeHtml(note)}</p>${frame?`<button type="button" data-compression-record ${state.compressionRecording?'disabled':''}>${state.compressionRecording?'正在记录与刷新':'记录此版本箱体'}</button>`:''}${same?`<p data-compression-receipt>已记录 ${escapeHtml(utc(receipt.episode.recorded_at))} UTC；形成价格截止 ${escapeHtml(utc(receipt.episode.formation.end_close_ms))} UTC。</p>`:''}<p role="status" aria-live="polite" data-compression-status>${escapeHtml(state.compressionRecordMessage||'')}</p></div>`;
}
