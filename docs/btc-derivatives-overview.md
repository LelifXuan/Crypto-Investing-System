# 衍生品概述读模型

## 2026-11-19 价格、持仓与实际结算费率

`GET /api/v1/btc-derivatives/dashboard` 的既有图表
`futures.charts.leverage_pressure_timeline.datasets` 兼容追加 `Funding Rate`：
`display_label=日均结算费率`、`y_axis_id=y_funding_rate`、`value_format=percent`。
原生比例仍以原单位输出，显示时乘100并保留四位百分比小数，不是单次8h费率。
使用既有完整UTC日核验后的日均值；不要求Z基期就绪。原 `Funding Z` 仍保留供兼容，
前端有实际费率时优先显示实际费率；旧发布只有Z时按原名显示。没有持仓和费率时不画
价格单线，保留可切换历史窗口的紧凑缺失态。单平台OI以USDT名义金额显示，不能视作
全市场持仓或合约数量。通用图表DTO/OpenAPI结构不变，未新增端点。

默认30D，以历史最后闭合UTC日截止；旧日度数据与新数据混合时也不能用当天未闭合
日期破坏窗口可用性。内部缺口和真实零值继续保留，不补造OI、日均费率或Z值。

## 2026-10-30 观测、组装与发布时间分离

REST仪表盘兼容追加`data_clock_version: string | null`，当前为`btc-source-clock.v1`。
`data_timestamp`只来自实际观测输入；`generated_at`仍是页面生成时刻，两者不互相补值。
原归一化期权记录追加`observed_at`和`observation_clock_basis=source/received`，原
`collected_at`保存贡献输入的原始取回UTC，不再在缓存重读时重写为当前时刻。单来源
期权优先保留原生时钟；缺失/不可信时使用原取回时刻并明确received。OKX summary
只有实际贡献IV、Greeks或价格转换参照时才影响观测；目录与无关字段不推进时钟。

缓存JSON私有`_cached_at`为保存时刻，不进入REST或市场事实。缓存读取TTL按此时刻
计算，旧格式兼容原时间；数据本身仍受既有硬时效保护。仅有LKG时不重写保存时刻，
未知时钟不制造新观测或新日度记录。价格、完整UTC闭合小时窗及其独立旧值仍可阅读。
重复组装相同原输入不改变归一化记录，既有内容哈希避免重复归档。

各图`metadata.updated_at`按实际期权、基差、持仓或历史输入范围确定，历史日线继续
保留原生字段时钟。新日度研究点保留观测范围及`option_observed_at`；归档captured_at
为实际计算/发布时间，不把计算结果假装早已发布。页面缓存的snapshot_at是发布时刻，
data_ts/source_updated_at保持原观测时刻，未知为空。旧归一化/页面缓存仅在读副本
撤下未经核验的时间并自动跟踪既有刷新；不改原JSON或历史事实，不新增取源接口。

## 2026-10-30 Deribit同源指数与基差

上游新增一个公开`GET /api/v2/public/get_index_price?index_name=btc_usd`，内部端点名
`btc_index`，TTL为60秒，沿用既有刷新批次、并发限制、缓存及退避。独立原生OI采样仍
只读`future_book`。`GET /api/v1/btc-derivatives/dashboard`的`FuturesRow`兼容追加
`index_price: decimal string | null`；无数据库变更。OpenAPI由DTO生成。

BTC反向合约输入版本为`deribit-btc-inverse.v1`。book的USD持仓已是原生面额，不再乘
价格。严格核验BTC/USD、实际日期、重复冲突和`creation_timestamp`，逐行独立降级。
线性合约只在名称与quote一致时承认BTC数量，乘价形成原USDC/USDT金额；不扩展当前
`currency=BTC`的反向合约采集范围，也不把线性金额当USD。

