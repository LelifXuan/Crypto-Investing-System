# W0-A 来源与日历缺口盘点（2026-11-16）

> 任务卡：`docs/execution/parallel-task-index-20261116.md` W0-A（只读盘点，唯一新建文件即本文件）。
> 基线：`ff72134`。合同：trading-workspace-contract-v1（`source/app/schemas/trading_workspace.py`）。
> 依据：算法合同 `docs/trading-workspace-algorithm-spec-20261111.md` §3（五视图）、§4（A01）、§19（来源能力与接入策略）。
> **证据引用约定**：本盘点为静态代码核对，不重复实测外部 API；连通性与配额结论一律引用既有记录
> （`docs/tech-debt-execution-20261030.md`、`docs/trading-readiness-audit-2026-11-05.md`、
> `docs/crypto-research-closure-audit-20261020.md`、`docs/crypto-research-data-coverage-20261019.md`、
> `docs/trading-workspace-p00-inventory-20261116.md`）或公开文档口径（§19）。未有记录支撑的格填
> 「未核验」，不推断。

## 0. 范围与方法

- 盘点对象：`source/app/integrations/` 全部 22 个模块（含 `__init__.py`），归并为 **16 个来源适配/数据入口**（§1）。
- 五视图所需的输入若来自 integrations 之外（衍生品、宏观 provider、日历服务），在 §1A 附表登记并标注
  「非 integrations」，不计入 §1 行数；缺口表 §2 引用其能力。
- 行数约定：§1=16 行；§1A=8 行；§2 按（视图 × 输入）逐行；§3 按日历族逐项；§4 按风险点逐项；§5 缺口登记。

---

## 1. 来源能力表（source/app/integrations/，每源一行）

