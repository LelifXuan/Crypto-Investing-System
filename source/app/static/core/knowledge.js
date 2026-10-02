export const knowledgeCatalogVersion = "v1.11-nav-sync"; // UI3-NAV-001: alert-center 引用收敛到 ai-strategy

export const knowledgePageFilters = [
  { key: "market-analysis", label: "技术指标" },
  { key: "market-structure", label: "形态结构" },
  { key: "ai-strategy", label: "AI 策略" },
  { key: "monitoring-overview", label: "监控总览" },
  { key: "macro-calendar", label: "宏观日历" },
  { key: "market-events", label: "市场事件" },
  { key: "knowledge-base", label: "知识百科" },
  { key: "risk", label: "风险管理" },
  { key: "ashare-etf", label: "A股ETF" },
  { key: "btc-derivatives", label: "BTC衍生品" },
];

export const knowledgeLevelFilters = [
  { key: "all", label: "全部等级" },
  { key: "basic", label: "基础" },
  { key: "intermediate", label: "进阶" },
  { key: "advanced", label: "高级" },
];

export function term(id, label, options = {}) {
  return {
    id,
    term: label,
    aliases: options.aliases || [],
    category: options.category || "technical",
    family: options.family || "general",
    level: options.level || "intermediate",
    display_mode: options.display_mode || "full",
    importance: options.importance || "useful",
    summary: options.summary || options.definition || "",
    definition: options.definition || options.summary || "",
    why_it_matters: options.why_it_matters || "",
    formula: options.formula || "",
    how_to_use: options.how_to_use || "",
    useful_when: options.useful_when || "",
    thresholds: options.thresholds || [],
    risk_note: options.risk_note || "",
    example: options.example || "",
    page_refs: options.page_refs || ["knowledge-base"],
    related_terms: options.related_terms || [],
    tags: options.tags || [],
    type: options.type || "term",
    purpose: options.purpose || "",
    when_to_use: options.when_to_use || [],
    page_walkthrough: options.page_walkthrough || [],
    data_lineage: options.data_lineage || [],
    caveats: options.caveats || [],
    related_pages: options.related_pages || [],
  };
}

const technicalItems = [
  term("ohlcv", "K线 / Candle / OHLCV", {
    aliases: ["open", "high", "low", "close", "volume"],
    family: "price",
    level: "basic",
    summary: "一根 K 线压缩了某个周期内的开、高、低、收和成交量。",
    definition: "K 线不是行情本身，而是时间切片。收盘价代表该周期最终被市场接受的位置，影线代表曾经到达但没有稳定接受的位置，成交量说明该周期有多少换手参与。",
    risk_note: "单根长影线经常只是扫止损或薄盘口冲击，不能直接等同于趋势反转。",
    page_refs: ["market-analysis", "market-structure", "ai-strategy"],
    related_terms: ["Timeframe / 周期", "Breakout / 突破"],
    tags: ["price", "core"],
  }),
  term("timeframe", "Timeframe / 周期", {
    aliases: ["1h", "4h", "1d", "1w", "1W", "1M", "30d"],
    family: "timeframe",
    level: "basic",
    summary: "周期决定一根 K 线覆盖的时间，也决定信号用途。",
    definition: "低周期更接近执行噪声，高周期更接近方向背景。1h 常用于入场触发，4h 常用于结构确认，1d/1w 更适合判断主趋势和风险背景。",
    useful_when: [
      "开仓前先确认 1d/1w 主趋势方向，再用 4h/1h 找入场触发：BTC 当前 1d EMA 多头排列 + 4h 回踩 EMA20 不破 → 找 1h 收盘重新站回做多。",
      "跨周期冲突时降低合约仓位：1d 偏空 + 4h 反弹到 EMA20 附近 → 4h 反弹不应直接升级为多头计划，应等 4h 收盘跌破或 1d 收复再决策。",
      "短线噪声过滤：1h 在阻力位反复穿刺影线不破 → 切到 15m 看是否完成 5 根连续收阴/收阳，否则视为假突破。",
      "周期放大减少止损：1h 入场 0.5% 止损可以，放到 4h 同位置则要 1-1.5% 止损，ATR 自动放大 2-3 倍。",
    ],
    page_refs: ["market-analysis", "market-structure", "ai-strategy"],
    related_terms: ["EMA 指数移动平均线 / Exponential Moving Average", "ATR 平均真实波幅", "Risk-Reward Ratio / 风险收益比"],
    tags: ["timeframe"],
  }),
  term("sma", "SMA 简单移动平均线", {
    aliases: ["SMA20", "MA"],
    family: "trend",
    summary: "SMA 是固定窗口内价格的算术平均，常作为慢速趋势基准。",
    definition: "SMA 对窗口内每个价格给同等权重，因此比 EMA 更慢、更平滑。它适合观察中期成本区和均值回归，不适合捕捉快速启动。",
    how_to_use: "在横盘市场里，价格围绕 SMA 往返更常见；在趋势市场里，SMA 的斜率和价格是否持续站在均线上方更重要。",
    related_terms: ["EMA 指数移动平均线 / Exponential Moving Average"],
    page_refs: ["market-analysis"],
    tags: ["trend"],
  }),
  term("ema", "EMA 指数移动平均线 / Exponential Moving Average", {
    aliases: ["EMA12", "EMA30", "EMA60", "EMA120", "EMA200"],
    family: "trend",
    level: "basic",
    importance: "core",
    summary: "EMA 更重视近期价格，用来观察趋势成本、排列、发散和纠缠。",
    definition: "EMA 对近期收盘价赋予更高权重，所以比 SMA 更快反映趋势变化。它的核心不是“碰线买卖”，而是看短、中、长期市场成本是否同向排列，以及价格回踩后是否仍被趋势成本承接。",
    how_to_use: "多头排列指短 EMA > 中 EMA > 长 EMA，例如 EMA30 > EMA60 > EMA120，说明近期成本持续抬高，回踩后更容易恢复上行。空头排列相反，反弹更容易被中长期成本压制。均线发散表示多条 EMA 间距扩大，趋势速度提高，但若价格远离均线且 ATR/NATR 同时上升，追价风险也增加。均线纠缠表示多条 EMA 贴近并反复交叉，方向优势不足，此时突破前的 EMA 信号权重应降低。",
    thresholds: [
      "多头排列：短 EMA > 中 EMA > 长 EMA，且斜率整体向上。",
      "空头排列：短 EMA < 中 EMA < 长 EMA，且斜率整体向下。",
      "均线发散：EMA 间距持续扩大，趋势加速但追价风险升高。",
      "均线纠缠：EMA 间距收窄并反复交叉，等待收盘突破更重要。",
    ],
    example: "技术指标页中 EMA30 > EMA60 > EMA120，价格回踩 EMA30 后收回，同时 RSI 守在 50 上方，比单纯看到价格在均线上方更接近多头延续证据。",
    page_refs: ["market-analysis", "monitoring-overview", "ai-strategy"],
    related_terms: ["Vegas 通道 / Vegas Channel", "ADX 平均趋向指数"],
    tags: ["trend", "core"],
  }),
  term("vegas_channel", "Vegas 通道 / Vegas Channel", {
    aliases: ["Vegas", "Vegas Channel"],
    family: "trend",
    importance: "core",
    summary: "Vegas 通道用多组 EMA 描述趋势快慢成本带。",
    definition: "Vegas 通道把短线动能、快轨和慢轨放在同一张图里。快线反映短线资金是否开始加速，慢轨反映趋势成本带是否仍稳定。",
    thresholds: [
      "EMA12 上穿并收盘站稳：短线动能转强，但仍需成交量或结构确认。",
      "EMA12 下穿并收不回：短线趋势降级，减少追多。",
      "快慢轨金叉：通道方向转强，适合等待回踩确认。",
      "快慢轨死叉：通道方向转弱，检查原趋势失效条件。",
    ],
    page_refs: ["market-analysis"],
    related_terms: ["EMA 指数移动平均线 / Exponential Moving Average"],
    tags: ["trend"],
  }),
  term("vwap", "VWAP 成交量加权平均价 / Volume Weighted Average Price", {
    aliases: ["VWAP50", "VWAP100", "vwap_50", "vwap_100", "vwap_spread_pct", "vwap_slope_10"],
    family: "volume",
    level: "intermediate",
    importance: "core",
    summary: "VWAP 用成交量给价格加权，描述一段窗口内市场的实际成交成本中枢。",
    definition: "VWAP 与普通均线最大的区别是成交量权重。放量成交的价格会更强地影响 VWAP，因此它更接近“多数资金真实成交成本”，适合判断价格是在成本上方被承接，还是在成本下方被压制。",
    how_to_use: "价格高于 VWAP50，且 VWAP50 高于 VWAP100，说明短期成交成本位于长期成本之上，偏多结构更可信；价格低于 VWAP50，且 VWAP50 低于 VWAP100，说明短期成本被压在长期成本下方，反弹更容易被卖压拦截。若价格贴近 VWAP50，VWAP50/100 纠缠，则应视为成本区震荡，等待放量离开成本区。",
    thresholds: [
      "多头成本结构：Close > VWAP50 > VWAP100，且 VWAP slope 10 向上。",
      "空头成本结构：Close < VWAP50 < VWAP100，且 VWAP slope 10 向下。",
      "价格缓冲：价格距离 VWAP50 约 1% 内视为成本区观察，不急于追单。",
      "VWAP spread：VWAP50 与 VWAP100 差距超过约 0.5% 时，成本结构更清晰。",
    ],
    example: "技术指标页中 BTC 收盘价站上 VWAP50，VWAP50 也在 VWAP100 上方，同时 OBV 不再下滑，说明回踩成本区后重新承接，比单纯站上普通均线更有成本确认意义。",
    page_refs: ["market-analysis", "monitoring-overview", "ai-strategy"],
    related_terms: ["Volume Surge Ratio / 成交量放大倍数", "EMA 指数移动平均线 / Exponential Moving Average", "OBV 能量潮"],
    tags: ["volume", "cost", "core"],
  }),
  term("rsi", "RSI 相对强弱指数 / Relative Strength Index", {
    aliases: ["RSI14"],
    family: "momentum",
    summary: "RSI 衡量上涨幅度相对下跌幅度的强弱。",
    definition: "RSI 是动量位置指标，不是简单的超买超卖开关。强趋势中 RSI 可以长期位于 50 上方甚至 70 附近，弱趋势中也可以长期低于 50。",
    how_to_use: "重点看 RSI 是否确认价格新高/新低，以及回落时是否守住 50 中轴。价格创新高但 RSI 不创新高，更像趋势质量下降；价格回踩但 RSI 守住 50，则说明多头动能尚未破坏。",
    risk_note: "强趋势里逆着 RSI 高低位抄顶摸底，通常比顺势等待回踩更危险。",
    page_refs: ["market-analysis", "ai-strategy"],
    related_terms: ["Divergence 背离", "MACD"],
    tags: ["momentum", "core"],
  }),
  term("macd", "MACD", {
    aliases: ["MACD Histogram", "MACD柱"],
    family: "momentum",
    summary: "MACD 用快慢 EMA 的差值衡量趋势动能扩张或收缩。",
    how_to_use: "价格继续上涨但 MACD 柱缩短，说明上行动能边际减弱；若成交量、CVD 也不确认，背离风险更高。金叉死叉滞后明显，最好与结构突破、回踩或失效条件一起看。",
    risk_note: "MACD 在横盘区间会反复交叉，容易产生噪音。横盘里更看重区间边界和成交量确认。",
    page_refs: ["market-analysis", "ai-strategy"],
    tags: ["momentum", "core"],
  }),
  term("bollinger_bands", "BOLL 布林带 / Bollinger Bands", {
    aliases: ["BOLL", "BBANDS", "Percent B", "%B", "Bollinger Bandwidth"],
    family: "volatility",
    summary: "布林带用均线和标准差描述价格相对波动范围的位置。",
    how_to_use: "带宽长期收缩后放量突破，更可能进入波动释放。价格沿上轨运行不等于必须回落，可能只是趋势很强；关键要看带宽、收盘位置和成交量。",
    risk_note: "贴上轨不是天然做空，贴下轨也不是天然做多。趋势行情里价格可以沿轨运行很久。",
    page_refs: ["market-analysis"],
    tags: ["volatility"],
  }),
  term("percent_b", "Percent B / %B", {
    aliases: ["%B"],
    family: "volatility",
    summary: "%B 显示价格在布林带上下轨之间的位置。",
    how_to_use: "%B 接近 1 表示价格靠近上轨，接近 0 表示靠近下轨。趋势强时 %B 可长期偏高；震荡时极端 %B 更适合等待回归确认。",
    page_refs: ["market-analysis"],
    tags: ["volatility"],
  }),
  term("bollinger_bandwidth", "Bollinger Bandwidth / 布林带宽度", {
    aliases: ["BB Width", "bbands_width"],
    family: "volatility",
    summary: "布林带宽度衡量波动压缩和释放。",
    how_to_use: "带宽收窄说明波动压缩，不代表方向；带宽扩张同时收盘突破关键位，才更接近可交易的波动释放。",
    page_refs: ["market-analysis", "ai-strategy"],
    tags: ["volatility"],
  }),
  term("atr", "ATR 平均真实波幅", {
    aliases: ["ATR14"],
    family: "volatility",
    summary: "ATR 衡量真实波动幅度，用于止损距离和仓位缩放。",
    how_to_use: "ATR 升高时，同样百分比仓位承担的实际价格风险更大。止损距离、试探仓和杠杆倍数都应该随 ATR 调整。",
    page_refs: ["market-analysis", "ai-strategy"],
    tags: ["volatility"],
  }),
  term("natr", "NATR 标准化波幅 / Normalized ATR", {
    aliases: ["NATR14", "NATR 14"],
    family: "volatility",
    summary: "NATR 把 ATR 转成百分比，便于比较不同标的的波动风险。",
    how_to_use: "NATR 位于高分位时，应降低杠杆和市价追单；低分位则要警惕压缩后的波动释放。",
    page_refs: ["market-analysis", "ai-strategy"],
    tags: ["volatility"],
  }),
  term("adx", "ADX 平均趋向指数", {
    aliases: ["ADX14", "+DI", "-DI", "plus_di", "minus_di"],
    family: "trend",
    summary: "ADX 衡量趋势强度，+DI/-DI 描述方向优势。",
    thresholds: ["18 以下趋势弱", "22-30 趋势开始成形", "30 以上趋势强但拥挤风险升高"],
    page_refs: ["market-analysis"],
    tags: ["trend"],
  }),
  term("kdj", "KDJ 随机指标", {
    aliases: ["K", "D", "J", "KDJ J"],
    family: "momentum",
    summary: "KDJ 用价格在近期高低区间中的位置衡量短线动量。",
    risk_note: "震荡中 KDJ 很敏感，趋势中又容易长期钝化，必须配合结构位置。",
    page_refs: ["market-analysis", "ai-strategy"],
    tags: ["momentum"],
  }),
  term("cci", "CCI 顺势指标 / Commodity Channel Index", {
    aliases: ["CCI20"],
    family: "momentum",
    summary: "CCI 衡量价格偏离典型价格均值的程度。",
    page_refs: ["market-analysis", "ai-strategy"],
    tags: ["momentum"],
    risk_note: [
      "CCI 极端值当反转：BTC 强势趋势中 CCI 可长期 > +150，这不代表顶部。",
      "震荡市 CCI 失效：价格在区间内时 CCI 反复穿越 ±100 产生大量噪音。",
    ],
  }),
  term("obv", "OBV 能量潮", {
    aliases: ["On-Balance Volume"],
    family: "volume",
    summary: "OBV 把上涨日成交量累加、下跌日成交量扣除，观察量能是否支持方向。",
    thresholds: [
      "OBV 绝对值不适合跨标的比较，应看斜率、变化率和价格是否同向。",
      "价格创新高而 OBV 不创新高：突破质量下降。",
      "价格横盘而 OBV 抬升：可能存在吸收或提前累积。",
    ],
    page_refs: ["market-analysis", "ai-strategy"],
    tags: ["volume"],
  }),
  term("volume_surge_ratio", "Volume Surge Ratio / 成交量放大倍数", {
    aliases: ["volume surge", "volume ratio"],
    family: "volume",
    summary: "成交量放大倍数比较当前成交量和近期均量。",
    how_to_use: "突破伴随放量更可信；高位放量但价格推进变慢，可能是派发或换手加剧。",
    page_refs: ["market-analysis", "ai-strategy"],
    tags: ["volume"],
  }),
  term("divergence", "Divergence 背离", {
    aliases: ["背离"],
    category: "alert",
    family: "risk",
    summary: "价格与动能或量能不同步，提示趋势质量下降。",
    definition: "背离不是反向开仓信号，而是趋势效率下降的证据。有效背离至少要确认价格收盘形成新高/新低，指标没有同步确认，随后结构出现收回、破坏或回踩失败。",
    thresholds: [
      "顶背离：价格收盘新高，但 RSI/MACD/OBV/KDJ 未同步新高。",
      "底背离：价格收盘新低，但动能或量能指标未同步新低。",
      "确认条件：价格重新跌回或收回关键结构位，而不是只看指标拐头。",
    ],
    page_refs: ["ai-strategy", "market-analysis"],
    tags: ["alert", "risk"],
  }),
  term("breakout", "Breakout / 突破", {
    aliases: ["False Breakout", "假突破", "突破"],
    family: "structure",
    summary: "有效突破要求收盘离开关键区间，并得到后续行为确认。",
    page_refs: ["market-structure", "ai-strategy"],
    tags: ["structure"],
  }),
];

