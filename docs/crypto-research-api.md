# Crypto 研究 API

## 当前 EMA 计算和解读（2026-11-30）

新价格快照采用 `crypto-price-v3`。每个周期独立使用连续已收盘 K 线和首个收盘价作为 EMA 种子。
`ema-vegas-arrangement-v4` 在至少 52 根时判断主均线排列：EMA6 > EMA24 > EMA52 为多头，
反向严格排列为空头，其他顺序为混合。现价相对 EMA6 的位置单列在 `price_vs_ema6`，
条件帧的快线数值是 `ema_6`。VEGAS 仍使用 EMA12、144/169 和 576/676，完整排列需要 676 根。
周线视图 `complete-utc-week-ema-v2` 按完整 UTC 周计算；日线、4 小时各用本周期收盘数据。

`GET /api/v1/analysis/bundle` 的 `ema_profile_version` 标识实际发布的主均线。
`ema-price-decimal-v3` 使用 6/24/52。可核验的历史 `ema-price-decimal-v2` 保留
30/60/90 原值和原发布 ID，返回 `cache_state=stale`、`decision_state=pending`。
仅有行情或尚无可核验指标时，此字段为 null。

`/api/v1/research/reading-rules` 现返回 `research-reading-v28`。归档读取根据原价格公式选择
均线和价格位置字段，已保存的解读以归档规则重放。公式切换前后的方向差异不能当成相邻 K 线的市场反转。
下列带日期的小节记录相应版本发布时的行为。

## 策略影子验证合同 v3（2026-10-30）

`GET /api/v1/strategy/shadow-validation` 与
`POST /api/v1/strategy/shadow-validation/refresh` 返回
`strategy-shadow-validation-v3`。主模型和影子模型分别计算观测时间跨度；跨度不代表
完整历史覆盖。只有同一输入哈希、同一决策时刻且双方均有有效结果的样本，才可比较。
参与影子判断的 Put/Call OI 必须保留可核验的同来源期权汇总及一致方向；不完整记录从
候选样本中排除，不修改原始事实。缺失结果不记零，真实零保留。

`shadow-outcome-v3` 只采用决策后同来源、时间连续的24根4H数据，要求预定收盘时刻
已经过去且价格有效；将本次读取的原始OHLC和来源保存到新结果。行情表仍可被修订，
这里仅核验时间边界，不声称已核验交易所最终收盘或历史时点可知性。旧结果保留，
但不进入v3样本；可证实的输入通过刷新追加新结果。计算在写锁外，提交时在SQLite
完整writer事务内重查身份，重复刷新不覆盖或重复追加同版本结果。

当前事实中的分数是证据质量而非预测概率，故 Brier 分数为 `null`、校准门槛不通过；
历史覆盖也缺少完整性证明，`history_90_days` 不通过。报告保持 `collecting`，不据
此允许模型切换。既有0.1%往返成本是合并假设，其调整结果及口径保存在结果元数据；
没有独立实测的手续费或滑点，两个对应字段保持 `null`。`net_expected_return` 是该
假设下的历史均值，不代表真实成交或未来收益；方向命中按未扣成本的价格方向统计。
样本的六根K线窗口可能重叠，不能串接为真实净值，`max_drawdown` 保持 `null`，
相关晋级门槛不通过。每个影子样本的安全检查须明确存在且均为真。

统一策略旧快照中的未版本化影子验收结果仅在读取副本中撤回，保持 `collecting` 及
`legacy_validation_unverified`；既有交易判断、机会、原快照身份与历史存储不改变。
读取不新建数据源请求、重建任务或写库；正常发布后使用新合同。

## 多层结构的紧凑发布读取（2026-10-29，尚未切默认消费者）

`GET /api/v1/research/structure/{asset}`，`asset`为BTC/ETH/HYPE/OKB，必须显式提供
`product=SPOT|SWAP`与`timeframe=4h|1d`。沿用研究读取权限与本地无账户模式；不接受
账户、订单、仓位或客户端计算结果。OpenAPI已注册`ResearchStructureView`响应模型。

可选`price_snapshot_id=research-price:<64位小写hex>`绑定图表价格窗口。它与当前来源头
不符时返回409 `structure_price_snapshot_changed`，不创建修复任务；若当前来源已匹配但
结构尚属另一个价格根，则不把那份结构塞到当前图上，返回空结构与同范围任务。未绑定
价格窗口的读取可保留同市场旧发布，始终保留其原`price_snapshot_id`和数据截止。

响应包含：

- `series`：明确平台、资产、产品和周期，不静默替换市场。
- `status`：`ready`、`building`、`stale_revalidating`、`stale`或`source_unavailable`。
  描述可用态，不是市场风险、方向或执行许可。
- `snapshot`：可空的完整`SwingPublication`紧凑合同；新`structure`字段含固定LH/HL参照、
  当前包络模型、同周期几何关系和归档根。旧来源-only发布不充当完整结构结果。
- `source_price_snapshot_id`：当前价格来源身份；未绑定读取时可能与旧结构发布不同。
- `refresh`：可空的既有`RefreshReceipt`；用`/api/v1/refresh-jobs/{job_id}`跟踪。
- `checked_at`、`source_error_code`：有效可用态尝试的核验时间及来源/构建缺口。
  原始K线收盘、来源可用、价格发布、重建、结构发布各自保留，不以任务完成冒充行情更新。

GET只读紧凑发布记录与价格头，不解压完整归档、不拟合、不同步抓源。缺结构或输入变化
时自动创建稳定去重任务`research-structure-v1:{series.key}`，同市场活动任务只有一个。
任务在writer外核验来源、计算与写不可变文档，短事务内复核价格/结构头后原子发布。
来源检查沿用原研究任务，不另开采集链；有缓存价格时先完成该范围可读结构，再等待
来源任务。来源检查90秒、完整操作180秒截止，失败保留同范围LKG，60秒有界退避。
成功检查仍返回旧K线时同样等待下次检查，避免成功轮询反复重建。禁止外部读取的隔离
环境仍可构建已有价格，但旧行情继续为`stale`；不能用新结构发布时间制造fresh行情。

消费者收到成功回执后须绕过客户端缓存重读，并核对源价格身份；关闭或离页中断自己的
请求与轮询，不撤销其他消费者共用的任务。本批尚无默认前端消费者，也无首页预取、
启动预热扩张或新增人工维护按钮；未来接线须覆盖取消、LKG与窗口变化。

发布复用原摆动事件/头/尝试链，不新增另一套发布族、表或outbox。来源-only协议升级
为完整结构时新建带协议身份的谱系，旧记录保持原JSON。采用完整协议后旧调用者不能
降级回来源-only。同源同帧复现复用首次发布，所有后续头变化仍有独立事务见证。

完整归档按64条分块、根最后发布，源码检查点与九种结构数组共享64MiB逻辑预算；
公开紧凑结构限1MiB，超限明确失败，不静默丢形态。引用审计保护全部可达文档并核验
来源、参照与模型重放。当前三档是摆动证据强度，几何关系须独立证明；不代表已完成
父子主次、跨周期层级或三条交易路径，也不产生入场、目标、RR、杠杆和交易许可。

格式/枚举错误422；价格窗口变化409；存储无法读取503。任务失败属于回执与可用态，
不能渲染为看空、价格零或“市场无结构”。


## 宏观首页的只读资产摘要（2026-10-26）

`GET /api/v1/research/market-overview`返回固定BTC/ETH/HYPE/OKB的OKX SPOT UTC日线摘要。
响应包含`formula_version=closed-utc-daily-open-close-v1`、查询生成时间和`observations`；
每项保留asset/provider/product/timeframe/quote、status、snapshot_id、published_at、
bar_open_ms/bar_close_ms、open/close/change_percent及明确error_code。价格和百分比以
十进制字符串输出；变化是最近一根已闭合日K的`(close/open-1)*100`，64位HALF_EVEN。
不表示滚动24小时收益、实时价格、交易方向或事件因果。生成时间不能替代数据时点。

读取验证原发布身份与完整归档输入哈希，最多三条读取并发；不外抓、不重算指标、不写库、
不创建研究任务。缺发布为missing，旧发布为stale，损坏输入为unavailable；单资产失败
不清空其他资产。不借用SWAP补SPOT，也不以其他资产/时间窗补缺项。沿用研究读取权限。

`GET /api/v1/monitoring/macro-overview`保留既有合同和计算，追加snapshot_at、
freshness_state、refresh_task_key。冷缺/过期返回稳定宏观任务引用，客户端完成后绕过
缓存重读并在离页中断轮询。快照时间保留原发布时间；无发布时间则为空。首页不再读取
固定BTC综合监控包，也不发起策略/技术/形态/背离读取；旧接口继续供已有消费者使用。

2026-10-29兼容追加`market_observations`，固定DXY/gold两项，独立于缓存`layers`和
宏观评分。字段为`indicator_key`、Decimal字符串`value_num`、`unit`、`source_provider`、
`source_ref`、`source_product`、`observation_ts`、`time_basis`、`status`（ok/stale/missing）
及固定false的`is_scored`。原宏观快照的snapshot_at、layers及评分不因新报价而变动。
DXY只读后台已保存的新浪DINIW报价，来源北京时间转UTC；FRED DTWEXBGS不同篮子不补位。
黄金只读配置页同一XAUT/USDT日线close，按原source标明永续/现货，时间口径为日K起点。
此GET不抓价格源、不启动DXY或黄金采集任务、不写价格事实；各项独立降级。

## FOMC历史与价格窗口（2026-10-24，已验收）

以下M5合同已接入正式源码及OpenAPI；默认阅读升至v27/33模块并通过同版整批门禁：

- `GET /api/v1/research/fomc-history`：按UTC `as_of`读取已注册决定，最多64条；
  使用`registered-fomc-document-v1`独立核验原文、区间、动作、身份与首次可知时间。
- `GET /api/v1/research/fomc-context/{asset}`：`product`、`as_of`及可选
  `four_hour_snapshot_id`/`day_snapshot_id`绑定同市场价格；前序比较使用
  `previous_as_of`和对应`previous_four_hour_snapshot_id`/`previous_day_snapshot_id`。
  当前/前序各最多8个已知决定，4H与日线观察分别返回，缺覆盖保持明确状态和null。

GET不抓取、补采、创建任务或写事实，viewer可读。公告发布时间、首次可知时间、
价格发布时钟及请求截止分别核验，不能把后来导入的历史当作当时已知事实。
v27在已有阅读保存接口上追加FOMC证据，33份代码拥有的纯规则随原输入留档，
旧30模块不改。v5压缩完整还原后仍走原v26核验链及新政策原档重建，不接受浏览器
自行改写的政策结论；缺行情不会生成0价格、多空方向或执行许可。整个可选FOMC族
同时缺省时表示不可用，原wire输入仍原样留档；只给出族值或错误标记之一则拒绝。

8个真实保留范围已在开发环境和内置3.11完成保存、精确重试和读回；8新留档/8旧请求
通过浏览器离线重算及清理。280项相关和279项内置Python测试通过，最大合成丰富输入
在既有预算内完整往返。正式1426份同版源码5914项pytest、12冷启/11 SPA/8压力通过，
3项既有可选跳过、0警告；219项内置3.11专项通过。无接口拦截或规则/static替换的完整
应用在2560×1440和1280×800完成保存、展开留档与离线重算，以及四种读取生命周期检查。
恢复测试保留一份显式注入503及其console记录，其余异常0；这不代表当前外部来源可用性。
完整证据和后续范围见[执行计划](upgrade-maintenance-execution-20261022.md)。

## 指标刷新路由分离（2026-10-24，已验收）

保留 `POST /api/v1/indicators/refresh` 实际计算行为：必填 `IndicatorCalculateRequest`
JSON，返回 `IndicatorValueRead[]`，缺已收盘分析输入时仍返回明确503。
原先同路径下被遮蔽的监控刷新改为 `POST /api/v1/indicators/observations/refresh`，
返回 `MonitoringSyncResponse`；可省略JSON而使用instrument_id/timeframe查询参数，
传入 `IndicatorRefreshRequest` 时其范围覆盖查询参数。仅同步监控观察并失效观察缓存。
两个入口均需admin/trader/analyst；viewer为403。既有 `/indicators/backfill` 保持。
OpenAPI现分别描述两个实际处理，旧计算入口不会因缺JSON回落成监控同步。
正式同版5819项pytest、12冷启/11 SPA/8压力通过，原重复operation ID警告消失。

## 衍生品刷新与页面恢复补充（2026-10-23）

既有`POST /api/v1/btc-derivatives/dashboard/refresh`的任务操作如果最终仅得到
`data_insufficient`，返回失败任务，error为`btc_derivatives_refresh_no_usable_data`；
不再把空结果标为success，路径/DTO/OpenAPI结构不变。已有有效或标旧快照仍按原语义返回。
页面自动恢复只GET已发布/缓存仪表盘，5秒起退避到60秒，绕过客户端空缓存；实时POST
仍受首次自动尝试/用户点击约束。无数据、当前来源状态和旧可用快照分别呈现。
研究详情的主图和观测独立settle，但资产/产品/价格根/hash/读取截止约束完全保留。

## 实验目录与页面流程（2026-10-23，同版全量门禁已验收）

条件策略对话框新增“实验验证”，沿用现有表单、来源引用和无账户配置口径。页面支持
三族共同参数与UTC分窗、参数尝试、同源三合同及事前机会、显式评估和冻结报告。
新建议仍以单个配置百分比为主结果，上限20%；实验页为可选研究流程，不生成订单。

新增两条OpenAPI路径（前缀`/api/v1/research`）：

- `GET /experiment-catalog`：`ExperimentCatalogPage`包含items、as_of、
  total_indexed_registrations、unindexed_registrations_at_cutoff、snapshot_catalog_id、next_cursor。
  limit 1–50，续页提交原as_of/snapshot_id及cursor。按每租户单调catalog_number分页，
  不用UUID字典序猜测同一时刻先后。目录按索引发布顺序排列，原登记时间另列；补录
  较早登记不会冒充新实验。目录标签与原登记的范围、方向、协议哈希及时间批量核对。
- `POST /experiment-catalog/sync`：`ExperimentCatalogSyncWrite`仅含request_id、limit
  （默认50，1–100）、reason；201返回不可变`ExperimentCatalogSyncReceipt`，包含本批
  catalog_ids、registration_ids和remaining_unindexed。需显式点击，GET不自动补录。
  同UUID/内容恢复原批回执，不能把重试变成下一批；改内容409，源不可读503。

新参数登记与目录项发布共用完整writer事务；任一步flush/commit失败全部rollback。
旧记录保持原JSON，通过显式有界补录纳入目录，indexed_at为实际补录时钟，
registration_recorded_at保留原登记时钟，不伪造历史可知性。目录读权限四角色，写权限
前三角色；两类新事件`research.experiment_catalog.v1`与
`research.experiment_catalog_sync.v1`均schema_version=1，已纳入引用保护，无DDL。

页面上的四步写入不是一个原子批次：三份合同各自追加，随后追加事前清单。页面保留
每步原UUID/内容与已接受回执，响应丢失后不自动换身份、不自动续写；关闭/SPA切页
取消请求，重新打开仅只读恢复，用户显式继续时重试原身份。只有三份合同及清单均
确认才显示完整成功。首次明确拒绝允许修正；曾不确定的请求保持原身份待确认。
参数登记的回执独立于Workbench截止，不能伪造generated_at把它塞回较早研究判断。

机会评估按所选机会分别保存待确认请求，来源/市场不匹配不借用其他价格根。报告
默认保留已知与未知的区别，参数读取失败时保留独立冻结报告并标明参数边界待核对；
展示原分窗、共用退出/成本和覆盖，不推算账户收益、胜率或最优仓位。来源与范围切换
采用AbortController和代次门禁，读取失败保留同范围LKG，跨范围清除旧内容。

本批1349文件同版5585项pytest、3既有可选skip、12冷启/11 SPA/8压力通过；20份改动
与全维护Ruff0，双版编译/import/格式及134份JS语法通过，139项相关/133内置3.11通过。
16真实范围完整UI及目录找回通过，16评估/16报告独立重建；旧96合同和176事实补录
保持，归档问题0，自有实例/精简库回收。实际完成情景0，不表示历史诊断、完整机会
覆盖、MAE/MFE、family或样本外收益已经完成。

## M4 派生结果与冻结报告（2026-10-23，同版全量门禁已验收）

以下六条REST已注册到正式research router，DTO进入OpenAPI。95项相关测试在3.14和
内置3.11均通过；1336文件同版5571项pytest、3项既有可选skip、12冷启/11 SPA/8压力
全部通过，全维护与13份改动范围Ruff均0，双版编译/import通过。此为后端批次记录；
后续完整界面消费者已接工作台并验收，见上方实验目录与页面流程。
只处理已事前登记的无账户`prospective_pit`机会，不把当前归档回算补成历史信号。

| 方法与路径（均以`/api/v1/research`开头） | 输入与返回 |
| --- | --- |
| POST `/experiment-evaluations` | `ExperimentEvaluationWrite`：request_id、opportunity_id、evaluation_snapshot_id、expected_evaluation_id（首条null）、reason；201返回三族`ExperimentEvaluationRecord` |
| GET `/experiment-evaluations/{evaluation_id}` | 返回原始冻结结果，支持带时区as_of；不重新回放、不写库 |
| GET `/experiment-opportunities/{opportunity_id}/evaluations` | `ExperimentEvaluationPage`：items、as_of、total_evaluations、snapshot_evaluation_id、next_cursor |
| POST `/experiment-reports` | `ExperimentReportWrite`仅含request_id、registration_id、reason；201返回`ExperimentReportRecord`，客户端不能挑选结果子集或上传收益 |
| GET `/experiment-reports/{report_id}` | 读取原报告；后续结果不会改写旧报告，不自动生成缺失结果 |
| GET `/experiments/{registration_id}/reports` | `ExperimentReportPage`：items、as_of、total_reports、snapshot_report_id、next_cursor |

两类历史接口limit均为1–50。续页必须同时提交首个回执的as_of与snapshot_id及next_cursor
作为cursor；即使同一UTC时刻追加新版本，旧分页也只读取其固定序号范围。读权限四种
角色，写权限admin/trader/analyst；他租户对象与不存在对象均404。

派生结果从机会绑定的三个合同和原始价格重建，保存实际评估截止、行情发布时间、三族
归一化结果与原因；不接账户、实际成交或客户声称的利润。已知未交易才可为零；等待、
未平仓、源缺失、路径不明或覆盖不足均保持未知。UUID精确重试在源故障时仍返回原记录；
不同内容409，预期结果头冲突409，较早来源不能覆盖较新知识，归档不可读503。

报告显式冻结该参数尝试下的**全部已登记机会**及各机会最新已存评估。缺整份评估也计入
未知分母；客户端不能筛掉不利或未完成机会。单报告最多5000机会，超限明确409，不能
静默截断。绑定清单与输入哈希保留实际选择，旧报告可按原清单和原始数据独立重建。
报告计算在完整writer事务内读取有界本地记录并做纯汇总，期间不取外网、不回放行情。

开发／验证／留出窗按登记的最长结果期限和embargo隔离；报告各族覆盖、未知类别、
已知子集均值、全清单均值与完整配对差值。任何未知存在时不输出全清单收益或配对
增益。单位为不含杠杆的入场名义金额净收益百分比／差值百分点，机会等权；不得乘
建议保证金比例冒充账户收益，也不输出已校准胜率。参数本地链与站外自报次数分列，
站外尝试、完整市场机会覆盖与统计独立性均未独立证明。

存储为append-only的`research.experiment_evaluation.v1`与`research.experiment_report.v1`
事件，schema_version为1，不新增表或改写旧事件。归档盘点识别这两类根，保护原价格、
三族修订、机会、参数、评估及报告父版本；只有结果rows内的episode_id是内容哈希，
其他真实episode事件引用继续受保护。事件身份／存储版本错误会阻断归档清理。

16个真实归档范围通过正式router，产生16评估和32报告；16组结果与32报告从原始
归档独立重建，引用盘点0问题。输入未提供入场后行情，已完成实际情景数为0；该验证
证明数据链路，不是策略收益证据。诊断样本、完整机会集、MAE/MFE、family增益与
样本外结论继续作为M4待办。

## M4 实验参数与事前机会清单（2026-10-23，同版最终门禁已验收）

1325文件冻结版本通过5538项pytest、3项既有可选skip、12冷启/11 SPA/8压力；
改动及全维护Ruff均0，当前日志异常0，自有实例及精简库回收。110项双版专项通过，
旧96条实际合同原JSON不变。以下六条登记REST已接正式research router；随后结果／
报告接线与验证状态见上节，两批均不构成收益验证完成。