| # | 来源（模块） | 数据种类 | 单位 | 交易所/产品覆盖 | 频率 | 延迟/可知时钟 | 配额/限流 | 修订策略 | 缓存/LKG | 现状证据（代码位置；是否实测） |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | OKX 历史K线 `okx_research.py`（OKXResearchClient） | candle OHLCV | 价（USDT 报价）；volume=SPOT 基础币 / SWAP 合约张数（`schemas/research.py:63-64`），quote_volume=USDT | 仅 `ResearchSeries` 四币 BTC/ETH/HYPE/OKB × SPOT/SWAP、quote 固定 USDT（`schemas/research.py:38-44`）；instId 由 series 生成 | 4H / 1Dutc 两档（`okx_bar`，`research.py:59-61`）；history-candles 分页 300/页，max_bars≤10000 | `received_at` 收包时钟入 `ResearchHistory`；已闭合 K 线 `closed` 标记；无 publish 时钟 | 自设 0.25s 间隔（≤4 req/s，`OKXResearchRateLimit`），顺序分页，429/5xx/50011 重试≤3 | 成型 K 线可变；已闭合 K 冲突直接报 `okx_conflicting_closed_candle`，禁止静默混版本（`okx_research.py:121-127`） | 无内置缓存；原文经 observer 归档（ResearchDocumentStore 内容寻址） | 实测过：`tests/test_research_browser.py` 等引用；历史抓取见 `crypto-research-upgrade-execution-20261019`（94,115 根K线归档）；未实测：四币之外的映射与 SWAP 乘数（A01 要求新币核验市场映射/乘数/连续性，§19） |
| 2 | OKX 流动性 `okx_liquidity.py`（OKXLiquidityClient） | order book（≤400 档/侧）、最近成交（≤500 条）、instruments 规格 | 价×张数；`ctVal`/`ctMult` 换算 USD 名义（`services/research_liquidity_parser.py:60-62,149`） | 4 资产 × SPOT/SWAP 共 16 槽位（closure-audit 2026-10-20） | 事件流快照（book/trades 一次性读取），非周期序列 | 服务器时钟领先本机约 2.7s，收包回执最多等 5s 到源时间，超限拒收（`MAX_CLOCK_AHEAD_MS=5000`） | 最多 8 次/15 分钟可见统计上限（closure-audit；data-coverage-20261019） | trade_id 去重冲突报错；book_ts 陈旧报 `okx_liquidity_book_stale` | 请求回执+原文按任务归档（task-local capture） | 实测过：`tests/test_research_liquidity*.py`；连通性记录 closure-audit「原文直连 8 次连接超时、代理 16 次解析成功」——直连不可用、代理可用 |
| 3 | CoinGlass V4 研究读 `coinglass_research.py` | OI（聚合）、资金费率、清算、ETF 流入 | OI=USD（`unit=usd`）；funding=percentage_points；清算/ETF=USD | `ASSETS={BTC,ETH,HYPE,OKB}`；funding 限 OKX USDT-SWAP（pair catalog 校验）；清算=Binance,OKX,Bybit；ETF 仅 bitcoin/ethereum/hype | 4h 桶（DURATION=14_400_000，桶对齐校验）；ETF 日频 | 可知时钟=收包 `received_at`，availability_basis=first_observed；成型桶剔除（`event_ms>now` 跳过） | 全客户端共享 2.1s 间隔（注释「Conservative Hobbyist-compatible budget」）；429→`coinglass_rate_limited` | 同桶冲突报 `coinglass_conflicting_same_bucket`；原文与 canonical 解析行分开归档，成型K不改已闭合事实 | TTL 判定 `services/coinglass_research.py:56`：15 分钟（4h 项）/6 小时（ETF）；闭合新桶 90s 宽限即到期 | 实测过：`tests/test_coinglass_research.py`、`test_research_flow.py`；未实测：实际 Key 的逐端点权限/单位/范围（§19 明示仍须逐端点核验） |
| 4 | CoinGlass 流量/CVD 窗口 `coinglass_flow.py` | OKX SPOT+SWAP 主动买卖量（USD）、OI（基础币） | taker 量=USD 名义；OI=基础币（`oi_unit=asset`）；混单位 `USD_and_base_coin` | OKX SPOT `*-USDT` + OKX SWAP `*-USDT-SWAP`，四币 | 4h 闭合桶，spot×swap×oi 三源交集 | 三源收包时钟最大值为 available_at | 与 #3/#5 共享同一 rate budget | 任一端点缺失即整体 unavailable（`coinglass_flow_independent_source_unavailable`），部分失败保留独立回执，不互相抹除 | 复用 participation 归档与 prior 复用（LKG 式 checked_at 校验） | 实测过：`test_research_flow.py`、`test_research_participation*.py`；口径注记：CVD 仅「窗口内 taker 买-卖」，累计序列无统一原点（模块 docstring） |
| 5 | CoinGlass 参与度采集 `coinglass_participation.py` | spot/swap taker 量、OI（coin）独立采集回执 | 同 #4；`oi` 显式 `unit=coin` | 同 #4（spot/swap/oi 三 kind） | 4h，limit=180 桶 | 请求绑定响应时钟（bound_response 校验 URL/参数不漂移） | 共享 #3 的 2.1s 预算 | `source_due` 不到期可复用既有 publication（reuse_capture 校验 body_sha/桶数一致），损坏归档拒绝新鲜检查时钟掩盖 | publication + request/body 双 sha 归档 | 实测过：`test_research_participation.py`、`test_research_participation_client.py` |
| 6 | Coin Metrics 公共转账 `coinmetrics_research.py` + `coinmetrics_parser.py` | 交易所转入/转出（FlowInExNtv/FlowOutExNtv） | 原生币（Ntv） | BTC/ETH（`flows()` 限定），community-api | 日频（frequency=1d），窗口 1..14 天 | `received_at` 收包时钟；`time` 字段仅报告标签——提供方按当前地址归因回溯，**非 PIT**（parser docstring） | 进程级 RequestBudget 0.8s 间隔；429/5xx 重试≤3；响应>2MB 拒收 | 缺报告走 `report_gap` 剔除，不补零；不造 4H 窗口/投资者身份 | 无内置缓存；原文归档由上层负责 | 实测过：`test_coinmetrics_parser.py`、`test_coinmetrics_research.py` |
| 7 | ETH 质押终局态 `eth_staking_public.py` + `eth_staking_parser.py` | beacon finalized state（质押阶段观测） | ETH（`_fact` unit="ETH"） | ETH 主网（publicnode beacon API） | 按需读取 finalized 状态 | 锚定时钟约束：anchor 事件 ≤2h 旧且不得未来（`eth_anchor_clock_invalid`）；finality=provider_reported | StakingRate 进程内 1s 间隔；deadline 60s | 不改写已发布事实（每次观测 revision=规范 JSON 哈希） | 无 TTL 缓存；依赖上层 research_eth_staking 归档 | 实测过：`test_research_eth_staking*.py`（client/api/browser） |
| 8 | ETH 提款承诺 `eth_withdrawal_public.py` + `eth_withdrawal_commitments.py` + `eth_withdrawal_packs.py` | EIP-4895 提款 trie、执行头承诺、Blockscout 提款行 | ETH | ETH 主网（RPC ethereum-rpc.publicnode.com + eth.blockscout.com indexer） | 闭合窗口收集（closed-window collector） | 收包回执+头哈希核验；「哈希完整性不独立证明 PoS 终局」（docstring） | 复用 StakingRate 1s 间隔 | 原文 pack 不可变分组（base64+hash 往返，截断/空 body 保留），派生层校验 root | `eth_withdrawal_packs` 有界打包（16MB/包、32 包） | 实测过：`test_research_eth_withdrawal*.py`、`test_research_eth_withdrawal_packs.py` |
| 9 | 公共质押队列+援助基金 `research_public.py` | ETH 验证者进/出队列；HYPE 援助基金回购/燃烧存量 | 队列=ETH（`unit_note: never multiply by 32`）；基金=HYPE | validatorqueue.com（上游 beaconcha.in）；Hyperliquid info API | 队列=日频完成日观测（≤1500 天窗口）；基金=按需 | 只取 `date < 今日` 的完成日；地址核验有效期 2026-10-19→2027-01-17，过期报 `assistance_address_verification_expired` | 无显式配额；httpx 直连 | 未来/当日行不提升为事实 | 无缓存；原文归档上层 | 实测过：`test_research_public_archive` 链路（research_public_archive 服务测试）；单点连通性记录见 tech-debt 20261030 网络审计族 |
| 10 | Gate.io REST `gateio.py`（GateIOPublicClient） | 现货 ticker/K线、合约 K线/mark/index/funding、合约统计、成交流、订单簿 | 价；futures 成交=张数（size）；`quanto_multiplier`/`multiplier` 自合约端点读取（`gateio.py:114-125`） | Gate 现货对与 USDT 结算合约（settings.gateio_base_url，`bootstrap.py` 配置标的含 QQQX_USDT 等代理） | 任意 interval（legacy `core/timeframes.py` 含 1m…1d、**1w**、30d） | 服务器时间端点 `/spot/time` 可查；K线 `ts` 秒级 | 无显式限流器；直连优先、失败回落代理（`_get` proxy fallback） | 无修订检测；parse 层 Decimal 化 | market_cache/`is_mark_fresh` 供 market_prices LKG（`api/v1/endpoints/market_prices.py:13`） | 实测过：`test_gateio_adapter.py`、`test_gateio_network_routes.py`（direct/proxy 策略）；真实任务 `tech-debt-execution-20261030`「debt-analysis-live-worker-20261030：Gate 来源 500 根K线、480 根已闭合」；`debt-network-audit-20261030` 直连/代理探测 |
| 11 | Gate.io WS 解析 `gateio_ws.py`（GateWSParser） | mark/last、book ticker、K线、强平、合约成交、订单簿增量、合约统计 | 价、张数、Decimal | Gate 现货+合约频道（workers/realtime_market.py 订阅 spot.tickers/book_ticker/candlesticks、futures.tickers/book_ticker/liquidates/candlesticks 等） | 事件流 | `ts_event` 消息时钟 | 由 worker 决定；无解析层配额 | 解析容错字段缺失置 None；无修订语义 | 实时写入 market 表（worker） | 实测过：`test_gateio_ws_parser.py`；worker 实例记录同 tech-debt 20261030 实测族 |
| 12 | 美联储+厂商预期 `macro_public_parser.py` + `macro_public_research.py` | FOMC 声明（政策利率）；厂商预测观察（非调查共识） | percentage_points 等（`research_macro.py` METRICS 映射） | Federal Reserve RSS；Forex Factory `ff_calendar_thisweek.json`（FORECAST_URL 白名单） | 事件驱动（RSS/周频 JSON） | 声明时刻按 America/New_York 折算；预测=vendor observation，区分预期与公布值 | RequestBudget 1s 间隔；feed 发现 URL 必须过 parser 白名单 | 不把当前指数标为首值；无比较发布时钟的预测不标 pre-release | 无 TTL 缓存；原文归档 | 实测过：`test_research_fomc*.py`、`test_macro_*`；Fed 真实任务超时单点探测 `debt-event-network-20261031-01`（tech-debt 20261030） |
| 13 | FOMC 注册原文重解析 `registered_fomc_parser.py` | 已注册 FOMC 原文重解析（独立版本 registered-fomc-document-v1） | 同 #12 | Federal Reserve 注册原文 | 按归档原文 | 沿用 parser 的 NY 日期校验 | 无独立限流（本地重解析） | 不改 live macro parser 版本；原文版本独立 | 归档原文重放 | 实测过：`test_research_fomc.py`、`test_research_fomc_reading.py` |
| 14 | OKX 策略账单导入 `okx_strategy_statement.py` | 用户 CSV 策略账单（时间/策略ID/订单ID/手续费/交易量（每笔）/余额变化…） | 交易所报单口径原样（quantity_reported 保留字符串）；手续费=账单币种 | OKX 策略账单（用户提供的固定 CSV 形状） | 一次性导入 | 文档 SHA+行身份为唯一身份 | 不适用 | 不推断成交/资金费率/净值/FX/毛净费；订单 ID≠成交 ID | 不可变文档+行身份 | 实测过：`test_okx_strategy_statement.py` |
| 15 | A股 ETF 实时报价 `cn_etf.py`（→ `services/ashare_etf_quotes.py` EastmoneyDirectETFClient） | ETF 实时/盘中报价 | 价（CNY）；份额口径未在本层声明 | 东方财富公开接口，A股 ETF 标的目录 | 盘中拉取 | 收包时钟；盘中估值要求完整新鲜同日报价（tech-debt 20261030） | 直连+备用 base URLs | 不修订历史 | 报价缓存由服务层管理 | 实测过：`test_etf_live_valuation.py` 等；连通性记录 `debt-etf-network-20261030`；**持续可用性未证**（见 §5-G2） |
| 16 | A股 ETF 日线历史 `cn_etf_history.py`（EastmoneyFundKlineClient + SinaFundKlineClient） | 日线 NAV/K线（未复权） | 价（CNY）、volume、amount（CSV `YYYY-MM-DD,o,c,h,l,volume,amount,amplitude`，份额/金额口径未核验） | 东方财富 `push2his…/kline/get`（klt=101 日线）；新浪 `scale=240` 日线兜底 | 日频 | 收包时钟；日期粒度 | 0.35s×attempt 退避，跨备用 URL；按所需日期定窗口（应用安全上限） | 未复权；不模拟分红/份额变动（docstring 明示不得从价格推断公司行动） | `services/ashare_etf_history` 增量取数+落库；覆盖不足保留旧值（tech-debt 20261030） | 实测过：`test_ashare_etf_history.py`、`test_etf_auto_history.py`、`test_etf_history_window_regression.py`；实测记录 `debt-etf-live-worker-20261031-04/05`（10-31：1 只东财+6 只新浪；-05：7 只新浪）、`debt-etf-raw-probe-20261031-03`（direct/proxy 显式探测）；独立源间历史对齐未实证 |

