export const knowledgeCatalogVersion = "2026.10.29";

export const knowledgePageFilters = [
  { key: "research-workbench", label: "研究工作台" },
  { key: "market-analysis", label: "技术指标" },
  { key: "market-structure", label: "形态结构" },
  { key: "ai-strategy", label: "机会扫描" },
  { key: "monitoring-overview", label: "监控总览" },
  { key: "macro-calendar", label: "宏观日历" },
  { key: "market-events", label: "市场事件" },
  { key: "knowledge-base", label: "知识百科" },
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
    redirect_to: options.redirect_to || null,
    type: options.type || "term",
    purpose: options.purpose || "",
    when_to_use: options.when_to_use || [],
    page_walkthrough: options.page_walkthrough || [],
    data_lineage: options.data_lineage || [],
    caveats: options.caveats || [],
    related_pages: options.related_pages || [],
  };
}

// Short catalog fields serve shared tooltips; reviewed bodies are loaded only by the knowledge page.
const pageGuidesItems = [
  term("monitoring-overview", "监控总览页", {
    "category": "page-guide",
    "family": "monitoring",
    "level": "basic",
    "summary": "先读宏观环境，再看市场表现，最后进入具体资产研究。",
    "page_refs": [
      "monitoring-overview",
      "knowledge-base"
    ],
    "type": "guide",
    "purpose": "判断当前增长、通胀与资金环境，为资产研究建立背景。",
    "when_to_use": [
      "开始当日观察，或重要数据公布后重新核对市场环境。"
    ],
    "page_walkthrough": [
      "先看利率、通胀、增长就业、流动性信用和跨资产表现，按需展开关键读数。",
      "需要核对近期排期时，从导航进入宏观日历。",
      "从BTC、ETH、HYPE或OKB入口进入资产研究，继续核对交易级别和条件。"
    ],
    "data_lineage": [
      "宏观和资产日线分别标明来源时间；资产入口采用最近已闭合UTC现货日线。"
    ],
    "caveats": [
      "宏观变化提供背景，不直接替代某个标的的入场与失效条件；未公布或缺少共识时保留缺口。"
    ],
    "related_pages": [
      "ai-strategy",
      "market-analysis",
      "market-structure"
    ]
  }),
  term("ai-strategy", "机会扫描页", {
    "category": "page-guide",
    "family": "strategy",
    "summary": "在跨品种与跨周期矩阵中找候选，再逐项检查触发、失效和剩余收益空间。",
    "page_refs": [
      "ai-strategy",
      "knowledge-base"
    ],
    "type": "guide",
    "purpose": "筛选值得进一步研究的交易条件，区分有方向线索与已经满足参与计划。",
    "when_to_use": [
      "比较不同标的机会，或在下单前核对具体计划。"
    ],
    "page_walkthrough": [
      "默认看机会矩阵，按需切换列表；先确定资产与交易周期。",
      "打开候选，检查市场、触发价和确认方式，再看止损、目标及成本。",
      "建议配置按本金或保证金占总资产比例读取，单机会建议上限20%；结合自身敞口决定是否参与。"
    ],
    "data_lineage": [
      "扫描结果与OKX研究各自注明来源、产品和周期，跨来源内容分别阅读。"
    ],
    "caveats": [
      "周线用日线执行、日线用4H执行、4H用1H执行。",
      "无机会是规则判断，缺少数据是观测缺口；系统自动维护，不要求手动生成或修复。",
      "建议配置不是止损亏损比例；系统不接入实时账户，也不代替交易所下单。"
    ],
    "related_pages": [
      "monitoring-overview",
      "market-analysis",
      "market-structure",
      "ai-strategy"
    ]
  }),
  term("btc-derivatives", "BTC 衍生品页", {
    "aliases": [
      "BTC衍生品页"
    ],
    "category": "page-guide",
    "family": "derivatives",
    "level": "advanced",
    "summary": "比较BTC永续、交割期货和期权的参与、杠杆成本及风险定价。",
    "page_refs": [
      "btc-derivatives",
      "knowledge-base"
    ],
    "type": "guide",
    "purpose": "用价仓、基差、费率和期权定价补充资产研究，识别推动力量与拥挤。",
    "when_to_use": [
      "判断涨跌是否伴扩仓或平仓，或观察事件前后的波动与保护需求。"
    ],
    "page_walkthrough": [
      "先看期货与永续的价格、同窗OI、费率和期限基差。",
      "再看实际到期日、ATM IV、25D两翼定价及保护成本，区分方向需求与整体波动。",
      "对照墙位、持仓分布与历史迁移；需要时展开数据详情，核对报价和实际覆盖时间。"
    ],
    "data_lineage": [
      "永续、交割和期权按各自平台、合约单位及采样时间读取，不把缺历史补成实时观测。"
    ],
    "caveats": [
      "公开OI不揭示期权买卖方或做市商净敞口，墙位不保证支撑阻力。",
      "期权成本是估价而非已成交保护；来源和历史不足时保留对应缺口。"
    ],
    "related_pages": [
      "monitoring-overview",
      "ai-strategy",
      "market-analysis",
      "market-events"
    ]
  }),
  term("research-workbench", "研究工作台页", {
    "summary": "以图表为主线，将大周期背景、小周期运动与触发、失效条件放在同一资产范围内核对。",
    "aliases": [
      "研究工作台"
    ],
    "related_terms": [
      "timeframe",
      "market_structure",
      "entry_trigger",
      "invalidation_level"
    ],
    "category": "page-guide",
    "family": "research",
    "level": "basic",
    "page_refs": [
      "research-workbench"
    ],
    "type": "guide",
    "purpose": "解释当前资产处在哪个趋势阶段，并比较下一步可观察的交易情景。",
    "when_to_use": [
      "从首页或扫描进入具体标的后，核对趋势、结构和参与条件。"
    ],
    "page_walkthrough": [
      "选定资产、SPOT或SWAP和周期，先看周线、日线背景与当前交易级别。",
      "在图上比较EMA、VEGAS、有效形态和参与度，区分趋势回调、整理与反转线索。",
      "读取已给出的触发与失效价位，再检查目标和退出是否完整；宏观全貌从监控总览查看。"
    ],
    "data_lineage": [
      "价格、成交、持仓和事件按实际来源及截止时刻标注；同一资产的不同产品也分开读取。"
    ],
    "caveats": [
      "日线偏多与4H偏空可同时成立，分别研究顺短线、左侧承接和结构转强后的右侧条件。",
      "未给目标或退出方案就明确缺口，不凭图形补公式；查看机会无需登记、留档或账户输入。"
    ]
  })
];

const researchItems = [
  term("volatility_compression", "波动率压缩检测", {
    "aliases": [
      "vol_squeeze",
      "bb_squeeze",
      "compression_ratio"
    ],
    "category": "volatility",
    "family": "compression",
    "summary": "波动率压缩是价格振幅相对自身历史收窄；它帮助寻找盘整后的扩张窗口。",
    "page_refs": [
      "research-workbench",
      "monitoring-overview",
      "ai-strategy"
    ],
    "related_terms": [
      "compression_participation",
      "compression_release",
      "bollinger_bandwidth"
    ]
  }),
  term("spot_swap", "SPOT / SWAP 市场范围", {
    "summary": "现货反映资产的直接买卖，永续合约反映带保证金、资金费与强平机制的杠杆交易。",
    "aliases": [
      "SPOT",
      "SWAP",
      "现货与永续"
    ],
    "related_terms": [
      "ohlcv",
      "funding_rate"
    ],
    "category": "research",
    "family": "research",
    "page_refs": [
      "research-workbench"
    ]
  }),
  term("closed_candle", "收盘确认与影线清扫", {
    "summary": "收盘确认用一个完整周期的最终价格区分持续越位与盘中的影线清扫。",
    "aliases": [
      "实体收线",
      "收盘破位",
      "插针"
    ],
    "related_terms": [
      "liquidity_sweep",
      "invalidation_level"
    ],
    "category": "research",
    "family": "research",
    "page_refs": [
      "research-workbench"
    ]
  }),
  term("compression_participation", "压缩与换手", {
    "summary": "窄幅中的大量成交意味着供需持续换手而价格推进有限，可用于观察吸收或派发。",
    "aliases": [
      "高换手窄幅",
      "筹码换手",
      "压缩程度"
    ],
    "related_terms": [
      "volatility_compression",
      "volume_surge_ratio"
    ],
    "category": "research",
    "family": "research",
    "page_refs": [
      "research-workbench"
    ]
  }),
  term("compression_release", "压缩释放与假突破", {
    "summary": "压缩释放是价格脱离原窄区间并扩大波动；假突破则很快重新回到区间内。",
    "aliases": [
      "波动释放",
      "压缩释放"
    ],
    "related_terms": [
      "volatility_compression",
      "retest"
    ],
    "category": "research",
    "family": "research",
    "page_refs": [
      "research-workbench"
    ]
  }),
  term("same_window_comparison", "同窗价仓与成交对照", {
    "summary": "同窗价仓对照用同一时间段的价格、持仓和主动成交，区分扩仓推进与平仓驱动。",
    "aliases": [
      "同窗对照",
      "价仓对照"
    ],
    "related_terms": [
      "open_interest",
      "cvd"
    ],
    "category": "research",
    "family": "research",
    "page_refs": [
      "research-workbench"
    ]
  }),
  term("supply_event_stages", "供给事件的阶段", {
    "summary": "代币供给从计划解锁到可售、实际卖出、被市场吸收，需要分别确认。",
    "aliases": [
      "解锁",
      "解质押",
      "供给事件"
    ],
    "related_terms": [
      "exchange_net_position_change",
      "same_window_comparison"
    ],
    "category": "research",
    "family": "research",
    "page_refs": [
      "research-workbench"
    ]
  }),
  term("snapshot_freshness", "快照与证据时间", {
    "summary": "证据时间决定一个市场判断用了哪个时点的信息，以及它能否用于当前交易。",
    "aliases": [
      "旧快照",
      "上次证据",
      "证据时钟",
      "LKG"
    ],
    "related_terms": [
      "same_window_comparison",
      "judgment_archive"
    ],
    "category": "research",
    "family": "research",
    "page_refs": [
      "research-workbench"
    ]
  }),
  term("onchain_scope", "链上证据与市场代理", {
    "summary": "链上数据观察币的移动和持有群体，交易所数据观察报价、成交及合约，两类证据互补。",
    "aliases": [
      "链上来源",
      "市场代理"
    ],
    "related_terms": [
      "mvrv",
      "chip_structure"
    ],
    "category": "research",
    "family": "research",
    "page_refs": [
      "research-workbench"
    ]
  }),
  term("fibonacci_retracement", "斐波那契回撤", {
    "summary": "斐波那契回撤将一段已发生的涨跌按比例划分，用来规划回调的观察区域。",
    "aliases": [
      "Fib",
      "Fibonacci",
      "Fib回撤",
      "0.382",
      "0.618"
    ],
    "related_terms": [
      "swing_high_low",
      "fibonacci_extension"
    ],
    "category": "research",
    "family": "research",
    "page_refs": [
      "research-workbench"
    ]
  }),
  term("fibonacci_extension", "斐波那契拓展", {
    "summary": "斐波那契拓展把一段价格运动的长度，从回调终点向趋势方向投影，提供潜在目标区。",
    "aliases": [
      "Fib拓展",
      "三点拓展"
    ],
    "related_terms": [
      "fibonacci_retracement",
      "take_profit"
    ],
    "category": "research",
    "family": "research",
    "page_refs": [
      "research-workbench"
    ]
  }),
  term("regression_channel", "回归通道与结构边界", {
    "summary": "回归通道概括一段趋势的斜率与偏离范围，用来观察推进速度和边界变化。",
    "aliases": [
      "回归通道",
      "线性通道"
    ],
    "related_terms": [
      "market_structure",
      "closed_candle"
    ],
    "category": "research",
    "family": "research",
    "page_refs": [
      "research-workbench"
    ]
  })
];