公开实验登记不读账户。`POST /api/v1/research/experiments`输入
`OpportunityExperimentWrite`：request_id、expected_registration_id（初次null）、reason、
`opportunity-experiment-protocol-v1`。协议明确三族参数/过滤、同一方向、品种范围、
UTC开发/验证/测试窗、综合成本、配置上限、最长结果窗/embargo与最少时间组。
配置上限仍为0–20的Decimal字符串；不接受账户金额、美元风险预算或客户声称的收益。
事前实验测试窗必须尚未开始，归档诊断实验测试窗必须已结束，两类不能混用。

- `GET /api/v1/research/experiments/{registration_id}`：读取不可变参数尝试，支持带时区as_of。
- `GET /api/v1/research/experiment-campaigns/{campaign_id}/registrations`：limit 1–50，
  返回total_registered_attempts、snapshot_registration_id、as_of、next_cursor；续页必须
  同时提交原as_of与snapshot_id，防止同一时刻后续追加造成分页漂移。
- `POST /api/v1/research/experiment-opportunities`：`ExperimentOpportunityWrite`只接受
  request_id、registration_id、三条不同revision_ids和reason。服务端读取合同，校验
  三族共用来源/目录、协议参数、过滤、成本、方向和配置政策；必须仍为当前参数尝试，
  合同无后续管理修订/关闭，并在最早可能入场前、登记测试窗内追加清单。
- `GET /api/v1/research/experiment-opportunities/{opportunity_id}`：按租户/UTC截止读回回执。
- `GET /api/v1/research/experiments/{registration_id}/opportunities`：limit 1–50，返回
  total_registered_opportunities、snapshot_opportunity_id、as_of、next_cursor；续页同样
  需要原as_of与snapshot_id。

读权限为admin/trader/analyst/viewer，写权限为前三者。错误区分：格式/未来或无时区
截止422、权限403、未知或他租户对象404、UUID内容冲突/价格根重复/晚登记/失效合同409、
归档不可读503。相同UUID/内容的重试恢复原回执，源故障或入场时间已过也不创建新观察。
同一参数尝试、同一series/价格根仅保留一个机会；换UUID、截止文本或三族顺序不能
重复计数。writer lock覆盖头部复核、追加、flush与commit/rollback。

新登记事件为`research.experiment_registration.v2`，回执
`research-experiment-registration-v2`；旧v1事件/JSON保留读兼容，公开POST不再创建
旧风险预算协议。机会事件/回执分别为`research.experiment_opportunity.v1`和
`research-experiment-opportunity-v1`，其episode_id是内容身份hash，不是event外键；
registration_id、previous_opportunity_id和三条revision_ids才是受保护的事件依赖。

清单明确`coverage_scope=registered_opportunities_only`与
`market_universe_completeness=not_established`。尚未提供完整市场机会扫描、结果归档/
报告REST或收益优势证明；描述性指标内核和事前原档适配器不是可上传净利润的接口。
110项相关测试在3.14/内置3.11均通过；新鲜实际公开行情16范围已验证参数登记、48条
配对合同、16条清单、精确重试与读回，全部在自有精简库，未创建真实订单或成交。

## M2暂存合同（2026-10-22，尚未激活默认接口/页面）

`research_divergence_evolution.make_divergence_evolution_router`提供独立factory，
ASGI专项验证`GET /divergence-evolution/{asset}`，**尚未注册默认research router**。
必填product、带时区as_of和four_hour_snapshot_id；可选day_snapshot_id，
limit默认12（1–24）、expiry_bars默认12（1–120）。未来/错范围422、未知主价格404、
不可读503；仅从已有发布/归档读取，不写事实、不联网、不建刷新任务。

返回research-divergence-evolution-v1：current保留原v1完整投影，周线触位独立附加，
四小时/日线变化分别绑定真实前序及其知识截止。周线明确archive_prefix_projection；
只有归档实际保留的前缀可回算，不能把补录后可回算称为当时已观察。前序从当前收盘前
1ms已知的成功发布选择，不能从parent或当前前缀伪造。原始重叠修订与滚动初始化分开，
实际价格推进仍核验前序冻结边界；到期是观察期限结束，不是交易盈亏结果。

v24暂存捕获字段为divergenceEvolution、divergenceEvolutionError，输出新增
divergenceEvolutionContext；服务端独立重建全投影及中文理由。ReadingReceipt新增
divergence_snapshot_ids（最多6）、divergence_attempt_ids（最多4），旧回执默认空，
原price_snapshot_ids仍最多2且含义不变。归档校验和引用库存保护新增依赖。
新图24模块可在Chromium独立离线回放；默认规则发现/捕获仍v23，尚不能用默认REST保存
v24。450KB/20,000节点输入边界保持，仅新版本具名附加理由允许16,000字符。

后续暂存优化新增research-divergence-evolution-attachment-v1：捕获可只保存补充字段，
省去与divergences.current重复的current。API仍返回完整envelope；服务端从独立核验的
原v1当前输入重新注入current，应用全部跨根/时钟validator，再从归档重建全投影。
attachment禁止夹带current，不能跳过原输入或任何事件/引用。完整envelope旧暂存
输入继续支持；两种表示的完整输出一致。此优化尚未进入默认页面的捕获函数。

## CPI/PPI 公布、独立预期与价格反应（2026-10-22）

当前默认源码工作台/留档使用v23二十二模块（背离接线详见文末）；宏观接口已于v21进入摘要、折叠依据、服务端重建
和离线回放。原v20十六模块、macro-context及已保存判断不改义。真实八范围REST捕获
和三视口页面回放及v21同版全站门禁已通过；v22同版4674/3及12/11/8已通过，这不证明普通预热/旧便携包已更新。

`ReadingCaptureRequest.inputs`新增可空`macroReleases`及布尔`macroReleasesError`。
完整来源输入为`ResearchMacroAnalysis`；输出`macroReleases`是小型typed
`research-macro-release-reading-v1`投影，带分项/配对覆盖、价格窗口状态和引用。
服务端独立重建当前/前序来源，逐项核验完整投影、摘要和宏观理由。`ReadingReceipt`
新增`macro_price_snapshot_ids`、`macro_fact_ids`、`macro_forecast_ids`、
`macro_release_import_ids`、`macro_source_attempt_ids`；原两项当前价格依赖及原历史
引用上限不扩义。旧阅读不接受新字段；原规则图保持原字节，450KB/20,000节点限制不变。

- `POST /api/v1/research/macro-expectations/import`：admin/trader/analyst显式追加
  `research-macro-expectation-input-v1`，返回`MacroExpectationRecord`。仅接受有明确
  来源的Investing日历预览、Forex Factory日历或Reuters调查报道，保留具体提供商、
  参考月、指标/同比环比/SA或NSA、Decimal预期值、摘录及原文定位。市场预期与个人预测、
  前值分开；调查方式未知时不能改称已核验调查中位数或最终市场共识。
- `GET /api/v1/research/macro-expectations?release=cpi&reference_month=2026-09&as_of=<UTC>`：
  含viewer可读，最多32份已知版本；月份过滤先于LIMIT。损坏数量与扫描上限显式返回，
  不伪造空成功。原始来源发表时间、仅日期的发表精度、所报快照时间与系统首次接收时间
  分开保留；补录不能倒填历史可知时钟。同一输入重试返回原记录。
- `POST /api/v1/research/macro-expectations/{forecast_id}/verify`：含viewer可核验；
  重读输入和摘录，检查行身份、时钟及字段，返回matched和network_used=false。
  它证明本地归档一致，不是独立来源真实性认证。未知404，损坏503。
- `GET /api/v1/research/macro-release-context/{asset}`：必填product（SPOT/SWAP）及有
  时区as_of，可选four_hour_snapshot_id、day_snapshot_id。比较另传previous_as_of及
  previous_four_hour_snapshot_id、previous_day_snapshot_id；不从当前价格冒充历史输入。
  当前/前序分别只读该截止已知的来源；未来/无时区/错市场或周期422，价格尚未知404。
  不启动采集、预热、刷新任务或数据库写入。

返回`research-macro-analysis-v1`，每份知识帧至多保留CPI/PPI各自最新已知公布月份和
下一个已有预期的事件。公布头优先最新统计月，再按同月每个分项的已知版本选择，不能
从旧月填补新月缺项。新版本损坏时保留旧可核验值并标stale；不计算新的预期差。
匹配要求相同指标、参考月及确切发布时间；多参考月在同一时刻发布时，预期需有明确
参考月原文。匹配、仅公布、仅预期、口径不符、事前时间不足、版本冲突和缺值分别分类。
同一提供商同一快照出现不同数值时保留冲突证据，不按哈希挑一个当真。

只有可匹配分项才给出`actual−forecast`（百分点）。总量/核心及同比/环比不重复投票；
整体分类保留mixed_components。选中的具体来源/快照持续保留，不把早期预览当成最终
共识。仅有无时区发表日期时，使用最晚可能时刻核验事前性，不能伪造UTC午夜；补录的
事前原文可用于当前具名比较，旧截止仍不会知道这份原文。

价格使用同资产/产品的明确OKX归档：公布前最后收盘与公布后首个实际收盘，返回端点、
价格、距公告的间隔及完整来源身份；常见4H窗口12:00→16:00包围12:30公告，不能称为
精确公告后4小时。相邻窗口无缺口且闭合已知才输出变化；日线单独计算。所有衍生值
以精确分数计算、64位HALF_EVEN舍入并输出Decimal文本。价格样本身份只绑定市场、
端点和收盘原值，成交量/其他OHLC修订不会伪造收益变化；完整行情哈希仍保留修订。
缺失/未收盘/断档/坏归档独立降级，价格变化不自动归因于宏观或推断风险出清。

前后帧另区分coverage_changed（迟到补录/覆盖）、release_observation_changed、
release_input_revised、expectation_observation_changed、price_window_completed和
price_window_input_revised；相同截止不允许掩盖不同价格输入。

## 经典形态拟合身份与比较（2026-10-22）

`GET /api/v1/research/classic-models/{asset}`必填`product`、`timeframe`（4h/1d）、
`snapshot_id`及有时区`as_of`。可选`previous_snapshot_id`、`previous_as_of`；没有前序
不进行比较。默认前序知识截止为当前收盘前1ms；显式前序截止不得晚于当前as_of。
发布晚于截止返回404，错资产/市场/周期、未来或无时区截止返回422，损坏归档返回503。
读取只用明确的不可变价格发布和原文归档，不刷新、采集、写入或借用当前缓存。

`research-classic-model-comparison-v1`含两份独立重建的经典几何与实际拟合锚点、OHLC
重叠指纹、规范有理数边界函数。model_id绑定市场、检测方法、形态类型及实际锚点时刻/
类型，排除候选排序、标签、画图端点和发布编号；fit_id另外绑定锚点原始价格和边界函数。
身份只在原始候选唯一匹配已选择的经典几何时可读，歧义/未合格状态保持未知。

比较分别标识同收盘、同模型推进、同锚点重拟合、模型换选、滚动重选、输入修订、
非相邻窗口、迟到知识和覆盖变化。只有可比较同模型相邻窗口，才以**上一模型冻结边界**
核验收盘推进；线的移动、补齐或修订不制造价格事件。真实触线与随后越线分开。
同锚点重新估计时，估计变化与相对旧冻结边界的真实价格推进分别标记；不会因为线变动
伪造越界，也不会因为重新估计而抹去价格实际越过旧边界的事实。
全部价格与函数系数保存为Decimal/整数字符串，时间UTC，原经典v1投影和v19十四模块不变。

本接口已接入默认工作台；v20阶段冻结十六模块，v21在其上追加两份宏观源码，v22再追加两份动态周期源码，
原v19十四模块不改写。捕获输入可含`classicModels:{fourHour,daily}`及两项布尔读取失败标记
`classicModelsErrors`；每项是上述完整API对象或null。输出新增强类型`modelChanges`，
包括按周期的状态/变化/价格事件/引用、详细summary和精简notice。缺少比较仍可保存
其他研究证据，不能补成方向中性；缺失不会触发同步修复或采集。

保存前独立重建两个周期的当前/前序模型，核验范围、内容、时钟、变化与输出，
额外依赖继续引用已有历史价格收据，不扩义原`price_snapshot_ids`。离线worker按
保存时的对应规则图重算；v19及更早图仍独立回放。v20阶段152项相关与三视口真实REST捕获通过，
最终同版4490项测试通过、3项既有可选skip，12页/11 SPA/8压力全部通过。
本批不关闭宏观/实体供给/实际案例或便携交付的原要求。

## 跨周期主次投影（2026-10-22）

`GET /api/v1/research/observations/{asset}`新增可选`include_horizons=false`，沿用
`day_snapshot_id`、4H`snapshot_id`与`as_of`绑定；返回可选`weekly_context`。
旧请求不做周线计算。无日线引用返回null，引用未知或不同产品不能借用其他行情。

`complete-utc-week-ema-v1`只读固定日线快照归档，在日线与4H共同闭合截止前取UTC周一
00:00起连续七根日线；首尾不完整周排除，缺口保留，禁止把间断压缩成连续周期。采用
原始十进制OHLCV与首价EMA种子，历史 v1 在 90 周后可给 EMA30/60/90 排列，676周后才可给完整
EMA12、144/169、576/676的VEGAS排列；种子残余权重单列。结构取已确认周线2+2
分形，时间/数量/源日线快照/输入哈希均留存，不写入市场事实或触发任何采集任务。
历史输入同样只读当时已知日线发布，不能使用当前周线填补此前背景。

v19阶段的`/research/reading-rules`返回`research-reading-v19`十四模块，新增`horizons.js`
与`reading_v19.js`，原十二个v18模块不修改。输出新增强类型`horizonContext`，三行固定
顺序为1w/1d/4h，包含EMA运动、VEGAS过滤、主次角色、所选路径、结构状态、验证和
失效条件；保存前重新读取源归档核验，旧版本不能夹带周线输入。无仓位、杠杆、胜率或
下单权限字段。原市场/账本事实与旧规则不改写。

2026-10-21 日历展示投影（本批已验收）：GET /api/v1/macro/calendar 的结构不变。
日历展示UTC补充：包括BLS在内的所有scheduled_at显式UTC序列化；SQLite无时区UTC
不能交给浏览器按本地时间解释。status筛选在时刻补足之后执行，避免会议当天遗漏尚待
发布的声明。原数据库字段/官方研究v1输入保持不变。

当前已核验、仅日期的官方FOMC行按官方例行声明时刻补成UTC scheduled_at；payload_json
增加display_schedule，含version、original_scheduled_at、original_time_precision、
time_source、verified_at，provenance.time_precision在此读视图为minute。event_id保留，
数据库排期行不变；actual/consensus/surprise不因此补值，released不因此推断。已有研究
历史继续读取原版本输入，不把此次核验倒灌到当时。独立状态：排期已过但结果未收录，
不能写成尚未发布。官方依据为美联储日历及2025-09-05例行会议声明时间说明。

## 技术参考闭合输入（2026-10-21，本批已验收）

GET /api/v1/analysis/bundle保持原路由，新增candle_contract_version、publication_id、
last_closed_at、source_latest_close_at、input_metadata、source_input_status与
compatibility_context。last_closed_at是显示发布末根实际收盘；原source_updated_at/
data_ts保留开盘语义，source_age_seconds比较收盘。1M/30d采用自然月边界。
新candle_contract_version=analysis-closed-decimal-v1，numeric_codec为
 decimal-text-context28-v1；core/secondary的非内部序列值为十进制字符串或null，
不能以JSON浮点持久化。旧原值仅作为完整LKG可读，pending/旧口径不代表新算成功。

一次采集固定as_of后筛选连续闭合窗口；input_metadata包括bars/requested_bars/
source_count/excluded_unclosed/quality/reason/input_hash。断档或坏根只可取后续连续段，
不能补零。输入哈希、两组数值校验和及独立publication_id用于后台核验，不进常规文案。

POST /api/v1/analysis/refresh、/indicators/calculate、/indicators/refresh在没有可核验
闭合输入时返回503 AnalysisInputUnavailableRead(code/message)，不覆盖旧analysis；
raw指标计算与analysis发布是独立阶段，503不能解释为所有旧流水或计算都不存在。
正常刷新一次捕获、派生并发布；同窗再次发布UUID可变化，input_hash保持。

原mark/contract_snapshot/final_decision保留兼容形状，但只读本地已经发布的独立背景；
compatibility_context列明missing/retained、原source_cache_key/published_at/data_ts或
mark.ts_event与independent=true，不将其来源时间改成新技术图时间。无可读背景为空，
不外抓合约统计、不同步重建旧决策；新mode只由该指标窗口的可用强度派生。
新字段和序列编码不改变默认research-reading-v17或旧判断留档的冻结规则。

## 参考摆动增量（2026-10-21，本批已验收）

structure/tab/bundle的参考快照身份追加swing-relative-observation-v2:closed-utc-v1；经典公共v11
和默认research-reading-v17不变。swing.metadata包含formula_version、availability、
status和measurement_is_break_confirmation=false。ready时status=observed，active item
lifecycle_status及event.status同为observed，confirmation_ts/confirmation_bar_ts为null。
事件event_ts为已闭合观察末根的收盘，anchor_bar_ts仍为最后来源锚点的开盘时间。
last_close与swing几何price/candle_high/candle_low为十进制字符串，保持原价精度。

无数据/少于8根或不足两高两低为insufficient_sample；坏OHLC为invalid_input，精度
越界unsupported_precision；时钟缺口为discontinuous_history，错配锚点invalid_anchors，
同根或非有序锚点为ambiguous_anchor_order，退化区间为degenerate_range。不可用方向
为unavailable、score/confidence/weight为0，不生成该组active item或event。可以展示
已核对的历史锚点几何，但不把它当当前有效方向；先后歧义不绘制误导折线。

生产与读取只用UTC已收盘K线，开放/未来K线排除；月线依自然月结束。last_candle_ts
保留原开盘时刻，freshness_lag_seconds以最后收盘计算，不能把开盘已到当作已经收盘。
无已收盘K线时没有新市场快照；保留可用旧发布，形成中一根不能强迫旧发布过期。

没有新增路由或表。旧参考发布保留LKG并标旧规则，不以TTL升级；本批不改变交易
权限或旧判断回放。内部模型身份覆盖全部评分锚点，尚不是规范经典形态的相邻比较。

## 参考结构与技术参数增量（2026-10-21，本批已验收）

GET /api/v1/structure/tab/bundle的快照版本在经典v11后追加ohlcv-uniform-grid-v2，
仅用于参考融合快照失效；默认研究的经典合同与v17归档不扩义。新的profile几何、
active_items.key_levels_json及payload内poc/vah/val为Decimal字符串；数量合计同样为
文本，volume_unit=native_candle_quantity，不推断跨来源原生量是币还是合约张数。

profile的availability区分ready/insufficient_sample/no_volume/degenerate_range/
invalid_input/unsupported_precision。非ready时不发布事件/几何；系统direction=unavailable、
status=unavailable。有效近似分布用status=observed、confirmation_ts=null；POC并列时
仍可显示参考几何，direction_availability=ambiguous_poc、方向unavailable且融合权重0。
没有数据不能填成中性，也不能提高其余组的权重。最高桶并列按较低价桶确定绘图
参考，不声明该单点是唯一真实成交峰。实际POC迁移用前后半窗同网格分布，缺口为null。

价格输出128位ROUND_HALF_EVEN，输入上限100位有效数字、调整指数绝对值128；
内部有理数分配，最多512桶，连续价区累计>=70%，量合计用512位保留支持范围内
真实微量。方法是K线区间均匀近似，不是逐价成交或突破接受事实。

GET /api/v1/analysis/bundle新增core_indicator_series.ema_90字符串数组，旧ema_120
保留；旧发布缺90时前端按同一窗口回退计算，不将120重标为90。core缓存身份为
ema90-decimal-v1。bbands_width是(upper-lower)/middle比例，前端只乘100显示百分比；
缺值不是零，相邻分类不跨缺口。参考VEGAS至少676根才确认完整慢轨排列。

MarketDataBundle内部refresh=false只用cache/本地记录，显式refresh=true才采集；
失败或空结果保留LKG及错误码，不以空结果覆盖；短更新保留本地完整历史。
没有新增REST路由，现有OpenAPI的dict型系列/metadata合同保留兼容。

## 技术参考ADX公式身份（2026-10-21，本批已验收）

`GET /api/v1/analysis/bundle`增加可空`indicator_formula_version`；只有发布分析的
`secondary_indicator_series._dmi_formula`为`wilder-dmi-pairs-v2`时才返回该版本。
ADX采用实际变化对和有效DX种子；14周期首次DI在第15根、首次ADX在第28根。
序列未定义槽位仍为null；零TR与非零TR下的真实ADX=0不同。