**§1 行数：16。**（`__init__.py` 仅重导出 Gate 客户端，不单列。）

### §1A. 相邻数据入口（integrations 之外，五视图直接相关）

| # | 来源（位置） | 数据种类 | 单位/乘数 | 覆盖 | 频率 | 可知时钟 | 配额 | 修订 | 缓存/LKG | 现状证据 |
|---|---|---|---|---|---|---|---|---|---|---|
| A1 | Deribit 衍生品 `services/btc_derivatives/sources/deribit_inputs.py`、`deribit_basis.py` | BTC 期权/永续/基差/指数 | 合约面值（normalize 层处理） | BTC 衍生品（Deribit 公开链） | 按需快照 | usOut 仅响应时钟，不作指数 tick 时钟（docstring） | 未登记 | — | 快照缓存 | 实测过：`debt-btc-live-worker-20261030-final`（六公共来源、962 条期权、20 条永续）；`debt-network-audit-20261030` Deribit 直连/代理 |
| A2 | CFTC COT `services/macro/providers/cftc.py` | 黄金期货持仓（disaggregated COT） | 报告口径（张） | 仅 gold futures（宏观页） | 周频 | **统计时刻早于公布时刻**（§19 要求按官方 ReleaseSchedule 登记可知时间——代码未见登记） | 公开下载 zip/txt | 报告修订未见版本化 | macro cache_store | 单测覆盖（macro provider tests）；未接 workspace |
| A3 | FRED/BEA/BLS/Treasury/ISM 等 `services/macro/providers/*.py` | 宏观指标 | 各指标单位 | 美宏观 | 日/周/月/季 | 发布时钟按 provider | Key 制（env_vars 登记于 macro_data_sources.v2.json） | — | cache_store + freshness_days | `debt-macro-network-20261031-01`（FRED CSV 直连+代理有效）；`debt-macro-live-worker-20261031-03`（单指标实跑） |
| A4 | 美股报价代理 `services/macro/providers/twelvedata.py`、`tiingo.py` | SPY/QQQ 等日线报价 | 价（美元） | SPY/QQQ（outputsize 1-5） | 日频 | 收包时钟 | Key 制 | — | cache_store | 宏观页实测；§19 明示「现有 SPY/QQQ 宏观报价不代表具备完整研究历史」 |
| A5 | RWA/指数代理 `services/macro/providers/gateio_rwa.py` + `bootstrap.py:34`、`indicator_monitoring.py:112` | XAUT_USDT（金）、NAS100_USDT、QQQX_USDT（指数永续代理） | 价（USDT 永续报价）；**合约乘数未核验** | Gate 永续/现货代理 | 日频+ | 收包时钟 | 无 | — | cache_store | 宏观/指标页使用；P00 清单④已注明「XAUT≠黄金现货、代理资产待产品确认」 |
| A6 | 宏观排期日历 `services/research_calendar.py` + `schemas/research_calendar.py` + `monitoring/configs/macro_calendar.official.v1.json` | us_cpi/us_ppi/us_nfp/fomc 官方排期 | 日期/分钟精度 | 美宏观事件（GLOBAL） | 按官方日程快照 | verified_at 核验时钟过滤 known-time；date-only 会议不得伪造整点 | 本地文件，无 | 快照内嵌 source_text，后改不覆盖旧读取 | 只读，无网络 | 实测过：`test_macro_calendar_*`、`research_calendar` 服务测试 |
| A7 | 来源登记（宏观）`monitoring/configs/macro_data_sources.v2.json` | 来源优先级、freshness_days、env_vars、评分策略 | — | 宏观 provider 族 | — | — | 仅 freshness，无逐源配额 | 版本 macro_data_sources_v2 | — | P00 清单明示保留作「P01.3 来源能力/延迟/配额登记」基础 |
| A8 | A股交易日历 `services/cn_etf_calendar.py` | SSE 2026 休市表（交易所公告核验） | 日期 | 仅上交所 2026 年（`_CLOSED_2026` 硬编码） | 年度公告 | 公告 CALENDAR_SOURCE | — | 「不得外推未知年份」；未知年→calendar_unavailable→停用卖出 | — | 实测过：ETF 执行/日历测试族；tech-debt 20261030「季度执行日历只含 2026 年，其他年份保守停用卖出」 |