const technicalItems = [
  term("ohlcv", "K线 / Candle / OHLCV", {
    "aliases": [
      "open",
      "high",
      "low",
      "close",
      "volume"
    ],
    "family": "price",
    "level": "basic",
    "summary": "K线记录一个周期的开、高、低、收和成交量，展示价格推进与回撤的结果。",
    "page_refs": [
      "market-analysis",
      "market-structure",
      "ai-strategy"
    ],
    "related_terms": [
      "timeframe",
      "breakout"
    ]
  }),
  term("timeframe", "Timeframe / 周期", {
    "aliases": [
      "1h",
      "4h",
      "1d",
      "1w",
      "1W",
      "1M",
      "30d"
    ],
    "family": "timeframe",
    "level": "basic",
    "summary": "周期决定一根K线覆盖的时间；较大级别提供背景，较小级别呈现回调与执行细节。",
    "page_refs": [
      "market-analysis",
      "market-structure",
      "ai-strategy"
    ],
    "related_terms": [
      "ema",
      "atr",
      "risk_reward_ratio"
    ]
  }),
  term("sma", "SMA 简单移动平均线", {
    "aliases": [
      "SMA20",
      "MA"
    ],
    "family": "trend",
    "summary": "SMA是最近N根收盘价的等权平均，用来平滑价格并观察趋势斜率。",
    "page_refs": [
      "market-analysis"
    ],
    "related_terms": [
      "ema"
    ]
  }),
  term("ema", "EMA 指数移动平均线 / Exponential Moving Average", {
    "aliases": [
      "EMA",
      "EMA12",
      "EMA20",
      "EMA30",
      "EMA60",
      "EMA90",
      "EMA144",
      "EMA169",
      "EMA576",
      "EMA676"
    ],
    "family": "trend",
    "level": "basic",
    "importance": "core",
    "summary": "EMA给近期收盘更高权重，用均线方向、排列和价格位置观察趋势。",
    "page_refs": [
      "research-workbench",
      "market-analysis",
      "monitoring-overview",
      "ai-strategy"
    ],
    "related_terms": [
      "vegas_channel",
      "adx"
    ]
  }),
  term("vegas_channel", "Vegas 通道 / Vegas Channel", {
    "aliases": [
      "Vegas",
      "Vegas Channel"
    ],
    "family": "trend",
    "importance": "core",
    "summary": "本系统VEGAS用EMA144/169快轨、EMA576/676慢轨和EMA12判定线观察趋势层级。",
    "page_refs": [
      "research-workbench",
      "market-analysis"
    ],
    "related_terms": [
      "ema"
    ]
  }),
  term("vwap", "VWAP 成交量加权平均价 / Volume Weighted Average Price", {
    "aliases": [
      "VWAP50",
      "VWAP100",
      "vwap_50",
      "vwap_100",
      "vwap_spread_pct",
      "vwap_slope_10"
    ],
    "family": "volume",
    "importance": "core",
    "summary": "VWAP按成交量加权价格；本系统滚动VWAP50/100描述最近窗口的成交重心。",
    "page_refs": [
      "research-workbench",
      "market-analysis",
      "monitoring-overview",
      "ai-strategy"
    ],
    "related_terms": [
      "ema",
      "volume_profile",
      "spot_swap"
    ]
  }),
  term("rsi", "RSI 相对强弱指数 / Relative Strength Index", {
    "aliases": [
      "RSI14"
    ],
    "family": "momentum",
    "summary": "RSI用平滑上涨与下跌幅度的比例衡量动量，常见范围为0至100。",
    "page_refs": [
      "market-analysis",
      "ai-strategy"
    ],
    "related_terms": [
      "divergence",
      "macd"
    ]
  }),
  term("macd", "MACD", {
    "aliases": [
      "MACD Histogram",
      "MACD柱"
    ],
    "family": "momentum",
    "summary": "MACD用快慢EMA差值观察趋势动量，DIF、信号线和柱值分别提供位置与加减速信息。",
    "page_refs": [
      "market-analysis",
      "ai-strategy"
    ],
    "related_terms": [
      "ema",
      "rsi",
      "divergence"
    ]
  }),
  term("bollinger_bands", "BOLL 布林带 / Bollinger Bands", {
    "aliases": [
      "BOLL",
      "BBANDS"
    ],
    "family": "volatility",
    "summary": "布林带以均值和标准差描绘相对高低价与波动范围，常用20期、2倍标准差。",
    "page_refs": [
      "market-analysis"
    ],
    "related_terms": [
      "percent_b",
      "bollinger_bandwidth",
      "volatility_compression"
    ]
  }),
  term("percent_b", "Percent B / %B", {
    "aliases": [
      "%B"
    ],
    "family": "volatility",
    "summary": "%B将收盘相对布林上下轨的位置标准化，0在下轨、0.5在中间、1在上轨。",
    "page_refs": [
      "market-analysis"
    ],
    "related_terms": [
      "bollinger_bands",
      "bollinger_bandwidth"
    ]
  }),
  term("bollinger_bandwidth", "Bollinger Bandwidth / 布林带宽度", {
    "aliases": [
      "BB Width",
      "bbands_width"
    ],
    "family": "volatility",
    "summary": "布林带宽度衡量上下轨间距相对中轨的比例，用来观察波动压缩与扩张。",
    "page_refs": [
      "market-analysis",
      "ai-strategy"
    ],
    "related_terms": [
      "bollinger_bands",
      "volatility_compression",
      "compression_release"
    ]
  }),
  term("atr", "ATR 平均真实波幅", {
    "aliases": [
      "ATR14"
    ],
    "family": "volatility",
    "summary": "ATR平滑包含跳空的真实波幅，给出该周期正常波动的大致价格尺度。",
    "page_refs": [
      "market-analysis",
      "ai-strategy"
    ],
    "related_terms": [
      "natr",
      "stop_loss",
      "volatility_compression"
    ]
  }),
  term("natr", "NATR 标准化波幅 / Normalized ATR", {
    "aliases": [
      "NATR14",
      "NATR 14"
    ],
    "family": "volatility",
    "summary": "NATR把ATR除以收盘价，便于比较不同价格资产的相对波动。",
    "page_refs": [
      "market-analysis",
      "ai-strategy"
    ],
    "related_terms": [
      "atr",
      "realized_volatility"
    ]
  }),
  term("adx", "ADX 平均趋向指数", {
    "aliases": [
      "ADX14",
      "+DI",
      "-DI",
      "plus_di",
      "minus_di"
    ],
    "family": "trend",
    "summary": "ADX衡量方向运动的强度，+DI与−DI提供上行和下行运动的相对关系。",
    "page_refs": [
      "market-analysis"
    ],
    "related_terms": [
      "regime",
      "hh_hl_lh_ll",
      "ema"
    ]
  }),
  term("kdj", "KDJ 随机指标", {
    "aliases": [
      "K",
      "D",
      "J",
      "KDJ J"
    ],
    "family": "momentum",
    "summary": "KDJ根据收盘在近期高低区间的位置计算短期动量，J放大K与D的偏离。",
    "page_refs": [
      "market-analysis",
      "ai-strategy"
    ],
    "related_terms": [
      "rsi",
      "regime",
      "regular_divergence"
    ]
  }),
  term("cci", "CCI 顺势指标 / Commodity Channel Index", {
    "aliases": [
      "CCI20"
    ],
    "family": "momentum",
    "summary": "CCI衡量典型价格偏离自身均值的程度，以平均绝对偏差标准化。",
    "page_refs": [
      "market-analysis",
      "ai-strategy"
    ],
    "related_terms": [
      "rsi",
      "regime",
      "divergence"
    ]
  }),
  term("obv", "OBV 能量潮", {
    "aliases": [
      "On-Balance Volume"
    ],
    "family": "volume",
    "summary": "OBV按相邻收盘涨跌对整根成交量加减累计，观察成交参与是否伴随价格推进。",
    "page_refs": [
      "market-analysis",
      "ai-strategy"
    ],
    "related_terms": [
      "cvd",
      "volume_surge_ratio",
      "volume_profile"
    ]
  }),
  term("volume_surge_ratio", "Volume Surge Ratio / 成交量放大倍数", {
    "aliases": [
      "volume surge",
      "volume ratio"
    ],
    "family": "volume",
    "summary": "成交量放大倍数比较当前完整K线成交量与历史均量，衡量参与是否异常活跃。",
    "page_refs": [
      "market-analysis",
      "ai-strategy"
    ],
    "related_terms": [
      "ohlcv",
      "compression_participation",
      "breakout"
    ]
  }),
  term("divergence", "Divergence 背离", {
    "aliases": [
      "背离"
    ],
    "category": "alert",
    "family": "risk",
    "summary": "背离比较同一对价格锚点与指标锚点，观察价格推进和动量、量能是否一致。",
    "page_refs": [
      "research-workbench",
      "ai-strategy",
      "market-analysis"
    ],
    "related_terms": [
      "regular_divergence",
      "hidden_divergence",
      "divergence_confirmation"
    ]
  }),
  term("breakout", "Breakout / 突破", {
    "aliases": [
      "False Breakout",
      "假突破",
      "突破"
    ],
    "family": "structure",
    "summary": "突破是价格越过既有结构边界；本系统以对应周期收盘核验，后续再观察保持。",
    "page_refs": [
      "market-structure",
      "ai-strategy"
    ],
    "related_terms": [
      "retest",
      "support_resistance",
      "compression_release"
    ]
  }),
  term("regular_divergence", "普通顶底背离", {
    "summary": "普通顶背离是价格更高高点而指标更低高点；普通底背离是价格更低低点而指标更高低点。",
    "aliases": [
      "普通背离",
      "常规背离",
      "顶背离",
      "底背离"
    ],
    "related_terms": [
      "divergence",
      "divergence_confirmation"
    ],
    "family": "momentum",
    "page_refs": [
      "market-analysis"
    ]
  }),
  term("hidden_divergence", "隐藏顶底背离", {
    "summary": "隐藏底背离是价格更高低点而指标更低低点；隐藏顶背离是价格更低高点而指标更高高点。",
    "aliases": [
      "隐藏背离",
      "隐藏顶背离",
      "隐藏底背离"
    ],
    "related_terms": [
      "divergence",
      "divergence_confirmation"
    ],
    "family": "momentum",
    "page_refs": [
      "market-analysis"
    ]
  }),
  term("divergence_confirmation", "背离锚点、验证与失效", {
    "summary": "背离确认分为锚点配对成立和后续价格验证，失效边界用于结束原观察。",
    "aliases": [
      "背离验证",
      "背离失效",
      "锚点配对"
    ],
    "related_terms": [
      "regular_divergence",
      "hidden_divergence"
    ],
    "family": "momentum",
    "page_refs": [
      "market-analysis"
    ]
  })
];