const structureItems = [
  term("market_structure", "Market Structure / 市场结构", {
    aliases: ["HH", "HL", "LH", "LL", "Swing", "Pivot"],
    family: "swing",
    summary: "用摆动高低点序列判断趋势延续或转弱。",
    definition: "连续 HH/HL 表示买方能不断推高并守住回撤，连续 LH/LL 表示卖方压低反弹并继续打低。",
    useful_when: [
      "判断趋势质量：连续 3 个 HH/HL + 每次 HL 抬高幅度类似 → 趋势健康；HH 抬高但 HL 不再抬高 → 动能减弱，仓位减半。",
      "找止损位：多头入场后止损放在最近 HL 下方 1×ATR，不要放在最近一根 K 线低点；空头同理放在最近 LH 上方 1×ATR。",
      "判断方向失效：4h 出现连续 2 个 LH 抬高失败 + LL 跌破前低 → 至少 30 分钟内不再做多，改为反弹到阻力做空或观望。",
      "1d 周期出现连续 3 个 HH 但 HL 持平 → 趋势末端，动量耗尽，止盈分批上提，止损收紧到最近 HL。",
    ],
    page_refs: ["market-structure", "market-analysis"],
    related_terms: ["BOS / Break of Structure 与 CHOCH / Change of Character", "Liquidity Sweep / 流动性扫单", "Timeframe / 周期"],
    tags: ["structure", "core"],
  }),
  term("swing_high_low", "Swing High / Swing Low / 摆动高低点", {
    aliases: ["Swing High", "Swing Low"],
    family: "swing",
    summary: "摆动高低点是结构判断的基本节点。",
    page_refs: ["market-structure"],
    tags: ["structure"],
  }),
  term("pivot_fractal", "Pivot / Fractal / 枢轴与分形", {
    aliases: ["Pivot", "Fractal"],
    family: "swing",
    summary: "枢轴点用局部高低点识别短期转折。",
    risk_note: "低周期分形高度敏感，单根反向 K 线就会重画；不要把孤立的低周期枢轴当独立信号，必须结合高周期结构（HH/HL/LH/LL）和成交量一起判断。",
    page_refs: ["market-structure"],
    tags: ["structure"],
  }),
  term("hh_hl_lh_ll", "HH / HL / LH / LL", {
    aliases: ["Higher High", "Higher Low", "Lower High", "Lower Low"],
    family: "swing",
    summary: "HH/HL 是上升结构，LH/LL 是下降结构。",
    page_refs: ["market-structure"],
    tags: ["structure"],
  }),
  term("bos_choch", "BOS / Break of Structure 与 CHOCH / Change of Character", {
    aliases: ["BOS", "CHOCH", "Break of Structure", "Change of Character"],
    family: "swing",
    summary: "BOS 偏趋势延续，CHOCH 偏角色切换预警。",
    useful_when: [
      "顺势 BOS（最常见入场）：4h 多头结构中，1h 收盘突破最近 LH + 4h EMA20 同步站上 → 顺势做多，止损 4h 最近 HL 下方 1×ATR。",
      "反转 CHOCH（高胜率转折）：4h 空头结构中，1h 收盘突破最近 HH + 1d 主趋势偏多 + 4h 收复 BOS 后回踩不破 → 反转做多，止损 1h swing 下方 1.5×ATR。",
      "失败 BOS（顺势出场信号）：1h 突破 4h 阻力但 4h 收盘未确认 + 1h 收盘跌破突破位 → 突破失败，2/3 仓出场，剩余 1/3 走 trailing stop。",
    ],
    page_refs: ["market-structure", "ai-strategy"],
    related_terms: ["Market Structure / 市场结构", "Retest / 回踩确认", "Breakout / 突破", "Timeframe / 周期"],
    tags: ["structure", "core"],
  }),

  term("support_resistance", "Support / Resistance / 支撑与阻力", {
    aliases: ["Support", "Resistance"],
    family: "levels",
    summary: "支撑阻力是市场反复出现成交反应的位置。",
    page_refs: ["market-structure", "market-analysis"],
    tags: ["structure"],
  }),
  term("retest", "Retest / 回踩确认", {
    aliases: ["回踩"],
    family: "levels",
    summary: "回踩确认用于验证突破后市场是否接受新价格区。",
    useful_when: [
      "突破后回踩不破（最常见顺势入场）：4h 突破前高 + 4h 收盘 + 1h 回踩前高不破 + 1h 收盘重新站上 → 顺势做多，止损前高下方 1×ATR。",
      "突破后回踩破位（出场信号）：1h 突破 4h 阻力 + 1h 收盘跌破突破位 + 4h 收盘未确认 → 突破失败，2/3 仓出场。",
      "回踩深度控制：趋势强时回踩仅 0.382-0.5×突破幅度，趋势弱时可能 0.618-0.786。超过 0.786 大概率是趋势反转不是回踩。",
    ],
    page_refs: ["market-structure", "ai-strategy"],
    related_terms: ["Breakout / 突破", "Support / Resistance / 支撑与阻力", "BOS / Break of Structure 与 CHOCH / Change of Character"],
    tags: ["structure"],
  }),

  term("liquidity_sweep", "Liquidity Sweep / 流动性扫单", {
    aliases: ["Sweep", "扫流动性"],
    family: "levels",
    summary: "价格刺穿明显高低点后快速收回，常代表扫止损或诱导成交。",
    useful_when: [
      "扫低反转（高胜率做多）：1d 跌破前低 1% 内 + 1d 收盘站回前低 + 1h OBV 不再新低 + 1h 收回 → 反转做多，止损扫低最低点下方 1×ATR。",
      "扫高失败（顺势做空）：1d 突破前高后 1d 收盘跌破前高 + 1h 跌破 BOS 起点 → 顺势做空，止损扫高高点上方 1×ATR。",
      "扫描强弱盘区：1d 多次扫同一低点（同一价位 3+ 次测试）→ 卖方在该位置反复吸收，下一次扫低反转的概率提高。",
    ],
    page_refs: ["market-structure", "ai-strategy"],
    related_terms: ["Support / Resistance / 支撑与阻力", "Breakout / 突破", "Market Structure / 市场结构"],
    tags: ["structure", "risk"],
  }),

  term("range_consolidation", "Range / Consolidation / 区间整理", {
    aliases: ["Range", "Consolidation"],
    family: "regime",
    summary: "区间整理表示价格在被接受的上下边界内换手。",
    page_refs: ["market-structure"],
    tags: ["structure"],
  }),
  term("acceptance_rejection", "Acceptance / Rejection / 接受与拒绝", {
    aliases: ["Acceptance", "Rejection"],
    family: "regime",
    summary: "接受表示价格能停留并成交，拒绝表示价格离开后快速收回。",
    page_refs: ["market-structure"],
    tags: ["structure"],
  }),
  term("volume_profile", "Volume Profile / 成交量轮廓", {
    aliases: ["POC", "VAH", "VAL", "Value Area"],
    family: "profile",
    summary: "按价格分布成交量，用来识别 POC、VAH、VAL 和成本迁移。",
    definition: "POC 是成交最密集价格，VAH/VAL 是覆盖主要成交量的价值区上下沿。价格在价值区内代表市场仍接受该区间，离开价值区并得到确认才更像结构迁移。",
    useful_when: [
      "找支撑阻力：4h POC 价位（成交最密集）比传统 pivot 更准；BTC 1d POC 在 65k → 65k 是强支撑。",
      "判断趋势质量：趋势中 POC 持续上移 = 成本抬高，多头健康；POC 持平或下移 = 动能减弱，可能进入震荡。",
      "突破回踩入场：4h 价格突破 VAH + 4h 收盘 + 1h 回踩不破 VAH → 顺势做多，止损 POC 下方 1×ATR。",
      "价值区回归（震荡市）：价格在 VAL 和 VAH 之间反复 → 接近 VAL 不应追空，接近 VAH 不应追多，等边界拒绝或接受。",
    ],
    page_refs: ["market-structure", "ai-strategy"],
    related_terms: ["Support / Resistance / 支撑与阻力", "Breakout / 突破", "Retest / 回踩确认"],
    tags: ["profile"],
  }),

  term("regime", "Regime / 市场状态", {
    aliases: ["trend", "balance", "transition"],
    family: "regime",
    summary: "把市场环境压缩成趋势、平衡或过渡，决定策略权重。",
    useful_when: [
      "趋势市（连续 HH/HL，ADX > 25）：仓位正常，等 4h/1d EMA 回踩不破做顺势；止损 1.5×ATR，盈亏比至少 1:2。",
      "平衡市（价格在区间内换手，ADX < 20）：不做追单，等价格到区间边界看拒绝或接受；突破后 1-2 根 K 线若快速回到区间，优先当作假突破减仓。",
      "过渡市（HH/HL 与 LH/LL 频繁切换，EMA 纠缠）：把合约仓位降到 25% 以下，只做最干净的 1d 收盘确认信号；其他全部走观察。",
      "事件前（重大宏观事件 < 24 小时）：无论当前 regime，都先降仓到 1/3；事件落地后等 1-2 小时让结构定型再恢复。",
    ],
    page_refs: ["market-structure", "ai-strategy", "monitoring-overview"],
    related_terms: ["ADX 平均趋向指数", "Market Structure / 市场结构", "BOS / Break of Structure 与 CHOCH / Change of Character"],
    tags: ["structure"],
  }),
];

const alertItems = [
  term("signal_to_trade_pipeline", "Signal-to-Trade Pipeline / 信号到交易流程", {
    aliases: ["信号到交易", "trade pipeline"],
    family: "decision",
    importance: "core",
    summary: "方向信号必须经过状态置信、执行触发、风险门控和仓位许可，才变成交易。",
    definition: "本系统把分析结论拆成五步：方向证据说明市场偏多或偏空；状态置信说明证据是否够完整；盘口执行质量说明能不能以合理成本成交；交易触发说明入场条件是否已经发生；风险与仓位门控决定是否允许现货或合约参与。",
    useful_when: [
      "看到 监控总览 说 \"方向偏多\"，下一步直接看 AI 策略页：若 signal_to_trade_pipeline 状态 = \"observe_only\" 或 \"wait_confirmation\" → 合约仓位 = 0，只观察。",
      "真正可入场的场景是：方向偏多 + 状态置信 ≥ medium + 执行质量 ≥ medium + 风险 = normal + 1d 主趋势一致 + 4h 入场触发完成。这 5 项任意一项不达标，仓位上限自动减半。",
      "状态置信 = low 时，最常见的三个原因（证据缺失 / 数据滞后 / 跨页面冲突）需要先在 监控总览 看 source_alignment 补齐再回来。",
    ],
    page_refs: ["ai-strategy", "risk", "monitoring-overview"],
    related_terms: ["Confidence Label / 置信标签", "Execution Label / 执行标签", "Risk Label / 风险标签", "Entry Trigger / 入场触发"],
    tags: ["decision", "core"],
  }),

  term("chip_structure", "Chip Structure / 筹码结构", {
    aliases: ["accumulation", "distribution", "proxy", "confirmed"],
    family: "chip",
    summary: "用价格位置、量能和微观结构推断吸筹、派发或普通换手。",
    definition: "这里的筹码结构不是链上持仓，也不是交易所真实账户分布，而是把成交密集区、价值区位置、OBV/CVD、OI、资金费率、深度和滑点合成，用来判断卖压是否被吸收、上方是否在派发，或只是区间换手。",
    page_refs: ["ai-strategy"],
    tags: ["chip", "core"],
    risk_note: [
      "把 low_confidence 当真实信号：链上 / OI / CVD 任一缺失时结论不完整，AI 策略页应明示 \"证据不足\"。",
      "筹码结构与价格结构矛盾：价格 1d 突破但筹码 distribution_confirmed → 突破可能是高位派发。",
    ],
  }),
  term("evidence_quality", "Evidence Quality / 证据质量", {
    aliases: ["proxy_only", "partially_confirmed", "confirmed"],
    family: "decision",
    summary: "证据质量说明结论是代理判断、部分确认还是完整确认。",
    page_refs: ["ai-strategy", "risk"],
    tags: ["decision"],
    risk_note: [
      "把 proxy_only 当 confirmed：缺少 CVD/OI/链上时，代理逻辑只能识别 K 线行为，不代表真实买卖盘结构。",
      "AI 策略页的证据质量已显示证据不足，但策略详情仍按 confirmed 给出方向：两处状态不一致时优先以证据质量为准。",
    ],
  }),
  term("confidence_label", "Evidence Quality Score / 证据质量评分", {
    aliases: ["state confidence", "状态置信", "置信度"],
    family: "decision",
    summary: "证据质量评分衡量数据新鲜度、证据覆盖和信号一致性，不代表预测胜率或盈利概率。",
    risk_note: "该评分是启发式证据质量分（0-100），不是校准概率；系统当前不输出成功概率（p_success）。",
    page_refs: ["ai-strategy"],
    tags: ["decision"],
  }),
  term("execution_label", "Execution Label / 执行标签", {
    aliases: ["execution quality", "盘口执行质量"],
    family: "decision",
    summary: "执行标签说明盘口、滑点和波动是否支持成交，不等于已经触发入场。",
    page_refs: ["ai-strategy"],
    tags: ["decision"],
  }),
  term("risk_label", "Risk Label / 风险标签", {
    aliases: ["risk gate", "risk off"],
    family: "decision",
    summary: "风险标签优先级高于方向许可。",
    page_refs: ["ai-strategy", "risk"],
    tags: ["decision"],
  }),
  term("entry_trigger", "Entry Trigger / 入场触发", {
    aliases: ["交易触发"],
    family: "execution",
    summary: "入场触发是从观察信号进入执行信号的最后一步。",
    useful_when: [
      "回踩不破触发（最常见）：4h 收盘回踩 EMA20 后，下一根 1h 收盘重新站回 → 立即可入；但要等收盘确认，不可以 \"影线长就进\"。",
      "突破后接受触发：1d 收盘突破前高 + 4h 在突破位上方停留 1-2 根 K 线 + 成交量放大 1.5x → 突破有效，回踩不破前高做多。",
      "背离后结构失效触发：4h 底背离 + 价格跌破前低 → 等 4h 收盘重新站回前低 + RSI 同步抬高 → 反转信号确认，可以试仓。",
      "1h 收盘反向确认：1h 在支撑位反复穿刺但每次收盘都站回 + 第 3-4 次穿刺时长缩短 → 卖压耗尽，可做多。",
    ],
    page_refs: ["ai-strategy", "risk"],
    related_terms: ["Retest / 回踩确认", "Breakout / 突破", "Market Structure / 市场结构"],
    tags: ["execution"],
  }),

  term("observe_only", "Observe Only / 仅观察", {
    family: "execution",
    summary: "仅观察表示信号有信息价值，但不允许新增风险敞口。",
    page_refs: ["ai-strategy"],
    tags: ["execution"],
  }),
  term("wait_confirmation", "Wait Confirmation / 等待确认", {
    family: "execution",
    summary: "等待确认表示方向或状态有苗头，但触发条件还没完成。",
    page_refs: ["ai-strategy"],
    tags: ["execution"],
  }),
  term("funding_rate", "Funding Rate / 资金费率", {
    aliases: ["funding", "Funding Z-Score", "funding_zscore"],
    family: "derivatives",
    summary: "资金费率反映永续合约多空支付关系和拥挤度。",
    definition: "正费率通常表示多头为持仓付费，负费率表示空头付费。它更像杠杆情绪和拥挤度指标，不是单独方向信号。",
    risk_note: "强趋势中高资金费率可以持续很久，不能只因费率高就逆势做空。",
    page_refs: ["ai-strategy", "monitoring-overview"],
    tags: ["derivatives"],
  }),
  term("basis_rate", "Basis Rate / 基差率", {
    aliases: ["basis", "Basis Z-Score"],
    family: "derivatives",
    summary: "基差衡量合约价格相对现货或指数价格的升贴水。",
    risk_note: "基差变化不直接告诉你哪个方向拥挤到极致，绝对值小（接近 0）也可能只是流动性差。永远把基差和资金费率、OI 联合看，不要单独用来决定加减仓。",
    page_refs: ["ai-strategy", "monitoring-overview"],
    tags: ["derivatives"],
  }),
  term("mark_price", "Mark Price / 标记价", {
    aliases: ["mark"],
    family: "derivatives",
    summary: "标记价是合约风控参考价，影响未实现盈亏和强平风险。",
    risk_note: "标记价由交易所聚合计算，不同交易所规则不同（资金费率、指数成分、现货篮子）。跨交易所对比时务必先确认标记价口径一致；做对冲时以本交易所的标记价为强平依据。",
    page_refs: ["market-analysis", "ai-strategy"],
    tags: ["derivatives"],
  }),
  term("index_price", "Index Price / 指数价", {
    aliases: ["index"],
    family: "derivatives",
    summary: "指数价聚合多个市场，用作合约公允价格锚。",
    page_refs: ["ai-strategy", "monitoring-overview"],
    tags: ["derivatives"],
  }),
  term("price_deviation", "Price Deviation / 价格偏离", {
    aliases: ["Price-to-Mark Deviation", "Price-to-Index Deviation", "deviation"],
    family: "derivatives",
    summary: "价格偏离衡量最新成交价相对标记价或指数价的偏离程度。",
    risk_note: "偏离在极端行情（插针 / 流动性冲击）下会瞬间扩张并快速修复；不要把一次插针造成的偏离当长期趋势；市价单和止损单应优先用标记价 / 指数价做基准。",
    page_refs: ["ai-strategy"],
    tags: ["derivatives"],
  }),
  term("open_interest", "OI / Open Interest / 未平仓量", {
    aliases: ["OI", "OI Change"],
    family: "microstructure",
    summary: "OI 是未平仓合约存量，用来区分新仓推动和平仓释放。",
    risk_note: "OI 本身不告诉多空方向，必须结合价格、CVD 和资金费率。",
    page_refs: ["ai-strategy", "monitoring-overview"],
    related_terms: ["open-interest", "funding-rate", "basis-rate"],
    tags: ["microstructure"],
  }),
  term("cvd", "CVD 累计成交量差", {
    aliases: ["Delta", "CVD Delta"],
    family: "microstructure",
    summary: "CVD 累计主动买入与主动卖出成交差。",
    page_refs: ["ai-strategy"],
    tags: ["microstructure"],
  }),
  term("depth_slippage_spread", "Depth / Slippage / Spread / 深度、滑点与价差", {
    aliases: ["Depth 10bps", "Depth 50bps", "Depth 100bps", "Slippage", "Spread", "liquidity"],
    family: "microstructure",
    summary: "深度、滑点和价差共同衡量执行质量。",
    definition: "盘口深度回答当前价格附近有多少可成交流动性；spread 回答立即买卖要付出多少价差；slippage 回答指定金额吃单后平均成交价会偏离中间价多少。三者描述的是能不能以合理成本执行，不是方向。",
    thresholds: ["10bps 深度下降：近端成交质量变差", "50/100bps 深度下降：大单冲击风险升高", "spread 扩大：市价成交成本升高", "单边滑点升高：对应方向追价风险升高"],
    page_refs: ["ai-strategy", "risk"],
    tags: ["liquidity", "microstructure"],
  }),
  term("stop_loss", "Stop Loss / 止损", {
    family: "risk",
    summary: "止损是交易假设失效的位置，不是随意亏损额度。",
    useful_when: [
      "结构止损（最优先）：多头止损放在最近 HL 下方 1×ATR；空头止损放在最近 LH 上方 1×ATR。结构止损比固定百分比更合理。",
      "ATR 倍数止损（适合突破入场）：突破入场止损 = 突破位 ± 1.5×ATR，避免 1-1.2×ATR 太近被扫。趋势中可放宽到 2-2.5×ATR。",
      "百分比止损（仅做最后兜底）：账户资金的 1-2% 是单笔最大亏损锚，不是 \"入场价 - 2%\"。先算 \"我愿意亏多少\" 再算 \"止损放哪\"。",
      "时间止损：超过计划持仓时长 2 倍仍未触发预期走势 → 主动减仓，避免资金被无效占用。",
    ],
    page_refs: ["risk", "ai-strategy"],
    related_terms: ["ATR 平均真实波幅", "Position Sizing / 仓位 sizing", "Risk-Reward Ratio / 风险收益比", "Liquidation / Liquidation Distance / 强平距离"],
    tags: ["risk"],
  }),

  term("take_profit", "Take Profit / 止盈", {
    family: "risk",
    summary: "止盈用于在目标区或风险收益下降时锁定收益。",
    useful_when: [
      "分批止盈（最推荐）：入场后先在 1R（=止损距离）平 1/3 仓锁本，2R 平第二仓，剩余 1/3 走 trailing stop。这样既不会错过大行情，也不会一笔回吐。",
      "结构止盈：多头在前期 VAH/VAL 或前高前低附近 + RSI 顶背离 → 主动减仓；剩余 1/3 用 trailing stop（最近 4h swing low 下方 1×ATR）。",
      "ATR 倍数止盈：BTC 在 1d ATR 3% 时，趋势中至少 2-3×ATR 才有意义（约 6-9%），1×ATR 的小目标不值得动。",
      "时间止盈：若入场后 2 个时间窗（4h 入场 → 8h 后）未走出 1R 距离，说明判断不成立，主动减仓观望。",
    ],
    page_refs: ["risk"],
    related_terms: ["Volume Profile / 成交量轮廓", "ATR 平均真实波幅", "Risk-Reward Ratio / 风险收益比"],
    tags: ["risk"],
  }),

  term("position_sizing", "Position Sizing / 仓位 sizing", {
    aliases: ["Risk per Trade", "Max Leverage", "Exposure", "Concentration Risk"],
    family: "risk",
    summary: "仓位 sizing 把信号强度转成实际资金风险。",
    risk_note: "杠杆不是确定性放大器。BTC 单日波动经常超过 5%，50x 合约意味着 1% 行情 ≈ 50% 账户波动；高杠杆只在低波动 + 强确认 + 紧止损下短暂使用，不能作为常态。",
    page_refs: ["ai-strategy", "risk"],
    tags: ["risk"],
  }),
  term("liquidation_distance", "Liquidation / Liquidation Distance / 强平距离", {
    aliases: ["Liquidation", "强平"],
    family: "risk",
    summary: "强平距离衡量价格离强制平仓还有多远。",
    useful_when: [
      "强平距离 < 止损距离 1.5×：开仓时必须先算 \"强平价 vs 止损价\"。BTC 20x 杠杆下强平距离仅 5%，稍微波动就归零。",
      "建议最小强平距离：日内 4h 入场至少留 4-5% 强平距离（10-15x 杠杆），1d 入场至少 8-10%（5-10x 杠杆）。",
      "高波动期（NATR > 4% 或重要事件前 2 小时）强平距离要放大 1.5-2×，否则即使方向对也容易被瞬时插针扫掉。",
      "强平距离 + 流动性联合检查：强平价附近订单簿稀薄（< 50k USD）→ 真实强平价可能比显示更近。",
    ],
    page_refs: ["risk", "ai-strategy"],
    related_terms: ["Funding Rate / 资金费率", "ATR 平均真实波幅", "Position Sizing / 仓位 sizing", "Stop Loss / 止损"],
    tags: ["risk"],
  }),

  term("invalidation_level", "Invalidation Level / 失效位", {
    family: "risk",
    summary: "失效位是交易假设被证明错误的位置。",
    page_refs: ["market-structure", "ai-strategy"],
    tags: ["risk"],
  }),
  term("risk_reward_ratio", "Risk-Reward Ratio / 风险收益比", {
    aliases: ["RR"],
    family: "risk",
    summary: "风险收益比比较潜在收益和计划亏损。",
    useful_when: [
      "入场前必做：算出 \"止损距离\" 和 \"目标距离\"，RR ≥ 1:2 才考虑入场。BTC 1h 入场 0.5% 止损，目标至少 1% 才算合格。",
      "RR < 1:1.5 直接放弃：BTC 1d ATR 3% 时，结构止损已经 4-5%，目标至少 6-8% 才有 1:1.5。",
      "胜率补偿：RR 1:1.5 + 胜率 ≥ 60% 才长期正期望；RR 1:2.5 胜率 45% 也正期望。",
      "复盘实际 RR：每笔交易后记录 \"实际止损\" 和 \"实际止盈\"，每月看实际 RR 分布。理论 RR 1:3 但实际常 1:1.5 → 多数交易被噪声扫止损。",
    ],
    page_refs: ["risk"],
    related_terms: ["Stop Loss / 止损", "Take Profit / 止盈", "Position Sizing / 仓位 sizing"],
    tags: ["risk"],
  }),

];