**§1A 行数：8。**

---

## 2. 五视图输入缺口表（§3 五视图 × §4 A01）

图例：✅ 可供给（现有来源）；⚠️ 部分/带条件；❌ 缺失。「候选来源」引 §19 表。

### 2.1 CRYPTO 周线（缺口 4）

| 输入 | 需求（A01/§3） | 现状 | 缺口 | 候选来源（§19） |
|---|---|---|---|---|
| 完整周K | 周一 00:00 UTC 起 7 个完整日线；缺一日该周不可用 | ⚠️ `services/research_horizons.py:13-50` 已按此规则从 1d 派生（缺日整周剔除），但仅作阅读背景、只读 archive，**不是独立发布的周K输入**；legacy Gate 有原生 `1w`（`core/timeframes.py:10`、`services/market.py`），口径未经 A01 校验 | **G-W1**：周K无独立发布输入（P01.2 主项）；**G-W2**：两套周口径（A01 七日聚合 vs Gate 原生 1w）并存未登记 | OKX 1d 聚合（现有链路）；不需新源 |
| 日历 | crypto-24x7；周内每日须是有效交易日 | ⚠️ 隐式 24×7 连续交易；合同 `Series.session` 允许 "24x7" 字符串（trading_workspace.py:104）但**无 calendar 实体**，`Instrument.calendar_id` 无值可填 | **G-C1**：crypto-24x7 日历身份缺失 | 不需外部源（自定义日历） |
| 乘数/成交量口径 | 周量=7 日量之和；SWAP 张数先确认乘数 | ⚠️ OKX instruments 的 `ctVal`/`ctMult` 仅在流动性路径换算（research_liquidity_parser.py:60-62）；`ResearchSeries` 无乘数字段 | **G-M1**：SWAP 周量张数无乘数登记（详见 §4） | OKX `/api/v5/public/instruments`（已接入但未登记） |
| 事件/辅助 | BTC 成本线；中长期期权背景 | ⚠️ 期权：A1 Deribit/BTC 衍生品部分覆盖；BTC 持币成本（A08）无来源——BGeometrics 候选未接（§5-G3） | 计入 §5-G3（跨视图） | BGeometrics 候选；Coin Metrics 同口径 MVRV 派生（§19） |

