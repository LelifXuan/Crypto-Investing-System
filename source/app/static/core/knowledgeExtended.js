// Reviewed article bodies; loaded only by pages/knowledge.js. Metadata and aliases live in knowledge.js.
export const knowledgeNotes = {
  "ohlcv": {
    "definition": "K线记录一个周期的开、高、低、收和成交量，展示价格推进与回撤的结果。",
    "how_to_use": "先确认标的、市场、UTC周期和量的单位，再将实体、影线与前一根及关键边界比较，使用已闭合K线核对结构。",
    "example": "4H从100开到108最高，最后收101，和同样最高108但收107的推进保持程度不同；还需比较成交和所在位置。",
    "formula": "",
    "risk_note": "OHLC不记录同一根内高低发生顺序，单根K线也无法还原全部主动买卖。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "实体描述开收差，影线描述期间被触及但未保持的价格；收盘靠近高点与长上影回落，反映不同的阶段性买卖结果。"
  },
  "timeframe": {
    "definition": "周期决定一根K线覆盖的时间；较大级别提供背景，较小级别呈现回调与执行细节。",
    "how_to_use": "先指定交易主周期，再选触发周期；本系统扫描周线用日线、日线用4H、4H用1H执行，背景方向与执行条件分开。",
    "example": "日线多、4H空时，右侧日线多单可等待4H站回关键LH并复测；顺4H做空则应关注前方日线支撑和剩余下行空间。",
    "formula": "",
    "risk_note": "周期冲突并非必有利润空间；结构止损太远、目标太近或成本过高时，仍可能没有合适机会。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "同一段4H下跌可能只是日线上涨中的回撤。区分层级，才能明确交易是在追短线空、尝试大级别支撑，还是等待小级别转强。"
  },
  "sma": {
    "definition": "SMA是最近N根收盘价的等权平均，用来平滑价格并观察趋势斜率。",
    "how_to_use": "一起看均线斜率、收盘位置和短长均线关系；同周期下再比较SMA与EMA，不把均线当作实际持仓成本。",
    "example": "价格回落到仍上行的SMA30后守住并重回近期高点，可研究顺势回调；SMA30横走时同样触线的意义较弱。",
    "formula": "SMA(N)=ΣClose/N。",
    "risk_note": "最老数据移出窗口也会改变SMA，金叉可能出现在一段涨幅之后。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "价格持续高于上行均线，表示近期交易水平抬高；横走均线附近反复穿越，更接近双向整理。长窗口更平滑，也更滞后。",
    "references": [
      {
        "title": "Fidelity：技术指标手册",
        "url": "https://www.fidelity.com/learning-center/trading-investing/technical-analysis"
      }
    ]
  },
  "ema": {
    "definition": "EMA给近期收盘更高权重，用均线方向、排列和价格位置观察趋势。",
    "how_to_use": "EMA30>EMA60>EMA90为多头排列，反向为空头排列；继续看斜率、间距和收盘相对位置，区分均线发散与均线纠缠。",
    "example": "EMA30>EMA60>EMA90但收盘在EMA30下方，表示偏多排列中的回撤；若4H转空而日线仍多，应各按自身关键位管理。",
    "formula": "EMA(t)=α×Close(t)+(1−α)×EMA(t−1)，α=2/(N+1)。",
    "risk_note": "多条EMA仍来自同一价格序列，不能按条数累加为独立确认。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "近期价格对EMA影响较大，因而比同窗口SMA更快响应，也更容易受震荡干扰。均线排列是趋势积累的结果，回撤可先发生在排列改变之前。",
    "references": [
      {
        "title": "Fidelity：EMA定义与用法",
        "url": "https://www.fidelity.com/learning-center/trading-investing/technical-analysis/technical-indicator-guide/ema"
      }
    ]
  },
  "vegas_channel": {
    "definition": "本系统VEGAS用EMA144/169快轨、EMA576/676慢轨和EMA12判定线观察趋势层级。",
    "how_to_use": "先看价格在快慢轨哪一侧，再分别看EMA12 上穿、EMA12 下穿、通道金叉、通道死叉、通道斜率及回踩保持。",
    "example": "收盘站上快轨但仍在慢轨下方，可理解为较弱位置中的反弹；连续收盘站上两轨并回踩保持，才具备更完整的转强关系。",
    "formula": "快轨：EMA144/169；慢轨：EMA576/676；判定线：EMA12。",
    "risk_note": "EMA与VEGAS共享价格输入；慢轨需要较长历史，未成熟轨道不参与解释。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "两条接近长度的EMA构成价格带，帮助看清价格穿越的是短期趋势区域还是更长周期区域。快慢轨分离与重叠，对应不同的趋势清晰度。"
  },
  "vwap": {
    "definition": "VWAP按成交量加权价格；本系统滚动VWAP50/100描述最近窗口的成交重心。",
    "how_to_use": "比较价格、VWAP50/100的斜率与排列，结合回踩反应；明确使用滚动窗口，还是从交易日或事件锚点累积。",
    "example": "VWAP50高于VWAP100并同时上行，价格回踩VWAP50守住，和价格已跌破两条VWAP，属于不同的趋势位置。",
    "formula": "TP=(H+L+C)/3；VWAP(N)=Σ(TP×Volume)/ΣVolume。",
    "risk_note": "K线典型价加权只是成交重心近似；1%缓冲、0.5%间距等是策略参数，不是VWAP通用法则。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "成交量大的K线权重更高，因此VWAP能突出较多交易发生的位置；价格持续位于抬升的成交重心上方，和跌回重心下方，呈现不同的承接关系。"
  },
  "rsi": {
    "definition": "RSI用平滑上涨与下跌幅度的比例衡量动量，常见范围为0至100。",
    "how_to_use": "以50观察动量中轴，以70/30作常见参考，再看回调时是否守住原强弱区域、以及与同级别价格锚点是否背离。",
    "example": "上升趋势中RSI从75回落至50附近后再抬升，比只因曾超过70就做空，更贴近顺势回调的观察逻辑。",
    "formula": "RSI=100−100/(1+RS)；RS=平滑涨幅/平滑跌幅。",
    "risk_note": "70/30不是强制反转点；RSI反映价格变化，不是资金净流量。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "RSI抬高表示近期涨幅相对跌幅增强。强趋势中高位可以持续，区间中极值更可能伴随均值回归，因此先判环境再读超买超卖。",
    "references": [
      {
        "title": "Fidelity：RSI定义与用法",
        "url": "https://www.fidelity.com/learning-center/trading-investing/technical-analysis/technical-indicator-guide/rsi"
      }
    ]
  },
  "macd": {
    "definition": "MACD用快慢EMA差值观察趋势动量，DIF、信号线和柱值分别提供位置与加减速信息。",
    "how_to_use": "先看DIF相对零轴，再看交叉、柱值扩缩及价格高低点；把零轴同侧的回调与跨零轴的变化区分。",
    "example": "DIF仍为正但柱值转负，表示上涨动量放缓；价格若仍保持HL，就还没有仅凭柱值确认的下降结构。",
    "formula": "DIF=EMA12−EMA26；Signal=EMA9(DIF)；Histogram=DIF−Signal。",
    "risk_note": "本系统Histogram=DIF−Signal；有的软件乘2，跨软件比较须统一口径。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "DIF在零轴上方表示快EMA高于慢EMA；柱值收缩只表示两线差距缩小，趋势减速可以早于方向反转。",
    "references": [
      {
        "title": "Fidelity：MACD定义与用法",
        "url": "https://www.fidelity.com/learning-center/trading-investing/technical-analysis/technical-indicator-guide/macd"
      }
    ]
  },
  "bollinger_bands": {
    "definition": "布林带以均值和标准差描绘相对高低价与波动范围，常用20期、2倍标准差。",
    "how_to_use": "先看中轨斜率与带宽，再看价格是否沿轨、突破后保持或重新回带；压缩后方向由实际脱离一侧判断。",
    "example": "上轨持续抬升、价格沿上轨且带宽放大，更像趋势推进；中轨横走、触上轨后回落则更像区间反应。",
    "formula": "中轨=SMA20；上下轨=中轨±2×标准差。",
    "risk_note": "上下轨不是保证有效的支撑阻力，价格收益也不服从固定正态分布覆盖。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "带宽随离散程度扩张或收缩；趋势中价格可以沿轨运行，整理中触轨后的回归更常被关注。位置和波动必须同时观察。",
    "references": [
      {
        "title": "John Bollinger：布林带、%B与带宽规则",
        "url": "https://www.bollingerbands.com/bollinger-band-rules"
      }
    ]
  },
  "percent_b": {
    "definition": "%B将收盘相对布林上下轨的位置标准化，0在下轨、0.5在中间、1在上轨。",
    "how_to_use": "与带宽和趋势同看；大于1表示收盘在上轨外，小于0在下轨外，再检查后续保持或收回。",
    "example": "%B=0.9、带宽1%与%B=0.9、带宽10%，都靠近上轨，但实际价格波动尺度差十倍。",
    "formula": "%B=(Close−Lower)/(Upper−Lower)；上下轨重合时不可计算。",
    "risk_note": "越轨不是自动反向信号；上下轨重合时分母为零，不输出有效比值。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "标准化后可比较不同价格水平的相对位置，但它只说明靠近哪一轨，不包含轨道究竟多宽的信息。",
    "references": [
      {
        "title": "John Bollinger：布林带、%B与带宽规则",
        "url": "https://www.bollingerbands.com/bollinger-band-rules"
      }
    ]
  },
  "bollinger_bandwidth": {
    "definition": "布林带宽度衡量上下轨间距相对中轨的比例，用来观察波动压缩与扩张。",
    "how_to_use": "与同资产、同周期历史范围或分位比较，再看脱离方向、成交参与及持续性；不同资产的绝对宽度不直接比较。",
    "example": "某资产带宽从历史低位2%扩大至5%，同时收盘跌出下沿，是向下扩张；仅宽度由2%升3%还不足以确定方向。",
    "formula": "Bandwidth=(Upper−Lower)/Middle；百分数展示时乘100。",
    "risk_note": "历史均值倍数不是百分位；短样本低位也可能只是覆盖范围不足。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "带宽降低表示窗口价格更集中；从低位扩张表示运动幅度增加。扩张既可向上也可向下，带宽自身没有方向。",
    "references": [
      {
        "title": "John Bollinger：布林带、%B与带宽规则",
        "url": "https://www.bollingerbands.com/bollinger-band-rules"
      }
    ]
  },
  "atr": {
    "definition": "ATR平滑包含跳空的真实波幅，给出该周期正常波动的大致价格尺度。",
    "how_to_use": "看ATR及其相对历史变化，再比较入场到结构失效位的距离；采用ATR缓冲时需注明参数和执行规则。",
    "example": "入场100、结构失效99而4H ATR为4，1单位距离小于近期正常波幅，需要核对该边界是否适合所选交易级别。",
    "formula": "TR=max(H−L,abs(H−前收),abs(L−前收))；ATR为TR的Wilder平滑。",
    "risk_note": "ATR是历史平均，不是最大可能损失；消息冲击可远超它。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "波动越大，紧贴价格的固定止损越容易被正常摆动触及。ATR能帮助比较结构边界距离与噪声尺度，方向仍由价格结构提供。",
    "references": [
      {
        "title": "Fidelity：ATR定义与用法",
        "url": "https://www.fidelity.com/learning-center/trading-investing/technical-analysis/technical-indicator-guide/atr"
      }
    ]
  },
  "natr": {
    "definition": "NATR把ATR除以收盘价，便于比较不同价格资产的相对波动。",
    "how_to_use": "统一K线周期、ATR窗口和计算方法后比较，再将相对波动与机会的目标、失效距离对照。",
    "example": "ATR均为100时，价格1000的NATR为10%，价格10000的为1%；同样2%的止损对两者宽松程度不同。",
    "formula": "NATR=100×ATR/Close。",
    "risk_note": "NATR不是未来波动上限，也不能替代跳空和流动性评估。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "同样100美元的绝对波动，对1000美元和10000美元资产的意义不同；百分比消除价格量级差异。",
    "references": [
      {
        "title": "Fidelity：技术指标手册",
        "url": "https://www.fidelity.com/learning-center/trading-investing/technical-analysis"
      }
    ]
  },
  "adx": {
    "definition": "ADX衡量方向运动的强度，+DI与−DI提供上行和下行运动的相对关系。",
    "how_to_use": "将ADX斜率与DI优势、价格结构一起读；20/25是常见经验参考，具体规则以当前指标口径为准。",
    "example": "ADX上升且−DI高于+DI，配合LH/LL，支持下降运动增强；ADX从高位回落首先说明减速，而非已转多。",
    "formula": "ADX由平滑方向运动指标DX计算；常见20/25参考值不是统一入场阈值。",
    "risk_note": "ADX存在平滑滞后，低值后的上升也可能出现在假突破中。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "方向运动集中到一侧时ADX通常增强；强度变弱可表示趋势放缓或进入整理，但ADX本身不区分多空。",
    "references": [
      {
        "title": "Fidelity：ADX与趋势强度",
        "url": "https://www.fidelity.com/viewpoints/active-investor/average-directional-index-ADX"
      }
    ]
  },
  "kdj": {
    "definition": "KDJ根据收盘在近期高低区间的位置计算短期动量，J放大K与D的偏离。",
    "how_to_use": "看K/D交叉发生的位置、原趋势及价格边界，J用于提示短时加减速；不要把J当作被锁在0至100的数。",
    "example": "上涨中J由110回落到80，表示短期动量降温；若价格仍守住同级别HL，不能仅凭回落判为趋势反转。",
    "formula": "RSV=100×(Close−窗口最低)/(窗口最高−窗口最低)；J=3K−2D。",
    "risk_note": "平滑方法和初始值因实现不同而异，极值在强趋势中可持续。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "收盘持续接近区间上端使随机指标偏高，反映近期推进有力；震荡环境的高低位回归与趋势环境的钝化应分开理解。"
  },
  "cci": {
    "definition": "CCI衡量典型价格偏离自身均值的程度，以平均绝对偏差标准化。",
    "how_to_use": "先看趋势，再看±100附近的穿越及持续性；结合结构判断是在新一轮推进还是区间极端位置。",
    "example": "CCI持续高于100且价格不断形成HH/HL，可以是强势延续；高位回落并伴HL收盘失守时，转弱证据才增多。",
    "formula": "TP=(H+L+C)/3；CCI=(TP−SMA(TP))/(0.015×平均绝对偏差)。",
    "risk_note": "±100不是上下限，CCI极值也不直接对应固定超买卖概率。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "正向大偏离表示价格高于近期均衡，负向则相反；趋势推进可维持显著偏离，回到零轴附近表示偏离收敛。",
    "references": [
      {
        "title": "Fidelity：技术指标手册",
        "url": "https://www.fidelity.com/learning-center/trading-investing/technical-analysis"
      }
    ]
  },
  "obv": {
    "definition": "OBV按相邻收盘涨跌对整根成交量加减累计，观察成交参与是否伴随价格推进。",
    "how_to_use": "在同来源、同周期和固定累计范围比较OBV斜率与价格摆动，再用真实主动成交或结构验证补充。",
    "example": "收盘只涨0.1%而该根量很大，OBV仍会加上全部成交量；这能说明量价权重变化，却不能说全部都是主动买入。",
    "formula": "收盘上涨加V、下跌减V、持平不变。",
    "risk_note": "绝对值依赖累计起点；OBV不区分主动买卖，也不等于链上吸筹。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "价格缓慢上涨而上涨K线占据较多量时，OBV可先抬升；若价格创新高、OBV未跟上，可提示本窗口的量能推动弱于前一段。",
    "references": [
      {
        "title": "Fidelity：OBV的累计规则与量价观察",
        "url": "https://www.fidelity.com/learning-center/trading-investing/technical-analysis/technical-indicator-guide/OBV"
      }
    ]
  },
  "volume_surge_ratio": {
    "definition": "成交量放大倍数比较当前完整K线成交量与历史均量，衡量参与是否异常活跃。",
    "how_to_use": "先核对量或成交额、市场和闭合状态，再同时看放量倍数、价格位移及收盘位置。",
    "example": "突破时量为20期均量的2倍且收在高位，与同样放量但长上影收回区间，对突破保持给出不同线索。",
    "formula": "成交量监控指标用当前量/最近20根均量（含当前根）；研究成交额用当前额/此前20根均额（不含当前根）。两者不可直接混用。",
    "risk_note": "基准是否包含当前根会改变倍数；未结束4H的局部成交量不与完整4H直接判缩量。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "结构突破伴更多参与，通常比低量越位更值得跟踪；边界附近放量但价格停滞，也可能是双向换手或吸收。"
  },
  "divergence": {
    "definition": "背离比较同一对价格锚点与指标锚点，观察价格推进和动量、量能是否一致。",
    "how_to_use": "固定资产、市场、周期及同一对价格锚点，先识别普通或隐藏背离，再看锚点确认、验证位与失效位。",
    "example": "价格创新低而RSI低点抬高是减速线索；随后收盘越过局部反弹高点，才增加反转被价格验证的证据。",
    "formula": "价格与指标必须来自同标的、市场、周期及对应锚点。",
    "risk_note": "背离可连续出现；趋势尚未破坏时，提前反向仍承受原趋势继续推进的风险。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "普通背离提示新高或新低的推动减弱，隐藏背离提示趋势回调中的延续可能；二者都是路径线索，后续价格是否破坏结构更关键。"
  },
  "breakout": {
    "definition": "突破是价格越过既有结构边界；本系统以对应周期收盘核验，后续再观察保持。",
    "how_to_use": "检查原边界是否有效、越位收盘和参与度，再对照下一次复测、前方目标和失败后的退出条件。",
    "example": "4H收盘越过100至102，之后回踩100并收103，可分别记录突破与复测保持；只有最高价103、收98则仍属越位收回。",
    "formula": "",
    "risk_note": "突破后距离目标过近，即使方向正确也可能没有合适盈亏比。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "边界外的止损与追单可推动新一段运动；若没有后续承接或压制，价格也可能回到旧区，因此突破与复测是不同阶段。"
  },
  "market_structure": {
    "definition": "市场结构用摆动高低点和边界，描述趋势、回调与整理所处的层级。",
    "how_to_use": "先确定周线、日线背景，再在4H标出最近有效HL或LH；按既有规则核对收盘破坏、复测和后续高低点。",
    "example": "日线保持更高低点而4H形成LH/LL，可分别研究短线顺跌、回到日线支撑的左侧承接，以及4H空头结构破坏后的右侧多单条件。",
    "formula": "",
    "risk_note": "周期冲突提供不同情景，不保证有可成交、盈亏比合适的机会。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "上升趋势表现为买方愿意在更高价格承接，下降趋势则是反弹持续受压。不同级别嵌套，因此大周期上涨可以容纳小周期下跌。"
  },
  "swing_high_low": {
    "definition": "摆动高低点是价格从推进转为回撤的局部转折，用来建立结构与风险边界。",
    "how_to_use": "比较同一层级的转折，标明出现时间和右侧确认时间；最近候选点在确认前保持可变。",
    "example": "日线关键低点为90，4H回调低点为100；跌破100可破坏4H反弹，而日线90尚未被破坏，二者不应混为同一止损边界。",
    "formula": "",
    "risk_note": "只有事后右侧K线完成才能确认的点，不能当作低点当根已知的入场依据。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "已确认的摆动低点记录买方上一次成功承接的位置，高点记录卖方曾压制推进的位置；这些位置失守会改变原来的供需假设。"
  },
  "pivot_fractal": {
    "definition": "枢轴或分形按相邻K线的高低关系识别局部转折，是结构检测的锚点方法。",
    "how_to_use": "核对采用的左右窗口、锚点价格和确认时刻；先区分算法锚点，再看多个锚点是否组成可用结构。",
    "example": "某低点需左右各两根确认，右侧第二根结束后才成为固定锚点；在此前出现更低价格时，候选点可能继续移动。",
    "formula": "",
    "risk_note": "不同软件的Pivot还可能指前日高低收计算的枢轴价位，检索时须区分。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "左右邻点比较可过滤单根噪声；确认根数越多，通常越偏向较大摆动，同时引入更长确认延迟。"
  },
  "hh_hl_lh_ll": {
    "definition": "HH/HL是更高高点和更高低点，LH/LL是更低高点和更低低点，用来描述摆动序列。",
    "how_to_use": "高点对高点、低点对低点，固定周期和摆动尺度，重点追踪最近一次受保护的低点或高点。",
    "example": "高点100升110、低点90升95是HH/HL；之后低点跌至92虽破坏95，却仍高于90，应继续分清内部与外部结构。",
    "formula": "",
    "risk_note": "不同尺度选点可能得到不同序列；不能将1H的LH直接当作日线趋势反转。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "HH与HL配合体现上升中的推进及承接抬高；LH与LL配合体现下降中的反弹受压及低点下移。单个新高或新低只构成其中一部分。"
  },
  "bos_choch": {
    "definition": "BOS描述顺原趋势的结构突破，CHOCH描述反方向越过关键摆动后出现的角色变化。",
    "how_to_use": "先明确趋势与关键锚点，再检查对应级别收盘、突破后的回踩，以及是否开始形成反向HL或LH。",
    "example": "4H下降中关键LH为105，收盘站上105是转强线索；回踩守住并形成更高低点后，右侧做多条件比单根越位更完整。",
    "formula": "",
    "risk_note": "BOS/CHOCH在不同流派中选点不同，本系统按现有锚点和收盘规则解释。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "顺势新高或新低延续原来的供需关系；反向越过受保护高低点，则使原趋势首次遭到挑战，后续需要新的摆动序列验证。"
  },
  "support_resistance": {
    "definition": "支撑与阻力是历史成交和价格反应形成的供需区域，用来规划测试、突破和失效。",
    "how_to_use": "优先观察与当前级别匹配、反应明确的区域，结合收盘、量能和测试次数；把区域宽度与正常波幅一起考虑。",
    "example": "阻力100被收盘突破，后续回踩99.5至100.5获得承接，体现阻力转支撑；连续收回98则说明转换未保持。",
    "formula": "",
    "risk_note": "反复测试既可能验证边界，也可能消耗挂单；触及次数多不自动代表更牢固。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "前低附近可能有承接和空头止盈，前高附近可能有供应和多头止盈；价格被市场接受到另一侧后，区域角色可能互换。"
  },
  "retest": {
    "definition": "回踩或反抽复测是在突破之后，价格重新测试原边界并观察能否保持新角色。",
    "how_to_use": "按本系统规则用后续另一根K线核对覆盖关键位及收盘保持；上涨看原阻力转支撑，下跌看原支撑转阻力。",
    "example": "4H收盘从98突破100至102，下一根最低100、收盘103，可记录回踩保持；突破当根长下影不等同于后续复测。",
    "formula": "",
    "risk_note": "强趋势可能不给复测，等待复测会错过部分走势，但不应事后降低触发标准。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "突破时追单、止损和平仓可能短暂推价；复测检验边界另一侧是否出现持续承接或压制。"
  },
  "liquidity_sweep": {
    "definition": "流动性清扫形态指价格越过明显高低点后收回，可用于观察突破失败和短时流动性需求。",
    "how_to_use": "看越位幅度、对应周期收盘、后续高低点与实际成交；清扫后仍需新的触发或结构验证。",
    "example": "前低100被扫到98，4H收回102，下一次回踩不破98并站上局部反弹高点，可进一步研究反向机会。",
    "formula": "",
    "risk_note": "K线只能确认越位收回，无法单凭形状证明庄家意图或强平规模。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "显眼边界附近常聚集止损和突破单，价格越位后若新增成交无法继续推动，反向承接可能使价格回到原区域。"
  },
  "range_consolidation": {
    "definition": "区间整理是价格在可识别的上下边界反复成交，体现阶段性的双向均衡。",
    "how_to_use": "先标出实际反应形成的上下沿，再区分边界反向、突破跟随和突破后复测三类条件，查看区间是否逐渐收窄。",
    "example": "价格在100至110反复往返，105处追单到任一边界仅5；100附近若有明确承接，风险边界与目标空间更容易比较。",
    "formula": "",
    "risk_note": "历史区间会被新供需打破；图表坐标范围或随意最高最低值不等于有效整理区。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "上沿供应、下沿承接抑制单边推进；区间中部离两侧都近，通常更难得到清楚的失效边界和收益空间。"
  },
  "acceptance_rejection": {
    "definition": "接受表示价格在新区持续成交，拒绝表示越位后迅速回到旧区，二者描述市场对新价格的反应。",
    "how_to_use": "综合多个收盘、停留时间、成交重心和复测结果；本系统的具体确认仍依所属结构规则。",
    "example": "阻力100突破后，两根4H保持102附近且回踩守住，是接受线索；冲到103却收回98是拒绝线索。",
    "formula": "",
    "risk_note": "观察根数不是全市场通用阈值；流动性稀薄时的短暂停留代表性较低。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "单次触价只需少量订单；持续收盘和成交重心移入新区，意味着更多交易在新价格完成，突破基础更扎实。"
  },
  "volume_profile": {
    "definition": "成交量轮廓按价格分桶，描述成交密集区、POC及价值区VAH/VAL；本系统用K线估算，不是逐笔成交重建。",
    "how_to_use": "固定时间窗口和桶宽，先辨明逐笔分布还是K线估算，再看POC及价值区是否迁移，比较价格在价值区内、外及重新进入时的反应。",
    "example": "价格上破旧价值区后，新的POC也上移并回踩守住旧VAH，比只有价格瞬时刺穿更支持均衡区上移。",
    "formula": "POC为成交最多的价格桶；VAH/VAL按所选价值区覆盖比例和聚合方法确定。",
    "risk_note": "本系统K线估算轮廓不同于逐笔成交重建，也不是所有投资者的真实持仓成本。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "真实逐价成交的密集区表示该窗口内较多交易在此完成，可能形成再交易的均衡区。本系统估算用于定位候选区域，还要以实际价格承接与后续成交核验，不能从估算直接认定筹码成本。"
  },
  "regime": {
    "definition": "市场状态区分趋势、区间与过渡，帮助选择适合当前环境的交易条件。",
    "how_to_use": "用结构序列、均线斜率、ADX和区间保持情况交叉观察，再选择顺势回调、边界反向或等待转折的情景。",
    "example": "ADX上升且连续HH/HL时，RSI高位可属于趋势延续；均线横走、上下沿反复收回时，边界反应更值得关注。",
    "formula": "",
    "risk_note": "状态转变常滞后且存在混合阶段，标签不会替代具体触发与退出计划。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "趋势中价格可能长期贴着强势一侧推进，区间中则更常回到中部；同一超买或突破信号在这两种环境中的含义不同。"
  },
  "signal_to_trade_pipeline": {
    "definition": "交易机会把趋势背景、入场触发、失效边界、退出目标与成本放在同一计划中比较。",
    "how_to_use": "先从矩阵找候选，再核对市场、交易周期、具体价位和配置口径；某环节缺少时保留该缺口。",
    "example": "日线偏多、4H仍在下跌，可预设重新站上4H关键LH的多头情景；在触发前，背景偏多与已经可以执行是两件事。",
    "formula": "",
    "risk_note": "系统展示研究条件，由用户在交易所决定是否下单；方向一致也不保证有合适机会。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "方向判断只回答偏向哪边；触发决定何时参与，失效限定假设何时终止，目标和成本决定剩余空间是否值得承担风险。"
  },
  "chip_structure": {
    "definition": "筹码结构是对交易密集区、持有成本和供需行为的解释，用来观察潜在承接与抛压。",
    "how_to_use": "先看价格与成交分布，再用CVD、同窗OI、费率或实际链上成本补充，最后由边界突破或失守验证。",
    "example": "区间下沿出现连续主动卖出但低点抬高、POC上移，支持承接改善；若随后放量跌出下沿，则原吸收假设需撤回。",
    "formula": "",
    "risk_note": "价格成交推断不等于真实账户持仓分布，不能据此识别某个主力的完整意图。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "高量窄幅显示大量交易被对手盘吸收；若卖出持续而价格不再走低、成交重心上移，可加强吸收假设。反向组合则更接近供应压制。"
  },
  "evidence_quality": {
    "definition": "证据范围与独立性帮助判断一个解释获得了哪些不同来源的支持。",
    "how_to_use": "先列清价格、成交、持仓和定价各自说明什么，再核对观察时间；发生矛盾时查原因和层级，而非靠多数票覆盖。",
    "example": "EMA与VEGAS同向说明趋势表达一致；同时出现现货主动买入、结构突破并回踩保持，才补充了参与和价格行为的验证。",
    "formula": "",
    "risk_note": "不同维度不等于统计独立：价格、OI、费率和期权可能共同响应同一事件，不能把各项概率直接相乘。证据分数不是经过历史校准的胜率；来源缺失与市场真实中性须分开。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "均线、MACD和RSI都来自价格，彼此一致可描述同一趋势；独立的成交、持仓、期权报价与基本面变化，才增加不同维度的信息。"
  },
  "entry_trigger": {
    "definition": "入场触发是预先写清的可核验条件，用来把候选情景变成一次具体参与时点。",
    "how_to_use": "核对价位、周期、收盘或触价方式、有效期，并确认到失效位和目标仍有空间；触发之后不追补已经消失的原盈亏比。",
    "example": "计划4H收盘站上105后，回踩105保持才参与；盘中冲到106但收104时，收盘触发还未满足。",
    "formula": "",
    "risk_note": "触发提高规则清晰度，不消除跳空、滑点或后续假突破。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "固定触发能避免价格每动一次就改理由，也能明确等待价格本身证明什么，例如突破、复测或回撤承接。"
  },
  "observe_only": {
    "definition": "仅观察表示当前有值得跟踪的市场线索，但还没有满足完整参与条件。",
    "how_to_use": "查看尚待核验的价格、结构或退出条件，保留已有方向线索；来源尚无数据时则按数据缺口处理。",
    "example": "日线支撑附近出现底背离，但4H关键LH尚未被站上，可观察该价位；突破并按计划复测后再重估参与条件。",
    "formula": "",
    "risk_note": "仅观察既不等于看空，也不表示市场没有其他策略机会。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "把观察与执行分开，可避免仅凭方向、背离或单项异常就承担风险；等待期间应有明确下一步，而非无限延后解释。"
  },
  "wait_confirmation": {
    "definition": "等待确认表示一个候选情景已有明确验证条件，但价格尚未完成该条件。",
    "how_to_use": "明确等待哪一根收盘、哪一价位或哪次后续复测；满足、失效或超出有效期后结束原等待。",
    "example": "4H盘中站上阻力100时仍在等待；收盘102完成第一步，若计划还要求回踩，则继续等独立的后续复测。",
    "formula": "",
    "risk_note": "不能在价格未达标时临时改成更短周期，制造已确认的结论。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "把未闭合的变化与已完成事实分开，可以减少影线越位和临时反弹带来的误判，代价是更晚参与或错过部分行情。"
  },
  "funding_rate": {
    "definition": "资金费率是永续多空之间的周期支付，正值通常多付空，负值通常空付多。",
    "how_to_use": "比较实际结算周期、预估与已结算费率，再结合价格、OI和现货参与；持有跨过结算时点时核对对应合约规则。",
    "example": "价格上涨、OI扩张且正费率远高于自身历史，提示杠杆多头成本上升；若价格停滞并出现主动卖压，才增加拥挤回撤的线索。",
    "formula": "资金费用约为持仓名义金额×对应结算费率，具体以交易所合约规则为准。",
    "risk_note": "高正费率不是自动做空信号，0.01%每小时与每8小时不能按裸数比较。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "它通过持有成本约束永续偏离现货。持续高正费率可提示做多需求昂贵或拥挤，但趋势强时成本可长期维持。",
    "references": [
      {
        "title": "OKX：资金费用机制",
        "url": "https://www.okx.com/en-gb/help/funding-fee-mechanism-eea"
      }
    ]
  },
  "basis_rate": {
    "definition": "基差率衡量合约相对同刻现货或指数的升贴水，交割期货和永续分别解释。",
    "how_to_use": "固定来源和参考价，比较基差、剩余期限及变化；观察是价格推进同时升水扩大，还是压力下贴水加深。",
    "example": "30天交割基差1%与180天基差1%，前者按时间折算更高；远月升水不能只据此断言新增杠杆多头拥挤。",
    "formula": "基差率=(合约价格−参考现货指数)/参考现货指数。",
    "risk_note": "现金套利还承担融资、保证金、交易所和执行风险；期限升水不是无风险收益。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "交割基差受融资成本、借币、持仓需求和到期收敛影响；永续没有固定到期，主要结合资金费机制看偏离。"
  },
  "mark_price": {
    "definition": "标记价是交易所为风控和未实现盈亏估值构建的参考价，与最新成交价不同。",
    "how_to_use": "比较标记价、指数和最新价，确认订单触发价类型及强平参考；结构收盘另外按研究市场K线核验。",
    "example": "最新成交瞬时跌到95、标记价仍99，按最新价触发的止损与按标记价触发的止损可能有不同结果。",
    "formula": "",
    "risk_note": "标记价不是保证可成交价格，也不保证市场剧烈波动时免于强平。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "单笔异常成交可能偏离市场，标记价机制尝试降低插针对风控估值的影响；但强平和止损是否触发仍取决于具体订单与交易所规则。"
  },
  "index_price": {
    "definition": "指数价按交易所规则聚合现货报价，为衍生品提供相对稳定的标的参考。",
    "how_to_use": "先核对对应资产和成分口径，再与同一时刻合约、标记价比较，关注持续偏离而非瞬间微差。",
    "example": "某合约100.5、其指数100，基差为0.5%；若换用另一个交易所99.8的指数，计算结果也会改变。",
    "formula": "",
    "risk_note": "指数不一定含所有市场，也不是可以按该价一次成交的订单簿。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "多市场聚合可降低单一场所异常报价的影响，并用于观察合约升贴水；权重、异常过滤和成分市场会影响读数。"
  },
  "price_deviation": {
    "definition": "价格偏离衡量最新成交相对标记价或指数价的差异，用于发现异常成交和持续溢价。",
    "how_to_use": "先写清参考价与时刻，比较偏离幅度、持续性、价差与成交；核对订单实际采用的触发价格。",
    "example": "最新价101、指数100为1%溢价；若只维持一笔成交且快速回归，和多根K线伴高费率维持升水，含义不同。",
    "formula": "偏离率=(成交价−参考价)/参考价。",
    "risk_note": "偏离不保证立即回归；不同计价币和指数口径可能制造伪价差。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "短时偏离可能来自薄弱深度或大单冲击；持续偏离更需要看合约需求、费率和套利资金是否能使价格回归。"
  },
  "open_interest": {
    "definition": "期货/永续OI是未平仓合约存量；每份合约同时有多空两方，USD金额还含价格估值影响。",
    "how_to_use": "先对齐产品、单位和窗口，再看价格与合约数量变化；价升仓升、价升仓降、价跌仓升、价跌仓降分别列为扩仓或平仓线索。",
    "example": "BTC数量OI不变而BTC涨10%，USD名义OI也可涨10%；若合约数量确实下降且价格上涨，才更接近平仓回补驱动的观察。",
    "formula": "相同线性单位下，USD名义OI≈本币OI×价格；反向合约按各自合约乘数换算。",
    "risk_note": "新增合约无法单靠OI分辨主动多空，须结合成交和基差；金额增加不等于同额现金净流入。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "OI增加表示未平仓规模扩张，减少表示合约被平掉。配合价格和主动成交，可研究扩仓推进、空头回补或多头去杠杆。",
    "references": [
      {
        "title": "Deribit：合约摘要、持仓与计量单位",
        "url": "https://docs.deribit.com/api-reference/market-data/public-get_book_summary_by_currency"
      }
    ]
  },
  "cvd": {
    "definition": "CVD累计主动买量减主动卖量，观察哪一侧更急于成交以及价格是否被推动。",
    "how_to_use": "固定交易所、SPOT或SWAP、累计起点和窗口，比较CVD斜率、价格位移与结构边界。",
    "example": "价格在100附近横盘、CVD持续下降却不创新低，随后上破区间，可加强卖压被吸收的解释。",
    "formula": "CVD=累计Σ(主动买量−主动卖量)。",
    "risk_note": "最近500条成交只代表该样本；CVD不是全市场资金流，累计起点和成交方向分类都会影响结果。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "主动买单吃卖价、主动卖单吃买价；CVD上升而价格不涨，可提示买盘遇到供给，CVD下降而价格不跌可提示卖压被承接。"
  },
  "depth_slippage_spread": {
    "definition": "价差、深度与滑点共同描述进出成本：买卖报价间隔、可成交数量及实际均价偏移。",
    "how_to_use": "先看最优买卖价差，再看目标数量内的可见深度和估算均价；边界附近的大墙须观察是否真实成交后仍保持。",
    "example": "卖一100.1、买一100看似只差0.1，但若卖盘到101才够完成订单，实际买入滑点会明显大于盘口价差。",
    "formula": "bps为万分之一；10bps=0.1%。",
    "risk_note": "静态订单簿只是一刻的挂单，估算滑点不保证真实成交结果。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "价差窄但近价挂单很少时，大单仍可能扫过多档；可见挂单还会撤销，因此流动性要用报价、成交和订单规模一起判断。"
  },
  "stop_loss": {
    "definition": "止损是在交易假设失效或风险到达上限时退出，执行方式必须在参与前明确。",
    "how_to_use": "本系统4H及以上结构按对应周期实体收盘核验；若另设交易所硬止损，核对触发价类型、订单形式和异常波动时的退出方式。",
    "example": "结构支撑100，4H最低98收102，结构尚未收盘失效；已挂99硬止损的订单仍可能在盘中触发。",
    "formula": "",
    "risk_note": "止损价不是保证成交价，跳空、深度不足和系统中断可能扩大实际损失。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "止损把一次判断错误与持续持有分开。结构收盘退出过滤影线，但会承担等待期间的更大波动；硬止损更及时，也可能被短时清扫触发。"
  },
  "take_profit": {
    "definition": "止盈把潜在收益转为退出计划，可采用结构目标、分批退出或跟随趋势。",
    "how_to_use": "对照入场、第一目标、后续目标与当前阻力支撑，明确部分退出后的剩余仓位规则；未提供退出条件时保留缺口。",
    "example": "入场100、第一目标110、第二目标120，计划在110减一部分并跟踪剩余结构，与全部持有到120是不同的盈亏路径。",
    "formula": "",
    "risk_note": "目标到价不等于全部成交，图上最高点也不是已实现利润。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "前高低点和成交密集区可能使推进受阻；提前规划能减少价格到目标后才临时追求更高收益的摇摆。"
  },
  "position_sizing": {
    "definition": "建议配置比例指投入本金或合约保证金占总资产的比例，本系统单个机会建议上限20%。",
    "how_to_use": "区分现货本金与合约保证金，自行结合已有敞口决定实际投入；系统不读取实时账户，不代替交易所的余额和风险核对。",
    "example": "总资产10万元、配置10%是1万元本金或保证金；合约使用5倍杠杆时，名义敞口可为5万元，价格反向2%的损失约1000元，未含成本。",
    "formula": "配置比例≠名义仓位比例≠止损亏损比例；线性近似损失=名义敞口×反向价格变化。",
    "risk_note": "20%是本系统的配置上限，不是最优比例或最大止损亏损；多机会可能暴露于同一市场风险。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "比例控制一次机会占用多少资本；合约杠杆放大名义敞口，止损距离决定价格波动会消耗多少资本，三者需要分开。"
  },
  "liquidation_distance": {
    "definition": "强平距离表示标记价离强平边界还有多远，反映保证金缓冲而非计划止损。",
    "how_to_use": "在交易所核对实际强平参考、维持保证金和保证金模式，再比较止损与强平哪个先被触及。",
    "example": "同样投入10%资产作保证金，2倍和10倍杠杆承受的价格波动不同；不能因为投入比例相同就称风险相同。",
    "formula": "",
    "risk_note": "本系统不接入账户，无法给出真实强平价；不要用简单的1/杠杆替代交易所计算。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "杠杆越高，同样保证金支撑的名义敞口越大，通常越容易触及维持保证金约束；全仓模式还受其他仓位和账户资金影响。"
  },
  "invalidation_level": {
    "definition": "失效位是原交易或结构假设不再成立的价格边界，要连同级别和确认方式读取。",
    "how_to_use": "提前标明哪一结构被保护、按触价还是对应周期收盘失效；新信息改变边界时保留原计划，不向不利方向随意放宽。",
    "example": "做多依赖4H的HL=100，4H收盘98说明该承接失守；日线更远的低点90仍在，不会自动使原4H交易继续有效。",
    "formula": "",
    "risk_note": "结构失效位和订单止损不一定重合；等待收盘需承担期间波动。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "上升假设依赖某个HL继续获得承接，下降假设依赖某个LH继续压制；边界破坏使原入场理由需要结束或重估。"
  },
  "risk_reward_ratio": {
    "definition": "风险收益比比较计划目标距离与止损距离，衡量这次参与的潜在收益空间。",
    "how_to_use": "分别计算各目标的毛比值和成本影响，再结合实际触发、流动性和退出方式；高倍数并不说明目标更容易实现。",
    "example": "多单100入场、95止损、115目标，毛RR为3；追到110才入场、仍用95和115，比值降为1/3。",
    "formula": "多单RR=(目标−入场)/(入场−止损)；空单反向计算。",
    "risk_note": "盈亏比不是胜率，极远目标可以制造很高的纸面比值；跳空和成本使实际结果偏离。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "相同方向在不同入场价上的空间不同；价格越接近目标而远离止损，即使方向没变，交易条件也可能变差。"
  },
  "cpi": {
    "definition": "CPI衡量消费篮子价格变化；核心CPI剔除食品和能源，用于补充观察较持续的价格压力。",
    "how_to_use": "分开看总体与核心、环比与同比，核对统计月和季调；结合分项持续性、2年期收益率、美元及风险资产实际反应。",
    "example": "总体同比因能源降温而下行，核心服务环比却高于预期，不能只读同比下降就认定政策明显转松。",
    "formula": "",
    "risk_note": "同比受基数影响，核心并不等于剔除所有波动；CPI超预期也不保证每类资产立即同向反应。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "通胀持续高于预期可能抬高政策利率路径和实际融资成本；通胀降温则可降低紧缩压力。市场首先交易与预期的差异，也会区分能源冲击和更持续的服务价格。",
    "references": [
      {
        "title": "BLS：消费者价格指数口径与常见问题",
        "url": "https://www.bls.gov/cpi/questions-and-answers.htm"
      }
    ]
  },
  "nfp": {
    "definition": "非农就业新增反映美国非农机构岗位变化，是判断增长、工资压力和政策路径的重要月度读数。",
    "how_to_use": "一起看新增、前值修订、工资、工时、失业率和参与率，再用短端利率及市场反应判断增长与政策哪条线占主导。",
    "example": "当月新增高于预期，但前两月合计大幅下修、工时减少时，就业动能未必像标题数字那样强。",
    "formula": "",
    "risk_note": "岗位来自机构调查，失业率来自住户调查，统计对象不同且数据会修订。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "就业稳健通常支持收入和需求，也可能延后降息；就业突然转弱可强化宽松预期，却同时带来衰退和盈利担忧。",
    "references": [
      {
        "title": "BLS：就业报告与两类调查",
        "url": "https://www.bls.gov/news.release/empsit.htm"
      }
    ]
  },
  "fomc": {
    "definition": "FOMC通过政策利率、资产负债表与前瞻指引影响美元融资条件和市场的利率预期。",
    "how_to_use": "依次看利率决定、声明、经济预测或点阵图、记者会，再比较短端与长端收益率、美元和资产价格的不同阶段反应。",
    "example": "市场已预期降息25bp，实际如期落地但指引减少后续降息，仍可能推高短端收益率，不能只按降息两字判利多。",
    "formula": "",
    "risk_note": "点阵图是委员条件性预测，不是承诺；记者会可使最初的价格反应逆转。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "资产价格会提前计入路径。实际决定与已定价路径之间的差异，比单次加息或降息的字面方向更能解释当日重新定价。",
    "references": [
      {
        "title": "美联储：经济预测与政策路径的条件性",
        "url": "https://www.federalreserve.gov/monetarypolicy/fomc_projectionsfaqs.htm"
      }
    ]
  },
  "dxy": {
    "definition": "DXY衡量美元对六种主要货币的强弱，欧元权重较大，用于观察美元汇率环境。",
    "how_to_use": "区分利差推动、避险需求和欧元自身变化，再对照实际利率、信用与黄金、BTC；必要时比较更广义美元指数。",
    "example": "DXY上升、信用利差扩大、风险资产下跌，更接近避险或融资收紧组合；DXY与美股同时走强，可能体现不同的增长背景。",
    "formula": "",
    "risk_note": "DXY不是美元资金总量，也不覆盖人民币等全部重要货币；与BTC的相关性会变化。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "美元走强可提高非美元投资者购买美元计价资产的成本，并与全球美元融资压力共振；但美元也可能因美国相对增长较强而上涨。",
    "references": [
      {
        "title": "ICE：美元指数成分与计算",
        "url": "https://www.theice.com/publicdocs/futures_us/ICE_Dollar_Index_FAQ.pdf"
      }
    ]
  },
  "us10y": {
    "definition": "美国10年期国债收益率是长期名义利率基准，影响长期融资和资产现金流折现。",
    "how_to_use": "同时看2年期、TIPS实际收益率与通胀补偿，分辨政策、增长和期限供需，再观察资产是否已吸收变化。",
    "example": "10年名义收益率升30bp而通胀补偿降10bp，近似对应实际收益率升40bp，比只看名义利率更能说明折现压力。",
    "formula": "",
    "risk_note": "收益率与债券价格反向；单一利率水平不是所有资产的统一牛熊线。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "长期名义利率可从预期短端利率路径和期限溢价理解，也可通过实际收益率与通胀补偿拆解。若上升主要由实际利率推动，通常加重长久期资产估值压力；若由增长改善推动，影响可能不同。",
    "references": [
      {
        "title": "美联储：预期短端利率与期限溢价分解",
        "url": "https://www.federalreserve.gov/data/three-factor-nominal-term-structure-model.htm"
      }
    ]
  },
  "us2y": {
    "definition": "美国2年期国债收益率对未来数季政策利率路径较敏感，常用于观察政策预期重定价。",
    "how_to_use": "观察事件前后变化及其持续性，和10年期、美元、增长数据一起读，避免仅凭一天大幅下降认定风险资产必涨。",
    "example": "2年期快速下行、信用利差同时扩大，可能是衰退或风险事件推动的降息预期；与通胀温和回落下的宽松背景不同。",
    "formula": "",
    "risk_note": "2年收益率不是当前政策利率本身，也受到风险溢价与市场供需影响。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "就业、通胀或央行指引改变时，短端会调整对未来利率的预期；它与长端的相对变化还能帮助区分宽松预期和期限压力。",
    "references": [
      {
        "title": "旧金山联储：两年期收益率与预期政策路径",
        "url": "https://www.frbsf.org/research-and-insights/data-and-indicators/treasury-yield-premiums/"
      }
    ]
  },
  "ten_two_spread": {
    "definition": "10Y−2Y利差描述收益率曲线陡峭程度，负值为倒挂，变化需拆分长短端来源。",
    "how_to_use": "先读长短端各自涨跌，区分短端下降主导的牛陡与长端上升主导的熊陡，再结合就业、信用和政策阶段解释。",
    "example": "2年期降50bp、10年期降20bp会变陡30bp；2年不变、10年升30bp也变陡30bp，但两者的融资和资产含义不同。",
    "formula": "利差=US10Y−US2Y；统一使用百分点或基点。",
    "risk_note": "倒挂是中期环境线索，不能精准计时衰退或市场顶部。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "倒挂常反映近端利率高、市场预计后续放缓；曲线重新变陡可能来自短端因降息预期下降，也可能来自长端通胀或期限溢价上升。"
  },
  "real_yield": {
    "definition": "实际收益率反映扣除通胀补偿后的利率，常用TIPS收益率观察实际折现和持有机会成本。",
    "how_to_use": "将同期限名义收益率与盈亏平衡通胀率拆开，结合美元及价格本身确认当前由哪一因素主导。",
    "example": "名义4%、通胀补偿2.5%，简化实际利率约1.5%；若名义不变而通胀补偿升0.5个百分点，实际利率近似下降。",
    "formula": "近似关系：名义收益率≈实际收益率+通胀补偿。",
    "risk_note": "市场通胀补偿含风险和流动性溢价，不是纯粹的未来CPI预测；名义减当前同比也不等于TIPS收益率。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "实际收益率上升通常提高持有无利息黄金的机会成本，并降低远期现金流的折现价值；下降则通常减轻这两类压力。储备需求、增长预期或风险溢价变化仍可能使资产价格阶段性偏离这一关系。",
    "references": [
      {
        "title": "芝加哥联储：黄金价格的驱动因素",
        "url": "https://www.chicagofed.org/publications/chicago-fed-letter/2021/464"
      }
    ]
  },
  "vix": {
    "definition": "VIX由标普500期权推导未来30天预期波动率，并以年化百分数表示。",
    "how_to_use": "看绝对水平、上升速度和事件背景，再对照股指、信用及BTC自身波动；冲高后回落可提示恐慌定价降温。",
    "example": "VIX=20并不表示标普未来30天要跌20%；按平方根时间近似，对应30天标准差约20%×√(30/365)=5.7%。",
    "formula": "",
    "risk_note": "近似幅度不是最大跌幅或保证概率区间，VIX也不是BTC的波动率。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "保护需求上升往往推高期权价格和隐含波动；VIX因此有助于观察股票风险定价及波动压力，而非直接提供涨跌方向。",
    "references": [
      {
        "title": "Cboe：VIX方法说明",
        "url": "https://cdn.cboe.com/resources/vix/VIX_Methodology.pdf"
      }
    ]
  },
  "hy_oas": {
    "definition": "高收益债OAS衡量相对基准利率、扣除嵌入期权影响后的信用利差。",
    "how_to_use": "比较同指数的水平与变化速度，结合国债利率、违约背景、股市及金融条件，看压力是否从一类资产扩散。",
    "example": "国债收益率下降但高收益债利差快速扩大，说明避险利率走低并未等比例改善低评级企业的融资条件。",
    "formula": "",
    "risk_note": "利差不是实际违约概率，指数行业构成和流动性也会改变读数。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "利差扩大表示市场要求更多补偿以承担违约、流动性等风险，企业融资条件趋紧；持续收窄则通常体现风险承受意愿改善。"
  },
  "financial_conditions": {
    "definition": "金融条件综合利率、信用、杠杆和市场价格，观察融资是否相对容易。",
    "how_to_use": "先查所用指数正负含义和构成，再看变化是否由利率、信用或价格驱动；芝加哥联储NFCI正值表示比平均更紧。",
    "example": "政策利率暂未下降，但信用利差收窄、股价上涨、融资利率回落，金融条件仍可能先行放松。",
    "formula": "",
    "risk_note": "不同指数刻度不统一，且包含市场价格时会与股价同源，不能再当作完全独立确认。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "较低融资成本、较窄信用利差及较好的市场流动性通常支持投资和风险承担；收紧则可能压低估值、放大去杠杆。",
    "references": [
      {
        "title": "芝加哥联储：NFCI与ANFCI",
        "url": "https://www.chicagofed.org/research/data/nfci/current-data"
      }
    ]
  },
  "tga": {
    "definition": "TGA是美国财政部在美联储的现金账户，收税、发债和支出改变其余额。",
    "how_to_use": "联合看TGA、准备金、ON RRP、发债与税期，而非把单一账户增减等同于风险资产流入流出。",
    "example": "财政补库使TGA增加100，同时货币基金从ON RRP转向国库券、ON RRP减少100，对准备金的影响就不同于银行存款直接转入TGA。",
    "formula": "",
    "risk_note": "这是资产负债表传导，不意味着每一美元最终买入股票或BTC。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "其他条件不变时，资金进入TGA会抽走银行体系准备金，财政支出则将资金重新付回私人部门；若发债资金来自ON RRP，准备金影响可被抵消。",
    "references": [
      {
        "title": "美联储：准备金利率、TGA与利率控制",
        "url": "https://www.federalreserve.gov/monetarypolicy/iorb-faqs.htm"
      }
    ]
  },
  "on_rrp": {
    "definition": "ON RRP是美联储隔夜逆回购工具，为合格机构提供有抵押的隔夜现金停放选择。",
    "how_to_use": "比较工具利率与国库券、回购市场利率，再与准备金、TGA及财政融资一起看现金停放位置。",
    "example": "国库券收益更有吸引力时，货币基金可从ON RRP转去买券；余额下降但未产生同额股票或BTC买盘。",
    "formula": "",
    "risk_note": "低余额并不自动等于流动性危机，仍需看准备金和短端融资利差。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "它为非银行机构提供政策利率体系中的投资选项。余额下降常意味着资金转向国库券或其他货币市场资产，不一定是风险偏好上升。",
    "references": [
      {
        "title": "纽约联储：货币政策实施与融资工具",
        "url": "https://www.newyorkfed.org/markets/domestic-market-operations/monetary-policy-implementation"
      }
    ]
  },
  "ism_pmi": {
    "definition": "ISM PMI是企业活动扩散指数，制造业与服务业分别调查，50为该调查扩张收缩分界。",
    "how_to_use": "先看总指数、相对预期及前期趋势，再拆新订单、价格和就业，结合所在行业与其他实际数据。",
    "example": "总指数从47升49仍在收缩区，只是收缩速度减缓；若价格分项同时上升，不能把全部变化简化为宽松利多。",
    "formula": "",
    "risk_note": "扩散指数不是产出增长率，49不表示产出下降1%。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "新订单和生产可提示需求与增长方向，价格分项反映投入成本压力，就业分项描述用工变化；增长和通胀线索可能不一致。",
    "references": [
      {
        "title": "ISM：制造业PMI调查与扩散指数说明",
        "url": "https://www.ismworld.org/supply-management-news-and-reports/reports/ism-pmi-reports/pmi/september/"
      }
    ]
  },
  "unemployment_rate": {
    "definition": "失业率是失业且符合求职条件的人占劳动力的比例，用于观察劳动力闲置。",
    "how_to_use": "连同参与率、就业人口比、失业人数和非农岗位一起看，再判断就业放缓对增长与政策的双重影响。",
    "example": "失业率从4.0%降3.9%，但参与率也下降时，未必表示岗位需求增强；更多人重返求职也可能短暂抬高失业率。",
    "formula": "",
    "risk_note": "住户调查与机构岗位调查口径不同，单月波动和修订都需考虑。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "上升可能来自失业增加，也可能来自更多人进入劳动力但尚未就业；下降也可能由退出劳动力造成，需要拆分分母变化。",
    "references": [
      {
        "title": "BLS：就业报告与两类调查",
        "url": "https://www.bls.gov/news.release/empsit.htm"
      }
    ]
  },
  "average_hourly_earnings": {
    "definition": "平均时薪衡量美国非农私营部门每小时平均工资，提供工资压力和收入线索。",
    "how_to_use": "分开看环比、同比、工时和就业构成，并与生产率、服务价格和市场预期对照。",
    "example": "低薪岗位大量减少可使平均时薪上升，即使留下的员工没有加薪；若工时同时减少，周收入增长也可能弱于时薪。",
    "formula": "",
    "risk_note": "名义工资增长扣除价格上涨后才接近购买力变化；时薪并非完整劳动报酬。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "工资增长可支持消费，也影响劳动密集服务业成本；但平均数受行业和人员构成影响，不能等同于每个人的加薪幅度。",
    "references": [
      {
        "title": "BLS：就业报告与两类调查",
        "url": "https://www.bls.gov/news.release/empsit.htm"
      }
    ]
  },
  "risk_on_off": {
    "definition": "风险偏好描述投资者在收益与安全之间的倾向，可从多类资产的共同变化观察。",
    "how_to_use": "对照股票、信用利差、美元、国债和黄金，先识别增长改善、通胀冲击还是流动性挤兑，再看BTC自身结构。",
    "example": "股票下跌、信用利差扩大、美元走强，和黄金也被短时卖出的组合，更需要排查现金需求，而非只用黄金涨跌定义避险。",
    "formula": "",
    "risk_note": "各市场可能因自身事件分化，风险偏好不是对所有资产同时生效的固定开关。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "风险承受意愿改善时，股票、信用和高波动资产往往受益；现金紧缺时，去杠杆可能使多类资产同时被卖出，包括平时视为避险的资产。",
    "references": [
      {
        "title": "英格兰银行：2020年从避险到现金挤兑",
        "url": "https://www.bankofengland.co.uk/speech/2021/may/jon-hall-building-financial-market-resilience"
      }
    ]
  },
  "gold": {
    "definition": "黄金是全球高流动性的保值资产，常用于长期抗通胀、保护购买力和分散信用风险；危机中也可能先遭抛售、再恢复避险需求。",
    "how_to_use": "长期观察购买力、货币信用和配置需求；中期比较实际利率、美元及央行或ETF需求。市场崩盘时先查美元融资和被迫卖出压力，再看压力是否缓解、实际利率是否回落，以及黄金是否止跌并收复关键结构。",
    "example": "2020年3月，黄金在广泛资产变现中一度下跌，世界黄金协会记录了投资者出售黄金满足保证金需求的情况；随后在央行支持等背景下，金价于月内反弹。该案例说明高流动性与短期下跌可以并存，也提供了观察压力缓解后转强的路径。",
    "formula": "",
    "risk_note": "抗通胀更偏长期购买力，而非每次CPI超预期都上涨；先跌后涨是一种有历史依据的危机路径，不是每次崩盘必然重演。实物零售的价差和变现条件也不同于机构现货市场。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "机构现货、期货和黄金ETF形成广泛的交易渠道，较容易变现既是配置优势，也使黄金可能在现金挤兑时被卖出补保证金。自有实物黄金不依赖发行人偿债，又不产生利息；实际利率回落通常降低持有机会成本，货币购买力担忧与储备需求也会影响价格。",
    "references": [
      {
        "title": "世界黄金协会：黄金市场的流动性与变现渠道",
        "url": "https://www.gold.org/goldhub/research/relevance-of-gold-as-a-strategic-asset/liquidity"
      },
      {
        "title": "世界黄金协会：黄金与长期通胀对冲",
        "url": "https://www.gold.org/goldhub/research/beyond-cpi-gold-as-a-strategic-inflation-hedge"
      },
      {
        "title": "世界黄金协会：2020年一季度投资需求与3月抛售反弹",
        "url": "https://www.gold.org/goldhub/research/gold-demand-trends/gold-demand-trends-q1-2020/14847"
      },
      {
        "title": "芝加哥联储：黄金价格的驱动因素",
        "url": "https://www.chicagofed.org/publications/chicago-fed-letter/2021/464"
      }
    ]
  },
  "fed_balance_sheet_operations": {
    "definition": "美联储资产负债表操作改变证券、贷款与准备金供给，QE、QT和临时融资的传导不同。",
    "how_to_use": "拆分国债、MBS、贷款及到期再投资，再看准备金、TGA、ON RRP和融资利率是否配合。",
    "example": "危机中银行借用贴现窗口使总资产增加，与央行主动买入长期国债的目的、期限影响和后续退出方式不同。",
    "formula": "",
    "risk_note": "总资产增加不保证风险资产马上上涨；政策反应也可能说明原有压力加剧。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "购买证券通常增加准备金并压低部分期限风险溢价；缩表减少持有规模。临时贷款也会扩表，却主要缓解融资压力，不能仅看总量就认定政策重新宽松。",
    "references": [
      {
        "title": "美联储：充裕准备金框架",
        "url": "https://www.federalreserve.gov/econres/notes/feds-notes/implementing-monetary-policy-in-an-ample-reserves-regime-the-basics-note-1-of-3-20200701.html"
      }
    ]
  },
  "iorb_corridor": {
    "definition": "IORB与ON RRP等管理利率共同引导短端市场利率，是充裕准备金框架的核心工具。",
    "how_to_use": "比较EFFR、IORB、ON RRP利率、政策目标区间与SOFR，观察利差是否持续异常扩张，而非只看某条利率绝对值。",
    "example": "准备金充裕时EFFR可以略低于IORB；若回购利率持续上冲且融资工具使用增加，才需要进一步排查资金压力。",
    "formula": "利差以基点比较；1个百分点=100bp。",
    "risk_note": "充裕准备金框架不能简单画成所有利率都被两条线硬锁住的传统走廊。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "银行可在准备金上获得IORB，合格非银行机构可使用ON RRP；机构准入与套利摩擦使EFFR可以略低于IORB，并非所有参与者共享硬下限。",
    "references": [
      {
        "title": "美联储：准备金利率、TGA与利率控制",
        "url": "https://www.federalreserve.gov/monetarypolicy/iorb-faqs.htm"
      }
    ]
  },
  "net_liquidity": {
    "definition": "净流动性是以央行与财政账户构造的市场代理，用来观察美元资金背景，并非官方统一资金流指标。",
    "how_to_use": "注明输入的单位与时间，和准备金、融资利率、信用一起读；先区分总资产代理与直接观察银行准备金。",
    "example": "将已经受TGA变化影响的准备金再减一次TGA，会把影响重复计算；总资产减TGA和ON RRP只是另一种代理表达。",
    "formula": "常见代理=Fed总资产−TGA−ON RRP；不是准备金−TGA−ON RRP。",
    "risk_note": "代理不等于流入加密市场的现金，不能用固定相关式直接推算BTC价格。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "Fed资产扩张、财政现金释放或ON RRP回落，可能使可配置资金条件改善；但负债重分配、融资来源和银行需求决定实际传导。",
    "references": [
      {
        "title": "美联储：充裕准备金框架",
        "url": "https://www.federalreserve.gov/econres/notes/feds-notes/implementing-monetary-policy-in-an-ample-reserves-regime-the-basics-note-1-of-3-20200701.html"
      }
    ]
  },
  "standing_repo_facility": {
    "definition": "常备回购工具与贴现窗口为合格机构提供有抵押融资，分别服务不同融资渠道。",
    "how_to_use": "区分SRF和贴现窗口，再看使用是否持续、规模是否异常，以及SOFR、准备金和信用压力是否同步变化。",
    "example": "季末短暂使用SRF而回购利差很快恢复，与多周持续借款且融资利差扩大，是不同程度的资金压力。",
    "formula": "",
    "risk_note": "单次非零使用不是银行危机证明；工具扩容也不自动构成风险资产买入信号。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "资金短缺时，机构可用合格资产换取现金，缓解被迫出售资产；工具使用还受月季末结算、准入和使用成本影响。",
    "references": [
      {
        "title": "纽约联储：货币政策实施与融资工具",
        "url": "https://www.newyorkfed.org/markets/domestic-market-operations/monetary-policy-implementation"
      }
    ]
  },
  "volatility_compression": {
    "definition": "波动率压缩是价格振幅相对自身历史收窄；它帮助寻找盘整后的扩张窗口。",
    "how_to_use": "对照7/14/28日振幅、布林带宽和历史分位，再看持续时间、成交及上下边界；释放后检查收盘是否保持在区间外。",
    "example": "某资产两周振幅收至自身历史低位，随后4H放量收在上沿外且回踩守住，才出现向上释放的具体条件。",
    "formula": "振幅比例、相对均值倍数与历史百分位是不同量；本系统按各指标实际口径展示。",
    "risk_note": "盘整可继续延长，也可能先假突破；低波动本身不确定突破时间或上涨方向。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "报价逐渐集中、单次波动变小，表示当前供需暂时接近平衡；新订单打破平衡时，价格可能从窄幅转向扩张。压缩描述蓄势环境，方向由边界被哪一侧持续突破来区分。"
  },
  "lookback": {
    "definition": "回看窗口规定观察纳入多久的历史，决定看到的是局部波动还是更完整的趋势。",
    "how_to_use": "切换60/120/240/480根时，确认只是图表缩放还是重定义计算段；观察近期形态是否嵌套于更长的有效结构。",
    "example": "图上显示120根4H，并不表示EMA676只能用120根计算；长通道可能起于240根之前，而近期小通道只覆盖数十根。",
    "formula": "",
    "risk_note": "缩短窗口会遗漏旧锚点，扩大窗口也不会自动让局部结构失效。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "短窗口更敏感，长窗口能容纳更大级别结构；统计参考分布也会随窗口改变，屏幕可见范围和指标计算历史应分开。"
  },
  "immature_indicator": {
    "definition": "指标未成熟表示历史不足以按所选窗口形成可比较的数值，不代表市场值为零。",
    "how_to_use": "保留已经成熟的指标，查看缺少的是历史长度还是来源；比较快慢轨时，慢轨未成熟就暂不解释两轨关系。",
    "example": "只有350根历史时，可解释已有短均线，但不能将缺少的EMA676填0，再据此称价格在慢轨上方。",
    "formula": "",
    "risk_note": "达到最少根数也不保证初始值影响已完全消失，应保留实际计算口径。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "长周期均线和平滑指标依赖更长输入；少量数据强行代入，会使斜率、排列或分位看似明确却缺乏同口径基础。"
  },
  "mvrv": {
    "definition": "MVRV比较市场市值与实现市值，描述币相对链上最后移动成本的总体估值位置。",
    "how_to_use": "结合历史位置、趋势、长期与短期群体及实际花费行为，用于周期背景，再由价格结构确定参与条件。",
    "example": "MVRV=2表示市场市值约为实现市值两倍；这揭示成本偏离，不表示价格必然回落50%或应该立即做空。",
    "formula": "MVRV=Market Cap/Realized Cap。",
    "risk_note": "链上移动并不都是真实换手，遗失币和托管转移会影响成本代理；历史极值不可当作永恒阈值。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "高于1表示市价高于实现成本代理，潜在浮盈和获利了结动机增加；低于1说明相当部分币处于成本压力区，但需求仍可能继续走弱。",
    "references": [
      {
        "title": "Glassnode：MVRV定义与成本估值",
        "url": "https://docs.glassnode.com/further-information/metric-guides/mvrv/mvrv-ratio"
      }
    ]
  },
  "sth_mvrv": {
    "definition": "STH-MVRV衡量短期持币群体市值相对其实现成本，常用于观察近期持有者的盈亏压力。",
    "how_to_use": "核对提供商的币龄边界和实际来源，将1附近视为成本观察区，再看价格、花费与交易所主动成交反应。",
    "example": "STH-MVRV从0.9恢复到1附近，说明该群体接近成本；若随后价格收复结构、卖压减轻，比只触及1更能支持改善。",
    "formula": "STH-MVRV=短期群体市场价值/短期群体实现价值。",
    "risk_note": "常见短期划分为币龄少于155天，但按提供商定义；不是所有交易者的真实盈亏平衡价。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "近期持有者对价格更敏感，回到成本附近时可能选择保本卖出或继续承接；是否守住成本，能补充趋势回调中的行为解释。",
    "references": [
      {
        "title": "Glassnode：长期与短期持有者成本比较",
        "url": "https://s3.coinmarketcap.com/uploads/CMC-Glassnode-On-Chain-Analytics-Issue-One.pdf"
      }
    ]
  },
  "lth_mvrv": {
    "definition": "LTH-MVRV观察长期持币群体相对实现成本的估值，用来理解长期浮盈与潜在分配。",
    "how_to_use": "与STH-MVRV分开读取，观察高浮盈是否伴长期供给减少、老币转移或交易所流向变化。",
    "example": "长期群体大幅浮盈、短期群体浮亏可同时存在；若老币活动增加但价格仍被承接，也不能只凭浮盈认定顶部完成。",
    "formula": "LTH-MVRV=长期群体市场价值/长期群体实现价值，币龄边界按来源定义。",
    "risk_note": "币龄迁移会改变群体构成，指标变化不全来自当天价格；币的群体不等于已识别的个人账户。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "长期持有者成本通常较低，大幅浮盈可能增加分配动机；是否真的出售，还需看老币花费、供给和市场承接。",
    "references": [
      {
        "title": "Glassnode：长期与短期持有者成本比较",
        "url": "https://s3.coinmarketcap.com/uploads/CMC-Glassnode-On-Chain-Analytics-Issue-One.pdf"
      }
    ]
  },
  "exchange_net_position_change": {
    "definition": "交易所净余额变化描述已标注交易所地址持币的增减，可用于观察潜在交易供给。",
    "how_to_use": "看净变化、绝对流入流出、地址覆盖和内部调拨，再配合现货主动卖压、供给事件及结构。",
    "example": "大额转入后CVD下降且价格失守支撑，比单独一笔转账更支持可售供给形成压力；转入本身也可能只是补保证金。",
    "formula": "先区分当期净流入与滚动净余额变化，两者观察时间和口径不一定相同。",
    "risk_note": "交易所内部转账、标签更新和未覆盖地址会改变统计；不能将转入直接累加为已售筹码。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "转入可能提高可售或可作保证金的筹码，转出可能代表自托管、托管重分配或持有意愿；真正价格压力还取决于是否成交及承接。",
    "references": [
      {
        "title": "Glassnode：交易所地址与覆盖边界",
        "url": "https://docs.glassnode.com/further-information/exchange-data-transparency-notice"
      }
    ]
  },
  "active_addresses": {
    "definition": "活跃地址统计一定期间参与链上活动的地址，用来观察网络使用而非直接统计用户。",
    "how_to_use": "核对链、发送或接收地址定义与统计周期，再和费用、转账量、实体活动及价格比较是否持续增长。",
    "example": "地址数激增但费用和经济转账额没有相应改善，可能来自低成本批量活动；持续高费用与真实使用则提供不同信息。",
    "formula": "",
    "risk_note": "活跃地址数不能直接当作用户数或净买家数；不同链地址模型也不可裸数比较。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "更多活动可反映支付、交易或合约交互增加；批量转账、机器人和一个实体控制多个地址，也会抬高数量。",
    "references": [
      {
        "title": "Glassnode：链上地址活动数据",
        "url": "https://glassnode.com/products/data"
      }
    ]
  },
  "cash_flow_etf": {
    "definition": "现金流ETF跟踪按自由现金流等规则选股的指数，关注企业赚钱后真正留下的现金。",
    "how_to_use": "查看具体指数的自由现金流定义、企业价值分母、行业排除和再平衡，再比较成分集中度、费用与跟踪偏离。",
    "example": "两家公司利润相同，一家长期需大量资本开支、另一家现金剩余较多，现金流筛选可能给出不同结果；产品名称相近也可能采用不同规则。",
    "formula": "常见自由现金流近似经营现金流−资本开支；自由现金流率可用自由现金流/企业价值，具体按所跟踪指数。",
    "risk_note": "现金流ETF不承诺固定派息；周期高点的现金流也可能暂时显得便宜。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "会计利润未必转成现金；经营现金流扣除必要投资后，剩余现金可支持偿债、分红或回购。自由现金流率还将现金创造能力与买入估值联系起来。",
    "references": [
      {
        "title": "国证指数：自由现金流指数选样规则示例",
        "url": "https://www.cnindex.com.cn/module/index-detail.html?act_menu=1&indexCode=980092"
      }
    ]
  },
  "halo_etf": {
    "definition": "HALO是重资产、低技术淘汰速度的主题观察篮子，本系统用ETF比较相关行业表现。",
    "how_to_use": "分别比较电信、能源、基建、军工等实际持仓，查看现金回报、估值和行业风险，不把主题统一当作防御资产。",
    "example": "电信与能源都可能符合重资产主题，但前者更多受稳定用户需求影响，后者更受商品周期影响，不能因同在篮子就假定同步。",
    "formula": "",
    "risk_note": "HALO是主题简称，不是统一官方指数或低风险认证；各ETF仍以基金合同和成分为准。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "稀缺基础设施、网络或资源资产可能有较长服务寿命和进入壁垒；需求、价格管制、融资成本和资本开支决定能否把壁垒转为股东现金回报。"
  },
  "ashare_etf_quote_source": {
    "definition": "ETF报价、净值与参考净值反映不同对象；交易日、时刻和来源决定能否用于当前比较。",
    "how_to_use": "核对证券代码、交易日、报价时间、成交量及参考净值来源；比较曲线时区分价格收益与含分红总回报。",
    "example": "周六加密市场继续波动，而A股ETF仍显示上一个交易日收盘；跨境ETF还可能在海外休市时出现明显溢价。",
    "formula": "",
    "risk_note": "IOPV是参考估值而非保证成交净值；页面刚读取不代表市场刚有新成交。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "场内价格由买卖成交形成，基金净值由持仓估值形成；申赎套利通常约束折溢价，但跨境时差、申赎限制与流动性可使差异扩大。",
    "references": [
      {
        "title": "深交所：ETF交易与IOPV折溢价",
        "url": "https://investor.szse.cn/warning/activities/fundIntroduction/t20210104_584079.html"
      }
    ]
  },
  "etf_vs_perp_spot": {
    "definition": "ETF是基金份额，现货直接持有资产，永续是保证金衍生品，收益和风险机制不同。",
    "how_to_use": "先比较跟踪对象、交易时段、结算币种和杠杆，再看流动性与总成本；ETF的T+0或T+1按具体类别规则读取。",
    "example": "同样看多某资产，现货不因合约保证金不足而强平；永续上涨收益可能被资金费侵蚀，ETF还可能买在较高溢价。",
    "formula": "",
    "risk_note": "融资买入ETF或现货也会引入杠杆风险，不能把产品名称直接等同于无杠杆。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "ETF受底层资产、管理费用和跟踪偏离影响；普通现货承担价格与保管风险；永续还叠加杠杆、资金费和强平。",
    "references": [
      {
        "title": "深交所：ETF交易与IOPV折溢价",
        "url": "https://investor.szse.cn/warning/activities/fundIntroduction/t20210104_584079.html"
      }
    ]
  },
  "dividend_cashflow": {
    "definition": "股息现金流关注企业能否用持续现金创造支持分配，投资回报需把分红与价格一起计算。",
    "how_to_use": "比较现金覆盖、分红持续性、资本开支和债务，再看含分红总回报及税费；区分企业分红与基金实际分配。",
    "example": "基金每份100，派5后净值约95，在其他因素不变时合计仍约100；举债派息也不代表经营自由现金流改善。",
    "formula": "简单持有期总回报≈(期末价格−期初价格+期间现金分配)/期初价格，另考虑复投、税费与份额变化。",
    "risk_note": "高股息率可能来自股价下跌或一次性分配，历史分红不能保证未来。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "分红把公司或基金资产的一部分转给持有人，除息时价格或净值相应调整；真正价值来自持续经营回报，不是分红当日凭空增加财富。"
  },
  "heavy_assets_low_obsolescence": {
    "definition": "重资产低淘汰强调实体资产寿命和进入壁垒，重点是能否在维护投入后持续创造现金。",
    "how_to_use": "看需求稳定性、利用率、定价权、维护资本开支、负债与资本回报，再区分受监管公用事业和周期资源企业。",
    "example": "一座利用率稳定、收费可预测的基础设施，与需求下行、需持续扩产的工厂，即使都重资产，现金流韧性也不同。",
    "formula": "",
    "risk_note": "低技术淘汰不等于没有政策、替代能源、债务或估值风险。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "资产难复制可限制竞争，但资本密集也意味着折旧、维护和融资负担。只有资产回报覆盖资本成本，规模才可能转化为价值。"
  },
  "call-wall": {
    "definition": "Call Wall是所选到期链看涨期权持仓集中的行权价区域，是观察潜在到期与对冲活动的位置。",
    "how_to_use": "同时看绝对OI、集中度、距现价、DTE与价格反应；比较迁移时保持同一到期链，并区分新增与旧仓消退。",
    "example": "最大Call OI从95移到100，但两处OI都下降，可能只是95减得更多；不能仅凭墙位上移认定新增看涨押注。",
    "formula": "",
    "risk_note": "公开OI不能识别做市商净多空，也不保证该价一定是阻力或磁吸目标。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "集中持仓意味着价格接近该行权价时，更多合约的敏感度可能发生变化；是否形成压制或顺势追涨，取决于持仓方向、对冲需求与真实成交。"
  },
  "put-wall": {
    "definition": "Put Wall是所选到期链看跌期权持仓集中的行权价区域，用于观察下行保护与到期关注位置。",
    "how_to_use": "对照绝对量、集中度、距现价、剩余期限和价格是否守住，再看主动成交或同链持仓变化。",
    "example": "Put OI集中在90，现价接近后持续放量跌破90，说明该位置没有表现出预期承接；持仓峰值仍在并不会使价格必须反弹。",
    "formula": "",
    "risk_note": "公开OI不揭示买卖方身份，也无法直接推导做市商净Gamma。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "该处可能包含保护买盘、卖Put收益策略或组合腿。价格靠近时的对冲方向由净持仓决定，不能仅从Put数量推出必然承接。"
  },
  "max-pain": {
    "definition": "最大痛点是在当前期权OI分布下，使到期内在价值总支付最小的模型结算价。",
    "how_to_use": "固定到期日与结算口径，与Call/Put墙、现价距离及临近到期时的价格反应一起读。",
    "example": "现价110、Max Pain100，只有10的距离事实；若新买盘持续推动，价格完全可能远离100结算，而非被强制拉回。",
    "formula": "本系统对已挂牌候选行权价累计Call与Put的美元内在价值×对应OI，取总额最小者；不是按币本位结算数量最小化。",
    "risk_note": "模型最小支付不等于价格预测，也不能证明市场被操纵到该价。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "它把多行权价持仓压缩为一个分布参照，便于比较现价处于哪一侧；未计入权利金、组合和真实买卖方，不能视为某方必然获利的位置。"
  },
  "constant-maturity": {
    "definition": "恒定期限希望在不同日期比较相近剩余期限；本系统以最近目标的标准到期链近似。",
    "how_to_use": "同时看目标30D/60D/90D、实际到期日和DTE；本系统最近邻选链与严格恒定期限插值分开。",
    "example": "目标60D先命中54天链，随后切到66天链，即使IV未变，权利金也可能变化；比较前应排查期限差。",
    "formula": "本系统保留实际命中到期链；严格恒定期限可另用相邻期限总方差插值，两者不是同一方法。",
    "risk_note": "最近可用链不是恰好60天，不可将换链差异都解释为保护需求变化；严格插值通常针对总方差，而非直接线性平均两条IV。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "同一合约会随时间变短，直接连续比较会混入时间衰减；围绕固定目标期限选链，可减轻期限漂移，但换链仍可能产生跳变。"
  },
  "open-interest": {
    "definition": "期权OI是仍未平仓的期权存量，可按到期日、Call/Put及行权价观察风险分布。",
    "how_to_use": "固定币种、到期链和合约单位，再比较Call、Put、集中度及随时间的增减；数量与USD名义金额分开。",
    "example": "某日成交1000份期权而OI只增加100份，说明成交活跃度与持仓净增长不同；也不能把100份期权与100美元期货OI相加。",
    "formula": "合约张数、本币数量与名义金额按交易所乘数换算；期权权利金金额又是另一种量纲。",
    "risk_note": "每份期权均有多空双方，公开OI不揭示谁买谁卖或是否属于组合。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "新开仓双方建立一对合约使OI增加，双方平仓使OI减少；交易量很大也可能只是持仓换手。持仓位置提供关注区域，不等于净方向。",
    "references": [
      {
        "title": "Deribit：合约摘要、持仓与计量单位",
        "url": "https://docs.deribit.com/api-reference/market-data/public-get_book_summary_by_currency"
      }
    ]
  },
  "implied-volatility": {
    "definition": "IV是由期权价格反解的年化波动率参数，反映市场为未来不确定性支付的价格。",
    "how_to_use": "匹配期限和虚实值，比较历史IV、未来事件、同窗RV及两翼偏斜；买卖价格质量另看。",
    "example": "事件前IV从50%升80%，即使现货不动期权也可能涨价；事件后方向小幅兑现而IV回落，买方仍可能亏损。",
    "formula": "",
    "risk_note": "IV是模型参数而非必然实现的波幅，不提供上涨或下跌方向。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "其他条件相近时，IV越高通常权利金越贵；它含未来波动预期、尾部保护需求和风险溢价，方向正确也可能因买得太贵而亏损。",
    "references": [
      {
        "title": "Deribit：期权条款、估价与结算",
        "url": "https://support.deribit.com/hc/en-us/articles/31424939096093-Inverse-Options"
      }
    ]
  },
  "dte": {
    "definition": "DTE是当前估值时刻到合约到期的剩余天数，影响时间价值、事件覆盖和对冲敏感度。",
    "how_to_use": "看精确UTC到期时刻而非仅整数天，匹配目标事件是否在到期前，并与Theta、Gamma和实际权利金一起比较。",
    "example": "两条链都显示1D，其中一条只剩2小时，另一条还有23小时，事件覆盖和敏感度显然不同。",
    "formula": "DTE=(到期UTC时刻−估值UTC时刻)/86400秒。",
    "risk_note": "DTE的取整显示不替代精确剩余时间；到期与日常结算也须区分。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "期限越短，事件影响更集中；临近平值的短期期权Delta变化可更快，时间损耗也更集中，不能只按权利金低就视为便宜。",
    "references": [
      {
        "title": "Deribit：合约到期与结算参考",
        "url": "https://support.deribit.com/hc/en-us/articles/25944687755293-Features"
      }
    ]
  },
  "gamma": {
    "definition": "Gamma表示标的价格变化时Delta改变的速度，用于理解期权方向敞口为何会加速变化。",
    "how_to_use": "结合实际持仓正负、DTE和虚实值观察，临近到期的平值区域尤其敏感；市场净敞口未知时只描述可能机制。",
    "example": "某多头Call Delta0.5、Gamma0.01，在小幅上涨1且其他条件不变时，Delta近似变0.51；大幅变动后须重新计算。",
    "formula": "Gamma=∂Delta/∂S。",
    "risk_note": "不能把公开OI全部假定为做市商空仓后，宣布市场必有某个对冲方向。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "普通期权多头通常正Gamma，上涨时Delta增大、下跌时减小；若持续做Delta对冲，会倾向于涨时卖、跌时买，负Gamma对冲则可能放大运动。",
    "references": [
      {
        "title": "CME：Gamma敏感度",
        "url": "https://www.cmegroup.com/education/courses/option-greeks/options-gamma-the-greeks"
      }
    ]
  },
  "theta": {
    "definition": "Theta描述在其他条件不变时，时间经过对期权模型价值的局部影响。",
    "how_to_use": "核对每天还是每年、计价币和持仓正负，将Theta与事件时间、Delta和Vega一起看。",
    "example": "假设每天Theta为−10美元，现货和IV不变的一天模型价值近似减少10美元；若同期IV上涨，实际价格仍可能上升。",
    "formula": "",
    "risk_note": "Theta不是固定速度的利息，不能从今天的值线性外推到全部剩余期限。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "到期前可获得有利变动的时间逐渐减少，普通期权多头通常损失时间价值；临近到期的平值损耗常更集中。",
    "references": [
      {
        "title": "ASX：期权价格与时间敏感度",
        "url": "https://www.asx.com.au/investors/investment-tools-and-resources/online-courses/advancing-in-options-course/option-pricing-in-detail"
      }
    ]
  },
  "vega": {
    "definition": "Vega衡量IV变化对期权价格的敏感度，解释方向不变时期权为什么仍会涨跌。",
    "how_to_use": "确认Vega按1个百分点还是单位波动率报价，再和事件前后的IV、Delta与Theta组合解释价格变化。",
    "example": "Vega为每1个百分点20美元，IV由50%升53%，其他条件不变时价格近似增加60美元。",
    "formula": "",
    "risk_note": "近似只适用于局部变化；组合Delta接近零也仍可能有很大波动率风险。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "普通期权多头通常正Vega，IV上升提高价值；期限和虚实值影响敏感度，因此同样IV变化对不同期权的价格作用不同。",
    "references": [
      {
        "title": "CME：Vega敏感度",
        "url": "https://www.cmegroup.com/education/courses/option-greeks/options-vega-the-greeks"
      }
    ]
  },
  "delta": {
    "definition": "Delta表示期权模型价值对标的价格的局部敏感度，常用于衡量方向敞口和挑选合约。",
    "how_to_use": "区分买入或卖出、计价币与合约乘数；25D指绝对Delta接近0.25，不是25天。",
    "example": "在线性美元口径、乘数1的局部近似下，Delta0.25的Call遇标的上涨100美元，价值约增加25美元，其余参数暂定不变。",
    "formula": "Delta=∂V/∂S；币本位与美元价值口径需区分。",
    "risk_note": "Delta不是交易盈利概率；币本位结算和对冲口径还需转换。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "Call多头通常正Delta，Put多头通常负Delta；虚实值、剩余时间和IV改变时，Delta也会变化，所以期权敞口不是固定倍数。",
    "references": [
      {
        "title": "CME：Delta敏感度",
        "url": "https://www.cmegroup.com/education/courses/option-greeks/options-delta-the-greeks"
      }
    ]
  },
  "contango-backwardation": {
    "definition": "Contango通常指期货较现货升水或近远月曲线上斜，Backwardation相反；须明确比较的两个价格。",
    "how_to_use": "先看单个到期相对现货的正负基差，再看远月相对近月的价差；曲线可能局部倒挂。若纵轴为IV，上斜或倒挂只表示波动定价形状。",
    "example": "假设现货100、近月103、远月102，两份期货都对现货升水，但近月至远月这一段向下倾斜。因此正基差不等于所有期限都上斜，也不代表现货未来必涨。",
    "formula": "",
    "risk_note": "升水不保证价格上涨，贴水也不等于无条件做空；IV上斜不能当作期货持有收益。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "融资、持有成本和不同期限的供需决定期货升贴水及曲线形状；到期时通常向合约结算参考收敛。持有期货并换月还要比较新旧合约价差，这与直接持有现货的成本路径不同。",
    "references": [
      {
        "title": "CME：期货升贴水与曲线关系",
        "url": "https://www.cmegroup.com/education/courses/introduction-to-base-metals/what-is-contango-and-backwardation"
      }
    ]
  },
  "open-interest-change": {
    "definition": "OI变化衡量同一持仓集合在两个时点的增减，区分当前规模与新近扩仓或减仓。",
    "how_to_use": "固定产品、来源、币种和窗口，查看合约或本币数量及USD金额，期权同时看邻近到期链是否承接转移。",
    "example": "当前OI很高但24小时减少10%，表示大存量正在收缩；若近月下降而远月同步上升，可能包含换月而非全部退出。",
    "formula": "相对变化=(当前OI−前值OI)/前值OI；前值为0时相对变化无定义。",
    "risk_note": "缺前值就没有可核验变化，前值为零时相对百分比无定义。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "大存量可能来自很早的持仓，最近增减才补充新的参与变化；USD口径还会随标的价格变化，换月则可能把旧仓移至另一链。"
  },
  "iv-crush": {
    "definition": "IV Crush是事件不确定性消退后隐含波动率快速下降，可能使期权方向判断正确仍亏损。",
    "how_to_use": "比较事件前后实际IV、标的位移、Vega和剩余期限；先判断预期中的波动是否已计入买价。",
    "example": "假设Call的方向收益约100美元，事件后IV回落造成约150美元Vega损失，即使现货小涨，合计仍可能亏损。",
    "formula": "",
    "risk_note": "事件后IV也可能继续上升，不能只因预期回落就无保护卖出期权。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "事件前保护和投机需求提高权利金，落地后不确定性溢价减少；买方的Vega损失和时间损耗可能超过Delta收益。",
    "references": [
      {
        "title": "CME：权利金与各项敏感度",
        "url": "https://www.cmegroup.com/education/courses/option-greeks/options-the-greeks-options-premium-and-the-greeks"
      }
    ]
  },
  "skew_25d": {
    "definition": "本系统25D Skew为25Delta Put IV减Call IV，衡量下行保护相对上行参与的定价。",
    "how_to_use": "固定到期链和Delta，观察水平与变化，再结合ATM IV和保护成本；检查真实Delta还是模型估计。",
    "example": "Put IV60%、Call IV50%，Skew为+10个百分点；若两侧同时升5个百分点，整体波动变贵而偏斜保持不变。",
    "formula": "Skew=IV_put25−IV_call25。",
    "risk_note": "不同到期链或Delta近似会破坏可比性；正值不是下跌概率，也不证明所有Put都是买方建仓。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "正值表示下行翼更贵，常与下行保险需求或尾部风险补偿相关；负值则是上行翼较贵。相对定价可变化而现货不立即同向。"
  },
  "risk_reversal_25d": {
    "definition": "本系统25D Risk Reversal为Call IV减Put IV，与同样本Skew符号相反。",
    "how_to_use": "先核对平台采用Call减Put还是Put减Call，再看相同期限变化；Risk Reversal与交易盈亏比也都可能缩写为RR。",
    "example": "Put IV60%、Call IV50%，本系统RR25为−10个百分点、Skew为+10个百分点，表达同一下行翼相对昂贵。",
    "formula": "RR25=IV_call25−IV_put25=−Skew25。",
    "risk_note": "期权策略中的Risk Reversal还可能指买一翼卖另一翼，指标名称不代表已经构建该组合。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "它以另一常见符号约定表示两翼谁更贵；确认定义可避免把同一组下行保护需求误读为相反方向。"
  },
  "delta_band": {
    "definition": "Delta匹配精度说明取到的期权与目标25Delta有多接近，帮助判断偏斜是否可比。",
    "how_to_use": "区分精确匹配、邻近近似和超出范围，再看实际Delta及取点方法；比较历史时检查取点是否改变。",
    "example": "前日用25Delta Put、今日只能用18Delta Put，IV升高可能部分来自更深虚值的位置，不能全部归因于下行需求增强。",
    "formula": "",
    "risk_note": "模型Delta还依赖价格、IV与期限假设，匹配更近也不消除报价误差。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "虚实值改变会改变IV。精确命中或由两侧点插值，与使用邻近合约近似、甚至超出目标范围，可能观察到不同位置的价格。"
  },
  "cross_expiry_fallback": {
    "definition": "跨到期近似是在某侧目标合约缺少时，借用另一到期链报价；它混入了期限差异。",
    "how_to_use": "核对Call和Put各自实际到期日及Delta；将结果作为有限参照，同期限证据恢复后再比较。",
    "example": "60D Call与30D Put相减得到下行翼偏贵，可能因30天内恰有重大事件，而非同一期限的下行需求特别强。",
    "formula": "",
    "risk_note": "跨期近似不能用于宣称严格同期限的25D共识；缺项不应被伪装成完整观测。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "不同期限覆盖不同事件并有不同时间价值，混合两侧后计算的偏斜同时含方向翼与期限结构，解释力度弱于同期限比较。"
  },
  "series_break": {
    "definition": "序列断点表示到期切换、方法变化或缺少可比数据，前后两段不应直接相连。",
    "how_to_use": "先确认到期切换还是方法变化，比较各自连续片段；若要跨段比较，先对齐剩余期限和取点定义。",
    "example": "保护成本由30天合约切到60天合约后跳升，可能主要是时间价值增加，不能作为一天内保险需求暴涨的证据。",
    "formula": "",
    "risk_note": "断点不会自动否定两侧有效数据，但不应插值补出从未观测的中间路径。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "一条平滑线容易把统计口径变化误看成市场快速涨跌；保留断点能区分真实重定价与样本切换。"
  },
  "roll_expiry": {
    "definition": "换月是观察或持仓从一条到期合约转到另一条，价格差和期限变化需单独处理。",
    "how_to_use": "记录新旧到期日、DTE、成交与OI转移；区分系统选择链变化与用户实际执行换仓。",
    "example": "60D目标从剩54天链切到66天链，即使其他条件接近，成本也可能上升；这不是现货价格到期或已实现交易收益。",
    "formula": "",
    "risk_note": "观察序列换月不等于已经平旧仓开新仓，实际换仓另有价差、手续费及执行成本。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "旧合约逐渐接近到期，流动性和持仓会向新链迁移；新链覆盖更长时间，因此OI、权利金和IV可能自然不同。"
  },
  "iv_term_structure": {
    "definition": "IV期限结构比较不同到期的隐含波动率，展示风险定价集中在近期还是更远时期。",
    "how_to_use": "使用可比的ATM或Delta，查看近端、远端和事件附近凸起；contango/backwardation在此只是IV上斜或倒挂的形状描述。",
    "example": "7D IV80%、60D IV50%，说明近期年化波动定价更高；但不能直接说7天总波幅一定大于60天。",
    "formula": "",
    "risk_note": "IV期限形状与期货升贴水不是同一变量，曲线也不预测价格方向。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "近端抬高常说明短期事件风险集中，远端较高可体现更长不确定性；年化IV高低还要结合覆盖的实际天数。"
  },
  "oi-concentration": {
    "definition": "OI集中度表示某行权价或邻域占指定期权持仓集合的比例，观察风险是否聚集。",
    "how_to_use": "核对分母是Call、Put还是全链，以及单点或邻域宽度，结合绝对量、迁移和价格接近后的反应。",
    "example": "一条小链有60%持仓在90，但绝对量仅几十份；另一条大链只占15%却有数千份，两者不能只按占比判断强弱。",
    "formula": "集中度=所选价位或邻域OI/明确范围的总OI。",
    "risk_note": "高集中度不自动成为有效支撑或阻力，也不揭示净Gamma方向。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "集中持仓使局部行权价更值得关注，但同样占比可能对应完全不同的绝对规模；距现价、期限和持仓方向共同决定潜在影响。"
  },
  "protection-cost": {
    "definition": "保护成本将期权权利金换成现价比例，本系统比较25D Call、Put及Call借记价差。",
    "how_to_use": "对齐Delta、实际DTE、计价币及估价来源；Call借记价差（Debit Spread）另看收益封顶，和单腿保护分开。",
    "example": "现价100、Put权利金2，单边成本为2%；同样2%的30天和90天期权覆盖不同，保护区间与期限也需比较。",
    "formula": "单边成本=权利金/Spot；本系统价差为25D Call权利金减10D Call权利金后除Spot。",
    "risk_note": "显示成本是市场估价，不是已成交价格；25D Put通常为虚值，跌到执行价前仍有未覆盖损失。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "Put可保护多头下行，Call可补偿空头上涨风险；更长覆盖、更高IV或不同执行价会改变成本，因此贵便宜必须在相同条件下比较。",
    "references": [
      {
        "title": "OIC：牛市Call借记价差",
        "url": "https://www.optionseducation.org/strategies/all-strategies-en"
      }
    ]
  },
  "debit-spread-cost": {
    "definition": "Call借记价差买入较低执行价Call、卖出同到期较高执行价Call，以封顶收益换较低净成本。",
    "how_to_use": "核对同一标的、到期日、执行价和乘数，再看净借记、最大赔付及两腿买卖价差。",
    "example": "标准线性Call价差宽5000美元、净成本500美元、乘数1，到期最大净收益4500美元、最大净损失500美元，未含费用。",
    "formula": "对标准Call借记价差，最大净收益=执行价宽度−净借记；最大损失=净借记。",
    "risk_note": "币本位结算需换算，双腿真实成交成本可能高于中间价估计；超过上限不再增加赔付。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "卖腿收入抵减买腿权利金，也放弃超过高执行价后的继续获利；本系统展示25D买腿减10D卖腿的估计成本。",
    "references": [
      {
        "title": "OIC：牛市Call借记价差",
        "url": "https://www.optionseducation.org/strategies/all-strategies-en"
      }
    ]
  },
  "funding-zscore": {
    "definition": "资金费率Z分数表示当前费率离自身历史均值有多少个标准差，用于观察相对异常。",
    "how_to_use": "统一结算频率、历史窗口和来源，同时看原始费率、价格及OI；异常值用于寻找拥挤线索，不单独反向交易。",
    "example": "费率均值0.01%、标准差0.005%，当前0.02%，Z=2；若样本标准差仅0.001%，相同费率会得到更高Z。",
    "formula": "Z=(当前费率−历史均值)/历史标准差；标准差为0时不可计算。",
    "risk_note": "非正态和极端行情下，Z=2不能直接换算成固定尾部概率；标准差为零时无有效Z值。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "将不同正常水平的费率标准化，有助于识别某合约是否明显偏离常态；但波动很小的历史样本会放大Z值。",
    "references": [
      {
        "title": "OKX：资金费用机制",
        "url": "https://www.okx.com/en-gb/help/funding-fee-mechanism-eea"
      }
    ]
  },
  "put-call-oi-ratio": {
    "definition": "Put/Call OI比值比较所选期权集合的看跌与看涨持仓数量，是存量结构指标。",
    "how_to_use": "固定链与单位，先看比值和两侧绝对量，再与近期成交比、25D偏斜和OI变化比较。",
    "example": "Put OI200、Call OI100，比值2，只说明Put存量较多，不等于净空头人数较多；其中也可能包含大量卖Put。",
    "formula": "P/C OI=Put OI/Call OI；Call OI为0时不输出有限比值。",
    "risk_note": "分母很小会放大比值，Call OI为零时不输出有限比值。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "Put存量相对增加可来自保险需求，也可来自卖Put或组合策略；结合执行价、期限与偏斜才能进一步理解需求方向。"
  },
  "put-call-volume-ratio": {
    "definition": "Put/Call成交量比比较同窗两类期权成交数量，观察近期交易活动偏向哪一类。",
    "how_to_use": "核对统计窗口、到期和执行价分布，结合OI是否增加、主动成交方向和IV变化。",
    "example": "Put成交突然放大但OI下降，可能有大量平仓；卖Put成交也计入Put量，因此成交比上升不必然是看空买入。",
    "formula": "P/C Volume=Put成交量/Call成交量。",
    "risk_note": "若没有开平仓和买卖方向数据，就不能从成交比推导净方向资金流。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "成交比更快反映活动，持仓比反映积累存量；大单、平仓、滚仓或价差组合都可能造成短时成交比跳变。"
  },
  "atm-iv": {
    "definition": "ATM IV是接近平值位置的隐含波动率，常用于比较同资产不同期限的整体波动定价。",
    "how_to_use": "本系统取最接近现价的行权价，平均可用Call/Put IV；检查实际行权价和可用侧数，只有一侧时保留该侧范围。",
    "example": "同行权价Call IV50%、Put IV54%，双侧可用时均值52%；仅Call可用则为50%，二者数据覆盖不同。",
    "formula": "",
    "risk_note": "近现价不等于严格远期平值或50Delta；宽价差会影响IV代表性。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "平值附近通常最直接反映价格附近的不确定性，而两翼额外体现尾部需求；把平值与偏斜分开，可区分整体变贵和某一侧变贵。",
    "references": [
      {
        "title": "Deribit：期权条款、估价与结算",
        "url": "https://support.deribit.com/hc/en-us/articles/31424939096093-Inverse-Options"
      }
    ]
  },
  "annualized-basis": {
    "definition": "年化基差把交割升贴水按剩余时间折算，便于比较不同期限的资金定价。",
    "how_to_use": "先确认显示为原始还是年化基差，再对齐DTE和指数；本页交割期限曲线用非年化值，不能直接读成年化收益。",
    "example": "30天基差1%，按365天简单年化约12.17%；若融资、手续费和保证金成本很高，真实可得收益会明显不同。",
    "formula": "年化基差≈基差率×365/DTE，DTE必须大于0。",
    "risk_note": "临近到期时很小误差也会放大成年化尖峰，报价不等于可实现无风险回报。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "相同1%升水在30天内收敛与180天内收敛，对时间的补偿不同；年化表达这种差别，但不包含全部套利成本和风险。"
  },
  "wall-strength": {
    "definition": "墙位强弱观察持仓是否集中、规模是否显著，以及接近价格时是否真正发生反应。",
    "how_to_use": "先看候选墙的原始数量和集中度，再看同链历史、成交与收盘反应；无法核验的综合强度保留为空。",
    "example": "墙位从95迁到100，若100附近持仓持续增加且价格多次在那里受压，关注依据比只有最大值切换更充分。",
    "formula": "",
    "risk_note": "关注度和模型强度不是反转胜率；未知持仓方向时，不存在由OI保证的磁吸。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "一个最大OI行权价只能说明相对排名；结合邻域集中、绝对量、持续性与距现价，才能判断它是否值得作为重点观察区。"
  },
  "standard-expiry": {
    "definition": "本系统标准到期日选月末最后一个星期五，并区分季度链，用来集中观察主要期限。",
    "how_to_use": "查看交易所实际挂牌、UTC到期时刻、DTE和绝对OI，再判断该链是否适合比较。",
    "example": "月度链可能持仓更多，但重大事件前的周度链也可能成交更活跃；标准标签不自动代表最好流动性。",
    "formula": "",
    "risk_note": "加密月度或季度到期不能与股票市场的四巫日直接等同；实际交割依合约规则。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "较多交易者围绕常规月度和季度合约建立风险，持仓转移可能集中；事件也能使某些周度链更活跃。",
    "references": [
      {
        "title": "Deribit：合约到期与结算参考",
        "url": "https://support.deribit.com/hc/en-us/articles/25944687755293-Features"
      }
    ]
  },
  "maturity-band": {
    "definition": "期限桶将到期风险分为近期、中期和远期，帮助看需求集中在哪个时间范围。",
    "how_to_use": "目标30D/60D/90D等只用于选取范围，最终核对实际链、DTE、持仓和事件覆盖。",
    "example": "选择60D但命中剩54天的标准链，应按54天阅读；它和一条66天链之间的差异需先排除期限变化。",
    "formula": "",
    "risk_note": "近月、中期和远月是分组标签，边界按页面合同，不是整个市场统一定义。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "近端更受临近事件和到期影响，远端覆盖更长路径；相同方向需求分布到不同期限，可能代表不同的保护或投机时间偏好。"
  },
  "protection-cost-regime": {
    "definition": "保护成本状态比较当前权利金占现价比例相对自身历史的高低。",
    "how_to_use": "将绝对成本、实际DTE、取点Delta和同口径历史并排比较，再看事件及IV是否支持同一种解释。",
    "example": "IV几乎不变而到期从30天换到60天，Put成本上升不能全部解释成保险抢购；先对齐覆盖时间。",
    "formula": "",
    "risk_note": "相对历史便宜不保证有盈利空间，也不应在样本不足时强贴高低标签。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "成本同时受IV、剩余期限、虚实值和现货位置影响；历史偏高可能是保护需求增强，也可能只是刚换到更远到期。"
  },
  "iv-state": {
    "definition": "IV状态描述当前波动定价相对自身历史和事件背景的高低，而非现货方向。",
    "how_to_use": "结合绝对IV、分位、期限结构、RV和近期事件，观察是整体抬升还是只有某个期限或翼部。",
    "example": "近月IV高、远月平稳且事件在近月到期前，风险更集中于近期；全部期限一起抬升则是更广泛的重定价。",
    "formula": "",
    "risk_note": "高位可继续更高，低位可长期保持；状态标签不自动构成卖波动或买波动建议。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "高IV表示市场为不确定性支付较多，既可能反映恐慌，也可能是即将到来的事件；低IV可能意味着平静或尚未充分计价的风险。"
  },
  "liquidity-status": {
    "definition": "期权报价可用性评估当前报价质量，关系到显示的IV和保护成本是否有代表性。",
    "how_to_use": "看双侧买卖价、价差、成交和OI，区分真实报价、标记估值与单侧数据；实际订单还需核对数量内深度。",
    "example": "某远虚值Put买价1、卖价5，中间价3对应的IV只是估计；真实买入可能接近5，成本不能按3保证。",
    "formula": "相对价差=(卖价−买价)/中间价，先要求双侧报价有效。",
    "risk_note": "报价质量不等于大单保证成交能力，良好分类也不能消除快速撤单或市场跳变。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "买卖价差很宽或长期没有成交时，中间价可能不是可执行估价；持仓多也不意味着当前盘口足够深。"
  },
  "strike-surface": {
    "definition": "行权价分布图将同到期Call/Put OI和IV按执行价排列，展示风险集中与两翼定价。",
    "how_to_use": "先定位现价与ATM，再看两翼持仓峰值、IV形状、距现价及该期限成交；时间变化另看历史迁移。",
    "example": "远端Call有很高OI但IV未同步抬升，和Call OI、成交、IV一起走高，提供的需求线索不同。",
    "formula": "",
    "risk_note": "横截面不是时间走势，远端稀疏报价也可能扭曲曲线。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "OI描述在哪些位置持有风险，IV描述这些风险被定价多贵；将两者分开看，能避免把高持仓自动当作强烈方向需求。"
  },
  "volatility-smile": {
    "definition": "波动率微笑或偏斜描述同到期不同执行价的IV形状，最低点不保证在ATM。",
    "how_to_use": "比较左右翼相对ATM的贵便宜，固定期限和虚实值；25D Skew是对两侧特定Delta位置的简化比较。",
    "example": "左翼IV明显高于ATM和右翼，表示该期限下行尾部相对昂贵；若两翼同时抬升，则更接近尾部风险整体溢价上升。",
    "formula": "",
    "risk_note": "昂贵的Put不保证买Put盈利，报价稀疏与模型参数也会改变曲线。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "市场为极端涨跌支付不同保险价格，实际分布和尾部风险也偏离单一固定波动模型，因此不同执行价常有不同IV。"
  },
  "iv-percentile": {
    "definition": "IV百分位表示当前IV在同口径历史样本中的排序位置，衡量相对贵便宜。",
    "how_to_use": "固定期限、Delta、来源和窗口，连同绝对IV、样本数量、事件和RV一起读；与保护成本分位分开。",
    "example": "IV60%、历史分位90表示它高于该样本的大部分观测，并不是未来有90%概率下跌或IV立即回落。",
    "formula": "",
    "risk_note": "分位不等于IV Rank；后者用历史极大极小归一化，更容易受单个极值影响。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "绝对60%的IV在某些资产中平常、在另一些资产中异常；历史分布提供自身基准，但样本只代表它覆盖的市场阶段。"
  },
  "spot_swap": {
    "definition": "现货反映资产的直接买卖，永续合约反映带保证金、资金费与强平机制的杠杆交易。",
    "how_to_use": "先固定SPOT或SWAP，再分别看现货成交、永续价差、费率和同窗OI；比较两类市场的推动是否一致。",
    "example": "价格上涨、现货主动买入增加而永续OI温和变化，和现货平淡、永续OI与正费率急升，分别对应现货推动与杠杆推动的线索。",
    "formula": "现货数量、合约张数和USD名义金额须按对应合约参数换算。",
    "risk_note": "跨市场比较需注明来源和单位，不能把某一家现货成交量当作全市场资金流。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "现货买盘可直接吸收卖出供给；永续买盘还可能来自加杠杆或空头回补。两者共同走强与单纯合约拉升，持续性的观察依据不同。"
  },
  "closed_candle": {
    "definition": "收盘确认用一个完整周期的最终价格区分持续越位与盘中的影线清扫。",
    "how_to_use": "本系统结构判断核对对应周期的实体收盘；4H结构看4H结束，日线结构看日线结束。预先区分收盘失效和交易所硬止损。",
    "example": "支撑为100，4H最低97而收盘102，表示越位收回；若下一根4H收盘98，则出现该级别的收盘失守。",
    "formula": "",
    "risk_note": "硬止损可能在影线触价时成交，等待收盘的规则不能撤销已发生的订单损失。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "盘中价格会随短时成交反复穿越边界；收盘过滤一部分瞬时噪声，代价是确认更晚。影线仍揭示了波动和被触及的价位。"
  },
  "compression_participation": {
    "definition": "窄幅中的大量成交意味着供需持续换手而价格推进有限，可用于观察吸收或派发。",
    "how_to_use": "将窄区间、成交重心、CVD与量能放在同一窗口，观察边界多次测试后是守住、抬高还是失守。",
    "example": "区间下沿反复出现主动卖出，低点却逐步抬高，随后收盘突破上沿，比单纯横盘放量更支持卖压被承接。",
    "formula": "",
    "risk_note": "同一批资金可反复交易；累计成交额不能直接充当流通筹码实际换手率。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "大量主动卖单被承接、价格却不再下移，是卖压可能被吸收的线索；反过来，大量买单无法推高价格可能遇到供给。成交总量只显示换手，方向要靠成交性质和后续价格验证。"
  },
  "compression_release": {
    "definition": "压缩释放是价格脱离原窄区间并扩大波动；假突破则很快重新回到区间内。",
    "how_to_use": "先保留突破前边界，依次看突破收盘、后续推进或复测、量能是否持续；做空用下沿作对称观察。",
    "example": "上沿100被4H收盘突破至102，回踩最低100.5且收盘103，是保持线索；下一根直接收回98则是假突破线索。",
    "formula": "",
    "risk_note": "突破后不一定回踩，也可能跳空；未出现计划中的触发时不补造入场。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "边界外的止损、突破追单与新信息可放大价格推进；若后续供需不支持，越位会被反向成交吸收。"
  },
  "same_window_comparison": {
    "definition": "同窗价仓对照用同一时间段的价格、持仓和主动成交，区分扩仓推进与平仓驱动。",
    "how_to_use": "先匹配来源、合约、起止时刻，再看本币或合约OI变化、CVD和费率；USD名义OI需排除单纯价格估值变化。",
    "example": "4H价格上涨3%、合约数量OI下降5%且主动买入增加，可列为空头回补线索；同窗OI增加时则转向观察扩仓上涨。",
    "formula": "",
    "risk_note": "这些是机制线索，单靠价仓四象限不能识别所有开平仓，也不能保证下一根涨跌。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "价格上涨伴OI增加，提示持仓规模扩张；上涨伴OI下降，更接近平仓推动。新增合约始终同时有多空双方，主动成交及费率有助于解释谁更急于成交。"
  },
  "supply_event_stages": {
    "definition": "代币供给从计划解锁到可售、实际卖出、被市场吸收，需要分别确认。",
    "how_to_use": "依次看解锁规模相对流通量、接收方、领取与转账、交易所流入、主动卖压以及结构是否失守；本系统供给证据只收紧已有机会。",
    "example": "计划解锁占流通量2%，若只是解除限制而没有领取或转入交易所，仍是排期；领取后持续转入并伴放量破位，压力证据才逐步完整。",
    "formula": "",
    "risk_note": "交易所转入不等于成交卖出；可售量和交易所去向不能重复相加。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "解锁取消转让限制，但持有人可能继续持有；交易所转入增加可售渠道，只有实际卖压超过承接时才对价格形成持续压力。"
  },
  "snapshot_freshness": {
    "definition": "证据时间决定一个市场判断用了哪个时点的信息，以及它能否用于当前交易。",
    "how_to_use": "分开看统计期或K线收盘、来源发布时间、分析生成时刻；最新价格已穿过原失效位时，重新核对条件。",
    "example": "昨日UTC日线偏多、今日最近4H收盘破坏短线支撑，可以同时成立；应按两个时间层级解释，而非按页面刚打开就认作全部最新。",
    "formula": "",
    "risk_note": "系统保留旧数据时应保留原时间；重新读取并不使旧行情自动变新。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "日线、4H和宏观统计的更新节奏不同。旧的日线仍可作为大背景，但不能代替刚闭合4H的触发；事后修订也不能回填成当时已知信息。"
  },
  "onchain_scope": {
    "definition": "链上数据观察币的移动和持有群体，交易所数据观察报价、成交及合约，两类证据互补。",
    "how_to_use": "先识别来源及统计对象，再看链上成本、交易所流向与价格承接是否一致；没有链上来源时只使用实际取得的市场读数。",
    "example": "短期持币者接近链上成本、交易所现货卖压减弱且价格守住支撑，比只见OBV抬升更能解释成本附近的承接。",
    "formula": "",
    "risk_note": "交易所内部转账未必上链；地址或币龄变化也不等于独立投资者的新交易。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "链上实现成本可描述持币者盈亏压力，交易所主动成交显示当前买卖推进；前者较慢、后者较快，联用有助于区分持有行为与交易行为。"
  },
  "fibonacci_retracement": {
    "definition": "斐波那契回撤将一段已发生的涨跌按比例划分，用来规划回调的观察区域。",
    "how_to_use": "先固定同级别起终点，再看38.2%、50%、61.8%等区域与结构是否重合，观察回撤深度和收盘承接。",
    "example": "上涨从100到200，38.2%回撤在161.8、61.8%在138.2；若161.8附近也有前阻力转支撑，可重点观察该区的回踩。",
    "formula": "上涨段回撤价=高点−比例×(高点−低点)；下跌段对称计算。",
    "risk_note": "更换锚点会改变全部价位；50%是常用回撤参考，严格说并非斐波那契数列比值。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "交易者关注相近比例时，回撤位可能与前高低点、均线等形成重叠观察区；其作用来自价格反应和参与者行为，不是比例本身产生支撑。",
    "references": [
      {
        "title": "Charles Schwab：回撤比例、观察区域与使用边界",
        "url": "https://www.schwab.com/learn/story/using-fibonacci-retracement-levels-on-thinkorswim"
      }
    ]
  },
  "fibonacci_extension": {
    "definition": "斐波那契拓展把一段价格运动的长度，从回调终点向趋势方向投影，提供潜在目标区。",
    "how_to_use": "使用依次发生的A、B、C三点，先确认C的回调锚点，再对照1倍、1.272倍或1.618倍投影与实际阻力支撑。",
    "example": "A=100、B=200、C=150，1倍投影为250；若250前已有明确周线阻力，应同时考虑更近的退出区域。",
    "formula": "拓展价=C+比例×(B−A)，方向与锚点定义必须一致。",
    "risk_note": "三点不完整就没有可靠投影；到达某个倍数不是必然事件。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "趋势延续时，首段长度可作为后续推进尺度；将投影与前方结构、盈亏比一起比较，比只追随方向更便于规划退出。",
    "references": [
      {
        "title": "TradingView：三点趋势拓展的锚点与投影",
        "url": "https://www.tradingview.com/support/solutions/43000518137-trend-based-fib-extension-drawing-tool/"
      }
    ]
  },
  "regression_channel": {
    "definition": "回归通道概括一段趋势的斜率与偏离范围，用来观察推进速度和边界变化。",
    "how_to_use": "查看锚点、覆盖跨度、上下沿触点及最新收盘；先对照原通道，再区分价格突破与新数据导致的模型重估。",
    "example": "下降通道中连续反弹受上沿压制，说明下降节奏仍在；收盘越过上沿后再站上最近LH，才增加短线趋势被破坏的证据。",
    "formula": "",
    "risk_note": "宽通道和窄通道可同时有效；重新拟合不能抹去原边界上的已发生突破。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "价格沿同一斜率往返反映相对稳定的推进节奏；持续脱离通道意味着速度改变或原趋势减弱，需要结合脱离方向解释。"
  },
  "regular_divergence": {
    "definition": "普通顶背离是价格更高高点而指标更低高点；普通底背离是价格更低低点而指标更高低点。",
    "how_to_use": "用同级别已确认锚点配对，先标出前低或前高保护边界，再等价格突破反向结构验证位。",
    "example": "BTC低点100降95、RSI低点25升30，是普通底背离候选；后续站上反弹高点105，才出现更完整的右侧转强条件。",
    "formula": "",
    "risk_note": "推进减速不等于立即反转；强下降趋势可反复底背离后继续新低。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "价格延伸而推动指标未同步延伸，提示这一轮推进的力度减弱，可用于提前观察原趋势衰竭。"
  },
  "hidden_divergence": {
    "definition": "隐藏底背离是价格更高低点而指标更低低点；隐藏顶背离是价格更低高点而指标更高高点。",
    "how_to_use": "先确认原趋势仍在，再比较同级别回调锚点；跟踪回调结束的验证位与受保护HL或LH。",
    "example": "上升中价格低点100升105、RSI低点40降35，形成隐藏底背离线索；重新突破回调高点后，延续条件更清楚。",
    "formula": "",
    "risk_note": "原结构已失效时不能仍按延续解释；隐藏背离也可能失败。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "回调时指标修正较深而价格仍守住原趋势结构，可提示趋势在消化短期动量；它偏向延续观察，与普通背离的衰竭含义不同。"
  },
  "divergence_confirmation": {
    "definition": "背离确认分为锚点配对成立和后续价格验证，失效边界用于结束原观察。",
    "how_to_use": "核对锚点已确认、验证级别和收盘位置；RSI与MACD基于同对价格时不重复计票，成交和独立市场证据另行比较。",
    "example": "普通底背离低点95、反弹高点105：守住95且收盘站上105，构成价格验证；再次按规则失守95则结束该假设。",
    "formula": "",
    "risk_note": "锚点确认时间晚于出现时间，历史观察不能提前使用尚未完成的配对。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "指标可先减速而价格继续推进；要求价格越过结构验证位，能够将左侧动量线索与右侧价格转变分开。"
  },
  "research_cost_budget": {
    "definition": "研究综合成本是对完整交易的手续费、资金费和滑点的统一假设，当前默认1%。",
    "how_to_use": "确认成本作用的收益基数和持有范围，再比较净空间；实际交易费率、资金费和滑点仍按交易所及订单计算。",
    "example": "同一收益基数下，毛收益3%和8%的两个情景，完整交易各扣1%假设成本，示意净收益为2%和7%。",
    "formula": "",
    "risk_note": "1%是研究参数，不是交易所实收费用、账户PnL或所有市场的真实平均成本。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "成本会吞掉一部分毛收益，尤其影响目标很近或频繁交易的方案；同口径假设便于比较候选的剩余空间。"
  },
  "condition_strategy": {
    "definition": "条件策略将市场、周期、触发、失效和退出规则事先固定，形成可检验的情景。",
    "how_to_use": "阅读具体条件是否已经满足、还有哪些边界和时间限制；本系统常规研究无需先登记合同或完成管理流程。",
    "example": "日线偏多时，方案A在支撑承接试探，方案B等4H空头结构破坏；两者触发、失效和入场成本应各自保留。",
    "formula": "",
    "risk_note": "规则完整只说明可检验，不代表已证明盈利；修改参数应作为新版本。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "明确条件可将看法与行动分开，并避免走势不利时不断修改原理由；记录参数变化便于判断不同版本的实际差别。"
  },
  "historical_validation": {
    "definition": "历史验证用当时可知数据检验固定规则，并以未参与调参的样本检查泛化。",
    "how_to_use": "先看市场、时间覆盖、入场后行情、退出顺序及成本，再读收益或胜率；常规查看机会无需先做历史管理。",
    "example": "十个登记机会有三个缺后续行情，结果应保留三项未知；若只展示七个已知结果，不能声称已覆盖全部十个。",
    "formula": "",
    "risk_note": "小样本、重复调参与同一市场阶段都可能夸大效果；历史表现不保证未来。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "回看图表容易忽略失败机会、未来确认延迟和成本；事前条件、完整样本及样本外区间能降低这些偏差。"
  },
  "judgment_archive": {
    "definition": "判断留档保存某时点的输入、范围和规则版本，便于还原当时为什么得出结论。",
    "how_to_use": "需要核验历史解释时比较原输入、当时已知时间和旧规则；常规阅读直接看当前机会，不要求先留档。",
    "example": "今天修正算法后，昨日判断仍由昨日版本还原；新规则可以生成另一份比较结果，不覆盖当时的原始依据。",
    "formula": "",
    "risk_note": "留档完整不等于下单、成交或盈利已发生；缺入场后行情仍无法确认实际交易结果。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "将事前信息与事后走势分开，有助于识别规则变化或未来数据泄漏；它记录研究判断，不是账户成交事实。"
  },
  "macro_surprise": {
    "definition": "宏观预期差比较实际公布值与事前市场共识，是理解公布时重新定价的起点。",
    "how_to_use": "匹配统计期、同比或环比、季调和共识来源，再看利率与价格反应；没有可核验共识时只读实际值。",
    "example": "CPI环比0.3%相对共识0.2%是高0.1个百分点；不能减去同比预期3%，也不能把前值当市场预期。",
    "formula": "同口径预期差=实际值−事前共识；利率或百分数变化须区分百分比与百分点。",
    "risk_note": "预期差的大小不等于资产涨跌幅，不同事件也不能未经标准化直接相加。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "市场在事件前已交易一部分预期，同一个公布数值在不同共识下可形成相反冲击；修订、分项和政策环境又会改变传导。",
    "references": [
      {
        "title": "BLS：消费者价格指数口径与常见问题",
        "url": "https://www.bls.gov/cpi/questions-and-answers.htm"
      }
    ]
  },
  "market_price_reaction": {
    "definition": "事件价格反应记录公布前后真实交易变化，帮助判断市场如何吸收新信息。",
    "how_to_use": "固定实际公布时刻和前后窗口，分开记录即时波动、收盘保持和后续复测，并检查同窗其他新闻。",
    "example": "偏鹰决定后短端利率上升，BTC先跌后收复事件前高，表明该窗口的价格接受与最初政策解释发生分歧，值得追踪后续保持。",
    "formula": "",
    "risk_note": "先后发生不证明单一因果；日期精度事件没有精确时刻，不能补造分钟级归因。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "消息看似偏多但价格不涨，可能已被提前定价、存在其他压力或发生持仓调整；需要通过成交、利率及结构观察，而不是让价格服从文字解释。"
  },
  "futures_oi_distribution": {
    "definition": "永续持仓分布比较已覆盖平台的USD名义OI，观察杠杆风险主要集中在哪些场所。",
    "how_to_use": "使用已统一单位的永续产品，排除交割与重复记录，再看平台占比、绝对量、采样时间和缺少的覆盖。",
    "example": "某平台占已覆盖OI的40%，只说明本次有效平台集合中的权重，不表示它占整个衍生品市场40%。",
    "formula": "覆盖内占比=该平台有效USD永续OI/本次有效平台USD永续OI合计。",
    "risk_note": "覆盖内占比不是全市场份额；USD金额也随价格变化，平台权重不能直接推出方向。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "集中度较高的平台发生流动性或强平事件，可能更明显地影响合约价格；比较平台迁移还能观察参与场所变化。",
    "references": [
      {
        "title": "Deribit：合约摘要、持仓与计量单位",
        "url": "https://docs.deribit.com/api-reference/market-data/public-get_book_summary_by_currency"
      }
    ]
  },
  "futures_basis_curve": {
    "definition": "交割期货期限基差以真实UTC到期日比较相对现货指数的非年化升贴水。",
    "how_to_use": "先看零线上下，再看斜率、局部到期差异与距到期时间；与永续费率及年化基差分开。",
    "example": "30天链升水1%、180天链升水3%，远端原始升水更高，但按时间折算未必更贵，应按各自DTE进一步比较。",
    "formula": "原始基差率=(交割期货价−同刻现货指数)/现货指数，不乘365/DTE。",
    "risk_note": "曲线不是现货未来价格预测；不同平台指数、采样时点和结算规则可造成差异。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "曲线描述不同时间的融资、持仓需求与供需定价；远期升水增加可能来自较长持有成本，也可能来自需求变化。",
    "references": [
      {
        "title": "CME：期货曲线、持有成本与到期收敛",
        "url": "https://www.cmegroup.com/education/courses/introduction-to-base-metals/what-is-contango-and-backwardation"
      }
    ]
  },
  "realized_volatility": {
    "definition": "实现波动率RV用已经发生的收益率离散程度描述历史波动，通常按年化展示。",
    "how_to_use": "对齐采样周期、回看窗口、收益率定义与年化天数，再比较IV覆盖的未来时间是否相近。",
    "example": "7日RV突然升高而30日RV变化较小，说明冲击集中于近期；这不保证未来7日继续同等波动。",
    "formula": "常见RV≈对数收益率标准差×√年化样本数；24小时加密市场与股票交易日年化口径分开。",
    "risk_note": "历史波动不是未来上限，跳跃和波动聚集会使简单年化近似失准。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "它提供实际运动尺度，可对照市场为未来波动收取的IV价格；短窗更快反映近期冲击，长窗则较平滑。"
  },
  "iv_rv_spread": {
    "definition": "IV与RV比较衡量未来波动定价相对已发生波动的溢价，帮助研究期权贵便宜。",
    "how_to_use": "匹配资产、年化方法和期限，先看未来是否有过去样本未覆盖的事件，再比较权利金和交易成本。过去RV用于事前参照；评估波动风险溢价时，另将当时IV与随后同窗实际RV比较。",
    "example": "30D IV60%、过去30日RV40%，是20个百分点差；若未来30日有重大事件，不能仅因该差就认定期权被错误高估。",
    "formula": "IV−RV用百分点表达；两者需先统一年化、期限及计算单位。",
    "risk_note": "事后实现波动不等于事前可知数据，IV−过去RV也不是可锁定的套利利润。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "IV高于过去RV可包含保险和尾部风险补偿，也可能预期未来事件更剧烈；卖方赚取溢价的同时承担跳跃和对冲风险。"
  },
  "call": {
    "definition": "Call使买方获得按执行价买入或按规则结算上涨价差的权利，买方支付权利金。",
    "how_to_use": "先区分买卖方向、执行价、DTE、乘数及现金或币本位结算，再看Delta、Vega和到期盈亏平衡。",
    "example": "假设线性现金结算、乘数1，买执行价100的Call花5，到期标的110，内在价值10，净收益5，未含费用。",
    "formula": "标准线性Call到期买方净收益=max(S−K,0)−权利金，另乘合约乘数并扣费用。",
    "risk_note": "到期前标的小涨也可因时间损耗或IV回落而亏损；裸卖Call风险与买方不同。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "买Call以有限权利金获得上行参与，卖Call则承担对应上涨义务；方向之外，执行价、到期和IV决定是否足以覆盖成本。",
    "references": [
      {
        "title": "Deribit：期权条款、估价与结算",
        "url": "https://support.deribit.com/hc/en-us/articles/31424939096093-Inverse-Options"
      }
    ]
  },
  "put": {
    "definition": "Put使买方获得按执行价卖出或按规则结算下跌价差的权利，可用于下行保护。",
    "how_to_use": "区分买入和卖出、执行价与现价距离、到期及结算币，再比较保护范围、成本和最大可承受损失。",
    "example": "假设线性现金结算、乘数1，执行价100的Put成本3，到期价格90，赔付10、净收益7，未含费用。",
    "formula": "标准线性Put到期买方净收益=max(K−S,0)−权利金，另乘合约乘数并扣费用。",
    "risk_note": "买Put的方向正确仍可能不足以覆盖权利金；Put成交总量包含买卖两方及组合腿。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "买Put可在下跌时获得赔付，卖Put承担下跌义务；虚值Put成本较低但从现价到执行价仍有未保护区间。",
    "references": [
      {
        "title": "Deribit：期权条款、估价与结算",
        "url": "https://support.deribit.com/hc/en-us/articles/31424939096093-Inverse-Options"
      }
    ]
  },
  "confidence_label": {
    "definition": "此旧入口已合并至“证据范围与独立性”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "execution_label": {
    "definition": "此旧入口已合并至“Depth / Slippage / Spread / 深度、滑点与价差”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "risk_label": {
    "definition": "此旧入口已合并至“Signal-to-Trade Pipeline / 信号到交易流程”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "bayesian_setup_probability": {
    "definition": "此旧入口已合并至“证据范围与独立性”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "cache_state": {
    "definition": "此旧入口已合并至“快照与证据时间”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "warmup": {
    "definition": "此旧入口已合并至“快照与证据时间”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "onchain_data_availability": {
    "definition": "此旧入口已合并至“链上证据与市场代理”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "stale_while_revalidate": {
    "definition": "此旧入口已合并至“快照与证据时间”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "scoring_eligibility": {
    "definition": "此旧入口已合并至“证据范围与独立性”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "api_healthcheck": {
    "definition": "此旧入口已合并至“快照与证据时间”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "source_priority_chain": {
    "definition": "此旧入口已合并至“快照与证据时间”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "macro_never_empty_contract": {
    "definition": "此旧入口已合并至“快照与证据时间”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "secret_hygiene": {
    "definition": "此旧入口已合并至“快照与证据时间”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "cache_freshness_window": {
    "definition": "此旧入口已合并至“快照与证据时间”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "hedge-plan-field": {
    "definition": "此旧入口已合并至“保护成本 / Protection Cost”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "portfolio-type": {
    "definition": "此旧入口已合并至“保护成本 / Protection Cost”。",
    "why_it_matters": "",
    "formula": "",
    "how_to_use": "",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "",
    "example": ""
  },
  "monitoring-overview": {
    "definition": "先读宏观环境，再看市场表现，最后进入具体资产研究。",
    "why_it_matters": "判断当前增长、通胀与资金环境，为资产研究建立背景。",
    "formula": "",
    "how_to_use": "先看利率、通胀、增长就业、流动性信用和跨资产表现，按需展开关键读数。 需要核对近期排期时，从导航进入宏观日历。 从BTC、ETH、HYPE或OKB入口进入资产研究，继续核对交易级别和条件。",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "宏观变化提供背景，不直接替代某个标的的入场与失效条件；未公布或缺少共识时保留缺口。",
    "example": "开始当日观察，或重要数据公布后重新核对市场环境。"
  },
  "ai-strategy": {
    "definition": "在跨品种与跨周期矩阵中找候选，再逐项检查触发、失效和剩余收益空间。",
    "why_it_matters": "筛选值得进一步研究的交易条件，区分有方向线索与已经满足参与计划。",
    "formula": "",
    "how_to_use": "默认看机会矩阵，按需切换列表；先确定资产与交易周期。 打开候选，检查市场、触发价和确认方式，再看止损、目标及成本。 建议配置按本金或保证金占总资产比例读取，单机会建议上限20%；结合自身敞口决定是否参与。",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "周线用日线执行、日线用4H执行、4H用1H执行。 无机会是规则判断，缺少数据是观测缺口；系统自动维护，不要求手动生成或修复。 建议配置不是止损亏损比例；系统不接入实时账户，也不代替交易所下单。",
    "example": "比较不同标的机会，或在下单前核对具体计划。"
  },
  "btc-derivatives": {
    "definition": "比较BTC永续、交割期货和期权的参与、杠杆成本及风险定价。",
    "why_it_matters": "用价仓、基差、费率和期权定价补充资产研究，识别推动力量与拥挤。",
    "formula": "",
    "how_to_use": "先看期货与永续的价格、同窗OI、费率和期限基差。 再看实际到期日、ATM IV、25D两翼定价及保护成本，区分方向需求与整体波动。 对照墙位、持仓分布与历史迁移；需要时展开数据详情，核对报价和实际覆盖时间。",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "公开OI不揭示期权买卖方或做市商净敞口，墙位不保证支撑阻力。 期权成本是估价而非已成交保护；来源和历史不足时保留对应缺口。",
    "example": "判断涨跌是否伴扩仓或平仓，或观察事件前后的波动与保护需求。"
  },
  "research-workbench": {
    "definition": "以图表为主线，将大周期背景、小周期运动与触发、失效条件放在同一资产范围内核对。",
    "why_it_matters": "解释当前资产处在哪个趋势阶段，并比较下一步可观察的交易情景。",
    "formula": "",
    "how_to_use": "选定资产、SPOT或SWAP和周期，先看周线、日线背景与当前交易级别。 在图上比较EMA、VEGAS、有效形态和参与度，区分趋势回调、整理与反转线索。 读取已给出的触发与失效价位，再检查目标和退出是否完整；宏观全貌从监控总览查看。",
    "useful_when": [],
    "thresholds": [],
    "risk_note": "日线偏多与4H偏空可同时成立，分别研究顺短线、左侧承接和结构转强后的右侧条件。 未给目标或退出方案就明确缺口，不凭图形补公式；查看机会无需登记、留档或账户输入。",
    "example": "从首页或扫描进入具体标的后，核对趋势、结构和参与条件。"
  },
  "structure_display_controls": {
    "definition": "形态筛选选择要看的结构类别，视图范围控制价格与标注的展示跨度。",
    "how_to_use": "先看全窗口的有效结构，再聚焦最近形态；比较各自锚点、跨度、验证位与失效位，而非只选评分最高的一项。",
    "example": "日线处于上升背景、4H仍在下降通道，可同时保留两层结构；筛选4H通道只是聚焦回撤，不会改写日线方向。",
    "formula": "",
    "risk_note": "检测匹配分反映规则贴合程度，不是形态盈利概率。",
    "useful_when": [],
    "thresholds": [],
    "why_it_matters": "一个240根K线窗口内可能共存长通道、短整理和局部反转；减少叠加能看清局部，但不会使被隐藏的更大级别结构失效。"
  }
};