const macroItems = [
  term("cpi", "CPI / Consumer Price Index / 消费者物价指数", {
    aliases: ["US CPI", "Core CPI", "通胀"],
    family: "inflation",
    summary: "CPI 衡量居民消费价格变化，是利率预期的重要输入。",
    risk_note: "CPI 发布时先看实际值相对预期，再看美债收益率、DXY 和风险资产是否同向确认。",
    page_refs: ["macro-calendar", "monitoring-overview", "market-events"],
    tags: ["macro", "inflation"],
  }),
  term("nfp", "NFP / Nonfarm Payrolls / 非农就业", {
    aliases: ["Nonfarm Payrolls", "非农"],
    family: "labor",
    summary: "NFP 衡量美国非农新增就业，是增长和工资通胀的重要信号。",
    page_refs: ["macro-calendar", "monitoring-overview", "market-events"],
    tags: ["macro", "labor"],
  }),
  term("fomc", "FOMC / Federal Open Market Committee / 美联储议息会议", {
    aliases: ["Fed", "Dot Plot", "Powell"],
    family: "policy",
    summary: "FOMC 决定美国货币政策路径，影响全球流动性和风险偏好。",
    page_refs: ["macro-calendar", "monitoring-overview", "market-events"],
    tags: ["macro", "policy"],
  }),
  term("dxy", "DXY / US Dollar Index / 美元指数", {
    aliases: ["US Dollar Index", "美元指数"],
    family: "fx",
    summary: "DXY 衡量美元相对一篮子主要货币的强弱。",
    useful_when: [
      "DXY 周线跌破 200 周均线 + RSI 周线 < 40 → 美元弱势周期开始，BTC / 风险资产 3-6 个月窗口偏多。",
      "DXY 日线突破前高 + EUR/USD 跌破 1.05 + 10Y-2Y 利差走阔 → 美元强势，BTC 反弹做空为主，USDT/USD 折价扩大。",
      "DXY 与 BTC 反向相关度检查：60 日滚动相关性 > -0.5 时，DXY 是 BTC 入场/出场的高权重过滤；相关性接近 0 时，DXY 信号失效。",
    ],
    page_refs: ["monitoring-overview", "market-events"],
    related_terms: ["Risk-On / Risk-Off / 风险偏好", "US10Y / 美国10年期国债收益率", "Financial Conditions / 金融条件"],
    tags: ["macro", "fx"],
  }),

  term("us10y", "US10Y / 美国10年期国债收益率", {
    aliases: ["US 10Y", "10Y Treasury"],
    family: "rates",
    summary: "US10Y 是长期无风险利率和贴现率的重要代理。",
    useful_when: [
      "US10Y 4 周内上行 > 30bp：标普/BTC 估值压力加大，BTC ETF 资金可能转负。突破入场需 1d 收盘 + 1.5×成交量确认，否则视为假突破。",
      "US10Y 下行 + 实际收益率同步下行（Real Yield < 1.5%）：黄金 / BTC 估值环境改善，加密突破有效性提高，可恢复 1:2.5 风险收益比入场。",
      "US10Y 与 2Y 利差快速收窄（曲线陡峭化）+ 股票创新高：常见 \"软着陆\" 交易窗口，Risk-On 资产偏多。",
      "US10Y 与 DXY 同向上行：避险 + 紧缩双重压力 → 加密反弹阻力强，应降低仓位 + 加快止盈。",
    ],
    page_refs: ["monitoring-overview", "macro-calendar"],
    related_terms: ["US2Y / 美国2年期国债收益率", "Real Yield / 实际收益率", "DXY / US Dollar Index / 美元指数", "10Y-2Y Spread / 10年-2年利差"],
    tags: ["macro", "rates"],
  }),

  term("us2y", "US2Y / 美国2年期国债收益率", {
    aliases: ["US 2Y"],
    family: "rates",
    summary: "US2Y 更敏感地反映近期政策利率预期。",
    page_refs: ["monitoring-overview", "macro-calendar"],
    tags: ["macro", "rates"],
  }),
  term("ten_two_spread", "10Y-2Y Spread / 10年-2年利差", {
    aliases: ["10Y2Y", "2s10s"],
    family: "rates",
    summary: "10Y-2Y 利差反映收益率曲线形态和经济周期预期。",
    page_refs: ["monitoring-overview"],
    tags: ["macro", "rates"],
  }),
  term("real_yield", "Real Yield / 实际收益率", {
    aliases: ["real_yield_10y", "tips_real_yield", "10Y TIPS", "TIPS 实际收益率", "实际利率"],
    family: "rates",
    summary: "实际收益率约等于名义收益率扣除通胀预期。",
    useful_when: [
      "实际收益率（10Y TIPS）周线 < 0%：黄金 / BTC 估值环境改善，加密突破可提高杠杆至 1.5× 正常水平。",
      "实际收益率从 -1% 反弹到 +0.5%：黄金 / BTC 估值压力上升，杠杆应降低 30-50%，突破入场需更严格确认。",
      "实际收益率快速上行 + DXY 同步走强：Risk-Off 强信号，crypto 应降仓 + 加快止盈。",
    ],
    page_refs: ["monitoring-overview"],
    related_terms: ["US10Y / 美国10年期国债收益率", "DXY / US Dollar Index / 美元指数", "Financial Conditions / 金融条件", "TGA / Treasury General Account / 美国财政部现金账户"],
    tags: ["macro", "rates"],
  }),

  term("vix", "VIX / 波动率指数", {
    family: "risk",
    summary: "VIX 衡量美股隐含波动率和风险厌恶程度。",
    page_refs: ["monitoring-overview", "market-events"],
    tags: ["macro", "risk"],
    risk_note: [
      "VIX 低位追多：VIX < 12 通常意味着市场过度自满，标的已透支 → 此时追多容易遇到突然 VIX spike。",
      "VIX 单独判断方向：VIX 是波动率 / 风险偏好指标，不是方向指标。高 VIX 时方向可能继续向下，但 VIX 自身不告诉你方向。",
    ],
  }),
  term("hy_oas", "HY OAS / 高收益债利差", {
    family: "credit",
    summary: "HY OAS 衡量高收益债相对国债的信用风险溢价。",
    page_refs: ["monitoring-overview"],
    tags: ["macro", "credit"],
    risk_note: [
      "HY OAS 单日变化大（> 10bp）常见：需看 4 周趋势确认，单日噪音大。",
      "HY OAS 与股票同步：HY OAS 走阔时股票可能仍涨（流动性主导），但 2-3 周后会跟随下跌。",
    ],
  }),
  term("financial_conditions", "Financial Conditions / 金融条件", {
    family: "liquidity",
    summary: "金融条件综合利率、信用、股市和美元等变量。",
    useful_when: [
      "Goldman / Bloomberg 金融条件指数周线收紧 > 0.5σ：标普/BTC 突破入场需要 1d 收盘 + 1.5× 成交量 + 4h EMA 不破，缺一不可。",
      "金融条件放松 + 实际收益率下行 + DXY 弱 + 信用利差收窄：最友好 Risk-On 背景，BTC 突破可恢复 1:2.5 风险收益比 + 正常杠杆。",
      "金融条件指数连续 4 周收紧：通常对应 USD 走强 + 风险资产回调；应降低加密杠杆 30-50%，加快止盈到 1.5R。",
    ],
    page_refs: ["monitoring-overview"],
    related_terms: ["DXY / US Dollar Index / 美元指数", "US10Y / 美国10年期国债收益率", "Real Yield / 实际收益率", "HY OAS / 高收益债利差"],
    tags: ["macro", "liquidity"],
  }),

  term("tga", "TGA / Treasury General Account / 美国财政部现金账户", {
    family: "liquidity",
    summary: "TGA 变化会影响银行体系准备金和市场流动性。",
    page_refs: ["monitoring-overview"],
    tags: ["macro", "liquidity"],
    risk_note: [
      "TGA 与 RRP 同时上升：双重吸流动性，crypto 承压比单一指标更强。",
      "TGA 季节性变化：季度末、4 月报税季 TGA 上升是常规，需看 4-8 周趋势才确认。",
    ],
  }),
  term("on_rrp", "ON RRP / 隔夜逆回购", {
    family: "liquidity",
    summary: "ON RRP 是货币市场资金停放在美联储的工具。",
    page_refs: ["monitoring-overview"],
    tags: ["macro", "liquidity"],
    risk_note: [
      "ON RRP 接近 0 时信号失效：ON RRP 是地板缓冲，0 附近无法继续下降。",
      "ON RRP 变化与 RRP 工具使用：2021 年改革后 ON RRP 实际意义在变，看 TGA + 准备金 综合判断。",
    ],
  }),
  term("ism_pmi", "ISM PMI / 采购经理人指数", {
    family: "growth",
    summary: "ISM PMI 衡量制造业或服务业景气度。",
    page_refs: ["macro-calendar"],
    tags: ["macro", "growth"],
  }),
  term("unemployment_rate", "Unemployment Rate / 失业率", {
    family: "labor",
    summary: "失业率衡量劳动力市场松紧。",
    page_refs: ["macro-calendar"],
    tags: ["macro", "labor"],
  }),
  term("average_hourly_earnings", "Average Hourly Earnings / 平均时薪", {
    family: "labor",
    summary: "平均时薪是工资通胀压力的重要代理。",
    page_refs: ["macro-calendar"],
    tags: ["macro", "labor"],
  }),
  term("risk_on_off", "Risk-On / Risk-Off / 风险偏好", {
    family: "risk",
    summary: "Risk-On 表示资金愿意承担风险，Risk-Off 表示资金转向防御。",
    useful_when: [
      "Risk-Off 判定（任意 3 项）：DXY 周涨幅 > 1% + US10Y 当周新高 + VIX 当周涨 > 20% + HY OAS 扩大 → 进入 Risk-Off 背景。",
      "Risk-Off 期间如何做加密：BTC 仍可能涨（独立流动性驱动），但应 (a) 降低杠杆 50%，(b) 止盈加快到 1.5R，(c) 突破入场需 1d 收盘确认 + 成交量 > 1.5×20d 均量。",
      "Risk-Off 期间放空风险资产：US10Y 同步上行 + DXY 强 + VIX 突破 25 → 标普/BTC 反弹阻力更强，可做反弹到 EMA20 阻力做空，但仓位不超过 1/3。",
      "Risk-On 回归信号：VIX 从 25+ 回落到 20 以下 + US10Y 走平 + 信用利差收窄 → 加密突破有效性提高，可恢复 1:2.5 风险收益比入场。",
    ],
    page_refs: ["monitoring-overview", "market-events", "ai-strategy"],
    related_terms: ["DXY / US Dollar Index / 美元指数", "US10Y / 美国10年期国债收益率", "VIX / 波动率指数", "HY OAS / 高收益债利差"],
    tags: ["macro", "risk"],
  }),

  term("gold", "Gold / 黄金", {
    family: "cross_asset",
    summary: "黄金用于观察实际利率、美元和避险需求。",
    page_refs: ["monitoring-overview", "market-events"],
    tags: ["macro", "risk"],
  }),
  term("fed_balance_sheet_operations", "美联储资产负债表操作", {
    category: "monetary",
    family: "fed-operations",
    level: "advanced",
    display_mode: "full",
    importance: "core",
    aliases: ["fed_balance_sheet_policy", "qe_qt", "balance_sheet_runoff"],
    summary: "美联储通过资产负债表规模与结构实施 QE / QT，直接影响流动性。",
    definition: "Fed 持有国债、MBS 等资产的总规模。扩张（QE）= 释放流动性；收缩（QT）= 回收流动性。",
    formula: "Total Assets = Treasury Holdings + MBS Holdings + Other",
    useful_when: [
      "FOMC 决议日",
      "财政部发债重债期",
      "回购市场异动",
    ],
    risk_note: "Fed 在 2019/2023 多次'嘴上说不缩'但实际通过 BS 抽走流动性。",
    page_refs: ["monitoring-overview", "ai-strategy"],
    related_terms: ["iorb_corridor", "net_liquidity", "standing_repo_facility", "bank_reserves"],
    tags: ["monetary", "fed-operations", "core"],
  }),
  term("iorb_corridor", "IORB / ON RRP 利率走廊", {
    category: "monetary",
    family: "fed-operations",
    level: "advanced",
    display_mode: "full",
    importance: "core",
    aliases: ["iorb", "interest_on_reserve_balances", "on_rrp_rate", "reverse_repo_rate", "rate_corridor"],
    summary: "现代 Fed 的利率走廊是地板体系：IORB 是利率下限（floor），贴现窗口利率是上限，ON RRP 是 IORB 之下的一层额外地板。",
    definition: "IORB = Interest on Reserve Balances，银行存放在 Fed 准备金的利率，是联邦基金利率的实际下限；ON RRP rate = Overnight Reverse Repo rate，货币基金在 Fed 逆回购中放款的利率，作为额外地板（ON RRP ≤ IORB）；贴现窗口利率（Primary Credit Rate）是走廊上限。EFFR 通常紧贴 IORB 上方运行。",
    formula: "走廊宽度 = 贴现窗口利率 − IORB；地板利差 = IORB − ON RRP rate（常态约 5-15 bp）",
    useful_when: [
      "FOMC 决议日",
      "回购市场异动",
      "货币基金 YTD 收益异常",
    ],
    risk_note: "2023 年 3 月 SVB 挤兑期间，银行恐慌性涌入贴现窗口，Fed 紧急推出 BTFP 提供额外流动性。",
    page_refs: ["monitoring-overview", "ai-strategy"],
    related_terms: ["fed_balance_sheet_operations", "bank_reserves", "reverse_repo"],
    tags: ["monetary", "fed-operations", "corridor"],
  }),
  term("net_liquidity", "净流动性", {
    category: "monetary",
    family: "fed-operations",
    level: "intermediate",
    display_mode: "full",
    importance: "useful",
    aliases: ["net_liquidity_reserves", "available_liquidity"],
    summary: "Reserves - RRP - TGA，crypto 牛熊分水岭的核心指标。",
    definition: "净流动性 = 银行准备金（reserves） - 逆回购使用量（RRP） - 财政部现金账户（TGA）。这三者合计约为 Fed 总资产减去流通中现金。",
    formula: "Net Liquidity = bank_reserves - reverse_repo - tga",
    useful_when: [
      "评估 crypto 整体环境",
      "财政部季度再融资公告",
      "回购市场异动",
    ],
    risk_note: "净流动性是 crypto 与风险资产最相关的'Fed 资产负债表'指标，比 CPI 更直接。",
    page_refs: ["monitoring-overview", "ai-strategy"],
    related_terms: ["bank_reserves", "reverse_repo", "tga", "fed_balance_sheet_operations"],
    tags: ["monetary", "fed-operations", "liquidity"],
  }),
  term("standing_repo_facility", "Standing Repo Facility / Discount Window", {
    category: "monetary",
    family: "fed-operations",
    level: "advanced",
    display_mode: "full",
    importance: "core",
    aliases: ["srf", "discount_window", "bank_liquidity_facility"],
    summary: "Fed 的最后贷款人工具 — 银行系统压力的最直接信号。",
    definition: "SRF (Standing Repo Facility) = Fed 向健康银行提供隔夜抵押贷款的常备工具。Discount Window = 银行短期借款的最后渠道（贴现）。两者使用量上升 = 银行体系压力。",
    formula: "使用量 > $10B 持续 1 周 → 关注；> $50B → 危机级别",
    useful_when: [
      "评估银行体系健康度",
      "回购市场异动",
      "FOMC 决议后",
    ],
    risk_note: "2023 年 3 月 SVB 挤兑期间，贴现窗口借款从平时接近 0 飙升至 $150B+ 量级，是银行体系压力的直接体现（SRF 本身 2021 年才设立，2008 年雷曼危机时对应的是贴现窗口与 TAF 等工具）。",
    page_refs: ["monitoring-overview"],
    related_terms: ["fed_balance_sheet_operations", "bank_reserves", "iorb_corridor"],
    tags: ["monetary", "fed-operations", "stress", "core"],
  }),
  term("volatility_compression", "波动率压缩检测", {
    category: "volatility",
    family: "compression",
    level: "intermediate",
    display_mode: "full",
    importance: "useful",
    aliases: ["vol_squeeze", "bb_squeeze", "compression_ratio"],
    summary: "旧版以 BB-width / 90 期均值分桶；研究版另算真实经验百分位。",
    definition: "legacy-bb-width-ratio-v1 计算当前 BB-width / 90 期均值并映射为固定分桶。它不是 percentile rank，也不代表当前值在历史分布中的真实分位。研究版 bollinger_bandwidth_empirical_percentile 使用滚动样本 mid-rank，当前仅在 shadow 快照中发布。",
    formula: "legacy score = bucket(bb_width / bb_width_ma_90); shadow percentile = midrank(current_width, historical_widths)",
    useful_when: ["比较同一标的同一周期的带宽", "核对压缩与扩张阶段", "配合结构和成交量做研究"],
    risk_note: "旧版 ratio 分桶不得称为历史百分位。压缩本身不预测方向；shadow 指标不会改变仓位、杠杆或方向。",
    page_refs: ["monitoring-overview", "ai-strategy"],
    related_terms: ["bayesian_setup_probability", "net_liquidity", "iorb_corridor"],
    tags: ["volatility", "compression", "transition", "core"],
  }),
  term("bayesian_setup_probability", "Bayesian 设置胜率", {
    category: "scoring",
    family: "ev",
    level: "advanced",
    display_mode: "full",
    importance: "useful",
    aliases: ["setup_ev", "win_probability", "posterior"],
    summary: "P(win) = base_prior × Π(likelihoods)。V1.7.5 用 Bayesian 结构整合信号质量，评估 setup 的触发价值。",
    definition: "Bayesian posterior: prior (base 0.45) × product of likelihoods (each sub-score contributes 0.5x-1.6x based on signal quality)。",
    formula: "P(win) = 0.45 × Π(likelihoods) / Z; clamped [0.01, 0.99]",
    useful_when: ["regime transition 场景", "宽止损 + 大 TP1 交易", "vol_compression 同时存在时"],
    risk_note: "likelihoods 是硬编码启发式（非历史胜率 lookup）。后续可改为基于 setup_outcome 表的精确 posterior。",
    page_refs: ["monitoring-overview", "ai-strategy"],
    related_terms: ["volatility_compression", "net_liquidity"],
    tags: ["scoring", "ev", "bayesian", "transition"],
  }),
];