### 2.2 CRYPTO 日线（缺口 3）

| 输入 | 需求 | 现状 | 缺口 | 候选来源 |
|---|---|---|---|---|
| 日K | 完整日线、UTC | ✅ OKX 1Dutc（四币内） | 身份硬编码（§5-G1） | 现有 OKX 链 |
| 日历 | 同上 | 同 G-C1 | **G-C1** | 自定义 |
| RVOL20/成交量口径 | volume_t / 前 20 根均量；分母 0 未定义 | ⚠️ SPOT 基础币量可算；SWAP 张数口径未核乘数 | **G-M1** | OKX instruments |
| AVWAP | Σ(价×量)/Σ量 | ⚠️ SPOT 可算；SWAP 张数×价≠名义额，缺乘数不可得真实 VWAP；A01 明示指数/现货代理不强行计算真实 VWAP | **G-M1**；RWA/指数代理禁算真实 VWAP（A01） | OKX instruments 乘数 |
| 同窗资金与事件 | 资金费率、近期事件 | ✅ CoinGlass funding 4h（OKX swap）；research_calendar 宏观排期、市场事件 feed 可用 | Key 权限未逐端点核验（§5-G4） | CoinGlass Hobbyist（§19） |

### 2.3 CRYPTO 4h（缺口 4）

| 输入 | 需求 | 现状 | 缺口 | 候选来源 |
|---|---|---|---|---|
| 4h K | 完整 4hK | ✅ OKX 4H（四币内） | §5-G1 | 现有 OKX 链 |
| RVOL20 | 4h 量能 | ⚠️ 同 G-M1 | **G-M1** | OKX instruments |
| 现货/合约 CVD | 主动成交差 | ⚠️ `coinglass_flow` 仅提供**单桶窗口 taker 买-卖差**，累计序列无统一原点（docstring）；限 OKX scope | **G-V1**：累计 CVD 口径缺失，只能自算且原点须声明 | CoinGlass 专门 CVD 接口更高计划起步（§19） |
| 数量 OI、费率 | 持仓量、资金费率 | ⚠️ OI 双口径并存：`unit=usd`（research）/`unit=coin`（participation）；费率 OHLC 采样周期≠结算周期（§19） | **G-V2**：OI usd/coin 双口径未统一登记 | CoinGlass（§19） |
| 继承高周期背景 | 周/日背景 | ⚠️ 依赖 2.1/2.2 的周K与日线链 | 同 G-W1/G-C1 | — |

### 2.4 大宗／美股周线（缺口 5）

