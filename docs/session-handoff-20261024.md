# Session收尾交接（2026-10-30更新）

## 治理快照UTC与未知年龄（2026-10-30，当前增量）

上一轮来源请求预算及资金周期已验收，为进展，大目标保持。当前实查core/dom.js
通用时间函数明确使用Asia/Shanghai，BTC/ETF快照栏却附UTC；黄金直接展示原ISO。
本批在core/freshness.js集中formatSnapshotTime，BTC/黄金/ETF三处快照栏使用原时刻
输出YYYY-MM-DD HH:mm UTC，相对年龄不再附UTC。通用formatDateTime默认、图表、
技术/形态内容、UI组件及CSS保持，不把本批写成所有页面时间已全局改为UTC。

同时修正Number(null/空串/bool)将未知年龄变0秒的错误。formatAge/freshnessState
拒绝未知/非法年龄，真实0秒及原TTL边界保持；有明确状态而无年龄的来源标签仍沿用
既有映射。快照只接受有时区ISO、有效Date及安全整数epoch_ms；日期精度、无时区
或非法日期不借浏览器时区猜测，未来时刻不冒称实时。原事实、时区偏移、缓存、网络
请求和交易判断不变。改动4份JS（freshness、btc_derivatives、gold_v5、ashare_etf），
新增test_snapshot_time及test_snapshot_time_browser，修正1份既有BTC静态守卫。

QA目录E:/Personal/Research/Crypto Investing System QA/utc-snapshot-20261030/。
9模块179项相关pytest通过；3份Python改动范围Ruff/格式/逐文件编译/app.main导入及
4份JS node --check通过。浏览器5模块19项通过，覆盖UTC/上海/纽约三种浏览器时区、
三页SPA、自动重读、无时区撤回与恢复、390px窄屏及单点图居中/原历史刻度选项。
共享纯显示助手变化补跑全站：12冷启动、11SPA（0失败/0慢切）、8组压力场景全部通过，
技术/形态分别20次快速切换正常。不是当前应用的单次全量pytest或完整阶段整体验收。

首次相关pytest为178通过/1失败：旧静态守卫要求完整字面量{x:{offset:true}}，前轮
历史选项合并后仍保留offset但多了tick参数。改为匹配同一单点分支，并新增真实Chart
实例断言offset、点半径、中心像素及tick回调，不改图表应用代码，旧失败日志保留。

captured-browser-01从前轮捕获的真实Binance及历史输入经过正式_empty_dashboard到
实际页面，原UTC19:28在上海浏览器仍显示2026-10-29 19:28 UTC，未再换成次日03:28。
fullPage及补充时钟图已实看，pageerror/console为0；这是旧输入回放，没有新抓源、
补OI或造当前报价。Gold/ETF在三时区的fullPage亦已检查。自有8096、精简临时库、禁
worker/预热，未复制主库或操作用户/其他项目实例；最终记录见acceptance/cleanup。

对Binance当前输入完成了只读反例核验，见binance-next-audit.json：错误OI symbol仍
能组成BTC金额，10分钟错期OI仍与当前mark相乘，错误ticker的quoteVolume也会被接受。
输入明确为合成反例，不能写成上游确实返回了坏数据；未写入行情/归档或发请求。
当前USDT名义量被直接标USD及产品/字段时钟配对是下一批优先修复范围，本批没有
为了填数而引入未经核验的换汇或价格。真实24h原生OI覆盖及其他遗留仍继续推进。

## BTC来源请求预算与Binance当前资金周期（2026-10-30，已验收基线）

前轮历史合同已完成增量验收，为进展，大目标保持。本批核查发现force会绕过6小时
品种目录及15/30分钟历史缓存，页面采集与OI采样还会重复在途请求。registry.py新增
内部force_refresh策略：三个目录、七个历史及新fundingInfo遵守各自TTL，普通市场
读数保留force。adapters.py以完整请求身份合并同adapter在途任务；一名读者取消不
影响其他任务，最后读者退出后取消并等待底层HTTP，清理映射。显式sources/probe
跳过raw缓存，仍遵守原HTTP退避。默认两个工作流共用同一collector，不宣称跨进程。

funding_inputs.py接入Binance fundingInfo，只有明确匹配BTCUSDT且整数小时一致、
原取回时间与premiumIndex原生time相干（60秒）及nextFundingTime落在允许周期内
才核验当前周期；没有该symbol不默认8h，不借历史间隔。费率不缩放，8h本期才进入
既有比较，阈值保持。周期元数据无原生时钟，field_sources明确标明original receipt，
保存原取回UTC；价格、持仓、原费率不因周期未知清空。perpetual_inputs.py将Binance
纳入缺项检查，HTTP全成功但周期/含义未知仍为partial。4份应用Python、3份新测试
及工程/设计/读模型文档是本批范围；没有JS/CSS、账户、主库结构或冻结规则变更。

QA目录E:/Personal/Research/Crypto Investing System QA/source-request-policy-20261030/。
最终15模块230项pytest、7文件Ruff/格式/逐文件编译/app.main导入、16项手册守卫通过。
browser-04覆盖当前应用源码：7模块10项浏览器pytest、3页冷启动+3SPA（BTC/机会扫描/
监控总览）、BTC11次压力交互及真实响应回放全部通过。code-before-browser04与
code-identity证明最终期间无漂移，相比历史合同基线只有上述4份应用变化及3份新测试；
技术/形态与共享入口、图表、样式哈希保持。不是当前版本单次全量pytest/全站验收。

19:27–19:28 UTC直接使用生产guard/adapter/cache分别验证proxy/direct。正式轮次共9次
HTTP尝试：代理取得Deribit目录及Binance fundingInfo/premiumIndex三个HTTP200；直连
每接口两次ConnectTimeout，未把代理成功冒充直连成功。BTC明确回传8小时，归一化
为480分钟及current_period。目录及fundingInfo各连续3次普通force复读无新增网络请求，
原取回时钟保持。live-02保存公开原文、各路错误和归一化行。原控制文件哈希未变，
没有绕过生效限制或写用户缓存。该轮没有重测其他历史/持仓端点，不代表全部源恢复。

初次探针另一次Deribit目录HTTP200后，测试把原Decimal对象与cache约定的精确字符串
直接相等比较而失败；修正为既有JSON序列化合同，原响应及probe-harness-01-failure.txt
保留，未改应用缓存行为。browser-01为9通过/1失败，原因是测试在URL更新后立即读取
未完成的SPA DOM；改为expect等待同一“旧详情已消失”断言。browser-02已过基线；
随后整数小时及来源partial边界完善，browser-04重新覆盖最终应用，早期日志全部保留。

browser-04/captured-funding-proof.json/png将刚才捕获的真实Binance响应经正式adapter、
_empty_dashboard与实际页面核验为0.007811% /8h，原时间保持，OI没抓所以仍为缺口。
历史图单独使用前轮原始缓存，不将其当新live历史；回放不发外部请求。2560×1440
fullPage已实看展开合约详情、无指南遮挡、价格与费率正常；不能把这份回放当当前报价。
所有验证禁worker/预热、使用自有8096及临时精简库，不复制主库；最终清理、日志及精确
验收见acceptance.json/cleanup.json。未接管或重启用户实例，真实24h原生OI仍须积累。

后续优先核验normalize_binance_perp当前价/OI的完整身份、字段时钟和USDT名义量语义；
本次只解决资金周期与请求预算，不把历史图已纠正的来源合同误称为所有当前输入均已
核验。实看截图还发现共享时间格式的遗留：原UTC为10-29 19:28，底部快照栏显示
10-30 03:28而仍标UTC，应优先检查core/dom.js的formatDateTime与governanceLedger。
原生字段及本批资金单位已核验不等于全部日期显示正确，未在本批静默改共享基础设施。
其余数据覆盖、研究与交互遗留继续迭代，不缩小大目标。

## BTC日度历史来源、原生时钟与可比统计（2026-10-30，已验收基线）

前轮原生OI采样验收为进展，大目标保持。本批纠正历史输入语义：新增history_inputs.py
保留Binance BTCUSDT永续身份和各字段原UTC，以原始接口取回时间判定日K闭合；旧缓存
跨日不晋级未闭合K。标记价及单平台USDT持仓不能继续标为现货/全市场USD。日均结算
费率Z改为前30个连续完整、相同观测节奏的日均值队列，Decimal总体标准差，无未来日
回填；零方差/缺日/冲突/节奏变化留空。原生结算毫秒抖动只在节奏核验容忍1秒，不改
原时钟；样本/锚点/基期保存，描述性历史不参与冻结方向。

history_read_model、chart_builder、service与无期权fallback保持实际历史来源，不借
当前perps的来源和时间。旧发布页读取副本撤下未核验Z及错误归属，保留其他有效值。
collector逐日局部缺项保留已核验同身份LKG，但新原生批次归档只写本轮输入；新增
native_history_1d按400天及既有配额保留，legacy不晋级。cache批量一次写，避免90次
重复序列化较大的可回放基期；archive原writer gate未改。ChartDataset兼容新增
display_label/observed_at，OpenAPI与衍生品读模型同步。btcHistory.js局部tooltip和
日度横轴、btcChartScope同步切片、btc_derivatives局部图例/空轴/禁插值；未改共享
charts/main/core、技术/形态内容、账户、主库结构或冻结交易算法。

QA目录E:/Personal/Research/Crypto Investing System QA/history-contract-20261030/。
unit.log为16模块155项pytest通过；browser-02为10模块30项浏览器pytest、BTC/机会扫描/
监控总览3冷启动+3SPA、BTC11次压力交互全部通过。browser-01的1失败/29通过是测试
在局部重绘未完成前直接解引用Chart，保留日志；增加就绪判据后原行为断言全通过。
不是单次全量pytest/全站验收，前轮完整基线见下节。本轮静态/文档最终记录见本目录
static.log、docs.log及acceptance.json；自有8096隔离后端禁worker/预热，未复制主库，
所有临时runtime由runner回收；Browser插件不可用，使用仓库Playwright。

最终14份Python的改动范围Ruff/格式/逐文件编译及app.main导入、3份JS的node --check
通过，16项手册守卫通过。浏览器测试日志中有一次机会扫描原生ETH标记价ConnectTimeout，
按既有降级处理；本轮后端无ASGI异常/SQLite锁，不将该超时写成“所有来源恢复”。

real-history-proof.json只读原有三份raw缓存，使用原始接收时钟回放：2026-07-31至
10-28共90个桶，89个闭合标记价、30个OI、90个日度Z；最后mark在原抓取时未闭合
故保留缺口。原文件SHA256前后不变。Binance官方OI历史只保留最近1个月，不能从此
推断90天OI齐全。captured-browser-01以这些原数据经正式_empty_dashboard进入页面，
2560×1440 fullPage与30D交互核验通过、pageerror/console错误为0；没有混入新的当前
合约/方向，此为旧缓存回放而非新live读数，其他区块缺口保持。原始guide展开截图保留。

captured-browser-02有一张30D截图绘图区暂时压缩，不能用数据已加载代替视觉就绪。
captured-browser-03记录guide前后及延后一秒的原生尺寸，画布2176×522、绘图区宽2063，
未复现持续压缩；没有因此修改共享图表。test_btc_native_history_browser的就绪判据
进一步核验画布/绘图区相对容器宽度；browser-layout-delta该用例1项通过，应用代码与
browser-02相同。captured-browser-04按该尺寸判据重验，90天与30天fullPage截图、截图
前后geometry及原UTC/点数通过，已实看无指南遮挡的完整30D图，未依赖任意等待冒称
就绪。原问题截图及各轮日志均保留。code-final/cleanup记录与前轮完整基线的明确增量，
保护页和共享入口哈希未变；当前作用域增量不能改称当前版本已单次全量通过。

实时探针通过现有共享guard分别安排proxy/direct：proxy首个mark_history实际返回
HTTP451，随后平台退避；其他端点及direct均被同一保护阻止，总计只有1次实际请求。
不能写成direct连通或全部上游恢复，未绕过限制重试。真实24h原生OI覆盖仍待积累，
未重启/接管用户运行实例；Binance当前资金周期及目录TTL等仍为后续独立工作。

## BTC默认轻量模式原生持仓量自动采样（2026-10-29，已验收基线）

上一轮来源退避验收为进展，大目标保持。当前增量补上无需打开页面的原生持仓量
采集：native_oi_inputs.py固定复用既有端点与原生解析；native_oi_sampling.py通过
public研究worker的默认轻量配置接入单一去重任务，各平台独立5分钟节奏、最多3并发、
45秒截止。失效平台按共享HTTP限制延后，部分成功保留，全部失败明确报错。控制
状态独立持久保存，损坏不静默重置；其他公共来源失败不阻断采样，取消不新建任务。

采样不重建完整衍生品/策略/期权链，不覆盖完整快照与来源健康；新原始观察写入
native_oi_sample_5m专用归档，保留7天及既有配额。contract_oi_archive兼容读取新样本
与旧perp_snapshot_15m；同合约/单位/字段/时钟及24h±15min规则保持。cache.write_raw
返回与存盘完全一致的原接收时间，缓存重读不改变Hyperliquid观察时钟。archive.py
为同一规范化根目录共用完整writer gate，显式关闭SQLite连接，发布/维护线程取消
时等待收尾；并发测试覆盖两实例重复写入、路径边界及shutdown。无主库结构、冻结
方向或前端代码改动。工程规范与衍生品读模型文档同步。

QA目录E:/Personal/Research/Crypto Investing System QA/native-oi-sampling-20261029/。
27模块372项pytest、8文件Ruff/格式/编译/import及16项手册守卫通过。单写边界变化
触发统一全量门禁。full-gates-01在约35%随会话中断，没有最终pytest结果；2026-10-30
00:39核验原session 8466不存在，相关Python/后端均不在，不以旧running文件冒充活跃。
原日志保留，遗留cis-verification-bm2erlsj的日志归档后回收，interruption.json留证。
1636份维护源码与中断前哈希对照无漂移（见code-before-02.json）。
full-gates-02通过recover_gate.py重新执行并已终止：全量Ruff、编译/import及151份JS
语法通过；pytest为8126通过、3跳过、1失败，耗时2560.49秒。唯一失败为
test_workbench_browser_contract.py仍断言新闻显示btc-usdt-perp，与用户要求只显示BTC
冲突；应用正确显示BTC。已修正该现有测试，用.event-feed-related精确核验
“关联品种：BTC”并禁止交易对文本回归，没有改应用/fixture helper/冻结规则。
保留原失败日志，不冒称该次命令全绿。code-before-02.json/code-identity-02.json
显示1636份维护代码全程无漂移；基线之后仅上述测试断言变化。

final-gates-03以同一应用代码补齐验收：该模块及16项手册守卫共22项通过，改动文件
Ruff/格式/编译通过；12页冷启、11次SPA（0失败/0慢切）、8组压力场景全部通过。
技术指标/形态结构各20次快速切换、机会扫描21次交互及pending离页均通过；BTC、
事件、日历和总览压力亦通过。2560×1440 fullPage已归档并实看目标BTC区域；正式
构建器的独立轴证据另见production-chart-contract.json/png。这是“全量基线+测试
断言增量+完整浏览器/压力”，不能写成修改后的单次全量pytest命令通过。
final-acceptance.json记录精确范围，应用源码保持与全量基线一致；final-gates-03
执行期间漂移为0。两轮runner及自身8096后端均已终止，临时库/侧文件/临时目录为0，
8096可绑定；未操作用户或其他项目实例。下一轮不再等待session 40896/20584。

11:53 UTC自有临时环境中运行真实采样：direct取得Hyperliquid1条，proxy取得Deribit14、
OKX2、Bitget1、Hyperliquid1，共19条；18次HTTP尝试，未请求Binance/Bybit。direct
其余平台网络失败如实保存，未以代理成功掩盖。live-sampling.json和各路state留证；
当时使用旧归档类型，后续仅更名专用类型。captured-replay.json将同一真实观察按原
UTC通过当前专用发布器重放，19条完整往返、无网络请求、完整快照字节不变，缺24h
前值继续null；fixture两天采样测试验证正向配对。这不是新live采样或真实24h覆盖。
raw响应命名在并发OKX中可能重合，完整归一化观察文件保留两产品；不声称所有wire
原文均有独立文件。最初回放脚本漏sys.path导致ModuleNotFoundError，已修复且保留
replay-harness-import-failure.log；不是应用回归。

尚未接管/重启用户实例，默认调度需实际运行更新应用；持续24h同合约覆盖仍未形成，
不伪造昨日数据。Binance当前资金周期与历史Funding Z、静态目录TTL/强制刷新压力、
真实历史积累及其他研究/交互遗留继续在后续目标中推进，不缩小大目标。

2026-10-30增量核验：前轮为进展及已核验等待；本轮复用仍存活的session 40896及其
同一runner/backend/pytest，未重启。针对旧fixture截图的“单轴压平”另用正式
build_consolidated_dashboard_charts输出进入实际BTC页面，直接读Chart.js实例：
y_price为78760–82240、y_oi为0–151.2亿美元、y_funding为±1.68，各dataset正确绑定
轴；pageerror为0，2560×1440、合约详情展开、scrollY=0的fullPage截图已实看。
production-chart-contract.json/png留证，明确为合成输入经正式构建器的渲染证据，
不是新live读数；这排除了当前共享图表单轴的误修方向，无需改应用代码。Browser
插件仍不可用，复用仓库Playwright；探针独立临时环境已自动清理，只读自身8096。
探针初版未等Chart加载及把样本放到as-of之后导致等待失败，原日志保留，已修正
探针的加载/时钟；滚动未复位的首份截图亦保留作区别，不声称这些是应用回归。

全量基线及增量结果须按上述范围报告。全量后端日志中两次Traceback为浏览器断开连接时
Python Proactor的WinError10054回调，没有应用业务栈；必须继续保留日志，不得把
这次检查写成“日志无异常”。最终两轮后端日志未发现SQLite锁/OperationalError，
final-gates-03本身没有新增Traceback；原两次连接回调继续保留，见final-acceptance.json。

只读盘点发现下一项应核验的数据语义：sources/adapters.py的Binance历史把单平台
sumOpenInterestValue写为aggregate_oi_usd、markPriceKlines.close写为spot_price，
Funding Z则把日均费率与全部结算样本的均值/标准差配比。service.py又从当前perps的
provider集合给历史图写来源，而不是从历史样本确定来源；需纠正错误归属。2026-10-30
已读[Binance官方市场数据合同](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data)：
markPriceKlines为该symbol标记价，数组[0]是开盘时刻、[4]是收盘价；
openInterestHist按symbol返回sumOpenInterestValue及期末timestamp；fundingRate含
fundingTime/markPrice，fundingInfo只描述发生周期/上下限调整的合约，不能仅因查无
该合约就猜测当前或过去周期。现有按日期归组也没有证明跨字段同时性；下一轮需
保留各自来源时点、完整日口径/缺口，不继续用同一个日期标签替代核验。正式图表
坐标轴正确不代表这些来源/产品/统计口径已核验。后续应先核验原生合同，再修正展示和可比性，不能
用给错误语义换颜色或插补历史代替；本轮仅调查，验收期间应用代码保持冻结，下一轮
优先处理历史输入语义和可比性，目标继续保持活动。

## BTC来源封禁/限流退避（2026-10-29，自动采样的前置修复）

上一轮为进展：原生持仓量配对/展示及22模块局部门禁已落地，真实历史缺口仍在。
本轮检查当前http.py发现force=True可绕过熔断、429会同轮连续重试；adapter将缓存命中
或部分接口成功当作一次新的上游成功，可能抹掉其他接口的故障背景。因此先修复保护
边界，没有直接开启会再次请求受限平台的后台采样，也未缩小大目标。

新增sources/backoff.py：source-backoff.v1持久保存平台与接口各自截止；解析Retry-After
秒数/HTTP日期、Binance封禁时刻、Bybit实际限流reset，识别已核验业务限流而不以
HTTP200冒充成功。418/429不再同轮重试，普通瞬时失败最多两次后接口指数退避。
force不越过限制；并发名额/重试前复查，截止后单次恢复探测，取消释放；在途或其他
端点成功不清除有效限制。默认控制状态在data/btc_derivatives_source_control，独立
raw缓存，重启恢复；只导入一次旧健康回执截止。主状态损坏明确关闭网络并保留原文件，
有效修复后重读；保存失败保留内存限制和日志。无数据库结构/冻结规则/市场事实变更。

http.py、adapters.py、collector.py分别落实真实尝试/业务成功时钟、业务信封核验与
健康可用态；Deribit RPC错误、Binance错误对象、Hyperliquid错位上下文不再当作有效
信封。ProviderStatus兼容追加retry_after_at/backoff_reason/endpoint_retry_after，
OpenAPI同步。GET只投影现存健康数据，不写回；同合约LKG及原UTC继续展示，不把
后台故障变成多空。7份Python（5应用+2测试）及工程规范/接口说明/本交接属于本批。
没有前端、共享导航、技术/形态内容或主实例变更。

QA目录E:/Personal/Research/Crypto Investing System QA/source-backoff-20261029/。
单测覆盖强制/排队/重启、并发晚到成功、单探测及取消、HTTP200限流/业务错误、坏
控制状态/修复、缓存原时钟、LKG及真实零/精度。最终23模块321项pytest通过，16项
浏览器用例、BTC/机会扫描/监控总览3冷启动+3SPA通过；7份Python Ruff/格式/编译、
app.main导入及16项手册守卫通过。无JS改动，不宣称全量pytest/全站或压力测试。
最终结果见unit.log/browser.log/pages.log/static.log，初期静态长行/排序结果和旧测试
日志保留，未放宽行为判据。Browser插件不可用，使用仓库Playwright，自有隔离后端
worker/预热禁用，不复制主库；2560×1440 fullPage截图已检查。

公开连通性使用当前guarded client，只测Bitget OI与Deribit future_book各direct/proxy
一轮：代理两项HTTP200且业务有效（OI及14合约），direct各两次后失败，总6次网络
尝试；没有请求已知受限Binance/Bybit，也未故意诱发限流。connectivity.json与原响应
留存。该轮发现空httpx异常被包装成空RuntimeError，已修正为来源/端点/异常类型并加
针对空消息异常的测试；旧证据不覆盖，不以此推断所有网络恢复。
cleanup.json确认自有后端/Chromium、精简库与临时runtime已回收，8096无监听；最新
自有后端日志无SQLite锁/ASGI异常，用户实例及其他项目进程未操作。

下一步继续为默认轻量模式添加独立、去重、有界的BTC原生OI采样，复用本保护而不
重建完整策略/期权链；积累真实24h覆盖后才能复核实际持仓变化。历史Funding Z口径及
其他页面/推理链路仍待后续，大目标active，未宣称整体完成。
采样应复用现有完整合约/原生字段合同与HTTP保护，避免只采独立Bitget size却与前台
ticker holdingAmount永久不能配对；不能用采样片段覆盖含期权链/资金费率的完整快照。
还需区分force的页面刷新需求与各原始端点TTL，避免后台反复抓6小时不变的品种目录。

## 原生持仓量历史配对（2026-10-29，链路验收，自动采样待接续）

上一目标轮为进展：费率合同、源输入/旧值恢复及验证已落地。本轮没有把该进展当作
大目标完成，继续处理用户截图中的OI变化缺口。只读核查source/runtime真实归档：
perp_snapshot_15m仅12分区（10-23至10-29），没有昨日同期候选；该类型名不代表
后台每15分钟一定运行。desktop_light已停用旧全站周期预计算，现有public worker
尚不独立调度这份合约采样，因此仅接“前值”字段不会让真实缺口自动消失。

新增schemas/btc_contract_oi.py及services/btc_derivatives/contract_oi_history.py、
contract_oi_archive.py。native-oi-sampled-24h.v1按完整产品身份、原生单位/字段定义与
时钟配对，选择24h±15m内最近原始观察，Decimal计算，明确实际起止与时长。BTC
数量、OKX张数、Deribit反向固定美元面值独立比较，不把价格重估误算成仓位增长。
冲突/缺失/未知时钟/浮点历史/旧值/零基期保持空，真实末值0允许-100%。归档读取
只读且核验身份/哈希，具备分区/解压预算，在线程执行，失败保留其他当前读数。

NormalizedPerpSnapshot/FuturesSnapshot/FuturesRow追加oi_comparison，OpenAPI同步；
collector附到发布副本，不归档成新原始观测。Bitget/OKX保留原生OI字段时钟，Binance
仅认其OI自身time；Hyperliquid按raw缓存原取回时刻，不用重复解析时间冒充新观察。
adapter私有_fetch回执追加原接收时间，相应probe及测试解包同步。GET与研究背景
不做历史读取/采集/写库/入队。原oi_change_pct、聚合变化、价仓方向、精确小时price_oi
及冻结阈值保持。ui/futuresTable.js只显示新合同的“持仓量变化”与实际间隔；缺少
有效配对的组无空列，部分配对保留其他行缺项，旧值不产生新变化，真实0%可显示。
CSS只加BTC作用域，自动读取保持滚动/展开；技术/形态页未修改。

QA目录E:/Personal/Research/Crypto Investing System QA/oi-history-20261029/。当前相关
22模块293项pytest通过，16项浏览器用例通过，BTC/机会扫描/监控总览3冷启+3SPA
通过；Browser插件不可用，使用仓库Playwright，2560×1440 fullPage已实看。20份改动
Python Ruff/格式/编译、1份JS语法及16项手册守卫通过；静态与清理结果见static.log/
cleanup.json，不宣称全站、全量pytest或压力测试。初次两项import顺序错误已修正，
失败日志保留，最终应用代码重新覆盖上述相关测试、浏览器门禁和真实响应回放。
首次4失败/287通过：1项非法输入在DTO构造时已被拒绝，改为直接测试非法原归档；
3项旧mock未实现archive.root，按真实归档接口补齐，失败日志保留，未放宽输入判据。

10:09 UTC direct/proxy每端点一轮14次，仅4个有效业务响应；Bitget、OKX USD合约及
Hyperliquid得到3条可验证原生OI点。Deribit/Bybit及部分路径仍受网络限制，未重复
Binance418路径。connectivity.json、normalized-real.json与real-input-report.json留证。
真实捕获响应加现存只读归档的回放没有24h前值，比较继续null；这是缺口验证，不把
fixture的25.68%/24h7m当成当前行情，也不把旧快照回放称为持续live。
real-inputs-full.png/real-inputs-contracts.png已实看，回放HTTP200、pageerror0，原生
数量保持、历史候选0/比较0。最新自有后端日志无SQLite锁或ASGI异常；自有后端、
浏览器及精简库/runtime已回收，用户实例及其他项目进程未操作。

下一步必须接续：先落实平台/端点的封禁与限流退避，再为默认轻量模式添加独立、
有界、去重的BTC原生OI周期采样，避免恢复全站预计算或为采样重建整份策略/期权链。
完整历史覆盖和跨合约方向验证未完成；本批不是数据补缺闭环，大目标保持active。

## 永续资金费率时间口径（2026-10-29，增量已验收）

承接上一批合约LKG，新增funding_contract.py、sources/funding_inputs.py和
cached_funding_projection.py。两份schema、领域模型及futures_read_model兼容透传
funding_period_minutes/rate_kind/settlement_at/contract_version，OpenAPI同步DTO。
Hyperliquid保留1h本期，Deribit funding_8h保留8h累计；OKX按method/资金时刻，
Bitget按同合约且相干来源时钟的周期，Bybit用原生ticker周期与外层实际来源时钟。
Bybit retCode/响应形状与BTCUSDT身份核验，周期异常/缺失保留具体字段缺口；不能
凭HTTP200或原始rate存在就宣称完整。Binance没有安全核验周期前继续未知。