const dataQualityItems = [
  term("cache_state", "Cache State / 缓存状态", {
    aliases: ["fresh", "stale", "missing", "updating", "error"],
    family: "quality",
    summary: "缓存状态说明页面快照当前可用性。",
    page_refs: ["knowledge-base"],
    tags: ["quality"],
  }),
  term("warmup", "Warmup / 预热", {
    family: "quality",
    summary: "预热是在用户打开页面前准备常用标的和周期数据。",
    page_refs: ["knowledge-base"],
    tags: ["quality"],
  }),
  term("lookback", "Lookback / 回看窗口", {
    family: "quality",
    summary: "回看窗口决定指标或结构使用多少历史样本。",
    page_refs: ["market-analysis", "market-structure"],
    tags: ["quality"],
  }),
  term("immature_indicator", "Immature Indicator / 未成熟指标", {
    family: "quality",
    summary: "样本不足时，指标数值尚未稳定。",
    page_refs: ["market-analysis"],
    tags: ["quality"],
  }),
  term("mvrv", "MVRV / 市值实现价值比", {
    family: "onchain",
    summary: "MVRV 比较市场市值和链上实现价值，用于观察周期估值。",
    page_refs: ["monitoring-overview"],
    tags: ["onchain"],
  }),
  term("sth_mvrv", "STH-MVRV / 短期持有者 MVRV", {
    family: "onchain",
    summary: "短期持有者 MVRV 观察短线持币者盈亏压力。",
    page_refs: ["monitoring-overview"],
    tags: ["onchain"],
  }),
  term("lth_mvrv", "LTH-MVRV / 长期持有者 MVRV", {
    family: "onchain",
    summary: "长期持有者 MVRV 观察长期筹码周期位置。",
    page_refs: ["monitoring-overview"],
    tags: ["onchain"],
  }),
  term("exchange_net_position_change", "Exchange Net Position Change / 交易所净流入变化", {
    family: "onchain",
    summary: "交易所净流入上升可能代表卖压准备，净流出可能代表持有倾向。",
    page_refs: ["monitoring-overview"],
    tags: ["onchain"],
  }),
  term("active_addresses", "Active Addresses / 活跃地址", {
    family: "onchain",
    summary: "活跃地址衡量链上使用活跃度，但不能直接等同于买盘。",
    risk_note: "活跃地址 ≠ 买盘。一个地址可以是空投机器人、合约调用或自转；同一控制人的多个地址也会重复计数。看活跃地址时务必结合转账金额、UTXO 分布和实体聚类算法。",
    page_refs: ["monitoring-overview"],
    tags: ["onchain"],
  }),
  term("onchain_data_availability", "On-chain Data Availability / 链上数据可用性", {
    family: "onchain",
    summary: "链上数据不可用时，筹码结构只能依赖市场和微观结构 proxy。",
    page_refs: ["monitoring-overview", "ai-strategy"],
    tags: ["onchain", "quality"],
  }),
  term("stale_while_revalidate", "Stale-While-Revalidate / 先读旧再后台刷新", {
    family: "cache",
    level: "intermediate",
    summary: "缓存过期时先返回旧快照，后台再异步刷新 live 数据，避免页面空白。",
    risk_note: "旧缓存只能用于背景观察，不能伪装成 live 数据。",
    page_refs: ["monitoring-overview", "market-analysis", "knowledge-base"],
    tags: ["cache", "stale", "refresh"],
  }),
  term("scoring_eligibility", "Scoring Eligibility / 评分准入", {
    family: "quality",
    level: "intermediate",
    summary: "决定某个指标是否允许进入宏观总分。",
    definition: "评分准入由数据状态、来源类型、新鲜度共同决定。ok/cached 可评分；stale_cache/seed_cache 需在扩展窗口内；placeholder/web_cached 默认不评分。",
    risk_note: "空值参与评分会导致总分失真。",
    page_refs: ["monitoring-overview", "knowledge-base"],
    tags: ["score", "quality"],
  }),
  term("api_healthcheck", "API Healthcheck / API 健康检查", {
    family: "quality",
    level: "basic",
    summary: "API 健康检查记录数据源是否可连通、是否超时、是否返回可解析内容。",
    definition: "它不是交易信号，而是判断页面数据能否参与评分、是否需要读取缓存或展示 unavailable 的基础状态。",
    risk_note: "健康检查通过不代表数据适合交易；还要看时间戳、样本成熟度和评分准入。",
    page_refs: ["monitoring-overview", "knowledge-base"],
    tags: ["api", "healthcheck", "quality"],
  }),
  term("source_priority_chain", "Source Priority Chain / 数据源优先链", {
    family: "quality",
    level: "intermediate",
    summary: "同一指标可能有 live、runtime cache、seed cache 和 placeholder 多个来源，优先链决定使用顺序。",
    definition: "优先链通常按 live -> runtime cache -> seed cache -> placeholder 降级，并在页面暴露来源和置信度。",
    risk_note: "错误的优先链会把旧数据包装成新信号，是监控和策略页最危险的数据质量问题之一。",
    page_refs: ["monitoring-overview", "knowledge-base"],
    tags: ["source", "priority", "quality"],
  }),
  term("macro_never_empty_contract", "Macro Never Empty Contract / 宏观永不空契约", {
    family: "quality",
    level: "advanced",
    summary: "宏观页无论 live API 是否可用，都必须返回完整模块和指标行。",
    definition: "该契约要求后端至少返回 seed_cache 或 placeholder，避免空白页和孤立总分。",
    risk_note: "永不空不代表永远高置信度；低质量来源必须降低置信度并阻断评分。",
    page_refs: ["monitoring-overview", "knowledge-base"],
    tags: ["macro", "contract", "quality"],
  }),
  term("secret_hygiene", "Secret Hygiene / 密钥安全卫生", {
    family: "security",
    level: "basic",
    summary: "API key、代理密码和交易所密钥不得进入 Git 仓库。",
    definition: "真实密钥只能来自环境变量或 runtime 配置文件。发行包不含 .env，仅含 .env.example。",
    page_refs: ["knowledge-base"],
    tags: ["security", "secret"],
  }),
  term("cache_freshness_window", "Cache Freshness Window / 缓存新鲜度窗口", {
    family: "cache",
    level: "intermediate",
    summary: "不同频率的数据应使用不同的新鲜度与扩展可用窗口。",
    definition: "宏观月度数据可接受比行情更长的缓存窗口；日内行情则必须更短。",
    risk_note: "超过评分窗口的数据只能展示，不应参与打分。",
    page_refs: ["monitoring-overview", "knowledge-base"],
    tags: ["cache", "freshness"],
  }),
];

const etfItems = [
  term("cash_flow_etf", "现金流ETF / Cash Flow ETF", {
    aliases: ["159201", "现金流ETF"],
    category: "ashare-etf",
    family: "cash-flow",
    level: "intermediate",
    importance: "core",
    summary: "现金流ETF侧重企业现金生成能力和分红可持续性，而不是单纯追逐高股息率。",
    definition: "现金流ETF是一类以自由现金流质量、现金回报和分红持续性为核心筛选逻辑的ETF观察对象。",
    page_refs: ["ashare-etf"],
    tags: ["cash-flow", "income"],
    description: [
      "现金流传导 ETF 是一种市场观测型 ETF，筛选标准侧重于企业自由现金流质量与可持续性。",
      "核心指标：经营现金流/营业收入比例、自由现金流收益率、分红可持续性、应收/应付周期。",
      "不同于高股息策略：现金流 ETF 更关注现金生成能力而非当期分红率；高分红可能来自借贷或资产出售。",
      "交易注意事项：关注 A 股 ETF 的交易流动性、折溢价率、跟踪误差及规模变化，不构成确定性高收益保证。",
    ].join("\n"),
    example: "例如 A 股大盘震荡而现金流 ETF 持续走强，说明防御资金更看重现金回报质量；此时可把它当作风向标观察，但不等同于任何单只 ETF 的买入信号。",
  }),
  term("halo_etf", "HALO ETF / HALO 组合", {
    category: "ashare-etf",
    family: "sector",
    level: "intermediate",
    importance: "core",
    summary: "HALO组合用于观察重资产、低淘汰行业的资金轮动，不等同于直接买入信号。",
    definition: "HALO指 Heavy Assets, Low Obsolescence，关注电信、能源、电力、基建、军工、有色等资产壁垒较强的板块。",
    page_refs: ["ashare-etf"],
    tags: ["sector", "halo"],
    description: [
      "HALO = Heavy Assets, Low Obsolescence（重资产、低淘汰）。",
      "观察标的主要涵盖：电信运营商、军工/防务、基础设施建设、有色金属、能源与电力、部分关键制造业。",
      "这些资产天然具备高壁垒、长周期、政策敏感的特征。",
      "HALO 作为观测组合而非买入信号：用于判断资金在重资产板块与轻资产/科技板块之间的轮动节奏。",
      "风险因素包括：政策转向、融资成本上升、大宗商品价格剧烈波动、长周期资本开支周期拐点。",
    ].join("\n"),
    example: "例如成长风格走弱而 HALO 板块（电力、基建、军工）同步走强，说明资金转向高壁垒、低淘汰的防御方向；它描述板块轮动，不构成对任何单一板块的买入建议。",
  }),
  term("ashare_etf_quote_source", "A股 ETF 行情源", {
    aliases: ["ETF quote source", "A股ETF行情", "A-share ETF quotes"],
    category: "ashare-etf",
    family: "data-source",
    level: "basic",
    summary: "A股 ETF 行情源说明 ETF 页价格、成交额、涨跌幅和折溢价观察来自哪里。",
    definition: "它用于标记 ETF 数据的来源、时间戳和可用性，避免把延迟、缺失或缓存数据误当作实时跨市场信号。",
    risk_note: "A股交易时间、涨跌停和基金申赎机制与 BTC 永续合约完全不同，跨市场解释必须降权。",
    page_refs: ["ashare-etf", "monitoring-overview", "knowledge-base"],
    tags: ["quote", "source", "etf"],
    example: "例如某 ETF 折溢价显示异常时，先查行情源时间戳是否已停更；若数据陈旧，应忽略该折溢价，等待有效行情更新后再作判断。",
  }),
  term("etf_vs_perp_spot", "ETF vs 永续合约/现货", {
    aliases: ["ETF vs Perp", "ETF vs Spot", "ETF和永续合约区别"],
    category: "ashare-etf",
    family: "instrument",
    level: "intermediate",
    page_refs: ["ashare-etf", "knowledge-base"],
    tags: ["perp", "spot"],
    summary: "ETF 是证券市场基金份额，永续合约是衍生品，现货是直接持有资产，三者的价格机制和风险来源不同。",
    definition: "A股ETF受交易所交易时间、申赎机制、成分股表现和流动性影响；永续合约受资金费率、保证金、强平和盘口深度影响；现货则不含合约强平机制。",
    risk_note: "把 ETF 的低波动误读为低风险、把永续合约的高流动性误读为低风险，都会导致仓位判断失真。",
    example: "例如同一标的的 A 股 ETF 因涨跌停限制无法跟上涨幅，而永续合约不受此限——两者价差扩大不一定是套利机会，可能只是交易机制不同。",
  }),
  term("dividend_cashflow", "股息现金流", {
    aliases: ["Dividend Cash Flow", "分红现金流", "红利现金流"],
    category: "ashare-etf",
    family: "income",
    level: "intermediate",
    page_refs: ["ashare-etf"],
    tags: ["dividend", "cash-flow"],
    summary: "股息现金流关注企业把经营结果转化为可分配现金的能力，是红利和防御型资产的重要观察口径。",
    definition: "相比只看利润，现金流更强调钱是否真的回到企业账上并具备分配空间。对 ETF 来说，它通常通过成分股筛选、分红率和现金回报质量间接体现。",
    useful_when: [
      "评估高股息资产的可持续性时，用股息现金流确认分红是否有经营现金流支撑，而不只看当期股息率。",
      "对比红利 ETF 与现金流 ETF 时，用股息现金流区分「分红但现金流紧张」与「现金流能覆盖分红」的标的。",
      "复盘防御型持仓时，用股息现金流判断其现金回报质量是否随会计期间变化。",
    ],
  }),
  term("heavy_assets_low_obsolescence", "重资产低迭代淘汰", {
    aliases: ["重资产", "低迭代淘汰", "Low Obsolescence"],
    category: "ashare-etf",
    family: "sector-logic",
    level: "intermediate",
    page_refs: ["ashare-etf"],
    tags: ["sector", "cycle"],
    summary: "指资产、牌照、资源、网络或基础设施壁垒较强，业务不容易被快速技术迭代完全替代的行业线索。",
    definition: "电力、能源、基建、电信网络和部分资源品行业往往有重资产和长期投入特征。它们的风险更常来自价格周期、政策和负债成本，而不是产品快速过时。",
    risk_note: "重资产不等于永远安全。利率上行、需求下行、政策调整和产能周期都可能压低估值。",
    example: "例如利率上行周期中，重资产板块因负债成本上升可能承压，即使现金流稳定——此时应关注政策与利率变量，而非认为资产壁垒能免疫所有风险。",
  }),
];