const structureItems = [
  term("structure_display_controls", "形态筛选与视图范围", {
    "aliases": [
      "Structure System Filter",
      "Minimum Confidence Filter",
      "Overlay View",
      "形态筛选",
      "价格聚焦"
    ],
    "category": "structure",
    "family": "structure",
    "level": "intermediate",
    "display_mode": "full",
    "importance": "useful",
    "summary": "形态筛选选择要看的结构类别，视图范围控制价格与标注的展示跨度。",
    "page_refs": [
      "market-structure"
    ],
    "related_terms": [
      "market_structure",
      "regression_channel",
      "evidence_quality"
    ],
    "type": "term"
  }),
  term("market_structure", "Market Structure / 市场结构", {
    "aliases": [
      "HH",
      "HL",
      "LH",
      "LL",
      "Swing"
    ],
    "family": "swing",
    "summary": "市场结构用摆动高低点和边界，描述趋势、回调与整理所处的层级。",
    "page_refs": [
      "market-structure",
      "market-analysis"
    ],
    "related_terms": [
      "bos_choch",
      "liquidity_sweep",
      "timeframe"
    ]
  }),
  term("swing_high_low", "Swing High / Swing Low / 摆动高低点", {
    "aliases": [
      "Swing High",
      "Swing Low"
    ],
    "family": "swing",
    "summary": "摆动高低点是价格从推进转为回撤的局部转折，用来建立结构与风险边界。",
    "page_refs": [
      "market-structure"
    ],
    "related_terms": [
      "pivot_fractal",
      "hh_hl_lh_ll",
      "invalidation_level"
    ]
  }),
  term("pivot_fractal", "Pivot / Fractal / 枢轴与分形", {
    "aliases": [
      "Pivot",
      "Fractal"
    ],
    "family": "swing",
    "summary": "枢轴或分形按相邻K线的高低关系识别局部转折，是结构检测的锚点方法。",
    "page_refs": [
      "market-structure"
    ],
    "related_terms": [
      "swing_high_low",
      "closed_candle",
      "lookback"
    ]
  }),
  term("hh_hl_lh_ll", "HH / HL / LH / LL", {
    "aliases": [
      "Higher High",
      "Higher Low",
      "Lower High",
      "Lower Low"
    ],
    "family": "swing",
    "summary": "HH/HL是更高高点和更高低点，LH/LL是更低高点和更低低点，用来描述摆动序列。",
    "page_refs": [
      "market-structure"
    ],
    "related_terms": [
      "market_structure",
      "swing_high_low",
      "bos_choch"
    ]
  }),
  term("bos_choch", "BOS / Break of Structure 与 CHOCH / Change of Character", {
    "aliases": [
      "BOS",
      "CHOCH",
      "Break of Structure",
      "Change of Character"
    ],
    "family": "swing",
    "summary": "BOS描述顺原趋势的结构突破，CHOCH描述反方向越过关键摆动后出现的角色变化。",
    "page_refs": [
      "market-structure",
      "ai-strategy"
    ],
    "related_terms": [
      "market_structure",
      "retest",
      "breakout",
      "timeframe"
    ]
  }),
  term("support_resistance", "Support / Resistance / 支撑与阻力", {
    "aliases": [
      "Support",
      "Resistance"
    ],
    "family": "levels",
    "summary": "支撑与阻力是历史成交和价格反应形成的供需区域，用来规划测试、突破和失效。",
    "page_refs": [
      "market-structure",
      "market-analysis"
    ],
    "related_terms": [
      "retest",
      "liquidity_sweep",
      "volume_profile"
    ]
  }),
  term("retest", "Retest / 回踩确认", {
    "aliases": [
      "回踩"
    ],
    "family": "levels",
    "summary": "回踩或反抽复测是在突破之后，价格重新测试原边界并观察能否保持新角色。",
    "page_refs": [
      "market-structure",
      "ai-strategy"
    ],
    "related_terms": [
      "breakout",
      "support_resistance",
      "bos_choch"
    ]
  }),
  term("liquidity_sweep", "Liquidity Sweep / 流动性扫单", {
    "aliases": [
      "Sweep",
      "扫流动性"
    ],
    "family": "levels",
    "summary": "流动性清扫形态指价格越过明显高低点后收回，可用于观察突破失败和短时流动性需求。",
    "page_refs": [
      "market-structure",
      "ai-strategy"
    ],
    "related_terms": [
      "support_resistance",
      "breakout",
      "market_structure"
    ]
  }),
  term("range_consolidation", "Range / Consolidation / 区间整理", {
    "aliases": [
      "Range",
      "Consolidation"
    ],
    "family": "regime",
    "summary": "区间整理是价格在可识别的上下边界反复成交，体现阶段性的双向均衡。",
    "page_refs": [
      "market-structure"
    ],
    "related_terms": [
      "regime",
      "support_resistance",
      "compression_release"
    ]
  }),
  term("acceptance_rejection", "Acceptance / Rejection / 接受与拒绝", {
    "aliases": [
      "Acceptance",
      "Rejection"
    ],
    "family": "regime",
    "summary": "接受表示价格在新区持续成交，拒绝表示越位后迅速回到旧区，二者描述市场对新价格的反应。",
    "page_refs": [
      "market-structure"
    ],
    "related_terms": [
      "retest",
      "volume_profile",
      "breakout"
    ]
  }),
  term("volume_profile", "Volume Profile / 成交量轮廓", {
    "aliases": [
      "POC",
      "VAH",
      "VAL",
      "Value Area"
    ],
    "family": "profile",
    "summary": "成交量轮廓按价格分桶，描述成交密集区、POC及价值区VAH/VAL；本系统用K线估算，不是逐笔成交重建。",
    "page_refs": [
      "research-workbench",
      "market-structure",
      "ai-strategy"
    ],
    "related_terms": [
      "support_resistance",
      "breakout",
      "retest"
    ]
  }),
  term("regime", "Regime / 市场状态", {
    "aliases": [
      "trend",
      "balance",
      "transition"
    ],
    "family": "regime",
    "summary": "市场状态区分趋势、区间与过渡，帮助选择适合当前环境的交易条件。",
    "page_refs": [
      "market-structure",
      "ai-strategy",
      "monitoring-overview"
    ],
    "related_terms": [
      "adx",
      "market_structure",
      "bos_choch"
    ]
  })
];

