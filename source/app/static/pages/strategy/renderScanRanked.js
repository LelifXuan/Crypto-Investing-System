// app/static/pages/strategy/renderScanRanked.js
import { escapeHtml, formatNumber } from "../../core/dom.js";
import { appState } from "../../core/state.js";
import { hasValidExecutionLevels } from "./executionLevels.js";
import { formatPlanPrice } from "./formatPlanPrice.js";

const TIMEFRAME_LABELS = { "1w": "周线", "1d": "日线", "4h": "4H" };

// A4（2026-11-16 交易有效性审查 P2）：扫描卡的「模型杠杆 N×」是单仓保证金
// 数学口径，不含账户权益与组合风险。带数字的杠杆必须同屏标注，避免被读作
// 账户级仓位建议（title 与可见文案同时标注）。
const LEVERAGE_CAVEAT = "未计入账户资金/组合风险";

function riskRewardText(value, label = "交易级别盈亏比") {
  const ratio = Number(value);
  return Number.isFinite(ratio) && ratio > 0
    ? `${label} ${formatNumber(ratio, 2)}:1`
    : label === "交易级别盈亏比" ? "盈亏比待确认" : `${label}待确认`;
}

// The card's job is to answer "where do I enter, where am I wrong, where do
// I take profit" at a glance. The old summary quoted the bundle validator's
// verdict line ("CONTEXT_ALIGNED_SHORT：当前策略状态为…"), which spends the
// user's attention on process chatter instead of actionable numbers.
// Point levels come from the tactical plan matching the cell direction
// (backend _cell_execution_levels); missing levels hide the line.
function levelsLine(item) {
  // Only the selected period's validated execution plan may display levels.
  if (item?.qualified !== true || !hasValidExecutionLevels(item)) return "";
  const zone = Array.isArray(item?.entry_zone) ? item.entry_zone.map(Number).filter(Number.isFinite) : [];
  if (!zone.length) return "";
  if (item?.stop_loss == null) return "";
  const stop = Number(item.stop_loss);
  if (!Number.isFinite(stop)
    || (item.direction === "LONG" && stop >= Math.min(...zone))
    || (item.direction === "SHORT" && stop <= Math.max(...zone))) return "";
  const tp1 = Number(item?.take_profit_1);
  const horizonTarget = Number(item?.horizon_target);
  const zoneText = zone.map(formatPlanPrice).join(" – ");
  const stopText = Number.isFinite(stop) ? formatPlanPrice(stop) : "—";
  // A missing TP1 is not a zero target: hide it instead of printing 止盈 0.
  const tp1Text = Number.isFinite(tp1) && tp1 !== 0 ? formatPlanPrice(tp1) : "—";
  const dirWord = item?.direction === "LONG" ? "做多" : item?.direction === "SHORT" ? "做空" : "";
  const prefix = dirWord ? `${dirWord} ` : "";
  const tradeTf = TIMEFRAME_LABELS[item.timeframe] || item.timeframe;
  const executionTf = { "1w": "日线", "1d": "4H", "4h": "1H" }[item.timeframe] || "入场周期";
  const horizonText = Number.isFinite(horizonTarget) && horizonTarget > 0 ? formatPlanPrice(horizonTarget) : "—";
  return `${prefix}${zoneText}｜止损 ${stopText}｜${executionTf}首目标 ${tp1Text}｜${tradeTf}目标 ${horizonText}`;
}

/**
 * Render the ranked opportunity list (only items with direction, sorted by score).
 * @param {Array} ranked - ScanItem[] already sorted by score desc
 * @param {boolean} hasPending - whether any visible matrix cell is still warming
 * @param {object} meta - { scannedAt, servedAt, cellSummary } — ISO strings for
 *   the scan age label plus the summarizeMatrixCells() aggregate used by the
 *   structured empty panel
 */