旧公式完整payload继续作为LKG，`cache_state=stale`、`decision_state=pending`、
`mode=null`，沿原刷新任务重建；本地价格更新时仅展示新价格事实，不混用旧序列。
GET不补采集或计算，新的发布生产者拒绝缺少公式身份的指标矩阵。
技术页若遇旧/无标记DMI，按现有K线计算显示投影；已标记的当前null不回填旧值。
该显示投影不是新的交易权限或不可变研究留档。

新ADX监控观察的value_json包含formula_version、availability、input_hash及
observation_contract=dmi-immutable-v1；plus_di/minus_di/dx保持十进制字符串或null。
公式和输入身份进入去重键，同输入返回原观察，修订追加；历史无标记观察保持原样。
观察最新/历史列表先按原生时刻排序，同根按UTC记录时刻与ID选最新；列表仍保留审计修订，不能当作去重K线序列。默认研究reading-v17及其十模块规则图不因这次参考页校准而改写。

## 默认研究经典形态输入与v16（2026-10-21，本批已验收）

`GET /api/v1/research/observations/{asset}`增加`include_classic=true`，默认false；
响应`classic`可空。与`include_context/include_historical/include_momentum`独立选取，
日线复用`day_snapshot_id`；历史重建会传递开关，但不会递归开启context或创建刷新任务。
没有新供应商调用、页面缓存读取或数据库migration。

`research-classic-inputs-v1`绑定UTC的`as_of`及4H/可选日线帧。帧固定
`closed-classic-180-v1`、`structure-v11-parallel-span`、`classic-pattern-region-v2`；
分别记录原价格快照/完整输入哈希、源可知时刻、末根收盘、尾部180根起点/数量/窗口哈希。
原价仍是精确Decimal；几何内部拟合近似，发布坐标是十进制字符串。当前拟合只接受
不超过15位有效数字、指数绝对值不超过64的正OHLC，范围外明确`unsupported_precision`。

| 字段/状态 | 含义 |
|---|---|
| `four_hour`、`daily` | 从各自不可变价格归档计算，不从可变结构页面缓存借值；日线不得晚于4H收盘 |
| `status` | ready、没有合格模型、周期不足、缺口、旧价格公式、不支持精度/几何、失效模型分别保留；没有合格模型不等于中性 |
| `primary.lines/polygon` | 一个合格、上下两条正序边界的模型；填充和边界共用四角；颈线单线模型当前不进入该投影 |
| `primary.position` | above/at_upper/inside/at_lower/below；描述拟合边界位置，不能单独确认突破或反向入场 |
| `primary.phase` | 形成中与闭合越界分开；向上/下确认必须与同一时刻边界外收盘一致，矛盾合同拒绝发布 |
| `boundary_close_ms/boundary_close/current` | 边界末端对应收盘及是否为当前末根；已结束模型只展示历史观察段，不将当时价位外推为当前撑压 |
| `daily_status` | 未请求、尚不可知、不可读、晚于4H、已投影分别记录；日线失败保留有效4H |

LKG仅在源快照/市场匹配时保留旧图并通过统一helper标缓存数据/旧快照；过期或读取失败不进入当前分类。
默认页明确启用；图表和分类核验快照、市场及同一知识截止后使用同一帧，缩放、显示
根数和手动Fib不改变规范分类。对数轴先沿价格空间拟合线取样，再映射坐标，不改写模型。
阅读v16冻结九模块，新增classic纯模块；捕获时独立重建当前与历史完整投影并核对。
v15原八模块图及旧输入哈希按原义保留。经典形态当前补充当下解释/边界核验，滚动重选
不自动纳入相邻市场变化；模型身份及重拟合比较仍是后续边界。

## 形态结构参考页合同（2026-10-21）

现有`GET /api/v1/structure/tab/bundle`与`snapshot`继续返回原DTO；新生产结果的
`detector_version`为`structure-v11-parallel-span`，内嵌`classic_patterns.version`为
`classic-pattern-region-v2`。不增加接口或外部来源；这不是默认研究v15的新增输入。

| 字段 | v2含义 |
|---|---|
| `region.polygon_points[].price`、`lines[].points[].price`、`levels`数值 | 十进制字符串，保留拟合可用精度，不固定截成两位小数；是几何估计而非成交事实 |
| `region.polygon_points`、上下边界`lines` | 共用起止索引、时间和端点价格；不导出箱体旧zone的伪对角线 |
| `display_range.extend_policy` | `observed_candles_only`，只覆盖本次已观察K线 |
| `display_range.max_projection_bars` | 0，不投影未来K线；已观察段可以超过最后摆动点6根 |
| `projection_end_index/time` | 形成中延伸到已观察末根；已确认越界截至最后锚点后的首个闭合越界事件 |
| `level_as_of` | 与区域/边界右端一致；突破后的价位不继续沿旧模型漂移 |
| `renderable/hidden_reason/quality_gate` | 绘图资格及后台审计，不是胜率或交易许可；检查不修改候选的方向/阶段 |

v1缓存仍可解码显示，规则版本过旧时保持原快照并标记过期，原刷新队列按需重建；
即使没有当前本地K线也不能把旧规则当新规则。原始结构与价格事实不因展示重写。
浏览器支持v1/v2；未知合同或全部候选被拒绝时，不回退原始检测几何来绕过筛选。
K线/收盘线切换与视窗裁剪是显示偏好，内部编号和评分留在响应/内部跟踪，常规页面
只呈现结构、边界、价格与证据时间。完整验证范围见执行记录。

## 动量输入与v15接线（2026-10-21，本批源码验收通过）

`GET /observations/{asset}`新增`include_momentum=true`，默认false；无需联网或补写事实。
响应可空`momentum`为`research-momentum-inputs-v1`，固定公式`crypto-momentum-v1`，
包含同源4H与可选日线的当前/前一闭合样本。每帧绑定价格快照、输入哈希、UTC窗口、
计算段长度及源可知时钟；数值全为精确十进制字符串。API已有day_snapshot_id可与该
开关独立使用；它不必开启结构context，但include_historical仍依赖include_context。

- RSI14先以14个差值均值初始化，再Wilder平滑；至少15个收盘。涨跌均值均零时为
  flat_undefined/value=null，不伪造0/50/100。MACD为首收盘初始化EMA12-EMA26、该线
  的EMA9及两者之差，柱不乘二；至少34根。初值是明确定义的有限窗口公式，不宣称
  无限历史收敛或统计置信度。
- BOLL为SMA20±两倍总体标准差，Decimal.sqrt；带宽=(上轨-下轨)/中轨，%B按原式。
  零带宽为degenerate_band、%B=null，不等于无日内波动或市场中性。下轨可为负值，
  不人为截断。所有运算固定64位有效数字、ROUND_HALF_EVEN，非显著尾零无上下文归一。
- 帧ready表示计算段可读，不保证当前行情新鲜；history_gapped/unsupported_profile/
  unsupported_precision无计算值，组件周期不足独立表示。daily_status区分未请求、
  尚未知、归档不可读、比4H更新和已投影，不能用将来的日线解释旧4H。
- 旧历史观察以相同显式开关重建旧价格的动量，仍无context递归、任务或网络。
  当前v15捕获独立重算该字段，原v14捕获拒绝非空新字段；旧请求字典/哈希不补写默认值。

v15阅读图增加`momentum.js`为第八模块，新增`momentumTakeaway`及情景组momentum；
分日线/4H解释RSI区域/变化、MACD零轴/柱变化与BOLL位置/带宽变化。RSI描述分区沿用
旧参考页30/45/60/75，不作为入场或反转阈值。主情景与失效顺序保持，价格衍生指标不
新增独立方向票。前台、实际REST留档、新旧图回放及本批全项目门禁通过，具体证据见
执行记录；原技术页其余指标与原升级余项仍需继续，不能据本节视为整体升级完成。

## 整段情景比较（2026-10-21，v14本批源码验收通过）

阅读版本`research-reading-v14`冻结七模块，新模块`situation_transitions.js`比较18组有限
分类，输出`scenarioChanges`。两边均按当前规则重建，不冒充过去已保存的判断；比较
使用规范自动4H技术参考，图表周期、根数和未保存手动锚点不改变比较。
已知条件改变、覆盖变化、报告修订、口径改变、日历推进分别处理；价格失效/受挑战/
推进仍以同锚点闭合事件为准，背景不额外产生方向票或交易许可。

`GET /coinglass/{asset}`及`GET /evidence/{asset}`新增可选UTC `as_of`：显式截止只读，
不创建任务；未来/naive时钟422。省略仍沿用原刷新能力。页面先登记原实时任务，再读
同工作台截止；`configured`只描述该服务实例当前能力，不代表过去API授权或允许历史刷新。

新捕获服务端独立重建整个历史对象；receipt的`context_fact_ids`最多128、
`context_forecast_ids`最多40、`context_calendar_ids`最多1、`context_attempt_ids`最多128。
历史价格仍用`context_snapshot_ids`最多2；原当前`price_snapshot_ids`含义不变。
原始请求字典和哈希不补写新默认字段，v13及更早原图继续离线回放。日历为冻结全文引用，
不是EventStore事件；事实/预期/收据则由归档盘点保护其事件及原文依赖。

## 历史研究输入重建（2026-10-21，v14页面/捕获已接线）

`GET /observations/{asset}` 新增 `include_historical=true`，必须同时选择
`include_context=true`；API默认仍关闭，v14页面明确请求两项。响应新增可空
`historical_research`，schema为`research-historical-inputs-v1`。

- `as_of`固定为当前4H收盘前最后整毫秒：只有在此之前实际发布的旧4H/日线和各组来源
  才可重建。价格必须有确切发布收据；跨UTC零点使用旧日线，不复制刚收盘的新日线。
- `current_as_of`单独绑定父observations的当前知识截止；`current_technical`只属于此
  截止。它与旧`technical`都采用规范自动4H参考，不冒充未保存的手动Fib或当时判断。
  不得把current_technical当作旧as_of之前已知的数据。
- `prices`为两个旧发布视图；`observations`只含旧闭合窗口的比较，不嵌套context或
  继续递归重建。`volatility_baseline`从同一旧归档截取更早一根，供同口径旧NATR比较；
  不足历史为null，不从当前值倒推。
- CoinGlass、公共供给、盘口、日历、链上、宏观、质押及执行提款各自按同一旧as_of
  查询。所有刷新关闭，历史jobs对象拒绝enqueue；12项独立读取受并发3门禁控制，
  TaskGroup在取消或硬错误时等待所有子任务结束。无新联网、付费调用或事实补写。
- `ready`只表示重建读取完成，各来源仍可能source_unavailable/stale/not_applicable；
  它不等于所有证据齐备或市场中性。来源投影损坏时返回`partial`及source_errors，
  保留其他有效组；缺旧价格则price_unavailable，不借用当前背景。一个坏CoinGlass
  时钟仅使该指标不可用，不丢掉其他指标。历史重建无客户端，configured=false；
  它不推断过去账号API授权。coinglass_attempt_ids/source_attempt_ids各至多45个，
  保留每来源至多8个成功候选和最新检查/失败回执，防止LKG引用丢失。

v13原留档仍保持其原价格合同；新历史对象由v14独立重建核验。旧请求未含新字段时
保持原字典/哈希和规则回放。本批门禁与最终S5/S6验收分别登记，见执行记录。

## 相邻条件比较、捕获与回放（2026-10-21，v13价格部分已接线）

v13当时将 `condition_transitions.js` 加入六模块阅读图；v14及v15保留该价格比较分支。
研究页请求绑定当前日线/4H与知识截止，页头显示精简“相邻4H”，两条路径的细节放入
折叠依据。图表周期和根数只改变图表，不改变4H条件比较。
`comparePriceConditions` 输入两组规范4H/日线frame、知识截止、精确Decimal比较器及
比较basis；历史路径还必须给出已核验的inputRelation。返回范围固定为
`closed_price_conditions_only`，不是完整背景情景或交易许可。源身份、公式、市场、
相邻收盘与可知时钟不符时停止比较；日线缺失只保留可用4H。结构变化核对锚点身份、
同一突破序列和本根事件时刻；重复读取不产生任务或新触发。历史修订/滚动窗口或同根
日线输入变化不会被全部归因于新K线。NATR、相对EMA30位置和各根相对前20根均值的
量能分类分别返回；量能比例分类变化不等于原始成交额增长。周期完整但EMA/VEGAS
相反属于已知分歧，与数据缺失分开；相邻NATR比较进入当前波动分类，不提供方向。

既有 `GET /observations/{asset}` 增加可选 `include_context=true` 与 `day_snapshot_id`，
响应增加可空 `condition_context`；默认不计算该字段。v13页面明确请求该字段并传入
同一资产/产品的日线快照；错误或迟到的上下文不生成变化说明。DTO/查询参数进入OpenAPI。

条件上下文使用 `closed-condition-context-v1`，包含两条明确分开的路径：

- previous_four_hour / previous_daily：截取当前已发布、原文哈希验证通过的历史，按
  同一参数重算前根条件；保留当前输入的真实source_available_at/source_published_at，
  **不是过去已知的判断**。跨UTC零点时日线截到前根4H当时已经闭合的那一日，不复用新日线。
- historical：读取最新收盘前最后一个整毫秒截止时刻已发布的上根价格/日线输入。
  跟随实际source_attempt恢复A→B→A；最新失败保留不可用态，坏引用不偷偷跳到旧成功。
  无发布收据的旧导入仅标publication_only，不宣称是当时canonical头或用户留档判断。

每个frame带原快照/输入哈希、原文可用时钟、明确周期、价格/EMA30、ATR/NATR、量能
均值比、EMA/VEGAS排列、结构锚点与复测阶段。previous_input_relation区分相同输入、
数值相同但十进制文字不同、滚动窗口移动、共同OHLCV被修订以及不可比；不把所有
hash变化都当作行情变化。没有相邻历史、完整日线、归档或兼容参数时分组返回明确状态，
不会给空值补中性。失效日线归档不删除仍可比的4H条件，错市场日线返回422。

查询仅读固定分区/知识时间范围，发布收据最多8条、无收据回退最多1条，使用现有
`ix_research_event_partition_known`；不扫描整个事实库、不修复头部、不创建任务或交易
事实。重算在工作线程执行，继续受observations接口并发3的边界控制。

输出新增 `conditionChanges`，含当前历史回算、旧已知输入比较、来源关系与引用，范围
固定为价格条件。未重建历史资金/背景，**尚未交付完整市场情景转换**。原主情景、
交易边界与权限不由比较结果改写；前序缺失不是中性，旧失效或旧复测不重复当新事件。

v13捕获在服务端使用相同日线ID/4H ID/as_of重算完整observations，不仅校验浏览器字段
形状；篡改前值、修订关系或日线替换均拒绝。没有上下文时，当前阅读器保留比较缺口。
服务端核验输入，浏览器解释如实留档并按原图重算，不宣称后端独立认证市场解释。
receipt新增默认空的 `context_snapshot_ids`（最多2个历史价格引用）与
`context_attempt_ids`（最多2个发布收据）；原 `price_snapshot_ids` 仍只含当前两个周期。
归档盘点检查这些事件引用、保护相应历史原文，artifact身份核验要求依赖与冻结输入一致。
旧receipt默认空依赖，原请求字典/哈希不改写；v12及更早不接受新的非空上下文。

v13六模块精确冻结；v11/v12五模块、v1–v10三模块继续原文重算。模块集合、静态依赖、
大小、摘要与阅读版本都核验，不从远程加载新代码。时间行同时说明分析截止和价格收盘，
组合说明的时间使用知识截止，不暗示迟到事实在收盘时就已知。

## 跨组背景与下一步选择（2026-10-21，v12历史增量）

v12阅读为 `research-reading-v12`，分类版本为 `research-situations-v2`。既有 situation
新增 `nextCheck: {kind, text}`，kind 为 data / structure / event / participation；groups
增加 background，固定包含 ETF、日历、盘口、链上、质押、执行提款、计划供给、单笔
回购、宏观文档/预期、VEGAS触轨、Fib价位参考等11个分组。内部ID只用于审计。

这些字段由已校验事实及结构化信号生成，不解析中文摘要、不另行请求数据。当前值
可用而前值缺失时，保留费率支付方向或清算侧别，将变化保留未知。盘口价格须为有效
正十进制且买卖顺序成立；坏盘口不进入分类，也不删除仍可用的近期成交样本。

结构冲突/失效优先核验；随后是本4H内计划事件、仅有日期的当日事件、计划时刻刚过
不足4H且实值待核验的事件。已过去更久的缺失公布值不持续覆盖结构核验。资金分歧
可改变下一步核验，但不能挤掉已出现突破的后续收盘复测；原具体价格边界仍保留。
ETF报告方向可与日线背景一致或冲突，但不冒充同窗资金流。链上转移、计划解锁、协议
等待状态与执行提款不等于已卖出；回购单笔不等于日度净需求。所有分组都不增加交易
许可、仓位、杠杆或概率。

v12继续冻结五模块；v11五模块、v1–v10三模块按各自原文重算。当前未交付跨窗口情景
转换，不能把本次分类对比描述成当时已知的历史决策。

## 情景解释与规则图首批（2026-10-21，v11历史增量）

首批阅读为 `research-reading-v11`，复用既有不可变输入，输出增加 `situation`，含版本、
可用性、内部情景ID、标题/解释/下一步、支持证据、冲突、备选解释、各组分类与边界。
研究分组目前覆盖趋势、结构、价格位置、量能、波动、主动成交/OI、费率和清算；
当时ETF/宏观等背景组综合尚待完成；其后v12范围见上节，整体升级仍未完成。

捕获服务对新增结构及可用态进行检查，仍是“输入独立核验、浏览器解释如实留档”，
不宣称后端独立认证预测。v11的规则图精确包含五个代码模块；依赖集合、大小和摘要
均校验，不允许任意远程import。旧版原图不添加新模块，继续按原文重算。

新模块不发起外部请求、不开独立刷新队列、不修改事实与交易许可；缺失、过期和
未知不当作方向中性。同窗成交额只与此前20根均值对照；波动没有同口径前值不写成
扩张或收缩，费率无历史分布不写成拥挤，清算不直接判定风险出清。

## 价格、CVD 变化与数量 OI 联合观察（2026-10-20）

既有 `GET /observations/{asset}?product=SPOT|SWAP&snapshot_id=...&as_of=<UTC>`
新增可空 `flow: FlowWindow`，完整定义进入 OpenAPI。`flow` 包含状态、起止收盘时刻、
原始组合事实、发布引用、首次可知时间，以及 Decimal 文本的 `spot_delta_usd`、
`swap_delta_usd`、`oi_delta_coin`；`fact_ids` 包含联合事实。仅读已发布事实，不触发采集。
同一 4H 快照与固定可知截止时刻决定对照窗口；无匹配窗口返回 unavailable，旧成功头保留 stale。

既有 CoinGlass 来源响应增加 `metric=flow`；原 worker、刷新 job、去重和限速复用。
该来源先校验 OKX 交易对目录，再读取 `/api/spot/taker-buy-sell-volume/history`、
`/api/futures/v2/taker-buy-sell-volume/history` 和 `unit=coin` 的
`/api/futures/open-interest/history`。只使用三路共有闭合桶，且 OI 必须有相邻前收盘。
差额以 USD 主动买额减主动卖额计算，是供应商口径的本窗 CVD 变化，不是资金净流入，
不是从未知累计起点拼接的 CVD 曲线。OI 原值单独保留基础币单位；缺口不补零。

`research-reading-v10` 保持原输入和输出顶层字段，在已有资金摘要、判断依据和原值中
解释联合变化。捕获核对 flow 的不可变事实和采集引用，旧规则图仍按原文回放。
价格行为与主动成交反向时保留承接／对冲等备选解释；不反推开平仓身份、因果份额或胜率，
不改变 EMA/VEGAS 趋势过滤及交易许可。当前联合窗口为 4H，切日线图仍明确标为 4H。

## 盘口与公开成交（2026-10-20）

以下路径均在 `/api/v1/research` 下，已进入运行时 OpenAPI：

| 路径 | 合同 |
|---|---|
| `GET /liquidity/{asset}?product=SPOT` | BTC/ETH/HYPE/OKB，SPOT/SWAP 分开；仅读已发布事实，必要时登记所选市场的异步刷新 job ID |
| `GET /liquidity/{asset}?product=SWAP&as_of=<UTC>` | 严格点时读取，不创建任务；拒绝无时区及未来截止时间 |
| `POST /liquidity/{asset}/refresh?product=SPOT` | 202 RefreshReceipt，所选市场活动任务去重；关闭外读时返回 503 明确错误 |
| `POST /liquidity-attempts/{attempt_id}/verify` | 本地归档重算输入与事实值，返回 matched、文档数量、network_used=false；坏归档 503，未知 ID 404 |