const alertItems = [
  term("signal_to_trade_pipeline", "Signal-to-Trade Pipeline / 信号到交易流程", {
    "aliases": [
      "信号到交易",
      "trade pipeline"
    ],
    "family": "decision",
    "importance": "core",
    "summary": "交易机会把趋势背景、入场触发、失效边界、退出目标与成本放在同一计划中比较。",
    "page_refs": [
      "ai-strategy",
      "monitoring-overview"
    ],
    "related_terms": [
      "depth_slippage_spread",
      "entry_trigger"
    ]
  }),
  term("chip_structure", "Chip Structure / 筹码结构", {
    "aliases": [
      "accumulation",
      "distribution",
      "proxy",
      "confirmed"
    ],
    "family": "chip",
    "summary": "筹码结构是对交易密集区、持有成本和供需行为的解释，用来观察潜在承接与抛压。",
    "page_refs": [
      "ai-strategy"
    ],
    "related_terms": [
      "compression_participation",
      "volume_profile",
      "cvd",
      "onchain_scope"
    ]
  }),
  term("evidence_quality", "证据范围与独立性", {
    "aliases": [
      "Evidence Quality / 证据质量",
      "证据独立性",
      "证据质量",
      "启发式分数",
      "胜率"
    ],
    "family": "decision",
    "summary": "证据范围与独立性帮助判断一个解释获得了哪些不同来源的支持。",
    "page_refs": [
      "ai-strategy"
    ],
    "related_terms": [
      "same_window_comparison"
    ]
  }),
  term("confidence_label", "旧证据评分标签", {
    "aliases": [
      "Evidence Quality Score / 证据质量评分",
      "state confidence",
      "状态置信",
      "置信度"
    ],
    "family": "decision",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“证据范围与独立性”。",
    "page_refs": [
      "ai-strategy"
    ],
    "related_terms": [
      "evidence_quality"
    ],
    "redirect_to": "evidence_quality"
  }),
  term("execution_label", "Execution Label / 执行标签", {
    "aliases": [
      "execution quality",
      "盘口执行质量"
    ],
    "family": "decision",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“Depth / Slippage / Spread / 深度、滑点与价差”。",
    "page_refs": [
      "ai-strategy"
    ],
    "related_terms": [
      "depth_slippage_spread"
    ],
    "redirect_to": "depth_slippage_spread"
  }),
  term("risk_label", "Risk Label / 风险标签", {
    "aliases": [
      "risk gate",
      "risk off"
    ],
    "family": "decision",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“Signal-to-Trade Pipeline / 信号到交易流程”。",
    "page_refs": [
      "ai-strategy"
    ],
    "related_terms": [
      "signal_to_trade_pipeline"
    ],
    "redirect_to": "signal_to_trade_pipeline"
  }),
  term("entry_trigger", "Entry Trigger / 入场触发", {
    "aliases": [
      "交易触发"
    ],
    "family": "execution",
    "summary": "入场触发是预先写清的可核验条件，用来把候选情景变成一次具体参与时点。",
    "page_refs": [
      "ai-strategy"
    ],
    "related_terms": [
      "retest",
      "breakout",
      "market_structure"
    ]
  }),
  term("observe_only", "Observe Only / 仅观察", {
    "family": "execution",
    "summary": "仅观察表示当前有值得跟踪的市场线索，但还没有满足完整参与条件。",
    "page_refs": [
      "ai-strategy"
    ],
    "related_terms": [
      "entry_trigger",
      "wait_confirmation",
      "invalidation_level"
    ]
  }),
  term("wait_confirmation", "Wait Confirmation / 等待确认", {
    "family": "execution",
    "summary": "等待确认表示一个候选情景已有明确验证条件，但价格尚未完成该条件。",
    "page_refs": [
      "ai-strategy"
    ],
    "related_terms": [
      "closed_candle",
      "entry_trigger",
      "retest"
    ]
  }),
  term("funding_rate", "Funding Rate / 资金费率", {
    "aliases": [
      "funding"
    ],
    "category": "technical",
    "family": "derivatives",
    "level": "intermediate",
    "display_mode": "full",
    "importance": "useful",
    "summary": "资金费率是永续多空之间的周期支付，正值通常多付空，负值通常空付多。",
    "page_refs": [
      "research-workbench",
      "ai-strategy",
      "monitoring-overview"
    ],
    "related_terms": [
      "open_interest",
      "basis_rate",
      "funding-zscore"
    ],
    "type": "term"
  }),
  term("basis_rate", "Basis Rate / 基差率", {
    "aliases": [
      "basis",
      "Basis Z-Score"
    ],
    "family": "derivatives",
    "summary": "基差率衡量合约相对同刻现货或指数的升贴水，交割期货和永续分别解释。",
    "page_refs": [
      "ai-strategy",
      "monitoring-overview"
    ],
    "related_terms": [
      "futures_basis_curve",
      "annualized-basis",
      "funding_rate"
    ]
  }),
  term("mark_price", "Mark Price / 标记价", {
    "aliases": [
      "mark"
    ],
    "family": "derivatives",
    "summary": "标记价是交易所为风控和未实现盈亏估值构建的参考价，与最新成交价不同。",
    "page_refs": [
      "market-analysis",
      "ai-strategy"
    ],
    "related_terms": [
      "index_price",
      "price_deviation",
      "liquidation_distance"
    ]
  }),
  term("index_price", "Index Price / 指数价", {
    "aliases": [
      "index"
    ],
    "family": "derivatives",
    "summary": "指数价按交易所规则聚合现货报价，为衍生品提供相对稳定的标的参考。",
    "page_refs": [
      "ai-strategy",
      "monitoring-overview"
    ],
    "related_terms": [
      "mark_price",
      "basis_rate"
    ]
  }),
  term("price_deviation", "Price Deviation / 价格偏离", {
    "aliases": [
      "Mark / Index / Deviation",
      "Price-to-Mark Deviation",
      "Price-to-Index Deviation",
      "deviation"
    ],
    "family": "derivatives",
    "summary": "价格偏离衡量最新成交相对标记价或指数价的差异，用于发现异常成交和持续溢价。",
    "page_refs": [
      "ai-strategy"
    ],
    "related_terms": [
      "mark_price",
      "index_price",
      "depth_slippage_spread"
    ]
  }),
  term("open_interest", "期货 / 永续 OI", {
    "aliases": [
      "OI / Open Interest / 未平仓量",
      "OI",
      "Open Interest",
      "未平仓量",
      "期货OI",
      "永续OI"
    ],
    "family": "microstructure",
    "summary": "期货/永续OI是未平仓合约存量；每份合约同时有多空两方，USD金额还含价格估值影响。",
    "page_refs": [
      "research-workbench",
      "ai-strategy",
      "monitoring-overview"
    ],
    "related_terms": [
      "open-interest",
      "funding_rate",
      "basis_rate"
    ]
  }),
  term("cvd", "CVD 累计成交量差", {
    "aliases": [
      "CVD Delta",
      "Volume Delta"
    ],
    "family": "microstructure",
    "summary": "CVD累计主动买量减主动卖量，观察哪一侧更急于成交以及价格是否被推动。",
    "page_refs": [
      "research-workbench",
      "ai-strategy"
    ],
    "related_terms": [
      "obv",
      "same_window_comparison",
      "compression_participation"
    ]
  }),
  term("depth_slippage_spread", "Depth / Slippage / Spread / 深度、滑点与价差", {
    "aliases": [
      "Depth 10bps",
      "Depth 50bps",
      "Depth 100bps",
      "Slippage",
      "Spread",
      "liquidity"
    ],
    "family": "microstructure",
    "summary": "价差、深度与滑点共同描述进出成本：买卖报价间隔、可成交数量及实际均价偏移。",
    "page_refs": [
      "ai-strategy"
    ],
    "related_terms": [
      "liquidity-status",
      "research_cost_budget",
      "entry_trigger"
    ]
  }),
  term("stop_loss", "Stop Loss / 止损", {
    "family": "risk",
    "summary": "止损是在交易假设失效或风险到达上限时退出，执行方式必须在参与前明确。",
    "page_refs": [
      "ai-strategy"
    ],
    "related_terms": [
      "atr",
      "position_sizing",
      "risk_reward_ratio",
      "liquidation_distance"
    ]
  }),
  term("take_profit", "Take Profit / 止盈", {
    "family": "risk",
    "summary": "止盈把潜在收益转为退出计划，可采用结构目标、分批退出或跟随趋势。",
    "page_refs": [
      "ai-strategy"
    ],
    "related_terms": [
      "volume_profile",
      "atr",
      "risk_reward_ratio"
    ]
  }),
  term("position_sizing", "建议配置比例", {
    "aliases": [
      "Position Sizing / 仓位 sizing",
      "仓位建议",
      "保证金比例",
      "20%",
      "配置比例"
    ],
    "family": "risk",
    "summary": "建议配置比例指投入本金或合约保证金占总资产的比例，本系统单个机会建议上限20%。",
    "page_refs": [
      "ai-strategy"
    ],
    "related_terms": [
      "risk_reward_ratio",
      "stop_loss",
      "liquidation_distance"
    ]
  }),
  term("liquidation_distance", "Liquidation / Liquidation Distance / 强平距离", {
    "aliases": [
      "Liquidation",
      "强平"
    ],
    "family": "risk",
    "summary": "强平距离表示标记价离强平边界还有多远，反映保证金缓冲而非计划止损。",
    "page_refs": [
      "ai-strategy"
    ],
    "related_terms": [
      "funding_rate",
      "atr",
      "position_sizing",
      "stop_loss"
    ]
  }),
  term("invalidation_level", "Invalidation Level / 失效位", {
    "family": "risk",
    "summary": "失效位是原交易或结构假设不再成立的价格边界，要连同级别和确认方式读取。",
    "page_refs": [
      "market-structure",
      "ai-strategy"
    ],
    "related_terms": [
      "closed_candle",
      "stop_loss",
      "market_structure"
    ]
  }),
  term("risk_reward_ratio", "Risk-Reward Ratio / 风险收益比", {
    "aliases": [
      "RR"
    ],
    "family": "risk",
    "summary": "风险收益比比较计划目标距离与止损距离，衡量这次参与的潜在收益空间。",
    "page_refs": [
      "ai-strategy"
    ],
    "related_terms": [
      "stop_loss",
      "take_profit",
      "position_sizing"
    ]
  }),
  term("research_cost_budget", "研究综合成本", {
    "summary": "研究综合成本是对完整交易的手续费、资金费和滑点的统一假设，当前默认1%。",
    "aliases": [
      "综合成本",
      "1%成本"
    ],
    "related_terms": [
      "risk_reward_ratio",
      "historical_validation"
    ],
    "category": "alerts",
    "family": "risk",
    "page_refs": [
      "ai-strategy"
    ]
  }),
  term("condition_strategy", "条件策略", {
    "summary": "条件策略将市场、周期、触发、失效和退出规则事先固定，形成可检验的情景。",
    "aliases": [
      "参数条件",
      "条件触发"
    ],
    "related_terms": [
      "entry_trigger",
      "historical_validation"
    ],
    "category": "alerts",
    "family": "execution",
    "page_refs": [
      "ai-strategy"
    ]
  }),
  term("historical_validation", "历史验证与样本外比较", {
    "summary": "历史验证用当时可知数据检验固定规则，并以未参与调参的样本检查泛化。",
    "aliases": [
      "回测",
      "样本外",
      "MAE",
      "MFE"
    ],
    "related_terms": [
      "condition_strategy",
      "judgment_archive"
    ],
    "category": "alerts",
    "family": "research",
    "page_refs": [
      "ai-strategy"
    ]
  }),
  term("judgment_archive", "判断留档与回放", {
    "summary": "判断留档保存某时点的输入、范围和规则版本，便于还原当时为什么得出结论。",
    "aliases": [
      "判断留档",
      "离线回放",
      "留档"
    ],
    "related_terms": [
      "snapshot_freshness",
      "historical_validation"
    ],
    "category": "alerts",
    "family": "research",
    "page_refs": [
      "ai-strategy"
    ]
  })
];