当前funding均值/中位数/离散度及截面Funding只纳入已核验8h本期永续，不纳入1h、
累计、下期、旧值和未知口径；±0.0003拥挤阈值不变，没有样本保持缺失而非中性。
没有外推小时费率，也没有改资金费事实。LKG原子恢复rate及其元数据。旧发布缓存
只在副本撤下混合统计及其拥挤判断，原始费率、独立市场轴/图表和UTC保持；只读
研究背景不会因此抓源/写库/入队，原JSON不改。原有Funding Z历史序列未在本批重做。
前台futuresTable.js把单位紧邻数字，交割仍不显示资金费率；CSS局限BTC作用域，
保留自动读取后的展开/滚动和同生成时刻内容变更检测，没有改变技术/形态内容。

当前代码相关21模块pytest 270通过，15项浏览器用例通过；BTC/机会扫描/监控总览
3冷启动+3SPA全部通过，0控制台/pageerror；非全站/全量pytest或压力测试。浏览器
插件不可用，使用仓库Playwright，2560×1440，展开明细后fullPage已实看。23份Python
Ruff/格式/编译、1份JS语法及16项手册守卫通过；结果见该批static.log/cleanup.json，
不借此前基线声称当前全量验收。
QA：E:/Personal/Research/Crypto Investing System QA/funding-periods-20261029/。
首次单位用例7失败/260通过，暴露旧fixture未声明周期及旧表头断言，修正显式输入
合同与显示选择器后通过；失败日志保留，未放宽真实可比门槛或业务阈值。
末次格式检查发现一份浏览器测试需换行，局部格式化后静态门禁通过，失败日志仍保留；
应用代码未变，不将测试文件纯格式变化泛化为重新运行整站的理由。

真实源direct/proxy各一轮共28次，14个有效业务响应；直连仍有超时/连接失败，Bybit
proxy403，未宣称所有来源可用，也未重复请求已知Binance418路径。normalized-real.json
保留09:22–09:23 UTC的5条永续：Bitget及OKX两产品3条可比8h本期，Deribit累计及
Hyperliquid1h不混入；原值不变。real-dashboard.json/real-funding-full.png/
real-native-funding.png回放真实公开响应至服务/DTO/REST渲染；HTTP200、pageerror0，
纳入3/5。这是捕获响应回放，不是持续live；fixture门禁单独留档。最新自有实例日志
无SQLite锁或ASGI异常，用户实例/其他项目进程和生产缓存/主库未操作。

后续仍需：固定窗口同合约OI历史配对、Binance封禁/限流退避及安全补周期、历史
Binance日度Funding均值/Z的原生期限审查、其他页面与推理链路。大目标继续active。

## 合约旧值恢复与产品明细（2026-10-29，增量已验收）

上一轮为已验证进展，本轮继续实现真实失败降级与可用字段展示，没有缩小大目标。
新增sources/perpetual_retention.py按完整合约身份恢复价格/指数与OI原子组，单独恢复
资金费率/成交额；有界使用原观测/接收时钟，保留源时钟未知状态，不因重发缓存延寿。
不跨合约/产品、不复活过期或成功列表已省略的旧合约；冲突旧副本、未核验OI、旧
Bitget/OKX last交易价不晋升为可信旧值。全部失败时仍是stale及原data_timestamp，
部分新读数保留，retained_fields逐字段标记旧值；source_status仍是实际失败/partial，
cache_state附retained/partial_retained。归档只保存observed_perps，不把保留投影再写
为新行情；没有新增数据库或网络请求。collector原始失败回执/上游错误没有被吞掉。

新futures_read_model.py由正常/期权链缺失分支共用，保留既有基差公式与全链路现货
参照行为，恢复_empty_dashboard本可计算的期货基差/汇总；当前现货参照排除保留价格。
futures_metrics排除保留OI和funding，变化保持缺口；图表同样不绘当前旧值，API继续
可读旧值与原时间。已发布读副本到期旧值，不改存储JSON、不采集、不入队，专测策略
上下文read_published_dashboard不会因过期而写锁/排队。无已发布页、退回normalized
cache的读取同样到期旧值，只复制perps投影而不改collector原观测；派生旧基差继承
原价格时钟。

前端新增ui/futuresTable.js；BTC页共用折叠入口下按永续/交割分表，交割不展示资金
费率、没有实际历史配对的组不展示全空OI变化列。关键读数仍原位占位，真实0保留。
含旧值只在每行提示一次、字段次级色/UTC tooltip，source不可用行明确暂不可用。
当前OI和基差图排除保留字段，同时间冲突/可用态不一致不任意择一且仍计入覆盖分母。
自动读取保留两个表各自滚动及summary焦点。浏览器实测暴露仅比较generated_at会
忽略同发布时间的旧值到期/恢复，已改为同时比较返回内容；未改变生成时钟或原事实。
三个JS改动均局限BTC页及其ui模块，editorial.css只加BTC作用域；技术/形态内容未改。

当前代码增量验证：15份Python Ruff/格式/编译0错，3份JS语法通过；20个相关模块
pytest 243通过（含market_context只读/构建/API、跨页一致性及策略上下文静态合同）；
14项浏览器场景通过，含5轮自动读取后滚动/焦点保持、同生成时间恢复与真实0变化。
BTC/机会扫描/监控总览三页冷启和SPA共6项通过，非全站/全量pytest。主视口2560×1440，
沿用既有两种平板场景。Browser插件不可用，使用仓库Playwright；截图fullPage已实看。
QA目录E:/Personal/Research/Crypto Investing System QA/perpetual-resilience-20261029/。
real-replay-dashboard.json/real-replay-full.png/real-replay-contracts.png回放上一轮已验证
真实响应，显式模拟Bitget失败、期权链为空，证明旧值可读而不计当前OI图、三合约基差
仍显示；这是已知时间回放，不宣称当前live，也不把fixture当真实连通性证明。

失败证据保留：新浏览器用例首次发现同生成时间恢复未更新（9通过1失败），修复后
14通过；一次隔离实例readiness遇BadStatusLine、未进入页面验证，owned_backend
finally回收后使用另一个自有空闲端口8096重新完整通过。未重试或重启用户实例。
最终自有后端、Chromium和精简库/runtime均回收，新实例日志无SQLite锁或ASGI异常。
最新backend.log只属于最终回放实例，不借历史日志声称本轮运行结果。

仍需继续：同合约固定窗口OI历史配对；各平台单期资金费率时间口径，不能把未对齐
周期的均值当作同一统计量；失败端点/平台的限流退避（尤其Binance418）及有选择的
字段恢复。此次没有重复请求已知被封路径。验证工具readiness的瞬时协议异常可在
独立基础设施批次补有界重试；本轮没有为过门禁修改共享验证器或放宽判据。
更广的其他页面/推理链路仍需持续审查，大目标保持active，未宣称整体完成。

## 合约明细取数合同修复（2026-10-29，增量已验收）

承接下节只读根因核查，现已修复Bitget/OKX当前字段链路，不能再把下节“尚未修复”
当作本轮状态。新增sources/perpetual_inputs.py集中匹配完整合约身份，使用真实mark和
index；Bitget优先同ticker的BTC持仓数量，独立data.openInterestList回退正确解包，
与mark相差大于60秒不乘算USD。实际03:02缓存回放恢复OI为2906924725.61027982401144。
OKX从只取USDT OI扩大至既有两类BTC永续分别取OI/mark/index/funding，取消不再使用
的全市场swap_tickers读取；不把币数量volCcy24h当USD成交额。mark/index不成对时不以
期权中位价补这两家的永续基差。资金费率独立时钟不因与mark相差83秒而被误删。

公开响应还验证业务code及data形状；core字段缺项进入ProviderStatus.missing_fields，
端点全部HTTP成功也可为partial；全空永续壳不发布为live。NormalizedPerpSnapshot、
FuturesSnapshot及API FuturesRow保留逐字段来源/UTC时钟，正常及空期权链路径均透传。
无数据库迁移、无冻结规则更改、无前端/技术指标/形态内容改动，历史缓存未重写。
应用改动共9份Python（两个schema、models、service/live_service、adapter/collector/
registry及新增perpetual_inputs），新增test_btc_perpetual_inputs.py；规范和接口说明已同步。

增量QA目录：E:/Personal/Research/Crypto Investing System QA/perpetual-inputs-20261029/。
10份Python Ruff/format/编译通过，相关10模块pytest 127通过；9项既有浏览器场景通过，
BTC/机会扫描/监控总览各冷启及SPA共6项通过，非全站或全量pytest。自己的8097实例、
临时runtime/精简库已回收，用户实例未操作。Browser插件不可用，使用仓库Playwright。
最初两个新增测试期望写错（手写乘积、假设固定行序）均修正；初次真实回放截图断言
误按2位小数匹配原有整数显示，改按实际“最多两位”的整数格式独立核对。失败日志保留，
最终真实响应→adapter→service→JSON→合约表通过，2560×1440展开fullPage已实看。

07:19 direct+proxy首轮22次仅3成功，其余连接错误/超时；原记录保留。07:27池化代理
有界重试9个当前端点全部HTTP200/业务成功，Bitget一条及OKX两条永续四项核心读数
完整，真实源时钟均保留（current-normalized.json）。直连未恢复；不可从这次成功
推断长期网络稳定，也不可把池化与前次差异直接断言为超时原因。真实缓存期权链与
新永续响应的页面回放属于混合来源时钟案例，不冒充同步实时全市场；fixture验收另存。
生产缓存/主库只读，未触发用户采集或重启服务。新进程日志无SQLite锁/ASGI异常。

未解决：OI变化整列的同合约固定窗口历史配对，逐合约/字段LKG与失败来源退避，交割/
永续的字段适用性前台区分（目前仍统一横杠）。Binance已知418/-1003路径未重复请求，
Bybit及受限平台仍需独立恢复。不同平台单期funding的时间口径应继续核对，不能凭当前
字段补全就宣称跨所均值有同一期限。大目标继续，不将本批局部验收冒称整体完成。
另需核对期权链缺失时的_empty_dashboard：本轮已透传逐字段来源/时间，但既有分支
不从index_price派生基差，不能把这个可推导字段的空值再次归因于交易所未供数。

## 合约明细缺口根因审查（2026-10-29，只读核查，尚未修复）

用户追问17条合约明细的大量横杠。只读检查源代码及source/runtime/cache/
btc_derivatives_live/normalized_snapshot.json（03:02:42 UTC），17行含11条交割、6条永续。
交割11条funding为空属不适用；6条永续中funding缺3、OI缺3，全体mark仅Binance缺1。
当前DTO NormalizedPerpSnapshot没有open_interest_usd_prev，service构造FuturesSnapshot
也未传前值，随后却计算oi_change_pct，故该明细整列不会靠等待采集自然补齐；独立
price_oi_windows只接Binance/Bybit，本快照为0，不能宣称整个系统没有历史模块。

确认的实现问题：
1. Bitget adapter把open_interest响应的data当list；真实API是data对象、其中
   openInterestList数组。当前适配器回放后OI确为None，而缓存原生OI为36303.9512 BTC。
   ticker还已有markPrice/indexPrice/holdingAmount，代码却使用lastPr且丢indexPrice。
   不能把不同时间的旧OI与新价格任意相乘补当前USD量。
2. OKX registry没有永续资金费率或真实标记价接口，使用ticker.last当mark_price；
   OI仅查询uly=BTC-USDT，但ticker遍历BTC-USD-SWAP，必有产品范围不一致的空格。
3. Binance关键接口失败仍用空字典生成BTCUSDT记录，混入有效合约行；旧快照/失败来源
   未逐合约完整保留。原快照健康记录为451；Bybit为403。
4. 页面把不适用/未采集/解析失败/缺前值/网络失败都渲染为—。健康状态仅按endpoint
   成功数量；Bitget 3/3、OKX 5/5可标正常而关键字段缺失。已有测试的局部UI通过不代表
   真实交易所字段完整性通过。

核查证据 E:/Personal/Research/Crypto Investing System QA/futures-coverage-audit-20261029/：
replay.py在独立临时runtime运行当前adapter，replay-result.json确认上述Bitget/DTO问题。
06:44 UTC direct+proxy公开端点复测：Bitget OI proxy HTTP200/code00000且size有效，
direct连接重置；OKX funding、mark、BTC-USD OI proxy均HTTP200/code0，direct超时；
Binance proxy HTTP418/-1003，响应有IP封禁截止时间，direct超时；Bybit direct超时/
proxy TLS EOF。保留原响应与probe-result.json，未换域名、未重复冲击封禁路径。
仅读取用户缓存，未启动/重启用户服务、未触发采集器归档、未写生产库或改应用代码。
临时回放runtime已清理，不宣称已修复或跑过新的pytest。

后续整改应先恢复取数合同（Bitget正确响应层级、OKX产品范围与独立mark/funding），
明确OI变化的窗口/比较量/原生合约身份后接历史配对，分开永续/交割字段适用性，按
关键字段验收可用态及合约完整LKG，按限流回执退避；不能用删横杠或泛化置信度代替。

## BTC期货/永续快照显示两位小数（2026-10-29，局部验收）

按用户截图要求，app/static/ui/futuresEvidence.js的pct显示上限从3位改为2位，
37.244%→37.24%、11.106%→11.11%，不补尾零；USD紧凑金额本已最多2位。
同组件基差文字/刻度使用相同显示规则，原始比例、图形坐标与金额未舍入改写。
不影响其他页面或独立资金费率的细精度。tests/test_btc_futures_visual_model.py在
既有用例中加入三家平台不均匀份额及输入不变断言；设计规范与本交接同步。
验收 E:/Personal/Research/Crypto Investing System QA/futures-percent-precision-20261029/gates-01/：
10项模型/可视化相关pytest通过，JS语法及改动测试Ruff/format/编译通过；隔离实例
2560×1440实际渲染51.65%、37.24%、11.11%，展开合约表后fullPage截图已检查，
pageerror0，最新后端日志无异常。自有进程与临时库已回收；用户/其他项目未操作。
局部格式调整不冒称全站、全量pytest或压力测试。

## 新闻关联标的简称（2026-10-29，局部验收）

按用户要求，market_events.js的新闻“关联品种”从交易对/internal ID改为BTC、ETH
等标的简称。先用已有前端品种目录取code，标准交易对回退提取基础标的，按原顺序
去重；不向前台透出无法解析的内部ID。不改变原instrument_ids、API、筛选或链接。
供给日历已有产品口径保持，本轮只改新闻关联标签。设计规范同步规则。
文件：app/static/pages/market_events.js、tests/test_workbench_acceptance_matrix.py、
docs/design-guidelines.md及本交接文件。现有桌面/手机用例加入BTC/ETH多交易对fixture，
确认显示“关联品种：BTC · ETH”，无重复交易对后缀。

验收 E:/Personal/Research/Crypto Investing System QA/event-asset-labels-20261029/gates-01/：
32项事件/供给/翻译/悬停相关pytest+2项标签浏览器用例，共34项通过，改动测试Ruff/
format/编译、JS语法通过。市场事件页冷启动+SPA通过；该脚本为空信息流fixture，
仅作为页面加载证据。另在visual-01中以两条新闻和多交易对fixture核对实际标签，
2560×1440及390×844 fullPage截图已检查，两者显示BTC · ETH，pageerror0且无横向溢出。
最新后端日志无异常，自有隔离后端与临时数据库已回收；用户及其他项目进程未操作。
不声称全站或全量pytest。

## 首页资产卡留白（2026-10-29，局部样式验收）

针对用户截图的资产卡拥挤问题，仅修改app/static/editorial.css中的macro-home-page
资产区作用域。卡片改为名称/价格/涨跌/时间四行Grid，24px卡内距与卡间距，名称到
价格24px，价格到涨跌、涨跌到时间各16px；价格28px/550，单位保持既有等宽数字槽。
涨跌标签取消8ch宏观百分比预留，按内容显示；空时间不占位，尾注与卡片保持16px。
删除被新规则取代的后置strong样式；宏观卡、市场卡、其他页面和JS/请求/数据均未改。
设计规范同步留白规则，本交接文件记录作用域及验证。

验收 E:/Personal/Research/Crypto Investing System QA/home-assets-spacing-20261029/gates-01/：
39项首页/间距/共享样式/语义动效相关pytest+2数字稳定，共41项通过，现有首页JS语法通过。
纯CSS改动不声称新Python/Ruff或全站/压力门禁。自有隔离实例使用同一份四资产fixture，
分别加载改前CSS和当前CSS，在2560×1440、1280×800、390×844对比fullPage截图和几何。
桌面卡高约186→210px、BTC涨跌标签约96→69px；三种宽度的时间间隔10→16px，
全部无横向溢出、pageerror0。百分比加宽不移动价格或时间，SPOT/1d研究链接参数保留。
本地基线时钟原已分行，未把用户截图的同排状态冒称同版必现；本次Grid明确约束独立行。
新进程日志出现1条Windows Proactor关闭回调WinError10054，原日志保留，无SQLite/ASGI
应用错误。隔离后端已回收，临时库与侧文件随runtime删除；未操作用户或其他项目进程。

## 首页去掉通用释义（2026-10-29，局部验收）

用户再次明确常规投资知识不需要在数据页复述。原observation直接把后端tooltip/
insight填进“来源与解释”，结果大量展开内容只是英文名或常识定义。现删除全部单指标
解释折叠及首页自行追加的黄金/DXY重复解释，只保留读数、单位、真实时间、来源和已有
产品口径。宏观分组的完整指标展开仍在；已发布方向色、缺项、LKG、原数值与请求不变。
检查其他主要阅读页后，本轮不触及其计算或保护页面；设计规范新增统一文本门槛，知识
释义由百科/主动指南承担，具体条件、产品/统计口径和真实缺口继续呈现。

文件：app/static/pages/monitoringHome.js；tests/test_macro_home_browser.py更新现有
市场读数/颜色用例，输入英文别名及常识tooltip，确认不渲染仍保留FRED/价格/UTC和产品；
docs/design-guidelines.md与本交接文件。未修改API、采集器、评分、历史或数据库。
验收 E:/Personal/Research/Crypto Investing System QA/home-reading-copy-20261029/gates-01/：
15项首页浏览器pytest+2数字稳定+1自动更新，共18项相关通过；JS语法及改动测试的
Ruff/format/编译通过。首页冷启动+SPA通过，压力20操作0失败，最新后端日志无异常。
2560×1440 fullPage截图workbench/macro-home-professional-readings.png已展开宏观
分组，并检查实际fixture读数及市场卡无解释箭头/段落，保留来源和红绿方向语义。
自有隔离后端和临时库已回收；其他页面JS身份保持。局部验证不冒称全站或全量pytest。

## 首页删除近期事件横栏（2026-10-29，局部验收）

按用户最新要求删除整张近期事件横栏及其空态，首页保留宏观环境、市场表现、资产研究。
monitoringHome.js同时移除独立日历请求、投影、事件状态与相关处理，宏观日历原导航及
后台采集保持。editorial.css清理专属死样式，knowledge.js/knowledgeExtended.js只更新
首页指南文案；test_macro_home_browser.py更新为两路读取与缺口恢复，保留宏观/资产/
价格口径/取消/跨页测试，删除不再存在的首页排期投影测试，断言首次及自动重读不发日历请求。
工程/设计规范同步三段阅读职责；技术/结构/日历内容源码未改。

验收：E:/Personal/Research/Crypto Investing System QA/home-remove-events-20261029/gates-01/。
89项相关pytest+1自动读取+3指南场景，共93项通过；3份JS语法、改动测试Ruff/format/
编译通过。首页与宏观日历2冷启动+2 SPA通过，首页20操作压力0失败。2560×1440
fullPage截图在workbench/macro-home-2560x1440.png及展开的指南截图，已检查实际fixture
读数与整页三段内容，不把空库verify截图当作实际来源完整性。新进程日志无异常。
自有隔离后端已回收，临时库及侧文件随runtime删除，用户实例与其他项目进程未操作。
本批为局部展示/请求精简，不声称全站或全量pytest。

## 总览DXY与黄金价格补缺（2026-10-29，局部已验收）

本轮只处理最新用户截图的两项价格缺口。总览旧链路只读macro指标，黄金配置却使用
已有XAUT日线，未接通；旧dollar_index配置还把FRED广义美元指数DTWEXBGS当DXY展示。
现macro-overview兼容追加独立market_observations，首页优先读取这两项，不借用旧
宏观方向。黄金精确复用xaut-usdt-perp/1d/close，按实际source标明永续/现货及日K起点；
新浪DINIW后台默认每5分钟采集、失败1分钟重试，稳定任务去重，源北京时间转UTC。
原文+合同内容寻址追加到既有observation表，失败保留LKG，不增加新表或人工维护按钮。
源与本机实测约2秒时钟差，允许30秒以内偏差且保留原时钟，显著未来/倒退值仍拒绝。
原宏观layers、评分和snapshot_at不因独立报价改写。黄金页本身、技术页、结构页源码保持。

修改文件：app/services/macro/market_quotes.py（新增）、app/schemas/market.py、
app/repositories/market_repository.py、app/api/v1/endpoints/monitoring.py、
app/workers/research_public.py、app/static/pages/monitoringHome.js；
tests/test_macro_market_quotes.py（新增）、tests/test_macro_home_metadata.py、
tests/test_macro_home_browser.py，以及工程/设计/API文档与本交接文件。

验收在 E:/Personal/Research/Crypto Investing System QA/macro-market-quotes-20261029/：
gates-04同版173项相关pytest通过，改动范围Ruff/format/Python编译/JS语法通过；
monitoring与gold各冷启动及SPA共4场景通过，monitoring压力20操作0失败。
未声称全站/全量pytest。技术/结构/黄金JS身份与本轮起始基线相同。
network-result.json记录新浪DINIW与Gate XAUT的direct/proxy均200；未新增黄金抓取。
live-05从用户库只读裁剪1条instrument+1条XAUT日线（无完整库复制），并实际执行
DXY采集任务，经真实HTTP和浏览器显示：DXY 102.2415（05:54:24 UTC），黄金4045.08；
与黄金workbench的technical_summary.price精确相等。桌面2560×1440和平板1280×800
fullPage截图已留，目标来源详情已展开；pageerror/HTTP错误0，平板无横向溢出。
精简输入未带其他宏观指标，因此live截图的其他缺口不代表用户实例的全量来源情况。
最新seed.log有DINIW HTTP200与published成功日志；最新backend.log无异常。
live-04黄金可选CFTC历史读取曾403，原日志保留，未作本轮价格失败或已修复宣称。
早期live-01复用脚本表名错误、live-03严格未来时钟校验失败均保留；已修正并用同版
live-05复核。gates及live的自有后端已回收、临时库/WAL/SHM随runtime删除，无用户实例
或其他项目进程被操作。当前运行中的用户服务未重启；新后台采集在加载新版代码后生效。
原结构/跨页研究主线仍未完成，不因本项局部修复宣称整体交付。

## 宏观组卡展开约束与CPI同比补缺（2026-10-29）

最新用户要求覆盖下节的自然高度方案：五组卡片统一520px，标题在滚动区外，详情与
嵌套来源说明均在卡内滚动。移除可见偏多/偏空标签、宏观影响句和分层总评，颜色保留，
可访问名称保留方向语义。自动重读保持展开、滚动和焦点，不重播入场动画。

CPI同比缺口来自calendar_release读取无actual的排期；默认desktop_light又不启动旧
indicator_monitor，故不能仅增加一个旧同步函数。现由默认public research worker接入
独立去重CPI任务，6小时成功周期/5分钟失败重试，FRED NSA两条序列优先、BLS NSA备用。
取源在writer外；输入精确到去年同月，Decimal及输入哈希存入append-only新观测合同，
复用同输入事实。观测/健康/总览快照在writer完整事务内发布，全部失败保留原快照，
部分成功仍发布有效项。GET不抓源，不补造公布时刻、日历实际值或共识，不动旧事实与规则。
BLS使用含当前年的三年窗口，排除M13年均值。来源/修订变动追加，月份标签不冒充公布时间。

同版后端99项（gates-06）、前端67项（gates-04）、数字2/自动1/本地操作15项（gates-03）
通过，共184项相关pytest；前端生产源码身份相同，后端新增默认采集路径由最终live-02
和99项覆盖，不冒称全项目pytest。改动范围Ruff/格式/编译及JS语法通过；3冷启/3 SPA/
20压力动作通过，3种视口的实源页面中五卡全展开仍520px，页面错误0。live-02经实际
默认CPI collector完成公共源→append观测→缓存发布→HTTP→页面，9月同比3.74%和2.56%。
该精简实例只采集两条CPI，其他来源缺口为预期，不冒充用户当前完整市场状态。
直连FRED两条200；代理FRED核心200、总项一次ConnectError；BLS直连403、代理200两条33点。
真实缓存输入与fixture分开记录。验证worker/预热均关闭，仅显式执行一次CPI任务；
自有8096实例及临时库/侧文件回收，未操作用户实例与其他项目进程。QA：
E:/Personal/Research/Crypto Investing System QA/macro-cards-cpi-20261029。
最终以gates-06、gates-04、gates-03适用增量、live-02及reconciliation.json为准。
初轮夹具缺外键、动画/滚动未稳定的断言和日志文件重名均留证，后续修正后通过。
gates-04另有一条Windows Proactor连接关闭回调WinError 10054原样留证，不声称日志完全无异常。
补充回收状态：gate/live的自有进程与TemporaryDirectory验证库已回收；五个独立pytest
诊断目录diagnostic-tmp及-02/-03/-04/-05的删除两次被自动审批以blocked by policy阻止，
未提供更具体原因。它们仍在上述QA目录，不在runtime_dev；不声称所有诊断文件均已删除。
整体目标继续active，结构主线待办不因本轮宏观修复而完成。

## 监控总览间距与语义颜色（2026-10-29）

最新用户要求修正首页容器/内容间距，并恢复旧版颜色的信息含义。本轮仅调整
monitoringHome.js、editorial.css的首页作用域、两项语义回归及设计手册。旧摘要类使
首卡padding变成0，画布与页面重复外距、五列拉成同高；现为主卡24/分组20内距、
单一外距与自然高度，数值/单位分列并保持等宽，解释留在所属详情。
颜色只读取已发布宏观bias/direction，未评分与缺值不继承方向；分层不同为分化，
不投票/重算分。市场绝对读数不借宏观方向染成涨跌，资产日线保留正负号与实际方向，
微小非零变化保留源精度，不显示为0。事件按原影响级别强调，小字使用足够深的前景色。

gates-delivery同版73项相关pytest、范围Ruff/格式/编译/JS语法、3页冷启动/3 SPA、
总览20次压力动作通过；技术/形态固定fixture fullPage像素一致。delivery在
2560×1440、2560×1600、1280×800完成默认/展开/hover核验，另用分化/旧数据fixture
检查47处读数和状态对比度。实际宏观来自既有捕获快照，资产与排期为fixture，不冒充
实时源验收。自有8096实例及精简库回收，未动用户/其他项目实例。请求/任务生命周期、
日历时间投影、后台算法与数据库不变。QA：
E:/Personal/Research/Crypto Investing System QA/macro-home-semantic-design-20261029。
前几轮截图与门禁是中间基线，最后以gates-delivery、delivery及reconciliation.json为准。
整体目标保持active；下一步结构三路径及默认消费者仍按下节推进，不将本次UI修正称为全站完成。

## 统一结构发布与自动冷读链路（2026-10-29，已验收，默认消费者未切）

上一目标轮为实质进展：全部百科概念、指南和旧入口已审校，129项相关测试与实际
页面验证通过。本轮返回结构主线，确认先前两个活跃验证句柄均已正常exit0并回收，
没有因观察间隔重启任务。当前统一结构发布的15份Python与记录的源码身份完全一致。