读取与归档核验允许 viewer；显式刷新允许 admin/trader/analyst。来源服务在网络请求
完成后进入 writer 事务，事实和成功引用一起提交，不产生执行 outbox。原文哈希、
规范化输入、市场身份、原始单位及合约换算参数分别保留。A→B→A 根据采集引用恢复 A，
不能按事实首次入库次序猜当前值；无效新引用保留旧头并明确异常。

响应包含 as_of、两项独立 sources、persistence 和可选 refresh_job_id。盘口最多 400 档/侧；
成交最多 500 条消息，实际窗口可长可短，不是完整 4H 成交或累计 CVD。多次可见统计
最多 8 个独立成功观测，时间回看上限 15 分钟；采样断档/原文损坏单独报告，不推断
撤单身份或同单寿命。数量口径依据 [OKX 官方接口说明](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-get-order-book)，
现货数量为基础币，线性永续先用 ctVal/ctMult 换算基础币，再按价格换算 USDT。

收包时间在原始请求回执中保留。源时间领先不超过 5 秒时等待本机时钟追上再形成
available_at，超界拒收；源时间和首次可用时刻不后移覆盖。页面先跟踪当前任务，再按
工作台生成时刻读点时证据，成功后刷新读屏障。离页、换市场及折叠原文区取消旧核验。

`research-reading-v4` 增加 liquidity、liquidityError 输入和 liquidityTakeaway 输出。
服务端按输入 as_of 重算观测视图、核对不可变事实与派生可见次数；盘口只能补充
研究背景，不改日线/4H 趋势方向或放宽开仓过滤。旧版规则图、原解释和 UUID 重试保留。

实现入口为 `source/app/api/v1/endpoints/research.py`，精确字段和验证约束以运行实例
`/openapi.json` 中的 `research` 标签及 `Research*` / `Public*` schemas 为准。默认本地单用户身份沿用
现有配置；多用户模式沿用 bearer token 和角色校验。研究结果不会产生执行 outbox、订单、
仓位调整或交易许可。

## 端点

| 方法 / 路径（默认前缀 `/api/v1`） | 用途 |
|---|---|
| `GET /research/workbench?product=SPOT` | 四标的 × 日线/4H 的八个发布槽位；仅读取已发布快照，缺失/过期时安排后台任务 |
| `POST /research/refresh` | 返回 202 和任务列表；body 为 `{"asset":"BTC","product":"SPOT"}`，省略 asset 刷新全部四标的 |
| `GET /refresh-jobs/{job_id}` | 查询持久化任务状态、phase、progress、error_code 及结果快照 ID |
| `GET /research/snapshots/{snapshot_id}` | 按不可变 ID 回读完整分析，找不到返回 404；发布内容或身份损坏返回 503 `research_publication_invalid` |
| `GET /research/snapshots/{snapshot_id}/candles?limit=120` | 读取该版本的闭合 K 线绘图窗口；20–1000 条，绝不重算指标；归档损坏/缺失返回明确 503 |
| `GET /research/snapshots/{snapshot_id}/chart?limit=120` | 使用该版本的完整连续输入计算绘图轨迹，再截取 20–1000 个点；末值须与不可变分析一致，不触发外部请求 |
| `GET /research/evidence/{asset}` | ETH 日度队列、HYPE 单笔回购和基金存量，按指标独立读取，缺失/过期跟踪公共源任务 |
| `POST /research/evidence/{asset}/refresh` | ETH/HYPE 按来源独立刷新；同源页面与后台共用活动任务，外部读取被禁用时返回 503 |
| `GET /research/source-attempts/{attempt_id}` | 按不可变采集尝试 ID 回读公共源原文清单、解析参数、输入哈希与事实 ID；不读取外部网络 |
| `POST /research/source-attempts/{attempt_id}/verify` | 从归档原文离线重算并比较解析输入哈希与事实 ID；无副作用、无市场方向输出 |
| `GET /research/coinglass/{asset}` | 读取按资产独立发布的 OI、OKX 资金费率、已发生清算、ETF 流量及来源权限状态 |
| `POST /research/coinglass/{asset}/refresh` | 所选资产显式刷新；重新验证此前没有权限的端点，不升级套餐 |

资产只接受 BTC、ETH、HYPE、OKB；product 只接受 SPOT 或 SWAP，分别表示 OKX USDT
现货和 USDT 永续，不代表个人币本位网格的实际执行产品。日线固定 `1Dutc`。价格、
数量和指标精确值在 JSON 中均为十进制字符串；时间为带时区的 UTC 或 epoch_ms。

价格分析、EMA、种子权重、结构价格及图表均线导入时拒绝float/bool、非有限值、
无法解析或超出支持范围的小数。正价格、非负波动/量比、0–1种子权重、明确v1/v2
参数组及预热状态均校验；系列身份、连续闭合样本范围与可知/计算时钟必须一致。
完整历史归档另校验唯一JSON键、市场身份、闭合状态和完整输入哈希；压缩文件哈希
正确不等于其内容满足发布合同。K线接口不重新计算指标。

读取允许 admin/trader/analyst/viewer；显式刷新允许 admin/trader/analyst。
viewer 的冷读可按现有 Workbench 合同安排目标刷新，但不能修改研究事实或计划。

## 可用性与轮询

- `building`：尚无发布结果，snapshot 为空，refresh 提供真实任务回执；不能显示零价格、
  中性方向、市场高风险或猜测交易建议。
- `ready`：已发布输入在最近检查有效，且最新闭合 K 线满足周期时点要求。指标预热/历史
  是否足够仍以 analysis 内的每条 EMA 状态为准，ready 不代表 VEGAS 完整或允许交易。
- `stale_revalidating`：立即展示完整旧快照，同时返回去重的后台刷新任务。
- `stale`：保留旧快照，但来源最近失败且处于 60 秒重试退避；source_error_code 单独说明。
- `source_unavailable`：没有可展示旧快照，来源最近失败，snapshot 为空。

同一系列的活动刷新使用稳定 dedupe key，重复 GET/POST 返回同一任务。浏览器应使用
AbortController 取消页面离开后的轮询与请求；服务端任务独立完成，以供其他读取者复用。
任务完成后 bypass 客户端缓存重新读取；冷读结果必须从空值变为真实 snapshot_id。
输入没有变化时 ID 和首次发布时间保持不变，不能仅为刷新动作制造新的市场事实。
phase/progress 是真实执行阶段，不能作为数据已就绪或市场结论的依据。

可丢弃的价格缓存必须与不可变EventStore发布对应。缓存缺失、字段/元数据损坏、
跨市场引用或与发布内容不一致时，先有界检查最近8条同系列来源尝试，按最近成功
的发布记录恢复头指针（允许原输入重新出现后指向较早ID）。未能从这些记录恢复时，
再按该系列分区最多检查最近8条已知发布，作为有界历史LKG；此回退不承诺重建丢失的
完整发布次序，必须继续保留stale与错误状态，
返回有效完整LKG并标记stale；`source_error_code`可为`research_price_cache_invalid`
或`research_price_cache_missing`。后续仍由既有去重任务刷新，读取不修复缓存、不改写
事实、不重算分析。没有有效发布时保持空快照和真实任务阶段，不输出零价格或市场方向。

## 持久化与公式边界

`EventStore` 保存不可变发布，`PageSnapshotCache` 保存可替换的最新成功 head；归档位于
`APP_RUNTIME_ROOT/data/research/documents/`。HTTP 响应原文与标准化闭合 OHLCV 分别按
SHA256 压缩保存，快照注明 archive kind、源请求参数、读取时间及上一个增量版本。
缓存清理不允许删除已发布快照引用的文档。文件原子发布后，数据库快照/head/来源尝试
在同一个 writer_session 中提交；失败不会用空载荷覆盖旧结果。尚未实现归档保留期或 GC。
归档丢失时会完整重读，只有重新生成的输入哈希与原引用一致才恢复原文档并保留原
发布时间；损坏文件或无法重建原输入返回明确失败，不把不可读引用登记为刷新成功。

首次/每日完整核对最多 5000 根；其余刷新重读最近 300 根并合并闭合修订，离线超过
重叠范围时重新完整读取。一次回看无法发现重叠之外的历史修订，靠下一次完整核对发现。
网络并发最多 3，所有默认研究客户端共用每秒 4 次的低频请求预算，重试也计入。

历史公式版本 `crypto-price-v1`：EMA30/60/120/144/169/576/676 使用 first-price seed；不足周期
返回 immature，足量但 seed 权重尚未收敛返回 warming。缺口后只使用最后连续片段。
均线排列只说明排列，不能作为开仓许可。分形锚点需右侧两根收盘后确认；当前收盘
位于锚点哪侧不等于已识别完整突破回踩交易。ATR、NATR 和成交额比只作描述。

## 可复现实测

在 `source/` 运行以下命令，会访问公共 OKX API，并创建自己的空库与后端；结束时回收
进程及临时数据库。output 必须是不存在的新目录。不会读取或复制生产交易库。

```powershell
python scripts/verify_research_pipeline.py --port 8004 --output ../reports/research-live-<唯一名称>
```

2026-10-19 本轮证据在 `reports/crypto-upgrade-20261019/research-pipeline-live/`：
八个 SPOT 系列全部发布，98 份 HTTP 原始响应哈希核对通过；快照与不同绘图窗口回读
通过；两项实际页面浏览器检查通过，临时环境已删除。这只证明价格研究 REST 链路，
新研究页面、公共链上事实的正式展示、计划和研究回放尚未交付。

## 2026-10-19 CoinGlass 与研究页面增量

`/research-page` 已接入上述发布读取与真实任务轮询。前端只接收事实、来源和任务 ID，
不接收凭证。CoinGlass Key 由后端 `COINGLASS_API_KEY` 提供，SecretStr 掩码且不参与 repr；
本地 `.env` 被 Git 忽略。默认验证环境清空付费 Key 并禁用外部研究读取，避免测试消耗额度。
只有显式 `research_preview.py --live --include-paid` 才允许隔离预览访问真实付费数据。

CoinGlass 同一客户端至少间隔 2.1 秒请求；HTTP 200 仍检查正文 code。OI 是供应商
跨所汇总，资金费率为 OKX USDT 永续的 4H OHLC（单位 percentage_points，非实际结算
费用），清算为 Binance/OKX/Bybit 已发生量；当前未闭合 4H 桶不发布。ETF 为来源报告日，
当前每项 4H 请求上限 180 根（约 30 天，排除形成中桶后本轮为 179 根），并非已经
导入供应商套餐允许的全部历史。ETF 端点按原始报告日读取，最多保留返回的 1000 行。
原始发布时间未知时保留首次获得时间，缺少单家发行商字段保持缺失，真实零流量可展示。
HYPE ETF 已实测有数据，OKB 不虚构 ETF。所有精确值保留为 Decimal/字符串。

每项来源独立发布/降级；权限失败不会覆盖 LKG，也不会自动反复探测；用户显式刷新可
重试。当前 Key 的解锁计划和热力图权限不足。即使今后取得解锁权限，也须先完成
未来计划事件合同，不能直接当作已领取/可售事实发布。

## 个人研究计划与版本回看

2026-10-25：研究工作台已移除个人计划区块、列表读取及创建/关联入口；
以下接口仅保留历史兼容，已有不可变记录不删除。条件策略与判断留档仍独立可用。

| 方法 / 路径（前缀 `/api/v1/research`） | 用途 |
|---|---|
| `GET /plans?asset=BTC&product=SPOT&limit=20&cursor=...` | 当前租户的计划最新版本；1–50 条，cursor 为上一页最后版本 ID，同一时刻的记录不丢页 |
| `POST /plans` | 创建不可变初版；request_id 为 UUID 幂等身份，保存服务器时间，不能倒填创建时间 |
| `POST /plans/{plan_id}/revisions` | 追加修订；expected_revision_id 必须等于当前 head，否则 409；旧版本保留 |
| `GET /plans/{plan_id}/revisions` | 最近 100 个版本；更老版本仍可沿 previous_revision_id 精确读取 |
| `GET /plan-revisions/{revision_id}` | 精确回读某个冻结版本，租户不匹配返回 404 |
| `POST /plan-revisions/{revision_id}/replay` | 描述性价格条件检查；body 可含 as_of、price_snapshot_id；无副作用 |

写入允许 admin/trader/analyst；读取与条件检查也允许 viewer。身份与租户从现有认证
依赖取得，不接受客户端指定 actor/tenant。所有版本继续使用 EventStore schema_version=1，
业务修订序号单独保存为 revision_number；不生成 execution outbox、订单或账户成交。
本批不新增数据库表，也不宣称修复历史 Alembic 基线问题。

每版计划明确 hypothesis（trend_follow/reversal）、direction、thesis、execution_context、
触发/失效价格条件、initial_capital、additional_capital_limit、loss_limit、budget_currency
和 expires_at。价格始终为所选 OKX USDT 4H；实际现货/币本位网格等执行产品由用户另记。
金额、数量和价格必须用精确十进制字符串，不能提交 JS float；三个资金边界共用币种，
不得隐含换汇或把账户外备用金当作保证金。它们是用户写下的上限，未关联持仓前不能
宣称已自动检查实际投入或实际损失。

证据选择必须包含同资产、同产品的日线和 4H 两个已发布 ID，可选最多 40 条所选事实。
服务器校验记录/首次可得/发布时间均不晚于保存时间；跨资产（GLOBAL 背景除外）、
未来或不存在的输入拒绝。完整发布与事实副本冻结到版本中，价格过期或未冻结的证据
family 明确记录。草稿打开后行情更新不会暗改证据，用户可显式换用当前版本。
保存结果不确定时，前端锁定原内容并使用同一 UUID 重试，避免重复建计划。

新版本的 `frozen` 额外保存 `captured_at` 和 `sources`。每个来源状态包含 source_key、
attempt_id、ready/source_unavailable/not_observed、checked_at 与 error_code；只读取保存时
已经入库的来源尝试，未来或非法核验元数据降为 not_observed，保留异常说明。来源读取
成功不等于事实新鲜或市场方向。旧版本缺少字段时保持 captured_at=null、sources=[]，
不使用当前状态倒填历史。价格/事实副本及结构锚点继续从当时发布冻结。

`POST /plans/{plan_id}/revisions` 的 status=closed 是独立管理动作：terms 和 evidence 必须
与当前版本完全相同（否则分别返回 research_plan_close_must_keep_terms / _evidence），
结束原因另记。服务沿用原 frozen，而不重新冻结或依赖当前市场 head；期限已到也可结束。
冻结时间保留原值，旧记录以原 recorded_at 兼容；warning 明确 closure_reuses_frozen_evidence。
该动作不表示已平仓、实现盈亏或发生任何交易。重开观察需追加新的 active 版本并重新
冻结证据，仍保留全部历史。幂等身份、乐观锁和租户检查继续适用。

条件版本 `research-plan-conditions-v1` 支持 close_above/close_below/touch_above/touch_below，
均为含等号的阈值范围条件，**不等于穿越、完整突破回踩或形态反转检测**。复杂判断仍写
在假设与反证中，当前不会把文字条件自动判定为成立。

回看仅使用截至 as_of 系统已知的不可变 4H 发布；未指定 ID 时，服务器选择该时点已
入库的最近版本并返回其 ID。修订后的规则不进入旧版；旧版检查区间截止于下一版、
计划到期或 as_of 中最早者。保存时已经形成中的 K 线不使用其整根 high/low，时间边界
按整数微秒计算，避免保存恰好晚于开盘时误纳入前视数据。末端未完成区间也不猜测。

同根 K 线触及触发与失效时返回 ambiguous；两条收盘条件同时满足则失效阻止触发。
前序存在历史缺口时不跨缺口推断完整路径；若终止条件已在缺口前被观察到，则保留
该观察并标注后续缺口。无完整 K 线明确 no_complete_bar。日期到期与价格数据充分性
分别返回。所有结果只描述条件，不计算成交时刻、真实回报、费用、资金费用、滑点、
胜率或盈利概率；没有成交与费用模型时不输出貌似精确的 PnL。

### 条件回看 v2：起始收盘与触价可知边界

`terms.rule_version` 支持 `research-plan-conditions-v1` 和
`research-plan-conditions-v2`。省略仍为 v1，旧请求规范化、UUID 重试、旧记录及回放结果
保持原语义。研究页新建计划显式使用 v2；修订和手动结束沿用所选原版本规则，不能
悄悄重写旧计划。响应的 `rule_version` 始终对应所评估版本；OpenAPI 枚举同步声明。

v2 纳入计划保存时已经开盘、但在保存后及版本截止之前才收盘的首根 4H K 线：

- 收盘条件使用该次保存后收盘，不因为开盘早于保存时刻而漏掉确认。
- 触价条件若整根范围没有越过阈值，可以证明未触及；若收盘本身满足，可以证明
  至少在保存后的收盘时已经触及。这里只记录收盘后可知，不声称确切执行时刻。
- 仅整根高/低点满足而收盘不满足时，触价可能发生在保存前，不能判为已触及或未触及。
  返回 `state=ambiguous` 和 `events.kind=initial_partial_bar_uncertain`，notes 分别列出
  `initial_partial_bar_trigger_touch_time_unknown` / `initial_partial_bar_invalidation_touch_time_unknown`。
  此类不确定不由后续 K 线覆盖，不冒充两条件均已发生。
- 保存恰好在整点开盘时，前一根的收盘不属于新计划；微秒级边界仍用整数判断。
  截止来自 as_of、到期、后续修订或手动结束。尚未在截止前收盘的末根不使用最终 OHLC，
  也不猜测截止前盘中走势。缺少起始数据不跨缺口补推。

整根、完整处于版本生命周期的后续 K 线继续按原触发/失效顺序规则处理。v2 不加入
低周期数据猜测，不构成成交模拟、收益计算或交易建议。


## 公共源原文与持续采集

公共证据视图新增 `source_attempt_id`，指向**最近一次读取尝试**，其中的事实 ID 清单
说明该次实际解析的范围；它不表示视图中的每一条 LKG 都来自最近这次成功读取。
尝试记录使用现有 `research.source_attempt.v1`，原事实继续 `research.evidence.v1`，
均 append-only。没有新增数据库表或隐含修补历史迁移基线。

- `PublicSourceAttempt` 记录来源、UTC 接收/核验/入库时刻、状态、错误、请求参数、
  `documents`、`input_document` 与 `fact_ids`。原文清单只保存固定公共 URL、方法、
  白名单 JSON 请求体、HTTP 状态、类型/编码、接收时刻、正文 SHA256；不存请求头、
  Cookie 或凭证。存储的是 HTTP 客户端解压后的正文，HTML 和 JSON 均按原字节归档。
- 归档复用 `ResearchDocumentStore` 的原子发布、gzip 和哈希核验。磁盘文件扩展名仍为
  `.json.gz`，实际格式以清单的 content_type 为准，不能按扩展名假定 HTML 是 JSON。
  每个对象上限 16 MiB；当前成功批次 ETH 1 份原文、HYPE 3 份原文，另有解析输入对象。
- `input_document` 是本次解析出的精确事实 JSON，解析器版本 `public-research-v1`。
  原文与输入均在 writer gate 外落盘，随后事实 ID 与采集清单在同一写事务提交。
  失败记录已获得的原文或部分清单；无 HTTP 响应/空正文时不能伪造原文对象。
- 相同事实的再次观测保留原 fact_id、available_at 与 ts_ingest。新清单说明本次看见了
  相同内容，**不能倒称旧事实首次采集时已经拥有本次原文**。旧记录未归档的字段保持
  缺失，GET 可读，verify 返回 409 research_public_archive_not_available。
- verify 重新校验固定公共请求范围、来源身份、哈希和原接收时刻，重跑对应解析器；
  数据库中的原事实不修改。输入或原文缺失/损坏返回 503；解析结果变化返回 matched=false，
  不将修改后的结果偷偷重发为历史事实。未知 ID 404；非法采集元数据 503。

`research_public_worker` 在 desktop_light / desktop_full 下随应用启动，调度不依赖旧行情
预热完成；写入仍经过共享 SQLite writer gate，锁等待不表示事实已经发布。每 60 秒检查持久化采集时刻，ETH 成功间隔 6 小时、HYPE 15 分钟；一般失败
退避 5 分钟，已核验地址过期退避 1 天。两来源各自使用稳定 dedupe key，与浏览器目标
刷新共用任务。退出先停调度器，再取消/等待刷新任务，最后关闭数据库。应用关闭期间
不会继续采集；这不是 Windows 常驻服务或跨进程调度器。

设置 WORKER_PROFILE=none，或将 RESEARCH_EXTERNAL_READS_ENABLED /
RESEARCH_PUBLIC_WORKER_ENABLED 设为 false，可阻止自动采集。公共采集器不调用 CoinGlass，不改变既有付费刷新策略，不触发下单。
它仍受单进程 SQLite 边界约束；规模化索引、分页面读和归档容量/保留策略尚未完成，
当前不得自动删除已有引用原文。HYPE stock 与逐笔 buyback 继续分别保存、不累加存量；
达到上游成交条数上限明确失败，不将单次窗口称为全历史。

