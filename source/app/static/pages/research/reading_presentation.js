import { fomcHistoryHTML } from "./fomc_presentation.js";
import { escapeHtml as escapeText } from "../../core/dom.js";
import { utc } from "./model.js";
import { compressionReadingHTML } from "./compression_presentation.js";
import { participationReadingHTML } from "./participation_presentation.js";

const e = (value) => escapeText(readingText(value));

// Hide repeated permission prose in the UI; raw reasons and archived rule
// outputs retain their exact bytes. Concrete filters and invalidations stay.
export function readingText(value) {
  return String(value ?? "")
    .replaceAll("也不抵消 4H 结构失效", "也不能替代对 4H 结构是否失效的判断")
    .replaceAll("也不抵消结构失效", "也不能判断结构是否失效")
    .replaceAll(" 拟合边界和已确认摆动锚点分开核验，不作为独立方向票；形态滚动重选不自动记为市场变化。", "")
    .replaceAll(" RSI分区沿用30/45/60/75；MACD采用12/26/9、柱值不乘二；BOLL采用20根总体方差、两倍标准差。均由同份价格派生，不增加独立确认或解除原结构边界。", "")
    .replaceAll("只保留已有排列观察，缺失通道不补成纠缠或方向。", "通道历史不足。")
    .replaceAll("主系统不同步不等于数据不足；同源技术指标合并解释，不增加独立方向票。", "")
    .replaceAll("不足周期不生成对应均线，不能用初值诊断或其他周期替代。", "")
    .replaceAll("价格位置不改写均线排列；交易时机仍看结构触发与失效。", "")
    .replaceAll("缺少匹配事实，不填零、不跨缺口拼接。", "缺少可比较数据。")
    .replaceAll(" · 延续与反转分别核验", "")
    .replaceAll("；同源技术指标合并解释，不增加独立方向票", "")
    .replaceAll("；来源缺失不代表市场中性", "")
    .replaceAll("；当前结论不自动生成执行许可", "")
    .replaceAll("；同源指标不重复计票", "")
    .replaceAll("；仅比较端点存量，不据此判断多空。", "。")
    .replaceAll("，未跨截止拼接。", "。")
    .replaceAll(" 按同一套当前规则重建收盘前已知输入，不是过去保存的判断。", " 历史价格条件回算。")
    .replaceAll(" ADX只分强度，DI侧别与排列分开；VWAP为滚动典型价加权，不是持仓成本；OBV不代表主动买卖。KDJ/CCI只作同源动量参考，不重复增加确认。", "")
    .replaceAll("；价位本身不是入场理由。", "。")
    .replaceAll("。当前不生成交易指令。", "。")
    .replaceAll("；这份文档不单独解释当前 4H 涨跌。", "。")
    .replaceAll("；这不代表没有宏观风险。", "。")
    .replaceAll("；时间经过不等于已经公布、超预期或风险出清。", "。")
    .replaceAll("；不能将日期定位为某根 4H 的公告。", "。")
    .replaceAll("；仅作计划背景，实值、事前共识与价格反应仍待核验。", "。")
    .replaceAll("，不单独产生做空判断", "")
    .replaceAll("，不能据此给当前空头条件加确认。", "。")
    .replaceAll("；这是此前去杠杆，不能证明风险出清或下个方向", "")
    .replaceAll("；这是同窗费率变化，不是已结算费用。", "。")
    .replaceAll("；两个独立 4H 区间，不是未来清算点位，也不能证明风险出清。", "。")
    .replaceAll("；不能仅凭这一窗认定趋势启动。", "。")
    .replaceAll("。CVD 这里指供应商报告的完整闭合桶内主动买额减主动卖额，不是资金净流入；不推断开平仓身份或因果贡献。", "。CVD为本窗主动买额减主动卖额。")
    .replaceAll(" 这里只比较价格条件，未重建当时的资金与事件背景，也不代表过去保存的判断。", " 历史价格条件回算。")
    .replaceAll(" 采用同一套当前规则重建收盘前已知输入，不是过去保存的判断；技术参考固定为规范自动4H，不还原未保存的手动设置。", " 历史价格条件回算 · 自动4H。")
    .replaceAll("；这不等于胜率提高或自动允许入场。", "。")
    .replaceAll("这不等于胜率提高或自动允许入场。", "")
    .replaceAll("；不改变多空过滤或交易许可。", "。")
    .replaceAll("，不生成方向许可", "")
    .replaceAll("仅列研究条件，尚未形成执行许可", "—")
    .replaceAll("宏观排期尚待读取；缺失不代表没有事件影响。", "—")
    .replaceAll("当前时点尚无已核验的宏观排期；不使用后来获知的日期回填判断。", "—")
    .replaceAll("保留上次宏观排期，本次事件窗口待重读；不把旧时间关系当作当前确认。", "保留上次宏观排期，待更新。");
}

// Presentation only: keep full reasons, references and diagnostics in the
// canonical reading and its immutable archive for verification and replay.
export function readingReasonsHTML(reasons,{compression=null,participation=null,policy=null}={}) {
  return `<ol class="research-reason-chain">${reasons
    .filter((reason) => reason.id !== "seed_sensitivity")
    .map((reason) => `<li data-reason="${e(reason.id)}"><b>${e(reason.label)}</b>${reason.id==='fomc_history'&&policy?fomcHistoryHTML(policy):reason.id==='compression'&&compression?compressionReadingHTML(compression):reason.id==='participation'&&participation?participationReadingHTML(participation):`<p>${e(reason.text)}</p>`}${reason.time != null ? `<small>${e(utc(reason.time))} UTC</small>` : ""}</li>`)
    .join("")}</ol>`;
}

export function horizonReadingHTML(context,{archived=false,notice=""}={}) {
  const heading=archived ? "h4" : "h2", rowHeading=archived ? "h5" : "h3";
  return `<section class="research-hypothesis research-horizons" aria-label="交易级别与主次"><header><${heading}>交易级别与主次</${heading}></header>${notice ? `<p class="research-horizon-notice" role="status">${e(notice)}</p>` : ""}${context.rows.map((s)=>`<article class="research-horizon" data-research-horizon="${s.timeframe}" data-horizon-role="${s.role}" data-horizon-path="${s.pathSide}" data-horizon-direction="${s.direction}" data-horizon-blocked="${s.blocked}" data-horizon-filter="${s.filter}" data-structure-status="${e(s.structureStatus)}"><header><${rowHeading}>${({"1w":"周线","1d":"日线","4h":"4H"})[s.timeframe]}</${rowHeading}><b>${e(s.title)}</b></header><div class="research-horizon-systems">EMA ${e(({up:"多头排列",down:"空头排列",mixed:"纠缠",unknown:"—"})[s.direction])} · VEGAS ${e(({up:"多头排列",down:"空头排列",mixed:"纠缠",unknown:"—"})[s.vegas])}${s.filter !== "none" ? ` · ${s.filter === "no_short" ? "不看空" : "不看多"}` : ""}</div>${s.pathLabel ? `<p class="research-horizon-assessment">${e(s.pathLabel)}</p>` : ""}${s.assessment && s.assessment !== "—" && !s.blocked ? `<p class="research-horizon-assessment">${e(s.assessment)}</p>` : ""}<dl><div class="research-fact-row"><dt>验证</dt><dd>${e(s.next)}</dd></div><div class="research-fact-row"><dt>失效</dt><dd>${e(s.invalidation)}</dd></div></dl></article>`).join("")}</section>`;
}