完整结构进入原SwingPublication同一事务链：来源-only→完整协议升级不改旧JSON，
已采用完整协议不能被旧调用者降级。来源检查点、固定LH/HL生命周期、包络及关系
统一内容寻址归档，64条分块，64MiB共享恢复预算，1MiB紧凑合同不静默截断；审计
保护全部可达文档。计算/归档不持writer，提交时再次核对来源/读取头，失败保留LKG。

正式`GET /api/v1/research/structure/{asset}?product=SPOT|SWAP&timeframe=4h|1d`已注册，
可用price_snapshot_id绑定图表，变动409且不排队。冷读用稳定去重任务，先完成缓存
来源可读结构，再等待原行情任务；60秒退避涵盖失败和成功检查仍旧K线，避免反复重建。
禁用外部读取时只处理既有价格，旧行情继续stale。尚无默认前端请求或轮询控制器。

当前gates-current：672项相关pytest、全维护Ruff、15份格式/编译与OpenAPI导入通过；
非全项目pytest。vertical-01：八份真实捕获输入，在来源发布fixture中完成升级/续传/
不变/过时各8次；24发布、24头、40尝试，2018对象全保护、0审计问题、0outbox。
内置3.11紧凑只读与完整恢复8/8 SHA相同，12份生产Python编译通过，没有装pytest。

browser-02：八个真实HTTP冷构建任务完成，去重/pin fence/LKG/不重复任务通过；
3页冷启动/3 SPA通过，技术/形态固定fixture fullPage像素一致，各20次压力动作通过。
研究另有2560×1440/1600 fullPage。HTTP源输入为真实捕获OHLCV的隔离发布，页面
行情为fixture，均不能宣称本批默认新结构已上线。初轮助手用错health路径404留档。
八任务轮询窗口约87s，结构GET峰值1195.5ms，尚须拆分冷计算与归档I/O性能，不作为SLA。
profile-01单BTC 4H/4999根冷发布8.65s；文档put累计3.60s，其中343次容量目录扫描2.65s。
计时相互包含不可相加，已找到具体优化点，尚未改共享归档校验；未来批量优化须保持跨
进程writer、精确配额/磁盘余量、损坏检测与根最后发布，不用跳过核验换取速度。
生产20秒公开OKX探针：代理200/3有效2闭合，直连超时；8秒双路超时原证据保留。

自有8078实例与临时库/侧文件均回收，新日志无锁/ASGI/未取回任务错误；源码与原八份
输入无漂移，未动用户实例、其他项目或网络配置。QA：
E:/Personal/Research/Crypto Investing System QA/structure-publication-20261029。
以gates-current、vertical-01、browser-02、live-20s分别证明对应范围。

下一步不能继续堆孤立发布器：从这份已发布集合选择所声明层级的LH/HL，联同日线/
4H原排列构建三条研究路径；保留VEGAS过滤、独立复测、前方障碍和退出缺口。还须
完成形成中/反转、更完整主次与跨周期关系、同版重建及研究右栏/图表/扫描消费。
默认迁移后执行适用全量门禁。整个目标仍active，不宣称成熟多层终端已完成。

## 固定包络集合、生命周期与同周期关系（2026-10-29，未切默认）

上一目标轮为实质进展：固定LH/HL生命周期已有535项相关回归、八市场核验及跨版
恢复。当前新增research_envelope schema/service、geometry/relations与两份测试，
六份Python；协议confirmed-envelope-six-v1识别11类固定直线包络。当前应用版
gates-current有621项相关pytest、全维护Ruff、六份格式/编译及app.main导入通过。
其后只新增一个合成OHLCV反向嵌套测试，increment-nested该文件30项及范围静态
通过，共622个不同相关用例；不是单次622全量。生产代码与vertical-current同版。

六个确认锚点上下各三、跨度至少12，精确有理数OLS，容差max(最大锚点ATR/2,
末锚点价×0.001)，全部收盘/90%影线包含；参数未校准。形成后边界/家族/容差固定，
新触点只追加，同档同直线延续原对象，不同拟合保留各自生命周期。严格收盘破坏、
后续K独立复测、收回和几何结束分开，斜边按当前K坐标核验，不拿旧突破价代替。

首版真实BTC 4H中，4月扩张几何被无限外推至10月仍valid。vertical-01保留旧结果，
repro-unbounded-02有实际行为失败；首个repro仅为测试缺import，不能混为反例。
已新增连续一个种子跨度无边界接触则projection_unverified；不伪报市场破位或源
数据不足，退出当前依据。真实晚到接触不复活超期对象；形成前也验证接触间隔。

关系分别证明时间/几何包含与精确价格带交叠；达到3/2跨度及5/4带宽才nested，
不按三档名字排父子，反向内部允许共存。窗口只筛选不重拟合，恢复重放源证据，
续传核对完整历史与谱系。是当前几何关系，尚未建立跨周期关系、反转族或4/5锚点
形成中候选，也不是方向票/激活交易，不产生目标、RR、权限或账户流程。

vertical-current双进程明确exit0：八真实捕获输入27,067根、40前缀、32窗口，715
历史模型/4,276事件/7,062拒绝，11类历史均有，当前8个valid与7条交叠/等价关系。
修正前依赖旧扩张外推的nested已退出；不能用旧12关系来宣传当前关系覆盖。合成
K线另证上升外层内有下降修正，内部突破而外层保持；不是实盘已出现该关系的证明。
同截图截止BTC日线有两条当前下降通道；BTC 4H无满足当前严格包络规则的命名
几何，不等于没有下降摆动/机会，原LH/HL独立证据保留，不能为匹配EMA放宽门槛。

独立内置3.11完整重建8/8语义SHA256一致，恢复3.14前缀帧、各两次续传及不变输入
通过，四份生产Python的3.11编译通过；无pytest安装，不声称内置跑621项。所有
自有临时目录已回收，无后端/worker/DB复制写入/真实抓源或用户进程操作。原八份
输入、来源内核、发布器、冻结规则与技术/形态页保持。不是全项目pytest/浏览器验收。

QA：E:/Personal/Research/Crypto Investing System QA/envelope-20261029；当前
gates-current/vertical-current + increment-nested，gates-01/vertical-01是修正前
基线。完整规则与来源在升级计划首节。未新增API、任务注册或页面默认消费者。
下一轮优先把来源/LHHL/包络/路径整合为统一研究发布合同，接稳定去重任务与紧凑
读取，不继续堆孤立发布链；形成中/反转/主次/跨周期关系、三路径和所有消费者仍待。
保护旧协议与两张成熟页，不把空集合乐观改名或把本批算作全项目完成。goal active。

## 固定LH/HL参照的破坏与独立复测（2026-10-29，未接发布器/页面）

上一目标轮已完成来源绑定与发布事务，450项相关回归和八市场发布/恢复均有留证。
本轮新增research_swing_lifecycle schema/service及两份测试，85项新增+450项既有
相关pytest共535通过；全维护Ruff为0、四份Python格式/编译和app.main导入通过。
pre-commit已安装。只有新增独立模块和计划/交接文档变化，旧来源内核、发布器、
价格/结构检测器、冻结规则与技术/形态页源码不变，无新API或数据库结构。

四个已确认交替摆动的两高两低严格同向才构成参照，保护HL/LH固定；新保护点另建
对象，同保护点追加延续修订。触碰、影线、严格收盘破坏、另一根K的复测/确认及收回
分别记录，等价收盘不算破坏；突破不能当根自证复测，收回终态不复活。延迟形成前
已经收盘穿越的证明拒绝，即使价格随后收回。旧参照未破坏不代表当前趋势或有交易。
三档强度不是父子关系，命名形态、几何生命周期、关系及三路径仍未完成。

恢复逐根核验完整规范化OHLCV和来源hash，用已确认源锚点重放生命周期，遗漏瞬时
破坏/收回也拒绝。完整源K线有意保留：收盘数组不能向OHLCV指纹证明未破坏。
该内部帧不是GET响应或已纳入DAG的持久发布；实际来源谱系和首次发布仍待接线，
不能把逻辑重建收盘冒作历史发布。滚动重叠、坏输入和JSON恢复均测试。

vertical-03明确双进程exit0：8份真实捕获归档27,067根、48前缀，3,218参照/15,680
事件/640预破坏拒绝，不是形态或机会数量。范围索引与全扫描逐市场完整结果相同，
观察检查11,766对1,335,159次；非收益证明或生产SLA。3.14保存前缀帧，独立内置
3.11.15恢复并各两次滚动续传、不变核验，完整重建语义SHA256均8/8一致；两份
生产Python的3.11编译通过，内置未装pytest，不声称其跑535项pytest。

QA：E:/Personal/Research/Crypto Investing System QA/swing-lifecycle-20261029，
以gates-01/vertical-03为准。tests-01/02的测试合同断言错误及vertical-01/02的QA
参数错误均留档；未修改旧引擎掩盖失败。所有自有临时目录已回收，无后端/worker/
DB写入或复制/真实抓源，不操作用户及其他Codex项目进程。原八份归档及上一轮
保护源码哈希无漂移，本轮不是新版全量pytest/全站浏览器验收。

完整规则及边界见升级计划首节。接下来推进参照关系、命名形态集合和三路径；随后
接生产来源谱系、归档DAG、真实发布事务、稳定去重任务及消费者。不能在GET里恢复
整帧重算、不能把全部历史参照堆到前台，不能据当前增量宣称整体目标完成。goal active。

## 摆动来源绑定与真实发布事务（2026-10-29，未注册任务/默认消费者）

上一目标轮为实质进展：持久检查点及滚动续传已有371项相关测试、8市场219次跨
进程持久续传证据。本轮完成来源绑定、真实首次发布、原子读取头与DAG引用保护。
新增publication schema/service/repository和两份测试，原archive输入核验抽出纯
校验函数，归档inventory添加严格类型分支；共7份Python，无DB表/账户/outbox/
路由/页面变化，旧数值内核、冻结规则与技术/形态页面源码保持。

新服务只消费已发布价格事件和原文档，写前核对实际来源变化见证与预期研究头；
源ABA、双发布器、取消/回滚均测试。CPU/归档I/O在线程、writer之外；实际UTC
发布时间在完整writer事务内生成。发布事实/头转移/可用态一起提交，不变输入或
重现原输入保留首次时钟。紧凑read不读检查点、抓源、重算、修复或创建任务，
ready表示发布完整性，不代表刚采集过实时源。自动调度尚未注册，默认判断未切。

并发追加反例曾实际复现“旧任务错误降级新成功结果”：repro-before 1失败，
repro-input-before 2失败均保留。当前按预期头及成功复核序号识别superseded，
即使没有新头的成功复核也受保护；可用态跳过过时尝试，但不掩盖较新真实失败。
原始错误仍在追加记录内，不能用忽略失败或删记录冒充已修。

当前gates-current：30新增+420既有相关pytest共450通过；全维护与改动范围Ruff
为0、7份Python格式/编译和app.main导入通过。vertical-current明确exit0：
8份真实归档27,067根 + 来源发布fixture，在精简库完成冷/增量/不变/过时各8次；
16摆动发布、16头转移、32尝试，独立3.11紧凑只读与完整恢复8/8一致，965归档
对象全保护、0审计问题，0outbox。五份生产Python内置编译通过；没有装pytest或
声称内置版跑了450项pytest。原归档和保护源码哈希、实际日志均留存。

QA：E:/Personal/Research/Crypto Investing System QA/swing-publication-20261029。
以gates-current/vertical-current为准；gates-01/vertical-01及gates-final/
vertical-final是中间源码基线，禁止冒作当前同版。约8MB临时归档、精简库及侧文件
均回收，未启动后端/worker、未抓真实源、未复制整库或操作用户/其他项目进程。
真实捕获数据的fixture发布不等于实时源可达或原生产库历史可知时间已独立认证。

下一步：关键LH/HL闭合破坏/独立复测及结构关系、命名形态集合、三路径；之后
接带源变化见证的稳定去重任务、冷读/LKG/轮询与默认消费者。不能把GET改成恢复
整份检查点/拟合，不能把三档摆动更名成已验证母子形态。跨模块接线后补完整门禁；
本批独立服务相关验收不代替全项目完成，长期goal保持active。

## 确认摆动的持久恢复与滚动续传（2026-10-29，未接默认判断）

上一目标轮为实质进展：确认摆动内核及217项相关回归、八市场真实前缀审计已落地。
本轮补齐独立检查点能力。新增schema/repository/continuation service与两份测试，
原内核增加指纹和checkpoint/restore，帧context抽出；共7份Python，旧v1输出保持。
完整设计与边界见升级计划首节“持久检查点与滚动续传已落地”。

固定起点和确认锚点不随源窗口滚动撤回；续传核对全部提供的重叠OHLCV、市场/产品/
周期/来源与时钟，失败在副本中止，原检查点仍可用。缓冲/ATR/账本在恢复时校验。
证据与指纹每64条内容寻址分块，不变整块复用，根最后准入；预算/磁盘/配额失败
不覆盖旧根。repository不调用推理service，领域校验由save/load service负责。

当前gates-01：69新增+302既有相关pytest共371通过，全维护及改动范围Ruff为0，
7份Python格式/编译通过。vertical-01已明确exit0：3.14保存、独立内置3.11恢复，
八份真实归档27,067根、219次持久滚动续传；每次核对旧根与可确认前缀，完整语义
SHA256与上一阶段v1全历史结果8/8一致，改动重叠的反例均拒绝。五份生产Python
在3.11编译通过；其pytest未安装，没有安装依赖或声称3.11跑了371项pytest。

续传耗时234.87秒包含每批重复恢复/账本验证、旧根读回和归档写入，不当作生产
单次刷新/CPU基准。临时归档2324份、12,974,112压缩字节均随自有runtime回收；
未启动后端/worker、未抓源、未复制完整库，不操作用户或其他Codex项目进程。
QA：E:/Personal/Research/Crypto Investing System QA/swing-continuation-20261029。
源码哈希覆盖改动与旧研究/指标/形态/共享启动保护范围；原八份输入未变。

仍未完成：生产快照身份/原文档及真实首次发布时间接线、读取头事务、检查点DAG
引用保护/GC、关键LH/HL闭合破坏与独立复测、形态集合、三条路径与消费者。当前
归档切片是离线续传模拟，不能冒称历史实际发布；独立检查点目录不能直接混入原
价格归档目录并假定GC已保护。下一轮先绑定来源发布与发布时钟，后续仍由去重任务
计算/发布，不能把恢复完整账本或重拟合塞进GET。长期goal保持active。

## 多强度确认摆动底座（2026-10-29，未接默认判断）

上一目标轮为实质进展：百科全目录审校、共享无意图预取收敛、ETF边界溢出和验证
清偿均有状态变化与证据。本轮推进实际核心，新增research_swing schema/service、
research_swing_archive与离线audit，不再只补计划或前台文案。规则/范围详见升级计划
首节“确认摆动底座已落地”。全部是新增文件，未改旧推理、冻结规则、API、数据库或UI。

新内核用连续闭合UTC输入、固定ATR14阈值和独立反向分型确认，产生三档强度锚点、
HH/HL/LH/LL及等高低、波段与候选追加变更。已确认对象在同起点追加时保持，显示
窗口只投影；双极值K不虚构先后，仅更新已有同向尾部。50位Decimal算术和输入链
身份明确，浮点/坏OHLC/缺K/未来闭合拒绝。源可用/发布、as_of、实际重建和逻辑
确认收盘分开，不能用当前重建证明过去实际存在这些新结构。

gates-final为当前源码：67新增+150既有相关pytest共217通过；全维护Ruff、7份Python
格式/编译通过。archives-final核验8份真实输入共27,067根、276前缀点、32个显示窗口，
0确认锚点/变化记录/歧义记录撤回或投影重拟合；旧研究/检测器/技术/形态源码与原档
哈希保持。首轮archives-01在发现时钟和双极值尾部问题后已被final替代，旧证据保留。
本批未接生产消费者，按独立模块验证，不称全站/全量/实时源验收或生产性能达标。
QA：E:/Personal/Research/Crypto Investing System QA/causal-swing-20261029。

内置3.11.15也完成同8市场/276前缀核验，完整语义输出（排除本次计算时间）与开发
3.14逐市场SHA256全同，双版编译通过。内置没有pytest，未安装依赖，不声称它跑了
217项pytest。archives-native311与parity311/parity314留证，全部自有临时runtime
回收；本轮没有启动后端，不操作用户或其他Codex项目进程。

大档确认明显滞后，BTC 4H观察中位15根、最大91根，ETH 4H最大162根；参数尚未
校准，不能拿它直接给短线入场，亦不能仅按档名宣称形态父子。仍待持久检查点/滚动
输入续传、真实首次发布时间、关键LH/HL生命周期与独立复测、命名形态集合及三条
路径和跨页接线。旧5000根价格输入滚动会改变起点，目前会明确产生新重建身份；
这不是已解决生产滚动续传，下一轮不能忘记。长期goal保持active。

## 导航预取归因与收敛（2026-10-29，基线及增量已结算）

### 最新结算（以下过程记录中的“仍在运行”均为历史状态）

原全量session83185已明确结束：7514通过、52失败、3跳过，3073.93秒。原失败日志
完整保留，52项均已逐项映射到修复后的相关验证；reconciliation.json中未映射项为0。
大部分是已移除人工刷新/命令、旧视觉合同和fixture/等待时序的测试问题，保留原有
取消、LKG、焦点、数据请求和内容检查；不是通过回填旧产品行为或删掉失败用例清偿。
3项跳过为可选pandas-ta/TALib对照，没有算作通过。没有重跑新版测试的全量绿色结果，
不能将“旧全量基线 + 后续增量”写成当前版本单次全量通过。

全量结束后，清除ETF被后置规则覆盖的1400/1100旧栅格，并将宏观日历工具栏统一到
1180断点。实际边界检查发现ETF在1501px下，12ch价格槽撑宽隐式网格并挤出涨跌幅；
editorial.css限定卡片网格和价格槽宽度，允许涨跌幅换行，完整数值不截断、不缩小
字体、不减少精度。改动仅限ETF/日历作用域，未修改技术/形态内容、算法或数据库。
设计规范同步真实断点及数字容器约束。应用CSS在原全量结束后有改动，验证版本分开记录。

当前相关静态pytest 123通过；ETF/日历密度用例5通过（含1501px及8次视图切换），
日历验收13通过，2页冷启/2次SPA通过。独立22个宽度/页面组合均HTTP200、0页面错误、
0横向溢出，文本逐字一致；另单独复验1501px，fullPage已人工检查。固定fixture下
ETF2560/1440/1180/768和日历2560/1440/768对照像素差0；1501卡片与1180/1140工具栏
仅发生预期布局变化。此前共享导航版本12冷启/11SPA、8组压力全部通过；没有把后续
局部CSS复验称为又一次全站验收。维护范围全量Ruff、改动Python格式/编译、main.js
语法及diff检查通过。上述fixture不证明真实源站采集或实时行情可用性。

QA仍为intent-prefetch-20261029；reconciliation.json记录52项对应证据与当前源码
SHA256。boundary-fixed曾与同条任务的另一自有验证脚本误用8098，端口绑定失败，
该截图已作废，不计验收；采用之后独占实例的boundary-verified。已核对8098/8099/8100
均无监听，全部intent-gate临时目录已回收；用户实例及其他Codex项目进程未动。
main.js身份与原全量相同，editorial.css单独记录后续版本。未提交混有其他工作的脏树。

长期目标保持进行中：多层结构确认内核与三条研究路径尚未实施，继续以升级计划首节
及离线prefix审计为起点；本次验证清偿不能代替该功能。百科内容审校已独立完成，
153个概念、4份指南与16个旧入口的逐项范围、来源和129项回归见
knowledge-content-review-2026-10-29.md，不重复改动成熟页面以制造进展。

### 导航预取及全量执行过程（历史记录）

已在自有隔离实例复现：百科挂载后，即使未访问其他页面，也会请求9个市场接口，
包括固定BTC合约日线指标/形态、宏观、事件、日历、ETF、衍生品和黄金。空闲预取还
加载81个页面模块。main.js移除无条件整站数据队列、整站模块队列和自动扫描预载；
悬停与键盘聚焦仅预载对应代码/资产，实际数据由目标页挂载读取。shared API缓存、
页面自身自动读取和页内定向预热不改，不宣称所有页面都没有其他预热。

同一fixture/UTC时钟对照：百科9个市场请求降为0，页面模块81→1；技术模块83→7、
形态83→29，技术/形态源码哈希、内容区尺寸、文本与像素保持。未使用原本为0的
performance encodedBodySize报告带宽节省，也未将模拟API读数冒充真实上游采集。
新增浏览器测试覆盖两种空闲调度环境、百科与日历、悬停/键盘预载、挂载及前进后退；
替换强制全站预取的旧静态守卫。初轮相关56项中1项旧ETF断言失败，保留日志并将
过期的inline布局和重复曲线标题断言更新为现有卡片/标题；ETF生产代码未改。

当前全站12冷启/11SPA与8组压力通过，2560×1440 fullPage和技术/形态对照图留存；
维护范围全量Ruff、编译和main.js语法通过。Browser插件不可用，使用仓库Playwright。
最后相关56项pytest全部通过，全量pytest仍以QA实际输出为准，禁止预报全量通过。全部应用代码
在全量pytest启动前已稳定，随后只修正旧测试与文档，增量结果须和采样版本区分。

QA：E:/Personal/Research/Crypto Investing System QA/intent-prefetch-20261029。
全量由verify.py full自有8099实例运行（exec session 83185），结果full/0.log；
最后相关由targeted-final自有8100运行完成（56通过，47.38秒），进程与精简库已回收；
8098浏览器实例也已回收。全量仍在运行，会在finally回收其进程和库，不触及用户实例或其他项目进程。
接续时先确认原handle/进程是否仍活着，不能因观察超时重启。全量结束后逐项归因，
保留失败证据；长期目标与多层结构/三条研究路径仍未完成，不能标记goal complete。

### 全量过程中的增量清偿（同日，应用代码未再改动）

全量共收集7569项；collection.log与failure-positions.json只辅助定位，最终以full/0.log
结束报告为准。已发现的4项为：analysis_mode_badge用已删除setRefreshBusy当提取边界；
btc_derivatives_frontend_static强制旧catch(handleLoadError)写法；events_hover_browser
在首次cardFadeUp未结束时测hover几何；frontend_resilience_static仍断言旧ETF inline
条和重复曲线标题。前三项在本次接续处理，ETF断言在上一批56项回归前已处理。

徽标断言只截取被测函数；衍生品检查当前筛选取消、保留旧视图和初读错误隔离，
并实跑原有快速切到期/期限及离页取消浏览器用例，没有回填旧handler调用。
悬停原测试4次精确重放中2次失败：fonts=loaded、scrollY=0，首次动画还在将
translateY(6px)移动至0，位移约2.11px。仅调整测试先等字体与有限入场动画结束，
保留动画开启、60帧和0.1px阈值、显式摘要操作与跨页检查；没有改市场事件源码/CSS。
修正后4次精确重放全部通过，8次hover采样位置/高度变化均为0。

triage-02：43项相关pytest全通过（含徽标、衍生品筛选/取消及事件hover），Ruff/
格式/编译通过，维护范围全量Ruff仍为0。triage-01和static-failure-repro.log保留
修正前失败；hover-exact/result.json保留逐帧动画，hover-exact-final保留复跑。
上述8098隔离实例及临时库均回收。全量原session83185/8099 PID43840仍在运行，
最近确认已完成2929项，尚未结束；main.js SHA256仍为85dbe4a146406282c632911434c6d8d7bbce9c547a9ea9d0e30d185bdfd7a7bd。
全量采集的是修正前测试函数，后续增量与旧基线要分开报告，不声称新测试版全量通过。

### 全量后续布局/时序守卫清偿（同日，应用版本继续保持）

后续定位市场事件loading静态断言仍要求setFeedBusy(true)，与后台自动读取保留内容
的现合同相反；改为检查自动读取、生命周期取消和无手工刷新，冷启busy及结算检查保留。
retained monitoring组件9状态/视口用例失败于强制渐变背景；surface-before已独立复现。
仅把断言改为实色承载和透明边框（保留盒尺寸），继续检查父子包含、等间距、单层表面、
分隔线、堆叠、无溢出及刷新后DOM身份。该兼容组件仍经显式fixture挂载，不作为生产首页。

page_motion_browser原fixture只响应综合监控，宏观首页独立读得到空对象，页脚不出现
发布内容；改用既有install_home并等宏观组真实内容，异步渲染前入场/取消检查保持。
motion-final 4项通过。surface-final曾另复现自动翻译测试抢跑：文本原本已是Original，
用相同文本等待不能证明后台POST结束，出现translation_posts KeyError；改为等实际
维护响应后检查次数，仍走正常自动计时器，不调用隐藏刷新或放宽频率要求。
surface-final-2的25项通过，包含9个兼容容器场景及事件翻译/失败/LKG/自动恢复。
本批4份测试Ruff/格式/编译通过，维护全范围Ruff仍为0，所有增量实例/精简库已回收。

全量原session83185/8099 PID43840仍活跃，尚无终态；最新进度和失败名见
QA/failure-positions.json（由progress.py按原collection定位，最终仍以pytest终态为准）。
上述修正只涉及测试/文档；应用main.js哈希仍与上一段相同，没有重启或替换原全量进程。

随后全量还定位到research_browser的命令数量旧断言。research-before独立复现的是
期望2个而实际1个；仅改为断言唯一的“查看研究证据覆盖”命令，跨页离开/返回及
命令作用域清理继续检查，没有改URL、资产、产品或周期断言。research-final整个
模块9项通过（24.33秒），本次surface/motion/research共38项相关回归通过。
这5份测试的Ruff/格式/编译与diff检查通过，应用代码仍未变。8098/8100的增量实例
与精简库已回收，原8099全量继续运行（session83185/PID43840）；最新确认4282项，
仍无终态。接续必须继续跟踪原handle，不能仅凭旧进度/状态文件判断已停止。

### 多层结构输入稳定性补证（同日，未接入新引擎）

全量等待期间保持应用不变，在既有8份OKX SPOT日线/4H归档上作离线逐根追加。
最多480根，从180起步；固定起点与滚动180各2278次相邻比较。固定起点73次共同
历史输出变化（内部锚点变更1次）；滚动180有257次，内部锚点变更256次（非去重）。
排除了尾部数量上限及窗口前端直接移出的点；该统计记录重算集合变化，不证明旧发布
或交易事实被覆盖，不是信号/收益结果，也不证明归档在历史各时点已被系统保存。

源码进一步核对：_compute_atr_pct取输入开头最多59个TR/收盘比均值并限幅；滚动
窗口起点变化可改变阈值，反向点筛选和尾部压缩也会改变结果，不能全归因于阈值。
BTC 4H的真实例子与新核验约束已补入升级计划首节：候选/确认分开，确认及可知时钟
固定，几何重拟合用修订，历史源修订另记新输入身份，不因显示窗口平移撤回旧事件。
新内核仍待实施，不能将诊断结果当作已经修好生产层级识别。

QA：multiscale-research-20261029/prefix_audit.py及prefix-audit-final/result.json。
首轮临时报告将K线开盘误称as_of，最终版已分开last_open/closed_at，计数复跑相同；
只采用final字段。8份文档SHA256核验、检测器源码未改、临时runtime回收；脚本语法与
既有research_structure_audit的5项pytest通过。本批未访问数据库或源站，不动用户实例。
原全量session83185/8099 PID43840仍活跃，最后读取到64%；后续仍需跟踪原进程到终态。