| 输入 | 需求 | 现状 | 缺口 | 候选来源 |
|---|---|---|---|---|
| 交易日历定义的周K | 交易所日历聚合；提前休市/假日/夏令时不算缺口 | ❌ 无任何美股/商品交易所日历（§3）；A8 仅 SSE 2026 且属不同市场 | **G-X1**：NYSE/COMEX 等交易所日历整体缺失 | NYSE 官方日历（§19 已列）；商品所日历 |
| 产品身份与乘数 | 实际产品、合约张数换算 | ❌ 首批标的未定（P00 待定项#1）；A5 代理永续乘数未核验 | **G-X2**：产品/乘数合同缺失 | 待用户选定工具后接可授权价格源（§19） |
| 历史价格 | 周线结构、日线 SMA50/200 | ❌ 无完整研究历史；A4 报价 outputsize 1-5 不构成历史 | **G-X3**：美股/商品历史价格合同缺失 | 可授权价格/公司行动来源（§19，不先买订阅） |
| COT/供需 | 低频背景 | ⚠️ A2 CFTC COT 仅 gold、仅宏观页；公布时钟未按 ReleaseSchedule 登记 | **G-X4**：COT 未接入 workspace、可知时钟未登记 | CFTC（§19）；EIA 选能源后接 |
| 相对强弱/事件窗口 | 双标的历史对照；EIA 等事件 | ❌ 无 | 计入 G-X3/G-X5 | EIA 发布日历（§19） |

### 2.5 大宗／美股日线（缺口 4）

| 输入 | 需求 | 现状 | 缺口 | 候选来源 |
|---|---|---|---|---|
| 有效交易日K | 跳空、实际工具规则 | ❌ 同 G-X3 | **G-X3** | 同上 |
| 成交参与度 | 成交量口径（股/张） | ❌ 无；A4/A5 无量或未核验 | **G-X2**（乘数/口径） | 同上 |
| 财报/库存等事件 | 事件窗口 | ❌ 财报源未选型；EIA 未接 | **G-X5**：财报/库存事件源缺失 | 按首批工具确定后选择（§19） |
| 衍生品（产品适用时） | 期权等 | ⚠️ A2 COT 仅 gold；无期权链 | 计入 G-X4 | 按覆盖加入期权（§19） |
| 交易日历 | 半日/假日/DST | ❌ 同 G-X1 | **G-X1** | NYSE 官方日历 |

### 2.6 缺口计数（按视图，跨视图重复项按视图各计一次）

| 视图 | 缺口行数 | 缺口编号 |
|---|---|---|
| CRYPTO 周线 | 4 | G-W1、G-W2、G-C1、G-M1 |
| CRYPTO 日线 | 3 | G-C1、G-M1、G-V0（RWA/指数代理禁算真实 VWAP，约束型）— 另 §5-G1 身份硬编码 |
| CRYPTO 4h | 4 | G-V1、G-V2、G-M1、（背景继承 G-W1/G-C1） |
| 大宗／美股周线 | 5 | G-X1、G-X2、G-X3、G-X4、G-X5 |
| 大宗／美股日线 | 4 | G-X1、G-X2、G-X3、G-X5 |
| **合计（去重后独立缺口）** | **12** | G-W1、G-W2、G-C1、G-M1、G-V0、G-V1、G-V2、G-X1、G-X2、G-X3、G-X4、G-X5 |

---

## 3. 交易日历现状

| 日历族 | 现状 | 证据 |
|---|---|---|
| crypto-24x7 | **无日历实体**。加密行情视为连续交易（OKX/Gate 无交易时段概念）；合同 `Series.session` 有 "24x7" 字符串位（trading_workspace.py:104），`Instrument.calendar_id` 需要 P01.1/P01.2 提供 "crypto-24x7" 身份与「缺一日整周不可用」规则 | `source/app/schemas/trading_workspace.py:88,104`；A01 规则在 `research_horizons.py` 以校验形式存在而非日历数据 |
| 周K聚合（周一 00:00 UTC 起 7 完整日线） | **已实现为派生计算**：`services/research_horizons.py:13-50`（WEEK=7×DAY、MONDAY=4×DAY 周一对齐；仅收 7 根完整日线的周，内部缺日整周失效，边缘不完整周剔除）；`schemas/research_weekly_contacts.py:12-13` 同一 Monday 锚定（WEEK/MONDAY 常量、`reference_timeframe="1w"`）。但该实现**只读 archive、不发布**（模块 docstring「GET reads archives only, never fetches or publishes」），与 P01.2「周K成为可独立读取的发布输入」仍有发布层缺口。另存 legacy Gate 原生 `1w` candle（`core/timeframes.py`、`services/market.py` 直接向 Gate 拉 1w）——未经 A01 校验的第二口径 | `research_horizons.py`；`research_weekly_contacts.py`；`tests/test_research_horizons.py` 覆盖聚合 |
| 美股（NYSE） | **代码内无 NYSE 交易日历**。仅有：宏观事件时刻按 `ZoneInfo("America/New_York")` 折算（macro_public_parser/registered_fomc_parser/research_fomc 等）；SPY/QQQ 日频报价代理（A4）。无假日表、无半日（early close）处理、无开盘/收盘时刻模型 | app 范围 grep 无 nyse/half-day/early_close/DST 交易时段命中；holiday 相关仅 SSE 2026 日历（cn_etf_calendar.py）与知识百科文案。P00 清单④「大宗/美股无完整产品、交易日历、历史价格合同」 |
| 商品日历 | **无**。CFTC COT 仅黄金持仓报告（A2），无合约日历/换月（roll）处理；EIA 发布日历未接（§19「选能源后才接EIA」）。`market_state_engine.py` 的「换月」字样属 BTC 衍生品语境，非商品期货日历 | A2；§19 商品行 |
| A股（对照参考） | `services/cn_etf_calendar.py`：SSE 2026 休市表（交易所公告核验、UTC+8、未知年份返回 calendar_unavailable 停用卖出）——是仓库里**唯一**的交易所交易日历实现，可作 P01.2 日历机制的参考形态，但覆盖市场不同 | `cn_etf_calendar.py:14-33`；tech-debt 20261030「季度执行日历只包含 2026 年」 |
| 美股休市/半日/夏令时 | **全部缺失**。夏令时目前只通过 zoneinfo 间接作用于宏观事件的 NY 日期校验（如 fomc local_date 校验），没有任何交易时段/半日规则；P01.2 验收点「市场假期、夏令时反例全通过」当前无实现基础 | 见上两行 |