const derivativesItems = [
  term("call-wall", "Call Wall", {
    aliases: ["Call 持仓墙", "上方 Call 持仓集中区"],
    category: "btc-derivatives",
    family: "options-positioning",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["put-wall", "max-pain", "open-interest"],
    tags: ["options", "open-interest", "grid-risk"],
    summary: "Call Wall 是当前到期链上 Call 持仓较集中的行权价区域。",
    definition: "它是当前到期链上 Call 持仓较集中的行权价区域。做市商卖出 Call 后 Delta 为负，价格上行时需在现货/期货市场买入标的降敞口，使该区域在临近到期时形成向上磁吸。",
    how_to_use: "把 Call Wall 当作到期日的'价格天花板'，但需要结合距离和历史迁移判断强度：① 距离现价 2% 以内属于强磁吸区；② Call Wall 单日上移 200 美元以上说明上移仓位在主动建仓；③ 多次测试同一行权价仍不破位说明卖方防御坚固。",
    example: "2024 年 1 月 BTC 现货 42500，季度期权 Call Wall 在 50000（距离 17.6%），周度期权 Call Wall 在 44000（距离 3.5%）。短期内 BTC 多次冲击 44000 未果，因为做市商在该价位持续买入标的对冲（short call 的 Delta 对冲）。这种\"测试不破\"是 Call Wall 起作用的典型表现，但若现货突然放量突破 44000 + 持仓量快速下降，说明卖方在平仓对冲（Call Wall 失效）。",
  }),
  term("put-wall", "Put Wall", {
    aliases: ["Put 持仓墙", "下方 Put 持仓集中区"],
    category: "btc-derivatives",
    family: "options-positioning",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["call-wall", "max-pain", "open-interest"],
    tags: ["options", "open-interest", "downside-risk"],
    summary: "Put Wall 是当前到期链上 Put 持仓较集中的行权价区域。",
    definition: "它是当前到期链上 Put 持仓较集中的行权价区域。做市商卖出 Put 后 Delta 为正，价格下行时需在现货/期货市场买入标的降敞口，使该区域在临近到期时形成天然买盘（支撑/抄底磁吸）。",
    how_to_use: "把 Put Wall 当作到期日的'价格地板'，但需要结合距离、迁移速度和成交量判断强度：① 距离现价 2% 以内属于强磁吸区；② Put Wall 单日下移 200 美元以上说明保护需求在快速建仓；③ 多次测试同一行权价均不破位说明买盘防御坚固。",
    example: "2024 年 3 月 BTC 现货 68000，周度 Put Wall 在 65000（距离 4.4%）。当天 BTC 闪崩至 65500 附近后迅速反弹回 67000，因为做市商在 65000 持续买入现货对冲。这是 Put Wall 起作用的典型表现——但若现货以高成交量跌破 65000 + Put 持仓量快速下降，说明买盘防御已失效。",
  }),
  term("max-pain", "Max Pain", {
    aliases: ["最大痛点", "理论最小赔付价"],
    category: "btc-derivatives",
    family: "options-positioning",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["call-wall", "put-wall", "open-interest"],
    tags: ["options", "open-interest", "settlement"],
    summary: "Max Pain 是按当前期权持仓估算的理论最小总赔付行权价。",
    definition: "它是按当前期权持仓估算的理论最小总赔付行权价。计算方式是遍历每个可能的行权价，估算所有期权到期作废/行权后的总赔付金额，找出使做市商总赔付最小的那一行权价。",
    why_it_matters: "做市商在期权到期时希望所有期权作废（保留全部权利金），而 Max Pain 是使做市商总赔付最小的行权价——也就是'最理想结算价'。这造成一种结构性磁吸：临近到期时，市场有自然倾向把价格吸附到 Max Pain 附近。",
    useful_when: [
      "到期日 1-3 天前：现货 > Max Pain 时倾向于做空或卖出跨式（而非追多）；现货 < Max Pain 时倾向于做多。",
      "作为到期日价格目标参考，但仓位要轻：磁吸效应是结构性倾向不是确定性预测。",
      "对比 Max Pain 和现货：差距越大、距离到期日越近，磁吸力越强；差 < 0.5% 时价格可能已'到位'，无明确方向。",
      "与 Call Wall + Put Wall 结合判断多空：Max Pain 偏离 Call Wall/Put Wall 中点 → 仓位结构偏置（说明有单边押注）。",
      "BTC 衍生品页 'Key Levels' 区域，临近到期日时 Max Pain 与 Call Wall、Put Wall 一起显示作为到期日价格区间。",
    ],
    risk_note: "Max Pain 不是价格预测模型。它的磁吸效应只在临近到期（1-3 天）显著，远离到期日几乎无影响。永远结合持仓变化（如果 Max Pain 出现大幅单日迁移，说明仓位结构在主动调整，磁吸点也变了）、现货成交量和隐含波动率一起判断——高 IV + 远离到期日时 Max Pain 失效。",
  }),
  term("constant-maturity", "Constant Maturity", {
    aliases: ["恒定期限", "固定剩余期限", "60D 期限桶"],
    category: "btc-derivatives",
    family: "options-history",
    level: "advanced",
    page_refs: ["btc-derivatives"],
    related_terms: ["dte", "rollover", "iv-term-structure"],
    tags: ["options", "maturity", "rollover"],
    summary: "Constant Maturity 使用接近目标剩余天数的期权链追踪历史。",
    definition: "系统从有效未来到期日中选择最接近目标剩余天数的期权链。例如 60D 期限桶总是使用距今 ~60 天的最近到期日（不是固定某月某日到期）。",
    how_to_use: "用于观察 IV 期限结构的变化（例如 30D vs 60D vs 90D IV 哪个在涨/跌），判断市场对未来波动的预期：① 远月 IV > 近月 IV → 远期不确定性高（contango）；② 近月 IV > 远月 IV → 近期事件驱动（backwardation）。",
    example: "BTC 衍生品页 '期权风险图' 图表显示：30D IV = 52%、60D IV = 58%、90D IV = 64%。这是典型的 contango 形状——远月 IV 更高，说明市场预期未来 3 个月内有事件（减半、ETF、监管）。如果突然 30D IV 飙到 65% 而远月不变，说明短期事件驱动（immediate catalyst），这时卖出近月跨式、买入远月跨式是经典波动率套利。",
  }),
  term("open-interest", "Open Interest / 未平仓合约量", {
    aliases: ["OI", "持仓量", "未平仓量"],
    category: "btc-derivatives",
    family: "options-history",
    level: "basic",
    page_refs: ["btc-derivatives"],
    related_terms: ["open_interest", "call-wall", "put-wall", "max-pain", "open-interest-change"],
    tags: ["options", "open-interest", "positioning"],
    summary: "Open Interest 是某一行权价上当前未平仓的期权合约总数。",
    definition: "Open Interest（OI）是某一行权价上当前仍未平仓的期权合约总数。买入一张合约 + 卖出一张合约 = OI 增加 1；任何一方平仓 = OI 减少 1；双方换月 = OI 不变。",
    how_to_use: "把 OI 看作'资金在哪个价位下注'的快照：① 单一价位 OI 突然放大 = 有大单建仓；② 总 OI 持续放大 = 资金流入；③ 总 OI 持续萎缩 = 资金撤退或换月。",
    example: "BTC 季度到期，BTC 现货 65000。OI 数据：行权价 70000 的 Call OI = 15000 张，行权价 60000 的 Put OI = 12000 张。这两个行权价分别是 Call Wall 和 Put Wall 的核心。当 BTC 现货突破 70000 时，OI 突然从 15000 跌到 8000 + 现货成交量放大 = 卖方在主动平仓对冲（Call Wall 失效），趋势可能延续。",
  }),
  term("implied-volatility", "IV / 隐含波动率", {
    aliases: ["隐含波动率", "IV", "implied vol"],
    category: "btc-derivatives",
    family: "options-history",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["historical-volatility", "iv-term-structure", "vega"],
    tags: ["options", "volatility", "iv"],
    summary: "IV 是期权市场对未来波动的预期，由期权价格反推。",
    definition: "Implied Volatility（IV）是期权市场对未来某段时间波动率的预期，通过 Black-Scholes 等期权定价模型从期权市场价格反推得到。IV 越高 = 期权越贵 = 市场预期未来波动越大。",
    how_to_use: "把 IV 看作'波动率价格'：① 当前 IV vs 历史 IV 百分位 > 80% = IV 贵（卖期权）；< 20% = IV 便宜（买期权）；② IV 突然从 50% 飙升到 80% = 大事件已发生或预期即将发生；③ IV 与 HV（历史波动率）差值 = 风险溢价（IV Risk Premium），用于判断市场是否过度恐慌或过度乐观。",
    example: "BTC 现货 65000，30D ATM Call IV = 65%。过去 1 年 BTC 30D ATM IV 范围 40-90%，当前百分位 70%。这是'偏贵'水平。如果看空短期波动，卖出 30D ATM 跨式（同时卖 Call + Put），收取权利金。但要警惕：若 IV 百分位 > 90% 才是真正贵的反转信号，70-80% 区间更可能是趋势延续。",
  }),
  term("dte", "DTE / 距离到期天数", {
    aliases: ["Days to Expiry", "剩余天数", "到期天数"],
    category: "btc-derivatives",
    family: "options-history",
    level: "basic",
    page_refs: ["btc-derivatives"],
    related_terms: ["constant-maturity", "theta", "iv-term-structure"],
    tags: ["options", "maturity", "dte"],
    summary: "DTE 是期权距到期日的剩余天数，决定 theta 损耗速度和 IV 期限结构。",
    definition: "Days to Expiry（DTE）是期权距到期日的剩余天数。日内交易看 0DTE / 1DTE，短线 7-30DTE，长线 60-180DTE。",
    how_to_use: "把 DTE 看作'时间预算'：① 短线交易（1-7D）= 高 gamma 高 theta，仓位要小、止盈要快；② 中线交易（30-60D）= 平衡 gamma/theta，适合趋势跟随；③ 长线交易（90D+）= 低 gamma 中 theta，适合事件押注。",
    example: "BTC 现货 65000，预计 14 天后有 FOMC 决议。你想做多波动率（押注 FOMC 大涨大跌）。选择 14DTE ATM 跨式，权利金 3%。决议后无论 BTC 涨 10% 或跌 10%，跨式都赚钱。但如果选 7DTE，权利金只有 1.5%（但若决议在第 8 天，期权已归零，跨式亏完）—— DTE 与事件日期错配是常见亏损源。",
  }),
  term("gamma", "Gamma / 凸性", {
    aliases: ["凸性", "gamma exposure", "GEX"],
    category: "btc-derivatives",
    family: "options-greeks",
    level: "advanced",
    page_refs: ["btc-derivatives"],
    related_terms: ["delta", "theta", "vega"],
    tags: ["options", "greeks", "gamma"],
    summary: "Gamma 是 Delta 对底层价格变化的敏感度，决定对冲难度。",
    definition: "Gamma 是期权 Delta 对底层标的价格变化的二阶导数。Gamma 越大，Delta 变化越剧烈，做市商的对冲频率越高，从而放大现货波动（gamma squeeze）。",
    how_to_use: "把 Gamma Exposure (GEX) 看作'做市商的对冲压力'：① 正 GEX 主导 = 市场稳定，做市商压制波动；② 负 GEX 主导 = 市场不稳定，做市商放大波动；③ GEX 翻转（从正变负）= 波动率结构性升高信号。",
    example: "2024 年 1 月 ETF 决议前，BTC 现货 45000，市场 GEX 在 46000-48000 区间为强正 GEX（做市商高买低卖 = 稳定），但在 45000 附近 GEX 极负（做市商高抛低吸 = 放大）。决议日 BTC 闪跌 44000 后迅速反弹 45000，因为 44000 触发负 GEX 区域的连锁止损和 gamma squeeze，最终收 45500。GEX 图谱是这种'过山车行情'的最佳解释工具。",
  }),
  term("theta", "Theta / 时间衰减", {
    aliases: ["时间衰减", "时间损耗", "theta decay"],
    category: "btc-derivatives",
    family: "options-greeks",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["dte", "gamma", "implied-volatility"],
    tags: ["options", "greeks", "theta"],
    summary: "Theta 是期权价值随时间流逝的损耗速度。",
    definition: "Theta 是期权价值对时间的一阶导数（通常是负数，因为期权价值随时间减少）。Theta 表示每过一天，期权价值损失多少。",
    how_to_use: "把 Theta 看作'每天的固定损耗'：① 卖出期权时偏好高 Theta（30-45 DTE ATM 跨式的 theta 损耗最快）；② 买入期权时偏好低 Theta（选 DTE 较长的远月期权，或事件驱动期权的 theta 损耗相对小）。",
    example: "你卖出 30DTE BTC ATM Call，权利金 3%，theta = 0.1%/天。30 天后若 BTC 现货不变，你赚 3% 权利金（theta 全收入）。但若第 15 天 BTC 现货 +5%，Call 价值上升到 4%（gamma 收益），你最终亏 1%。这就是 short call 的核心风险：theta 收得慢，gamma 亏得快。",
  }),
  term("vega", "Vega / 波动率敏感度", {
    aliases: ["波动率敏感度", "vega"],
    category: "btc-derivatives",
    family: "options-greeks",
    level: "advanced",
    page_refs: ["btc-derivatives"],
    related_terms: ["implied-volatility", "iv-term-structure", "theta"],
    tags: ["options", "greeks", "vega"],
    summary: "Vega 是期权价值对 IV 变化的敏感度。",
    definition: "Vega 是期权价值对隐含波动率（IV）的一阶导数。Vega 越大，IV 变化对期权价值的影响越大。",
    how_to_use: "把 Vega 看作'你对 IV 变化的押注'：① 看多 IV（预期 IV 上升）= Long vega；② 看空 IV（预期 IV 下降）= Short vega；③ Vega 中性组合（straddle + strangle 等量对冲）= 押注方向，不押注 IV。",
    example: "BTC 现货 65000，30DTE ATM 跨式权利金 6%，vega = 0.15%/1%IV。若 IV 从 65% 上升到 80%（+15%），跨式价值上升 15% × 0.15% × 2（call + put）= +4.5%，权利金从 6% 涨到 10.5%。这是 long volatility 策略的标准盈利路径。",
  }),
  term("delta", "Delta / 价格敏感度", {
    aliases: ["delta", "对冲比率"],
    category: "btc-derivatives",
    family: "options-greeks",
    level: "basic",
    page_refs: ["btc-derivatives"],
    related_terms: ["gamma", "delta-hedging"],
    tags: ["options", "greeks", "delta"],
    summary: "Delta 是期权价值对底层标的价格变化的敏感度。",
    definition: "Delta 是期权价值对底层标的价格的一阶导数。Call Delta 在 0 到 1 之间（深度虚值 → 0，深度实值 → 1）；Put Delta 在 -1 到 0 之间。ATM 期权 Delta 接近 ±0.5。",
    how_to_use: "把 Delta 看作'需要用多少现货对冲 1 张期权'：① Delta = 0.5 的 ATM Call 需要 0.5 BTC 对冲；② Delta neutral 组合 = 现货 + 期权 Delta 总和为 0，不受小波动影响；③ 高 Delta 期权（深度 ITM）= 接近线性现货。",
    example: "你 long 1 张 BTC 70000 Strike Call，DTE 30，IV 65%，BTC 现货 65000。Delta = 0.4。意思是 BTC 涨 1% 你的 Call 价值约涨 0.4%。这等价于你 long 0.4 BTC（按 delta 算）。若你想保持市场中性（不受 BTC 方向影响），需要 short 0.4 BTC 现货或 futures。",
  }),
  term("contango-backwardation", "Contango / Backwardation / 期限结构", {
    aliases: ["contango", "backwardation", "期限结构", "IV 期限结构"],
    category: "btc-derivatives",
    family: "options-history",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["constant-maturity", "implied-volatility", "dte"],
    tags: ["options", "volatility", "term-structure"],
    summary: "Contango 是远月 IV 高于近月；Backwardation 是近月 IV 高于远月。",
    definition: "Contango：远月 IV > 近月 IV（远期不确定性高，近月稳定）。Backwardation：近月 IV > 远月 IV（近期事件驱动，远期回归平静）。BTC 衍生品页 '期权风险图' 图表就是期限结构的视觉表达。",
    how_to_use: "把期限结构看作'波动率的时间分布'：① 长期 Contango（远月 IV 持续高于近月）= 卖出远月跨式，收取时间价值；② 短期 Backwardation（近月 IV 飙升）= 买入近月跨式，押注事件；③ 结构翻转（Contango → Backwardation）= 重大事件临近信号。",
    example: "BTC 衍生品页 IV 数据：30D IV = 70%、60D IV = 65%、90D IV = 60%。这是 backwardation 形状——近月 IV 远高于远月。市场预期近 30 天有事件（如 ETF 决议），但 90 天后事件过去 IV 回归。最佳策略：卖出 60D 跨式（IV 65% 偏贵 + theta 损耗适中）或买入 30D ATM 跨式（押注事件波动）。",
  }),
  term("open-interest-change", "OI Change / 持仓量变化", {
    aliases: ["OI 变化", "持仓变化", "open interest change"],
    category: "btc-derivatives",
    family: "options-history",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["open-interest", "call-wall", "put-wall"],
    tags: ["options", "open-interest", "change"],
    summary: "OI Change 是单日 OI 变化，反映新资金流入或平仓。",
    definition: "OI Change 是单日 OI 变化量。OI 增加 = 双方都开仓（新资金流入）；OI 减少 = 双方都平仓（资金流出）；OI 不变 + 成交量放大 = 换月或对冲平仓。",
    how_to_use: "把 OI Change 看作'资金流量'：① OI 大增 + 价格突破 = 趋势延续；② OI 减少 + 价格突破 = 假突破（警惕回调）；③ OI 大增 + 价格横盘 = 即将突破（多空僵持），适合跨式。",
    example: "BTC 现货突破 70000，OI 数据显示该行权价 Call OI 从 15000 张跌到 8000 张（24h 内 -47%）。这是典型'突破 + OI 减少'模式 = 卖方在主动平仓对冲，Call Wall 已失效，趋势可能延续。若 OI 不变甚至增加，说明卖方在加仓（他们认为 70000 是顶部），趋势可能反转。",
  }),
  term("iv-crush", "IV Crush / 隐含波动率暴跌", {
    aliases: ["IV crush", "波动率暴跌", "事件后 IV 回落"],
    category: "btc-derivatives",
    family: "options-history",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["implied-volatility", "vega", "theta"],
    tags: ["options", "volatility", "iv"],
    summary: "IV Crush 是事件后 IV 快速回落的现象。",
    definition: "IV Crush 是重大事件（FOMC、ETF 决议、监管公告）后 IV 快速回落的现象。事件前市场预期大波动，IV 飙升；事件落地后不确定性消失，IV 暴跌 10-30%。",
    how_to_use: "把 IV Crush 看作'事件后的免费午餐'（对卖方而言）：① 事件后立即卖出跨式/宽跨式 = 收取 theta + 享受 IV 暴跌；② 事件前 long 跨式时警惕：即使方向对，IV Crush 可能抹平收益。",
    example: "BTC ETF 决议前 24h，30D ATM IV = 90%（历史百分位 95%）。决议通过后 4h，IV 跌至 65%（跌幅 28%）。你若在决议前 long 跨式（押注大波动）= 方向可能对但仍亏（方向盈利 < IV 暴跌）。你若在决议后 1h 卖出跨式 = 赚 theta + 享受 IV 暴跌 25%。这就是'事件后卖跨式'的经典盈利。",
  }),
  term("skew_25d", "25D Skew / 25 Delta 偏度", {
    aliases: ["25 Delta Skew", "25D 偏度", "风险逆转差", "skew"],
    category: "btc-derivatives",
    family: "options-history",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["delta", "risk-reversal-25d", "iv-term-structure", "implied-volatility"],
    tags: ["options", "skew", "25D"],
    summary: "25-delta put 与 call IV 之差，正值表示 put 较贵（市场偏空），负值表示 call 较贵（市场偏多）。",
    definition: "25D Skew 是 25-delta put IV 减去 25-delta call IV 的差值（Risk Reversal 取反）。它衡量在两个方向上各移动 ~25% delta 所需的隐含波动率不对称性。",
    how_to_use: "把 25D Skew 看作'市场愿意为下跌付多少保险费'。正 skew 扩大 = 下行对冲需求增加；负 skew 扩大 = 上行赌博需求增加。BTC skew 与现货价格背离时，是衍生品端领先信号。",
    example: "BTC 现货 65000。25D put IV = 70%，25D call IV = 50%。skew_25d = +20%（+0.20）。这意味着市场愿意为 25-delta 的下行保护付 20 个 IV 点的溢价，远高于历史中位 +5%。通常对应 ETF 流出预期、监管风险或大型清算前的对冲。",
  }),
  term("risk_reversal_25d", "25D Risk Reversal", {
    aliases: ["25D RR", "Risk Reversal", "方向性期权价差"],
    category: "btc-derivatives",
    family: "options-history",
    level: "advanced",
    page_refs: ["btc-derivatives"],
    related_terms: ["skew_25d", "delta", "iv-term-structure"],
    tags: ["options", "risk-reversal", "25D"],
    summary: "25-delta call IV 减去 25-delta put IV，等于 25D Skew 的相反数。",
    definition: "Risk Reversal = call_iv_25d - put_iv_25d = -skew_25d。它表达的是'市场为上涨付多少保险费'，与 25D Skew 方向相反。",
    how_to_use: "Risk Reversal 为 0 = call/put 平衡；转正 = 市场为上涨付溢价；转负 = 市场为下跌付溢价。把它和 25D Skew 一起看，两者互为相反数但表达角度不同。",
    example: "25D call IV = 50%，25D put IV = 70%。Risk Reversal = 50% - 70% = -20%。这与 25D Skew = +20% 是同一信息但表达不同：RR 说'市场愿为上涨付 -20 的溢价（即不愿付）'，skew 说'市场为下跌付 +20 的溢价'。",
  }),
  term("delta_band", "Delta 带（exact_25d / near_25d / outside_band）", {
    aliases: ["Delta Band", "25D 命中精度"],
    category: "btc-derivatives",
    family: "options-history",
    level: "advanced",
    page_refs: ["btc-derivatives"],
    related_terms: ["skew_25d", "delta"],
    tags: ["options", "delta", "skew"],
    summary: "标记当前 25D skew 计算的 delta 是否真的在 25D 附近。",
    definition: "delta_band 标记 skew_25d 内部 delta 插值的精度：exact_25d = 真实 lower/upper 插值两端夹住 0.25；near_25d = 单点最接近且 |delta| 落在 [0.10, 0.40] 容差内；outside_band = 链上离 25D 最近的 strike 也不在容差内。",
    how_to_use: "在 cache 字段 `skew_25d_delta_band` 中查每个点的 band。exact_25d 主导时，曲线可以直接跨期对比；near_25d 较多时，曲线只是'近似 25D'的代理；outside_band 出现时，应该降权该点或独立成另一条曲线。",
    example: "cache 中 19 个点：12 个 exact_25d、5 个 near_25d、2 个 outside_band。outside_band 来自 60D+ 远月的 OTM 链（strike 离 25D 太远），near_25d 来自 weeklies（DTE 短，25D 落在 strike 间隙）。评估：曲线以 exact_25d 为主，可比性较好。",
  }),
  term("cross_expiry_fallback", "跨到期日回退 / Cross Expiry Fallback", {
    aliases: ["跨到期日回退", "Cross Expiry", "借链回退"],
    category: "btc-derivatives",
    family: "options-history",
    level: "advanced",
    page_refs: ["btc-derivatives"],
    related_terms: ["skew_25d", "delta-source", "constant-maturity"],
    tags: ["options", "fallback", "skew"],
    summary: "当主链（effective_expiry）算不出 25D call/put 时，借相邻 standard expiry 的 quote 凑成对。",
    definition: "skew_25d 计算时，主链（effective_expiry）上的 quotes 可能因为 OTM 链稀疏或 strike 离 25D 太远而无法形成 25D call 或 25D put。此时只把缺失的那一侧从相邻 standard expiry 链上借一组 quotes 来凑成对，保留主链已有的那一侧。",
    how_to_use: "看 cache 字段 `delta_source`：`provider` = 25D 数据来自主链；`model_estimate` = 25D 来自 model 估算（仍是主链）；`cross_expiry` = 至少一侧来自相邻 expiry；`unavailable` = 算不出。`cross_expiry` 仍可用，但要做敏感性分析：换一个相邻 expiry 看结果差多少。",
    example: "主链 2026-08-28：DTE = 1 天，OTM 链上没有 delta=0.25 的 strike（链已收缩）。相邻 2026-09-25：DTE = 29 天，OTM 链完整。计算时：call 25D 缺失 → 借 09-25 的 call 25D；put 25D 缺失 → 借 09-25 的 put 25D。delta_source = 'cross_expiry'。",
  }),
  term("series_break", "期权序列断点 / Series Break", {
    aliases: ["Series Break", "序列断开", "series_break_reason"],
    category: "btc-derivatives",
    family: "options-history",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["expiry_rollover", "method_change", "roll_expiry"],
    tags: ["options", "sequence", "break"],
    summary: "到期日或计算口径切换时人为 NULL 化序列点，标注'序列不可比'。",
    definition: "service._break_legacy_rolls 在相邻 cache 点的 source_expiry 变化（expiry_rollover）或 selection_method 变化（method_change）时，把当前点的 call/put/debit 三个保护成本键置 NULL，标注 series_break_reason。这样下游绘图时序列会断成两段，annotation 显示'到期日切换：MM-DD → MM-DD'或'方法切换：X → Y'。",
    how_to_use: "看 cache 字段 `series_break_reason`：如果存在（truthy），这点的 cost 值是 NULL，必须看 annotation 解释。在 BTC 衍生品页 '保护成本历史' 图表上，断点显示为竖线 + 中文标签。",
    example: "cache 连续 3 天：08-28/4H/otm_estimate/cost=0.0255；08-28/4H/otm_estimate/cost=0.0307；09-25/4H/otm_estimate/cost=NULL/sb=expiry_rollover。序列在第 3 点断开，annotation：'到期日切换：08-28 → 09-25'。",
  }),
  term("roll_expiry", "期权到期换月 / Roll Expiry", {
    aliases: ["Roll Expiry", "换月", "Rollover"],
    category: "btc-derivatives",
    family: "options-history",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["constant-maturity", "series_break", "expiry_rollover"],
    tags: ["options", "roll", "expiry"],
    summary: "当前 selected_expiry 接近到期时，把主链换到下一个 standard expiry。",
    definition: "constant-maturity 模式下，service 会跟踪 target_dte（如 60D）选择最接近的 standard expiry。当当前选中的 expiry DTE < 7 天（即将到期）时，下一次 force refresh 切到下一个 standard expiry（按月换月）。这个切换是 series_break 中 expiry_rollover 触发的根本原因。",
    how_to_use: "看 cache 字段 `source_expiry` 和 `source_dte`。DTE 接近 0 时预期换月；换月后 series_break_reason = 'expiry_rollover'。结合 constant-maturity 模式看，每隔约 30 天会换一次月。",
    example: "主链 2026-08-28：DTE = 3 天，nearest standard expiry 仍是 08-28；下一日 DTE = 2 天，maturity_selection 切到 2026-09-25（DTE = 30 天），series_break_reason = 'expiry_rollover'，annotation: '到期日切换：08-28 → 09-25'。",
  }),
  term("iv_term_structure", "IV 期限结构 / IV Term Structure", {
    aliases: ["IV Term Structure", "IV 期限结构", "Term Structure"],
    category: "btc-derivatives",
    family: "options-history",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["implied-volatility", "contango-backwardation", "skew_25d", "constant-maturity"],
    tags: ["options", "iv", "term-structure"],
    summary: "不同到期日 IV 的曲线；Contango 远月贵，Backwardation 近月贵。",
    definition: "Term Structure 是把 7D / 14D / 30D / 60D / 90D 等不同 DTE 的 ATM IV 串成的曲线。Contango = 远月 IV > 近月 IV（市场预期长期波动上升）；Backwardation = 近月 IV > 远月 IV（市场预期近期有事件，IV 短期飙升）。",
    how_to_use: "看 BTC 衍生品页'IV 期限结构'图。如果曲线在 30D 处凸起 = 近月有事件；如果曲线单调上升 = 平静；如果曲线倒挂（Backwardation）= 短期恐慌。",
    example: "BTC 7D ATM IV = 60%，14D = 55%，30D = 50%，60D = 48%，90D = 47%。曲线是 Contango + 短期凸起。意味着市场预期短期（7D-14D）有事件，长期（30D+）回归正常。事件如果是 FOMC，决议后 1-2 周曲线大概率平滑，IV 普遍跌 5-10 个点。",
  }),
  // -----------------------------------------------------------------------
  // Round 2-derivatives: 12 hard gaps + 7 soft gaps from the page-vs-catalog
  // audit. Each term below is rendered somewhere on the BTC derivatives
  // page (chart legend, KPI card, Maturity Ladder column, status badge,
  // hedge form, etc.) but had no discoverable knowledge entry.
  // -----------------------------------------------------------------------
  term("oi-concentration", "OI 集中度 / Wall Concentration", {
    aliases: ["集中度", "OI 集中度", "wall concentration", "持仓集中度"],
    category: "btc-derivatives",
    family: "options-positioning",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["call-wall", "put-wall", "open-interest"],
    tags: ["options", "positioning", "concentration"],
    summary: "某行权价附近 OI 占总 OI 的百分比，是判定 Wall 强度的核心量化指标。",
    definition: "OI 集中度 = 某个行权价 ± Δ 范围内的 OI 之和 / 当链总 OI。BTC 衍生品页 Maturity Ladder 在 Call Wall / Put Wall 行下方显示 'XX% 集中度' 即此值。",
    how_to_use: "看集中度 + 距现价距离两个数字一起判断 Wall 强度。① 集中度 > 50% 且距现价 < 2% = 强磁吸，做市商对冲会主动把价格'拉'回 Wall；② 集中度 < 30% 或距现价 > 5% = 弱 Wall，不构成入场触发。",
    example: "BTC 季度链：行权价 70000 的 Call OI = 15000 张，总 OI = 25000 张。Call Wall 集中度 = 15000 / 25000 = 60%。同时距现价 65000 = +7.7%，不构成强磁吸（距离太远）。当现货涨到 68500，剩余距离 = 2.1%，进入磁吸区。",
  }),
  term("protection-cost", "保护成本 / Protection Cost", {
    aliases: ["保护成本", "Call 保护成本", "Put 保护成本", "protection cost", "hedge cost"],
    category: "btc-derivatives",
    family: "options-pricing",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["implied-volatility", "debit-spread-cost", "put", "call", "theta"],
    tags: ["options", "hedge", "cost"],
    summary: "持有期权保护组合（call / put / debit spread）需要付出的权利金占 spot 的百分比。",
    definition: "保护成本是把三种常用对冲方式折算成 '占现价百分比' 的统一口径：① call 保护成本 = 25-delta call 权利金 / spot；② put 保护成本 = 25-delta put 权利金 / spot；③ 借记价差成本 = (call 25D 权利金 - call 10D 权利金) / spot。BTC 衍生品页 'options_risk_premium_history' 图同时画这三条线。",
    how_to_use: "看 protection-cost 三个口径一起判断对冲成本：① call 保护成本 > put 保护成本 = 市场对上涨付更多保险（追涨对冲贵）；② 反之亦然；③ 借记价差成本 < 单边保护成本 = 用有限风险结构对冲更划算。",
    example: "BTC 现货 65000。25D call 权利金 = 1625 USD，25D put 权利金 = 1950 USD，25D call 权利金 - 10D call 权利金 = 800 USD。Call 保护成本 = 1625/65000 = 2.5%，Put 保护成本 = 1950/65000 = 3.0%，借记价差成本 = 800/65000 = 1.23%。三者一起画在 options_risk_premium_history。",
  }),
  term("debit-spread-cost", "借记价差成本 / Debit Spread Cost", {
    aliases: ["借记价差", "debit spread", "有限风险价差", "vertical spread cost"],
    category: "btc-derivatives",
    family: "options-pricing",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["protection-cost", "implied-volatility", "call", "put"],
    tags: ["options", "spread", "cost"],
    summary: "同一方向 buy 高 delta + sell 低 delta 的价差组合成本，是有限风险对冲的成本口径。",
    definition: "Debit spread = 买入高 delta 期权（如 25D call）+ 卖出低 delta 期权（如 10D call）形成的价差。Debit Spread Cost = (高 delta 权利金 - 低 delta 权利金) / spot。BTC 衍生品页 'options_risk_premium_history' 图中以 '借记价差成本' 图例渲染。hedge_engine 允许 'use_spread=true' 时采用此结构。",
    how_to_use: "把 debit spread cost 与单边 call/put 保护成本对比：① spread cost < 单边 call 保护成本 30% 以上 = 用 spread 划算；② spread 保护有上限，需要算 max loss = spread cost × spot × 名义；③ 用在 IV 偏高的环境（spread 卖腿 IV 通常也高，回笼多）。",
    example: "BTC 现货 65000，25D call 权利金 1625，10D call 权利金 650。Debit spread = buy 25D call + sell 10D call，net cost = 1625 - 650 = 975 USD。Debit spread cost = 975/65000 = 1.5%。保护范围 = 65000（25D strike）到 10D strike（假设 60000）。最大亏损 = 1.5% × 65000 × 名义。",
  }),
  term("funding-zscore", "Funding Z-Score", {
    aliases: ["Funding Z", "资金费率 Z 分数", "funding zscore"],
    category: "btc-derivatives",
    family: "derivatives",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["funding-rate", "basis-rate", "open-interest"],
    tags: ["derivatives", "funding", "zscore"],
    summary: "资金费率的 Z 分数标准化，衡量当前资金费率相对历史分布的偏离。",
    definition: "Funding Z = (当前 funding rate - 滚动 N 天均值) / 滚动 N 天标准差。BTC 衍生品页 'leverage_pressure_timeline' 图以 'Funding Z' 图例渲染（Z = 0 是均值水平）。",
    how_to_use: "看 Funding Z 与 OI 变化、basis 同向：① Funding Z > +2 + OI 上升 = 多头极度拥挤，警惕反转；② Funding Z < -2 + OI 上升 = 空头极度拥挤，潜在轧空。",
    example: "BTC funding rate 滚动 30 天均值 = 0.005%，标准差 = 0.003%。当前 funding rate = 0.011%。Funding Z = (0.011 - 0.005) / 0.003 = +2.0。判定为'极端拥挤做多'，要警惕反转。",
  }),
  term("put-call-oi-ratio", "Put/Call OI 比", {
    aliases: ["Put Call OI", "PC OI", "put/call oi ratio", "持仓比"],
    category: "btc-derivatives",
    family: "derivatives",
    level: "basic",
    page_refs: ["btc-derivatives"],
    related_terms: ["put-call-volume-ratio", "open-interest", "put", "call"],
    tags: ["derivatives", "ratio", "oi"],
    summary: "Put OI / Call OI 的比值，> 1 表示 Put 持仓占优，< 1 表示 Call 持仓占优。",
    definition: "Put/Call OI 比 = put 链总 OI / call 链总 OI。BTC 衍生品页 'options_risk_premium_history' 图以 'Put/Call OI' 图例渲染，y 轴基线 y=1 标注 'Put/Call = 1'。",
    how_to_use: "看 put/call OI 比的 1) 绝对值（> 1 偏空 / < 1 偏多）2) 趋势（持续上升 = 空头加仓 / 持续下降 = 多头加仓）3) 与价格背离（价格涨但 PC OI 上升 = 多头不坚决）。",
    example: "BTC 链：put OI = 12000 张，call OI = 15000 张。Put/Call OI = 12000/15000 = 0.8。当前市场偏多（call 持仓更重）。",
  }),
  term("put-call-volume-ratio", "Put/Call Volume 比", {
    aliases: ["Put Call Volume", "PC Volume", "put/call volume ratio", "成交比"],
    category: "btc-derivatives",
    family: "derivatives",
    level: "basic",
    page_refs: ["btc-derivatives"],
    related_terms: ["put-call-oi-ratio", "put", "call", "cvd"],
    tags: ["derivatives", "ratio", "volume"],
    summary: "Put 成交量 / Call 成交量的比值，反映短期交易情绪倾斜。",
    definition: "Put/Call Volume 比 = 24h put 成交量 / 24h call 成交量。BTC 衍生品页 'options_risk_premium_history' 图以 'Put/Call Volume' 图例渲染。",
    how_to_use: "看 Put/Call Volume 比的 1) 绝对值（> 1 当日偏空 / < 1 偏多）2) 与 OI 比的方向（同向 = 持仓跟随情绪 / 背离 = 情绪与持仓脱钩）3) 24h 滚动 vs 7d 滚动（短期情绪 vs 中期）。",
    example: "BTC 24h put 成交量 8000 张，call 成交量 12000 张。Put/Call Volume = 8000/12000 = 0.67。当日偏多（call 交易更活跃）。但 OI 比例 0.8（总持仓不极端），说明当日偏多是新资金行为，不是平空。",
  }),
  term("atm-iv", "ATM IV / 平值隐含波动率", {
    aliases: ["ATM IV", "平值 IV", "at the money IV", "atm implied vol"],
    category: "btc-derivatives",
    family: "options-history",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["implied-volatility", "iv-term-structure", "skew_25d", "volatility-smile"],
    tags: ["options", "iv", "atm"],
    summary: "平值期权（delta=0.5）的隐含波动率，IV 期限结构的主轴。",
    definition: "ATM IV = 行权价最接近 spot 的期权（call 和 put 的 mid 价反推的 IV 取平均）的隐含波动率。BTC 衍生品页 'term_structure' 图和 'Maturity Ladder' 表格的 'ATM IV' 列都展示此值。",
    how_to_use: "看 ATM IV 的 1) 绝对值（BTC 历史上 30D ATM IV 区间 30%-90%）2) 历史百分位（< 30% = 偏低 / > 80% = 偏高）3) 期限斜率（term_slope 短期 - 长期 = ?）。",
    example: "BTC 现货 65000，7D ATM call 权利金 1625，7D ATM put 权利金 1950。mid call IV = 45%，mid put IV = 50%。ATM IV = (45 + 50) / 2 = 47.5%。记为 7D ATM IV。",
  }),
  term("annualized-basis", "年化 Basis / Annualized Basis", {
    aliases: ["年化基差", "annualized basis", "annualised basis"],
    category: "btc-derivatives",
    family: "derivatives",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["basis-rate", "contango-backwardation", "funding-rate"],
    tags: ["derivatives", "basis", "annualized"],
    summary: "把现货/合约基差换算成年化收益率的口径，便于跨期限比较。",
    definition: "年化 Basis = (basis_pct / DTE) × 365。BTC 衍生品页 'term_structure' 图以 '年化 Basis' 图例渲染，对应每个到期日。",
    how_to_use: "看 term_structure chart 的年化 Basis：① 所有期限年化 basis 接近 = 期限结构平坦；② 远月年化 > 近月年化 = Contango（市场预期长期正 basis）；③ 反之 Backwardation。",
    example: "BTC 季度合约 basis = 3%，DTE = 90 天。年化 Basis = 3% × 365 / 90 = 12.17%。与 8h funding 0.01% × 365 × 3（每天 3 个 funding 周期）= 10.95% 接近，说明期限结构平坦。",
  }),
  term("wall-strength", "Wall 强度 / Magnet Price", {
    aliases: ["Wall 强度", "磁吸强度", "wall strength", "magnet price", "magnet effect"],
    category: "btc-derivatives",
    family: "options-positioning",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["call-wall", "put-wall", "max-pain", "oi-concentration"],
    tags: ["options", "positioning", "magnet"],
    summary: "Call Wall / Put Wall 对现货的'磁吸力'，由 集中度 × 距现价 × OI 方向 三者综合判断。",
    definition: "Wall 强度 = 集中度（占总 OI 百分比） × 距现价（% 距离的反比） × OI 24h 变化方向。BTC 衍生品页 'key_level_strip' 卡片同时显示 movement（上移/下移/持平）+ distance_pct（距现价 XX%）+ shift_pct（昨日→当前变化），综合判断 Wall 强度。",
    how_to_use: "Wall 强度判断流程：① 看集中度（> 50% = 真 Wall / < 30% = 噪声）② 看距现价（< 2% = 强磁吸 / > 5% = 弱磁吸）③ 看 OI 24h 变化（上升 = Wall 强化 / 下降 = Wall 失效）。三者同向 = 强 Wall；冲突 = 噪声。",
    example: "BTC 现货 68500。Call Wall 70000，集中度 60%，距现价 2.2%，OI 24h +5% → 强磁吸 Wall，做市商对冲在 70000 上方有大量 call 卖出压力。Put Wall 60000，集中度 35%，距现价 12.5%，OI 24h -3% → 弱 Wall，磁吸力弱。",
  }),
  term("standard-expiry", "Standard Expiry / 标准到期日", {
    aliases: ["标准到期日", "月末星期五", "季度到期", "四巫日", "standard expiration"],
    category: "btc-derivatives",
    family: "options-history",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["constant-maturity", "roll_expiry", "dte", "roll_expiry"],
    tags: ["options", "expiry", "standard"],
    summary: "BTC 期权链里'月末最后一个星期五'为标准到期日，季度月份（3/6/9/12）为季度到期日。",
    definition: "Standard Expiry = 当月最后一个星期五的到期日（每月一次）。3/6/9/12 月份为季度到期日，OI 显著高于普通月度。Maturity Ladder 用 'cycle' 字段（QUARTERLY / monthly）标注，expiry_context.labels 渲染 '月度交割 / 季度交割 / 四巫日窗口 / ETF调仓窗口' 等语境。",
    how_to_use: "看 Maturity Ladder 的 cycle 列：① QUARTERLY 行 = 季末交割，OI 最大、流动性最好；② monthly 行 = 月末交割，次活跃；③ 非 standard 行（如果有）= 流动性差，跳过。",
    example: "2026-08-28 是 standard expiry（当月最后一个周五）。2026-09-25 也是 standard expiry（季度月份 9 月的最后周五）。Maturity Ladder 9-25 行 cycle = 'QUARTERLY'，OI 通常是 8-28 行的 2-3x。",
  }),
  term("maturity-band", "Maturity Band / 期限桶", {
    aliases: ["期限桶", "maturity band", "近月", "中期", "远月", "near term", "medium term", "far term"],
    category: "btc-derivatives",
    family: "options-history",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["standard-expiry", "dte", "constant-maturity", "roll_expiry"],
    tags: ["options", "maturity", "band"],
    summary: "按 DTE 把 standard expiry 分成近月（≤ 30D）/ 中期（30-90D）/ 远月（> 90D）三档。",
    definition: "Maturity Band = DTE 区间分桶：near_term (≤ 30D) / medium_term (30-90D) / far_term (> 90D)。BTC 衍生品页 'Maturity Ladder' 表中按 band 分组显示；工具栏 '期限桶 30D / 60D / 90D' 是 constant-maturity 模式选目标 DTE 的控件。",
    how_to_use: "① 看 Maturity Ladder 的 band 列分组，每组的集中度 / IV 独立判断。② constant-maturity 模式选 30D / 60D / 90D = 强制选 band。③ 跨期价差策略（sell far / buy near）必须先选 band。",
    example: "Maturity Ladder 把 2026-08-28（DTE=3）放到 near_term 行；2026-09-25（DTE=30）放到 medium_term；2026-12-26（DTE=122）放到 far_term。三行各自有独立的 Wall 集中度。",
  }),
  term("protection-cost-regime", "保护成本 Regime / Cost Percentile", {
    aliases: ["保护成本偏高", "保护成本偏低", "cost regime", "cost percentile", "IV 百分位"],
    category: "btc-derivatives",
    family: "options-pricing",
    level: "advanced",
    page_refs: ["btc-derivatives"],
    related_terms: ["protection-cost", "implied-volatility", "iv-percentile"],
    tags: ["options", "regime", "cost"],
    summary: "当前保护成本按历史百分位 + 1d/7d 变化率切成 '偏高 / 偏低 / 常态' 三档的判定规则。",
    definition: "Protection Cost Regime 判定 = ① 当前保护成本在历史百分位 > 80% = '偏高'；< 20% = '偏低'；中间 = '常态'。② 1d 变化 > 30% 或 7d 变化 > 50% 强制升级到 '偏高' 或 '偏低'。BTC 衍生品页 'protection_cost_regime.label' 渲染这个状态。",
    how_to_use: "看 protection_cost_regime.label + history_percentile + change_1d/7d 一起判断：① '偏高' + percentile > 80% = 事件预期强，所有对冲都贵；② '偏低' + percentile < 20% = 事件预期弱，对冲便宜；③ '常态' = 没有明确信号。",
    example: "BTC 25D put 保护成本历史百分位 92%（'偏高'），change_7d +30%（快速上升）→ regime 升级为'偏高'。用户读 1) cost 数字 2) percentile 3) regime label 三个一起决定加仓或减仓。",
  }),
  term("iv-state", "IV 状态 / Volatility State", {
    aliases: ["IV state", "波动率状态", "隐含波动率偏高", "隐含波动率偏低", "volatility state"],
    category: "btc-derivatives",
    family: "options-history",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["implied-volatility", "iv-percentile", "atm-iv", "iv-term-structure"],
    tags: ["options", "iv", "state"],
    summary: "当前 ATM IV 按历史百分位切成的状态（偏高 / 偏低 / 常态 / 数据不足）。",
    definition: "IV State = ① ATM IV 历史百分位 > 80% = 'iv_high'（偏高）② < 20% = 'iv_low'（偏低）③ 中间 = 'iv_neutral'（常态）④ 数据不足 = 'data_insufficient'。BTC 衍生品页 'iv_state.label' 渲染这个状态。",
    how_to_use: "看 iv_state.label + 当前 ATM IV 数字 + 历史百分位：① 'iv_high' + percentile > 80% = 事件预期强，IV Crush 风险高；② 'iv_low' + percentile < 20% = 事件预期低，意外可能放大波动；③ 'iv_neutral' = 没有明确信号。",
    example: "BTC 30D ATM IV = 60%，历史百分位 = 75%。iv_state = 'iv_neutral'（不在 80% 阈值上）。但 1d 变化 +20% → 用户可视为'接近偏高'。",
  }),
  term("liquidity-status", "流动性状态 / Liquidity Status", {
    aliases: ["流动性可用", "流动性降级", "liquidity status", "liquidity state"],
    category: "btc-derivatives",
    family: "derivatives",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["depth_slippage_spread", "oi-concentration", "atm-iv"],
    tags: ["derivatives", "liquidity"],
    summary: "Maturity Ladder 中每行的'该行数据是否可信'标记：usable / degraded。",
    definition: "Liquidity Status = 该 expiry 上 OI 集中度 + spread + depth 综合判断：usable（该行数据可信，可参与决策）/ degraded（流动性差，cost / IV 数字仅供参考）。BTC 衍生品页 'Maturity Ladder' 每行下方有 '流动性可用 / 流动性降级' 标签。",
    how_to_use: "看 Maturity Ladder 每行的 '流动性' 标签：① 'usable' = 该行数字可作决策依据；② 'degraded' = 该行数字仅供参考，做大额决策时跳过。",
    example: "Maturity Ladder 12-26 行（DTE 122）: OI 集中度 15% + spread 1.2% + depth 5 张 → liquidity_status = 'degraded'。同表 09-25 行（DTE 30）: OI 集中度 60% + spread 0.2% + depth 50 张 → 'usable'。",
  }),
  term("hedge-plan-field", "保护方案字段 / Hedge Plan Field", {
    aliases: ["保护方案字段", "hedge plan field", "hedge plan", "建议动作"],
    category: "btc-derivatives",
    family: "options-pricing",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["protection-cost", "debit-spread-cost", "portfolio-type", "liquidity-status"],
    tags: ["options", "hedge", "plan"],
    summary: "renderHedgePlan() 输出的'建议动作 / 保护区 / 预计成本 / 预算 / 范围内 / 超预算'等字段。",
    definition: "Hedge Plan 字段 = hedge_engine 给出的对冲方案结构化输出：① label (建议动作) = '买入保护 / 卖出保护 / 暂缓'；② protection_zone (保护区) = [下沿, 上沿] 价格区间；③ estimated_premium_usd (预计成本) = 美元；④ budget_ok (预算判定) = 范围内 / 超预算 / 未判断；⑤ warnings (警告列表)。",
    how_to_use: "看 hedge plan 4 个字段一起判断：① label = '买入保护' + 保护区覆盖目标 + estimated_premium ≤ budget + budget_ok = 范围内 = 可执行。② budget_ok = '超预算' = 缩减保护区或换 debit spread。③ label = '暂缓' = 跳过本次对冲。",
    example: "hedge plan 输出: { label: '买入保护', protection_zone: [62000, 68000], estimated_premium_usd: 4800, budget_ok: '范围内', warnings: [] }。用户读 4 字段 = 完整对冲决策依据。",
  }),
  term("strike-surface", "行权价表面 / Strike Surface", {
    aliases: ["Strike Surface", "行权价表面", "OI 与 IV 表面", "strike 切面"],
    category: "btc-derivatives",
    family: "options-positioning",
    level: "advanced",
    page_refs: ["btc-derivatives"],
    related_terms: ["volatility-smile", "call-wall", "put-wall", "open-interest"],
    tags: ["options", "surface", "strike"],
    summary: "把当前链的 OI（柱状）和 IV（线）按行权价排开的二维图，呈现 call/put wall 与 smile 形状。",
    definition: "Strike Surface = 行权价 × OI（call/put 柱状） + 行权价 × IV（call/put 线）的组合图。Maturity Ladder 上方 'strike_surface' 图渲染此图，含 Call Wall / Put Wall / Max Pain / Spot 竖线 annotation。",
    how_to_use: "看 strike_surface 图的 4 个维度：① Call OI 柱（上方红/绿）找 Call Wall ② Put OI 柱（下方）找 Put Wall ③ Call/Put IV 曲线对照看 smile 形状 ④ Spot 竖线位置判断距 Wall 距离。",
    example: "BTC 现货 65000，strike_surface 看到：Call OI 在 70000 / 75000 最高，Put OI 在 60000 / 55000 最高，Call IV 在 65000-70000 区间从 50% 升到 70%（smile 右翼），Put IV 在 60000-55000 从 70% 升到 95%（smile 左翼）。综合判断 70000 / 60000 是真 Wall，IV 形状支持。",
  }),
  term("volatility-smile", "波动率微笑 / Volatility Smile", {
    aliases: ["vol smile", "波动率微笑", "IV smile", "smile", "smile shape"],
    category: "btc-derivatives",
    family: "options-history",
    level: "advanced",
    page_refs: ["btc-derivatives"],
    related_terms: ["skew_25d", "atm-iv", "implied-volatility", "strike-surface"],
    tags: ["options", "smile", "iv"],
    summary: "同一到期日 IV 随行权价变化形成的 U 形曲线（最低点在 ATM，两翼上扬）。",
    definition: "Volatility Smile = 同一 DTE 上不同 strike 的 IV 曲线：ATM 处 IV 最低（= ATM IV），OTM 处 IV 上升（左翼 put IV 上升 = 下行保护需求；右翼 call IV 上升 = 上行赌博需求）。BTC 衍生品页 'strike_surface' 图本质上是 smile + OI 的合成。",
    how_to_use: "看 strike_surface 的 call / put IV 曲线：① 两翼对称 = smile（'M' 形）② 左翼比右翼高 = 偏空预期（put 贵）③ 右翼比左翼高 = 偏多预期（call 贵）④ IV 曲线 = 平 = 标的市场预期波动对称。",
    example: "BTC 30D IV smile 形状：ATM (65000) = 50%, 25D call (70000) = 55%, 10D call (80000) = 75%, 25D put (60000) = 65%, 10D put (55000) = 90%。smile 是 M 形，左翼（put 贵）高于右翼（call 贵），市场偏空。",
  }),
  term("iv-percentile", "IV 百分位 / IV Percentile", {
    aliases: ["IV 百分位", "IV Percentile", "IV Rank", "隐含波动率百分位", "iv historical percentile"],
    category: "btc-derivatives",
    family: "options-history",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["implied-volatility", "atm-iv", "iv-state", "protection-cost-regime"],
    tags: ["options", "iv", "percentile"],
    summary: "当前 IV 在历史滚动分布中的百分位（0-100），把绝对 IV 数字变成'贵不贵'的判断。",
    definition: "IV Percentile = 过去 N 天（典型 90 天）滚动分布中，当前 IV 低于多少百分比的历史样本。BTC 衍生品页 'protection_cost_regime.history_percentile' 与 'iv_state' 都用此值。",
    how_to_use: "看 ATM IV + IV Percentile 一起：① IV = 60% + percentile = 50% = 常态；② IV = 80% + percentile = 90% = 偏高；③ IV = 40% + percentile = 15% = 偏低。保护成本 regime（'偏高 / 偏低 / 常态'）就是基于 IV Percentile 切的。",
    example: "BTC 30D ATM IV 历史 90 天分布：最小 30%、25 分位 40%、50 分位 50%、75 分位 65%、最大 90%。当前 30D ATM IV = 80%，percentile = (80 - 30) / (90 - 30) = 83%。事件预期强。",
  }),
  term("portfolio-type", "组合类型 / Portfolio Type", {
    aliases: ["组合类型", "portfolio type", "short_grid", "long_grid", "spot_only", "neutral_grid"],
    category: "btc-derivatives",
    family: "options-pricing",
    level: "intermediate",
    page_refs: ["btc-derivatives"],
    related_terms: ["hedge-plan-field", "protection-cost", "liquidity-status"],
    tags: ["options", "portfolio", "type"],
    summary: "renderHedgePlanner() 表单的'组合类型'下拉：short_grid / long_grid / spot_only / neutral_grid。",
    definition: "Portfolio Type = 用户在 Hedge Planner 表单选择的组合类型：① short_grid（做空网格）② long_grid（做多网格）③ spot_only（纯现货）④ neutral_grid（中性网格）。不同类型决定 hedge plan 的保护区与保护方向。",
    how_to_use: "看 Portfolio Type 决定 hedge plan 解读：① short_grid → 保护区应覆盖 spot 下行风险 ② long_grid → 保护区应覆盖 spot 上行风险 ③ spot_only → hedge 是独立保险 ④ neutral_grid → 减少双向极端波动。",
    example: "用户选 short_grid，spot = 65000，protection_zone = [62000, 68000]，estimated_premium = $5000。解读：保护 spot 在 62000-68000 区间不下行，premium = 现货价值 × 0.5%。",
  }),
];