### 加载状态与已移除控制的后续清偿（同日）

full继续报告research_loading_browser两项失败。loading-before独立复现均为等待
已移除.research-refresh svg超时；仅改为验证实际research-reading-status的活动点/
进度条动效，减少动态效果时停止动效，并断言刷新控件不存在。冷启、LKG不被覆盖、
读数错误/恢复、离页取消、晚到对照保持图表及焦点检查均保留。loading-final 8项
通过（20.48秒），2560×1440等既有视口fullPage留存，未新增手机专项。

随后research_plans_browser两个状态再次独立复现旧命令数量2而实际1（plans-before）；
只改为唯一证据覆盖命令并明确无刷新命令，个人计划面板/模块/API/快捷入口不存在及
斐波那契交互仍检查。plans-final 2项通过（5.64秒）。这2份测试Ruff/格式/编译通过。
应用代码未动，增量8098进程与精简库已回收。原全量session83185/PID43840继续，
最新定位6239/7569，仍无终态；所有旧失败与增量结果分别留档，不能预报全量通过。

## 宏观日历阅读连续性（2026-10-29）

继续长期目标时，用自有隔离实例复现两处实际问题：自动读取新排期后，键盘焦点落到
BODY；选中事件发布后，待发布筛选被切成全部。生产只改macro_calendar.js：响应返回后
记录当时焦点身份，同月保留横向位置；事件离开范围时接续邻近行，空列表落回范围按钮；
等待期间用户移到导航不抢回。换月键盘焦点及显式URL恢复保持，失败保留旧数据，
相同发布不替换节点；标题进入HTML属性统一转义。共享状态/路由、交易算法、源数据和
技术/形态页面均未改。没有新增手工同步入口、重复详情或常驻说明。

新增生命周期浏览器测试，并修正两份旧测试：查看过期/已发布记录须显式选全部，事件行
计数排除隐藏空态行。51项相关pytest全部通过；3页冷启/3次SPA及日历压力22次动作通过；
改动Python的Ruff/格式/编译和页面JS语法通过。2560×1440、1280×800保存目标fullPage，
沿用既有2560×1600/390回归，不新增手机适配。Browser插件不可用，使用仓库Playwright。
QA：E:/Personal/Research/Crypto Investing System QA/macro-interaction-20261029。
自有实例、精简库及侧文件均回收，用户实例与其他项目进程未动；不冒称全项目验收。

长期目标保持进行中。多层结构与三条研究路径仍以升级计划首节为准，尚未接入新引擎。
本轮隔离日志另见离页ETF读取与公开源超时；main.js既有非首页idle数据预取会调用ETF
等默认API。本批未修改该共享行为，下一轮需实际请求/耗时归因后处理，不能用前台读取
结束或缓存HTTP200冒充采集和性能达标。此前全量基线的失败仍须独立验收，不推算剩余数。

## 阅读页自动更新职责（2026-10-29）

用户要求删除“更新日历”，并推广系统负责数据维护、用户只做研究选择的规则。本批移除
宏观日历、监控首页、研究、扫描及机会详情、技术、形态、衍生品、事件、黄金、ETF的
人工刷新/重建入口、相应命令和修复引导。筛选、窗口、展开、计算与用户保存保留。
工程和设计规则分别追加至原有两份权威规范，不更改AGENTS覆盖层。

automaticRead.js提供可见页面单轮读取、失败退避、网络恢复、暂停及卸载取消；已有
研究/扫描/衍生品跟踪流程继续使用自己的任务节奏。普通页一分钟读取，黄金/ETF五分钟，
输入编辑时让行；冷读仍沿用已有去重任务，不用周期强制POST代替后台采集器。后台采集
和API没有改动，重新读取不等于上游已经发布新数据，缺口和原来源时间保持真实。

同范围LKG保留，机会详情不被空任务回执清空；自动更新保留展开、筛选与输入草稿。
技术页同时核对完整发布响应，不能只因K线相同而漏掉更新的状态；相同完整响应不重绘。
监控首页相同区域保留DOM，失败提示去重且恢复后移除。旧接口、冻结规则与记录均保留。

本批未改交易算法、账户和数据库。技术/形态页仅调整更新入口、读取生命周期与只读测试
状态；固定fixture在2560×1440的改前/改后图表区尺寸与像素差均为0，fullPage图另存。
Browser插件不可用，使用仓库Playwright与自有隔离实例，禁用worker/预热，不复制完整库。

修改范围为19份页面/组件JS、46份测试/测试工具Python及工程规范、设计规范和本交接；
应用Python与CSS本批变化均为0。逐文件SHA及清单在项目同级
QA/automatic-updates-20261029/source-after.json，初始身份在source-before.json。

按风险分级分阶段验收，当前测试身份去重后429项相关用例通过，0失败/跳过；这不是
一次全量pytest结果。详细身份、最后覆盖阶段与3个因新职责更名的旧测试身份在
related-test-summary.json。中间失效的按钮/强制POST断言及修正日志保留，没有删除
失败记录；后台空读保留图表、无重复POST、HTTP失败后同发布身份恢复也已验证。

全站12冷启、11次SPA与8组压力通过；最后BTC读取失败提示修正后单页冷启/SPA各1次、
压力1组通过，其他页面基线沿用。全维护Ruff、46份改动Python格式、全维护编译/import、
19份JS语法均通过。当前源码固定fixture的技术/形态内容区尺寸及像素差仍为0。

全量探索运行在42%按风险范围主动收敛，无完整pytest结果，不计为通过；记录仍在
final-v5/tests.log。之前7477通过/34失败/3跳过是更早基线，不能冒称本轮全量。
未合并/发布或重建便携包。隔离日志保留Windows连接关闭10054和Gate瞬态连接异常；
无SQLite锁、poisoned session、ASGI或未取回任务异常，不宣称日志完全无异常。
随后Gate公开BTC合约direct与proxy均HTTP200且报价有效，独立记录在gate-connectivity.json，
不以固定fixture证明实时来源始终可用。

所有自有验证实例、浏览器及临时库已回收，8096/8097/8098监听与本任务Python进程均为0。
用户实例和其他项目进程未操作；没有复制完整历史库。

## BTC历史窗口与实际记录匹配（2026-10-29）

用户截图只有16点/约15天，却可选365D。根因是btc_derivatives.js固定列出四个窗口，
btcChartScope.js又把请求窗口直接投影到actual_window，图头误把上限当实际覆盖。
本批只改这两份页面JS及test_btc_chart_scope.py、新增test_btc_history_availability_browser.py；
技术/形态源码身份保持，未改后端、交易判断或用户实例。

窗口按当前图的有效读数生成，两端UTC日期须真实可观察；远古孤点加近期两点不能
解锁长历史，空字符串/布尔/无效数值不算零。等价窗口去重，只有全部记录时不生成
控件。图头显示实际起止和有效点数，保留日期精度；情绪与保护成本先分别取其序列
再判断覆盖。选项不足时回到all，所有原始点、空值位置继续留在原图投影内，未来点
按原快照截止排除。内部缺口不补齐，不宣称连续完整的日度覆盖。

原dashboard查询仍用365D作为有界读取上限；该参数不再充当显示范围。窗口选择不
增加API读取/抓源/写库，跨图实例、控件焦点和滚动保持；到期日/目标期限原请求及
取消流程保持。连续九次30D/90D/全部切换及更新后180天缩成16天均验证。

验收：73项相关pytest通过；最后仅补测试的连续切换场景，再跑20项重叠增量通过，
不相加。改动范围Ruff/格式、两份JS的node --check、测试编译通过；BTC单页冷启动
及SPA通过，console/pageerror均0。2560×1440和390×844均保存目标区域fullPage截图。
Browser插件不在会话，使用仓库Playwright；本批为局部显示/交互修复，没有重跑全量，
上一批全量34项无关UI/静态失败记录保留。

另以之前保存的真实已发布dashboard对比改前/改后：该独立缓存有1148点，UTC范围
2026-08-24 14:03至2026-10-28 16:53，含日期缺口，不是用户本次截图的16点输入。
旧图手动选择365D仍显示这些点；新图显示真实范围并移除无支撑的窗口，labels和全部
series值逐项相等。真实缓存与16点人工fixture分别留证，没有将旧缓存冒充当前行情。

证据在E:/Personal/Research/Crypto Investing System QA/history-window-20261029/：
targeted-v2为73项，final-increment为20项和单页门禁，captured-source-v2为真实缓存
前后截图/原始输入及同值比较。targeted-v1因误列不存在的测试路径未收集，已更正；
首次截图辅助脚本回调签名错误，修正后成功，失败实例亦正常回收。所有验证使用
自有精简库、worker none、预热关闭；8092/8094已释放，临时库及侧文件全部回收。

## BTC机会扫描“更新失败”根因修复（2026-10-29）

只读核查真实`refresh_jobs.sqlite3`和页快照：BTC任务907e697c85f44956b9200752bb810667
于2026-10-28 16:41:27 UTC开始，16:44:27超时，error为空；扫描父任务随后报告BTC失败。
其余四资产均成功，扫描发布中只有BTC三格missing，与用户截图一致。未请求用户实例
的scan GET（它会安排任务），没有改用户库、启动/终止用户实例或触碰另一项目进程。

用11品种目录、16份已发布页快照及约1MB公开来源缓存重建约9.4MB精简库，没有复制
9.3GB历史库。修复前自有BTC构建15秒仍未发布：父任务持writer等待gather中的市场背景，
shared-query-cache生产者冷读BTC衍生品后尝试发布，等待父任务持有的writer。取消父任务
后日志记录生产者等待写锁14.9秒，坐实循环等待；这是当前捕获缓存的复现，不冒充还原
16:41时全部历史运行状态。

生产只改4份Python：`btc_derivatives/live_service.py`增加canonical只读发布访问器；
`market_context.py`使用该访问器，保留缺失及stale元数据；`strategy_unified/rebuild_job.py`
在writer外准备独立背景，再锁住策略事实/发布至commit或rollback，补阶段与含品种/
阶段/180秒截止的超时信息；`strategy_unified/scan_refresh.py`在完整输入恢复后移除旧
失败回执及本轮重试索引，让随后出现的新缺口立即进入新一轮修复，历史任务仍保留。
独立背景准备错误只保留该来源缺口，取消/总截止不被吞掉。未延长180秒
边界、放松资格门禁、隐藏真实错误或把失败改为“无机会”；5份相关测试新增/调整。

同一捕获输入修复后约1.05秒发布BTC。实际隔离REST GET force回执经queued/running
preparing_dependencies/building_strategy到success，最终构建代码约1.58秒发布ready快照；原来源时钟
保持，不将当前缺失宏观观察补成0。真实缓存回放与人工fixture页面恢复分别记录。
另用同一捕获值、1品种/10页快照的有界BTC目录，实际scan冷读→父任务→重建→scan
重读约1.16秒完成；周/日/4H三格均fresh且source_snapshot_key对应同一新发布，旧回执
不再附带。该案例只证明BTC子集完整链路，不冒称真实五资产同时恢复。
Browser插件不可用，使用仓库Playwright；新增3个BTC失败单元→一次手动刷新→任务
完成→15格正常读取/矩阵列表切换的fullPage场景，其他12格保持，真实失败阶段仍可见。

当前已过：专项55项、独立依赖异常降级后的39项增量，去重共57项；最后对恢复后新
缺口清除旧重试索引，再跑12项相关增量。上述结果有重叠，不相加冒充独立用例数。
覆盖异常/取消边界、浏览器恢复及新的修复周期。6冷启动、
5 SPA、21次扫描动作及离页压力通过。改动及全维护Ruff、改动格式、全量编译/import
通过；前台JS/CSS、技术/形态两页源码与本批前一致。全量pytest基线7514项：7477
passed、34 failed、3 skipped，用时2967秒。最终应用与全量收集时版本仅有独立背景
异常降级捕获及恢复后清除旧重试索引两处局部差异，两份对应测试同步补充；身份和
57项去重专项/最后12项增量分开记录，不把基线冒称最终同版全量通过。

34项失败逐项核对，相关测试和前端输入均与本批前哈希一致：日历tbody额外空态行
计数3项；ETF旧etf-plan-inline静态断言1项；保留旧监控组件要求background-image
9项；动画用例等待隐藏的monitoring-topbar 2项；editorial.css的1400/1100断点违反
现有断点门禁2项；日历默认待发布过滤使已发布fixture行隐藏，跨视口/快速操作等待
13项；日历Enter后未设置行关联选中标记4项。前两类另有隔离复现，其他失败由静态
输入或完全拦截API的fixture页面触发，不经过本次策略任务。保留失败证据，没有删测、
跳过失败或恢复旧展示来凑绿。本批BTC刷新修复已通过相关验收，全站合并门禁仍未绿；
后续应独立处理日历键盘选择/过滤fixture、断点约束和保留组件断言。

证据：`E:/Personal/Research/Crypto Investing System QA/scan-recovery-20261029/`。
`inputs`保留有界原始输入，`before/after-v1`为循环等待/恢复，`rest-recovery-final`为实际
HTTP与数据库发布，`scan-rest-final`为真实BTC子集扫描完整链路，`browser-gates`为
fixture/相关页面/压力，`static-final-v2`为最终静态门禁，`acceptance.json`汇总最终身份、
全量失败及增量、清理结果。新进程日志有发布成功，真实缓存/页面门禁中无SQLite锁
错误或ASGI异常；页面门禁保留3条Windows Proactor连接关闭10054回调，不冒称日志
绝对零异常。精简输入下宏观缺项告警按真实缺口保留。

所有验证均为自有实例、worker none、预热关闭；8063/8072/8073/8079/8081/8091无监听，
本批自有临时运行时、数据库及侧文件全部回收，最终源码身份再次核对一致。用户实例
未重启，用户库和另一项目进程未操作；没有打包、提交或发布。

本批文件：生产4份为上述live_service.py、market_context.py、rebuild_job.py及scan_refresh.py；
测试5份为test_market_context_builder.py、test_market_context_read_only.py、
test_strategy_unified_refresh_job.py、test_strategy_scan_refresh.py及
test_strategy_scan_refresh_browser.py；文档为CHANGELOG.md、engineering-guidelines.md及本交接。

## 多尺度结构复盘与深化设计（2026-10-29）

本轮需求是深入复盘与设计优化。完成截图、代码和同截止BTC SPOT归档复核，深化
方案写入`crypto-research-upgrade-plan-20261019.md`首节；未将待验证的新结构/交易
规则直接接入默认判断。生产app源码与上一批全部哈希一致，技术/形态两页保持。

关键问题：研究classic只取180根/v11/单primary；240/480只是图表视窗。v12通道只
保留一大一小且同向，单个2_2分形撑压尚不足以表达4H整轮趋势破坏。实际同截止
日线EMA多、VEGAS过渡，却有跨度37根且覆盖最新收盘的下降通道；4H EMA空、VEGAS
过渡，五组窗口只有已结束的51根下降楔形或没有合格区域。不能通过强制形态符合EMA
或仅增加可见根数修好。当前扫描的交易资格与研究候选亦需分开，不能直接删除共振/
统一方向门槛来制造机会。截图周线偏空的背景也应保留，不把日线多误作绝对主线。

设计明确背景周期、同周期结构层级和研究任务三个维度，结构集合/关系/生命周期/
可知时刻及稳定身份；三条路径分别为4H延续空、日线左侧承接、日线右侧恢复。左侧
不能宣称4H下降已经结束，右侧须验证对应层级LH/边界破坏及后续独立回踩；局部形态
越界不能晋级为全部4H空头破坏。原VEGAS硬过滤和退出条件缺口保持，允许全部等待。
该深化设计包含跨页责任、产品/来源/时钟上下文、发布读模型、逐根回放/样本外门禁；
个人账户、下单和交易复盘界面没有重新引入。

已落地`source/scripts/research_structure_audit.py`及其测试：显式快照文件和内容寻址
OHLCV归档→完整哈希/范围核验→60/120/180/240/480五窗口的原检测器比较→JSON报告。
保留原v11输出，候选逐个经过原质量门禁，报告真实拟合跨度/排除原因，不把绘图覆盖
误称生命周期。文件元数据只声明为调用方提供，未独立认证事件库发布回执；不发布
快照、不联网、不读数据库，输出只新建，不覆盖输入或旧报告。

62项相关pytest通过，改动两份Python的Ruff/格式/编译通过；原日线/4H两份冻结真实
输入实际执行CLI成功，零数据库创建，临时运行时及自有测试后端回收。证据在
`E:/Personal/Research/Crypto Investing System QA/multiscale-research-20261029/`，
`audit.json`及`btc-1d-coverage.json/btc-4h-coverage.json`保留真实源身份和结果；测试日志
在上一批证据目录下`structure-audit/`。未改前台/接口/核心算法，本轮未执行浏览器或
全量门禁，不把这份工具与设计冒称新的产品功能已经上线。后续按设计实施结构输入、
生命周期及三路径同版协议后，才接图表/研究右栏/形态/扫描并做跨模块完整验收。

## 市场事件悬停与衍生品价仓补缺（2026-10-29）

新闻摘要旧实现会在hover/focus时取消截断，同时通用卡片hover向上移动；鼠标贴近边缘
时触发重复进入/退出。现在新闻项和父卡片保持原位，摘要只由明确的展开/收起按钮改变，
短摘要不增加按钮。按钮保留键盘焦点及aria状态，翻译重绘保留本页选择，离页/隐藏断开
尺寸观察。2560×1440下连续100帧的位置范围从约2.8px降到0；专项覆盖边缘/中心hover、
键盘、翻译、宽度变化及SPA离页。永续持仓/交割基差并排改为等高，SVG按实际宽高重绘，
五平台fixture原先约48.6px的高度差降到0，2/5平台及窄屏均验证。

前台从结构化direction映射标题，移除内部“证据不全”和重复总评；仅期权提供方向依据
时明确“期权偏多/偏空”。新增可空的`futures.price_oi`，Bybit/Binance同一BTCUSDT永续
合约的原生BTC持仓与已闭合标记价按严格24h配对，显示来源、产品及原UTC窗口。采用
Decimal，缺失不补零，stale保留原值/时钟；字段及归档合同见`btc-derivatives-overview.md`。
这份具名合约读数只作描述，未接入原多空投票或30m市场背景：`futures_metrics.py`、
`overview.py`、`market_state_engine.py`、`market_context.py`及技术/形态两页源码身份均
与本批前一致，集成测试比较补充字段前后的其余完整dashboard输出相等。

应用改动14份：两个原DTO与新增`btc_price_oi.py`，新增`price_oi_pairing.py`，
`archive.py/live_service.py/service.py`，sources下`registry.py/adapters.py/collector.py`，
以及`market_events.js/btc_derivatives.js/ui/futuresEvidence.js/editorial.css`。5份相关测试
新增/调整。页面样式只限定market-events与btc-derivatives，无共享路由或模块加载变更。

最终相关318项pytest通过；4冷启动、4 SPA、两页压力全部通过。15份改动Python的Ruff、
格式、编译和import通过，3份JS语法通过，pre-commit已安装。补充样式/文案守卫57项通过，
1项既有A股静态断言失败：`test_ashare_etf_page_is_compact_execution_workbench`仍要求
`etf-plan-inline`；该测试及A股源码与本批前哈希一致，不在本轮修改范围，未为绿灯恢复
账户/执行界面。早期新闻用例因按钮动态无障碍名称改变导致定位失效，修正为稳定定位后
纳入上述318项；一次通配命令未展开导致pytest退出4，未执行用例，保留原始日志。
本批没有运行全量pytest或远程CI，不能据此宣称全站已验收。

真实数据与fixture分开：direct读两平台OI/标记价均超时，代理路径均200且有30条历史。
实际Bybit配对为2026-10-27 17:00至10-28 17:00 UTC，显示标记价-0.06%、持仓量-3.02%；
另以Binance原始响应核验配对，均非USD名义金额变化。真实来源缓存只回放捕获的配对，
经adapter/DTO/缓存/浏览器读回及OpenAPI检查，不制造当前ticker或期权链；另一次Bybit
当前ticker请求403，因此这不代表完整实时采集发布成功，也没有改动用户运行实例。

证据目录`E:/Personal/Research/Crypto Investing System QA/event-futures-fixes-20261029/`：
`regression-v3`、`browser-gates`、`static-checks-v2`、`real-cache-readback-v2`及来源连通性
JSON；当前19份维护源码/测试差异和保护身份在`source-final.json`。截图均fullPage，
2560×1440为主，另覆盖1280/768宽。本轮新后端日志保留12条Windows10054连接关闭
回调，未出现ASGI未处理或SQLite锁错误，未删除日志。所有自有后端已停止，新检查
运行时已回收；首次
UI探测异常退出后遗留`ui-owned-jdc5ghkh`约3MB，自动审批对递归及精确文件删除均返回
`blocked by policy`，未执行删除，保留此项待用户清理。未触碰其他项目进程或完整用户库。

整体开发目标继续active；下次启动后刷新衍生品快照以发布新字段，网络失败仍保留具体
数据缺口。后续同口径全市场价仓方向需要独立设计与验证，不把本次单合约读数直接晋级。

## 失败刷新保留观察窗口（2026-10-29）

承接上一批性能证据，定位到研究页把success、failed、missing均作为推进观察截止并
重读所有详情的条件。失败回执没有提供新证据，旧实现因此取消首轮观察，再跑一遍
相同归档和辅助来源。深化方案是区分任务可用态与证据观察窗口：失败/丢失保留原
generated_at及正在返回的详情，价格保留快照并转为stale或source_unavailable；
success继续绕过缓存重读工作台和新截止内的详情，错误身份/传输错误不伪作终态。

应用只改`research.js`与新增`research/refresh_jobs.js`。任务跟踪器至多记忆128份近期
终态回执，晚到queued副本不复活轮询；来源获取状态按当前资产/产品清理，产品切换
及离页清理。成功推进新观察窗口后，上一轮失败或安排成功提示退场，来源缺口仍在
各自数据中显示。新窗口重读失效或轮询代次变化时，旧轮询不能重启当前产品的详情。
手动/定时刷新及已发现的晚到事实继续建立新窗口，规则、接口和历史事实保持。

新增`test_research_refresh_browser.py`的11个场景，覆盖失败/丢失、未返回的观察不被
取消、冷读失败无虚构价格、旧回执、来源停止动画、传输错误后重试、成功/失败混合、
切产品取消、手动/定时恢复，以及价格ID不变时仍更新辅助来源而复用原Canvas。
50个相关模块207项基线通过；最终11项增量通过，共208个不同用例，不将重叠相加。
基线后唯一应用差异为清理旧提示的一行赋值，随上述11项复检；源码映射留证，未将
基线冒称最终版本单次全量。总览/研究/日历/百科4冷启动、4 SPA通过，0慢切页/页面异常。
全维护及改动范围Ruff均0；测试格式、3.14/内置3.11编译及两份JS语法通过。

采用同一份精简输入做两轮对照：研究辅助读取完成中位数13.13→7.26秒（下降44.68%），
API请求63→38，观察与工作台读取各2→1；主图仍约0.86秒出现。测量等待所有API结束
及静默窗口，不以loading消失冒充完成。最终提示收敛后的固定输入复检为6.64秒、
38请求，确认任务动画已停止；不挑选该单次更快值作性能承诺。两侧各2样本，非SLO。
原始价格、指标算法和图表源码保持，技术/形态保护源码未变；无全站样式变化。

验证期间另一个8002实例启动（PID44540，00:40本地时间），随后主库更新时间变化。
最初未固定输入的前后两次采样确实读到不同价格快照，已保留并排除比较。重新以只读
事务截取8份发布及原归档、11品种和有限宏观/日历行，精简库约1.40MB；后续比较只从
固定行清单和归档重建隔离库，不再读主库数据。BTC等部分发布为10月28日，ETH4H及
OKB仍有10月26日旧版本；辅助来源未复制，缺口明示。刷新取源关闭，测试覆盖失败路径，
不能证明全部实时来源可用。本轮未操作8002或另一项目的进程。

Browser插件不可用，使用项目Playwright、自有隔离实例及2560×1440 fullPage，截图前
展开辅助信息与数据详情。当前新进程无SQLite锁、ASGI未处理或未取回任务异常；保留
3条Windows10054关闭回调与8行已捕获ETF来源失败，未宣称日志全无异常。自有实例、
临时数据库及侧文件回收，固定输入只保留行清单/8份归档用于重现，不留数据库。

证据位于`E:/Personal/Research/Crypto Investing System QA/research-refresh-20261029/`，
以`acceptance.json`为索引，最终1557份维护源码身份见`source-final.json`，规则写入
`engineering-guidelines.md`。本轮为研究页增量，未运行全量pytest、远程CI或全站压力
门禁，未重建便携包/提交PR。整体目标保持active；剩余辅助接口CPU/排队和实际来源
时效仍需继续核验，约7秒辅助读取也仍有优化空间。

## 研究读取的输入复用与事件循环减负（2026-10-29）

在九页视觉与数字排版增量之后，继续按“先测量、再减少重复工作、最后核对原始输出”
推进性能。真实已发布归档显示：一次完整观察读取会核验6次历史，其中同一日线归档
重复5次。新增`research_input_scope.py`，为单次观察及深度1历史重建共享至多4份已核验
不可变输入；完整快照合同参与键，快照查找仍逐次检查known-time，下一请求重新检查
归档损坏/缺失。`research_observations.py`只传递这一局部读取器；
`research_publication.py`将原有解压、JSON、Decimal及完整哈希核验整体移入线程。
无跨请求缓存、后台保活任务、抓源、写库、计算公式或数据库结构变更。

应用只改上述3份Python；新增`test_research_input_scope.py`，覆盖完整输出逐字节一致、
请求隔离、同ID异合同、损坏/恢复、known-time、并发复用、取消、线程及4份容量边界。
工程政策写入`engineering-guidelines.md`。本批无前端文件变化，技术/形态内容源码与
上一批身份保持；1555份维护源码在回归前冻结，最终漂移0。

同一真实输入/固定截止的2次cProfile样本中，观察读取核验6→2次，墙钟中位数
1737→1398ms（下降19.53%），进程CPU中位数1703→1336ms（下降21.56%）。
样本含分析器开销，不能推广为全站延迟承诺。概览、图表、观察共6份JSON前后字节
完全一致；内置Python 3.11.15读取也与这6份基线一致。四个并发HTTP观察读取均保持
原结果，耗时2.67–3.54秒；22次同期健康请求中位66ms、最大308ms，仍有后续CPU工作。
并发读取前后事实/快照/outbox行数相同。

相关223模块2725项pytest通过、0失败/跳过（包含新增10项，不重复计数）；
总览/研究2冷启动、2 SPA通过，0慢切页/页面异常。全维护和改动范围Ruff均0，
4份Python格式通过；3.14与内置3.11编译、应用导入及OpenAPI smoke通过。
本轮为研究读取依赖范围回归，未运行全量pytest/远程CI；内置3.11没有运行pytest。
Browser插件不可用，使用仓库Playwright和自有隔离实例，主视口2560×1440。

真实缓存fullPage中首页约0.52秒可读、研究主图约0.86秒出现；完整辅助读取仍需
13.86秒，原测量14.36秒。失败刷新任务触发另一次工作台及详情读取仍存在，不能
把服务层改善称为整页问题已解决。下一轮优先核对该重复读取与观察截止的绑定，
在保留来源可用态变化和时间合同的前提下减少请求，再评估剩余指标上下文CPU开销。