---

## 4. 单位与乘数风险点

| # | 风险点 | 现状 | 证据 | 影响 |
|---|---|---|---|---|
| M1 | OKX SWAP 成交量=合约张数，`ResearchSeries` 无乘数字段 | `ResearchCandle.volume` 注释「Base currency for SPOT; contracts for SWAP」；张数→币/USD 需 `ctVal`×`ctMult`，该换算目前只存在于流动性解析路径 | `schemas/research.py:63-64`；`services/research_liquidity_parser.py:60-62,149` | RVOL20/周量/AVWAP 在 SWAP 序列上不可信，直到乘数登记（A01：交易量为合约张数时先确认乘数） |
| M2 | OKX 流动性路径已核验乘数，但只覆盖 book/trades 快照 | ctVal/ctMult 换算 USD 名义已实现 | `research_liquidity_parser.py:140-199` | 可作为 P01.3 乘数登记的现成数据源，但未提升为序列级事实 |
| M3 | Gate.io：futures volume=张数，`quanto_multiplier` 只在合约快照读取 | `get_futures_contract` 返回 quanto_multiplier/multiplier，默认 "1"（缺失时静默按 1） | `gateio.py:114-125` | 缺乘数字段时静默取 1 与 A01「先确认乘数」冲突，登记时须改为显式缺失 |
| M4 | CoinGlass 混单位：taker 量 USD、OI 基础币/USD 双口径 | `unit="USD_and_base_coin"`、`oi_unit=asset`；research 用 `unit=usd`、participation 用 `unit=coin` | `coinglass_flow.py:79-90`；`coinglass_research.py:213-217`；`coinglass_participation.py:211-212` | OI 变化若跨口径相减会把重估当持仓增长；flow docstring 已声明用币本位 OI 防此，但登记需明确每序列口径 |
| M5 | 指数/现货代理（XAUT_USDT、NAS100_USDT、QQQX_USDT）无核验成交量与乘数 | 仅有价格序列，无量或量口径未知 | A5；P00 清单④（XAUT≠黄金现货） | A01 明令「无可核验成交量的指数/现货代理不强行计算真实 VWAP」——这些代理在五视图中只能做价格/相对强弱，不得进 AVWAP/RVOL |
| M6 | A股 ETF：volume/amount 单位（份/手/元）未在适配器声明；未复权 | CSV 解析原样存 Decimal，docstring 明示不建模分红/公司行动 | `cn_etf_history.py:1-16,246-276` | 大宗/美股视图如复用 ETF 量能需先核验口径；未复权价格不得用于含分红的真实收益 |
| M7 | ETH 队列单位 ETH（明示 never ×32）；Coin Metrics 原生币；funding=百分点 | 各源单位已写入 `EvidenceFact.unit`，属已登记良好实践 | `research_public.py:90-92`；`coinmetrics_parser.py` METRICS | 无风险，但说明单位登记应统一到 P01.3 来源能力表 |
| M8 | okx_strategy_statement 数量为报单口径字符串，不推断成交 | quantity_reported 保留原样 | `okx_strategy_statement.py:101` | 不得当作 fill 量用于 PnL/量能 |

---

## 5. 已知缺口登记（引用出处，不重复实测）

