import { escapeHtml as e } from "../../core/dom.js";
import { renderDisclosureToggle } from "../../ui/disclosure.js";
import { number, priceView, stale, utc } from "./model.js";

const labels = {initial:"首个发布，尚无前序对照",unchanged:"输入未变化，复用同一发布",new_closed_bars:"出现新的闭合 K 线",history_revision:"共同历史输入发生修订",history_extension:"补充了更早的历史输入",window_changed:"计算输入窗口发生变化",formula_change:"计算口径改变，停止直接对照",unsupported_formula:"该口径尚不能离线对照",older_market_time:"当前版本的行情时点更早",no_overlap:"两个输入没有共同区间"};
const noteLabels = {overlapping_input_revised:"共同 K 线有修订，变化不能全部归因于新行情",forward_intervals_missing:"新增区间没有全部覆盖",history_contains_gaps:"输入含历史缺口",earlier_publication_reactivated:"本次复用了早先已知版本"};
const levelLabels = {unchanged:"锚点及收盘位置未变",anchor_added:"新增已确认锚点",anchor_removed:"本版没有对应锚点",anchor_replaced:"确认锚点已替换",close_side_changed:"收盘位于锚点的另一侧"};
const trend = (value) => ({bullish_alignment:"价线联合偏多",bearish_alignment:"价线联合偏空",mixed:"价线条件未同向",unavailable:"旧口径数据不足"})[value] || "无前序";

export function changesHTML(state) {
  const view = priceView(state), id = view?.change_attempt_id, sid = view?.snapshot?.snapshot_id;
  const title = `${state.timeframe === "1d" ? "日线" : "4H"} 发布对照`;
  if (!sid) return `<div class="research-change-summary"><b>${title}</b><span>等待所选周期的已发布证据。</span></div>`;
  if (!id) return `<div class="research-change-summary"><b>${title}</b><span>该旧发布未记录替换关系，现有行情仍可核对。</span></div>`;
  const c = state.changes;
  if (!c || c.attempt_id !== id || c.to_snapshot_id !== sid) return `<div class="research-change-summary"><b>${title}</b><span>${state.changesError ? "对照暂不可读，行情与计划仍保留。" : "正在读取该发布的对照。"}</span></div>`;
  const old = stale(view) || state.priceReadError || state.changesError;
  const counts = c.new_closed_bars === null ? "" : `新增 ${c.new_closed_bars} 根；共同历史修订 ${c.revised_overlap_bars} 根。`;
  const change = c.percent_change === null ? "" : `原收盘 ${number(c.before_close,6)}，本版 ${number(c.after_close,6)} USDT；变动 ${number(c.percent_change,2)}%。`;
  return `<div class="research-change-summary" data-change-kind="${e(c.kind)}"><b>${title}${old ? " · 上次证据" : ""}</b><span>${e(labels[c.kind] || "等待核对")}。${e(counts)} ${e(change)}</span>${c.notes.map((n)=>noteLabels[n] ? `<small>${e(noteLabels[n])}</small>` : "").join("")}
    ${renderDisclosureToggle({controls:"research-changesDetails-body",expanded:state.changesDetails,expandLabel:"展开发布对照依据",collapseLabel:"收起发布对照依据",variant:"inline",data:{researchDisclosure:"changesDetails"}})}
    <div id="research-changesDetails-body" ${state.changesDetails ? "" : "hidden"}><p>对照记录 ${e(utc(c.observed_at))} UTC；不是上次打开页面的时间。</p><p>行情收盘：${c.from_close_ms ? e(utc(c.from_close_ms)) : "无前序"}，本版 ${e(utc(c.to_close_ms))} UTC。</p><p>旧价格口径状态：此前${e(trend(c.trend_before))}，本版${e(trend(c.trend_after))}。此字段包含现价与快均线关系，不是当前 EMA / VEGAS 排列结论；当前排列以统一研究解释为准。</p>${c.levels.map((l)=>`<p>${l.role === "support" ? "支撑" : "阻力"}：${e(levelLabels[l.kind])}；此前 ${e(number(l.before?.price,8))}，本版 ${e(number(l.after?.price,8))} USDT。</p>`).join("")}<p>共同区间 ${c.overlap_bars ?? "未对照"} 根；补入旧历史 ${c.added_older_bars ?? "未对照"} 根；移出输入 ${c.removed_bars ?? "未对照"} 根。仅比较已发布输入，不推断盘中路径或实际盈亏。</p></div></div>`;
}