const pageGuidesItems = [
  term("monitoring-overview", "监控总览页", {
    type: "guide",
    category: "page-guide",
    family: "monitoring",
    level: "basic",
    summary: "监控总览页把宏观、技术、结构、告警和数据源状态压缩成一个交易前检查面板。",
    purpose: "在开仓、加仓或复盘前，快速确认 BTC 当前环境是否允许进入下一步策略判断。",
    when_to_use: [
      "每天首次打开系统时，确认宏观总分、技术观测和告警状态是否已经可读。",
      "BTC 出现突破或急跌时，先看技术观测和终端摘要是否支持追随。",
      "准备执行 AI 策略建议前，检查数据源状态和缓存新鲜度。",
    ],
    page_walkthrough: [
      "先看顶部状态和来源标签，确认 Gate.io、FRED、市场事件、A股ETF 是否有明显异常。",
      "再读左侧宏观环境和终端摘要，判断当前是风险偏好、收缩还是等待状态。",
      "宏观层卡片上的「评分 X/Y」表示该层实际计入总分的指标数；其余为展示型指标（数据已获取但绝对量纲暂无评分阈值，仅展示不计分），不代表数据缺失。",
      "最后看右侧技术观测，确认 EMA、RSI、MACD、ATR、VWAP 等短线证据是否与宏观方向一致。",
    ],
    data_lineage: [
      "monitoring snapshot -> macro overview cache -> analysis bundle -> alerts bundle -> terminal summary",
    ],
    caveats: [
      "总览页是交易前筛选器，不替代技术指标页、结构页或风险页的完整复核。",
      "stale 或 seed 来源可以展示背景，但不应当单独触发交易。",
    ],
    related_pages: ["ai-strategy", "market-analysis", "market-structure"],
    page_refs: ["monitoring-overview", "knowledge-base"],
    tags: ["guide", "monitoring", "dashboard"],
  }),
  term("ai-strategy", "AI 策略页", {
    type: "guide",
    category: "page-guide",
    family: "strategy",
    level: "intermediate",
    summary: "AI 策略页把环境、技术、结构和风险证据合成为候选交易计划。",
    purpose: "在已有市场假设后，检查系统给出的方向、入场、止损、止盈和置信度是否可执行。",
    when_to_use: [
      "监控总览显示数据就绪后，用 AI 策略页生成或复核 BTC 交易计划。",
      "趋势和结构信号互相冲突时，查看策略页如何降低仓位或进入观察。",
      "计划交易前，确认 risk/reward、触发状态和失效条件是否清楚。",
    ],
    page_walkthrough: [
      "先看策略状态、置信度和推荐动作，确认是 trade、observe 还是 wait。",
      "再检查入场触发、止损、止盈和仓位建议是否与自己的账户风险匹配。",
      "最后回到监控总览和结构页，验证关键证据没有过期或互相矛盾。",
    ],
    data_lineage: [
      "analysis bundle + monitoring decision brief + structure bundle + alerts bundle -> strategy bundle",
    ],
    caveats: [
      "策略建议是证据聚合，不是自动下单指令。",
      "当数据质量低、结构未确认或波动率异常时，应优先降低仓位或等待。",
    ],
    related_pages: ["monitoring-overview", "market-analysis", "market-structure", "ai-strategy"],
    page_refs: ["ai-strategy", "knowledge-base"],
    tags: ["guide", "strategy", "risk"],
  }),
  term("btc-derivatives", "BTC 衍生品页", {
    type: "guide",
    category: "page-guide",
    family: "derivatives",
    level: "advanced",
    summary: "BTC 衍生品页用于观察期权墙、最大痛点、隐含波动率、期限结构和杠杆压力。",
    purpose: "在现货和永续信号之外，判断到期日附近的磁吸、对冲压力和波动率风险。",
    when_to_use: [
      "临近周度或月度期权到期时，检查 Call Wall、Put Wall 和 Max Pain。",
      "BTC 快速接近关键行权价时，判断突破是否可能被做市商对冲压制。",
      "重大事件前后，观察 IV 是否过高、是否存在 IV Crush 或期限结构异常。",
    ],
    page_walkthrough: [
      "先看关键期权价位与现货距离，判断这些墙是否足够近。",
      "再看 OI Change、IV、Term Structure 和 Constant Maturity，判断风险是在价格端还是波动率端。",
      "最后把衍生品信号回填到策略页，只作为仓位和时机修正，不单独替代趋势确认。",
    ],
    data_lineage: [
      "derivatives source cache -> options positioning transforms -> btc derivatives dashboard widgets",
    ],
    caveats: [
      "期权墙和最大痛点会随仓位迁移快速失效。",
      "衍生品信号更适合调整时机和风险，不适合脱离价格结构单独交易。",
    ],
    related_pages: ["monitoring-overview", "ai-strategy", "market-analysis", "market-events"],
    page_refs: ["btc-derivatives", "knowledge-base"],
    tags: ["guide", "options", "volatility"],
  }),
];