可复现实测（只读公开网络，新建隔离库；结束自动回收）：

```powershell
cd source
python scripts/verify_public_research_pipeline.py --port 8004 --output ../reports/public-evidence-<唯一目录>
```

该命令先验证 direct/proxy，再显式执行一次采集器 pass，确认立即再次检查不重复入队。
自动 worker profile 保持 none；采集完成后断开写入连接，再启动自己的只读验收后端。
通过正式 REST 离线核验与两种桌面/移动端 Playwright 检查，关闭进程并删除临时库。
普通全站验证仍禁用外部读取及付费 Key，不运行真实采集。


## 发布对照、采集原文预览与图表技术系统（2026-10-19）

`ResearchPriceView.change_attempt_id` 指向真正替换价格 head 的来源尝试。
`GET /api/v1/research/price-changes/{attempt_id}` 返回只读的
`price-publication-diff-v1`。发布 writer 在同一事务内读取被替换 head、记录 from/to ID、
追加尝试并更新 head；不是用旧快照的 parent_snapshot_id 猜测前序，更不是“上次访问”。
全量重新获取与重启用早先相同输入也有正确的实际前序；无变化检查保留上次有意义的
对照指针。旧 head 没有记录时明确缺失，下一次成功检查可建立 unchanged 对照。

两份完整冻结输入都通过哈希与分析输出离线重算后，才比较新增已收盘 K 线、共同区间
修订、旧历史补充、移出窗口与结构锚点/收盘位置。新增 K 线与历史修订可以同时存在。
口径不同、无重叠、行情时点回退、区间缺失、旧版本重启用分别说明；不能将这些变化
一概称为新行情或交易收益。首次发布没有前序，数量/涨幅保持 null。金额用 Decimal，
收盘差值与百分比在 50 位有效数字上下文中计算；此输出没有开平仓或 PnL 含义。
对照未记录返回 404，引用输入不可读返回 503，不阻止其他价格/证据继续展示。

`GET /source-attempts/{attempt_id}/documents/{digest}` 只允许读取本次尝试实际引用的
正文对象，不接受任意路径或任意其他哈希。每次最多 12000 个 Unicode 字符，返回
character_offset / next_offset；ETH 默认定位 historical_data，其他源从首字符开始。
可用 offset 分段读取，仍先验证整个对象哈希。前端以转义后的纯文本显示，不执行归档
HTML/脚本；正文独立按文档去重在途请求，切换资产/市场、暂停或离页取消读取。
原文核对和离线 verify 都是按需操作；失败不保留上一次的“本次核验成功”结果。

### EMA 与 VEGAS 联合确认

`ResearchPriceView.trend_systems` 和图表 `technical.systems` 是已发布价格分析的只读
投影，新发布默认 `ema-vegas-confirmation-v2`。EMA30 > EMA60 > EMA90 为多头排列，
严格反向为空头排列，其余为均线纠缠。VEGAS 短通道为 EMA144/169 的上下界，长通道
为 EMA576/676 的上下界。EMA12 高于短通道、短通道下界高于长通道上界为多头通道；
反向为空头通道，其余为通道过渡。两个系统方向相反明确 conflict；缺值明确
unavailable，不能解释为中性。历史 crypto-price-v1 保留原 EMA30/60/120 与收盘价参照的
v1 投影，界面明确标明旧参数；不覆写旧分析或 research-plan-replay-v1。详见下方参数升级。

只有两系统同向、收盘同时处于 EMA30 的相应一侧，并且全部所需 EMA 都达到原有
seed_weight <= 0.000001 的 ready 门槛，confirmed 才为 true。warming/immature 仍展示
已有曲线及各自状态，但不得称为联合确认。日线与 4H 分别核验，资金权限不参与投票。
这仍是技术趋势条件，结构突破/回踩和个人风险边界单独检查。

### 已确认摆动的斐波那契参考位

`GET /snapshots/{snapshot_id}/chart?limit=120` 返回 `technical.fibonacci`，版本
`confirmed-swing-fibonacci-v1`。所有计算使用完整连续冻结输入，与 60/120/240/480 根的
绘图窗口无关。绘图前还会重算校验完整 OHLCV 及分析输出，不能只比最后 EMA 值。

- 摆动仍为唯一高低点的 2+2 分形，需右侧两根已收盘；同根同时为高低极值时无法知道
  盘中顺序，两个点都不当作斐波那契锚点。连续同类摆动只保留更极端者。
- 自动优先采用最新有效 A/B/C：A 与 C 同类，B 反类，时刻严格递增且 C 严格位于 A/B 内。
  没有有效三点则使用最近两个有效摆动 A/B，只画回撤，绝不补造第三点。
- 回撤价位为 B - (B-A) × r，r 为 0、0.236、0.382、0.5、0.618、0.786、1。
  拓展为 C + (B-A) × r，r 为 1、1.272、1.618、2、2.618；不展示负价格拓展。
  精确 Decimal 计算，50 位有效数字。上/下行表示所选摆动段，不替代双系统趋势。
- 后续任一收盘越过 A、C 的反方向边界，分别使回撤、拓展失效；再次回到范围内不会
  暗中复活旧结构。失效价位可在明细核对，但不在图内继续画成有效目标。
- 可选 fib_a、fib_b、fib_c 为 `support:<epoch_ms>` / `resistance:<epoch_ms>`，至少
  同时指定 A/B，C 可省略。必须是该版本中真实已确认点且几何/时序有效，否则 422。
  返回最近 60 个候选加上实际选中点；UI 使用全站 dropdown，显示价格和 UTC 确认时刻。
  该动作只调整当前图表，不写历史、计划、交易事实或执行队列。新快照/上下文恢复自动。

图内同时展示 7 条 EMA 与两组带状 VEGAS、已确认 A/B/C、结构与有效斐波那契价位。
精确价位在图下可读，无需 hover；指针移动和方向键另可查看 K 线及各均线值。只有
Canvas 坐标与展示格式转 Number，数据库/API/分析价位仍为精确十进制。


## 图表参考位带入计划（可选、兼容旧请求）

计划 evidence 增加 `level_references`，默认空，最多两个且 target 不重复。每项包含：
`target=trigger|invalidation`、snapshot_id、formula_version、selection=automatic|manual、
2–3 个 anchor_keys、kind=retracement|extension、精确十进制 ratio。客户端不提交已验证
价格、时间或完整锚点作为权威；对应 price 仍在 terms.trigger / terms.invalidation。

服务端先检查幂等回执，再在 writer gate 外从归档完整输入重算；仅接受 evidence 所选
同资产/同市场的价格版本，校验当时已知、ID、完整输入哈希、算法、锚点时序/几何、
结构仍在该版本有效、比例存在，且重算价格与对应条件价格相等。被替换的输入身份、
损坏归档返回明确 503；价位、锚点、范围或时点不符返回 422。最多三组引用验证并发，
单请求最多两个引用，未增加外部请求或把文件 I/O/计算放入数据库写事务。

`frozen.level_references` 保存服务端重算出的 reference、input_hash、source_timeframe、
price、完整已确认 A/B/C 与 verified_at。来源可以是日线或 4H，计划的价格条件仍使用
原有 4H conditions-v1；不得据来源周期把条件回看偷偷改为日线。原版回看规则不变。

已有 UUID 的成功回执直接回读，不依赖归档仍在线。结束计划仍沿用原条件、证据和
冻结引用，核验时间保持原值；修订作为新版本追加。旧记录缺少引用时投影为空，不以
当前图表倒填，也不覆盖旧 payload。空引用从请求哈希的规范形状中省略，保持新增字段
之前的同 UUID 幂等兼容；非空引用参与哈希并被冻结。没有新增数据库表或历史重写。

前端锚点编辑区增加参考价位下拉和“带入计划触发价／失效价”。只填所选价格并展示
来源，不默认方向、假设、触发方式、资金、币种或期限，也不自动保存。其他草稿字段
保留。未应用的锚点、失效结构、图表身份切换中不可带入；已有不同版本草稿需先显式
换用证据。换证据保留手填价格，版本改变时解除旧引用；手改某个价格只解除该项引用。
保存回执未确认时锁定原请求，不能从图表改写待重试内容。人工选择引用不授予执行权限。


### 2026-10-19 参数升级：EMA30/60/90 与 VEGAS EMA12

新发布默认使用 `crypto-price-v2`，完整 EMA 集合为 12/30/60/90/144/169/576/676。
first-price seed、Decimal 精度、闭合 K 线、连续段与预热阈值保持原定义；公式版本进入
输入哈希，因此相同原始行情会生成新的发布身份，旧 v1 事实与冻结计划不改写。
图表及发布差异验证按各自存储的公式版本重放；v1/v2 之间明确为 formula_change，
不把参数变更解释为市场价格变化。旧 v1 仍支持原参数曲线与 v1/v1 发布比较。

`ResearchTrendSystems` 的新投影版本为 `ema-vegas-confirmation-v2`，新增
`ema_periods=[30,60,90]`、`vegas_reference_period=12`。EMA 严格 30>60>90 为多头排列，
反向为空头排列，否则为均线纠缠。VEGAS 以 EMA12 相对通道的位置判定：
EMA12>max(144,169) 且 min(144,169)>max(576,676) 为多头通道；
EMA12<min(144,169) 且 max(144,169)<min(576,676) 为空头通道；相等或重叠为通道过渡。
EMA12 的缺失、历史不足或预热同样参与 VEGAS 可用性与确认门禁。
双系统同向、收盘位于 EMA30 对应侧、全部必要 EMA 达到预热阈值才共同确认，
不改变需要个人计划的执行边界。

历史 `crypto-price-v1` 只读投影仍为 `ema-vegas-confirmation-v1`，明确
`ema_periods=[30,60,120]`、`vegas_reference_period=null`（原收盘价参照）。
Workbench 即使 TTL 未到期也将旧参数视为 stale，并保留旧快照、跟踪去重刷新；
失败保留 LKG，页面明确“旧参数，待刷新”，不将旧值冒充 EMA90/12。


### 历史证据分页（research-evidence-page-v1）

`GET /api/v1/research/evidence-history/{asset}?family=supply&limit=100` 只读事实历史，
不创建刷新任务、不读归档文件或调用外部来源。asset 为 BTC/ETH/HYPE/OKB/GLOBAL，
family 为 price/etf/leverage/onchain/staking/supply/macro/orderbook；权限沿用研究只读角色。
返回 asset、family、UTC as_of、records、next_cursor、稳定顺序和用途声明。
limit 1–200；默认 100。记录保留原始修订、首次入库时间和所有精确 Decimal 字符串，
不把旧修订折叠成一条“现在才知道”的事实。

首读可指定带时区且不晚于服务时钟的 as_of；省略则冻结服务当前时刻。下一页传
next_cursor 即可，游标自带资产、family、截止时间与最后扫描的事实身份。显式 as_of
必须与游标相同（相同时刻的不同时区表示可接受）。禁止换 scope 复用游标；缺失锚点、
错误编码或未来截止时间返回 422。游标是经服务端 scope/锚点校验的分页位置，不是授权
凭据，不依赖客户端保密；所有事实仍执行同一角色检查和两个数据库时间边界。

排序为 recorded_at DESC、fact_id ASC；大批同入库时间先取该时间的 ID 尾段，再取更早
时间，最多两个各自命中组合索引的限量读取，无 OFFSET 深翻页。每次至多扫描 limit+1
条候选；入库后新增的正常事实在原截止时刻之后，不进入后续页面。仍分别核验
available_at，旧导入异常时允许空 records 且有 next_cursor，调用方继续游标直至 null；
不得因空页误判没有后续历史。存储 payload 的资产/family/来源不符、事实时间与索引字段不一致或无法解析返回 503，
不包装成“无事实”。任意人工回填 ts_ingest 的历史修复必须另做审计，分页不是跨请求
长期数据库事务或数据库备份快照。

## VEGAS 触轨只读投影（2026-10-19）

已有快照 chart REST 的 `technical.vegas_observation` 新增独立口径
`vegas-contact-observation-v1`，OpenAPI 从 schema 同步生成。包含所选 `timeframe`、
最新已收盘 `event_time_ms`、历史可用性/预热、`excluded_direction` 和 `contacts`。
多头排列过滤 short，空头排列过滤 long；过渡为 none，历史不足/旧无 EMA12 参数为
unavailable。none 表示本过滤器没有排列排除，绝非开仓许可。

触轨分 price_range/range_overlap（OHLC 与收盘通道重叠）、ema12/inside，以及
ema12/crossed_between_closes。每项带 fast/slow、精确 Decimal 上下界及上一根收盘
相对当时通道的 above/below/inside/unknown；不推断盘中触及顺序或成交。价格跳空越过
通道而本根范围无重叠不算价格触轨。慢轨历史不足不抹去已有快轨观察。只读投影不
改写事实、计划或发布哈希；旧公式、原 confirmed 与斐波那契规则保持其版本语义。

## HYPE 披露计划与本地价格归档（2026-10-19）

已有 `GET /research/evidence/HYPE` 增加可空 `supply_schedule`，OpenAPI 自动包含
ResearchSupplySchedule/PlannedSupplyNode。独立于链上公共源、CoinGlass 权限与实际领取状态。
用户提供的 Tokenomist 截图归档为 source_document_sha256，13 个节点按披露内容转录，
quality=reported，source_basis=user_provided_tokenomist_capture。scheduled_date 仅日期，
quantity 精度 rounded_0.01_million，不把 9.92M 伪装成无限精度原始数量，也不固定截图美元值。
observed_at 为系统首次获得该版本的 UTC 时间，未来计划日期不充当已发生事实时间。
stage 只能 SCHEDULED；direction/decision_use 保持计划独立中性，不推断领取、可售、卖出或做空。
原快照和旧无来源白皮书种子不改写；不能把 Tokenomist 的 Whitepaper 标签当成已核验官方原文。

本地 CSV 通过 `scripts/import_local_price_archive.py` 离线导入，不新增公开写 API。
默认仅审计，显式 --apply 后在原 EventStore 追加 research.local_price_archive.v1 清单和
research.local_price_archive_chunk.v1 分片，原始字节 gzip/base64 保存、逐片/整文件 SHA256
核验。读取可还原原文件，再由 price_rows 返回精确 Decimal 字符串的有效价格与无效行代码。
单文件上限64MiB，每片4MiB；每文件 BEGIN IMMEDIATE 覆盖写入、提交或回滚，无 outbox。
相同字节与规格幂等；daily/24h 相同字节只保存一份，变更文件追加新版本。

```powershell
cd source
python scripts/import_local_price_archive.py --database runtime/data/trading_system.db --directory "E:/Personal/Research/Trading Research"
python scripts/import_local_price_archive.py --database runtime/data/trading_system.db --directory "E:/Personal/Research/Trading Research" --apply
python scripts/import_local_price_archive.py --database runtime/data/trading_system.db
python scripts/import_local_price_archive.py --database runtime/data/trading_system.db --export local-price:<id> --output restored.csv
```

导入前停止日常应用；导出以 exclusive-create 防止覆盖。只处理根目录已识别 BTC/BNB/ETH
价格文件，不导入策略输出或黄金实验结果。交易所、产品或报价币种缺失保留 unspecified/
null；ETH_1H 明示 ETHUSD，其余不猜 USD/USDT。日期列按 UTC 日期解析时明确标记假设；
周/月标签起终点未证实时不强行当开盘时刻。保留零成交量；零价或不一致 OHLC 行留在
原始归档、计入 invalid_rows，但不成为有效 K 线。现有市场行情不覆盖，也不将来源未确认
的现货历史冒充 OKX 现货/合约来消除均线历史不足。以后确认来源后另做明确补缺映射。

## 既有黄金策略写入的精度兼容修正（2026-10-19）

`POST /api/v1/gold/policy` 的金额、配置比例与回撤阈值在请求DTO直接解析为Decimal，
OpenAPI同步生成number/string合同。精确金额推荐十进制字符串；既有JSON数字仍接受其
已经提供的精度，不能从经过客户端float舍入的数字恢复原文。金额最多38位、18位小数，
NaN/Infinity和范围非法值继续拒绝。输出仍为十进制字符串，不新增路由或交易功能。
新SQLite结构使用ExactNumeric文本，PostgreSQL仍为原生NUMERIC；旧表的NUMERIC
affinity不能靠更换ORM类型消除，需按工程手册单独迁移。真实REST测试以
500.123456789012345678证明请求、服务、存储类型和回读均保留原值。



## 2026-10-20：HYPE 固定解锁日历

按用户明确指定，13 个节点作为 `research_supply_schedule.BUILTIN_HYPE_SCHEDULE` 随代码内置：2026-11-06 至 2027-10-06 每月 6 日 9,920,000 HYPE，2027-11-06 为 7,380,000 HYPE。`GET /research/evidence/HYPE` 在首次获得该表之后直接返回内置计划，不需要数据库播种、归档截图文件或任何 API Key；读取不新增事件，已有导入事实保持不变。后续导入或外部来源不能覆盖这份固定配置；更改计划须明确修改内置版本。历史 as_of 早于首次获得时间时仍保留原有历史读取语义。

`GET /market-events/supply-event-calendar` 使用同一常量投影 HYPE 节点，稳定节点 ID 为 `hype-fixed:YYYY-MM-DD`，替代列表中的其他 HYPE 排期并移除“来源待补齐”覆盖卡。响应条目新增 `event_time_precision`（OpenAPI 枚举 `timestamp` / `day`，默认 `timestamp`）；固定计划为 `day`，`event_at` 的 UTC 零点仅用于排序，不宣称日内解锁时刻。日期展示不受浏览器时区影响，美元估值仍来自本地实际 mark price，缺失时为空；不写死截图美元值。接口仍遵守 limit，其他资产继续使用原有已发布节点。

CoinGlass 自动同步和只读覆盖清单均不再包含 vesting，客户端也不再请求 `/api/coin/vesting`。研究页显示“系统内置固定计划”，实时供给采集失败不使固定计划失效。原供给阶段合同不变：这些节点为 SCHEDULED，实际领取/可售/卖出分别记录。


## 2026-10-20：归档容量及失败引用

现有REST的来源错误增加research_archive_quota_exceeded / research_archive_disk_reserve / research_archive_writer_busy等稳定可用性代码；响应仍保留完整旧事实/价格快照，不输出零值或市场方向。没有新增公开维护/删除API。

内部source_attempt可携带archive_document_hashes；CoinGlass包含当前任务取得的原文/解析行/目录哈希，失败同样保留。价格失败包含raw_document_hashes及已经生成的input_document，公共失败包含input_document。旧不可变记录不改写。

只读CLI：python scripts/audit_research_archive.py --database runtime/data/trading_system.db --documents runtime/data/research/documents。标准输出为research-archive-inventory-v1（schemas/research_archive.py），ready退出0，引用不完整/损坏/打不开退出2。只输出清单和人工复核候选，deletion_supported固定false。所有引用保留，无引用30日只进入人工复核；历史无根文件不能凭清单认定可删。CLI不需要付费Key。

## 2026-10-20：统一研究解释

本轮没有新增REST或后台外部采集请求。前端复用workbench、所选发布chart、CoinGlass
与公共供需现有响应，通过research-reading-v1纯投影形成主线、主要矛盾、下一步核验、
多空研究路径与带来源的依据。辅助事实晚于workbench.generated_at首次可知时不参与
该次联合解释，下一次工作台读取后再纳入；不把后取得的报告倒填成收盘时已经知道。
原始数据读取、刷新任务、AbortController、去重及LKG路径继续沿用。

该解释只读，不写EventStore、不修改canonical permission，不改变个人计划或回放口径。
判断依据中给出规则版本、事实/快照ID与事件时点；不是已经持久化的解释快照。
自动确认突破后复测、跨发布OI/费率变化与完整宏观/实体资金证据链仍为后续明确范围，
当前不存在这些证据时直接说明限制，不用语言模型或缺省分值填补。


## 2026-10-20：固定窗口比较与结构复测

新增GET /api/v1/research/observations/{asset}，必填product（SPOT/SWAP）、snapshot_id（4H已发布ID）和as_of（带时区的已知截止时刻）。返回ResearchSnapshotObservations：schema_version=research-snapshot-observations-v1，包含原始快照ID/输入哈希/市场身份/截止时刻、相邻闭合价格、三个资金窗口、两个结构复测状态与所用fact_ids。权限沿用admin/trader/analyst/viewer。未来截止时刻/跨市场或非4H为422，截止时刻前未知的快照404，归档或存储故障503。读取不请求供应商、不创建刷新任务、不写EventStore/outbox，不改变canonical permission。

