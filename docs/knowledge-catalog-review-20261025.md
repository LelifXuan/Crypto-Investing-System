# 知识百科审校记录（2026-10-25）

原目录145条全部核对并保留ID；新增28条，16条合并隐藏。当前目录展示153个研究术语与4篇页面指南。
本轮只修订知识内容、检索和参考页生命周期，不修改评分、交易许可、费用计算或后端数据接入。概念条目不表示该指标已获得实时数据。

## 审校方式

以当前页面入口、阅读规则及数据单位核对定义；所有可见术语都有独立具体示例。移除按family套用的默认场景，正文与短摘要保持分层。
原先要求三条场景的测试改为要求实际读法和具体示例，并新增全部正文/链接/旧ID一致性与逐条浏览器展开验证，避免用重复话术满足数量。
同一对价格锚点的多指标不重复计票；普通与隐藏背离区分减速和延续观察。收盘结构失效与交易所盘中硬止损分别解释。

## 重点修正

- 配置比例指本金/保证金占总资产，单机会建议上限20%，不声称接入实时账户；研究综合成本为可配置假设。
- USD OI包含估值变化，期货与期权OI单位分别处理；已覆盖平台占比不写成全市场占比。
- 期权OI不揭示做市商净持仓，墙位不保证磁吸；Put/Call比不直接当作净多空。ATM IV允许单侧可用；IV/RV、期限、Delta近似及报价质量分别解释。
- 净流动性列为自定义研究代理，区别Fed总资产与银行准备金，防止重复扣除；IORB不是EFFR绝对硬下限。依据Fed负债表进行的代理解释属于推导，不称为官方净流动性统计。
- 删除未校准胜率、固定收益/概率、无来源的精确触发阈值，以及已删除保护规划、旧前台诊断的操作说明。
- 所有相关术语使用现存ID；精确ID优先，保留open_interest与open-interest区别，模糊前缀只能命中唯一概念。

## 定义参考（官方资料，2026-10-25核对）

交易所条款只用于概念与单位核对，不把其最新行为写成所有交易所统一规则。系统具体实现同时对照维护源码。