精简库约1.28MB，只按范围复制8份已发布日线/4H及对应归档、最新宏观观测与日历；
主库9.37GB大小/修改时间未变。归档价格仍为10月26日旧证据，缺口明确保留。
独立公开源探测：FRED direct/proxy均200；OKX proxy为200/code0，direct连接超时。
OKX返回中的形成中K线仅作连通性样本，未用于闭合日K表现或写入应用。
这不是实时采集/预热链路全量认证。

当前新进程日志无SQLite锁、ASGI未处理或未取回任务异常；研究回归保留1条Windows
10054关闭回调和已捕获ETF来源失败，未宣称日志完全无异常。自有实例、临时库及
侧文件已回收，未操作用户实例或另一个项目。两次未完成的并发探测保留，第二次
定位为探测脚本按GBK读取UTF-8基线，指定编码后第三次通过，未修改应用规避断言。

证据位于`E:/Personal/Research/Crypto Investing System QA/loading-perf-20261028/`，
以`acceptance.json`为索引；当前源码与既有视觉增量共同保留，V2.6/2.6.0及便携包
保持原状，未创建commit/PR。持续优化总目标仍为active，本批不视为整个终端完成。

## 九页微明度与稳定数字（2026-10-28）

用户确认采用“克制轻化”：监控、研究、扫描、衍生品、日历、事件、黄金、ETF和百科沿用
现有浅色语义色。深化方案是先以背景微差与间距组织面板，再稳定读数槽位和更新节点，
最后按真实渲染核验字体、跨位变化及原有交互。普通标签使用500，不机械地全站减40；
关键数字、标题、按钮和方向状态保持。当前没有新增暗色主题或逐字模糊动效的必要。

应用只改4份：`editorial.css`显式九页白名单、透明装饰边但保留几何、减弱嵌套表面、
普通标签权重及等宽数字；`monitoringHome.js`分离数值/单位/时钟；`research/chart.js`
复用K线读数字段节点；`ashare_etf.js`为两个卡片价格标记独立数值槽。价格至少12ch、
百分比至少8ch，长值扩容或折行；原有精度、零值、缺项、数据口径和请求流程保持。
日历/ETF数值列右对齐，表格行线、输入边界、语义方向与焦点可见性保留。

新增`test_reading_numeric_stability_browser.py`覆盖首页跨千位、负值、零值和缺失值，
研究读数快速键盘切换的邻项位置、DOM/Canvas身份、焦点及无额外图表请求。更新三份
既有测试：`test_design_handbook_alignment.py`与前轮已删除的重复页标题对齐；
`test_macro_calendar_table_alignment.py`明确默认居中/数值列覆盖；
`test_reference_density_browser.py`增加真实计算样式断言。未放宽既有图表尺寸门槛。

相关47模块438项通过；日历两份测试调整后另复检8项通过，是同范围增量、不是446个
独立用例。9页冷启动/9 SPA、5组压力通过；2560×1440与1280×800的18组fullPage及
研究2560×1600留证。最后仅修正BTC时钟的CSS选择器，另补衍生品/事件两种宽度4组
实图与字体测量；9页实际字体中数字1/8宽度相等。全维护及改动范围Ruff均0，4份Python
格式/编译与3份JS语法通过。1553份维护源码身份冻结，最终漂移检查另记在验收文件。

技术/形态10份源码哈希、图表/内容几何和内容截图像素前后完全一致。页面CSS无共享
导航或加载行为变更；本轮未跑全量pytest、远程CI、上游direct/proxy或重建便携包。
Browser插件本轮不可用，使用仓库Playwright与自有隔离实例、精简数据库和合成fixture，
不将截图视作实时来源认证。日志无SQLite锁/ASGI未处理/未取回任务异常，已捕获ETF
来源失败与Windows关闭回调保留，未宣称日志完全无异常。自有进程及临时库回收，
未操作用户实例或另一项目进程。

证据在`E:/Personal/Research/Crypto Investing System QA/surface-numeric-20261028/`，
以`acceptance.json`为索引，失败轮次原样保留。设计政策写入[设计手册](design-guidelines.md)。
持续优化目标仍有效；后续真实来源质量与桌面性能需独立留证，本轮不恢复账户或复盘流程。

## 六页阅读密度优化（2026-10-28）

按用户要求将“让布局解释”推广至衍生品、市场事件、宏观日历、知识百科、黄金和ETF。
六份页面模块分别为`btc_derivatives.js`、`market_events.js`、`macro_calendar.js`、
`knowledge.js`、`gold_v5.js`、`ashare_etf.js`，样式仅在`editorial.css`各自页面作用域内调整。
深化设计写入[设计手册](design-guidelines.md)首节；接口、引擎、规则和数据库结构保持。

衍生品去除装饰标题/分类标签及重复卡片表面，图表和筛选保留。新闻省略与标题相同的
摘要，空态自然收缩。日历用待发布/全部记录切换替代统计大卡，原历史值、零值、月历与
来源链接保留；历史深链接自动展开所需记录，日期精度事件不补时刻。百科直接呈现搜索与
目录，数量紧邻搜索，章节采用轻量箭头，正文、可访问名称和原跳转保留。

黄金参数/来源默认收起，刷新及保存后保持开合，重新进入恢复收起；快照时间仍在刷新旁。
ETF摘要只保留一份，概览/执行明细复用原DOM，切换不新建本页请求，输入重算后保持焦点
与视图；行情时钟、模拟/回放口径及缺口保持，空历史占位收缩，来源详情按需展开。

最终`related-final-v2`为342项通过、0失败/跳过；6页冷启动/6 SPA、3组压力通过，黄金
时间行修正后另补1页冷启动/SPA通过。全维护及改动范围Ruff、4份Python格式/编译和6份
JS语法通过。1597份源码冻结且检查后漂移0；技术/形态10份源码身份、几何及内容像素
前后相同。此为局部增量验收，本轮未重新执行全量pytest或上游连通性测试。
最终仅另清理市场事件模块两处原有空白行尾，非空白字节保持，JS语法复检通过并更新冻结。

Browser优先人工核对六页交互，2560×1440及1280×800 fullPage证据与独立fixture验证
存于`E:/Personal/Research/Crypto Investing System QA/terminal-density-20261028/`，结论为
`acceptance.json`，身份为`source-final.json`。合成数据和隔离种子缓存不冒充实时市场输入。
四轮失败原样保留并已逐项映射到最终通过用例：隐藏面板采样、角色/空闲预取计数、
衍生品标签旧断言及黄金1280宽度高度回归；后者修复布局，600px门槛未放宽。
新日志无SQLite锁/ASGI未处理/未取回任务异常；Windows关闭回调与已捕获ETF来源失败
保留。全部自有实例、临时库和Browser标签回收，视口恢复，另一项目及用户实例未操作。

## 当前接手指令：只做交易机会终端（2026-10-26用户澄清）