const macroItems = [
  term("cpi", "CPI / Consumer Price Index / 消费者物价指数", {
    "aliases": [
      "US CPI",
      "Core CPI",
      "通胀"
    ],
    "family": "inflation",
    "summary": "CPI衡量消费篮子价格变化；核心CPI剔除食品和能源，用于补充观察较持续的价格压力。",
    "page_refs": [
      "macro-calendar",
      "monitoring-overview",
      "market-events"
    ],
    "related_terms": [
      "macro_surprise",
      "real_yield",
      "fomc",
      "gold"
    ]
  }),
  term("nfp", "NFP / Nonfarm Payrolls / 非农就业", {
    "aliases": [
      "Nonfarm Payrolls",
      "非农"
    ],
    "family": "labor",
    "summary": "非农就业新增反映美国非农机构岗位变化，是判断增长、工资压力和政策路径的重要月度读数。",
    "page_refs": [
      "macro-calendar",
      "monitoring-overview",
      "market-events"
    ],
    "related_terms": [
      "unemployment_rate",
      "average_hourly_earnings",
      "us2y"
    ]
  }),
  term("fomc", "FOMC / Federal Open Market Committee / 美联储议息会议", {
    "aliases": [
      "Fed",
      "Dot Plot",
      "Powell"
    ],
    "family": "policy",
    "summary": "FOMC通过政策利率、资产负债表与前瞻指引影响美元融资条件和市场的利率预期。",
    "page_refs": [
      "research-workbench",
      "macro-calendar",
      "monitoring-overview",
      "market-events"
    ],
    "related_terms": [
      "macro_surprise",
      "us2y",
      "fed_balance_sheet_operations"
    ]
  }),
  term("dxy", "DXY / US Dollar Index / 美元指数", {
    "aliases": [
      "US Dollar Index",
      "美元指数"
    ],
    "family": "fx",
    "summary": "DXY衡量美元对六种主要货币的强弱，欧元权重较大，用于观察美元汇率环境。",
    "page_refs": [
      "monitoring-overview",
      "market-events"
    ],
    "related_terms": [
      "risk_on_off",
      "us10y",
      "financial_conditions"
    ]
  }),
  term("us10y", "US10Y / 美国10年期国债收益率", {
    "aliases": [
      "US 10Y",
      "10Y Treasury"
    ],
    "family": "rates",
    "summary": "美国10年期国债收益率是长期名义利率基准，影响长期融资和资产现金流折现。",
    "page_refs": [
      "monitoring-overview",
      "macro-calendar"
    ],
    "related_terms": [
      "us2y",
      "real_yield",
      "dxy",
      "ten_two_spread"
    ]
  }),
  term("us2y", "US2Y / 美国2年期国债收益率", {
    "aliases": [
      "US 2Y"
    ],
    "family": "rates",
    "summary": "美国2年期国债收益率对未来数季政策利率路径较敏感，常用于观察政策预期重定价。",
    "page_refs": [
      "monitoring-overview",
      "macro-calendar"
    ],
    "related_terms": [
      "fomc",
      "us10y",
      "ten_two_spread"
    ]
  }),
  term("ten_two_spread", "10Y-2Y Spread / 10年-2年利差", {
    "aliases": [
      "10Y2Y",
      "2s10s"
    ],
    "family": "rates",
    "summary": "10Y−2Y利差描述收益率曲线陡峭程度，负值为倒挂，变化需拆分长短端来源。",
    "page_refs": [
      "monitoring-overview"
    ],
    "related_terms": [
      "us2y",
      "us10y",
      "risk_on_off"
    ]
  }),
  term("real_yield", "Real Yield / 实际收益率", {
    "aliases": [
      "real_yield_10y",
      "tips_real_yield",
      "10Y TIPS",
      "TIPS 实际收益率",
      "实际利率"
    ],
    "family": "rates",
    "summary": "实际收益率反映扣除通胀补偿后的利率，常用TIPS收益率观察实际折现和持有机会成本。",
    "page_refs": [
      "monitoring-overview"
    ],
    "related_terms": [
      "us10y",
      "gold",
      "cpi",
      "dxy"
    ]
  }),
  term("vix", "VIX / 波动率指数", {
    "family": "risk",
    "summary": "VIX由标普500期权推导未来30天预期波动率，并以年化百分数表示。",
    "page_refs": [
      "monitoring-overview",
      "market-events"
    ],
    "related_terms": [
      "risk_on_off",
      "realized_volatility",
      "implied-volatility"
    ]
  }),
  term("hy_oas", "HY OAS / 高收益债利差", {
    "family": "credit",
    "summary": "高收益债OAS衡量相对基准利率、扣除嵌入期权影响后的信用利差。",
    "page_refs": [
      "monitoring-overview"
    ],
    "related_terms": [
      "financial_conditions",
      "risk_on_off",
      "us10y"
    ]
  }),
  term("financial_conditions", "Financial Conditions / 金融条件", {
    "family": "liquidity",
    "summary": "金融条件综合利率、信用、杠杆和市场价格，观察融资是否相对容易。",
    "page_refs": [
      "monitoring-overview"
    ],
    "related_terms": [
      "dxy",
      "us10y",
      "real_yield",
      "hy_oas"
    ]
  }),
  term("tga", "TGA / Treasury General Account / 美国财政部现金账户", {
    "family": "liquidity",
    "summary": "TGA是美国财政部在美联储的现金账户，收税、发债和支出改变其余额。",
    "page_refs": [
      "monitoring-overview"
    ],
    "related_terms": [
      "on_rrp",
      "net_liquidity",
      "fed_balance_sheet_operations"
    ]
  }),
  term("on_rrp", "ON RRP / 隔夜逆回购", {
    "family": "liquidity",
    "summary": "ON RRP是美联储隔夜逆回购工具，为合格机构提供有抵押的隔夜现金停放选择。",
    "page_refs": [
      "monitoring-overview"
    ],
    "related_terms": [
      "iorb_corridor",
      "tga",
      "net_liquidity"
    ]
  }),
  term("ism_pmi", "ISM PMI / 采购经理人指数", {
    "family": "growth",
    "summary": "ISM PMI是企业活动扩散指数，制造业与服务业分别调查，50为该调查扩张收缩分界。",
    "page_refs": [
      "macro-calendar"
    ],
    "related_terms": [
      "cpi",
      "nfp",
      "macro_surprise"
    ]
  }),
  term("unemployment_rate", "Unemployment Rate / 失业率", {
    "family": "labor",
    "summary": "失业率是失业且符合求职条件的人占劳动力的比例，用于观察劳动力闲置。",
    "page_refs": [
      "macro-calendar"
    ],
    "related_terms": [
      "nfp",
      "average_hourly_earnings",
      "fomc"
    ]
  }),
  term("average_hourly_earnings", "Average Hourly Earnings / 平均时薪", {
    "family": "labor",
    "summary": "平均时薪衡量美国非农私营部门每小时平均工资，提供工资压力和收入线索。",
    "page_refs": [
      "macro-calendar"
    ],
    "related_terms": [
      "nfp",
      "cpi",
      "unemployment_rate"
    ]
  }),
  term("risk_on_off", "Risk-On / Risk-Off / 风险偏好", {
    "family": "risk",
    "summary": "风险偏好描述投资者在收益与安全之间的倾向，可从多类资产的共同变化观察。",
    "page_refs": [
      "monitoring-overview",
      "market-events",
      "ai-strategy"
    ],
    "related_terms": [
      "dxy",
      "us10y",
      "vix",
      "hy_oas"
    ]
  }),
  term("gold", "Gold / 黄金", {
    "family": "cross_asset",
    "summary": "黄金是全球高流动性的保值资产，常用于长期抗通胀、保护购买力和分散信用风险；危机中也可能先遭抛售、再恢复避险需求。",
    "page_refs": [
      "monitoring-overview",
      "market-events"
    ],
    "related_terms": [
      "real_yield",
      "dxy",
      "risk_on_off",
      "market_price_reaction"
    ]
  }),
  term("fed_balance_sheet_operations", "美联储资产负债表操作", {
    "aliases": [
      "fed_balance_sheet_policy",
      "qe_qt",
      "balance_sheet_runoff"
    ],
    "category": "monetary",
    "family": "fed-operations",
    "level": "advanced",
    "importance": "core",
    "summary": "美联储资产负债表操作改变证券、贷款与准备金供给，QE、QT和临时融资的传导不同。",
    "page_refs": [
      "monitoring-overview",
      "ai-strategy"
    ],
    "related_terms": [
      "iorb_corridor",
      "net_liquidity",
      "standing_repo_facility"
    ]
  }),
  term("iorb_corridor", "IORB / ON RRP 利率走廊", {
    "aliases": [
      "iorb",
      "interest_on_reserve_balances",
      "on_rrp_rate",
      "reverse_repo_rate",
      "rate_corridor"
    ],
    "category": "monetary",
    "family": "fed-operations",
    "level": "advanced",
    "importance": "core",
    "summary": "IORB与ON RRP等管理利率共同引导短端市场利率，是充裕准备金框架的核心工具。",
    "page_refs": [
      "monitoring-overview",
      "ai-strategy"
    ],
    "related_terms": [
      "fed_balance_sheet_operations"
    ]
  }),
  term("net_liquidity", "净流动性", {
    "aliases": [
      "net_liquidity_reserves",
      "available_liquidity"
    ],
    "category": "monetary",
    "family": "fed-operations",
    "summary": "净流动性是以央行与财政账户构造的市场代理，用来观察美元资金背景，并非官方统一资金流指标。",
    "page_refs": [
      "monitoring-overview",
      "ai-strategy"
    ],
    "related_terms": [
      "tga",
      "fed_balance_sheet_operations"
    ]
  }),
  term("standing_repo_facility", "Standing Repo Facility / Discount Window", {
    "aliases": [
      "srf",
      "discount_window",
      "bank_liquidity_facility"
    ],
    "category": "monetary",
    "family": "fed-operations",
    "level": "advanced",
    "importance": "core",
    "summary": "常备回购工具与贴现窗口为合格机构提供有抵押融资，分别服务不同融资渠道。",
    "page_refs": [
      "monitoring-overview"
    ],
    "related_terms": [
      "fed_balance_sheet_operations",
      "iorb_corridor"
    ]
  }),

  term("bayesian_setup_probability", "旧启发式设置分", {
    "aliases": [
      "Bayesian 设置胜率",
      "setup_ev",
      "win_probability",
      "posterior"
    ],
    "category": "scoring",
    "family": "ev",
    "level": "advanced",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“证据范围与独立性”。",
    "page_refs": [
      "monitoring-overview",
      "ai-strategy"
    ],
    "related_terms": [
      "evidence_quality"
    ],
    "redirect_to": "evidence_quality"
  }),
  term("macro_surprise", "宏观公布值与预期差", {
    "summary": "宏观预期差比较实际公布值与事前市场共识，是理解公布时重新定价的起点。",
    "aliases": [
      "预期差",
      "数据意外",
      "surprise"
    ],
    "related_terms": [
      "cpi",
      "market_price_reaction"
    ],
    "category": "macro",
    "family": "macro",
    "page_refs": [
      "macro-calendar"
    ]
  }),
  term("market_price_reaction", "事件后的价格反应", {
    "summary": "事件价格反应记录公布前后真实交易变化，帮助判断市场如何吸收新信息。",
    "aliases": [
      "事件反应",
      "FOMC反应"
    ],
    "related_terms": [
      "fomc",
      "macro_surprise"
    ],
    "category": "macro",
    "family": "macro",
    "page_refs": [
      "macro-calendar"
    ]
  })
];