- [Fidelity：技术指标手册](https://www.fidelity.com/learning-center/trading-investing/technical-analysis)
- [OKX：资金费用机制](https://www.okx.com/en-gb/help/funding-fee-mechanism-eea)
- [Deribit：合约摘要与OI单位](https://docs.deribit.com/api-reference/market-data/public-get_book_summary_by_currency)
- [BLS：CPI口径FAQ](https://www.bls.gov/cpi/questions-and-answers.htm)
- [BLS：就业两项调查的区别](https://www.bls.gov/web/empsit/ces_cps_trends.htm)
- [Cboe：VIX FAQ](https://www.cboe.com/tradable_products/vix/faqs)
- [Fed：资产负债表组成](https://www.federalreserve.gov/monetarypolicy/bst_fedsbalancesheet.htm)
- [New York Fed：回购与逆回购](https://www.newyorkfed.org/markets/domestic-market-operations/monetary-policy-implementation/repo-reverse-repo-agreements)
- [Fed：IORB说明](https://www.federalreserve.gov/monetarypolicy/iorb-faqs.htm)
- [Fed：准备金充裕与EFFR/IORB](https://www.federalreserve.gov/econres/notes/feds-notes/what-can-public-fedwire-payments-data-tell-us-about-ample-reserves-20250718.html)
- [Fed：常备回购操作](https://www.federalreserve.gov/monetarypolicy/standing-overnight-repurchase-agreements.htm)
- [Glassnode：MVRV口径](https://docs.glassnode.com/further-information/metric-guides/mvrv/mvrv-ratio.md)
- [Deribit：反向期权与报价](https://support.deribit.com/hc/en-us/articles/31424939096093-Inverse-Options)
- [OIC：期权Greeks](https://prd-web.optionseducation.org/advancedconcepts/understanding-options-greeks)

系统实现核对：`app/services/btc_derivatives/{options_metrics,constant_maturity,futures_oi}.py`、`app/static/ui/futuresEvidence.js`、`app/services/research_compression.py`、`app/services/research_compression_reader.py`及当前阅读/设计规范。

## 全部条目清单

| 章节 | ID | 当前名称 | 处理 |
| --- | --- | --- | --- |
| 页面使用指南 | `monitoring-overview` | 监控总览页 | 已审校并修订 |
| 页面使用指南 | `ai-strategy` | AI 策略页 | 已审校并修订 |
| 页面使用指南 | `btc-derivatives` | BTC 衍生品页 | 已审校并修订 |
| 页面使用指南 | `research-workbench` | 研究工作台页 | 新增 |
| 研究工作台与证据 | `volatility_compression` | 波动率压缩检测 | 已审校并修订 |
| 研究工作台与证据 | `spot_swap` | SPOT / SWAP 市场范围 | 新增 |
| 研究工作台与证据 | `closed_candle` | 收盘确认与影线清扫 | 新增 |
| 研究工作台与证据 | `compression_participation` | 压缩与换手 | 新增 |
| 研究工作台与证据 | `compression_release` | 压缩释放与假突破 | 新增 |
| 研究工作台与证据 | `same_window_comparison` | 同窗价仓与成交对照 | 新增 |
| 研究工作台与证据 | `supply_event_stages` | 供给事件的阶段 | 新增 |
| 研究工作台与证据 | `snapshot_freshness` | 快照与证据时间 | 新增 |
| 研究工作台与证据 | `onchain_scope` | 链上证据与市场代理 | 新增 |
| 研究工作台与证据 | `fibonacci_retracement` | 斐波那契回撤 | 新增 |
| 研究工作台与证据 | `fibonacci_extension` | 斐波那契拓展 | 新增 |
| 研究工作台与证据 | `regression_channel` | 回归通道与结构边界 | 新增 |
| 技术指标与背离观察 | `ohlcv` | K线 / Candle / OHLCV | 已审校并修订 |
| 技术指标与背离观察 | `timeframe` | Timeframe / 周期 | 已审校并修订 |
| 技术指标与背离观察 | `sma` | SMA 简单移动平均线 | 已审校并修订 |
| 技术指标与背离观察 | `ema` | EMA 指数移动平均线 / Exponential Moving Average | 已审校并修订 |
| 技术指标与背离观察 | `vegas_channel` | Vegas 通道 / Vegas Channel | 已审校并修订 |
| 技术指标与背离观察 | `vwap` | VWAP 成交量加权平均价 / Volume Weighted Average Price | 已审校并修订 |
| 技术指标与背离观察 | `rsi` | RSI 相对强弱指数 / Relative Strength Index | 已审校并修订 |
| 技术指标与背离观察 | `macd` | MACD | 已审校并修订 |
| 技术指标与背离观察 | `bollinger_bands` | BOLL 布林带 / Bollinger Bands | 已审校并修订 |
| 技术指标与背离观察 | `percent_b` | Percent B / %B | 已审校并修订 |
| 技术指标与背离观察 | `bollinger_bandwidth` | Bollinger Bandwidth / 布林带宽度 | 已审校并修订 |
| 技术指标与背离观察 | `atr` | ATR 平均真实波幅 | 已审校并修订 |
| 技术指标与背离观察 | `natr` | NATR 标准化波幅 / Normalized ATR | 已审校并修订 |
| 技术指标与背离观察 | `adx` | ADX 平均趋向指数 | 已审校并修订 |
| 技术指标与背离观察 | `kdj` | KDJ 随机指标 | 已审校并修订 |
| 技术指标与背离观察 | `cci` | CCI 顺势指标 / Commodity Channel Index | 已审校并修订 |
| 技术指标与背离观察 | `obv` | OBV 能量潮 | 已审校并修订 |
| 技术指标与背离观察 | `volume_surge_ratio` | Volume Surge Ratio / 成交量放大倍数 | 已审校并修订 |
| 技术指标与背离观察 | `divergence` | Divergence 背离 | 已审校并修订 |
| 技术指标与背离观察 | `breakout` | Breakout / 突破 | 已审校并修订 |
| 技术指标与背离观察 | `regular_divergence` | 普通顶底背离 | 新增 |
| 技术指标与背离观察 | `hidden_divergence` | 隐藏顶底背离 | 新增 |
| 技术指标与背离观察 | `divergence_confirmation` | 背离锚点、验证与失效 | 新增 |
| 形态结构 | `structure_display_controls` | 形态筛选与视图范围 | 新增 |
| 形态结构 | `market_structure` | Market Structure / 市场结构 | 已审校并修订 |
| 形态结构 | `swing_high_low` | Swing High / Swing Low / 摆动高低点 | 已审校并修订 |
| 形态结构 | `pivot_fractal` | Pivot / Fractal / 枢轴与分形 | 已审校并修订 |
| 形态结构 | `hh_hl_lh_ll` | HH / HL / LH / LL | 已审校并修订 |
| 形态结构 | `bos_choch` | BOS / Break of Structure 与 CHOCH / Change of Character | 已审校并修订 |
| 形态结构 | `support_resistance` | Support / Resistance / 支撑与阻力 | 已审校并修订 |
| 形态结构 | `retest` | Retest / 回踩确认 | 已审校并修订 |
| 形态结构 | `liquidity_sweep` | Liquidity Sweep / 流动性扫单 | 已审校并修订 |
| 形态结构 | `range_consolidation` | Range / Consolidation / 区间整理 | 已审校并修订 |
| 形态结构 | `acceptance_rejection` | Acceptance / Rejection / 接受与拒绝 | 已审校并修订 |
| 形态结构 | `volume_profile` | Volume Profile / 成交量轮廓 | 已审校并修订 |
| 形态结构 | `regime` | Regime / 市场状态 | 已审校并修订 |
| 交易条件与配置 | `signal_to_trade_pipeline` | Signal-to-Trade Pipeline / 信号到交易流程 | 已审校并修订 |
| 交易条件与配置 | `chip_structure` | Chip Structure / 筹码结构 | 已审校并修订 |
| 交易条件与配置 | `evidence_quality` | 证据范围与独立性 | 已审校并修订 |
| 交易条件与配置 | `confidence_label` | 旧证据评分标签 | 合并隐藏 → evidence_quality |
| 交易条件与配置 | `execution_label` | Execution Label / 执行标签 | 合并隐藏 → depth_slippage_spread |
| 交易条件与配置 | `risk_label` | Risk Label / 风险标签 | 合并隐藏 → signal_to_trade_pipeline |
| 交易条件与配置 | `entry_trigger` | Entry Trigger / 入场触发 | 已审校并修订 |
| 交易条件与配置 | `observe_only` | Observe Only / 仅观察 | 已审校并修订 |
| 交易条件与配置 | `wait_confirmation` | Wait Confirmation / 等待确认 | 已审校并修订 |
| 交易条件与配置 | `funding_rate` | Funding Rate / 资金费率 | 已审校并修订 |
| 交易条件与配置 | `basis_rate` | Basis Rate / 基差率 | 已审校并修订 |
| 交易条件与配置 | `mark_price` | Mark Price / 标记价 | 已审校并修订 |
| 交易条件与配置 | `index_price` | Index Price / 指数价 | 已审校并修订 |
| 交易条件与配置 | `price_deviation` | Price Deviation / 价格偏离 | 已审校并修订 |
| 交易条件与配置 | `open_interest` | 期货 / 永续 OI | 已审校并修订 |
| 交易条件与配置 | `cvd` | CVD 累计成交量差 | 已审校并修订 |
| 交易条件与配置 | `depth_slippage_spread` | Depth / Slippage / Spread / 深度、滑点与价差 | 已审校并修订 |
| 交易条件与配置 | `stop_loss` | Stop Loss / 止损 | 已审校并修订 |
| 交易条件与配置 | `take_profit` | Take Profit / 止盈 | 已审校并修订 |
| 交易条件与配置 | `position_sizing` | 建议配置比例 | 已审校并修订 |
| 交易条件与配置 | `liquidation_distance` | Liquidation / Liquidation Distance / 强平距离 | 已审校并修订 |
| 交易条件与配置 | `invalidation_level` | Invalidation Level / 失效位 | 已审校并修订 |
| 交易条件与配置 | `risk_reward_ratio` | Risk-Reward Ratio / 风险收益比 | 已审校并修订 |
| 交易条件与配置 | `research_cost_budget` | 研究综合成本 | 新增 |
| 交易条件与配置 | `condition_strategy` | 条件策略 | 新增 |
| 交易条件与配置 | `historical_validation` | 历史验证与样本外比较 | 新增 |
| 交易条件与配置 | `judgment_archive` | 判断留档与回放 | 新增 |
| 宏观与事件 | `cpi` | CPI / Consumer Price Index / 消费者物价指数 | 已审校并修订 |
| 宏观与事件 | `nfp` | NFP / Nonfarm Payrolls / 非农就业 | 已审校并修订 |
| 宏观与事件 | `fomc` | FOMC / Federal Open Market Committee / 美联储议息会议 | 已审校并修订 |
| 宏观与事件 | `dxy` | DXY / US Dollar Index / 美元指数 | 已审校并修订 |
| 宏观与事件 | `us10y` | US10Y / 美国10年期国债收益率 | 已审校并修订 |
| 宏观与事件 | `us2y` | US2Y / 美国2年期国债收益率 | 已审校并修订 |
| 宏观与事件 | `ten_two_spread` | 10Y-2Y Spread / 10年-2年利差 | 已审校并修订 |
| 宏观与事件 | `real_yield` | Real Yield / 实际收益率 | 已审校并修订 |
| 宏观与事件 | `vix` | VIX / 波动率指数 | 已审校并修订 |
| 宏观与事件 | `hy_oas` | HY OAS / 高收益债利差 | 已审校并修订 |
| 宏观与事件 | `financial_conditions` | Financial Conditions / 金融条件 | 已审校并修订 |
| 宏观与事件 | `tga` | TGA / Treasury General Account / 美国财政部现金账户 | 已审校并修订 |
| 宏观与事件 | `on_rrp` | ON RRP / 隔夜逆回购 | 已审校并修订 |
| 宏观与事件 | `ism_pmi` | ISM PMI / 采购经理人指数 | 已审校并修订 |
| 宏观与事件 | `unemployment_rate` | Unemployment Rate / 失业率 | 已审校并修订 |
| 宏观与事件 | `average_hourly_earnings` | Average Hourly Earnings / 平均时薪 | 已审校并修订 |
| 宏观与事件 | `risk_on_off` | Risk-On / Risk-Off / 风险偏好 | 已审校并修订 |
| 宏观与事件 | `gold` | Gold / 黄金 | 已审校并修订 |
| 宏观与事件 | `fed_balance_sheet_operations` | 美联储资产负债表操作 | 已审校并修订 |
| 宏观与事件 | `iorb_corridor` | IORB / ON RRP 利率走廊 | 已审校并修订 |
| 宏观与事件 | `net_liquidity` | 净流动性 | 已审校并修订 |
| 宏观与事件 | `standing_repo_facility` | Standing Repo Facility / Discount Window | 已审校并修订 |
| 宏观与事件 | `bayesian_setup_probability` | 旧启发式设置分 | 合并隐藏 → evidence_quality |
| 宏观与事件 | `macro_surprise` | 宏观公布值与预期差 | 新增 |
| 宏观与事件 | `market_price_reaction` | 事件后的价格反应 | 新增 |
| 链上与样本口径 | `cache_state` | Cache State / 缓存状态 | 合并隐藏 → snapshot_freshness |
| 链上与样本口径 | `warmup` | Warmup / 预热 | 合并隐藏 → snapshot_freshness |
| 链上与样本口径 | `lookback` | Lookback / 回看窗口 | 已审校并修订 |
| 链上与样本口径 | `immature_indicator` | Immature Indicator / 未成熟指标 | 已审校并修订 |
| 链上与样本口径 | `mvrv` | MVRV / 市值实现价值比 | 已审校并修订 |
| 链上与样本口径 | `sth_mvrv` | STH-MVRV / 短期持有者 MVRV | 已审校并修订 |
| 链上与样本口径 | `lth_mvrv` | LTH-MVRV / 长期持有者 MVRV | 已审校并修订 |
| 链上与样本口径 | `exchange_net_position_change` | Exchange Net Position Change / 交易所净流入变化 | 已审校并修订 |
| 链上与样本口径 | `active_addresses` | Active Addresses / 活跃地址 | 已审校并修订 |
| 链上与样本口径 | `onchain_data_availability` | On-chain Data Availability / 链上数据可用性 | 合并隐藏 → onchain_scope |
| 链上与样本口径 | `stale_while_revalidate` | Stale-While-Revalidate / 先读旧再后台刷新 | 合并隐藏 → snapshot_freshness |
| 链上与样本口径 | `scoring_eligibility` | Scoring Eligibility / 评分准入 | 合并隐藏 → evidence_quality |
| 链上与样本口径 | `api_healthcheck` | API Healthcheck / API 健康检查 | 合并隐藏 → snapshot_freshness |
| 链上与样本口径 | `source_priority_chain` | Source Priority Chain / 数据源优先链 | 合并隐藏 → snapshot_freshness |
| 链上与样本口径 | `macro_never_empty_contract` | Macro Never Empty Contract / 宏观永不空契约 | 合并隐藏 → snapshot_freshness |
| 链上与样本口径 | `secret_hygiene` | Secret Hygiene / 密钥安全卫生 | 合并隐藏 → snapshot_freshness |
| 链上与样本口径 | `cache_freshness_window` | Cache Freshness Window / 缓存新鲜度窗口 | 合并隐藏 → snapshot_freshness |
| A股ETF | `cash_flow_etf` | 现金流ETF / Cash Flow ETF | 已审校并修订 |
| A股ETF | `halo_etf` | HALO ETF / HALO 组合 | 已审校并修订 |
| A股ETF | `ashare_etf_quote_source` | A股 ETF 行情源 | 已审校并修订 |
| A股ETF | `etf_vs_perp_spot` | ETF vs 永续合约/现货 | 已审校并修订 |
| A股ETF | `dividend_cashflow` | 股息现金流 | 已审校并修订 |
| A股ETF | `heavy_assets_low_obsolescence` | 重资产低迭代淘汰 | 已审校并修订 |
| BTC 衍生品 | `call-wall` | Call Wall | 已审校并修订 |
| BTC 衍生品 | `put-wall` | Put Wall | 已审校并修订 |
| BTC 衍生品 | `max-pain` | Max Pain | 已审校并修订 |
| BTC 衍生品 | `constant-maturity` | Constant Maturity | 已审校并修订 |
| BTC 衍生品 | `open-interest` | 期权 OI / Options Open Interest | 已审校并修订 |
| BTC 衍生品 | `implied-volatility` | IV / 隐含波动率 | 已审校并修订 |
| BTC 衍生品 | `dte` | DTE / 距离到期天数 | 已审校并修订 |
| BTC 衍生品 | `gamma` | Gamma / 凸性 | 已审校并修订 |
| BTC 衍生品 | `theta` | Theta / 时间衰减 | 已审校并修订 |
| BTC 衍生品 | `vega` | Vega / 波动率敏感度 | 已审校并修订 |
| BTC 衍生品 | `delta` | Delta / 价格敏感度 | 已审校并修订 |
| BTC 衍生品 | `contango-backwardation` | Contango / Backwardation：升贴水与期限 | 已审校并修订 |
| BTC 衍生品 | `open-interest-change` | OI Change / 持仓量变化 | 已审校并修订 |
| BTC 衍生品 | `iv-crush` | IV Crush / 隐含波动率暴跌 | 已审校并修订 |
| BTC 衍生品 | `skew_25d` | 25D Skew / 25 Delta 偏度 | 已审校并修订 |
| BTC 衍生品 | `risk_reversal_25d` | 25D Risk Reversal | 已审校并修订 |
| BTC 衍生品 | `delta_band` | 25D匹配精度 | 已审校并修订 |
| BTC 衍生品 | `cross_expiry_fallback` | 跨到期链近似 | 已审校并修订 |
| BTC 衍生品 | `series_break` | 历史序列断点 | 已审校并修订 |
| BTC 衍生品 | `roll_expiry` | 到期链换月 | 已审校并修订 |
| BTC 衍生品 | `iv_term_structure` | IV 期限结构 / IV Term Structure | 已审校并修订 |
| BTC 衍生品 | `oi-concentration` | OI 集中度 / Wall Concentration | 已审校并修订 |
| BTC 衍生品 | `protection-cost` | 保护成本 / Protection Cost | 已审校并修订 |
| BTC 衍生品 | `debit-spread-cost` | 借记价差成本 / Debit Spread Cost | 已审校并修订 |
| BTC 衍生品 | `funding-zscore` | Funding Z-Score | 已审校并修订 |
| BTC 衍生品 | `put-call-oi-ratio` | Put/Call OI 比 | 已审校并修订 |
| BTC 衍生品 | `put-call-volume-ratio` | Put/Call Volume 比 | 已审校并修订 |
| BTC 衍生品 | `atm-iv` | ATM IV / 平值隐含波动率 | 已审校并修订 |
| BTC 衍生品 | `annualized-basis` | 年化 Basis / Annualized Basis | 已审校并修订 |
| BTC 衍生品 | `wall-strength` | Wall 强度 / Magnet Price | 已审校并修订 |
| BTC 衍生品 | `standard-expiry` | Standard Expiry / 标准到期日 | 已审校并修订 |
| BTC 衍生品 | `maturity-band` | Maturity Band / 期限桶 | 已审校并修订 |
| BTC 衍生品 | `protection-cost-regime` | 保护成本 Regime / Cost Percentile | 已审校并修订 |
| BTC 衍生品 | `iv-state` | IV 状态 / Volatility State | 已审校并修订 |
| BTC 衍生品 | `liquidity-status` | 期权报价可用性 | 已审校并修订 |
| BTC 衍生品 | `hedge-plan-field` | 保护方案字段 / Hedge Plan Field | 合并隐藏 → protection-cost |
| BTC 衍生品 | `strike-surface` | 行权价表面 / Strike Surface | 已审校并修订 |
| BTC 衍生品 | `volatility-smile` | 波动率微笑 / Volatility Smile | 已审校并修订 |
| BTC 衍生品 | `iv-percentile` | IV 百分位 / IV Percentile | 已审校并修订 |
| BTC 衍生品 | `portfolio-type` | 组合类型 / Portfolio Type | 合并隐藏 → protection-cost |
| BTC 衍生品 | `futures_oi_distribution` | 永续持仓分布 | 新增 |
| BTC 衍生品 | `futures_basis_curve` | 交割期货期限基差 | 新增 |
| BTC 衍生品 | `realized_volatility` | 实现波动率 RV | 新增 |
| BTC 衍生品 | `iv_rv_spread` | IV与RV比较 | 新增 |
| BTC 衍生品 | `call` | Call / 看涨期权 | 新增 |
| BTC 衍生品 | `put` | Put / 看跌期权 | 新增 |

## 验证边界

专项检查包括桌面2560×1440、平板1280×800及768×1024，逐条打开正文并核对示例与关联目标，搜索/分区/等级交互、旧锚点、两类OI、无结果、错误编码hash及SPA离页返回。
四篇指南与既有页面FAB另做回归；全站冷启、SPA及压力门禁使用隔离实例和fixture，不冒充实时市场来源可用性。最终结果与源码清单在仓库外`proof-knowledge-review-20261025.json`。