用户明确只需要在系统查看交易机会，不需要账户依赖或交易/数据复盘。当前范围以
[工程规范](engineering-guidelines.md#当前产品范围2026-10-26用户澄清)和
[执行计划首节](upgrade-maintenance-execution-20261022.md)为准。

停止下文原M6的覆盖/钱包/资产负债/PnL/归因及管理复盘UI待办，不恢复账户开发。
历史诊断与实验报告不再作为交付必需项；已有代码、事实和测试保持，本次仅收窄文档范围，
未删除功能、迁移用户库或重启用户实例。来源正确性、版本身份、内部可追溯和相关工程测试
继续执行，用户看机会不以留档/复盘为前提。

当前已按用户确认的宏观先行方案完成源码实现与本地验收：先读宏观，再进入资产图表、
主要矛盾、触发/失效与退出缺口，查看机会无需管理或留档流程。最终逐项核对见
`reports/macro-first-final-20261026/plan-scope-audit-20261028.json`，当前约定范围无必需待办。
交付为源码，未重建私人便携包、运行远程CI或启动用户实例；旧数据与来源缺口保持明确。
下文“原目标”“下一步”和“整体未完成”均是本次范围澄清前的历史检查点，不能自动
恢复为当前待办。历史全量基线与当前增量验证继续分开记录。

## 宏观先行首页与工作台精简（2026-10-26）

本批实现已确认的阅读顺序：宏观环境 → 市场表现 → 具体标的 → 交易条件。
根地址与启动入口落到监控总览；导航依次保留总览、研究、机会扫描、技术、结构与
BTC衍生品，新闻/宏观日历归入市场事件，黄金/ETF/百科归入默认折叠的配置与参考。
旧地址、参考页功能和两个成熟页面的内容、图表及请求流程保持。

首页只读取宏观概览、官方日历与四资产已发布OKX现货日线。五组关键宏观数据明确
展示缺项和各自观测时间，原分层解释仅作为宏观背景；总分、跨模块投票及交易许可
不再出现在首页。三类请求独立完成和降级，旧观测先显示，宏观任务跟踪可取消，
完成后绕过客户端缓存重读。首页不空闲预取全站，也不请求综合监控或技术/形态/策略。
新增`GET /api/v1/research/market-overview`只读核验过的发布与原归档，以Decimal/精确
分数计算最近已闭合UTC日K开收盘变化；不抓源、写库或创建研究刷新任务。

研究页保持图表、市场/周期、EMA/VEGAS、结构、斐波那契和参与度交互。合同/实验/
历史诊断/判断留档/原文核验控制器退出正常初始化，历史模块和API仍保留。数据详情
集中默认收起，全球宏观面板通过返回总览进入。机会扫描保留原地址和引擎，以矩阵/
列表切换取代并排重复展示；切换及快捷命令只改变视图。衍生品核验详情默认收起，
新闻逐条冻结操作退出界面，已存状态不改写。规则、账户模块和数据库结构不变。

2026-10-28本批收尾：恢复时应用源码与暂停冻结一致；随后只在`monitoringHome.js`
补齐首次资产读取失败仍保留四个研究入口、排期核验时间与事件举行时间分开展示。
不使用刷新时钟补造观测时间；无来源核验时钟明确说明未提供。
研究加载测试按`role=status`区分周期状态与退出缺口；背景/日历测试固定各自观测截止；
SPA验证工具只点击侧栏导航，避免将正文四资产入口误认成重复导航。原断言和冻结规则保持。

最终证据根为`reports/macro-first-final-20261026/`，结论见`acceptance-final-20261028.json`；
1596文件身份见`freeze-accepted-20261028.json`。相对暂停仅1份应用JS和5份测试/验证工具
变化，技术/形态保护文件哈希全部保持。验收采用工程规范允许的全量基线＋局部增量，
没有把首次失败改写为单次同版全量通过，也不把用户中断的旧`all-gates-v2`计作通过。

| 验证范围 | 实际结果与证据 |
| --- | --- |
| 全量pytest基线 | `resume-final-all-20261028`：7429通过、6失败、3可选跳过，47分09秒 |
| 6项失败修正 | FOMC当天应用正确优先事件，旧测试预设普通ETF/未来排期；只固定测试截止，`resume-calendar-increment-20261028`的两模块9项通过 |
| 研究加载 | `resume-loading-20261028`：7项通过，保留价格、动画、独立加载与canvas身份断言 |
| 最终首页/接口/验证工具 | `resume-home-final-20261028`：27项通过，包含首次全失败仍进入ETH SPOT日线 |
| 全站浏览器 | `resume-browser-final-20261028`：12冷启动、11 SPA、8压力通过，0失败/慢切页 |
| 最终首页显示增量 | `resume-home-browser-final-20261028`：总览/研究2冷启动、2 SPA、首页1压力通过 |
| 静态与内置运行时 | 全维护Ruff 0；19关键Python格式通过；148 JS基线语法＋最终首页语法通过；3.14编译/import通过；内置3.11.15编译1394文件、导入/OpenAPI/缺快照smoke通过 |

上述6个失败节点已与9项补测JUnit逐一核对，未解决失败为0。3项跳过为可选pandas_ta/
TA-Lib对照，非后端缺失跳过。全仓格式审计仍有220份历史欠账，未混入本批重写；
内置3.11未执行全量pytest，远程CI未运行，不冒称其已通过。

`real-cache-final-20261028/`保存当前真实缓存纵向读回及2560×1440/1600 fullPage截图。
精简库仅约1.22MiB，复制11品种、56宏观定义、55最新观测、108日历节点和8份已发布
SPOT日线/4H快照及其归档，不复制完整9GB历史库。四资产摘要读取前后事实/快照表
行数相同，原库大小与修改时间不变。实际资产发布时点为10月26日，当前明确显示旧证据；
CPI、DXY、黄金缺口保留，不冒充10月28日实时来源。Browser插件不可用，使用项目Playwright。

当前固定fixture保护页截图另存`protected-resume-20261028/`。原C盘改前/改后截图已
不可用，历史零像素差结论仅作此前检查记录，不宣称已恢复遗失的改前截图。
新日志无SQLite锁、ASGI未处理异常或未取回任务异常；Windows连接关闭回调及既有行情/
ETF来源超时原样保留，详见验收JSON，不能把fixture通过当成外部来源当前全部可用。
全部自有实例/临时库已回收，8061/8063–8067端口释放；未操作另一项目进程，未重启用户服务。
本批实现与本地验收收尾，V2.6/2.6.0保持，私人便携包未重建，未创建commit或PR。

2026-10-28阅读密度增量：按用户“让布局解释”的要求，首页删除英文眉题、阅读顺序/
功能说明段、重复卡片行动提示与健康成功横幅；四资产共用一条来源/日K口径说明。
研究页删除工具栏阅读说明，控件保持右对齐；扫描页把视图切换合入工具栏，去掉重复
标题/眉题和“点击查看”提示，保留合约策略身份及执行周期。样式限定研究/扫描作用域。
当前增量未改API、请求、价格/交易规则或技术/形态源码；设计原则写入设计手册。
原页面检查依赖装饰页脚、扫描泛化说明的两处采样已改为真实分组和15个可用态单元+
显式状态检查，不通过补回冗余文案使门禁通过。旧失败记录保留，修正后相关回归、
79个不同用例通过，三页冷启动/SPA和两组扫描压力场景通过。证据为`copy-simplification-*20261028`各目录及
`copy-simplification-accepted-20261028.json`，与上面的全量基线分开记录；整体终端目标保持active。

2026-10-28排期阅读校正：核对API按时间倒序返回后，发现首页只按`local_date`排序会
保留同日倒序，常规事件也可能占满五项。修复为按现有high/critical等级筛选，
明确时刻按UTC排序；日期精度条目同日置后，不补时刻、不改原排期。完整日历、
交易算法及历史事实不变；日期格式器每次投影只构建一次，避免排序中反复初始化。
两条新回归修前均失败，修后覆盖跨UTC日、夏令时重复小时、日期精度和常规事件挤占。
证据为`event-order-before-20261028`、`event-order-after-20261028`和
`event-order-browser-20261028`：17项相关测试、两页冷启动/SPA及首页压力通过，
静态检查通过，自有实例/临时库已回收；按局部增量留证，整体目标仍保持active。

2026-10-28最终交互验收：研究页资产、产品、周期切换同步当前地址，保留其他查询参数、
锚点和history state；刷新及监控页返回不会悄悄恢复旧范围，控件切换不增加页面历史。
渲染区域保存已输出模板，并对浏览器规范化后的HTML比较，避免每次轮询替换相同控件；
手动展开后的节点身份、键盘焦点和已有canvas保持，真实证据变化仍正常更新。
应用只改`source/app/static/pages/research.js`，新增回归位于`test_research_browser.py`与
`test_research_loading_browser.py`；相对上一冻结的1596文件，仅此三份源码变化。

两条新回归修前均失败；首轮只缓存模板后仍有一项节点身份失败，归一化修复后45项相关
通过，随后48个研究浏览器模块的192项全部通过（两组范围重叠，不相加）。研究/总览
两页冷启动及SPA通过；全维护Ruff、两份Python格式/编译、研究JS语法通过。
当前固定fixture与保留的`protected-resume-20261028`逐像素/几何比较，技术/形态均无差异，
十份保护源码哈希保持；不将此比较冒充已遗失的原C盘改前截图。

本轮Browser插件已可用并优先用于真实精简缓存人工检查，确认4H选择经刷新保持、数据
详情开合和原时钟显示；2560×1440/1600 fullPage存于`audit-live-final-20261028/`。其数据
仍为10月26日原发布，不是当前上游连通性证明；最终截图在自有后端停止后保留已绘图表。
此前插件不可用时的Playwright记录保持原口径。新日志无SQLite锁/ASGI未处理/未取回任务
异常；5条Windows关闭回调和既有行情/ETF来源失败保留，不宣称全部日志或来源正常。

最终增量见`research-context-accepted-20261028.json`，源码冻结见
`freeze-research-context-20261028.json`；全量仍采用前述基线＋局部增量，未新跑同版全量。
全部自有实例和精简库回收，8061/8063/8065/8066端口释放，另一项目与用户实例未操作。
按当前产品边界逐项审计后，本轮研究终端升级收尾；历史active检查点不恢复已取消范围。

旧复合监控、留档及核验组件使用明确的测试专用
挂载器保留兼容性回归，不能以这些测试代替新首页和正常研究路径的实际验收。
下文M6与旧推进安排为历史，不恢复为当前任务。

## 本session收敛：历史时点未结款已接Source；双版执行回归各1337通过

用户要求收敛session并换新会话：本批停止新增功能，已收取原执行回归终态并回收测试运行时。
本session已停止新增工作；暂停工具两次均返回内部事务错误，get_goal最后读回仍为active。
目标未完成，不能宣称已暂停成功；新session依照本交接恢复推进。
未创建commit或PR；现有大量已修改/未跟踪源码继续保留，换会话不得reset或清理这些文件。
原目标“给出深化的执行计划并执行，直到完成该系统的升级优化”保持未完成，未改成局部成功。
上一goal turn复核既有衍生品控件与36项检查，没有重复实现；本turn为实际progress：历史点
期初款项/新平仓款项消费者和独立旧实现对照已落到正式Source。

本批6份Python：app/services/execution_opening_claims_point.py、execution_pending_claims_point.py、
execution_close_settlements.py，以及tests/test_execution_opening_claims_point.py、
test_execution_pending_claims_point.py、execution_close_settlements_v2_oracle.py。
新增的两个point消费者只接核验过的server-owned完整捕获，保留原选择fact/hash/known_at与
完整窗口，内部视图才截止valuation_at；不会伪造变短的PublishedReportInput。期初旧款与
本期新平仓池分别核对，多次支付共用预算；未来重复/超额/错误映射不抹掉可知的早期点。
现货base/quote腿在同一原选择内一起核验，引用按索引读取，不为每笔现金扫描全部fills。
gross待收/待付不被净额0抹去；实际99=应结100+费用-1只算一笔现金，反向来源量子尾差
不冒充欠款。未知或未完成的点保留问题与诊断，不输出完整native_totals。

原完整窗口结算消费者抽出共用经济trace/pool函数，版本v2及原输出不变；抽取前源码原字节
作为独立oracle，SHA e5cfdf415f6dc4b7e02d475bd4b05a447679324b790e94339c1474ab52d379ae。
新历史点调用共同数学核心，不维护另一套PnL。新输出声明独立formula与derived ratio v2，
source_validation仍为importer_asserted，不把数据库读完当交易所认证或来源覆盖。

最终1593资源完整清单/哈希漂移0，相对此前1588增量6文件、相对1579完整基线16文件。
6份Ruff/格式/双版编译通过，全维护Ruff0；开发3.14与便携3.11执行账本各1337通过，
均明确exit0、runtime_removed=true，便携依赖未安装/修改。147项受影响模块的前序通过记录
保留；最后添加wire身份后已由两版全执行回归覆盖，不以较早通过冒充最终字节。
最终证据proof-m6-pending-point-source-increment-v1-20261026.json，静态/清单m6-pending-point-source-*-v1.json。
这是增量，不是当前1593的同版全仓；最近完整基线仍为1579/7256+3既有可选skip，
12冷启/11SPA/8压力。新批未改前端/路由/数据库结构，未再起全站门禁或后台worker。

先前失败留在仓库外：opening-point-unit-v1为测试helper重复kwargs，v2为把原计划顺序
身份误当无序；pending-point-unit-v2为测试把tuple当list追加，后续修正和最终回归通过。
没有删除失败证据，没有复制主库、迁移用户库、重启用户实例、读取财务原件/密钥或重建私人包。
已有SOURCE_REPORTED_EQUITY报告独立保持，研究/扫描仍不接实时账户、建议配置上限20%。

新session下一步：接起止点范围/来源覆盖和钱包投影。复用execution_basis_coverage.py的
独立分源区间联合，覆盖从真实wallet/position/claim锚点起，不从首末事件推断；实际未声明
币种/spec仍须报内部范围缺口。旧preflight只接v1，不能直接把v2塞进去或伪造旧发布事实；
如复用局部语义核对须显式内部投影并保留原声明身份。钱包事实已含现金不能再加realized；
现货只估值实际钱包一次，手续费处置用于库存核对。SEPARATE负债在旧钱包时点声明，
不能把旧借款无协议地沿用至期末；逐日VM/reset与未知源协议不猜。再接独立marks/Rational
FX、外部流量、资产负债/期间PnL/归因、冻结重建报告和管理复盘UI。
大历史经济流式处理、M4 family/OOS、M5有依据的来源覆盖、正常预热、私人交付与最终
逐项审计仍保留原范围。不要重启已结束的旧完整门禁，也不要再重复实现已完成的衍生品布局。

## 最新progress：完整读取与Rational FX已接正式Source，双版执行1268＋最终协议49

上一goal turn为progress：收取7256完整基线终态，并实际修复大分数hash失败。本次核实
无旧m6验证进程在运行，随后将读取候选与Rational FX接入正式代码，不再停留仓库外。
当前资源1588份，较1579完整基线变化11份Python；完整清单
m6-capture-rational-source-checkpoint-v1.json，静态证据source-static-v1.json。
11份Ruff/格式/双版编译、全维护Ruff0。没有新增JS或页面改动，也未重跑整站门禁。

正式schemas/execution_capture.py定义引用计划、强类型header/chunk/seal及server-owned
CompleteExecutionCapture；services/execution_capture_reader.py实际SQLite BEGIN读快照
捕获四表fence及全部根/规格，再释放事务后seek分页。上下文小批与字节预算、原锚点
前缀、所有现金类型/未列实际品种保留；读路径无DDL、写入、抓源或客户端流水前缀。
capture()只允许完整封印且在当前物化预算100000内返回对象；较大stream可读，但不能
把物化前缀冒充可计算的完整账户。取消、错摘要、错顺序、seal后多包或预算超出均拒绝。

services/execution_capture_integrity.py在金融消费前重查header版本/摘要、记录类型/范围/
经济身份/顺序/hash、精确计数、最终digest和字节数，source_coverage_verified始终false。
封印只证明固定数据库边界内读完，不能当交易所完整性、权益、期间PnL或交易许可。
固定协议号的最后守卫在1268套件启动后补入，最终49项已双版重跑，不能把旧1268称最终
字节完全相同的一次全套运行。相关结果有重叠，不相加为独立总数。

正式domain/execution/fx.py新增RationalNativeAmount/convert_native_ratios，旧有限Decimal
接口与新分数共享转换循环，原类型身份、具名签名、v1公式/metadata和冻结旧报告保持。
1/3乘明确FX3严格为1；新模式explicit-direct-rational-fx-v1不从50位展示反算。旧源码原
字节保存在tests/execution_fx_v1_oracle.py，SHAa0e41c...bc865有测试守卫；独立oracle
构造旧类型后比较所有字段，避免把刚替换的canonical函数当独立旧实现。旧oracle未改。

开发/原生全部execution专项各1268通过（exec90173/22581均明确exit0），最终协议
49项分别开发/原生通过（exec4098/81509均exit0）；runtime_removed=true，便携Python
未安装/修改依赖。190项综合、初期60/136增量同样保留。读取只使用实际空SQL fixture，
含205引用、真实WAL并发、完整源码经济结算消费者、经济hash损坏/取消/超预算等实例。
最终proof-m6-capture-rational-source-increment-v1-20261026.json，不把旧7256全量挪到
当前1588；大财务批次尚需重建消费方稳定后统一完整验收，原目标仍active。

注意：外部m6-capture-reader-stage-v1和m6-rational-fx-stage-v1是历史候选，其Source依赖
现已变化；后续应使用正式Source测试与冻结旧FX oracle，不能再用旧候选Source对照充当
当前独立实现。当前没有新增公开重建REST、不可变重建报告或管理/复盘UI；没有迁移用户
库、重启用户实例、读取密钥/财务原件/ paid API 或重建私人包。研究/扫描不增加账户依赖。

下一可执行阶段：使用封印捕获分别核验起止点的范围/覆盖、钱包与持仓/待结款，应用独立
时点marks/FX与事件时点外部流量，再生成期间结果。尤其当前opening/close结算消费者
只接受选择完整窗口，不能把一份已发布selection改短并伪装成原PublishedReportInput来
算期初；应增加显式、版本化的valuation_at内部投影视图，保留原fact/hash/known_at与
完整选择范围，只投影实际截至该时点的组/款项。未来坏输入不能抹掉可独立成立的期初值。
大历史流式经济求值、共享现货库存/手续费、借贷/逐日结算未支持模式、报告/UI及M4/M5/
普通预热/私人交付/最终原范围审计仍待完成，不能把完整读取或FX接线称最终账户完成。

## 最新终态与后续增量：7256全量基线通过；大分数真实失败已修正，双版119

上一goal turn为progress，实际实现固定边界读取候选并完成双版30；本goal turn继续原
quality进程并确认**exec7428明确exit0，不再活跃**。quality-final-v1终态7256passed/
3既有可选skip，JUnit7259tests/0errors/0failures/3skips，2445.69秒。1579份完整文件
清单/内容实查一致、无新增/缺失/漂移，151静态步骤通过（lint/compile/import/147JS/
pytest）。browser-v1为12冷启/11SPA/8压力通过。helper62332、backend65876、pytest66736
及browser进程均消失，8046/8052无监听，summary.runtime_removed=true。
当次质量日志锁/ASGI/未取回任务异常0；Windows关闭回调出现次数88，浏览器独立13，
全部留存，不称日志全净。最终proof-m6-boundary-economic-canonical-final-v1-20261026.json。

等待期间完成精确有理数FX隔离候选，旧有限Decimal与新Rational共用转换循环，保留
UTC/陈旧度/首次已知/明确稳定币汇率要求；1/3原币乘3严格为1，不经显示文本反算。
又实际复现合法1000层反向合约的当前Source失败：精确理论额分母52105bits，最终结果
hash在Python 4300位整数转字符串限制处异常。负证据m6-current-source-inverse-wire-gap-v1.json
保留，不能因既有全量绿灯就说覆盖了此路径。源净值分支只接有限Decimal，本例属于
新内部经济结算派生结果，不能据此否认已知来源净值或把失败归为市场风险。

终态基线确认后，**已实际修改Source三份文件**：新增schemas/execution_derived_values.py、
修改services/execution_close_settlements.py及新增tests/test_execution_derived_values.py。
新派生结果协议derived-exact-ratio-json-v2允许有界65536字符的精确整数文本，使用
Decimal的精确整数桥接，不修改sys整数安全策略。旧报告1024字符协议保持。真实可处理的
大分数仍支持，不用旧展示上限无故拒绝；只有真正超新预算才明确中止。经济结算输出版本
升至source-economic-close-settlement-match-v2，并在hash中绑定新编码版本，不改原事实/
选择/迁移或已发布SOURCE_REPORTED_EQUITY报告。原理论分数与舍入经济额都保留。

实际Source正例不使用monkeypatch：同1000层案例现支持15686字符分母、66320字节结果，
exact整数往返一致、Source版本v2、量子后经济额仍为0，global policy不变。证据
proof-m6-wide-ratio-source-increment-v1-20261026.json。开发m6-wide-ratio-source-unit-v1
119通过，native-v1同119通过（exec5302/94827均明确exit0，runtime_removed=true）；
三份Ruff/格式/双编译及全维护Ruff0。当前1581份资源，较1579完整基线仅此三文件变化。
**不能把旧7256写成当前1581同版全量**；后续reader/精确FX稳定整批再统一跑完整门禁。

FX候选m6-rational-fx-stage-v1共有8份Python，开发unit-v8/原生native-v4各87通过；
包含独立Source旧FX对照、原维护测试运行候选循环、循环小数/缺FX/负数边界、1024旧
协议预算、新宽协议、真实Source失败的运行时方案验证。unit-v6收集ERROR源于pytest
自动给超长整数参数转字符串，后改显式case ID，未关闭安全限制；原错误保留。87只代表
当时1579依赖的隔离候选，FX尚未改正式domain/fx.py。Source正例另以119项证明实际修正。

下一步：复用已双版30验证的reader候选接入固定边界不可变捕获；再合并精确Rational FX
时保留原FX独立oracle和v1输出，不能把候选Source对照悄悄变同实现自比。仍需完整覆盖/
共享现货库存/钱包核对、资产负债/期间/归因、管理复盘UI；大历史流式经济求值仍受原内核
100000界限，不能用分页读取完成冒充计算完成。M4/M5、正常预热、私人交付和原目标
最终逐项审计保持；V2.6/2.6.0未变，用户数据库/实例/原件/密钥均未操作，目标仍active。

## 本次后续progress：固定边界流式读取候选双版30，Source冻结不动

上一goal turn为progress：实际接入v2输入、经济关闭/期初claim消费者和对应测试，并启动
一次稳定财务整批quality。当前继续同一**exec7428**，CIM再次确认helper62332、
backend65876、pytest66736仍活跃；不是新的full run，不能仅因沉默重启。当前pytest
输出持续推进，最近观察57%，无FAIL；终态、JUnit与回收尚待检查。Source1579完整清单
仍无新增/缺失/hash漂移。browser68152此前已exit0且实例回收，不再当作活跃句柄。

等待期间在仓库外m6-capture-reader-stage-v1实现四份Python候选（contracts/reader/
conftest/test_reader），不是改动当前验收代码。采用单个真实SQLite读快照固定四表序列
上界与全部上下文，再关闭事务，按seek分页读取实际FILLS/CASH；每次yield前释放session。
WAL并发写可继续，同一known_at晚到事实不混入旧读取，无sequence的SpecificationFact
也受真实BEGIN快照保护。原钱包/position/claim锚点的历史前缀被保留，不从期间起点误删。

计划只接受引用/时钟，不允许客户端上传fill/cash前缀、fence、PnL或read_complete。
所有资金类型与账户实际未列品种都被读取，不能用所选声明偷偷过滤缺项。上下文8条小批
读取并累计字节预算（SQL绑定上限200不是每批必须200）；流水分页有记录/字节预算。
预算超出、取消或损坏不会发出CaptureSeal，异常保留已读计数、序列及未读fence。
仅最终seal表示数据库边界内读取完成，source_coverage_verified始终false，不能当交易所
数据完整、经济核验通过、权益/PnL已算出或超原计算预算的流式财务引擎。

开发m6-capture-reader-stage-unit-v3为30通过/0失败，原生m6-capture-reader-stage-native-v2
同为30通过；exec65766/95180均已明确exit0，runtime_removed=true。早期24/27增量留存，
最终四份Ruff0、格式与双版编译通过，proof-v1.json封存四份SHA及依赖1579清单SHA。
包含205上下文引用/缺末条整体拒绝、真实WAL插入竞争、逐页digest不随page size改变、
预算/取消回收、故意损坏仅测试库现金、低Decimal context，以及实际捕获输入驱动正式
source-economic结算消费者的全链路。无用户数据库/实例/密钥/财务原件操作，未装包。

下一步先收取7428完整终态并核对当次日志、清单和实例回收，再接此reader与不可变捕获。
还需大历史流式经济求值（现内核100000上限仍整次拒绝而非截前缀）、覆盖/共享现货库存/
钱包核对、资产负债/期间/归因报告及管理复盘UI；M4/M5、正常预热和私人交付原范围保留。
30项隔离候选不是正式reader/REST交付，更不能替代当前同版quality终态或整体完成审计。

## 最新进行中：v2边界与来源经济结算已接Source，1579份同版完整质量运行中

本goal turn为progress：核实上一轮api/delivery测试已终止为2失败/163通过并回收；修正
OpenAPI输入/输出schema后缀及测试请求UTC序列化，两项均为测试问题，原失败留档。
随后实际接入共同逐笔重放、来源成本法/舍入、期初claim消费者和新关闭结算池，不仅登记DTO。

冻结：仓库外m6-boundary-economic-source-freeze-v1.json，1579份文件，较旧1562基线
变化26份（25Python+1独立旧JSON oracle），无删除。25份改动Ruff/格式、双版编译通过；
全维护Ruff0。旧positions源码SHA1c728d...5564原字节保存在测试oracle，v1输入7例JSON/
hash/金额路径独立金样不重生成。boundary-contract/journal/API/delivery及财务反例均留证。

执行专项开发/原生各1178通过；两批启动后仅追加了capture排序稳定性的局部代码/断言，
最终冻结版77项受影响测试已再分别开发/原生通过，不能把之前1178称最终冻结同版全量。
165项API/delivery、286项关闭/旧持仓/库存/舍入、136项期初消费者、112项组合消费者为
各自增量证据，有重叠不能相加冒充独立总数。中间失败包含两个测试合同错误、测试构造的
无限循环小数不能写NUMERIC(38,18)及lint/import修正，均保留原记录，不删除失败日志。

**完整质量exec session7428，output m6-boundary-economic-quality-final-v1，自有8046。**
quality/helper62332、backend65876、pytest66736已重新CIM确认仍活跃（PID是观察时值，
后续须重新核实）。quality已完成lint/compile/import/147JS语法，pytest继续有进展。
**浏览器exec session68152已write_stdin明确exit0**，browser-v1的12冷启/11SPA/8压力
通过，summary.runtime_removed=true；helper65804/backend60208已消失，不再轮询为live。
不能仅因读取超时/沉默重启quality，不能
借用户8002，最终检查退出码、JUnit/summary、源码完整清单、当次日志及实例/精简库回收。
当前尚无本批完整门禁终态，不将旧7027全量充当本批验收。

最新pending proof：proof-m6-boundary-economic-pending-v1-20261026.json，1579文件无漂移；
当次quality日志锁/ASGI/未取回任务异常0，Windows关闭回调暂计3条；browser独立13条，
原样留存不称完全无日志异常。最终quality日志计数及清理须在终态后再更新。用户8002不动。

新输入复用原5表/10触发器，不改资源SHA；四条原REST/OpenAPI支持显式v2。来源经济
成本法由声明选择，不从会计FIFO推断。逐次舍入保留理论额/调整/经济额；源量子1e-8的
1/3关闭支付0.33333333后待结为0。prefix hash/首次已知包含前序依赖，未来/晚知输入
不会改旧截止结果。期初100到账40余60；正负gross不因净额0消失；原净99/费用-1只
解释同一现金。多选择共用预算，同现金两分类/重叠关闭池不能重复领取。正负关闭池必须
分gross组成，零净池不能伪报全部结清。实际SQLjournal全链路反例通过，无用户库操作。

目前新消费者为内部服务，尚未新增公开重建预览/reader、完整资产负债报告或管理UI。
下一步固定全历史边界reader、覆盖/共享现货库存/钱包核对、起止重建与事件FX、归因及
冻结报告/管理复盘UI。M4样本外/净收益、M5缺来源、普通预热、私人交付及逐项最终审计
仍保持原目标；V2.6/2.6.0不变，未迁移用户DB/重启用户进程/读取密钥或重建私人包。

## 上一整批终态：正式报告7027通过；后续候选双版87（现已进入新源码批次）

本goal turn为progress：确认原完整质量终态并清点代码/日志/回收，同时实现下一批合同候选。
**exec session35470已write_stdin确认exit0，不再活跃**；完整quality-final-v1为7027passed/
3既有可选skip/0failure，JUnit7030tests/0errors/0failures/3skips，耗时2399.06秒。
lint/compile/import/147JS均通过，151步骤全部完成。browser-v1仍为12cold/11SPA/8stress通过。
1562份冻结资源完整清单及hash实查一致、无新增/缺失/漂移，21份双版编译/格式及Ruff0。
正式最终proof为仓库外proof-m6-equity-publication-canonical-final-v1-20261026.json，
原pending-v1保留其原时点。旧949专项不是本轮全量的替代，而是补充。

质量及浏览器summary均runtime_removed=true；helper67484、backend64288、pytest54684已消失，
8046/8052无监听，明确检查计数均0。不再轮询/重启35470。新质量日志锁/ASGI/未取回任务
异常0，Windows连接关闭回调91条；浏览器独立9条，分别保留，不称日志完全无异常。
三个skip只涉及缺少TA-Lib/pandas_ta可选对照。fixture门禁不证明当前公开源或用户实库已升级。

下一批仓库外m6-boundary-contract-stage-v1含boundary_contracts.py、source_rounding.py及
两份测试，四文件Ruff/格式/双版编译通过，开发unit-v2及native-v1各87通过，proof-v1封存。
v1为53通过。嵌套callable discriminator保留旧无version声明/选择的原JSON和哈希/金额路径，
v2才要求显式version。四个持久化kind/原DDL无需改；旧预算消费者面对v2明确拒绝，不能
静默丢掉新增字段。正式parser/引用检查/预算与claim消费者/便携能力版本仍未接Source。

新v2声明包含gross期初close-claim、显式完整性、来源经济基准/position basis引用；新v2
selection用typed claim_mappings细化原OTHER分配，保留原金额/目的，不新增现金或借用
NON_TRADING伪装。映射必须落在已有OTHER allocation，且同选择只允许一个账户期初claim
基准，防止同一源债权在多个期初声明重复计数。只有服务端核验实际claim/ref/币种/时间/总预算
及完整源组件后才能解除该分配的未分类状态；未映射OTHER和其他v1问题一概保留。

还补出必须的来源舍入合同：EXACT必须显式声明，不能默认无限精度；PER_CLOSE_QUANTUM
要求正的精确量子和TOWARD_ZERO/FLOOR/CEILING/HALF_EVEN/HALF_AWAY_FROM_ZERO之一。
UNKNOWN及NET_EVENT_UNSUPPORTED可保存但不可按单关闭生成债权。纯quantizer按有理数
处理正负/平局与低Decimal context，分别输出理论gross、来源金额与舍入调整，不造现金。
例如理论1/3而来源8位向零结算0.33333333，支付该金额后不能留下虚构待收尾差。
**旧m6-claims-stage-v1的close adapter尚未接此quantizer，不能直接当完整经济请求权接入**；
下一轮需一并接显式来源合同/量子及新映射预算。旧claims+逐笔合并263/263仍有效但仅组件。

当前Source仍为正式报告验收版；本turn只修改docs，两个候选都在仓库外，用户库/进程/
原件/密钥/私人包未操作。下一步可解除源码冻结，在同一稳定批次接v2解析与实际引用校验、
经济结算/claim/精度消费者，再推进资产负债重建、报告目录与复盘UI；M4/M5/预热/交付等
整体目标仍active，不缩为M6。旧清理拒绝不重试。

## 最新：等待同一质量35470，补未付请求权/经济结算口径候选

本goal turn为progress：保持Source不变，在仓库外m6-claims-stage-v1新增claims.py、
claims_from_closes.py及两份测试，四文件Ruff/格式/双版编译通过。新35项及此前逐笔228项
合并开发/内置3.11各263通过，工具/临时库回收；proof-v1.json封存四文件哈希，并依赖
原m6-realization-match-stage-v1/position_events.py（未修改）。这些不是Source能力或账户PnL。
v1先25通过；v2为29通过/6失败，是两个候选各自ExactAmount类不同；适配边界改为精确
分数转换（不经显示小数），v3的35项及合并双版263全通过，原失败保留。

候选保留gross待收/待付、部分到账、正负净额0仍有gross责任、晚知分配、重复分配版本、
同一关闭不同claim ID、反向合约精确尾数、错误方向/超分配与期初重叠等反例；250随机分片
执行独立资产守恒核验。归因与现金分开，gross结算100/费用1/净入账99不产生第二笔现金。

**新发现决定后续接入方式**：账务成本法不能当来源结算合同。合成均价来源两份成本100/
200，以250先平一份，来源实际结算100/经济浮盈100，而FIFO账务已实现150/浮盈50。
差额50是基准桥接，不能当真实应收；再同价全平后二者累计已实现及来源入账均200。
Source当前gross v2实地反例保存在m6-source-settlement-basis-counterexample-v1.json。
该问题不影响已接来源净值路径，但后续完整重建必须追加“来源经济entry/结算方法”的有
依据、适用账户/spec、完整prefix、服务端知识时钟合同，不能默认AVG或复用用户成本法。
现有REALIZED_ON_CLOSE只说明时机，不足以确定这一合同；旧逐笔matching残余仍只是诊断。
同时需要版本化gross期初claim事实和经过真实cash组件预算核验的分配适配器；候选不能
自行声称源预算/全部覆盖/钱包或FX已核对。VM/重置/中途换协议保持明确不支持。

**完整质量仍是原exec session35470**；本turn最后write_stdin确认仍活跃，helper67484/
uvicorn64288/pytest54684均CIM确认存活，pytest日志到61%左右、尚无终态。不得因为沉默
或观察超时重启，不修改Source。1562份冻结清单实查漂移0，候选四文件也与proof一致。
后续先poll同一句柄并做终态/JUnit/日志/实例与精简库回收，再接正式新合同或其他源码改动。
当前无第二个完整质量进程；浏览器旧37733已结束。整体goal active，M4/M5/管理复盘UI/
重建/交付等原范围保持，用户库/进程/原件/密钥未操作，旧清理拒绝不重试。

## 最新检查点：正式报告/复算已接；质量35470正在运行，不重复拉起

本goal turn是progress：新增13份Python及1资源、修改8份Python，1562份资源冻结于
仓库外m6-equity-publication-source-freeze-v1.json，漂移0。预览、发布、读报告、原回执、
复算五条正式REST已注册；金额分子/分母均字符串，不接受上传PnL或裁剪资金清单。
服务端捕获固定完整输入，4表/8不可变触发器显式离线迁移，完整writer边界覆盖捕获到提交。
报告核对JSON/精确金额子表/哈希/原回执，复算不读当前reader；后补同时间资金不改变旧报。
具体接口见execution-ledger-api.md。用户库未迁移、用户实例未重启、私人包未重建。

232相关及开发/内置3.11全部执行账本各949通过，21份双版编译/格式、改动与全维护Ruff0。
v1为83通过；v2为213通过/13失败（现金打包夹具少带新schema/计算源），补齐后v3为232通过。
全部原失败保留。dev session84448/native12710都已明确exit0，临时库/测试工具回收。

同版browser-v1已完成12冷启/11SPA/8压力，session37733已明确exit0、8052实例/临时库回收。
本轮浏览器日志锁/ASGI/未取回任务异常0，9条Windows ConnectionResetError回调保留，
不称日志全干净。当前证据为proof-m6-equity-publication-pending-v1-20261026.json。

**正在运行的唯一完整质量句柄是exec session35470**，目录m6-equity-publication-quality-final-v1，
由run_quality_observed_v1.py自启8046。最近实地确认helper67484、uvicorn64288、pytest54684
活跃，pytest已运行；lint/compile/import/147份JS语法已通过。尚未有全量pytest终态，不得
称整批完成。下一turn继续poll35470及检查同一进程/summary/JUnit；沉默/观察超时不算终止，
不重复启动。不要改这版Source直到完整门禁终态；docs更新允许，最终需再次核对1562哈希。

后续从完整质量终态、日志与实例/精简库回收开始，再推进完整资产负债重建、逐笔归因、
报告目录与管理/复盘UI。仓库外平仓匹配228/228仍未接Source，M4 family/OOS、M5/BNB、
普通预热/私人交付/最终需求审计仍待完成。整体goal保持active；不重试旧清理拒绝。

## 最新检查点：来源净值/期间PnL正式只读服务，双版各890通过

本goal turn是progress：Source新增5份Python，而非只留仓库外候选。新增
`schemas/execution_equity.py`、`services/execution_equity.py`、
`services/execution_equity_reader.py`及两份测试。来源完整净值独立求值，期间结果扣除
事件时点FX估值的外部资金；缺归因保留null，不重复加浮盈、结算或扣费用。原钱包资产
preflight保持，不把来源净值当钱包余额。读请求只含已登记引用，不能上传利润或选资金前缀。

真实journal→reader→结果链覆盖205条依据分块/缺末条、租户隔离、读取预算整体中止、
旧知识截止及额外资金不遗漏。165专项通过；全部34份test_execution*.py开发/内置3.11
各890通过，无失败/警告，5份双版编译/格式及改动、全维护Ruff均0。自有测试库/工具回收。
开发session39619与原生56298均已write_stdin确认exit0，不再轮询或重启。没有新后端实例。

旧1543文件全部未变，新增后1548文件清单与哈希封存于仓库外
`m6-equity-source-freeze-v1.json`；证据为`proof-m6-equity-reader-increment-v1-20261026.json`。
旧6909完整门禁不是新代码的同版全量。本增量无路由/前端/JS消费者改动，未重跑浏览器。
下一稳定批次接正式REST/OpenAPI预览与不可变报告发布后统一全量，不能长期以增量替代最终门禁。

下一步：将只读求值接REST预览/明确错误与完整结果schema，然后实现固定输入集合的
不可变报告发布/回放，并继续资产负债重建与逐笔匹配。现有函数返回calculated_not_published，
尚无发布、管理页或复盘UI。不能把本路线替代资产/负债重建、期初未结算协议、VM或库存核对。
仓库外平仓匹配候选仍是228/228、未接Source。M4、M5、预热、交付及整体审计继续，goal active。
用户库/进程/原件/密钥未操作，不重试旧清理拒绝。产品版本及私人包保持。

## 当前检查点：质量9547已终态通过；下一批平仓匹配候选228/228

本goal turn包含实际候选实现/反例验证、重要期初状态缺口的识别及正式完整门禁验收，属于
progress。**9547已write_stdin确认exit0，不再是活跃句柄**。quality-final-v1为6909passed/
3skip/0failed/0warnings，JUnit6912/0error/0failure/3skip。代码1543份清单与hash一致；扫描
app/tests/scripts七类资源（排vendor/__pycache__）加tools/audit_user_facing_text.py，清单无
遗漏/新增，漂移0。browser-final为12cold/11SPA/8stress，原10550也已结束。

自有8046/8052均不再监听，旧helper43984、pytest54912、uvicorn59848已消失，summary
runtime_removed=true；不重启或继续轮询它们。质量后端锁/ASGI/未取回任务异常0，Windows
ConnectionResetError共106条原样保留；浏览器独立日志6条，不叠成同一进程计数。
新最终proof：`proof-m6-report-inputs-canonical-final-v1-20261026.json`；旧pending保留。
正式应用仍冻结于m6-report-inputs-source-freeze-v1.json；本turn没有修改Source。

仓库外`m6-realization-match-stage-v1`已新增position_events.py（抽出共同循环/逐笔视图）、
derivative_match.py、三份测试和position_events_baseline.py（旧实现原字节），六份Python
Ruff/格式/双版编译通过；unit-v4及native-v2各228通过/无警告，临时测试工具回收。
该目录proof-v1.json含六文件哈希及旧Source positions哈希，未接路由/数据库或正式计算。
新逐笔版本gross-realization-events-v1-candidate，原position formula v2输出保持；独立旧
实现用于对照，不会在正式源码重构后悄悄变成自比。FIFO数量缓存避免每次增加扫描全簿，
10k增加后全平通过。legacy测试只在候选进程中替换被测函数，正式Source没有monkeypatch。

匹配消费已发布声明/选择与真实期初/成交/资金事实重算，含同关闭集合分片、重叠集合拒绝、
零盈亏关闭、反手、尾数精度、负方向、gross正负未付净额0、净额手续费、晚知、反向币种、
期初前关闭标识及未知/VM模式不套原成本等反例。不输出equity/period_pnl，只输出所选
关闭集合的预算/残余和required_next_checks；开放中应收/应付、覆盖/来源协议仍独立。
首次unit-v1外部测试未用tests.限定模块导致收集失败；v2的1失败是误取pool[0]，修为按
close_fact_ids核对无效open池，同时保留正常未匹配close残余；v4/native-v2全部通过。

root账户设计补充期初待结算、旧浮盈与两条独立取值路径：来源完整净值不得再次加浮盈/扣费；
资产负债重建仍保持原范围，不能被来源模式替代。期初待收100本期到账100且无新交易，
期间PnL应为0；成本100/期初mark150/本期160平仓，realized60但期间增益10。当前声明v1
无期初待结算状态，后续版本化报告输入须显式记录，缺项不补0、不改旧事实。

下一步从正式资产/来源净值求值与不可变报告合同推进，将已验证平仓匹配在稳定批次接入，
再做期间PnL、曲线和复盘UI，避免继续只扩输入登记。M4 family/OOS、M5/BNB、普通预热、
私人便携与最终审计仍未完成，goal active；用户库/进程/原件/密钥未操作，旧清理拒绝不重试。

## 最新：报告输入正式登记，双版263/全站浏览器通过，质量会话9547存活

本goal turn从纯内核推进真实持久化/REST/显式迁移/交付校验，属于progress。新增13份Python
和1个冻结资源，改既有execution路由、build/verify脚本及4份依赖包夹具，共20份Python。
文件清单`m6-report-inputs-changed-python-v1.json`，1543份冻结
`m6-report-inputs-source-freeze-v1.json`，本次核查漂移0。未派子agent、未提交Git。

四种输入ACCOUNT_DECLARATION/SETTLEMENT_SELECTION/FX_QUOTE/MARK_QUOTE走正式
`/api/v1/execution/report-inputs`四条REST：不可变追加、详情、原回执、双截止/固定序列分页。
独立5表/10触发器，所有Decimal金额有精确子表并读回核对payload/原回执/证据；服务端首次
接受时间与记录者，客户端无known_at/verified权限。引用分200条全量核对，211条尾批缺失
拒绝整次登记；未分类/不完整选择只存输入，不宣称盈利或已核对。

资源版本execution-report-inputs-20261026-v1，SHA
6ca5c882f943c864786e99df677cdab4be35b434c4d3ac473fa3f37f915ebf93。
默认只读inspect，--apply才创建，必须ledger/cash/basis先ready；无启动DDL，用户库未操作。
报价转换保留原fact_id、price_at及首次服务端known_at；decl不转换为报价，不默认稳定币锚定。
便携metadata和完整资源图同步；新reports依赖cash/basis，旧能力包移除新路由/资源才算legacy。
未重建私人包，未接账户PnL/复盘UI或实时账户，研究20%建议上限仍独立。

最终`m6-report-inputs-final-unit-v2`和`final-native-v1`各263通过、无警告；全维护/改动Ruff
均0、20份格式和双版编译通过。先前api-v1/complete-unit-v1有16个setup error，是测试把
依赖basis_journal的fixture导入却未显式导入依赖；补fixture绑定后api-v2的16项和最终263
全通过，原错误记录保留，未改业务绕过。unit-v1有32通过；后续211批次专项1通过。

`m6-report-inputs-browser-v1`已终态PASS：12冷启/11SPA/8压力，runtime_removed=true，
自有8052已回收。固定2560x1440与fixtures，不能冒充当前来源可用性；源码UI字节未变。
backend日志锁/ASGI/未取回任务异常计数与Windows回调计数见pending proof，原日志完整保留。

**当前exec会话9547**，运行`run_quality_observed_v1.py --gate quality --port 8046`，输出
`m6-report-inputs-quality-final-v1`。本轮CIM确认helper43984、pytest54912真实存活，summary
进入pytest，lint/compile/import/147 JS语法已通过；尚无全量终态。后续重新核实这些PID，
不沿用旧72513/33852，不因观察超时或输出沉默重启。等待期间不能改Source冻结文件，root
docs/仓库外独立工作可继续。结束后核对JUnit、当前源码hash、该进程新日志及runtime回收。
pending proof：`proof-m6-report-inputs-pending-full-v1-20261026.json`，不是最终通过证据。

后续继续账户结果经济匹配/共享基础币/钱包核对、起止权益和外部流量、复盘管理UI，稳定批次
再整体验收；M4 family/OOS、M5/BNB、普通预热、私人便携及完整完成审计仍未结束。
用户实例/主库/私有原件/密钥未操作，旧清理拒绝不重试。goal维持active。

## 最新检查点：旧完整门禁已结束；账户内核已进源码，双版383通过

本goal turn实际推进源码/测试/设计并产出新证据，属于progress。旧会话72513的write_stdin
已明确终态exit1，不能再当live：quality-final-v3为6659passed/5failed/3skip，runtime_removed
true；自有8046的53792/55292/51372已结束。五失败是两类过时测试合同，原JUnit保留。

仅修`tests/test_portable_research_delivery.py`与`tests/test_structure_reading_layout_browser.py`：
当前完整包正例补四份真实执行migration/CLI及execution metadata，不删除新模块回避校验；
指标页两周期/原两视口改成9指标/6Chart、背离DOM/请求0，结构页全语义检查保持。
`m6-basis-full-guard-fixes-v1`117通过、runtime_removed=true，自有8013端口回收。
这不是一次新完整pytest；不要把五项修正后的增量说成完整基线已全绿。

正式源码新增12份Python：schemas/execution_account_report.py、execution_settlement.py；
services/execution_account_inputs.py、execution_settlement.py、execution_inventory.py；
domain/execution/fx.py、inventory.py；五份test_execution_account_inputs/settlement/inventory/
inventory_settlement/fx。原候选proof核对通过后先映射接入，桥接代码在正式源码上新增。
净额费用保留原SETTLEMENT与选择/分配引用，独立重建金额预算；不能合成FEE/成交/第二扣款。
库存v2按AVG_COST/FIFO核对费用处置与返佣入库，pnl_scope明确成本基准而非期间结果。

最终`m6-account-kernels-final-unit-v2`与`final-native-v2`各383通过、无警告，临时工具和精简
环境已回收。全维护Ruff/改动14份Ruff均0，格式与双版编译通过。首次canonical-unit-v1
误给不存在的test_execution_cash_kernel.py，未执行测试，记录保留；随后使用真实模块并通过。
旧inventory候选v1原哈希保留，正式v2是有意增加净额引用，不重写旧候选证据。

新proof为`proof-m6-account-kernels-canonical-v1-20261026.json`；source-freeze文件
`m6-account-kernels-source-freeze-v1.json`1529份，旧1517仅两份测试漂移，旧应用全部原字节。
此前全站12cold/11SPA/8stress只覆盖原UI且其JS/CSS仍一致；新增内核无REST/新UI，本批
没有再次启动完整质量门禁，也没有在后台留下需要跟踪的验证进程。

下一步应从不可变账户输入/分配选择journal和FX/mark事实journal接报告，别再只生成外部
候选；完成经济匹配、共享基础币及钱包核对后做起止权益/期间PnL/复盘UI，稳定批次再完整
门禁。M4 family/OOS、M5/BNB、普通预热、私人便携、最终审计仍未完成，goal active。
用户库/真实账户/原件/密钥与用户实例未操作；先前清理拒绝不重试，无新清理请求。

## 当前推进：结算56/56、库存手续费34/34；原质量v3仍在运行

本goal turn继续原会话72513，write_stdin仍返回live，CIM核实helper51372、pytest55292、
自有8046后端53792均存在；质量日志已98%，出现4条失败标记，须等待最终JUnit/traceback，
不把进度或旧失败当终态，不中断/重启。source-freeze-v3的1517份源码资源漂移0。

仓库外`m6-settlement-reconciliation-stage-v1`三份Python已封存proof-v1，开发unit-v2及
native-v1各56通过、无警告，Ruff/格式/双版编译通过；源码无接线。精确净额组成/同号预算、
零净额gross余量、partial不补0、现货本金双腿与分片总额上界、基础币净手续费、反向原币种、
UTC开闭区间/晚知、规格冲突及跨来源重叠均覆盖。其总额只是所选原行之和，不是已去重钱包。

仓库外`m6-inventory-fees-stage-v1`两份Python已封存proof-v1，unit-v2及native-v2各34通过、
无警告，Ruff/格式/双版编译通过。实际独立FEE的基础币数量按AVG_COST/FIFO处置库存，
feeExpense与disposalGain分别保留；返佣入公允价值成本层。买1/费0.01/卖0.99案例库存归零，
gross成交簿原0.01语义保持；不同费用估值只改归因，总经济结果不变。同时间成交与费用必须
有明确顺序，缺值/晚知/过期mark不补0；输入未修改，无合成交易、无第二次现金扣费。
仍需净额SETTLEMENT内手续费桥接、共享基础币库存范围、覆盖/来源/钱包核对、FX和报告。

更新了账户报告设计及执行计划，核对OKX官方逐日结算范围：部分BTC/ETH USD/USDT全仓
交割期货，不推广至全部产品/用户。开发/内置3.11使用自有最小fixture及临时测试工具，已回收；
未触用户库、私人原件、密钥和运行实例。两候选未接持久化/REST/账户UI，总目标继续active。

## 最新：质量v2已终止，当前跟踪v3会话72513；账户输入候选40/40

上一goal turn完成basis正式接入和双版专项，属于progress。本轮原会话33852经write_stdin
确认已退出1：m6-basis-canonical-quality-final-v2在2580通过后停止于旧性能静态守卫
`test_perf_remediation_guards::test_chart_build_queue_exists_and_is_wired`，仍只找
scheduleChartBuild(task)，未识别现有两处带epoch/连接检查的匿名回调。应用没有改动。
守卫修正为同时检查两队列路径及生命周期条件，25份变化Python的Ruff/格式与双版编译通过；
m6-basis-perf-guard-v1为44通过。旧失败保留，v2 summary为failed且runtime_removed=true。

新freeze-v3仍1517文件，与v2只差这份测试。全站browser-final-v1的应用源码一致，仍为
12冷启/11SPA/8压力通过且已回收；不重复浏览器。新质量使用run_quality_observed_v1.py，
不带-x、仍完整tests/ --acceptance，额外写pytest-junit.xml和durations/faulthandler诊断。
**当前exec会话72513，output m6-basis-canonical-quality-final-v3，自有8046，live helper
PID51372、pytest PID55292（当次读取值，后续重新核实）**。已确认运行，日志进入pytest。
不得沿用旧33852或只因观察超时重启；通过句柄/进程确认终态后检查最终summary、源码漂移、
本轮日志和实例回收。当前不能声称完整pytest通过。新pending proof是
proof-m6-basis-canonical-pending-full-v3-20261026.json，旧pending文件按原时点保留。

冻结等待期间，m6-account-input-stage-v1在仓库外新增三个Python：严格钱包语义/账户范围/
结算模式DTO、只读preflight、测试。没有接正式路由、数据库或账户PnL。
开发unit-v1最初35通过但有故意构造坏DTO的Pydantic serializer警告，随后改为先导出原字段、
立即严格重校验，错误仍拒绝；unit-v2与native-v1均40通过/无警告，三文件Ruff/格式/双版
编译通过，proof-v1.json已按哈希冻结。内置3.11临时测试工具已回收。

候选区分总钱包/可用余额/已含浮盈权益、冻结保证金、负债净含/另列/未知、完整持仓及币种集合；
不静默选择多份期初，不从空记录推断空仓，不把晚到输入纳入旧知识；更早期初保留prefix replay
起点。现货币须在钱包币种集合中，逐日变动保证金模式必须等待结算核对。40例包括跨账户、
伪造服务端字段、严格bool、重复/超长集合、1e-18负债、未知/未列币种、规格冲突等。
input_semantics_ready仅指输入语义；返回required_next_checks固定覆盖/来源重叠/结算/FX/marks/
回放六项，没有equity或PnL字段。100k单次输入界限不是完整账户历史的截断边界，后续服务须
冻结分页/流式审查，不对截断前缀声称完整结果；设计文档已补此要求。

接下来优先完成当前冻结门禁，再接账户输入事实/选择协议、结算分配与FX；原M4 family/OOS、
其余M5/BNB、M6完整结果/复盘/管理UI、普通预热和私人便携及最终审计仍在目标内。
用户库未迁移/未导入，未读取私有财务原件或密钥，未重启用户实例；旧拒绝清理仍不重试。

## 最新：M6期初/覆盖已正式分层接入，冻结等待全量质量v2

上一个goal turn实际完成衍生品局部交互并留证，属于progress；本轮继续整体目标，将19文件
仓库外basis候选核对原哈希后接入正式源码，未缩减M4/M5/M6或最终交付范围。
新增17份Python（10实现/CLI+7测试）和冻结JSON；后补delivery测试，共18新Py/1资源。
既有execution.py注册basis_router；构建/校验器加入能力元数据、完整资源及重哈希/旧包检查，
两个既有包正例fixture补新资源。与实际用户账户、生产库、研究20%建议比例及下单路径无关。

新增四条正式/api/v1/execution/basis-facts REST，覆盖POSITION_OPENING/WALLET_OPENING/
COVERAGE_DECLARATION，原回执、来源证据、严格十进制、服务端知识/记录者、双截止分页、
writer全事务、独立Base与只读readiness保持。6表/12不可变触发器仅经显式离线CLI迁移，
RESOURCE用importlib.resources加载，SHA仍为adbca12cf30ee1ef4611cba8f8d68f03a26a9cc4f09c5cae21eeb462365deff2。
候选原文件不改；正式API测试删除手工include_router，确认默认应用路由；CLI改正式包导入/路径。

m6-basis-canonical-unit-v1：210通过/2失败，两个CLI因懒加载from basis_schema残留失败。
改正式import后canonical-delivery-v2：21通过（含2重跑及19新包/源路径案例）。合计231个
开发专项分批通过；canonical-native-v1整组231通过，临时测试工具回收，内置runtime未修改。
新增包反例检查缺11类依赖、缺元数据、修改权限/scope、伪重哈希；真实不含basis的旧包仍有效。
24份变化Python含旧布局守卫的Ruff/格式、3.14+3.11编译通过，app.main import通过。

全量节点：canonical-source-freeze-v1.json冻结1517文件。canonical-quality-final-v1全维护
Ruff/compile/import及147份JS语法通过，pytest在343通过后遇到test_btc_derivatives_compact_header
旧断言（还要求已删除的全局参数栏）停止。保留失败及成功回收记录；只修正这份测试，相关
legacy-layout-guard-v1为53通过。v2冻结与v1差异仅该测试，应用源码完全一致。
canonical-browser-final-v1已12冷启动/11SPA/8压力通过，实例/精简库回收；仍适用于相同应用。

当前必须继续跟踪：exec会话33852，质量输出m6-basis-canonical-quality-final-v2，8046是本轮
run_quality_fail_fast_v1.py拉起的自有精简实例；进程已读到仍live，pytest在运行。不要因日志
静默重开实例或改变冻结源码。等待句柄/进程确认终态后核对summary、日志、回收和v2漂移；
如果失败，保留证据、定位相关问题，再按风险门禁处理，不能声称完整全量通过。
外部pending proof为proof-m6-basis-canonical-pending-full-20261026.json，不是最终验收。

新增docs/execution-account-report-design-20261026.md明确下一批缺口：持仓范围和钱包余额
语义、结算分配/已实现与变动保证金重复、现货钱包重复、FX与mark、冻结PnL/曲线及管理UI。
这是后续实现合同，不宣称报告或账户权益已存在。原M4 family/OOS、M5剩余/BNB、M6完整
结果与管理UI、正常预热、私人便携及最终审计继续。旧自动审批拒绝的清理不重试。

## 最新局部增量：衍生品参数与图表同区、独立窗口和局部更新

上一轮是参数作用域核实与建议；本轮已改正式源码，不把建议当完成。btc_derivatives.js删除
独立五列参数form与单值锁定模式；到期日放入期权结构组头，四图之后才放期限矩阵/墙位解读。
情绪与保护成本共用目标期限组头，各时序图拥有独立窗口，行权价范围位于分布图标题栏。
新增btcChartScope.js只做展示投影：UTC快照日截止、等长索引投影、null与原输入不变，不填点。

每次已发布快照GET请求window=365D、strike_range_pct=all，范围有界；默认显示仍为总览90D、
墙位及两风险视图180D，时间窗/行权价缩放仅重绘该卡，无GET/POST。已读较长历史和完整所选
链会增加一次响应体积，未把fixture操作时间当真实来源冷启动性能已解决。到期日与目标期限
仍按既有只读GET重读，绕过空客户端缓存；首次冷启动自动抓源保留，筛选空结果禁止暗中POST。

远程刷新复用输入未变的canvas/Chart实例；局部图不移动其他卡。自建dropdown实例在替换/离页
销毁，事件与尺寸观察器保留生命周期边界；滚动锚点、控件焦点与既有明细开合保留。旧图标题
显示已提交日期，加载提示显示请求日期，失败回滚选择，旧请求被abort后不能覆盖新响应。

验证：derivatives-local-controls-v1为38通过/3失败/3未选；包含筛选空结果触发autoPOST的实际
缺陷、一项旧固定模式DOM断言、以及虚拟时钟推进后立即检查尚未送达网络的测试时序问题。
v2修复前两项后2通过/1失败；独立diagnostic确认5秒重试已发出且等待响应后reads从1到2，
没有重复POST。冷恢复测试改为等待该响应后再检查，不放宽5秒退避或空数据失败门槛。
v3为41通过/3未选；v4扩展快速到期日/目标期限竞争、既有总览/恢复/SPA、时间窗/合图后端
用例及当前页stress，共34通过。两批重叠3项，共72个独立相关案例（含1外置stress封装）通过。
初始失败与诊断原样保留；未跑全量pytest、全站verify_pages或无关页面压力。

桌面2560×1440和平板1280×800的fullPage已查看；九项因果断言含窗口30点、行权价边界、
无新增请求、其他图表身份、键盘焦点/滚动、空结果LKG、晚到响应、离页取消/返回、无溢出/异常。
stress使用deterministic-api-fixture，18次操作PASS，无console/page/HTTP错误；不是实盘来源验收。
五份变化Python的Ruff/格式/双版编译与两份JS语法通过，各自精简实例及数据按result.json回收。
本批仅改页面/展示投影、相关测试及文档，不改API/市场规则或用户实库，不重建私人便携包。
整体升级仍active：M4后续、M5剩余、M6 basis候选/账户PnL/FX及正常模式与最终交付仍需推进。

## 最新局部增量：技术指标页删除背离

按用户要求，analysis.js删除共用背离组件import/实例、mount、loadAll刷新、切换clear及卸载
赋空；editorial.css删除只为该页背离栏设置的三项样式，保留概览8px组距和空状态栏隐藏。
其他页面的共用组件、研究来源和归档不改，没有使用display:none掩盖仍进行的请求。

已有引用浏览器测试不再要求技术指标页展示背离；新增桌面2560×1440和平板1280×800用例
验证无背离DOM/文本/请求，九指标卡和六个Chart实例、品种/周期/刷新、结构页往返SPA、
其他页背离仍能读取、无横向溢出及page/console错误，保存并查看fullPage截图。
Browser插件不可用，使用项目Playwright及自有8013精简实例，workers none/预热关闭。

analysis-no-divergence-v1：36通过、2失败、5未选。两失败为新测试切到1h后期待结构页发出
仅支持4h/1d的背离请求；保留原记录，修正为先返回4h并等待结构页实际内容，再只重跑两项。
analysis-no-divergence-v2：2通过。相关38个独立案例分批通过；未跑全量pytest或全站门禁。
应用代码在两轮间不变；改动测试Ruff/格式、Python3.14与内置3.11编译、analysis.js语法通过。
两自有实例/精简库均按result.json回收。隔离fixture不冒充实时来源或报价验收；整体升级未完成。

## 最新局部增量：研究资金/盘口/事件默认折叠，右栏固定窗口滚动

research/view.js用标准disclosure渲染外卡，状态名evidencePanel与事实对象evidence分开，
正文保留在带hidden/ARIA关联的region中。research.js初始及mount设false，局部数据渲染
保持用户本次选择，开合直接更新宿主并禁止额外主图绘制；关闭复用现有资金核验取消逻辑。
research.css将整条rail限定为min(960px,100dvh-96px)（含vh回退），单一纵向滚动、
overscroll contain、稳定gutter；双列在80px处sticky，卡头可随内部内容停靠，空内容不伸高卡片。
沿用上一轮主图填充可视容器的机制，右栏长内容现在归scrollHeight，不再拉长整页。

新增两个桌面/平板回归用例验证默认隐藏、Enter开合、窗口高度不变、真实wheel内部滚动、
滚动到边界外页scrollY/左图位置不变、价格input hash不变、资产更新保持展开、SPA重入默认收起。
共用测试辅助函数只在既有资金/原值/政策/来源核验用例中显式打开父卡，不改变默认产品行为，
也未删除原有可见性/核验断言。12个既有测试文件作入口适配，另新增该专门浏览器测试文件。

focused-v1两个失败来自新增测试JS片段的换行转义，修正raw string后focused-v2两项通过；
最后补固定高度与切资产断言的focused-v3仍2通过。consumers-v1选取11个相关模块的桌面与
非视口用例，23通过/4失败/22未选；4项为旧断言仍在打开父卡之前要求子内容可见，调整操作
顺序后只重跑这4项，consumers-v2全通过。盘口用例还补外卡关闭取消持有中核验的断言，
parent-cancel-v1单例通过。共29个相关用例分批通过，不重复跑已通过的整组；未跑全量pytest。
所有原失败记录保留，22未选是既有高屏/手机案例，没有当作通过或新增手机测试。

13个变化测试的Ruff/格式、双版编译及两个JS的node语法检查通过；各自有实例/精简库
回收已按result.json核实。fullPage默认/展开截图已查看，输入是隔离fixture，不能当实时来源验收。
本增量3个应用文件变化，另为测试适配；此前UI基线/增量证据保持，不冒称本版全量已验收。
整体升级目标仍active，旧自动审批拒绝清理目录不重试。

## 最新局部增量：研究主图填满同排右栏空白

只改research.css：min-width1181px的多列布局让价格卡align-self:stretch并纵向flex，
原高度clamp作为stage最低高度，剩余空间归主图。canvas绝对定位填满stage，防止位图
width/height反向撑大布局；复用现有ResizeObserver/RAF，不改JS、数据或网络流程。
其余卡片不伸高，单列仍用旧高度，副图/斐波那契区域保留自然尺寸。

before-v1原布局17项通过并复现右栏高于左图480px的空白。after-v1旧探针缺少参与度数据，
找不到副图按钮，2项超时；15项格式与1项既有图表颜色/精度/坐标浏览器用例已通过。
改为现有真实参与度fixture后after-v2的17项通过。after-v3/v4分别3通过、14未选，后两轮
只保留两个布局探针与一个既有用例；补齐每次缩放后等待Canvas backing store追上client尺寸，
以及截图前回到页顶，避免把旧帧或滚动中的固定栏位置当视觉结果。失败证据未删除。

最终after-v4桌面2560×1440/DPR1、平板1280×800/DPR2：右栏增高时底部差0px，主图分别
990→1470、640→1120px；再增高240px、副图开合、收回均正确。转1024×768单列恢复640px。
全部阶段位图宽高与client×DPR一致，输入hash保持、原Canvas节点在纯缩放时保持，绘制收敛、
无横向溢出/页面或控制台错误。fullPage的桌面对齐与单列截图已查看。
本次没有全量pytest/全站/压力重跑，所有自有临时库/实例回收以result.json核实，旧拒绝清理
目录未重试；这是上一条密度调整之后的单文件应用增量，不冒称新版本同版全量通过。

## 最新局部增量：技术指标页背离栏紧凑化

按用户截图修复重复留白。analysis.js仅在heroTemplate用analysis-overview包住行情概览、
原状态宿主、同源背离挂载位置与指标卡；共享背离controller与推理/取数均未改。
editorial.css仅在market-analysis作用域设组内gap8px、背离margin0、摘要min-height40px，
并隐藏空的状态/背离宿主。主卡自身列距、外层图表分组间距与其他参考页保持。

桌面2560×1440和平板1280×800的同输入布局探针：正常折叠区域从114px降为56px，
摘要从44px到40px，上下实际间距均8px；真实进度/错误状态行仍正常占位，不为数字压缩隐藏。
实际展开内容、Enter开合、SPA去监控再返回、单一宿主、无横向溢出与0页面/控制台错误均通过。
fullPage截图包含折叠、展开、读取与SPA返回，桌面折叠/平板展开已人工查看。

专项源用例2项通过（技术页同源观察与controller/LKG/abort），独立密度探针2项加既有静态用例
共3项通过；node语法及相关Ruff为0。没有全量pytest/全站/压力重跑，遵守新的局部验证分级。
证据目录divergence-density-before-v2、divergence-density-after-v1和after-v2。本轮前一轮
before-v1因外部测试路径未加载conftest导致--acceptance未注册；after-v1的2个探针因同源模块
同时作为测试与插件注册而缺fixture，后分开运行已通过。失败报告保留，无应用错误被忽略。
本轮所有自有实例/临时库回收状态以各result.json为准；未尝试清理此前自动审批拒绝的旧目录。

这是前述v5全量基线之后的局部增量，不能将6464项旧结果冒称本增量的同版全量。
仅两个应用文件变化，设计手册/CHANGELOG同步；完整升级目标仍active，其他待办继续。

## 已验收：本轮UI改动与本地验证分级

用户指出不应每个会话或局部优化都完整pytest。已更新工程规范「本地与CI门禁」风险表，
并修正AGENTS §六/§十一中“任意页面修复全站验证”等冲突覆盖层。局部文案/样式、单页
功能和独立后端模块默认只做相关检查；共享启动/路由、数据库/单写边界、核心跨模块推理/
财务计算及阶段整体验收、合并/发布保留完整门禁。会话边界不触发全量；连续优化先增量，
稳定批次统一验收。已有全量基线与后续增量必须标明版本，不能冒称新版本同版全量。
CI合并门禁不改，本次仅规范文档变化，以diff --check和条款冲突检查验收，不再重跑pytest。

当前应用1495文件冻结v5已验收，哈希漂移0：6464 pytest通过、3既有可选跳过、0警告，
耗时3490.20秒；全维护Ruff、编译/import、146份JS语法通过，12冷启/11 SPA/8压力通过。
39项名称/监控/旧research用例与37项日历同帧采样后专项分别通过，桌面/平板fullPage已复核。
proof-monitoring-converging-name-final-v5-20261025.json已生成，不再运行旧v3/v4验收脚本。
监控顶部状态/KPI卡删除、明细后轻量快照底栏，以及结构图/提示/摘要“收敛三角形”显示均已验收。

本轮新质量/浏览器实例与精简库自动回收，SQLite锁/ASGI/未取回任务异常均0；Windows
ConnectionReset关闭回调质量61、浏览器4原样保留，不能称日志完全无异常。旧v2静态守卫失败、
v3进程丢失及未取得堆栈的research失败标记、v4跨帧坐标采样失败全部留档；v5同版全量通过。
旧QA清理拒绝仍有效，cis-verification-_i_kxqaf、0_xdp3m0和h8yi3bzr未作替代删除，不能声称
整个环境没有残留。用户实例未重启、主库未迁移、私人便携包未重建，整体升级目标仍active。
接下来按新分级继续M6期初/覆盖候选正式分层接入，相关/native与端到端先验收，稳定批次
再做数据库/接口这一功能域的完整门禁；不为每个小步骤重启全套。以下运行中记录均为历史时点。

## 当前验证：监控底栏与“收敛三角形”同版v5

v4完整质量门禁已终止：528通过、1失败，运行库自动回收。失败为既有calendar compact
几何测试在两个动画帧分别读取表头/首行坐标，差值超出原1px要求；现同一evaluate内采样
两个DOMRect，保留原1px阈值及全部既有视口，无产品样式/逻辑变化或新增手机用例。
calendar-atomic-geometry-targeted-v1的37项（原日历、形态名称/通道、监控底栏与层级守卫）
全通过、自有实例/精简库回收；变化3份测试Ruff/格式及双版编译通过，JS语法通过。

1495文件冻结monitoring-and-converging-name-source-final-v5.json，较v4只变上述测试。
monitoring-and-converging-name-quality-final-v5仍用同一诊断包装跑全tests/，exec session72827，
自有8046；browser-final-v5跑全12冷启/11 SPA/8压力，exec session58699，自有8047。
两个门禁终态待核实，当前不声称整批验收，v3/v4验收脚本不得套用。以下v4记录保留历史。

用户追加“对称三角形”改名为“收敛三角形”。structure.js只在图表初绘、测量后重绘与
结构摘要的HTML展示边界统一替换名称，旧快照/提示也生效；原发布payload、内部
symmetrical_triangle标识、检测和归档结果保持。相关浏览器用旧名称输入核验图文一致，
并保留双通道/中轴、0.11px几何、图层切换与不新增请求断言。设计手册、CHANGELOG同步。

structure-converging-name-targeted-v1：39项通过，包含名称/通道、监控底栏、旧层级守卫及
research observations整模块；桌面2560×1440和平板1280×800 fullPage已查看，新名称正确。
两个变化测试的Ruff/格式、JS语法及内置3.11编译通过；专项自有实例/精简库自动回收。

上一轮quality-final-v3未取得终态：日志停在4602个结果标记、其中1个F，原runner/pytest/
后端已不存在，exec session24166变为unknown，8046/8047当时无监听，原summary仍为running。
按同版6467项collect顺序对应research observations的2560×1440首例；原失败堆栈未输出，
不能猜测根因或称通过。该例隔离复验1通过，后续整个模块亦已在上述39项中通过。
证据monitoring-bottom-bar-quality-final-v3-process-loss.json保留原日志/失败标记，不覆盖报告。
其自有临时目录cis-verification-h8yi3bzr仍在；独立只读检查确认旧进程/端口退出。
拟执行的原生PowerShell清理命令包含绝对范围、reparse与进程守卫，但整条命令在执行前
被自动审批以“blocked by policy”拒绝，因此命令内守卫与删除均未执行，未换方法绕过。

最新1495文件冻结monitoring-and-converging-name-source-final-v4.json，较v3仅structure.js及
对应浏览器测试变化。monitoring-and-converging-name-quality-final-v4通过仓库外诊断包装运行
标准完整quality门禁；pytest保留全tests/与--acceptance，仅加-x（有失败即停并输出堆栈）、
durations20及120秒faulthandler诊断，不排除任何测试。exec session26554，自有8046。
monitoring-and-converging-name-browser-final-v4运行全12冷启/11 SPA/8压力，自有8047，
exec session46713。终态及运行库回收尚待核实；旧v3验收脚本不适用，不提前宣称整批通过。
当前源代码冻结期间不接入M6。用户实例未被重启，整体升级目标继续active。

## 最新：删除监控总览顶部状态卡，相关与全站浏览器通过，最终质量v3运行中

用户要求删除截图中“数据已就绪／监控快照可用、宏观总分、技术指标数量”整块卡。
monitoring.js首屏直接进入宏观环境/全局摘要，保留正文原分数；在明细后用editorial.css
轻量底栏显示snapshot_at（兼容updated_at）UTC分钟时间及真实活动任务文字，无大卡/固定浮层。
无有效时钟且无活动状态时隐藏，不用data_ts/source_updated_at/当前时间补造；原稳定DOM ID
monitoring-topbar仅作为底部差量挂载保留。冷读主内容加载提示、真实失败反馈/刷新链不移除。
设计手册与CHANGELOG同步，不改评分、数据源或接口。

monitoring-bottom-bar-targeted-v3：56项相关通过；原顶部指标的缺失数据守卫改为检查
正文缺证据不补分，以及底栏不造时间。27项相关静态在内置3.11通过，7份变化Python
双版编译、格式、node语法、全维护及改动范围Ruff为0。首轮targeted-v1两项失败来自
把首次HTTP完成误当后台任务结束；修正为冷读内容/骨架/旋转动画全部退出，后台真实任务
仍可保留busy文字。没有伪报任务完成。v3截图前回顶部，桌面与平板fullPage/指南展开人工复核。

新1495份冻结monitoring-bottom-bar-source-frozen-v2.json，较中轴版只变monitoring.js、
editorial.css与7份相关测试。monitoring-bottom-bar-global-browser-v2的12冷启/11 SPA/
8压力全通过、0 slow；自启8047与本轮精简库回收。部分证据
proof-monitoring-bottom-bar-browser-20261025.json已记录冻结0漂移、56/27和实际日志计数。

monitoring-bottom-bar-quality-v2已结束：6463通过、1失败、3既有可选跳过，自动运行库回收。
唯一失败是test_ui3_remediation_guards仍要求已经删除的顶部KPI卡；现改为正文结论在前、
明细后是快照底栏的当前层级守卫，原占位票降权与缺失数据断言保留。更新后的18项守卫
在开发及内置3.11分别通过。旧失败报告保留，不能将其算作整批通过。

最终1495文件冻结monitoring-bottom-bar-source-final-v3.json，较v2仅上述测试变化。
monitoring-bottom-bar-browser-final-v3的12冷启/11 SPA/8压力通过、0 slow且自动回收；
新进程SQLite锁/ASGI/未取回任务异常0，11条Windows连接关闭回调保留。
monitoring-bottom-bar-quality-final-v3仍在8046运行（exec session24166）；保持源码冻结，
读取实际进程/完整进度F/E及终态，不只看尾部圆点。两门禁通过并核对回收/日志/哈希后，
运行仓库外accept_monitoring_bottom_bar_final_v3.py；该脚本尚未执行，不能提前宣称整批完成。
旧midline和triangle验收脚本均不适用当前版。用户8002未由本轮重启、生产库未迁移、私人包未重建。

验证清理例外必须继续保留且不得绕过：接到本次UI请求后取消旧channel-midline-quality-v1，
其原自动TemporaryDirectory清理遭WinError32（Chrome日志仍占用），留下
E:/Personal/Research/Codex Verification/maintenance-upgrade-20261022/cis-verification-_i_kxqaf。
之后已确认端口/所属进程停止，对这个明确E盘自有目录的原生PowerShell删除被自动审批拒绝，
只返回“blocked by policy”而无更具体原因。没有改用Python/cmd/其他方式删除；已向用户说明。
证据monitoring-layout-cancelled-quality-cleanup-denied-v1.json，不能把这次拒绝混作原先C缓存拒绝。
随后monitoring-bottom-bar-quality-v1因发现旧测试仍强制要求被删除的计数卡，在修正守卫前取消，
自动清理也遭WinError32，留下同父目录cis-verification-0_xdp3m0；没有尝试替代删除。
证据monitoring-bottom-bar-quality-v1-cancellation.json。这两个旧QA目录保留，不能声称环境全无残留；
新targeted-v3和global-browser-v2的自动回收确已成功，与旧例外分开。

原整体目标仍active：先验收冻结最终质量v3，再继续M4 family/OOS、M5/BNB与M6期初/覆盖/FX/PnL/
复盘/UI、普通预热、私人便携和最终审计。仓库外期初/覆盖候选现扩为独立追加账本、幂等回执、
租户隔离、冻结分页、显式迁移与REST候选；176项在开发及内置3.11分别通过，18份Python双版
编译通过，19个候选文件已按哈希冻结于proof-m6-basis-journal-candidate-v1-20261025.json。
仍未接入默认源码或生产数据库，不代表账户PnL/管理界面完成。FX28项双版候选亦保持未接入。

## 最新：用户要求趋势通道中轴，专项及全站浏览器已通过，全量pytest进行中

用户追加“趋势通道的中轴线也应该标注出来”。此前v2冻结版本因此主动停止：仅停止核实
parent=39560的自有pytest PID7028，runner自行回收8046后端和精简库，summary为failed
退出码4294967295、runtime_removed=true；这是新需求触发的取消，不能记成业务回归。

本次仅改structure.js展示与test_structure_channel_scales_browser.py，并更新设计手册及CHANGELOG。
中轴使用同一时点已发布上下沿价格的均值，先算价格再投影；不存新价格事实、不抓数据、
不加方向票或交易许可。沿用通道状态/候选与边界开关，中轴同色、1.1px/0.56透明度、
8 4 2 4点划线，11px标签显示尺度与末端价格。缺边、错时点、交叉/坏价格不补造中轴。
较长与近期通道各有三条线；无新填充/面板。标签继续统一避让，平板在图下。

channel-midline-browser-v3的20项Playwright通过：桌面2560×1440和平板1280×800，
原图真实保留行情重放、两端中点0.11px门槛、颜色/轻重、无标签遮挡、图层切换无额外请求，
另含4种坏边界对不生成中轴。首轮浏览器16通过但测试JS字符串有一条E501，已修正；
v2字体样式被axis规则覆盖，v3改独立class，增加实际计算色调断言，20项同版通过。
fullPage结构解读展开/独立SVG已人工核对，不能将历史重放称实时预测。

新1495份源码冻结channel-midline-source-frozen-v1.json，较此前v2只变JS与浏览器测试。
全维护及改动范围Ruff为0，格式、node语法、两份变化测试的开发/内置3.11编译通过。
当前同版门禁拆为两个独立精简库/端口，防止一轮pytest失败跳过浏览器：
- channel-midline-global-browser-v1：12冷启/11 SPA/8压力全部通过、0 slow，8047与精简库已回收。
- channel-midline-quality-v1：全量pytest仍运行；exec session28663、runner33456、
  后端50008、pytest33764、8046。启动后源码不得改，必须核实实际进程和完整进度F/E及终态。

部分验收proof-channel-midline-browser-20261025.json已记录实际日志计数与冻结0漂移。
全量pytest未通过前不得称整体源码批次验收或合并完成。新accept_channel_midline_batch.py
读取两个同版终态、manifest和日志，pending/failed会拒绝；确认质量进程回收、8046无监听，
检查本轮日志/截图后再运行。旧accept_triangle_channel_batch.py指向被取消的v2，不能再用。
用户8002未重启、生产库未迁移、私人便携未重建，整体升级目标仍未完成。
以下M6两个仓库外候选及其58/28双版测试保持，先验收冻结源码，再推进期初/覆盖持久化。

## 最新：三角形／双下降通道待全量v2验收

triangle-channel-integrated-full-v1终态为6455通过、1失败、3既有可选skip，
不是全绿；失败为test_portable_execution_delivery正例包遗漏cash迁移JSON与CLI，
实际verify返回cash_resources_missing。验证器正确拦截，不是图表算法失败。
早先仅看pytest尾部说“尚无失败”不准确：完整进度第37%已有F，已向用户更正。
后续轮询必须检查完整进度中的F/E和终态，不能仅凭最新几行圆点判断。
本轮自启8046与精简运行库已回收；pages/stress因pytest失败尚未执行，不能称通过。

只补正例夹具的两个明确依赖，并让断言保留result；没有改验证器或放宽负例。
95项相关开发及95项内置3.11通过，Ruff/格式/双版编译通过、全维护Ruff为0。
新triangle-channel-source-frozen-v2.json仍1495份，较v1只变化
tests/test_portable_execution_delivery.py；图表与业务实现保持。全量新实例
triangle-channel-integrated-full-v2已启动，exec session96894、runner PID39560、8046。
必须核实实际子进程/终态，完成同版pytest、12冷启/11 SPA/8压力、日志与回收后，
再运行仓库外accept_triangle_channel_batch.py；它已指向v2并拒绝pending/failed。
尚没有proof-triangle-channel-integrated-20261025.json，不能预先记验收。

截图对应95根真实保留公开行情的258项相关、258项内置3.11及16项Playwright已通过。
v1全量pytest也通过了该图表用例，workbench下桌面/平板结构解读展开fullPage已人工复核，
两条不同虚线与标签清楚、无通道填充；当前说明为“三角形下破后，仍在下降通道内”。
95/120/180/220根窗口都得到两条有效通道，局部检测中位2.2–2.6ms，
这不是整页或抓取延迟。性能证据triangle-channel-window-performance-v1.json。
用户8002未重启、生产库未迁移，不能声称运行实例已更新。

等全量期间，M6只在仓库外新增两个候选，不影响冻结1495份源码：
m6-fx-contract-stage-v1有28项开发/28项内置3.11，显式直接FX、双截止与最大年龄，
无USDT/USD假设，缺FX或原币覆盖仅保留小计；proof.json记录准确限制。
m6-basis-contract-stage-v1最新版proof-v3.json有58项开发/58项内置3.11，
钱包/净仓期初、严格有界DTO、FIFO顺序、分源分范围覆盖接续/内部缺口、晚到知识，
重复fact及source/account/coverage身份冲突均拒绝。旧proof/proof-v2为历史版本。
两候选Ruff/格式/双版编译通过，只有合成fixture，无新DB/REST/UI、来源读取或账户PnL，
没有接入默认系统。下一增量草案在m6-basis-next-step-20261025.md。
先验收全量v2，再推进M6期初/覆盖持久化、FX来源和完整PnL及其他原目标，不停留在候选。

## 最新：用户三角形／双下降通道问题（进行中）

此前1479份同版已验收：6386项pytest通过、3既有可选skip，12冷启/11 SPA/8压力通过，
146份JS语法通过，0漂移；自启8046与精简运行库已回收。新日志无锁/ASGI/未取回任务异常，
15条Windows关闭回调ConnectionResetError保留。证据proof-m6-statement-integrated-20261025.json。

在此基础已将资金流水候选16份文件接入正式分层（未迁移用户库），随后处理用户截图问题。
用生产库只读裁剪95根BTC日线（2026-07-22至10-24）复现相同三角形/轮廓位置：原算法0通道；
固定末四个低点混入9月上涨起点，前端也把主形态破位误当所有通道失效。
现以原扩展拟合+9个独立上下沿窗口筛选两种有实际差异的时间尺度，不降低原质量门槛；
实际案例较长/近期两条下降通道均有效，三角形下破仍是主形态，classic方向仍只取一票。
默认只加两组虚线边界/标签，不叠填充；当前收盘与通道范围的说明只在fresh、同截止且
收盘确在范围内时显示，不用主三角形过期状态抹掉其他有效结构。旧研究v11显式走旧拟合，
结构页新发布v12；旧规则和原档JSON保持。

258项相关、258项内置3.11及16项Playwright相关通过（triangle-channel-unit-v2、native-v1、
browser-v4）；桌面2560×1440和平板1280×800的fullPage、结构解读展开及独立SVG已人工核验。
首轮失败含指南不存在/选择器与中性重复通道标签，已修正而非放宽断言，报告保留。
全维护及20份变化Python Ruff为0，双版编译/格式、JS语法通过。当前1495份冻结于
triangle-channel-source-frozen-v1.json；全量triangle-channel-integrated-full-v1在运行，
exec session69747，自启8046，未验收前不得再改受测源码。下一步核实实际进程与终态，
全量pytest/12冷启/11 SPA/8压力同版完成并审计日志/截图/回收后记本批验收。
用户8002未重启、生产库未迁移，图示为保留原始行情在隔离实例重放；不能声称用户运行实例已升级。
M4 family/OOS、其余M5/BNB领域接入、M6期初/覆盖/FX/PnL/复盘/管理UI、普通预热与私人便携继续。

以下是此前阶段记录；其中“当前／下一步”以对应阶段为上下文，最新状态以上节为准。

2026-10-25整体升级已恢复：按用户持续执行目标推进，原M4/M5/M6与运行/便携交付范围不缩减。
当前新源码1479份冻结于m6-statement-integrated-source-frozen-v1.json；全局有效WAIT与缺失/过期输入
分开，同标的来源/低周期新鲜度及完整摘要校验缓存已修订，专项93和内置3.11的93项通过。
旧缓存真实只读投影仍为stale_sources/unknown/null，不把旧输入提升为新方向，用户8002未重启。

M6账单观测现已接入四类独立追加表、完整writer事务、显式离线迁移及四条正式REST。
稳定行内容身份排除声明知识时间，完整payload另有哈希保护；服务端首次时间、记录者及
原回执保持。账户/原件绑定、原子冲突、并发重试、冻结签名游标、结构漂移与存储故障均有测试。
365项相关及365项内置3.11通过；全维护与18份变化Python Ruff为0，双版编译及格式通过。
两个环境各校验435293行原件后抽样200行，完成迁移/REST/重试/分页/重连精确读回，
各有10条提交后成功日志。原六份归档哈希保持，不读伪名密钥、不复制财务原件或写用户库；
临时抽样数据库已回收。这不是全部行持久化、管理UI或完整PnL验收。
证据为m6-statement-integrated-unit-v1、integrated-native-v1、journal-actual-v2及
journal-actual-native-v2。接口与部署说明已更新；私人便携包只补了依赖校验，没有重建。

旧canonical-lifecycle-full-v1已结束：6286通过、4失败、3既有可选skip；自有后端与精简库已回收。
四项失败的完整trace已核对：旧保护控件、合同测试格式、pending=False旧断言及扫描器未扫描fixture。
现存证据折叠四页测试通过，不恢复已删除规划；状态断言保留显式False合同。扫描器新增显式
输入、无法读取失败及相对路径，扩展百科只豁免用户明确责任范围的一个完整句子，不豁免整文件。
51项相关回归通过，默认扫描0失败/0警告；旧失败日志与收窄例外时的一次新测试计数失败均保留。
当前m6-statement-integrated-full-v1全量运行（exec session 45222、runner PID35200、
自启8046后端PID27412）；已冻结源码，验收期间不再改维护代码。继续核实真实进程/日志，
不因观察超时重启；全部pytest/12冷启/11 SPA/8压力通过并回收实例后再记本批验收。
M6管理界面/原件导入、完整费用资金费/FX/PnL/复盘、M4 family/OOS、其余M5、预热及最终便携继续。
当前不能声明全量、浏览器门禁或整体升级已完成；所有既有清理审批例外继续保留。

全量冻结等待期间，下一批资金流水仅在仓库外m6-cash-journal-stage-v1准备，未改上述1479份源码。
候选独立事实/证据/回执、显式迁移/guard、双截止签名分页及四条独立ASGI路由已完成：
开发3.14与原生3.11各44项通过，11份Python双版编译、Ruff/格式通过；本地数据库/测试工具回收。
覆盖原币种费用/返佣、资金费、转账分类、实际持久化成交关联的正反例、并发与回滚，
但测试使用合成且语义明确的money events，不从435293行账单观测自动分类经济事实。
证据m6-cash-journal-stage-static-v2；旧候选测试一处await优先级错误和静态检查cwd失配均保留。
下一步须先等当前正式全量终态/截图/日志/回收，再按分层集成候选、补CLI与包依赖门禁；
不能把候选ASGI成功当作主应用已有资金流水接口或M6完成。

资金候选后续分层接线已准备在仓库外m6-cash-integration-overlay-v1：16份待集成文件，
含15份Python、显式迁移CLI、独立资源和包清单/完整性校验；两版各61项通过。
新增现有create_app入口POST/读回、旧成交/观测路由保持、CLI只读/显式应用/缺路径不建库，
以及9项依赖缺失、漏元数据、篡改资源、错误下单权限等反例。15份双版编译/Ruff/格式通过。
此为测试专用canonical import overlay，资源指向隔离文件；不是生产包原生运行验收。
正式1479份仍漂移0，用户库和8002保持；m6-cash-overlay-static-v1记载完整限制。
此前overlay收集缺scripts路径和测试根目录计算问题已修正，失败报告保留。当前全量仍运行，
先观察session45222/pytest25740的终态，再审计截图/日志/清理并集成这些待交付文件。

全量等待期间完成BNB四scope公开历史覆盖核查：54次匿名请求，direct六次ConnectTimeout，
proxy的48份原件均200/code0；归档5000+5000根4H、1404/1402根日线，均连续且日线已取尽。
按现有客户端总5000根上限排除当前未收盘后，4H为4999根，EMA30–676均ready；
日线EMA30–169 ready而576/676 warming。开发与原生3.11离线重建48原件/四scope/EMA状态通过，
原件哈希保持；未用Key、写用户库或绕开ResearchSeries的四资产合同。
详见docs/bnb-source-coverage-20261025.md及m5-bnb-history-coverage-v1、
m5-bnb-history-replay-v1/native-v1。它不重新归因旧180秒扫描失败，也不算BNB领域/UI接入完成。
资金候选集成脚本integrate_cash_overlay.py已只读演练：3份旧代码+13份新增文件，必须当前
full gate passed/pytest+pages+stress齐备/runtime已回收且1479份哈希保持才允许--apply；
本轮未执行--apply，正式代码保持冻结。该脚本不迁移DB、不重启后端。

2026-10-25 监控结构恢复：desktop_light不跑周期性参考页任务，总览自身fresh掩盖结构未发布；
实际多周期analysis又在500根当前收盘协议下，而旧总览只找240根旧模块结构。已补结构独立
缺失/过期任务、保留LKG并完成后重读，当前收盘序列复用旧摘要适配器；空/代理不算中性50分。
结构TTL改用发布时钟，市场观察时钟保持；失效旧形态不能继续显示当前突破确认。
1464份源码同版漂移0：111+115=226项相关、98项内置3.11、12冷启/11 SPA/8压力通过。
真实21行缓存/约5.3MB精简库回放，读取4H/日线/周线，结构为“形态边界已失效”42.5；
桌面/平板fullPage及指南展开留证。宏观辅助请求重放当前实例实取响应，不冒充隔离库全源齐备。
当前8002仅排入结构补算与统一策略发布，没有重启；源码后端修复需重启加载。
实际统一策略已发布但日线WAIT及usable_stale不能当新鲜方向，全局摘要未伪造多空结论。
自启8013/8046/8047和所有精简DB已回收；首轮失败遗留Chromium profile临时目录递归清理
被工具策略拒绝，未残留DB。证据为仓库外proof-monitoring-structure-20261025.json。

2026-10-25知识百科全面审校：原145条全部核对，保留旧ID；新增28条、合并隐藏16条。
当前展示153个术语与4篇指南，逐条修订定义、读法与具体示例，移除模板场景、旧控件和内部诊断。
补齐当前工作台、压缩参与、收盘确认、背离分类、配置20%、综合成本、条件验证与衍生品口径；
修正未校准胜率、OI资金流、期权墙对冲、Put/Call、ATM IV、IORB和流动性代理等误读，附14个官方参考。
关联使用真实ID，别名冲突收敛到有意保留的两类OI旧ID；精确ID分开解析。
检索/分区/等级/旧hash/无结果/SPA取消与下拉销毁通过；只保留当前目标高亮，不遗留旧标记。
1462份同版源码漂移0，244项相关pytest、149项内置3.11专项及12冷启/11 SPA/8压力通过。
全维护与改动Ruff为0，4份JS语法、7份Python双版编译/格式及全维护compileall通过。
153个可见术语在桌面及两种平板逐条展开核对，目标文章与fullPage已人工核验；三页FAB旧用例保持。
扩展回归发现两条仍要求已删除监控诊断的旧断言，已更新；monitoring.js未改，不恢复旧前台诊断。
新进程无锁/ASGI/未取回任务异常，19条Windows ConnectionResetError关闭回调原样保留。
自有8013/8046与精简运行目录回收；未重启用户实例、改市场规则或重跑全量pytest。
清单：docs/knowledge-catalog-review-20261025.md；证据：仓库外proof-knowledge-review-20261025.json。

2026-10-25期货/永续可视化：移除重复聚合OI与旧混合期限图，原合约表默认折叠，刷新保留开合。
默认以规范USD永续持仓分布和UTC到期日基差曲线比较；分布仅代表已覆盖平台，不混入交割OI。
基差按发布快照时钟过滤，保留零线/近远月数据；缺值不补零、等时冲突排除，资金费率保留微小非零。
原生DOM/SVG复用已有快照，无新增请求或依赖；尺寸观察器离页中断，期权数据与顶部历史图保持。
1460份同版源码漂移0，182项相关pytest、62项内置3.11专项、12冷启/11 SPA/8压力通过；
全维护与改动Ruff为0，2份JS语法、5份Python双版编译/格式通过。桌面/两种平板fullPage已核验。
同一份2026-10-24保留公开快照四例前后重放：桌面默认区域约1721→595px、平板1181→813px，
期权图表数据逐项相同；不据此宣称当前实时来源覆盖恢复。未改后台/API/判断规则/用户实例。
新进程无锁/ASGI/未取回任务异常；12条Windows关闭回调ConnectionResetError原样保留，不声称日志无异常。
自有8013/8046/8048实例与精简目录回收；本批未重跑全量pytest，旧全量结果仅作历史基线。
证据：仓库外proof-futures-visual-20261025.json；前后完整截图在futures-visual-public-v3/workbench。

2026-10-25衍生品精简：删除“网格与现货保护规划”表单、结果、折叠入口及布局占位，
清理页面私有状态、下拉框、提交请求与刷新初始化。方向概述、市场图表/保护成本证据和复核保留。
旧数值表单step守卫退役，替换为删除/冷启/刷新/SPA无复活及零hedge-plan请求检查；后台API和计算测试保留。
1457份源码同版漂移0，136项相关pytest、12冷启/11 SPA/8压力全部通过；全维护与改动Ruff为0，
JS语法、3份改动Python双版编译/格式通过。桌面/平板展开证据与指南fullPage已核验。
本批未重跑全量pytest，未改后台/市场规则或用户实例。自有8013/8046/8048及精简目录回收。
证据：仓库外proof-derivatives-planner-removal-20261025.json；相关截图在derivatives-planner-removed-targeted-v2/workbench。

2026-10-25月历直显增量：日期格内展示事件名称、UTC时间、状态和已有数值；移除圆点hover及三项截断。
同日全部事件自然增高，平板整月横滚保持格宽，月份导航留在滚动区外；未知时间不补零点，
日期与月份统一UTC，真实零值保留，未发布实际值隐藏。明细表与关联/折叠/切月继续可用。
1457份同版源码漂移0，77项相关pytest、12冷启/11 SPA/8压力通过；Ruff全维护与改动0，
JS语法、新测试双版编译/格式与CSS作用域检查通过。三浏览器时区及桌面/两种平板fullPage已核验，
当前用户接口58条公开事件只读摄取，在自有实例重放，桌面/平板当前月份各1项可见事件正确。
未改后端/原始事件/用户实例；本批未重跑全量pytest。自有8013/8046/8048/8050及精简目录回收。
证据：仓库外proof-calendar-inline-20261025.json；当前快照截图在calendar-inline-current-snapshot-v2/workbench。

2026-10-25容器增量：监控宏观/全局摘要恢复同一可见外壳，内部扁平分组、等内边距与响应式分隔；
修正内部大区块24px间距和附属观察行对齐，清理透明外壳/重复样式与失配的兄弟选择器。
设计手册§7.1补充边界归属与计算样式验收。1456源码文件同版漂移0，82项相关pytest、
12冷启/11 SPA/8压力全部通过；新增9组数据状态/桌面平板布局用例，Ruff全维护与改动均0。
11页13组完整截图/容器检查中，仅百科页级标题按设计无框；其他页面未发现相同的主判断区域裸露。
部分可选来源页只覆盖空态，不据此宣称实时数据完备；来源403与Windows关闭回调原样记录。
本批未重跑全量pytest、未改判断逻辑/重启用户实例。自有8013/8046/8048及精简运行目录回收。
证据：仓库外proof-decision-containers-20261025.json；完整截图位于decision-container-audit-after-v2-v1/workbench。

2026-10-25监控增量：移除前台置信度、覆盖/待补计数及来源/缺项诊断面板；
修正FOMC未知状态默认50分与错误可用标记，具体缺项写入macro_input_gaps日志。
用户实例只读诊断显示34/37项可评分数据有效，缺CPI同比、核心CPI同比及FOMC事件输入；
这次没有重写发布观测、补造发布数据、放宽阈值或重启用户实例，来源恢复不冒充已完成。
最终同版323项相关测试、79项内置3.11专项、12冷启/11 SPA/8压力全部通过；桌面/平板fullPage已核验。
14份Python双版编译/格式、维护和改动Ruff为0、JS语法、全维护compileall与import通过。
当前异常FOMC输入隔离重放及macro_input_gaps日志验证通过；自有8013/8046实例与精简运行目录已回收。
证据：仓库外proof-monitoring-quality-20261025.json；本批未重跑全量pytest，旧全量结果只作历史基线。

2026-10-25后续小范围修改：按用户实际在OKX开单的工作方式，研究工作台移除“个人研究计划”
区块、快捷跳转、命令菜单和图表/留档关联入口，停止挂载及列表请求。条件策略移到既有工具栏；
图表锚点编辑和判断留档保留。后台历史接口与记录保留；后续不恢复个人计划手工维护流程。
最终同版83项相关测试、12冷启/11 SPA/8压力通过，桌面/平板fullPage已核验，4份JS语法与9份Python双版编译通过，维护Ruff为0。
全测试6177项收集无导入错误；本批未重跑全部pytest，以下6187项为此前收尾基线。
退役了仅服务个人计划UI的旧浏览器流程，后台计划/API/价位引用测试保留；中断的v2报告不作为最终pytest验收。
证据：仓库外`proof-personal-plans-removal-20261025.json`；最终8013/8046实例及精简运行目录回收。

状态：本session收尾完成，停止扩展功能。整体升级目标已暂停，不能把阶段验收写成整体完成。
产品保持V2.6/2.6.0，阅读规则保持v27/33模块；没有提交、发布或重建私人便携包。

2026-10-25追加明确的小范围请求：删除研究图表底部三组冗余折叠说明，保留斐波那契
锚点编辑、主图与分析数据。此前最终门禁在环境切换后进程已不存在，仅到pytest约40%，
不能记为通过；报告保留；当前代码已重新整批验证通过。旧临时目录清理被自动审批拦截，
路径为仓库外`cis-verification-juy2swem`，暂保留并单列，不声称所有旧运行目录已回收。

## 已落地范围

| 范围 | 交付与边界 |
| --- | --- |
| 研究体验 | 逐块加载、失败保留同范围旧快照；背离结构化排版，图表留边、图标、材质及过渡动效优化；桌面优先、按需平板 |
| 衍生品 | 数据空态恢复、顶部方向概述、期货原生OI单位及去重汇总；期货/期权/永续分口径，不把缺源当结论 |
| 压缩与参与度 | 7/14/28日压缩、换手与释放观察；同源背离、OBV/CVD/OI及价格锚点比较，留档按原规则离线重算 |
| 条件策略与验证 | 无账户建议配置上限20%；4H以上、收盘结构失效、研究综合成本默认1%；参数/机会登记、结果/报告及历史价格诊断 |
| FOMC | 默认v27、历史决定/收盘窗口、独立辅助读取、保存及离线重算；旧30模块保持原字节 |
| M6后端基础 | 本地账户目录、不可变成交与回执、记录者审计、冻结分页、显式离线SQLite扩展、精确仓位及原币种流水纯计算 |

前五项各批证据及限制见[执行计划](upgrade-maintenance-execution-20261022.md)。
M6新REST由`source/app/api/router.py`注册；领域、schema、repository、service与endpoint
分别置于`app/domain/execution/`、`app/schemas/execution_*`、`app/repositories/execution_journal.py`、
`app/services/execution_*`与`app/api/v1/endpoints/execution.py`。
迁移资源在`app/db/migrations/execution_journal_20261024_v1.json`，显式命令在
`scripts/migrate_execution_ledger.py`，包交付校验在两份portable构建/核验脚本。
新增测试覆盖金额精度、幂等冲突、权限租户、摄取顺序、结构漂移、CLI和包依赖。
完整REST及部署限制见[账本接口](execution-ledger-api.md)。

## 收尾验证

最终同版全量：6187项pytest通过、3项既有可选跳过、0警告；12冷启/11 SPA/8压力全部通过。
同版源码清单：仓库外`source-frozen-session-close-v2.json`，1453份文件。
相对上一已验收FOMC基线新增/修改40份文件，其中38份Python，双版编译、
改动Ruff和格式检查通过；维护目录全量Ruff为0。
账本与包交付专项开发环境和内置3.11各332项通过，无警告；冗余折叠区删除的64项相关回归通过。
桌面2560×1440和平板1280×800的fullPage实图已核验，三个区块无DOM残留，锚点编辑及周期切换保留，
脚本错误0。Browser插件未提供，使用仓库Playwright；页面证据使用显式fixture，不代表实时来源可用。
当前1453份冻结文件漂移0，145份JS语法、维护目录全量Ruff、编译及import通过。
收尾文档与发布口径的30项相关测试通过，文档差异检查通过。
最终证据：`proof-session-close-20261025.json`、`session-close-full-v2/`及`research-footer-remove-ui-v1/`。
本轮自有8046/8050/8013实例及对应精简运行目录已回收；较早中断的juy2swem目录因审批拦截保留，日志已另行归档。

正式源码账单解析器重新逐字段核验435293行；原归档保持，不复制财务文件、不读取伪名密钥、
不写生产库。归档哈希对应登记值，原下载路径已不存在。账单缺成交方向、价格、fill_id，
不据此猜造成交或账户PnL。专项证据`session-close-canonical-statements-v1`及native-v1。

已有FOMC正式验收：5914通过、3项既有可选跳过、0警告，12冷启/11 SPA/8压力通过；
正式桌面/平板保存与离线重算已实图核验。此结果是历史验收，不代替本批新增账本后的全量。
证据为`proof-m5-fomc-v27-integrated.json`、`m5-fomc-v27-ui-canonical-v3/proof.json`。

证据统一位于`E:/Personal/Research/Codex Verification/maintenance-upgrade-20261022/`，
旧失败报告保留。最终新进程日志SQLite锁/ASGI/未取回任务异常为0；82条Windows连接关闭回调原样保留。本次不改变外部数据源，不把fixture门禁写成实时来源可用性验收。

## 下一session的明确待办

1. M4：独立family条件增益、足够事前样本与样本外验证。现有历史诊断不能证明未来盈利。
2. M5：其余宏观/实体/供给来源、权限与PIT口径，以及BNB真实来源和完整scope验收。
3. M6：实际费用/资金费等事实、流水完整覆盖与期初、FX折算、完整PnL/复盘及管理UI；
   原账单观测的持久化/查询也仍待实现。不能拿纯计算内核当作已交付账户系统。
4. 运行交付：普通预热实库复验、私人便携重建与原生离线/降级验证、最终需求逐项审计。

用户实例未重启，用户数据库未应用账本迁移。后续从上述待办继续，先读本记录与两份权威
工程/设计规范，保留现有工作区改动；没有新的明确指令，不继续扩展功能。