const dataQualityItems = [
  term("cache_state", "Cache State / 缓存状态", {
    "aliases": [
      "fresh",
      "stale",
      "missing",
      "updating",
      "error"
    ],
    "family": "quality",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“快照与证据时间”。",
    "page_refs": [
      "knowledge-base"
    ],
    "related_terms": [
      "snapshot_freshness"
    ],
    "redirect_to": "snapshot_freshness"
  }),
  term("warmup", "Warmup / 预热", {
    "family": "quality",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“快照与证据时间”。",
    "page_refs": [
      "knowledge-base"
    ],
    "related_terms": [
      "snapshot_freshness"
    ],
    "redirect_to": "snapshot_freshness"
  }),
  term("lookback", "Lookback / 回看窗口", {
    "family": "quality",
    "summary": "回看窗口规定观察纳入多久的历史，决定看到的是局部波动还是更完整的趋势。",
    "page_refs": [
      "market-analysis",
      "market-structure"
    ],
    "related_terms": [
      "immature_indicator",
      "timeframe",
      "structure_display_controls"
    ]
  }),
  term("immature_indicator", "Immature Indicator / 未成熟指标", {
    "family": "quality",
    "summary": "指标未成熟表示历史不足以按所选窗口形成可比较的数值，不代表市场值为零。",
    "page_refs": [
      "market-analysis"
    ],
    "related_terms": [
      "lookback",
      "ema",
      "vegas_channel"
    ]
  }),
  term("mvrv", "MVRV / 市值实现价值比", {
    "family": "onchain",
    "summary": "MVRV比较市场市值与实现市值，描述币相对链上最后移动成本的总体估值位置。",
    "page_refs": [
      "monitoring-overview"
    ],
    "related_terms": [
      "sth_mvrv",
      "lth_mvrv",
      "onchain_scope"
    ]
  }),
  term("sth_mvrv", "STH-MVRV / 短期持有者 MVRV", {
    "family": "onchain",
    "summary": "STH-MVRV衡量短期持币群体市值相对其实现成本，常用于观察近期持有者的盈亏压力。",
    "page_refs": [
      "monitoring-overview"
    ],
    "related_terms": [
      "mvrv",
      "lth_mvrv",
      "exchange_net_position_change"
    ]
  }),
  term("lth_mvrv", "LTH-MVRV / 长期持有者 MVRV", {
    "family": "onchain",
    "summary": "LTH-MVRV观察长期持币群体相对实现成本的估值，用来理解长期浮盈与潜在分配。",
    "page_refs": [
      "monitoring-overview"
    ],
    "related_terms": [
      "mvrv",
      "sth_mvrv",
      "exchange_net_position_change"
    ]
  }),
  term("exchange_net_position_change", "Exchange Net Position Change / 交易所净流入变化", {
    "family": "onchain",
    "summary": "交易所净余额变化描述已标注交易所地址持币的增减，可用于观察潜在交易供给。",
    "page_refs": [
      "monitoring-overview"
    ],
    "related_terms": [
      "supply_event_stages",
      "cvd",
      "onchain_scope"
    ]
  }),
  term("active_addresses", "Active Addresses / 活跃地址", {
    "family": "onchain",
    "summary": "活跃地址统计一定期间参与链上活动的地址，用来观察网络使用而非直接统计用户。",
    "page_refs": [
      "monitoring-overview"
    ],
    "related_terms": [
      "onchain_scope",
      "exchange_net_position_change"
    ]
  }),
  term("onchain_data_availability", "On-chain Data Availability / 链上数据可用性", {
    "family": "onchain",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“链上证据与市场代理”。",
    "page_refs": [
      "monitoring-overview",
      "ai-strategy"
    ],
    "related_terms": [
      "onchain_scope"
    ],
    "redirect_to": "onchain_scope"
  }),
  term("stale_while_revalidate", "Stale-While-Revalidate / 先读旧再后台刷新", {
    "family": "cache",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“快照与证据时间”。",
    "page_refs": [
      "monitoring-overview",
      "market-analysis",
      "knowledge-base"
    ],
    "related_terms": [
      "snapshot_freshness"
    ],
    "redirect_to": "snapshot_freshness"
  }),
  term("scoring_eligibility", "Scoring Eligibility / 评分准入", {
    "family": "quality",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“证据范围与独立性”。",
    "page_refs": [
      "monitoring-overview",
      "knowledge-base"
    ],
    "related_terms": [
      "evidence_quality"
    ],
    "redirect_to": "evidence_quality"
  }),
  term("api_healthcheck", "API Healthcheck / API 健康检查", {
    "family": "quality",
    "level": "basic",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“快照与证据时间”。",
    "page_refs": [
      "monitoring-overview",
      "knowledge-base"
    ],
    "related_terms": [
      "snapshot_freshness"
    ],
    "redirect_to": "snapshot_freshness"
  }),
  term("source_priority_chain", "Source Priority Chain / 数据源优先链", {
    "family": "quality",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“快照与证据时间”。",
    "page_refs": [
      "monitoring-overview",
      "knowledge-base"
    ],
    "related_terms": [
      "snapshot_freshness"
    ],
    "redirect_to": "snapshot_freshness"
  }),
  term("macro_never_empty_contract", "Macro Never Empty Contract / 宏观永不空契约", {
    "family": "quality",
    "level": "advanced",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“快照与证据时间”。",
    "page_refs": [
      "monitoring-overview",
      "knowledge-base"
    ],
    "related_terms": [
      "snapshot_freshness"
    ],
    "redirect_to": "snapshot_freshness"
  }),
  term("secret_hygiene", "Secret Hygiene / 密钥安全卫生", {
    "family": "security",
    "level": "basic",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“快照与证据时间”。",
    "page_refs": [
      "knowledge-base"
    ],
    "related_terms": [
      "snapshot_freshness"
    ],
    "redirect_to": "snapshot_freshness"
  }),
  term("cache_freshness_window", "Cache Freshness Window / 缓存新鲜度窗口", {
    "family": "cache",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“快照与证据时间”。",
    "page_refs": [
      "monitoring-overview",
      "knowledge-base"
    ],
    "related_terms": [
      "snapshot_freshness"
    ],
    "redirect_to": "snapshot_freshness"
  })
];

const etfItems = [
  term("cash_flow_etf", "现金流ETF / Cash Flow ETF", {
    "aliases": [
      "159201",
      "现金流ETF"
    ],
    "category": "ashare-etf",
    "family": "cash-flow",
    "importance": "core",
    "summary": "现金流ETF跟踪按自由现金流等规则选股的指数，关注企业赚钱后真正留下的现金。",
    "page_refs": [
      "ashare-etf"
    ],
    "related_terms": [
      "dividend_cashflow",
      "heavy_assets_low_obsolescence",
      "etf_vs_perp_spot"
    ]
  }),
  term("halo_etf", "HALO ETF / HALO 组合", {
    "category": "ashare-etf",
    "family": "sector",
    "importance": "core",
    "summary": "HALO是重资产、低技术淘汰速度的主题观察篮子，本系统用ETF比较相关行业表现。",
    "page_refs": [
      "ashare-etf"
    ],
    "related_terms": [
      "heavy_assets_low_obsolescence",
      "cash_flow_etf",
      "dividend_cashflow"
    ]
  }),
  term("ashare_etf_quote_source", "A股 ETF 行情源", {
    "aliases": [
      "ETF quote source",
      "A股ETF行情",
      "A-share ETF quotes"
    ],
    "category": "ashare-etf",
    "family": "data-source",
    "level": "basic",
    "summary": "ETF报价、净值与参考净值反映不同对象；交易日、时刻和来源决定能否用于当前比较。",
    "page_refs": [
      "ashare-etf",
      "monitoring-overview",
      "knowledge-base"
    ],
    "related_terms": [
      "etf_vs_perp_spot",
      "dividend_cashflow",
      "snapshot_freshness"
    ]
  }),
  term("etf_vs_perp_spot", "ETF vs 永续合约/现货", {
    "aliases": [
      "ETF vs Perp",
      "ETF vs Spot",
      "ETF和永续合约区别"
    ],
    "category": "ashare-etf",
    "family": "instrument",
    "summary": "ETF是基金份额，现货直接持有资产，永续是保证金衍生品，收益和风险机制不同。",
    "page_refs": [
      "ashare-etf",
      "knowledge-base"
    ],
    "related_terms": [
      "ashare_etf_quote_source",
      "spot_swap",
      "funding_rate"
    ]
  }),
  term("dividend_cashflow", "股息现金流", {
    "aliases": [
      "Dividend Cash Flow",
      "分红现金流",
      "红利现金流"
    ],
    "category": "ashare-etf",
    "family": "income",
    "summary": "股息现金流关注企业能否用持续现金创造支持分配，投资回报需把分红与价格一起计算。",
    "page_refs": [
      "ashare-etf"
    ],
    "related_terms": [
      "cash_flow_etf",
      "heavy_assets_low_obsolescence",
      "ashare_etf_quote_source"
    ]
  }),
  term("heavy_assets_low_obsolescence", "重资产低迭代淘汰", {
    "aliases": [
      "重资产",
      "低迭代淘汰",
      "Low Obsolescence"
    ],
    "category": "ashare-etf",
    "family": "sector-logic",
    "summary": "重资产低淘汰强调实体资产寿命和进入壁垒，重点是能否在维护投入后持续创造现金。",
    "page_refs": [
      "ashare-etf"
    ],
    "related_terms": [
      "halo_etf",
      "cash_flow_etf",
      "dividend_cashflow"
    ]
  })
];