function hasUsefulWhen(value) {
  return Array.isArray(value) && value.filter(Boolean).length >= 3;
}

function primaryName(item) {
  return String(item.term || item.id || "该指标").split("/")[0].trim();
}

function defaultUsefulWhen(item) {
  const name = primaryName(item);
  const family = String(item.family || "").toLowerCase();
  const category = String(item.category || "").toLowerCase();
  const pages = new Set(item.page_refs || []);
  if (category === "ashare-etf" || pages.has("ashare-etf")) {
    return [
      `用 ${name} 判断 A 股 ETF 观察对象是否只是跟随大盘，还是有独立的现金流、行业或工具属性。`,
      `市场风格或板块轮动变化时，用 ${name} 观察资金是在追逐防御性、资源约束还是行业逻辑。`,
      `做组合风险复盘时，用 ${name} 区分 ETF、现货和永续合约的流动性、交易时间和尾部风险。`,
    ];
  }
  if (family.includes("macro") || family.includes("liquidity") || pages.has("macro-calendar")) {
    return [
      `FOMC、CPI、NFP 或流动性数据公布前，用 ${name} 判断是否需要降低 BTC 杠杆和隔夜仓位。`,
      `BTC 技术突破但宏观条件转弱时，用 ${name} 检查突破是否缺少风险偏好支持。`,
      `宏观总分变化较大时，用 ${name} 解释分数来自利率、美元、就业、通胀还是流动性。`,
    ];
  }
  if (family.includes("cache") || family.includes("quality") || family.includes("security")) {
    return [
      `监控总览、策略页或宏观页显示 stale/missing/error 时，用 ${name} 判断数据是否还能参与交易评分。`,
      `刷新后指标仍为空时，用 ${name} 区分是上游 API、缓存窗口、代理还是样本不足的问题。`,
      `执行交易前，用 ${name} 确认页面没有把旧缓存、占位值或低置信来源当成实时信号。`,
    ];
  }
  if (family.includes("onchain")) {
    return [
      `BTC 周期估值和链上活动与价格趋势背离时，用 ${name} 判断是否只是背景风险而非入场触发。`,
      `链上数据源不可用或延迟时，用 ${name} 决定是否降权链上证据，改看价格、结构和资金费率。`,
      `中长期仓位复盘时，用 ${name} 观察筹码盈亏、交易所流向或活跃度是否支持趋势延续。`,
    ];
  }
  if (pages.has("market-structure") || family.includes("structure") || family.includes("level")) {
    return [
      `BTC 接近前高、前低、成交密集区或流动性池时，用 ${name} 判断突破、假突破和回踩质量。`,
      `趋势指标给出方向但入场点不清楚时，用 ${name} 找到更具体的触发价、止损位和失效条件。`,
      `价格快速扫过关键位后，用 ${name} 区分真实结构改变和短暂流动性清扫。`,
    ];
  }
  if (pages.has("ai-strategy") || family.includes("risk") || family.includes("execution")) {
    return [
      `策略页给出候选交易后，用 ${name} 检查告警、仓位、止损和盈亏比是否满足执行门槛。`,
      `BTC 波动突然放大时，用 ${name} 判断是否需要缩小仓位、推迟入场或改为观察。`,
      `已有仓位接近关键价位时，用 ${name} 复核止盈、止损、追踪和失效条件是否仍然有效。`,
    ];
  }
  if (family.includes("volume")) {
    return [
      `BTC 突破关键位时，用 ${name} 判断是否有真实成交参与，而不是低量假突破。`,
      `价格横盘但成交或筹码分布变化时，用 ${name} 观察吸筹、派发或换手是否正在发生。`,
      `策略信号互相冲突时，用 ${name} 辅助判断哪一侧更有资金确认。`,
    ];
  }
  if (family.includes("volatility")) {
    return [
      `BTC 波动率压缩或突破后，用 ${name} 判断适合等待方向确认、降低杠杆还是扩大止损距离。`,
      `ATR、布林带宽度或隐含波动率异常变化时，用 ${name} 调整仓位和止损，而不是只看方向。`,
      `事件前后价格剧烈波动时，用 ${name} 区分趋势机会和单纯噪音放大。`,
    ];
  }
  if (family.includes("momentum")) {
    return [
      `BTC 已经接近阻力或支撑时，用 ${name} 判断动量是否仍支持追随。`,
      `价格创新高但动量没有同步增强时，用 ${name} 识别背离和追高风险。`,
      `震荡行情中，用 ${name} 辅助判断超买、超卖和等待确认的时机。`,
    ];
  }
  if (family.includes("trend") || family.includes("price") || family.includes("timeframe")) {
    return [
      `BTC 多周期方向需要统一时，用 ${name} 判断日线、4h 和 1h 是否同向。`,
      `趋势回踩或均线纠缠时，用 ${name} 区分顺势加仓机会和趋势衰减。`,
      `策略页给出交易方向后，用 ${name} 复核入场周期是否和大周期趋势一致。`,
    ];
  }
  return [
    `BTC 交易前，用 ${name} 补充解释当前页面信号的来源、含义和适用边界。`,
    `当监控总览、技术指标和策略页结论不一致时，用 ${name} 找到冲突来自数据、结构还是风险。`,
    `复盘亏损或错过交易时，用 ${name} 检查当时是否忽略了关键上下文。`,
  ];
}