export function renderScanRanked(ranked, hasPending = false, meta = {}) {
  if (!ranked.length) {
    return rankedEmptyState(hasPending, meta.cellSummary, meta.refreshStatus);
  }

  // A cached scan row can be hours old (scan TTL is 2h; the client also
  // caches 60 s). The drawer behind a card always shows the *current*
  // unified snapshot, so a card built long ago must say so — otherwise a
  // 94.6 分 made at 04:47 reads as a live recommendation against a drawer
  // that moved to "方向未确认" by 05:14.
  const ageLabel = scanAgeLabel(meta.scannedAt);
  const cards = ranked
    .map((item) => {
      const tone = item.direction === "LONG" ? "bullish" : "bearish";
      const arrow = item.direction === "LONG" ? "↑" : "↓";
      const timeframe = TIMEFRAME_LABELS[item.timeframe] || item.timeframe;
      const code = item.instrument_code || appState.instruments.find((i) => i.id === item.instrument_id)?.code || item.instrument_id;
      const levels = levelsLine(item);
      // A4: 只有带数字的杠杆（"3x" / "计划 3x"）才需要免责标注；
      // "现货" / "仅观察" 不是杠杆建议，不加噪声。
      const leverageCaveat = /\d/.test(String(item.leverage_hint || "")) ? LEVERAGE_CAVEAT : "";
      return `
        <article class="card scan-ranked-card" data-tone="${tone}" data-instrument="${escapeHtml(item.instrument_id)}" data-timeframe="${escapeHtml(item.timeframe)}" style="cursor:pointer">
          <div class="scan-ranked-head">
            <div>
              <span class="impact-chip impact-${tone}">${escapeHtml(code)} ${escapeHtml(item.direction_label)} ${arrow}</span>
              <span class="status-chip chip-neutral">${escapeHtml(timeframe)}</span>
              ${item.qualified === true ? "" : '<span class="status-chip chip-neutral">待确认</span>'}
            </div>
            <div class="scan-ranked-score">
              <strong>${escapeHtml(String(item.score))}</strong>
              <small>分</small>
            </div>
          </div>
          ${levels ? `<p class="scan-ranked-levels">${escapeHtml(levels)}</p>` : ""}
          <div class="scan-ranked-meta">
            <span title="数据新鲜度、证据覆盖与信号一致性">证据质量 ${escapeHtml(String(Math.round(item.confidence)))}/100</span>
            <span>${escapeHtml(riskRewardText(item.risk_reward))}</span>
            ${item.qualified && item.first_risk_reward ? `<span>${escapeHtml(riskRewardText(item.first_risk_reward, "首目标盈亏比"))}</span>` : ""}
            ${item.qualified && item.expected_move_pct ? `<span>预期波动 ${escapeHtml(formatNumber(item.expected_move_pct, 2))}%</span>` : ""}
            <span title="模型杠杆参考${leverageCaveat ? ` · ${LEVERAGE_CAVEAT}` : ""}">模型杠杆 ${escapeHtml(item.leverage_hint === "spot" ? "现货" : item.leverage_hint)}${leverageCaveat ? `（${escapeHtml(leverageCaveat)}）` : ""}</span>
            ${ageLabel ? `<span title="该评分生成时间，抽屉显示当前快照，两者可能不同代">${escapeHtml(ageLabel)}</span>` : ""}
          </div>
        </article>
      `;
    })
    .join("");

  return `<p class="scan-status-line">价位为扫描时参考，点击机会核验最新价格。</p><div class="scan-ranked-list">${cards}</div>`;
}

function scanAgeLabel(scannedAt) {
  if (!scannedAt) return "";
  const scanned = Date.parse(scannedAt);
  if (!Number.isFinite(scanned)) return "";
  const minutes = Math.max(0, Math.round((Date.now() - scanned) / 60000));
  if (minutes < 1) return "刚刚扫描";
  if (minutes < 60) return `${minutes} 分钟前扫描`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours} 小时 ${rest} 分钟前扫描` : `${hours} 小时前扫描`;
}

// UI3-STATE-003: "no opportunity" is the scan's normal state under a strict
// gate — the empty panel must say the system is alive, why cells were held
// back, and what to do next. It must never fabricate opportunities or relax
// the gate to fill the column.
function rankedEmptyState(hasPending, summary, refreshStatus) {
  const stats = summary && Number.isFinite(summary.total) && summary.total > 0 ? summary : null;
  const incomplete = !stats || hasPending || stats.pending > 0 || stats.stale > 0;
  const noneComputed = !stats || stats.computed === 0;
  const title = noneComputed
    ? "机会判断需要更多数据"
    : incomplete ? "已计算周期暂无符合条件的机会" : "暂无符合条件的机会";
  const statusParts = [];
  if (stats) {
    if (stats.computed) statusParts.push(`${stats.computed} 个单元已完成计算`);
    if (stats.pending) statusParts.push(`${stats.pending} 个${refreshStatus === "failed" ? "更新失败" : refreshStatus === "success" ? "数据不足" : "数据准备中"}`);
    if (stats.stale) statusParts.push(`${stats.stale} 个快照更新中`);
  }
  const statusLine = statusParts.length
    ? `<p>${escapeHtml(statusParts.join("，"))}。</p>`
    : "";
  const reasonItems = (stats?.topReasons || [])
    .map((reason) => `<span>${escapeHtml(reason.label)} ×${Number(reason.count)}</span>`)
    .join("");
  const reasonLine = reasonItems
    ? `<p>主要原因：${reasonItems}</p>`
    : "";
  return `
    <div class="scan-ranked-empty">
      <p class="scan-ranked-empty-title">${title}</p>
      ${statusLine}
      ${reasonLine}
      <p>${!stats ? "尚未取得可核验的周期数据。"
        : incomplete && ["failed", "success"].includes(refreshStatus)
        ? `${noneComputed ? "所有" : "部分"}周期暂不可用，系统将自动重读。`
        : incomplete
        ? `${noneComputed ? "所有" : "部分"}周期数据准备中。`
        : "点击矩阵查看各周期依据。"}</p>
    </div>
  `;
}

/**
 * Attach click handlers to ranked cards after rendering.
 */
export function bindScanRanked(onSelect) {
  document.querySelectorAll(".scan-ranked-card").forEach((card) => {
    card.addEventListener("click", () => {
      const instrumentId = card.dataset.instrument;
      const timeframe = card.dataset.timeframe;
      if (instrumentId && timeframe) onSelect(instrumentId, timeframe);
    });
  });
}