const derivativesItems = [
  term("call-wall", "Call Wall", {
    "aliases": [
      "Call 持仓墙",
      "上方 Call 持仓集中区"
    ],
    "category": "btc-derivatives",
    "family": "options-positioning",
    "summary": "Call Wall是所选到期链看涨期权持仓集中的行权价区域，是观察潜在到期与对冲活动的位置。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "put-wall",
      "max-pain",
      "open-interest"
    ]
  }),
  term("put-wall", "Put Wall", {
    "aliases": [
      "Put 持仓墙",
      "下方 Put 持仓集中区"
    ],
    "category": "btc-derivatives",
    "family": "options-positioning",
    "summary": "Put Wall是所选到期链看跌期权持仓集中的行权价区域，用于观察下行保护与到期关注位置。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "call-wall",
      "max-pain",
      "open-interest"
    ]
  }),
  term("max-pain", "Max Pain", {
    "aliases": [
      "最大痛点",
      "理论最小赔付价"
    ],
    "category": "btc-derivatives",
    "family": "options-positioning",
    "summary": "最大痛点是在当前期权OI分布下，使到期内在价值总支付最小的模型结算价。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "call-wall",
      "put-wall",
      "open-interest"
    ]
  }),
  term("constant-maturity", "Constant Maturity", {
    "aliases": [
      "恒定期限",
      "固定剩余期限",
      "60D 期限桶"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "level": "advanced",
    "summary": "恒定期限希望在不同日期比较相近剩余期限；本系统以最近目标的标准到期链近似。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "dte",
      "roll_expiry",
      "iv_term_structure"
    ]
  }),
  term("open-interest", "期权 OI / Options Open Interest", {
    "aliases": [
      "Open Interest / 未平仓合约量",
      "期权持仓",
      "Options OI",
      "Option Open Interest"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "level": "basic",
    "summary": "期权OI是仍未平仓的期权存量，可按到期日、Call/Put及行权价观察风险分布。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "open_interest",
      "call-wall",
      "put-wall",
      "max-pain",
      "open-interest-change"
    ]
  }),
  term("implied-volatility", "IV / 隐含波动率", {
    "aliases": [
      "隐含波动率",
      "IV",
      "implied vol"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "summary": "IV是由期权价格反解的年化波动率参数，反映市场为未来不确定性支付的价格。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "iv_term_structure",
      "vega"
    ]
  }),
  term("dte", "DTE / 距离到期天数", {
    "aliases": [
      "Days to Expiry",
      "剩余天数",
      "到期天数"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "level": "basic",
    "summary": "DTE是当前估值时刻到合约到期的剩余天数，影响时间价值、事件覆盖和对冲敏感度。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "constant-maturity",
      "theta",
      "iv_term_structure"
    ]
  }),
  term("gamma", "Gamma / 凸性", {
    "aliases": [
      "凸性",
      "gamma exposure",
      "GEX"
    ],
    "category": "btc-derivatives",
    "family": "options-greeks",
    "level": "advanced",
    "summary": "Gamma表示标的价格变化时Delta改变的速度，用于理解期权方向敞口为何会加速变化。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "delta",
      "theta",
      "vega"
    ]
  }),
  term("theta", "Theta / 时间衰减", {
    "aliases": [
      "时间衰减",
      "时间损耗",
      "theta decay"
    ],
    "category": "btc-derivatives",
    "family": "options-greeks",
    "summary": "Theta描述在其他条件不变时，时间经过对期权模型价值的局部影响。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "dte",
      "gamma",
      "implied-volatility"
    ]
  }),
  term("vega", "Vega / 波动率敏感度", {
    "aliases": [
      "波动率敏感度",
      "vega"
    ],
    "category": "btc-derivatives",
    "family": "options-greeks",
    "level": "advanced",
    "summary": "Vega衡量IV变化对期权价格的敏感度，解释方向不变时期权为什么仍会涨跌。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "implied-volatility",
      "iv_term_structure",
      "theta"
    ]
  }),
  term("delta", "Delta / 价格敏感度", {
    "aliases": [
      "delta",
      "对冲比率"
    ],
    "category": "btc-derivatives",
    "family": "options-greeks",
    "level": "basic",
    "summary": "Delta表示期权模型价值对标的价格的局部敏感度，常用于衡量方向敞口和挑选合约。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "gamma"
    ]
  }),
  term("contango-backwardation", "Contango / Backwardation：升贴水与期限", {
    "aliases": [
      "Contango / Backwardation / 期限结构",
      "contango",
      "backwardation",
      "期限结构"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "summary": "Contango通常指期货较现货升水或近远月曲线上斜，Backwardation相反；须明确比较的两个价格。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "futures_basis_curve",
      "basis_rate",
      "iv_term_structure"
    ]
  }),
  term("open-interest-change", "OI Change / 持仓量变化", {
    "aliases": [
      "OI 变化",
      "持仓变化",
      "open interest change"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "summary": "OI变化衡量同一持仓集合在两个时点的增减，区分当前规模与新近扩仓或减仓。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "open-interest",
      "call-wall",
      "put-wall"
    ]
  }),
  term("iv-crush", "IV Crush / 隐含波动率暴跌", {
    "aliases": [
      "IV crush",
      "波动率暴跌",
      "事件后 IV 回落"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "summary": "IV Crush是事件不确定性消退后隐含波动率快速下降，可能使期权方向判断正确仍亏损。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "implied-volatility",
      "vega",
      "theta"
    ]
  }),
  term("skew_25d", "25D Skew / 25 Delta 偏度", {
    "aliases": [
      "25 Delta Skew",
      "25D 偏度",
      "风险逆转差",
      "skew"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "summary": "本系统25D Skew为25Delta Put IV减Call IV，衡量下行保护相对上行参与的定价。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "implied-volatility",
      "risk_reversal_25d",
      "delta",
      "delta_band",
      "cross_expiry_fallback"
    ]
  }),
  term("risk_reversal_25d", "25D Risk Reversal", {
    "aliases": [
      "25D RR",
      "Risk Reversal",
      "方向性期权价差"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "level": "advanced",
    "summary": "本系统25D Risk Reversal为Call IV减Put IV，与同样本Skew符号相反。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "skew_25d",
      "delta",
      "iv_term_structure"
    ]
  }),
  term("delta_band", "25D匹配精度", {
    "aliases": [
      "Delta 带（exact_25d / near_25d / outside_band）",
      "Delta Band",
      "25D 命中精度"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "level": "advanced",
    "summary": "Delta匹配精度说明取到的期权与目标25Delta有多接近，帮助判断偏斜是否可比。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "skew_25d",
      "delta",
      "cross_expiry_fallback"
    ]
  }),
  term("cross_expiry_fallback", "跨到期链近似", {
    "aliases": [
      "跨到期日回退 / Cross Expiry Fallback",
      "cross_expiry",
      "delta-source",
      "delta_source"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "level": "advanced",
    "summary": "跨到期近似是在某侧目标合约缺少时，借用另一到期链报价；它混入了期限差异。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "delta_band",
      "constant-maturity",
      "iv_term_structure"
    ]
  }),
  term("series_break", "历史序列断点", {
    "aliases": [
      "期权序列断点 / Series Break",
      "Series Break",
      "序列断开",
      "series_break_reason"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "summary": "序列断点表示到期切换、方法变化或缺少可比数据，前后两段不应直接相连。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "roll_expiry"
    ]
  }),
  term("roll_expiry", "到期链换月", {
    "aliases": [
      "期权到期换月 / Roll Expiry",
      "Roll Expiry",
      "换月",
      "Rollover"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "summary": "换月是观察或持仓从一条到期合约转到另一条，价格差和期限变化需单独处理。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "constant-maturity",
      "series_break"
    ]
  }),
  term("iv_term_structure", "IV 期限结构 / IV Term Structure", {
    "aliases": [
      "IV Term Structure",
      "IV 期限结构",
      "Term Structure"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "summary": "IV期限结构比较不同到期的隐含波动率，展示风险定价集中在近期还是更远时期。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "implied-volatility",
      "contango-backwardation",
      "skew_25d",
      "constant-maturity"
    ]
  }),
  term("oi-concentration", "OI 集中度 / Wall Concentration", {
    "aliases": [
      "集中度",
      "OI 集中度",
      "wall concentration",
      "持仓集中度"
    ],
    "category": "btc-derivatives",
    "family": "options-positioning",
    "summary": "OI集中度表示某行权价或邻域占指定期权持仓集合的比例，观察风险是否聚集。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "call-wall",
      "put-wall",
      "open-interest"
    ]
  }),
  term("protection-cost", "保护成本 / Protection Cost", {
    "aliases": [
      "保护成本",
      "Call 保护成本",
      "Put 保护成本",
      "protection cost",
      "hedge cost"
    ],
    "category": "btc-derivatives",
    "family": "options-pricing",
    "summary": "保护成本将期权权利金换成现价比例，本系统比较25D Call、Put及Call借记价差。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "implied-volatility",
      "debit-spread-cost",
      "put",
      "call",
      "theta"
    ]
  }),
  term("debit-spread-cost", "借记价差成本 / Debit Spread Cost", {
    "aliases": [
      "借记价差",
      "debit spread",
      "有限风险价差",
      "vertical spread cost"
    ],
    "category": "btc-derivatives",
    "family": "options-pricing",
    "summary": "Call借记价差买入较低执行价Call、卖出同到期较高执行价Call，以封顶收益换较低净成本。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "protection-cost",
      "implied-volatility",
      "call",
      "put"
    ]
  }),
  term("funding-zscore", "Funding Z-Score", {
    "aliases": [
      "Funding Z",
      "资金费率 Z 分数",
      "funding zscore"
    ],
    "category": "btc-derivatives",
    "family": "derivatives",
    "summary": "资金费率Z分数表示当前费率离自身历史均值有多少个标准差，用于观察相对异常。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "funding_rate",
      "basis_rate",
      "open-interest"
    ]
  }),
  term("put-call-oi-ratio", "Put/Call OI 比", {
    "aliases": [
      "Put Call OI",
      "PC OI",
      "put/call oi ratio",
      "持仓比"
    ],
    "category": "btc-derivatives",
    "family": "derivatives",
    "level": "basic",
    "summary": "Put/Call OI比值比较所选期权集合的看跌与看涨持仓数量，是存量结构指标。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "put-call-volume-ratio",
      "open-interest",
      "put",
      "call"
    ]
  }),
  term("put-call-volume-ratio", "Put/Call Volume 比", {
    "aliases": [
      "Put Call Volume",
      "PC Volume",
      "put/call volume ratio",
      "成交比"
    ],
    "category": "btc-derivatives",
    "family": "derivatives",
    "level": "basic",
    "summary": "Put/Call成交量比比较同窗两类期权成交数量，观察近期交易活动偏向哪一类。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "put-call-oi-ratio",
      "put",
      "call",
      "cvd"
    ]
  }),
  term("atm-iv", "ATM IV / 平值隐含波动率", {
    "aliases": [
      "ATM IV",
      "平值 IV",
      "at the money IV",
      "atm implied vol"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "summary": "ATM IV是接近平值位置的隐含波动率，常用于比较同资产不同期限的整体波动定价。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "implied-volatility",
      "iv_term_structure",
      "skew_25d",
      "volatility-smile"
    ]
  }),
  term("annualized-basis", "年化 Basis / Annualized Basis", {
    "aliases": [
      "年化基差",
      "annualized basis",
      "annualised basis"
    ],
    "category": "btc-derivatives",
    "family": "derivatives",
    "summary": "年化基差把交割升贴水按剩余时间折算，便于比较不同期限的资金定价。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "basis_rate",
      "contango-backwardation",
      "funding_rate"
    ]
  }),
  term("wall-strength", "Wall 强度 / Magnet Price", {
    "aliases": [
      "Wall 强度",
      "磁吸强度",
      "wall strength",
      "magnet price",
      "magnet effect"
    ],
    "category": "btc-derivatives",
    "family": "options-positioning",
    "summary": "墙位强弱观察持仓是否集中、规模是否显著，以及接近价格时是否真正发生反应。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "call-wall",
      "put-wall",
      "max-pain",
      "oi-concentration"
    ]
  }),
  term("standard-expiry", "Standard Expiry / 标准到期日", {
    "aliases": [
      "标准到期日",
      "月末星期五",
      "季度到期",
      "standard expiration"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "summary": "本系统标准到期日选月末最后一个星期五，并区分季度链，用来集中观察主要期限。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "constant-maturity",
      "roll_expiry",
      "dte"
    ]
  }),
  term("maturity-band", "Maturity Band / 期限桶", {
    "aliases": [
      "期限桶",
      "maturity band",
      "近月",
      "中期",
      "远月",
      "near term",
      "medium term",
      "far term"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "summary": "期限桶将到期风险分为近期、中期和远期，帮助看需求集中在哪个时间范围。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "standard-expiry",
      "dte",
      "constant-maturity",
      "roll_expiry"
    ]
  }),
  term("protection-cost-regime", "保护成本 Regime / Cost Percentile", {
    "aliases": [
      "保护成本偏高",
      "保护成本偏低",
      "cost regime",
      "cost percentile"
    ],
    "category": "btc-derivatives",
    "family": "options-pricing",
    "level": "advanced",
    "summary": "保护成本状态比较当前权利金占现价比例相对自身历史的高低。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "protection-cost",
      "implied-volatility",
      "iv-percentile"
    ]
  }),
  term("iv-state", "IV 状态 / Volatility State", {
    "aliases": [
      "IV state",
      "波动率状态",
      "隐含波动率偏高",
      "隐含波动率偏低",
      "volatility state"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "summary": "IV状态描述当前波动定价相对自身历史和事件背景的高低，而非现货方向。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "implied-volatility",
      "iv-percentile",
      "atm-iv",
      "iv_term_structure"
    ]
  }),
  term("liquidity-status", "期权报价可用性", {
    "aliases": [
      "流动性状态 / Liquidity Status",
      "流动性可用",
      "流动性降级",
      "liquidity status",
      "liquidity state"
    ],
    "category": "btc-derivatives",
    "family": "derivatives",
    "summary": "期权报价可用性评估当前报价质量，关系到显示的IV和保护成本是否有代表性。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "depth_slippage_spread",
      "oi-concentration",
      "atm-iv"
    ]
  }),
  term("hedge-plan-field", "保护方案字段 / Hedge Plan Field", {
    "aliases": [
      "保护方案字段",
      "hedge plan field",
      "hedge plan",
      "建议动作"
    ],
    "category": "btc-derivatives",
    "family": "options-pricing",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“保护成本 / Protection Cost”。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "protection-cost"
    ],
    "redirect_to": "protection-cost"
  }),
  term("strike-surface", "行权价表面 / Strike Surface", {
    "aliases": [
      "Strike Surface",
      "行权价表面",
      "OI 与 IV 表面",
      "strike 切面"
    ],
    "category": "btc-derivatives",
    "family": "options-positioning",
    "level": "advanced",
    "summary": "行权价分布图将同到期Call/Put OI和IV按执行价排列，展示风险集中与两翼定价。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "volatility-smile",
      "call-wall",
      "put-wall",
      "open-interest"
    ]
  }),
  term("volatility-smile", "波动率微笑 / Volatility Smile", {
    "aliases": [
      "vol smile",
      "波动率微笑",
      "IV smile",
      "smile",
      "smile shape"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "level": "advanced",
    "summary": "波动率微笑或偏斜描述同到期不同执行价的IV形状，最低点不保证在ATM。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "skew_25d",
      "atm-iv",
      "implied-volatility",
      "strike-surface"
    ]
  }),
  term("iv-percentile", "IV 百分位 / IV Percentile", {
    "aliases": [
      "IV 百分位",
      "IV Percentile",
      "IV Rank",
      "隐含波动率百分位",
      "iv historical percentile"
    ],
    "category": "btc-derivatives",
    "family": "options-history",
    "summary": "IV百分位表示当前IV在同口径历史样本中的排序位置，衡量相对贵便宜。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "implied-volatility",
      "atm-iv",
      "iv-state",
      "protection-cost-regime"
    ]
  }),
  term("portfolio-type", "组合类型 / Portfolio Type", {
    "aliases": [
      "组合类型",
      "portfolio type",
      "short_grid",
      "long_grid",
      "spot_only",
      "neutral_grid"
    ],
    "category": "btc-derivatives",
    "family": "options-pricing",
    "display_mode": "hidden",
    "summary": "此旧入口已合并至“保护成本 / Protection Cost”。",
    "page_refs": [
      "btc-derivatives"
    ],
    "related_terms": [
      "protection-cost"
    ],
    "redirect_to": "protection-cost"
  }),
  term("futures_oi_distribution", "永续持仓分布", {
    "summary": "永续持仓分布比较已覆盖平台的USD名义OI，观察杠杆风险主要集中在哪些场所。",
    "aliases": [
      "永续持仓分布",
      "USD OI"
    ],
    "related_terms": [
      "open_interest",
      "same_window_comparison"
    ],
    "category": "btc-derivatives",
    "family": "futures",
    "page_refs": [
      "btc-derivatives"
    ]
  }),
  term("futures_basis_curve", "交割期货期限基差", {
    "summary": "交割期货期限基差以真实UTC到期日比较相对现货指数的非年化升贴水。",
    "aliases": [
      "期限基差",
      "交割基差"
    ],
    "related_terms": [
      "basis_rate",
      "annualized-basis"
    ],
    "category": "btc-derivatives",
    "family": "futures",
    "page_refs": [
      "btc-derivatives"
    ]
  }),
  term("realized_volatility", "实现波动率 RV", {
    "summary": "实现波动率RV用已经发生的收益率离散程度描述历史波动，通常按年化展示。",
    "aliases": [
      "RV",
      "实现波动率"
    ],
    "related_terms": [
      "implied-volatility",
      "iv_rv_spread"
    ],
    "category": "btc-derivatives",
    "family": "volatility",
    "page_refs": [
      "btc-derivatives"
    ]
  }),
  term("iv_rv_spread", "IV与RV比较", {
    "summary": "IV与RV比较衡量未来波动定价相对已发生波动的溢价，帮助研究期权贵便宜。",
    "aliases": [
      "IV-RV",
      "波动风险溢价"
    ],
    "related_terms": [
      "implied-volatility",
      "realized_volatility"
    ],
    "category": "btc-derivatives",
    "family": "volatility",
    "page_refs": [
      "btc-derivatives"
    ]
  }),
  term("call", "Call / 看涨期权", {
    "summary": "Call使买方获得按执行价买入或按规则结算上涨价差的权利，买方支付权利金。",
    "aliases": [
      "看涨期权"
    ],
    "related_terms": [
      "put",
      "delta"
    ],
    "category": "btc-derivatives",
    "family": "options",
    "page_refs": [
      "btc-derivatives"
    ]
  }),
  term("put", "Put / 看跌期权", {
    "summary": "Put使买方获得按执行价卖出或按规则结算下跌价差的权利，可用于下行保护。",
    "aliases": [
      "看跌期权"
    ],
    "related_terms": [
      "call",
      "delta"
    ],
    "category": "btc-derivatives",
    "family": "options",
    "page_refs": [
      "btc-derivatives"
    ]
  })
];