price.from_close_ms与to_close_ms相差一根4H，不使用上次发布作前值。metrics按oi/funding/liquidation返回paired/missing_bucket/scope_mismatch/invalid_fact/publication_unavailable；缺失不填零。对照事实必须来自同一成功采集引用，具有相同资产、source、指标、单位、scope和4H字段，并在as_of之前首次可知且入库。每项带publication_attempt_id和observed_at；事件时刻不同于首次获得或再次采集时刻。来源可用态与数值对照状态分开，旧窗口仍可解释但不冒充当前驱动。

绝对差Decimal精确计算，百分比(后值-前值)/前值*100保留6位ROUND_HALF_EVEN；零前值不输出相对比例。费率差是percentage_points，百分比为空；清算差是两个独立4H总量的差，不是未来点位。USD OI为名义金额，含估值影响，不反推实际新增合约或资金流，不能归属新多/新空。口径依据：[CoinGlass聚合OI文档](https://docs.coinglass.com/reference/oi-ohlc-aggregated-history)、[OKX资金费用机制](https://www.okx.com/en-gb/help/funding-fee-mechanism-eea)。

retests使用confirmed-anchor-close-retest-v1：只取当前完整输入中的最新2+2确认锚点；确认之后严格收盘越过才开始突破序列，后续另一根K线高低区间覆盖锚价且收盘守住/受阻才记复测。同根突破不自证复测，收盘重新失守/收复标记invalidated，新突破另起序列。状态anchor_missing/history_gapped/waiting_break/waiting_retest/retest_latest/retest_held/invalidated互相区分，并带确认/突破/复测/失效UTC时刻及距复测根数。OHLC不还原盘中顺序或证明实际成交；本根结构条件与个人计划执行分开。

CoinGlass现有只读view同时改为跟随成功source_attempt.fact_ids，修复A->B->A时误选B的问题；保留原事实ID及首次可知时钟。最多8个成功引用版本内恢复LKG，逐项有界主键核验引用；无有效引用只展示明确标记的历史观察，不进入窗口比较。失败/损坏不改历史，前端保留同资产已有记录并标stale。

前端推导版本为research-reading-v2。第五个并行读取为本接口，主线/多空路径/资金区共享结果；日线显示或图表根数切换不改4H研究窗口。5/5失败时保留原价格，独立核验状态写入既有4H覆盖项；失败保留同输入旧核验，不把失败当方向。个人计划额外选择参与对照的前后事实ID，原计划条件版本不变。本版不宣称已冻结完整自然语言解释用于回放。


### 2026-10-20：排列投影v3与解释v3

workbench的trend_systems、chart.technical.systems对crypto-price-v2默认返回
ema-vegas-arrangement-v3。数值价格、EMA曲线、input_hash和原不可变快照不变，无需重抓历史。
EMA周期齐备后ema_maturity/vegas_maturity=ready；未满足名义周期为immature/missing。
confirmation_basis=period_complete_arrangement，history_contiguous按原quality/gaps核对；
confirmed仅为双系统排列同向且输入连续，不授予任何执行权限。

combined_direction只反映EMA30/60/90和EMA12相对整个快/慢通道的顺序；
price_vs_ema30=above/below/at/unavailable独立返回。seed_diagnostics.ema/vegas包含
status=converged/sensitive/unavailable、max_weight、tolerance=0.000001、basis=first_price、
decision_use=initial_value_diagnostic_only。种子系数不是价格误差上界或概率，不再阻塞排列。

crypto-price-v1仍返回原ema-vegas-confirmation-v1；内部离线显式version可重现v2门槛，
REST不新增查询分支。vegas-contact-observation-v2与新系统的周期口径一致，触及计算不变。
原发布对照trend_before/trend_after仍保留价格公式中的价线联合状态，字段描述和UI标明
其包含现价与EMA关系，不能作为v3排列结论。research-reading-v3在头部及依据中区分
排列、价格位置、周期缺口与初值诊断，保留旧v2响应的历史解释路径。


## 完整判断留档 REST

- GET /api/v1/research/reading-rules：当前v15纯规则八个代码模块（model、observations、reasoning、situation_inputs、situations、condition_transitions、situation_transitions、momentum）、reader_version和rule_digest，仅来自服务自身维护文件。v14保留七模块，v13保留六模块，v11/v12保留各自五模块；v1–v10留档仍验证和重放当时三个模块。
- POST /api/v1/research/readings：request_id UUID、rule_digest、inputs与output；显式保存当时浏览器判断。201回执含reading_id、租户/作者、as_of、recorded_at、规则摘要、reading_document及价格/事实引用。请求JSON禁止浮点测量、危险原型键、超大/过深载荷；金额仍为字符串。
- GET /api/v1/research/readings?asset=BTC&product=SPOT&cursor=...&limit=20：租户与资产/产品隔离，固定分区索引倒序分页，limit 1–50。
- GET /api/v1/research/readings/{reading_id}：完整artifact、原规则及receipt；不刷新来源、不重算当前市场、不借用最新规则。无权限或异租户404，归档损坏503；viewer可读、analyst/trader/admin可写。

输入固定日线/4H两个视图（可明确missing），generated_at不晚于保存；非空价格须与不可变发布及趋势投影匹配。辅助事实逐ID核对，观测按原as_of复核、4H技术选择按原锚点核对。旧/错误状态原样保留；尚未到截止时刻的事实不得被引用。rule_digest不匹配、引用或时钟不符返回明确422。相同租户UUID与请求体返回同一回执；变更请求体冲突，不覆盖旧记录；没有外部API请求与执行outbox。

verification=immutable_inputs_verified_browser_output_captured表示后台核对原始身份和可知时间，而文字与浏览器状态是捕获项；并非服务端重算/核准交易方向。前端保存前用服务规则Worker核对当时输出，回看可再次按留档规则离线重算全输出；不一致只报告，不覆盖历史。archive/reader版本独立于research-plan-conditions-v1，个人计划回放仍不评估实际成交、费用或PnL。


### 计划与判断关联

POST plans及revisions的evidence新增可空reading_id；非空须同租户与市场、在计划保存时已知，price_snapshot_ids精确匹配，fact_ids精确等于解释实际引用且属于该留档的事实集合。冻结结果frozen.reading包含原ReadingReceipt，包括reading_document、原规则摘要、as_of和recorded_at；计划captured_at仍是自己的冻结时刻。身份/时间/证据不符422，归档暂不可读503，均不追加计划。关闭版本严格沿用原条件、证据及关联，归档离线仍可结束；旧UUID重试不重新验证归档或当前规则。无关联时不把新增null字段纳入请求摘要，兼容旧幂等记录；旧JSON缺字段保持未关联，不倒填当前判断。

## 2026-10-20 宏观排期与 reading-v5 增量

`GET /api/v1/research/calendar?as_of=<aware UTC>`，admin/trader/analyst/viewer
均可只读。省略 as_of 使用当前 UTC；naive 或未来时点返回 422；来源文件无效/缺失
返回明确 503 `research_calendar_source_unavailable`。无数据库写入、刷新任务、外部
请求或付费配额。返回 `ResearchCalendarView`，OpenAPI 同步生成。

- `scope=GLOBAL`，`decision_use=event_context_only`。
- `calendar_id`/`source_digest` 识别已知排期版本；`source_text` 内嵌当时已核验来源
  全文，以便后续源文件变化后仍可回看；在核验时间之前不暴露后来获知的来源行。
- 最多 12 个近窗事件，前看 14 日、回看 48 小时；无近窗时可返回最近未来事件；
  `truncated` 明确截断。覆盖范围分别列每类首末日期及总节点数，不保证覆盖所有事件。
- minute 事件带 `scheduled_at`；date 事件该字段为 null，仅有纽约日期与 UTC
  `local_day_start/end`。DST 按 America/New_York 换算，不按固定偏移猜测。
- status 仅 scheduled / awaiting_release；release/consensus/surprise 均明确 unavailable。
  已过计划时刻不能自动升为 released，不产生超预期、出清、方向或仓位结论。

当前判断版本提升至 `research-reading-v5`，增加 calendar/calendarError 输入与
macroTakeaway 输出；inputIds 上限 49，事实数上限仍 40。后端验证排期输入与时钟；
冻结的三模块规则图离线回放宏观解释。v1-v4 原留档读取/UUID 幂等规则保持不变。

## 2026-10-20 链上转移与 reading-v6

- GET /api/v1/research/onchain/{asset}：BTC/ETH 为 Coin Metrics 日度原生单位背景；HYPE/OKB 明确 not_applicable。省略 as_of 可登记有稳定去重键的所选资产任务，返回 refresh_job_id；带已知 UTC as_of 严格只读，未来/naive 422，数据库不可读 503。返回 ResearchOnchainView，OpenAPI 自动同步。
- POST /api/v1/research/onchain/{BTC|ETH}/refresh：202 RefreshReceipt；analyst/trader/admin。external reads 关闭为 503；不调用付费 API。
- POST /api/v1/research/onchain-attempts/{attempt_id}/verify：viewer 亦可调用，离线比较原始 HTTP 字节、请求范围、规范化行、完整事实及 omitted_reports；matched=false 或明确 503，不更改事实。不存在 404。

ready 仅表示成功采集发布。records 是最多 14 个完整报告，omitted_reports 明确列出供应商 null 尚未齐备的报告日/转入或转出；不补零，也不丢弃其他完整历史。原始 HTTP 包括这些未齐行，原样哈希归档。未请求出来的日期不冒充已经覆盖。按当前地址标签回溯，未暴露标签注册表版本；不是历史 PIT 地址标签、实体/持币分层、投资者净买卖或完整 4H 流量。flash/reviewed/revised 及各自 status-time 分别保留，首次本地取得时钟不由报告日期或复核时钟回填。

研究解释为 research-reading-v6，新增 onchain/onchainError 输入与 onchainTakeaway 输出，inputIds 上限 64、事实上限仍 40。后台按同一 as_of 核验发布及缺口，留档保存原三模块规则；v1–v5 原规则/原 UUID 回执不改。链上摘要并入原资金解释，不放宽 VEGAS、个人计划或 canonical permission。

## 2026-10-20 政策文档与预期观测（reading-v7，已验收历史版本）

GET /api/v1/research/macro-context 返回 ResearchMacroView（GLOBAL、fed_policy/ff_forecasts 两来源）。省略 as_of 可登记去重任务；带 UTC as_of 严格只读，naive/未来时点 422，存储不可读 503。viewer 可读。POST /macro-context/refresh 返回 202 ResearchRefreshResponse，analyst/trader/admin 可写，外部读取关闭时 503。POST /macro-attempts/{attempt_id}/verify 原文离线核验，无网络；无记录 404、损坏 503。

政策事实：官方 RSS 仅选择标题完全匹配的 FOMC statement，拒绝纪要和任意域名/跳转。原文日期、纽约时区/夏令时、公布时刻与 RSS 一致，精确解析分数/十进制目标上下界；原始首发修订版本不冒称已被独立证明。事实 asset=GLOBAL，event_time 是官方公布时间，available_at 为首次本地取得。

网站预期：单独 VendorForecast/MacroForecastRecord 与 research.macro_forecast.v1，不混为实际公布。scheduled_at 可在未来；EventStore.ts_event 为首次观测，available_at/recorded_at 同时约束历史可知性。相同规范化报价重采保留首次观测；修订追加，A→B→A 恢复原报价身份。value=null 与 0 分开；reported_feed_rows 只表示本次导出条数，0 个匹配报价不等于指标预期为零或没有未来事件。网站没有暴露调查方法和原始发表时刻，不能称为独立核验的调查共识；排期前观测也不证明实际公布前已知。

正常公共采集器沿用同一 RefreshJobService，宏观成功采集后六小时再查，失败至少一小时退避。none/off 不自动启动；新授权526已用于一次109.15秒复验并消耗；辅助脚本失败与只读后核结果见 research-default-runtime-v9-seal.json，不得重复普通启动。默认只读快照和原值折叠共用时钟。research-reading-v7 新增 macroContext/macroContextError 与 macroContextTakeaway，事实引用上限 48、inputIds 128；v1–v6 按原规则保留原输入限制，旧回执不改。计划/留档 DTO 允许至多 48 个事实，预期 ID 仅作为留档上下文引用，不能成为实际成交/公布事实。

该版本仍不提供 CPI/PPI 原始公布实值、调查共识、超预期或事件因果反应；不改变 VEGAS 过滤、价格触发、失效条件与 canonical permission。

## 2026-10-20 ETH 协议提款状态与 reading-v8

GET /api/v1/research/eth-staking/{asset} 返回 ETHStakingView；ETH 两个原生状态指标，其他资产 not_applicable。省略 as_of 可登记共享去重刷新任务；带 UTC as_of 严格只读，未来或 naive 422、存储不可读 503。viewer 可读。POST /eth-staking/ETH/refresh 返回 202 RefreshReceipt，analyst/trader/admin；external reads 关闭为 503。POST /eth-staking-attempts/{attempt_id}/verify 为原文离线重算，无网络；不存在 404、损坏 503。OpenAPI 由类型模型及路由生成。

PublicNode 主网 genesis + finalized header + 同 state root 下 pending_partial_withdrawals/withdrawal_possible validators 四次 GET，单响应 4 MiB、全批 12 MiB、最多三次尝试与 60 秒截止。验证主网 genesis、头 SSZ root、供应商 finalized/非 optimistic 标记及状态时间；这是供应商报告的最终状态，不是独立轻客户端验证。原始响应完整哈希归档，规范化输入只保留 genesis/header 和状态内容确定性摘要，核验须重解析原文并比较全部事实。失败保留原文引用与旧成功版本，不返回假零；网络和归档在 writer 外，两个事实及发布引用在同一 writer 事务。

两个指标分别是部分提款申请额、协议可提款余额；金额原始单位 Gwei 精确除以 10^9。已到可提款 epoch 的申请单列，非零执行收款地址、零地址和等待执行凭证余额分开。请求额不保证按原额支付，可提款状态不等于到账、交易所流入或卖出；不与日度退出队列或完整 4H 流量相加。当前 actual_withdrawals=not_integrated、subsequent_transfers=not_observed，不能单独增加空头确认。

共享公共采集器按一小时 TTL 登记同一任务，失败回退十五分钟；原样保留首次可知时钟与 A→B→A 修订关系。状态超过两小时或更新失败保留上次证据。reading-v8 新增 ethStaking/ethStakingError 输入、ethStakingTakeaway 输出，事实及引用上限沿用 v7；后端按相同 as_of 重读验证，留档保存原规则图。v1–v7 原留档规则及幂等回执不改。

## 2026-10-20 完整执行提款窗口与 reading-v9

- GET /api/v1/research/eth-withdrawals/{asset}：ETH 的最近可核验完整 UTC 4H 执行提款窗，其他资产 not_applicable。省略 as_of 可登记共享去重任务；指定已知 UTC 时点严格只读，不取网络。未来/naive 422，存储故障 503；viewer 可读。返回 ETHWithdrawalView，OpenAPI 同步生成。
- POST /api/v1/research/eth-withdrawals/ETH/refresh：analyst/trader/admin；WithdrawalRefreshResponse 含 status、target_window_end 和可空 job。202 queued、200 current/backoff；已发布当前窗不重复抓取。关闭外部读取为 503。
- POST /api/v1/research/eth-withdrawals-attempts/{attempt_id}/verify：viewer 可调用，完全离线重放原始请求图、区块头哈希与提款树根，并比较规范化输入和事实。成功含 matched、original_responses、referenced_documents、network_used=false；不存在 404，损坏或不完整 503。

来源为 PublicNode 主网 genesis、节点报告的 finalized 信标头及对应执行块，执行头连续链与 Blockscout 的完整索引行。独立重算执行头 Keccak/RLP 和 EIP-4895 提款 MPT 根；不是独立 PoS/BLS 轻客户端最终性证明。原生区块边界与全局提款索引都须闭合，缺行、根不符、未知分叉字段、异常 RPC 正文均拒收，不补零。只准三个只读 RPC 方法；链 ID 使用正数 ID，节点可能对负数 ID 返回 HTTP 200/null。

每批最多 600 HTTP 尝试、3000 RPC 条目、32 MiB 成功原文、600 秒；单响应 1 MiB，信标块最多 4 MiB。原始响应按每包最多 32 条/8 MiB 原字节无损归档，含回执、每体 SHA256、字节数、空体及截断标记；规范化摘要另存。所有原文包和输入由 source_attempt 引用保护，不删除已发布历史。网络、归档和离线复核在 SQLite writer 外，单条事实与发布引用在一个完整 writer 事务提交；取消等待已准入磁盘写入，再记录失败回执。

目标窗口留 20 分钟最终性缓冲；到达新窗才采，失败/节点滞后至少十五分钟退避。失败、损坏新头或归档额度不足时保留可核验旧窗，明确 stale，不伪造当前零值。Gwei 以整数求和，金额精确到九位 ETH；零地址单列。奖励与本金未拆分，提款不等于交易所流入、可售或卖出，不能单独增加看空确认，也不与状态余额或队列相加。

research-reading-v9 增加 ethWithdrawals/ethWithdrawalsError 输入、ethWithdrawalTakeaway 输出；沿用 48 个事实和 128 个输入引用上限。后端按同一 as_of 重读核验；前端并入既有资金摘要、原值默认折叠。跨越工作台截止时刻的新发布触发一次有界重读；折叠、换市场和离页取消核验。v1–v8 的原规则、输入合同及幂等回执保持。旧 eth-staking 端点的 actual_withdrawals=not_integrated 仅描述该状态端点本身，实际提款由本独立端点提供。


## 2026-10-20 CoinGlass 持续采集（已验收）

REST 与采集器通过 shared_coinglass_research 共用同一服务、客户端和每请求至少2.1秒的限速锁；同资产仍使用 research:coinglass:{asset} 的稳定活动任务键。并发首次请求的OKX品种目录只抓一次，原文引用仍分别纳入各资金费率来源。

默认 desktop_light/full 在配置有效非空Key、允许外部读取且 RESEARCH_COINGLASS_WORKER_ENABLED=true 时注册采集器。start立即返回，先等待120秒，再每60秒只检查来源到期时间；none/off/disabled或缺Key不启动。四资产OI/费率/实际清算共12槽按15分钟复查；BTC/ETH/HYPE ETF共3槽按6小时复查，不向OKB猜测ETF来源。4H新窗口保留90秒供应商缓冲；此前检查未覆盖该窗口时优先更新。

仅到期槽位实际调用外部API；页面自动刷新复用同一规则，手动POST refresh仍显式force。权限不足需手动force重试；认证失败退避60分钟、限流30分钟、其他失败5分钟。一个来源失败保留旧事实，也不阻断同资产其他来源。损坏发布引用允许一次正常恢复请求，恢复失败后按来源退避。所有写入仍是原不可变事实与完整writer事务，不触及执行outbox。

没有新增对外REST接口或交易权限；原DTO、原文归档、as_of/首知时钟、v9规则图与旧留档保持合同。新增配置不修改用户本地.env；私有便携包的现有.env仅按此前授权原样打包。全量门禁及真实批次记录见coinglass-unattended，未重复任何实库普通启动授权。


## Codex 手动补录 CPI/PPI（2026-10-20）

使用现有运行实例的 writer gate，入口不启动后台采集、不直连 BLS，也不需要宏观付费 Key。
`RESEARCH_EXTERNAL_READS_ENABLED=false` 不妨碍显式导入已有检索材料。没有创建定时任务。

- `POST /api/v1/research/macro-releases/import`：admin/trader/analyst 显式导入
  `research-macro-release-input-v1`；返回不可变回执和 1–4 条 GLOBAL 宏观事实。
- `GET /api/v1/research/macro-releases?release=cpi&reference_month=2026-09&as_of=<UTC>`：
  只读、至多 8 个版本。月份条件先于 LIMIT；按首次导入时间倒序，不代表当前发布头。
  未提供月份时列出该发布类别最近导入的版本，不能从列表首项反推最新统计月份。
- `POST /api/v1/research/macro-releases/{import_id}/verify`：含 viewer 的读取角色可核验。
  比较摘录、规范化输入、事实主键/元数据/数值/时钟，不联网；`matched` 表示本地材料一致，
  不表示已由程序独立验证 BLS 内容真实性。

输入包含 release、reference_month、published_at、observed_at、BLS 归档 URL、
source_text，以及 measures：metric、series、change、adjustment、十进制字符串 value、
source_excerpt、locator、显式 provisional。仅接受 CPI-U 总体/剔除食品能源及 PPI 最终需求/
剔除食品能源的同比或环比。环比为 SA，同比为 NSA；PPI 剔除食品能源及贸易服务是另一口径，
不得填入上述 core 字段。允许只导入已确认的部分指标，其余保持缺失。

来源固定为 `codex_web_extract` / `tool_extracted_text`，事实质量 `manual`；不伪装原始
HTTP 响应或可独立证明的首次公布版本。校验要求官方 URL 日期与美东公布日期一致，摘录和
数值存在于输入材料、参考月份一致、时间有时区且观测不晚于服务端当前时间。
这些规则校验转录一致性，语义和官方内容仍需 Codex 对照原报告核对。

系统 available_at 固定为首次导入时钟，不能用补录的公布/检索时间回填历史可知性。
完整输入和工具摘录各归档一份，原文容量门禁及盘点覆盖引用。事实和回执同一事务提交，
无执行 outbox。相同输入（忽略重新观测时间及指标顺序）幂等；改变摘录、值、覆盖或定位
生成新的版本。重新导入旧版本返回原回执，不将其重新排序为当前发布头。损坏版本明确
报错且列表保留较旧可核验版本；不自动修复或覆盖。

Codex 每月操作：先核对官方公布日历；公布前独立保存预期及其来源，公布后检索 BLS
归档报告，按上述合同形成 JSON。首次使用先验证，再指向用户实际运行实例写入：

```powershell
python source/scripts/import_macro_release.py --input <检索结果.json>
python source/scripts/import_macro_release.py --input <检索结果.json> --apply --base-url http://127.0.0.1:<实际端口>
```

默认只校验，无网络/数据库写入；显式 apply 才写入，并立即调用归档核验。命令只接受本机
origin，禁用环境代理和跳转；多用户模式可通过 `RESEARCH_IMPORT_TOKEN` 环境变量传入
现有 Bearer，勿放命令行参数或材料。命令不启动应用、不打开 SQLite，因此不会另造竞争写者。
验证失败退出非零；如果写入已提交而随后的核验失败，明确返回 committed_but_verification_failed，
不能声称全部成功或重复创建新事实。

本增量完成补录/读取/核验链路；现有 macro-context、reading-v9 和页面尚未消费这些新版本，
其中 CPI/PPI unavailable 状态仍沿用旧合同。后续应增加明确发布头、事前预期匹配和版本化
判断留档，再接入主线解释；当前不输出 surprise、风险出清、方向或仓位建议。

## 强度与量价补充输入v17（2026-10-21，本批已验收）

`GET /api/v1/research/observations/{asset}`新增`include_indicator_context=false`。
显式选择时返回`indicator_context`，默认与旧请求均为null；不是新的采集器/worker，
不读取外部API或调度刷新。`include_historical`传播相同开关，历史只递归一层。
OpenAPI模型：ResearchIndicatorContextInputs，schema `research-indicator-context-v1`，
formula `crypto-indicator-context-v1`、对外64位、ROUND_HALF_EVEN，
`working_precision_digits=416`。原始和乘积累加保留保护精度，输出时才舍入；CCI直接
使用H+L+C，三分之一因子在比值中约去，避免常量典型价的舍入假偏离。日线不得晚于4H闭合；
缺日线、未知发布、归档不可读与晚于4H分别记录。各frame绑定源时刻/哈希/市场和
完整计算段，只有同源连续闭合OHLCV可计算。全输入最多5000根，不复制完整历史库。

| 输入 | 固定计算与有效边界 | 分类和显示选择 |
|---|---|---|
| DMI/ADX14 | 首根无DM，首14个实际变化对种子；DI最早第15根，ADX最早第28根，以14个有效DX均值种子，后续Wilder平滑；零TR未定义，正TR且DM双零则DX=0 | ADX<20、[20,25)、≥25，变化独立；DI正/负侧与交叉。不是额外方向票。此显式种子不声称与TA-Lib或旧技术页初始化完全一致 |
| KDJ9 | K/D初值50，RSV按当时最多9根高低区间，三分之一递推；第9根才可读，J无上下限；平区间内部RSV50不作为观察中值 | K/D双低≤20、双高≥80、其余、退化；K/D关系与J范围。只作折叠同源动量参考 |
| CCI20 | HLC3、均值与平均绝对偏差，常数0.015；偏差零时未定义 | ≤-100、(-100,0)、0、(0,100)、≥100与退化。只作折叠参考 |
| 滚动VWAP50/100 | 完整各窗口的HLC3按原volume加权；零总量不生成价格 | 收盘上/下/等于均价，均价同口径前值升/降/未变。不称实际成本或会话VWAP |
| OBV | 首根0累计，涨收盘加volume、跌减、同价不变；近5次变化/同5根总量，及5根价格净变化；最少6根 | 上涨根量较多/下跌根量较多/相同/零量，和价格变化联合说明；不是主动资金流 |

现货volume单位为base_asset，SWAP为contracts；不跨品种/市场比较绝对量。价格、数量、
均价、比值及累计量均为精确字符串，不用展示浮点作输入。阈值为描述性分区，不是
已校准概率或交易门槛。分类文本复用原摘要和折叠依据；KDJ/CCI不进入主线投票。
v17捕获核对当前/历史完整输入，冻结十模块规则；原v16九模块、v15八模块及更早原图
继续回放，原当前两个价格依赖含义不变。最终验收见执行记录。


## 主系统情景v18（2026-10-21）

v18发布时，`GET /api/v1/research/reading-rules`返回research-reading-v18及12模块完整图：原v17十模块保持原字节，新增primary_context.js与reading_v18.js入口。离线worker按reader_version选择原入口；v17及更早留档不重写。

`POST /api/v1/research/readings`的版本化output新增primaryContext，schema为ResearchPrimaryContext：fourHour/daily分别记录EMA、VEGAS、已知组合和完整排列过滤；当前状态另带两条paths、priceContext、focus及classification。scenario.research须与同side的路径metadata一致。该对象没有permission、金额、杠杆、概率等字段；不扩展交易权限。服务器核对投影来自原已验证价格输入，缺值与过期仍独立。v18允许最多34条有界理由；旧版30条边界不变。原字段、输入事实/归档依赖、UTC知情时钟与append-only收据保持。

## 2026-10-22：动态主周期阅读v22

v22发布时reading-rules返回`research-reading-v22`，二十模块冻结图；v21原十八模块不改。
输入仍为绑定的已发布日线/4H与可选完整UTC周投影，没有新增端点或采集任务。
`horizonContext.version`为`horizon-hierarchy-v2`，新增`primaryTimeframe`、
`tacticalTimeframe`；每行增加严格布尔`motionBlocked`与`pathLabel`。
主周期取三行中首个EMA up/down的最大周期，不因为该周期VEGAS反向而跳过。
战术周期为其下首个EMA反向周期；各周期VEGAS过滤分别决定对应side是否可研究。
4H的EMA运动与已有结构触发pathSide分别保留，不把多头触发改写为EMA多头趋势。
服务端从原发布重建并精确核对角色、排列、过滤、标题、边界、理由与事件/知识时钟；
拒绝角色或文字伪造，不新增仓位、杠杆、权限或交易事实。历史v19–v21合同不改。

## 2026-10-22：背离只读后端（后由v23接入默认研究阅读）

`GET /api/v1/research/divergence-context/{asset}`，viewer及以上可读。
输入：

| 参数 | 约束 |
| --- | --- |
| asset | BTC / ETH / HYPE / OKB |
| product | 必选SPOT / SWAP，4H与日线必须同资产/产品 |
| as_of | 必选带时区时间，转换UTC；不能晚于服务器当前时刻 |
| four_hour_snapshot_id | 必选`research-price:<64位sha256>`，必须是当时已发布4H |
| day_snapshot_id | 可选同类ID，必须是日线；未知或不可读作为日线覆盖状态返回 |
| limit | 最新事件数，默认12，范围1–24；另返回总匹配数和省略数 |
| expiry_bars | 形成后观察根数，默认12，范围1–120；非优化后的交易参数 |

输出`ResearchDivergenceContext`：`schema_version=research-divergence-context-v1`，
`four_hour`及可选`daily`为`research-divergence-v1`投影。
日线状态为`not_requested / not_known / after_four_hour_close / unreadable / projected`；
日线闭合截止不能晚于4H。未知4H返回404；市场错配或参数/知识截止非法返回422；
主归档不可读或投影错误、存储异常返回503，不返回空方向成功。

每个frame绑定snapshot/input/history_document、来源及发布时钟，状态区分ready、
history_gapped、unsupported_profile、unsupported_precision。输入仅沿用原归档连续
闭合段，上限5000根。Decimal输出为字符串，没有概率、分数或执行/订单字段。
frame的ready只表示该历史投影可计算，不是行情实时状态；调用方仍须保留原价格视图的
freshness，不能因该GET返回200而把stale升级为当前可用证据。
事件以同角色相邻2+2摆动配对，中间反向摆动为价格验证位；同根高低双角色歧义拒绝。
三项metric为`macd_dif / macd_histogram / rsi14`，同一价格锚点的本根闭合值；严格
普通/隐藏多空四类型及none分开。MACD沿用12/26/9首价种子、64位HALF_EVEN、柱值
DIF减信号线且不乘2；第34根才同时提供完整MACD，RSI14第15根、平盘未定义。

histogram另保留波峰、绝对柱面积、均值及各自类型。底部只用负柱波、顶部只用正柱波。
峰比较可用形成时已观察部分，完整面积比较要求两波均结束且左端非截断。面积为
`price_times_bars`，不能和均值或不同周期的强度等同。单有柱峰背离也能形成事件，
但与DIF、同刻柱值同属一个MACD家族，不累计独立投票。

事件状态为candidate、watching、price_confirmed、invalidated、expired。候选还需
1–2根右侧闭合K线；锚点确认后，以后续闭合价突破中间反向摆动判价格确认，以闭合价
越过第二锚点判失效；失效/到期不抹掉先前确认时钟。指标及柱波在形成时冻结，后续
行情不回写该前缀。当前MACD读数仍从momentum当前点读取，不能把形成时描述当当前。
`expired`只表示本次观察窗口结束，不等于从未确认、策略亏损或统计失败样本。
同一event_id只表示相同价格锚点身份；有限首价种子的计算起点滚动或OHLCV修订必须
另看first_open_ms及原始输入，不把重算差异当市场变化。不可变归档保留各自原状。

contacts以第二价格锚点的K线影线与事前价位相交为定义：只用开盘前已闭合的同周期/
日线EMA12/30/60/90、VEGAS144/169及576/676、已确认Fib回撤/拓展。保留价位范围、
源series/快照/哈希、计算前缀、闭合时刻和Fib锚点，不以新收盘均线或未来Fib倒画。
均线触位只要求历史达到对应周期数，不宣称种子已充分收敛；主系统成熟度/排列仍读
原trend_systems，不能由contacts升级过滤或确认等级。
历史源发布较晚时仍保留实际知识时钟；数学触位不代表当时实时捕获，尚未包含周线
价位、区域容差或回踩确认。

端点只读取、校验并纯计算，不联网、不刷新、不建任务、不写DB/缓存。计算移出事件
循环，端点最多并行2个投影。原v22图及所有旧留档原字节保持；浏览器画线及新阅读留档
由下方v23接线覆盖，跨参考页统一与预测增益仍待实施。


## 2026-10-22：背离序列与阅读v23

`GET /api/v1/research/divergence-series/{asset}`为viewer只读接口。asset/product/as_of约束
沿用context；必选`snapshot_id`绑定同市场4H或日线发布，`limit`默认120、范围1–480。
返回`ResearchDivergenceTrace`，schema为`research-divergence-trace-v1`：`frame`绑定原
snapshot/hash/history_document/完整计算起点及来源时钟，`points`仅为尾部闭合段的
`open_ms/dif/histogram/rsi`，数值为精确字符串或null，不能用返回窗口重新初始化指标。
未知快照404，范围/知识时钟非法422，归档或投影损坏503。非ready时points为空。
`DivergenceHistogramWave.peak_open_ms`另保留形成前实际柱峰时刻，不能定位到未来峰值。

默认`reading-rules`返回`research-reading-v23`，冻结22模块。新增输入
`divergences: {current: ResearchDivergenceContext|null}`及
`divergenceErrors: {current: boolean}`；当前只捕获current，未将背离接入前后情景比较。
旧客户端缺字段等同显式空值，旧v22保存结果不改；新捕获必须使用当前规则摘要。
输出`divergenceContext`为`research-divergence-reading-v1`，含fourHour/daily及summary/focus。
每期有status、eventId、kind、side、stage、holding、filtered、validation/invalidation、
features、contacts、summary/details/references。holding/filtered是严格布尔，无概率或订单字段。

服务端依原归档在输入所报as_of重新生成完整投影，再独立生成周期解释及所有文字；不只
比较浏览器提交的hash。v23允许最多36条有界理由，旧版边界不扩大。原两项price_snapshot_ids
保持，引用绑定已有当前价格根。MACD副图序列不重复存进捕获，留档保存形成时配对值，
离线worker加载22模块原图；v22及更早仍加载原图。已保存判断的首次确认时钟不可倒填。

详情读取共享AbortController与generation；迟到请求不提交，根改变清除旧派生输入，
同根可保留last_known；无有效事件用横杠。当前ready投影不能覆盖原价格stale。
当前只迁移研究主链路，旧技术/形态/监控/策略消费方尚未全部统一使用新背离解释。

## 2026-10-22 接手后：参考页同源背离读取

`GET /api/v1/research/reference-divergence/{asset}?product=SPOT|SWAP`，viewer及以上可读。
asset仅BTC/ETH/HYPE/OKB；不支持的资产/产品返回422，不借用BTC或现货。

返回`ResearchReferenceView`（`research-reference-divergence-v1`）：asset、product、status、
data（只含该市场日线/4H的ResearchPriceView）、divergences、weekly_context、errors。
status为available/partial/source_unavailable，价格自身ready/stale仍独立保留；available
只表示投影可读取，不表示实时。generated_at在读取两个发布头后冻结，后续均按固定ID
及此知识截止读取。错误码有界、分组保留；日线或周线失败不清空有效4H。

此GET不外抓、不刷新、不创建job、不写库；缺头明确source_unavailable，refresh恒为空。
沿用原ResearchDivergenceService及周线纯投影。三个参考页使用原v23冻结的
classifyDivergenceContext与dynamicHorizonHierarchy生成相同解释，不调用旧背离检测器，
不增加confidence、方向票或permission。参考页原图仍保留自身来源，不冒充OKX研究图。

当前旧instrument ID明确为USDT合约，参考行标OKX合约和4H/日线，展开显示证据收盘与
核验截止。1h/周线/月线及BNB不拿4H或别的资产替代；同范围网络失败保留标旧观察，
新价格根没有投影时清除旧解释，切换/离页取消请求，无新增timer。
跳转`/research-page?asset=...&product=...&timeframe=...`保留对应市场范围，参数均白名单校验。
v23的22模块及更早留档保持原字节。本批全站验收状态见接手执行计划，不能由接口实现
推定周线触位、背离变化比较或预测增益实验已完成。

## MV-C1候选留档扩展（2026-10-23，默认仍v24）

ReadingReceipt新增可选compression_snapshot_ids（0–4个research-price ID）及
compression_episode_ids（0–2个research-compression-episode ID），缺省为空，原两个
price_snapshot_ids语义不变。OpenAPI由typed receipt生成。候选v25以独立27模块图及
research-capture-envelope-v3传输完整诊断/箱体；服务端在展开后核验原始价格归档、
真实记录时钟、租户范围、依赖和独立输出文字。旧版不接受新输入，默认捕获仍v24，
本阶段未新增路由或向用户开放v25页面；不能把候选验证等同默认切换完成。

## 默认v25页面接线（2026-10-23，同版工程门禁已核验）

当前源码reading-rules返回research-reading-v25及27模块，历史留档仍使用各自所存规则。
研究页面以显式asset/product/as_of与两个native价格根读取compression，按租户列表的
最新已知episode及当前价格根读取演进。三路分别失败，不能把availability解释为行情0。
显式POST仅冻结观察；回执独立保存，刷新真实Workbench截止后重读绑定观察，再供
新的阅读/留档使用。原v1/v2参考接口语义继续固定，不随新默认重新计算或扩展范围。
默认切换同版5105项pytest通过、3项既有可选skip及12冷启/11 SPA/8压力通过。
完整证据及来源/收益限制见升级执行计划；API读取和观察记录不生成订单或已校准概率。

## M3独立参与输入读取（2026-10-23，后端基础接入中）

`GET /api/v1/research/participation/{asset}`允许viewer及以上读取。asset仅为
BTC/ETH/HYPE/OKB，必选product=SPOT|SWAP、带时区的UTC as_of和
four_hour_snapshot_id；可选day_snapshot_id及spot/swap/oi_attempt_id固定各自回执。
limit默认120、范围1–480。返回ResearchParticipationContext，OpenAPI由DTO生成。
4H价格根必须有效；日线缺失或不可读保留4H。未知主根/显式回执404、范围或知识
时钟非法422、主价格归档不可读503；无角色403。单份来源读取异常独立表达，不能
把索引不可读写成not_observed，也不清空另外两源。

four_hour/daily为原生价格OBV，从完整有限历史首收盘零种子计算，尾部裁剪不重置；
现货成交量单位为基础币，合约为张数。spot_cvd与swap_cvd各用独立4H主动买卖
provider USD金额，不能称USDT量、净资金流或持有人换手。每个连续段有本地起点，
缺口重置；跨锚点比较使用完整区间原始delta之和，不能相减已舍入累计值。
quantity_oi为基础币数量OI；首值保留数量而不造前值，前值零时百分比为空。
CVD/OI显式标记与所选价格的same_market或cross_market_context关系，日线不拼造
4H衍生确认。覆盖按所选价格闭合窗口计数，缺口不填零。

旧flow原文只证明已发布的市场声明，scope_basis保持
published_source_claim_not_archived_request；闭合截止由对应已发布联合事实见证，
不能用稍晚的总采集完成时间提升形成窗口。新独立来源只有实际归档并核验不含凭据的
请求URL/参数/状态/响应hash和接收UTC时钟后，才输出archived_request_verified；
接收时钟限定该响应的闭合范围。原文额外恢复的bucket绑定所选回执发布时间，不能
称已证明最早首知。各源独立失败与LKG回退，过期/回退标stale。

GET只读已发布价格/回执及有界原文，不外抓、不创建job、不写库；三源独立session，
每端点同时只允许一个投影以限制最多三个源session。此只读合同不表示页面解释/捕获
或策略收益已经交付，默认v25及旧图不变；采集端接线见下文。

### M3采集与独立回执

已有CoinGlass刷新任务及四资产worker复用原flow请求，分别向
coinglass:{asset}:participation:spot|swap|oi追加带reported-okx-participation-v1版本的
source_attempt。没有额外重复抓取同一组三路history。成功回执保留bucket_count、
checked_at、响应/请求绑定/品种目录文档hash及完整引用列表；失败保留具体错误和
已取得的诊断文档。旧联合flow继续要求闭合窗口交集与相邻OI，不能以部分成功放宽。

三路分别执行15分钟有效期和4H边界检查；权限不足仅显式force重试，限流/认证失败
分别退避30/60分钟，其他失败退避5分钟。一源到期时可复用另外两源的原始文档、
接收时钟及原回执，不重新发布或刷新其checked_at。旧联合flow权限失败不能阻止
首次独立采集。GET仍不采集、不调度、不写入，未新增下单接口。

请求绑定文档允许记录100–599的HTTP状态用于诊断，只有2xx且provider code=0、
原始行有效且存在闭合桶时才可发布ready。响应接收时钟在解析、归档与HTTP客户端
清理前冻结；固定公共地址、实际参数及重定向边界均校验，不存认证header或Key，
拒绝凭据回显。原文限制1MB、2万节点/30层，超限是一源解析错误，不清空其他源。

各源使用独立writer事务覆盖append/flush/commit或rollback；单源SQL失败回滚并关闭
session后继续发布其他源，随后让刷新任务失败以便补采。旧联合事实写入失败同样不
丢弃已经采集的独立市场。归档盘点保护三种新hash字段，不依赖冗余列表才识别引用。

### M3共同价格锚点比较

`GET /api/v1/research/participation-comparisons/{asset}`允许viewer及以上读取。
asset/product/as_of、必选four_hour_snapshot_id及可选day_snapshot_id、三种attempt_id
与participation曲线接口相同；limit为配对数（默认12、1–64），expiry_bars为价格观察
期限（默认12、1–120），两者都不是经过收益验证的交易参数。

返回ParticipationComparisonContext（research-participation-comparison-context-v1）。
four_hour/daily为独立原生价格frame，spot/swap/oi保留各自来源回执及输入hash。
每个frame按同角色相邻2+2价格摆动、实际中间反向摆动和既有价格生命周期输出pairs；
包括无背离的配对，不以MACD已经出现背离为前提，也不另找OBV/CVD极值替换价格锚点。
未满两个右侧闭合bar的候选保留pending_right_bars，不提前写formed_close_ms。

每对输出OBV、现货CVD、合约CVD的raw_change/relation/kind及覆盖。比较区间不含
第一锚点自身增量，CVD必须包含两个锚点及全部中间4H桶，缺一根就是coverage_missing，
不跨局部累计重置段比较。原始区间增量不由两个已舍入累计水平相减；相等价格或零增量
保持kind=none。OBV按所选产品分别使用基础币或张数，CVD为provider USD，并明确
same_market/cross_market_context；不混加单位或重复产生方向票。

quantity_oi仅比较两个端点的基础币数量，同时报告actual/required覆盖；中间缺口不
抹掉有效端点，也不把端点差称为连续资金流。首值为零时保留绝对变化、百分比为空，
单凭OI变化不推断多空。日线仅比较原生OBV，CVD/OI明确not_native_timeframe。
knowledge_floor_at是所选价格与来源发布时钟的较晚者，不声称过去已知的交易信号或
全局最早首知；knowledge_basis继续明确publication_bound_derivation_not_first_observation。

未知价格/显式回执404，参数、范围或知识截止非法422，主价格/比较不可读503；日线
或单份来源失败保留有效4H及其他measure。两条participation GET共用一个投影门禁，
最多三个源session；不外抓、不调度、不写库、不生成订单。原曲线接口合同保持。

### M3候选v26阅读与留档（尚未默认启用）

候选research-reading-v26在旧v25的27份原字节模块外增加participation_context、
reading_v26和capture_v4，共30模块；正式reading-rules和页面仍使用v25，当前正式
capture接口不会接受候选规则摘要。候选独立验证路径要求inputs显式带participation
（ComparisonContext或null）与严格bool的participationError；绑定原4H/日线价格根、
原档、默认limit=12/expiry_bars=12和不晚于研究截止的核验时间。

新增participationContext独立展示最近高、低点各一对，包括无背离配对，不改变原方向、
权限或其他判断字段。服务端按所存context.as_of从原档独立重建完整投影和中文文字，
再核对完整输出及participation reason；不把当前最新来源代入旧知识截止。来源失败、
同根旧核验和不可比较分别保留状态。形成第二锚点的收盘也可以确认价格越过中间颈线，
不得额外要求再等一根bar；仍不能据此推断当根交易成交顺序。

ReadingReceipt新增默认空的participation_attempt_ids（所选及最新回执，最多6个）和
participation_witness_fact_ids（旧联合源闭合见证，最多3个），归档盘点保护这些引用。
历史请求哈希与规则模块不改写。新research-capture-envelope-v4无损编码八类证据，
可读旧v3/v2，旧v3不接受v4；wire 450KB/20k、展开40k节点/30层/1MB继续保持。
归档Worker仅使用所存30模块，结束、错误或取消均回收Worker及Blob URL，不请求行情。
本阶段候选解释/留档验证不等于UI接线、真实新版本捕获、M3最终验收或策略收益证明。

### M3 v26页面接线（已完成同版验收）

当前源码reading-rules、研究页解释、capture入口和便携元数据已同步到v26/30模块；
原v25的27模块及候选v26的30模块字节均保持。版本切换不修改原有方向、过滤或权限。
正式页面只读同一价格根与服务端研究截止的participation-comparisons（12对/12根观察）
和participation（480根曲线）；两者独立成功/失败，使用原详情的代际与AbortController。
同根失败保留标旧LKG，新根/资产/产品清除，跨周期只读取各自原生序列，不补采或调度。

价格与副图共用时间轴；单个副图切换MACD/RSI/OBV/现货CVD/合约CVD/数量OI，日线
仅接原生OBV。CVD分段、OI缺口均断线，配对不能跨缺口连接；配对来源hash未与曲线
绑定时不叠加锚点。配对原始变化、单位和价格端点直接可读，完整来源时钟在原判断依据。
曲线仅属显示，不加入capture输入；所需价格/源原档依赖由完整比较及回执保护，留档
与回放不随显示模式变化。新v4传输保持原预算，历史v3/v2及旧规则回放继续兼容。

本批同版5327项pytest、3项既有可选依赖skip、12冷启动/11 SPA/8压力通过；19次实际
服务端捕获/回放、46张fullPage、归档引用0问题、自有实例与临时库回收。详细证据见
升级计划和`proof-m3-ui.json`，该证据不证明交易收益。

## M4 策略合同与市价情景 REST（2026-10-23，消费者口径已验收）

### 最新候选：单一配置建议（同版最终门禁已验收）

1303文件冻结版本已通过5471项pytest、3项既有可选skip、12冷启/11 SPA/8压力；
170项专项、187项内置3.11、16实际scope及48次同源三族预览通过，旧64份管理版本
保持原JSON。当前日志异常0，自有实例/精简库回收。三族预览不代表历史登记信号，
本验收也不证明配置档位最优、策略样本外收益或整个M4完成。

现有preview/register/revision REST增加`research-opportunity-terms-v1`与
`research-opportunity-proposal-v1`，旧`research-strategy-terms-v1`仍按旧口径解析。
新terms只有来源、规格、过滤、策略参数、方向、综合成本、allocation_policy与假设，
不含risk_budget/equity/已有敞口/保证金字段；多余账户输入按schema拒绝。
`allocation_policy.version=opportunity-allocation-policy-v1`，显式Decimal字符串
`cap_percent`范围0–20；页面默认用户选定的20。归一化数值可序列化为`2E+1`等科学
计数法，客户端须精确解析，不能用字符串形式差异认定值变化。

`allocation.recommended_percent`为唯一主要配置指标，基准是投入本金／合约保证金
占总资产的百分比，不是损失预算或杠杆后名义敞口。价格资格完整时按试探/基线/压缩
三族分别取上限的1/4、1/2、1，即默认5%/10%/20%。这只是版本化初始规则，不是
回测最优值、胜率或账户风险批准；须随后满足冻结入场条件，用户自行选择是否执行。
真实过滤不通过输出0%，冷/失效来源和stale输出null及独立可用性原因。现货不提供
做空配置。新候选没有sizing，也不会因缺账户金额而blocked。

新参数`liquid-strategy-parameters-v1`采用确认收盘参考价在冻结入场区内、下一完整
周期按该参考价完整成交；仍保留最大追价规则。`liquid-aggregate-market-scenario-v1`
明确不单独建模部分成交、跳空、深度冲击，止损/目标按计划价，时间退出用上一完整
收盘参考价；主动分批按计划比例精确退出。旧开盘跳空/订单最小量等语义不重写。
缺失K线不等于市场跳空，仍保留coverage_gap；同柱止损和目标无法判断先后仍未知。

只读回放新增`liquid-aggregate-strategy-simulation-v1`，内部固定一原生单位，仅用于
归一化，不是建议订单量。`entry_notional_total`累计各次模型入场名义金额，
`net_return_percent=net_pnl_scenario/entry_notional_total*100`（Decimal416）；
无入场或总净结果未知时收益率为null。综合1%仍每次入场预留一次，不重复扣分批退出。
该收益率不含用户选择的杠杆，也不等于账户收益；页面隐藏内部参考数量和USDT数值。
下文逐项费用/资金预留及原aggregate模型属于既有合同版本，保留兼容，不作为新流程门槛。

用户4H及以上交易采用单一综合成本情景，页面默认1%，不要求逐项手续费/资金费/
滑点输入。`terms.costs`新增`aggregate-round-trip-cost-v1`，字段为
`basis=round_trip_entry_notional`、Decimal字符串`round_trip_rate`（默认界面提交
`"0.01"`，范围0≤rate<1）、`currency=USDT`、`recognition=reserve_once_on_entry`，
以及`components_evaluation=bundled_not_separately_modeled`。取消勾选提交显式`"0"`；
API仍要求显式成本对象或null，不替外部调用者偷偷补1%。原逐项DTO/旧哈希保持原样。

新仓位公式`linear-aggregate-cost-risk-reserve-v1`将入场至保护止损的价格损失加上
允许入场区域最高名义金额的综合预留，再受原风险/资金/名义敞口限制并向下取整数量。
回放选用`aggregate-market-scenario-v1`及`aggregate-strategy-simulation-v1`：每次
实际模拟入场按入场价×原生数量×乘数×比例预留一次，再入场另计，分批/最终退出不重复。
输出`aggregate_cost_scenario`；已完成且路径明确时净结果=模型成交毛结果−该预留。
itemized `fees_scenario`/`holding_cost_scenario`/`slippage_cost_attribution`为null，
不发布虚构分项，也不在成交价再额外加同一滑点。未闭合/歧义/缺覆盖结果仍未知。
旧合同继续选择原逐项市价情景，修订显式形成新版本，不重写旧成本或回放。

结构失效只由对应周期已完成K线的收盘价实质越过原固定边界确认；影线越界后收回、
恰好收在边界或未完成K线不能单独确认失效。OHLC不证明清算因果。盘中保护止损是
独立退出条件，触发不等于结构破坏；本次没有把既有保护止损暗改成等收盘退出。

此前综合成本/结构口径已通过同版5455项pytest、3项既有skip、12冷启/11 SPA/8压力，以及16个实际
scope的来源/API/页面流；旧32份管理版本保持原JSON。此处只验收合同与消费者，
实验登记/配对报告的外部原型尚未挂入正式路由，不能从本节推导已验证策略收益。

源码新增独立策略域；原手填`plans`及其条件回放保持原语义。下列路径均位于
`/api/v1/research`，运行时`/openapi.json`提供完整输入/输出schema。

| 方法与路径 | 行为 |
| --- | --- |
| POST `/strategy-instrument` | 按具名 source attempt 和 catalog SHA256核验已归档规格，返回available/unavailable；不联网、不建任务、不写库 |
| POST `/strategy-instrument/lookup` | 从显式传入的0–2个既有book/trades回执解析原始目录SHA256，再复用规格核验；不猜哈希、不查最新头、不抓取、不写库 |
| POST `/strategy-proposals` | 提交显式terms；服务器重建价格与规格，返回价位/仓位研究情景或具体blocked/source_unavailable原因；不登记 |
| POST `/strategies` | UUID幂等追加第一版研究合同，返回201；不会创建订单或Fill |
| POST `/strategies/{strategy_id}/revisions` | 带expected_revision_id追加修订，禁止覆盖旧版本 |
| POST `/strategies/{strategy_id}/close` | 追加终止新入场资格的管理事实；复用原证据，来源故障期间仍可关闭；关闭不是平仓成交 |
| GET `/strategies` | 按asset/product/timeframe、UTC as_of和cursor读取租户内最新版本，limit 1–20；先定head再分页 |
| GET `/strategies/{strategy_id}/revisions` | 读取租户内、截止时刻已知的版本史，limit 1–50 |
| GET `/strategy-revisions/{revision_id}` | 读取指定不可变版本；跨租户或当时未知均404 |
| POST `/strategy-revisions/{revision_id}/replay` | 显式指定evaluation_snapshot_id与UTC as_of，以所存参数/费用和数量做只读市价情景回放 |

preview/读取/回放允许admin、trader、analyst、viewer；追加/修订/关闭允许前三者。
lookup输入为`series`、`source_attempt_ids`、UTC `as_of`、显式`maximum_age_seconds`
和`research_validity_seconds`；回执ID必须唯一且有界。成功返回绑定原请求的projection，
失败返回unavailable及具体error_code/candidate_errors，projection为空；没有回执不伪造来源。
金额、数量、价格、费率以Decimal字符串输入/输出，禁止浮点；计数才使用整数。
金融输入沿用64有效位有界校验；派生保证金等可保留更多Decimal位，并明确416位计算、
预留金额向上舍入和数量按lot精确向下取整。杠杆3等非终止小数不能被截成低估的保证金。

terms绑定同一asset/product/周期及知识截止的价格根与规格回执，包含显式filters、
parameters、direction、thesis、costs和risk_budget（后二者须提供对象或明确null）。
服务器从原始归档重新计算完整价格分析并核对，客户不能提交自定箱体/ATR当作行情。
`primary_timeframe` v1明确为日线；触发周期4H或日线。压缩/成交基线的阈值必须显式登记。

`ready_for_market_scenario`仅指该份具名市价研究情景可计算；辅助证据、实盘账户、
强平和实际资金费仍未评估，`execution_authority`始终为none。缺成本或预算保留quantity
为空；不把未知量补成0。归档不可验证时preview给出可用性原因，登记返回409不追加
虚假引用；可验证但过滤/预算未通过的假设可以作为blocked版本记录，不能运行成交模拟。

UUID在同一租户内绑定完整语义请求及目标strategy_id；重复请求返回原始回执，换body
返回409。修订须比较当前head；同一strategy不允许换市场/方向/策略族，关闭后不原地
复活。写入、flush、commit或rollback覆盖同一writer_session，来源读取/计算在锁外；
接受时钟处再次检查价格、目录与风险新鲜度。新事实类型`research.strategy_revision.v1`
使用现有EventStore（无额外表DDL），其schema v1与文档/事件依赖进入归档盘点。

回放只能使用指定已知价格根，原形成前缀有修订或无法核对时明确409；缺归档为503，
不偷换最新价格。旧版本只允许在其生效期内产生新入场；修订或关闭后，已有模拟仓位
仍依原版本退出，不把管理事实当作平仓。闭合版本本身不能新建模拟，需读其前一active
版本；其只读回放保留actual PnL未评估标签。同根止损/目标双触保留ambiguous，总净值
为空；固定持有成本情景不冒充实际funding。接口和核心测试仍不能代替后续页面、真实
数据流、最终同版浏览器门禁及样本外增益验证。

消费者入口为研究页“个人研究计划”中的“条件策略”，沿用独立合同，不改变手填计划。
候选预览分别显示来源可用性、价格资格、冻结价位及未知仓位；综合成本/资金保持精确
字符串。输入变更使预览失效；同输入更新失败保留旧候选但禁止登记，成功重核后才恢复。
登记/修订/关闭的UUID和完整原请求在结果未确认时保留，关闭窗口或SPA切换不改写它；
只能显式重试同一请求。修订锁定市场/方向/策略族，关闭仅终止后续入场，不记实际平仓。
登记回执独立展示，列表重新读取使用服务端最新截止；不得伪造Workbench时钟。
回放绑定当前选定评估价格和实际服务端读屏障，事件分组展示，净结果仍标记为市价情景。
消费者接线验收进行中；具体同版门禁结果以升级计划与外部验证报告为准。

## 历史价格诊断来源登记（V2.6增量，基础批已验收）

独立于原事前实验与正式条件策略，不接受账户、利润、价位测量或客户端首知时钟。
协议固定为 `historical-price-diagnostic-protocol-v1`、`archive_prefix_diagnostic`，
`point_in_time_claim=false`、`authority=none`；不是事前信号或真正样本外收益证明。

| 方法和路径（前缀 `/api/v1/research`） | 输出/副作用 |
|---|---|
| `POST /historical-diagnostics` | `DiagnosticRegistration`，201；仅追加登记，不启动执行或返回收益 |
| `GET /historical-diagnostics/{registration_id}` | 读取原登记，可传UTC `as_of`，无写入/计算/来源请求 |
| `GET /historical-diagnostic-campaigns/{campaign_id}/registrations` | 固定截止和快照分页，`limit` 1–50 |

POST使用 `DiagnosticRegistrationWrite`：UUID `request_id`、独立诊断 `protocol`、明确的
`sources`（每项series+实际价格snapshot_id，至多16），以及可空的 `expected_registration_id`。
允许缺选定来源，以保留未知分母；不得上传 `inputs`、`source_cutoff`、净收益、账户或自定几何。
数值口径沿用精确Decimal字符串，建议投入上限20%、成本预留1%及三族共同比较规则保持。

服务端在独立读session和线程中核验归档/原价格公式，再进入writer事务检查campaign头、
次数及实际接受时钟。`source_cutoff` 是核验开始时真实UTC，`recorded_at` 是事务内接受UTC；
二者不倒填为历史决策时点。回执和每个有效源的完整内容哈希形成 `input_manifest_hash`，
原来缺失的选择冻结为未知。未来修复只可用于新尝试，不能静默升级旧登记；原有效源丢失
或变动时后续重建明确失败。UUID精确重试保留原始全部JSON和时钟，不重新核验来源。

同campaign不能移动窗口、宇宙、方向或结果口径；参数尝试按租户追加编号和前序ID，
`declared_previous_attempts` 不得隐藏本地已存或上一轮自报的尝试。外部次数仍是用户声明，
不是独立审计或校准概率。历史分页的 `cursor` 必须携带原 `as_of` 与 `snapshot_id`，
不受随后新登记影响。不同租户读取记录返回404，跨租户列表为空。

写角色为admin/trader/analyst，读角色另含viewer。主要错误：422（合同、未来截止、
未结束历史窗、无原截止/快照的cursor），409（UUID内容冲突、头冲突、隐藏尝试、
不完整链或campaign范围/窗口变动），404（登记不存在或当时未知），503（归档/合同不可核验）。
有效源实际历史/文档和前序尝试由 `research.diagnostic_registration.v1` 纳入归档盘点；
只有经验证缺失回执对应的来源选择是可不存在的查询ID，不能据此豁免有效依赖。

以上201不能当作完成计算。执行/恢复及结果接口见下节；页面消费者和目录现已同版验收。

## 历史诊断执行、只读目录与冻结结果（已验收）

页面消费者另有 `GET /historical-diagnostic-inputs`（同一 `/api/v1/research` 前缀），返回
`DiagnosticInputIndex`。固定16个asset/product/周期槽，缺版本仍留槽，价格版本ID、实际首知/
发布UTC、原生柱覆盖区间和数量仅为选择元数据；不代表归档已核验。仅投影已发布EventStore的
标量字段，使用既有partition/known索引，不读完整价格分析、不解压历史、不抓来源、不重建或
排队。每槽最多查看8个近期引用，不能验证时明确unavailable并保留原因；保存登记时再从原档
完整核验所选来源。GET只读，读角色admin/trader/analyst/viewer，失败503，不接受刷新POST。

| 方法和路径（前缀 `/api/v1/research`） | 输出/副作用 |
|---|---|
| `POST /historical-diagnostic-executions` | 202，`DiagnosticExecutionView`；显式排队，返回执行ID、job、阶段和进度 |
| `GET /historical-diagnostics/{registration_id}/executions` | 固定截止与执行快照的尝试分页，`limit` 1–50 |
| `GET /historical-diagnostic-executions/{execution_id}` | 只读任务/发布状态、已存批次与候选数；不重启任务 |
| `GET /historical-diagnostic-executions/{execution_id}/report` | 已发布冻结报告、原来源截止与实际发布UTC |
| `GET /historical-diagnostic-executions/{execution_id}/candidates` | `offset` 0–250000、`limit` 1–128，紧凑连续摘要，不返回逐笔事件 |
| `GET /historical-diagnostic-executions/{execution_id}/candidates/{offset}` | 单个候选完整路径与事件，offset从0起 |

POST仅接受新UUID `request_id`、已有 `registration_id`、可空 `expected_execution_id`；
不接受利润、账户、候选或客户端计算/发布时钟。首次expected为空，后续显式引用上一执行。
同UUID精确重试返回同一执行和job；改变内容为409。活动任务不能再开新尝试，失败/中断
保留已存批次和失败原因，恢复创建新UUID、新编号及新job，不覆盖旧事实，也不升级冻结来源。

执行先归档所选方法源码和Python版本，再在完整writer事务内追加尝试。排队屏障保证事务
提交前不计算；来源重建、计算、压缩写档及逐候选重核均在writer外，批次与最终发布分别短事务。
默认每批至多64候选并沿用内核计算预算；文档16MiB上限会缩小连续批次，不能删候选。
每次执行的未压缩总预算1GiB，超过明确失败。内核重建全部已存批次和报告后，报告与成功终态
必须同事务发布；中断、缺批、篡改或损坏不能发布成功。原始来源时钟与历史候选时钟不重写。

只有独立的显式POST能计算。GET不抓取来源、不补录/修复、不重放、不重新排队；重启后若job
丢失，状态为interrupted，仍需显式新尝试。旧报告只读存档，不因当前代码变化重新计算。
方法源码作为可核验数据保存，绝不执行归档代码。修改实现后须创建新执行，旧文档保持。
执行历史分页的cursor携带原 `as_of` 和 `snapshot_id`；同一UTC内后来新增尝试也不进入旧分页。

写角色admin/trader/analyst，读另含viewer；异租户返回404。结果未发布409，归档/发布链不可核验
503，摘要单页读取超过32MiB返回413并要求缩小limit，不静默截断。输入和边界错误422。
追加四类既有EventStore事件：`research.diagnostic_execution.v1`、`research.diagnostic_batch.v1`、
`research.diagnostic_report.v1`、`research.diagnostic_execution_terminal.v1`，无新表DDL/订单/outbox。
实现文档、候选/报告文档、前序执行和批次清单均纳入引用保护。成功仅代表回顾性诊断完整发布，
不是事前信号、实际PnL、策略获利或整个M4完成。