| # | 缺口 | 出处 | 归属 |
|---|---|---|---|
| G1 | ResearchSeries 硬编码四币（BTC/ETH/HYPE/OKB）、provider=okx、quote=USDT、timeframe 仅 1d/4h | `source/app/schemas/research.py:38-61`；P00 清单④缺口表第 1 行 | P01.1 合同扩展（W1-A）；P01.3 来源登记以解除硬编码为前提 |
| G2 | 东方财富持续可用性未证：2026-10-31 显式 direct/proxy 探测均连接失败，后台重试曾获 1 只标的，其余降级新浪 | `docs/tech-debt-execution-20261030.md`（ETF 段「源的持续可用性尚未获证」；`debt-etf-raw-probe-20261031-03`、`debt-etf-live-worker-20261031-04/05`） | P08/P01.3 来源健康登记（降级路径已有：新浪兜底） |
| G3 | BGeometrics 小时配额 8/10 次两种公开描述不一致；且仓库内**无 BGeometrics 适配器**（仅 §19 候选） | 算法合同 §19（服务页/条款页引文）；全库 grep 无 bgeometrics 代码 | P07（BTC 链上）；接入前须按实际账户合同/响应保守限流 |
| G4 | CoinGlass 实际 Key 权限、单位、范围未逐端点核验；专门 CVD 接口需更高计划起步 | §19「OI/费率/主动成交」行 | P01.3（配额/权限登记）、P07 |
| G5 | 大宗/美股无完整产品、交易日历、历史价格合同 | P00 清单④缺口表；本盘点 §2.4/§2.5 证实（NYSE/COMEX 日历、半日/DST、roll 全缺） | P08.1/P08.2 |
| G6 | 周背景 ≠ 独立周线交易模型：周K只有派生实现、无发布输入 | P00 清单④缺口表第 2 行；本盘点 §3 证实 research_horizons 只读不发布 | P01.2（周K发布） |
| G7 | OKX 盘口/成交可见统计上限 8 次/15 分钟；直连超时、代理可用（8 次直连超时/16 次代理成功，服务器时钟领先约 2.7s） | `docs/crypto-research-closure-audit-20261020.md`；`docs/crypto-research-data-coverage-20261019.md` | P01.3 配额登记；采集频率预算 |
| G8 | COT 统计时刻早于公布时刻，须按官方 ReleaseSchedule 登记可知时间——现 cftc provider 未见该登记 | §19（COT 行）；`services/macro/providers/cftc.py` 现状 | P01.3/P06 |
| G9 | 美股执行参考价时效候选 60s、首批大宗/美股工具、杠杆/风险参数等未定 | P00 清单待定项表（#1、#11 等）；roadmap §17 | 产品裁决，未定前 fixture 先行 |

---

## 6. 对 P01.2 / P01.3 影响最大的 3 个缺口

1. **G-X1 大宗/美股交易所日历整体缺失（NYSE/COMEX 假日、半日、夏令时、换月）**——P01.2 的「市场日历及收盘规则」在代码里没有任何可复用实现（唯一交易所日历 A8 是 SSE 2026，与目标市场无关），「交易日历定义的周K」与「有效交易日K」两条视图输入都无从落地；P01.3 的来源登记也就没有 calendar_id 可挂。
2. **G-W1+G6 周K无独立发布输入，且 G1 身份硬编码未解除**——P01.2 的交付物（完整周K发布）目前只有 `research_horizons.py` 的只读派生；同时 ResearchSeries 锁死四币/OKX/USDT/1d/4h，使任何来源登记都只能登记一个被硬编码裁剪过的世界。P01.2/P01.3 都以 P01.1 合同解除硬编码为前置。
3. **G-M1 合约乘数/成交量口径分散且未登记**（OKX ctVal/ctMult 只在流动性路径、ResearchCandle SWAP 张数、Gate quanto_multiplier 缺省默 1、CoinGlass usd/coin 双口径、A5 代理无乘数）——A01 要求「交易量为合约张数时先确认乘数；无可核验成交量的指数/现货代理不强行计算真实 VWAP」。乘数不进 P01.3 来源能力表，RVOL20/AVWAP/周量三类输入全部不可信，周K发布（P01.2）的量能字段也会带着未声明口径出厂。

---

## 7. 汇总计数

- §1 来源能力表：**16 行**（integrations）；§1A 相邻入口：**8 行**。
- §2 五视图缺口表：24 个（视图×输入）检查行，**去重后独立缺口 12 个**；按视图缺口计数：CRYPTO 周 4、CRYPTO 日 3、CRYPTO 4h 4、大宗／美股周 5、大宗／美股日 4。
- §3 日历族：6 项（crypto-24x7、周K聚合、NYSE、商品、A股对照、休市/半日/DST）。
- §4 单位/乘数风险点：**8 项**（M1–M8）。
- §5 已知缺口登记：**9 项**（G1–G9），其中 3 项为任务书点名（G1 ResearchSeries 硬编码、G2 东方财富持续可用性、G3 BGeometrics 配额不一致）。

> 验收对照（任务卡）：G-D01 边界输入清单草案 → §2（视图×输入×缺口×候选来源）；
> G-D04 来源能力表 → §1/§1A。本盘点未改任何源码/测试/配置/其他文档，未执行 git，未调用外部 API。