export const knowledgeSections = [
  { id: "page-guides", title: "页面使用指南", description: "当前页面的阅读顺序与关键控件。", items: pageGuidesItems },
  { id: "research", title: "研究工作台与证据", description: "市场范围、压缩参与、模型价位与证据时间。", items: researchItems },
  { id: "technical", title: "技术指标与背离观察", description: "趋势、动量、波动和量能；背离单独区分类型与阶段。", items: technicalItems },
  { id: "structure", title: "形态结构", description: "已确认锚点、结构边界及收盘验证。", items: structureItems },
  { id: "alerts", title: "交易条件与配置", description: "触发、失效、目标、建议比例及历史验证。", items: alertItems },
  { id: "macro", title: "宏观与事件", description: "公布、预期、政策与实际价格反应分别阅读。", items: macroItems },
  { id: "quality", title: "链上与样本口径", description: "链上群体、实体活动及历史窗口的观察范围。", items: dataQualityItems },
  { id: "ashare-etf", title: "A股ETF", description: "独立的行业主题、现金流与基金观察。", items: etfItems },
  { id: "btc-derivatives", title: "BTC 衍生品", description: "永续、交割期货与期权的可比口径及定价结构。", items: derivativesItems }
];

export function normalizeKnowledgeQuery(value) {
  return String(value || "")
    .toLowerCase()
    .replace(/[\s\-_/().,:：，、（）]+/g, "")
    .trim();
}

const lookup = new Map();
const itemsById = new Map(knowledgeSections.flatMap((section) => section.items).map((item) => [item.id, item]));

function canonicalItem(item) {
  const visited = new Set();
  while (item?.redirect_to && !visited.has(item.id)) {
    visited.add(item.id);
    item = itemsById.get(item.redirect_to);
  }
  return item && item.display_mode !== "hidden" ? item : null;
}

function register(item, value) {
  const key = normalizeKnowledgeQuery(value);
  if (key && !lookup.has(key)) lookup.set(key, item);
}

for (const section of knowledgeSections) {
  for (const item of section.items) {
    register(item, item.id);
    register(item, item.term);
    for (const alias of item.aliases || []) register(item, alias);
  }
}

export function findKnowledgeTerm(termName) {
  // Stable IDs are case-sensitive and resolve before punctuation normalization:
  // open_interest (futures) and open-interest (options) are distinct old anchors.
  const exact = itemsById.get(String(termName || "").trim());
  if (exact) return canonicalItem(exact);
  const normalized = normalizeKnowledgeQuery(termName);
  if (!normalized) return null;
  if (lookup.has(normalized)) return canonicalItem(lookup.get(normalized));
  // Legacy tooltips sometimes pass a short label. Only an unambiguous prefix
  // of a label/alias may resolve; arbitrary substrings and generic tags must not.
  if (normalized.length < 3) return null;
  const matches = new Map();
  for (const [key, item] of lookup) {
    if (key.startsWith(normalized)) {
      const target = canonicalItem(item);
      if (target) matches.set(target.id, target);
    }
  }
  return matches.size === 1 ? [...matches.values()][0] : null;
}

export function searchKnowledge(query, filters = {}) {
  const normalized = normalizeKnowledgeQuery(query);
  return knowledgeSections.flatMap((section) =>
    section.items.filter((item) => {
      if (item.display_mode === "hidden") return false;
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
        .map(normalizeKnowledgeQuery)
        .some((value) => value.includes(normalized));
    }),
  );
}