function defaultExample(item) {
  const name = primaryName(item);
  const family = String(item.family || "").toLowerCase();
  const category = String(item.category || "").toLowerCase();
  const pages = new Set(item.page_refs || []);
  if (category === "ashare-etf" || pages.has("ashare-etf")) {
    return `例如 A 股大盘震荡而 ${name} 走强，说明资金正在偏好更具现金流、行业或防御属性的方向；它描述 A 股内部的资金结构，不构成任何单只 ETF 的买卖信号。`;
  }
  if (family.includes("macro") || family.includes("liquidity") || pages.has("macro-calendar")) {
    return `例如 BTC 4h 突破前高，但 ${name} 显示美元或利率压力正在上升。策略上可以保留多头假设，但降低仓位，等待收盘确认和波动率回落后再执行。`;
  }
  if (family.includes("cache") || family.includes("quality") || family.includes("security")) {
    return `例如监控总览显示技术观测为空但宏观缓存可读，先用 ${name} 判断这是数据质量问题还是行情信号缺失；在状态恢复前，只把旧快照当背景，不让它触发新仓。`;
  }
  if (family.includes("onchain")) {
    return `例如 BTC 已经连续上涨两周，但 ${name} 没有同步改善，说明链上证据不足。可以继续跟随价格趋势，但不把链上项计入高置信加仓理由。`;
  }
  if (pages.has("market-structure") || family.includes("structure") || family.includes("level")) {
    return `例如 BTC 扫过 4h 前低后快速收回，${name} 帮助判断这是流动性清扫还是结构跌破。若随后重新站回成交密集区，空头追击需要降权。`;
  }
  if (pages.has("ai-strategy") || family.includes("risk") || family.includes("execution")) {
    return `例如 AI 策略给出多头候选，但 ${name} 显示止损距离过大或告警未确认。此时应等待更近的回踩触发，或把仓位降到计划风险以内。`;
  }
  if (family.includes("volume")) {
    return `例如 BTC 突破 70000 时，${name} 同步放大并高于近 20 根均值，说明突破更可能有资金参与；如果成交萎缩，则把突破当作待确认。`;
  }
  if (family.includes("volatility")) {
    return `例如 BTC 日线布林带收窄后突然放量突破，${name} 提醒波动率已经扩张。此时不宜用压缩期的小止损，需要按 ATR 或结构位重新计算仓位。`;
  }
  if (family.includes("momentum")) {
    return `例如 BTC 价格创新高但 ${name} 走弱，说明追多胜率下降。更稳妥的处理是等待回踩确认，或把止盈前移而不是继续加仓。`;
  }
  if (family.includes("trend") || family.includes("price") || family.includes("timeframe")) {
    return `例如 BTC 1d 仍在 EMA20 上方，而 4h 回踩到趋势支撑附近，${name} 可用来判断这是顺势回踩还是趋势转弱；只有收盘确认后才考虑加仓。`;
  }
  return `例如监控总览和策略页对 BTC 给出不同结论时，用 ${name} 回到定义和使用场景，确认这个词条应当影响方向、仓位、时机还是仅作为风险提示。`;
}

function enrichKnowledgeItems(items) {
  return items.map((item) => {
    if (item.type === "guide" || item.category === "btc-derivatives") return item;
    return {
      ...item,
      useful_when: hasUsefulWhen(item.useful_when) ? item.useful_when : defaultUsefulWhen(item),
      example: String(item.example || "").trim() ? item.example : defaultExample(item),
    };
  });
}

export const knowledgeSections = [
  {
    id: "page-guides",
    title: "页面使用指南",
    description: "各核心页面的使用入口和阅读顺序。监控总览、AI 策略、BTC 衍生品三个页面均提供 📘 浮动按钮，页内可同时查阅。",
    items: pageGuidesItems,
  },
  {
    id: "technical",
    title: "技术指标与图表",
    description: "趋势、动量、波动和成交量指标的计算口径与使用方式。",
    items: enrichKnowledgeItems(technicalItems),
  },
  {
    id: "structure",
    title: "形态结构",
    description: "摆动结构、关键位、成交量轮廓和市场状态。",
    items: enrichKnowledgeItems(structureItems),
  },
  {
    id: "alerts",
    title: "告警、筹码与风险执行",
    description: "把信号转换成交易前需要经过的证据、风险和仓位门控。",
    items: enrichKnowledgeItems(alertItems),
  },
  {
    id: "macro",
    title: "宏观与跨市场变量",
    description: "利率、美元、就业、通胀和流动性变量如何影响风险资产。",
    items: enrichKnowledgeItems(macroItems),
  },
  {
    id: "quality",
    title: "数据质量与链上可选项",
    description: "数据新鲜度、样本成熟度、源可用性和链上数据可用性。",
    items: enrichKnowledgeItems(dataQualityItems),
  },
  {
    id: "ashare-etf",
    title: "A股ETF",
    description: "现金流、HALO 行业篮子和 A 股 ETF 行情源的独立观察口径。",
    items: enrichKnowledgeItems(etfItems),
  },
  {
    id: "btc-derivatives",
    title: "BTC 衍生品",
    description: "期权持仓集中、恒定期限追踪与有限风险保护的判断口径。",
    items: derivativesItems,
  },
];

function normalizeTerm(value) {
  return String(value || "")
    .toLowerCase()
    .replace(/[\s\-_/().,:：，、（）]+/g, "")
    .trim();
}

const lookup = new Map();

function register(item, value) {
  const key = normalizeTerm(value);
  if (key && !lookup.has(key)) lookup.set(key, item);
}

for (const section of knowledgeSections) {
  for (const item of section.items) {
    register(item, item.id);
    register(item, item.term);
    for (const alias of item.aliases || []) register(item, alias);
    for (const tag of item.tags || []) register(item, tag);
  }
}

// Page guides are no longer rendered in the /knowledge-page section but
// are still surfaced as per-page floating FABs (see ui/pageGuideFab.js).
// Register them in the lookup so findKnowledgeTerm(termId) resolves.
for (const item of pageGuidesItems) {
  register(item, item.id);
  register(item, item.term);
  for (const alias of item.aliases || []) register(item, alias);
  for (const tag of item.tags || []) register(item, tag);
}

export function findKnowledgeTerm(termName) {
  const normalized = normalizeTerm(termName);
  if (!normalized) return null;
  if (lookup.has(normalized)) return lookup.get(normalized);
  for (const [key, item] of lookup.entries()) {
    if (key.includes(normalized) || normalized.includes(key)) return item;
  }
  return null;
}

export function searchKnowledge(query, filters = {}) {
  const normalized = normalizeTerm(query);
  return knowledgeSections.flatMap((section) =>
    section.items.filter((item) => {
      if (filters.page && filters.page !== "all" && !(item.page_refs || []).includes(filters.page)) {
        return false;
      }
      if (filters.section && filters.section !== "all" && section.id !== filters.section) {
        return false;
      }
      if (filters.family && filters.family !== "all" && item.family !== filters.family) {
        return false;
      }
      if (filters.level && filters.level !== "all" && item.level !== filters.level) {
        return false;
      }
      if (!normalized) return true;
      return [
        item.id,
        item.term,
        item.summary,
        item.definition,
        item.how_to_use,
        item.formula,
        ...(item.aliases || []),
        ...(item.tags || []),
        ...(item.related_terms || []),
      ]
        .map(normalizeTerm)
        .some((value) => value.includes(normalized));
    }),
  );
}