指数来自`result.index_price`，不使用`estimated_delivery_price`或期权模型underlying。
`field_timestamps.index_price`为该响应原取回UTC，`field_clock_basis.index_price=received`；
`usOut`是服务器响应时刻，只用于拒绝异常/重放输入，不标成指数tick时刻。指数取回与
合约来源时刻相差≤60秒才按原公式`(mark-index)/index`形成基差，计算使用Decimal，
比例在读模型中沿用浮点接口。两个原时刻与完整公式来源随记录保留。

指数失败时独立保留价格、OI及费率。基差LKG恢复原指数/比率/时刻，不用新标记价重算；
含旧值的基差可在明细阅读，不进入当前曲线。已发布页与归一化缓存仅在读副本撤下未
核验的旧基差和线性错误USD金额，保留IV、有效持仓和其他独立证据，并跟踪既有刷新任务。
不抓源、不写库、不重写归档或原JSON，不增加方向投票。
依据：[指数接口](https://docs.deribit.com/api-reference/market-data/public-get_index_price)、
[合约摘要](https://docs.deribit.com/api-reference/market-data/public-get_book_summary_by_currency)、
[JSON-RPC响应时间定义](https://docs.deribit.com/articles/json-rpc-overview)。

## 2026-10-30 Hyperliquid BTC报价与取回时钟

`GET /api/v1/btc-derivatives/dashboard`的`FuturesRow`兼容追加
`field_clock_basis: {字段名: "source" | "received"}`（缺省为空）。与
`field_timestamps`一起描述UTC时刻的来历；Hyperliquid `metaAndAssetCtxs`没有原生
时间，使用该原始响应的取回时间并标记`received`。缓存命中、归一化与LKG恢复不推进
时钟，`provider_timestamp`保持空。OpenAPI由DTO自动生成。

固定默认DEX BTC的输入版本为`hyperliquid-btc-perpetual.v1`，报价和名义持仓为USDT，
USDC为抵押币。`native_open_interest`为BTC；`open_interest_quote`为同响应BTC数量
乘USDT标记价，`volume_24h_quote`保留原`dayNtlVlm`，USD字段保持空。元数据与上下文
必须等长、BTC无冲突且未下架；不借用另一条目的价格或数量。原生小时费率不缩放。
`basis_pct`只在同上下文`markPx/oraclePx`都有效时形成，`field_sources`保留公式和
预言机身份；缺失时不从USD期权价格补齐。此为描述性读数，不新增方向投票。

旧缓存仅在读取副本撤下未经核验的USD转换和跨币种基差，保留有时钟的价格/费率旧值；
历史JSON与采样事实不回写。不新增端点、刷新频率、任务或用户维护控件。
依据：[Hyperliquid合约规范](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/contract-specifications)、
[Info API](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals)、
[资金费率规范](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/funding)。

## 2026-10-30 来源请求预算与Binance当前资金周期

不新增本系统REST接口或DTO。`EndpointSpec.force_refresh`是内部取源策略：即时行情
保留force能力，三个目录TTL为6小时，七个历史接口为既有15/30分钟，新增上游
`GET /fapi/v1/fundingInfo`为60秒。普通页面重建不越过这些TTL，过期/损坏时重抓；
原`POST /api/v1/btc-derivatives/sources/probe`明确诊断可绕过raw缓存，但仍遵守所有
平台限制。同一adapter的并发同身份请求共享一次HTTP与原取回时钟；一个读者取消
不影响其他读者，最后读者取消时回收底层任务。请求身份包括方法、路径、参数及body，
不同请求不混合。默认页面采集和OI采样使用同一个collector；无跨进程去重声明。

Binance fundingInfo只返回调整过的合约；仅当明确包含BTCUSDT、整数小时周期一致、
原取回时钟与premiumIndex.time相差不超过60秒，且nextFundingTime落在周期允许范围
时，透传已存在的`funding_period_minutes`、`funding_rate_kind=current_period`与
`funding_settlement_at`。lastFundingRate为官方latest funding rate，按原值读取；不是
已锁定的未来结算金额，不按小时外推。只有已核验8h本期输入进入funding-period.v1的
既有比较；其他周期逐行阅读，阈值保持。重复冲突、未知周期、元数据过旧/来源失败不
推断8h，不借历史间隔反推，原费率/价格/OI独立保留。

`field_timestamps.funding_rate`为premiumIndex原生时间；`funding_period_minutes`为
fundingInfo原取回UTC，其`field_sources`明确标明original receipt，缓存重读不推进。
HTTP全成功而周期/含义缺失时，`source_status[].missing_fields`如实列出并保持partial。
OpenAPI沿用既有资金费率字段，变更的是经核验的输入覆盖，不改旧快照或冻结规则。
依据：[Binance官方市场数据合同](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data)。

## 2026-10-30 日度历史来源与统计合同

`GET /api/v1/btc-derivatives/dashboard`的`futures.charts.leverage_pressure_timeline`
兼容原内部series label和数据键，`ChartDataset`在OpenAPI追加：

| 字段 | 含义 |
| --- | --- |
| `display_label` | 可空显示名称；缺失时沿用内部`label` |
| `observed_at` | 与`data`同索引的原生UTC字符串/null；未知或日统计量不伪造单一时刻 |

历史来源独立于当前`perps`：`metadata.providers/primary_provider/source_caption`
从历史记录确定，`updated_at`为其可核验原生输入最大时钟。`metadata.history_contract`
追加`version=btc-history-view.v1`、`state`、`bucket_precision`、`window_as_of`、
`price_kind`、`oi_scope`、`quote_currency`和`funding_formula_version`。日度桶为日期精度，
`window_as_of`是最后已闭合桶日期，不是页面生成时间。没有原生输入时不借当前合约时间。

Binance历史为`provider=binance_futures`、`instrument=BTCUSDT`、
`product=USDT_PERPETUAL`、`history_contract_version=btc-native-daily-history.v1`。
兼容`spot_price`实际来自markPriceKlines日K收盘，不代表现货；兼容`aggregate_oi_usd`
来自该symbol的sumOpenInterestValue，不代表全市场聚合或USDT兑USD换汇。显示名称和
单位分别为BTC标记价、Binance OI及USDT。金额保留Decimal字符串，图表值仅在显示投影
转为有限数值；原始值、单位及字段时间不改写。日K必须在该接口原始取回时间前已闭合，
OI为原生期末时间；多接口取回时钟各自核验，缓存跨日重读不能晋级旧的未闭合K线。

`funding_zscore`公式版本为`daily-settled-funding-z.v1`。当日均值来自完整UTC日的
Regular结算样本，Z为`(当日均值-此前30日均值的平均值)/此前30日均值的总体标准差`。
前30日须连续、完整且观测结算节奏一致；缺项、冲突、零方差均为null。前后实际锚点
确认完整性，节奏核验容忍±1秒落账抖动，保存原始fundingTime，不将其修改为整点。
`funding_basis`保留当日样本、原始锚点、观测间隔、基期输入、均值、标准差及版本。
这只是实际结算历史的描述，不是当前`funding_period_minutes`合同或方向门禁。

历史批次一次写cache；部分新响应保留同日同产品已核验的旧字段和原生时间，注明
`retained_history_fields`。原始新批次独立追加`native_history_1d`归档，保留400天并受
既有磁盘配额约束；不能把cache保留投影追加为新事实，legacy不晋级到该新类型。
旧发布页只在读副本撤下未核验的Z、错误来源/时间，保留有效价格和持仓；不改历史文件，
不增加GET取源、写库或任务。原日度历史来源失败继续保留独立有效项与缺口。

前端以闭合桶计算可用窗口，图例使用display_label，裁剪data时同步裁剪observed_at；
tooltip使用字段原生UTC。原生历史不走跨零插值，也不连接缺口；全空序列不画专用轴。
Binance公开OI统计仅提供最近一个月，90天价格/资金费率不代表有90天OI；更早OI依靠
实际归档积累，不插补。依据：[Binance官方市场数据合同](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data)。

## 2026-10-29 轻量模式原生持仓量采样

`research_public_worker`默认启用独立`NativeOiSampler`。合同为`native-oi-sampling.v1`，
复用一个`btc_native_oi:sampling:v1`任务和各平台持久化5分钟节奏，最多3个平台并发、
每平台45秒截止。默认控制文件为`data/btc_derivatives_source_control/native_oi_sampling.json`，
与历史事实分开；损坏状态明确报错，不清空截止。worker关闭、外部读取关闭或live关闭
时不采集。其他公共来源调度失败不阻断该采样，应用取消时不再创建新任务。

仅调用已接入的Deribit future_book、OKX两产品OI、Bybit linear_tickers、Binance
open_interest、Bitget ticker（必要时独立OI回退）、Hyperliquid meta_and_contexts。
同原页面复用原生数量定义、缓存和来源退避，`force=False`；不额外抓期权、历史或
策略数据。新HTTP/缓存复读共用原接收时间，未知原生时钟不改成当前时间。

有效观察追加至专用`native_oi_sample_5m`归档，7天保留及既有配额；页面完整快照和
完整来源健康文件不写入，避免只采OI时抹掉价格/资金费率/期权。同一归档根的文件
与SQLite索引写入、维护共用完整writer边界，线程发布取消仍须等待收尾。逐平台
失败单独记录，全部失败任务不得报告成功；无历史基准继续保留缺口。

这条链路积累后续真实样本，不代表已补齐过去24h，也不改冻结方向或美元OI聚合。
没有操作用户运行实例；自动调度需要实际运行更新后的应用和对应worker。

## 2026-10-29 来源退避与可读性

`source_status[]`的`ProviderStatus`兼容追加`retry_after_at`（平台截止UTC或null）、
`backoff_reason`及`endpoint_retry_after`（接口名→截止UTC）；OpenAPI同步DTO。
平台限制显示`circuit_open`，接口局部限制保留partial；截止经过后不继续冒充活动封禁，
最后一次失败/成功的原时钟仍保留。GET中的健康投影不写回文件，也不调用上游。

- 强制刷新也遵守限制；已排队请求在取得并发名额后重新检查，每次重试前再次检查。
  HTTP418/429、Binance -1003/-1015、Bybit 10006/10009、Deribit 10028及OKX 50011
  不作同轮连续重试。OKX明确接口限流按接口保存，未知HTTP429按平台保护。
- 有效Retry-After支持秒数及HTTP日期；Binance原生封禁截止与Bybit限流reset保留。
  没有可靠截止才使用内部退避：普通限流60秒，418一小时，403/451等30分钟；不是
  市场数据观测时间或宣称交易所固定封禁时长。普通瞬时失败最多两次，相隔1秒，之后
  接口级30秒起、最长15分钟指数退避。截止后只允许一个恢复探测，取消后可重新接续。
- 控制状态单独持久保存到data/btc_derivatives_source_control，不随raw缓存清理。
  旧回执只导入一次，显式未来截止优先；已知过期的旧失败不重置成新封禁。损坏主
  状态关闭网络访问并留下明确日志；有效修复后自动重读。内存有效限制不因保存失败
  消失，相关错误保留日志。控制状态不是可修改的历史交易事实。
- 缓存命中、排队中止和被限制的请求不推进网络成功/尝试时钟；HTTP200业务错误也
  不当作来源成功。HTTP与业务信封成功仍不代表关键行情字段完整。网络异常原文为空
  时，错误仍保留provider/endpoint及异常类型。各来源与同合约LKG继续独立降级。

依据：[Binance USDⓈ-M总则](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/general-info)、
[Binance错误码](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/error-code)、
[Bybit限流](https://bybit-exchange.github.io/docs/v5/rate-limit)、
[OKX接口限流](https://www.okx.com/docs-v5/en/)、
[Deribit错误码](https://deribitexchange.gitbooks.io/deribit-api/content/rpc-errors.html)。
来源退避修复本身不启动长期采样；独立采样接续见上节，不补造24h历史或改变冻结交易规则。

## 2026-10-29 逐合约原生持仓量比较

`futures.rows[].oi_comparison`兼容追加为可空的`ContractOiComparison`，OpenAPI由DTO
声明。与旧`oi_change_pct`独立：旧字段继续保留其USD变化语义，不以新数量变化填入。
`formula_version=native-oi-sampled-24h.v1`，`decision_use=descriptive_contract_only`。

- 记录provider/instrument、原生unit/measure/source_field、clock_basis、start_at/end_at、
  start_value/end_value、change_pct和起点archive hash。数量及比例以Decimal保留，JSON
  为字符串。比例为`(end_value-start_value)/start_value`，基期必须大于0，末值0有效。
- 同provider、instrument、产品、expiry、单位、字段定义及时间口径才能配对；不跨平台、
  不滚动到新合约。24h为目标采样窗口，允许±15min；选择距离目标最近的原始观察，
  距离相同时冲突保持未知，不插值。前台显示实际时长，不能宣称精确24小时收益或资金流。
- 使用`futures-oi.v2`原生BTC数量、OKX合约张数或Deribit反向固定USD面值。当前/历史
  retained值、错误单位、未核验时钟及不精确浮点归档不参与。来源观察与接收应在允许
  采集延迟内；Hyperliquid使用原始raw取回时刻，缓存再次解析不刷新时钟。
- collector发布路径在线程读取24h目标附近的`native_oi_sample_5m`及兼容`perp_snapshot_15m`分区；SQLite
  `mode=ro`，不初始化/迁移旧库。核验路径边界、信封、行数和内容哈希，最多256分区、
  单份解压2MiB、合计32MiB。损坏或超预算记录明确日志，只使比较不可用，当前价格/OI
  保留。GET与只读研究背景只消费已发布比较，不启动历史扫描、网络、写库或任务。

比较不进入`aggregate_oi_change_pct`、price_oi_regime或跨页方向引擎。独立Bybit/Binance
原生小时历史的`futures.price_oi`仍遵守原精确24h合同，不与此采样比较互相替代。
2026-10-29只读检查实际归档共12份合约快照，缺昨日同期；本批捕获真实响应回放仍
返回null而非伪造0。此后已接入来源退避与默认轻量模式独立采样，实际持续运行覆盖仍须单独核验。

## 2026-10-29 原生资金费率周期

`GET /api/v1/btc-derivatives/dashboard` 的 `futures.rows[]` 兼容追加以下字段，
OpenAPI由DTO同步声明；旧响应仍可读取，缺字段不假定八小时。

| 字段 | 内容 |
| --- | --- |
| `funding_period_minutes` | 原生费率的时间单位，1–1440分钟或null；不等于连续支付的结算频率 |
| `funding_rate_kind` | `current_period`、`next_period`、`accumulated`或`unknown` |
| `funding_settlement_at` | 上游给出的相关结算UTC时刻或null；不以接收时间补造 |
| `funding_contract_version` | 已按此合同解析时为`funding-period.v1` |

原始`funding_rate`不缩放。Hyperliquid按1h本期读数；Deribit的`funding_8h`保留为
8h累计，不能冒充瞬时本期费率。OKX从原生method及资金时刻识别周期/含义；Bitget
使用同合约、相差不超过60秒的ticker及funding响应，或同份funding数据；Bybit使用
ticker的fundingIntervalHour。没有这些字段时保留原值并明确未知；Binance尚不默认8h。
资金费率及其周期、含义、结算时刻、版本作为同一LKG原子组恢复，原来源时钟保持。

`futures.metrics.funding_contract_version`及`funding_comparison`记录480分钟、
`current_period`、输入/纳入合约数及complete/partial/unavailable。只有已核验、
非交割、非保留旧值的同口径合约进入当前平均、中位数、离散度及截面Funding序列。
缺样本时统计量为null，拥挤信号为缺输入；原±0.0003阈值保持。小时值不乘8，累计值
不与本期值混合。日度均值/Funding Z另按2026-10-30历史合同，不据此推断当前资金周期。

旧发布缓存仅在读取副本中移除不安全混合统计和相应Funding判断，复用原状态组合器，
保留独立价格/OI/期权/基差输入、逐行原始费率与原时钟；标stale，原JSON不重写。
研究背景只读路径不抓源、不写库、不创建任务；正常页面继续沿用既有稳定去重刷新。

原始字段依据：[Hyperliquid资金费率](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/funding)、
[Deribit book summary](https://docs.deribit.com/api-reference/market-data/public-get_book_summary_by_currency)、
[OKX资金周期与method](https://www.okx.com/docs-v5/log_en/#2023-12-20)、
[Bitget合约公开市场接口](https://www.bitget.com/docs/catalog/classic-contract-market/classic-contract-market)、
[Bybit ticker](https://bybit-exchange.github.io/docs/v5/market/tickers)。

2026-10-29 兼容追加`futures.rows[].retained_fields`：字段名→原观测/接收UTC时钟。
该映射标识供阅读的旧值；`field_timestamps`继续只承担已知原生/派生输入时钟，未知
来源时钟不补造。旧值不参与当前汇总、OI变化或图表。来源健康的`cache_state`可为
`retained`或`partial_retained`，不会把失败平台改为成功。持仓覆盖兼容追加
`retained_amount_rows`计数。归档仍保存新输入，保留值不会被再次归档为新观测。
`GET`读取已发布快照副本时亦按2小时上限到期旧值，原快照及生成时间不改写。
`futures_read_model`复用既有基差公式，期权链不可用时仍返回期货/永续自身可计算的
基差和当前汇总。前台按产品显示适用字段，无有效配对时不显示空的OI变化列；原生
历史配对遵守上节合同，不以当前刷新差值冒充历史变化。

2026-10-29 合约输入修复：`GET /api/v1/btc-derivatives/dashboard` 的
`futures.rows[]`兼容追加`field_timestamps`（字段名→真实UTC观测时间）与
`field_sources`（字段名→原始端点/字段）；OpenAPI由FuturesRow模型同步声明。
旧快照两项默认为空，不补造来源时间；价格与OI仍输出精确十进制字符串。
Bitget用ticker的markPrice/indexPrice/holdingAmount，正确解析独立OI的对象响应；
OKX分别读取BTC-USDT-SWAP、BTC-USD-SWAP的原生标记价、指数、资金费率和USD OI。
60秒内的mark/index方可组成这两家永续的基差，缺配对不借期权链中位价填补。
OKX的volCcy24h不再误称为USD成交额；单期funding不适用于交割合约。
来源健康的missing_fields开始反映这两家的字段覆盖，HTTP全部成功并不保证status=ok。
本批没有补造oi_change_pct；原生合约的历史前值与比较窗口仍须独立接入。

`GET /api/v1/btc-derivatives/dashboard` 的 `joint_analysis.overview` 使用
`btc_derivatives_overview.v1`。保持原接口和其他字段；OpenAPI 的联合分析字段已更新说明。
生成入口是 `build_market_state()`，旧的已发布快照在读取时追加当前概述；仅变换响应内副本，
不修改快照JSON、原分析轴或历史归档，也不触发额外网络与多周期重算。

| 字段 | 内容 |
| --- | --- |
| `direction` | `bullish` / `bearish` / `mixed` / `neutral` / `unknown` |
| `label`, `headline` | 内部兼容摘要；前台只映射结构化方向，不展示内部覆盖标签或重复摘要 |
| `coverage` | `complete` / `partial` / `unavailable`，只描述期货价仓与期权方向两项覆盖 |
| `missing`, `cautions` | 具体输入缺口、拥挤/回补/去杠杆风险与既有冲突 |
| `futures_available`, `options_available` | 两类方向输入可用性 |
| `option_direction` | 标准到期日期限共识，优先于所选单个到期日的偏度 |
| `axes` | 四组短结论：价仓、期权方向、关键价位、保护成本；各有可用性 |
| `conditions` | 转多/转空的价仓与期权需求关注条件，不含交易价格或订单 |

价仓的上涨增仓与下跌增仓分别提供多/空依据；降仓仅作为回补/去杠杆风险背景。
期限共识的上行需求/下行保护需求分别提供多/空依据，近远期相反则为分歧。
关键价位轴只有自身现价核验已确认时可补充方向或冲突；单墙、最大痛点、
基差绝对水平、资金费率拥挤、IV和保护成本不独立投票。不生成胜率或买卖指令。

`complete` 不代表所有数据源或Greeks完整。页面另外展示快照UTC时间、stale状态、
期限范围与模型Delta估算；缺失字段不变成中性。前端不从中文句子或图表价格反推方向。
旧快照缺少结构化信号时保持未知，不能凭旧卡片标题恢复交易倾向。

顶部概述批次没有扩充价仓历史或重做跨所OI单位归一化；后续当前金额修复见下节。
期货分支缺少同口径OI前值时，概述继续显示该输入缺口，期权单侧倾向只作为部分依据。

## 2026-10-24 持仓口径修复：`futures-oi.v2`

本节是上述概述之后的独立修复，最终验收见升级执行计划，不扩充历史价仓输入。
根据 [Deribit 官方 book summary 合同](https://docs.deribit.com/api-reference/market-data/public-get_book_summary_by_currency)，
BTC 反向期货与永续的 `open_interest` 已为 USD，不再乘标记价；已识别的 BTC 线性
交割合约使用 BTC 数量乘美元标记价。未知合约或单位保持空，不假设一张等于一币。
`creation_timestamp` 保留为来源时钟，交割合约不纳入永续资金费率平均。

- 采集 JSON 小数直接解析为 Decimal，金额与数量在标准化缓存、领域与 DTO 中保持
  十进制。`futures.rows[].mark_price/open_interest_usd/volume_24h_usd` 的输出为十进制
  字符串或 null；图表和无金额含义的比例仍使用有限数值。OpenAPI 从 DTO 同步生成。
- `futures.metrics.oi_contract_version` 为 `futures-oi.v2`，`aggregate_oi_usd` 为精确十进制
  字符串或 null。`oi_coverage` 记录输入/去重/纳入/排除/缺值行数、覆盖状态、USD币种
  及是否具备可比前值。`data_quality.futures_oi` 同步这些元数据。
- 去重键为交易所与合约，不再用交易所字典覆盖多份合约。重复观察取最新 UTC；
  同时钟冲突剔除，金额缺失不填零。变化率要求每个纳入合约都有同口径前值，不能
  比较不同合约集合的总和；当前没有前值时继续显示价仓待确认。
- 旧标准化缓存只在读取副本中隔离未版本化的 OI；旧发布缓存同时清除该 OI 的
  表格/截面图数值和方向贡献，保留价格、资金费率、期权、独立的 Binance 历史序列
  与原始 UTC 时钟。响应标 stale，沿用去重的后台刷新。原 JSON 和历史归档不重写。
- 新版发布缓存直接读取，不重复构建或刷新。前台挂载已有逐合约表格，REST布局无需
  私有 `auxRenderers` 字段；原有历史 OI 图仍使用其独立历史输入，绝不拼接当前截面。
  缺失百分比显示“—”，真实零仍显示 0%。

覆盖只针对本次收到且单位可核实的合约，不代表全市场或所有交易所完整。
资金费率的跨平台周期、OI单/双边定义、未知合约规格和长期同口径历史仍需后续专项，
本修复不据此新增交易许可、胜率或盈利承诺。正式技能/实图测试和当前来源连通性分别记录。

后续价仓历史的接入门禁：线性合约的美元OI等于本币数量乘价格，价格变化本身就会
改变美元OI，不能直接将美元金额增加命名为新增仓位。需要同合约、同单位/单双方
定义的原生数量前值，或固定共同参考价后的敞口比较；反向合约也须保留固定面值依据。
原生数量变化与当前美元名义金额分别展示，roll/缺规格/缺前值仍为未知。本轮只修复
当前金额口径与汇总，没有补造这一历史方向输入。

同版验收：5673项全量pytest、3项既有可选跳过，12冷启动/11SPA/8压力全部通过；
13份改动Python与全维护Ruff均0，格式/编译/import及136份JS语法通过，内置3.11
68项专项通过。16张fullPage覆盖默认、合约末行和保护/证据/指南展开，实际REST的
202任务、轮询、发布与逐行金额读回通过；原始JSON及数据UTC时刻保持。
当前公开采集与仅用已捕获缓存的REST回归分别留证，见执行计划及外部proof-futures-oi.json。

验证使用隔离后端、最小数据库和明确fixture；状态案例检查多空、分歧、均衡、缺口、
旧快照和模型Delta，刷新/SPA后只保留一个刷新按钮，有限图表序列保持。另用真实归档
核对当前可计算范围，归档样本不是当前行情。浏览器插件不可用，使用仓库Playwright。

## 2026-10-29 单平台24小时价仓读数

在原 dashboard 的 `futures.price_oi` 增加可空的 `PerpPriceOiWindow`，OpenAPI 同步该类型。
旧响应与旧快照仍可读取；新字段随既有采集/刷新发布，不在读取请求内抓源或重建。
`formula_version=perp-price-oi-24h.v1`、
`decision_use=descriptive_named_contract_only`：这是一份具名合约描述，**不参与**原
`futures.metrics`、`joint_analysis.price_oi_state` 或研究工作台的30分钟市场背景判定。
原交易规则、方向引擎、USD OI截面和图表输入保持。

- 从Bybit与Binance的BTCUSDT USDT永续中选择更新的可用配对，同窗优先Bybit；不跨平台
  拼接价格与持仓，不求和、不平均方向。页面明确平台、产品、24h及起止UTC。
- 每平台各读取30条1h持仓与标记价K线，原始缓存15分钟。OI观察点 `t` 对齐起点
  `t-1h` 的已闭合标记价K线收盘；两端相隔严格24h，最新端距采集时间不超过2h。
  形成中的K线、错合约、时钟不齐、冲突重复点、非法金额和零基数都不补成可用数据。
- Bybit两端均有 `singleOpenInterest` 时使用它，否则两端均用 `openInterest`，不混合
  单/双边定义；Binance使用 `sumOpenInterest`。两者单位为BTC，不能把USD名义持仓
  随价格上涨的变化冒充新增仓位。变化率为 `(末值-初值)/初值`，输入和结果保持Decimal。
- 各平台失败不抹去其他可用输入；全部新价仓配对失败时保留原快照中的配对，标stale。
  stale最多保留24h且仍显示原时钟；真实持仓末值为0允许显示-100%，缺失不填0%。
  可用配对按新鲜度和来源选择，仅ready配对按 `price_oi_window_1h` 归档，保留90天。
- 前台不展示“证据不全”或重复的总评；仅期权有方向依据时标题写“期权偏多/偏空”。
  可验证的价仓读数直接展示数值，缺失时保留具体缺项，不能借此宣称全市场方向已确认。

公开来源合同：[Bybit OI](https://bybit-exchange.github.io/docs/v5/market/open-interest)、
[Bybit标记价K线](https://bybit-exchange.github.io/docs/v5/market/mark-kline)、
[Binance衍生品市场数据](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data)。
本轮direct均超时，代理下两平台OI及标记价历史均HTTP200；另一次Bybit当前ticker返回403，
不据历史成功宣称当前行情链路正常。真实来源缓存配对回放与人工fixture验证分别留证。
