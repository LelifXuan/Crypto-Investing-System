# 实际成交账本基础（M6阶段交接）

源码提供本地账户目录、不可变成交、账单观测、原币种资金流水、期初与覆盖，以及账户报告
输入/估值事实的后端接口和独立纯计算内核。已有基于来源声明的净值预览与不可变期间报告；
独立重建资产负债的完整账户估值、完整PnL归因、管理页面与复盘仍未完成。
机会扫描继续只输出建议本金/保证金比例，上限20%，不读取实时账户。

## 2026-10-31 账户登记追加保护

账户登记事件及迁移日志新增SQLite触发器，禁止更新、删除和 `INSERT OR REPLACE`。
其他事件不受该保护影响；历史登记在安装前核对请求、回执、事件包络与账户身份。
登记写入在SQLite writer事务中检查保护定义与迁移日志；缺失或漂移时
`POST /accounts` 返回503 `ledger_account_guard_unavailable`，包括幂等重试。账户列表
继续检查旧登记的一致性。保护不能独立证明历史记录人的身份，也不能抵御有权限移除
触发器的数据库管理员。

部署前停下正在使用该库的应用进程，并确保有可恢复的备份。以下命令的第一条只读检查，
第二条才在离线状态应用迁移；路径必须明确指定为目标库：

```powershell
python source/scripts/migrate_account_registration_guard.py --database "<数据库路径>"
python source/scripts/migrate_account_registration_guard.py --database "<数据库路径>" --apply
```

安装前后检查数据库基线、外键、对象定义和迁移日志；旧登记不一致或存在部分/冲突对象
时整次回滚，不能自动接管或修复。2026-10-31 对本工作区默认库的只读检查显示需要迁移，
历史登记和外键检查通过；当时尚未向用户库执行 `--apply`。新保护没有隐式绑定到应用启动，
所以包括新建库在内，未执行该迁移时账户登记不可用。便携包需要该脚本和匹配SHA的资源。

2026-11-03 用户确认备份到D盘并停用应用后，已对本工作区默认SQLite库执行该迁移。
迁移返回 `ready`，安装后的账户和登记事件与停用时备份逐行哈希一致，quick_check、
外键及保护定义只读检查通过。其他库、新库和其他账户模块迁移需分别检查，不因本次
安装而自动完成。

2026-10-26新增账户输入/结算分类、显式直接汇率与基础币费用库存内核，并接通净额结算
手续费的引用。输入与报价已有下述正式登记REST；来源净值报告另见本文下方。库存结果以
所选成本基准为起点，明确不等于期间PnL；完整报告须独立核对起止权益及外部资金流。
详细接入顺序见[账户结果合同](execution-account-report-design-20261026.md)。

## 2026-10-26 账户报告输入与报价事实

新增相对`/api/v1/execution`的接口，字段及错误模型由正式应用OpenAPI生成：

| 方法与路径 | 用途 |
| --- | --- |
| POST /report-inputs | 一份不可变输入登记；201原始创建回执、200新请求身份的内容重复、409冲突 |
| GET /report-inputs | 账户、数据/知识截止、固定序列上界的分页，默认10条、上限20条 |
| GET /report-inputs/{fact_id} | 原输入、精确值、首次服务端时间、创建回执与原始依据 |
| GET /report-inputs/import-receipts/{request_id} | 幂等重试的原回执 |

四种`kind`分开表达：`ACCOUNT_DECLARATION`绑定钱包期初及持仓/币种范围、钱包语义和
估值政策；`SETTLEMENT_SELECTION`保留对实际SETTLEMENT的分类及分配选择；`FX_QUOTE`
记录明确的“每单位原币对应多少报告币”；`MARK_QUOTE`绑定已登记规格及价格时点。
输入及嵌套对象禁止客户端选择tenant、recorded_by、known_at或verified。

每次登记最多2MiB规范化输入，不静默截断。结算选择的引用分200个ID核对全部批次；
同租户/同账户、来源事实类型、时间范围及规格均检查，尾批缺项整次失败。登记分配选择
只保存输入，不把`OTHER`、不完整分类或人工声明晋升成已核对PnL。
所有来源仍是`importer_asserted`，提供文档哈希不意味着交易所签名已验证。

重复请求UUID与完全相同内容返回原回执，包括原状态、时间和记录者。新的UUID、相同
来源/账户/kind/input_id与内容只增加依据及回执；同身份改变内容保存冲突，不覆盖旧输入。
需要更正时使用新的input_id，原输入与旧报告引用保留。读回同时核对JSON、精确金额子表、
创建回执及依据；不一致返回服务不可用。成功日志在writer事务提交后产生，不记录财务正文。

分页游标签名绑定租户、账户、双截止和固定序列上界；新追加记录即使恰好同一接受时钟，
也不能混进既有分页。每次分页按完整输入计数，不截掉一份选择中的尾部。签名密钥仅在
当前单进程内有效，重启后重新从首份分页开始；不会因此新增账本事实。

读回报价通过`report_valuation_input()`传给精确FX/持仓内核，保留原fact_id、价格时间和
服务端首次接受时间。后补报价不能回灌到早于接受时间的知识截止；USD/USDT不默认等价。
汇率来源、价格、接受时间和最大陈旧度是不同字段，缺报价保留未知。

部署使用`source/scripts/migrate_execution_report_inputs.py --database <显式数据库路径>`
只读检查；`--apply`才执行。要求应用基线、execution ledger、cash及basis先就绪，
不隐式应用这些父迁移，不接管未知同名前缀对象，不修补漂移。新增5表/10触发器，资源版本
`execution-report-inputs-20261026-v1`；JSON及SHA与源码、便携能力元数据一并校验。
本批只在自有最小数据库验证，未向用户库应用迁移或重建私人便携包。

## 2026-10-25 账单观测持久化与REST

`execution_statement.py`保留原`StrategyStatementRow`，新增有界批次、导入回执、观测读回、
双截止分页及序列游标DTO。一批只接受同一原件/账户元数据，最多1000行，不接受重复行号；
同一订单仍可有多行，不能把订单ID当作成交ID。

行内容身份排除重新解析时的声明知识时间，因此同一原件行重复解析不新增观测；完整payload哈希
另行保护原声明时间等原始字段。读回的外层`known_at`是服务端接受时间，
`row.known_at`保留解析器/导入者声明，不能将其当成平台当时已经知道这条事实的证明。
正式服务在覆盖完整提交/回滚的writer事务中分配接受时间、校验未来/倒退时钟并保存原文与记录者。

回执合同区分新增、重复和整批冲突，冲突不能同时宣称部分新增；读取检查账户、报告截止、
服务端知识截止及序列顺序，游标保留首次序列上界。所有来源仍标记`importer_asserted`，
不支持伪称独立核验。账户绑定、原件登记、逐行观测和导入回执使用独立追加表，数据库触发器
禁止UPDATE/DELETE。冲突只保存回执；中途数据库失败整批回滚，成功日志在提交之后写入。
跨原件的重叠导出保留为分别报告的观测，不声称已完成经济事件去重，也不把余额变化当作PnL。

新增四条路由（相对`/api/v1/execution`），字段及错误模型见OpenAPI：

| 方法与路径 | 用途 |
| --- | --- |
| POST /statement-observations | 同源有界批次追加；201新增、200重复、409整批冲突 |
| GET /statement-observations | 账户、报告截止与服务端知识截止的有界分页 |
| GET /statement-observations/{fact_id} | 原始行、双哈希、首次服务端时间与记录者 |
| GET /statement-observations/import-receipts/{request_id} | 找回不可变原回执 |

权限与成交接口一致。UUID精确重试保留首次回执；不同内容复用UUID返回409；坏游标、非UTC、
未来截止或未来声明时间返回422；未初始化、漂移或存储不可用返回503，不返回伪空账户。
响应禁止缓存。分页游标以进程随机密钥签名，绑定租户、账户、双截止和首次序列边界；
服务重启后须重新读取第一页，已经存储的行和回执不受影响。当前只支持单进程SQLite。

管理UI、账单上传/原件保管流程、经济事件分类和完整PnL继续待实现。没有在用户库迁移或导入，
也不增加实时账户连接与下单权限。

## 部署边界

资金流水的新源码提供`/api/v1/execution/cash-events`的POST/GET、单条读取及
`/import-receipts/{request_id}`回执读取，权限与账单观测一致。FEE、FUNDING、TRANSFER、
SETTLEMENT按原币种的`wallet_delta`追加，正值入账、负值出账；正FEE是返佣。
TRANSFER必须显式声明EXTERNAL/INTERNAL/UNKNOWN，不从账单观测推断经济分类。
同source/account/event_id只记一次；不同证据可关联同一事实，同UUID保留首次回执。
可选成交关联要求同租户、同账户和匹配标的。期初与覆盖声明的正式合同见下节；
完整数据源覆盖核验及独立归因的账户PnL继续待实现；显式FX输入及来源净值报告已提供。

## 期初与覆盖声明（源码接线，尚未部署）

新增路由相对于`/api/v1/execution`，完整DTO、联合类型与响应状态见`/openapi.json`：

| 方法与路径 | 用途 |
| --- | --- |
| POST /basis-facts | 追加净仓期初、钱包期初或覆盖声明；201新增、200重复、409冲突 |
| GET /basis-facts | 按账户、事实截止与服务端知识截止分页，最多100条 |
| GET /basis-facts/{fact_id} | 读取事实、首份证据、经济内容哈希及原导入身份 |
| GET /basis-facts/import-receipts/{request_id} | 找回首次服务端接受的不可变回执 |

- `POSITION_OPENING`显式提供规格和最多1000个有序lot。顺序即FIFO顺序，保留精确数量和成本；
  不按lot ID重排。空lot仅表示导入者显式声明该标的期初净仓为零，不能由缺少成交推断。
- `WALLET_OPENING`保留最多200个原币种余额及`complete_currency_set`声明。不把含浮动盈亏的
  账户总权益自动当作钱包余额，也不因为上传了一张余额表就声称所有资产完整。
- `COVERAGE_DECLARATION`为指定source/account的FILLS/spec或CASH/currency声明
  `(from_exclusive, through_inclusive]`覆盖。分源检查接续和内部缺口，不从最后一笔事件推断
  完整，也不把一来源的声明用于填补另一来源；这是`importer_asserted`，不是交易所认证。

请求只接收原件SHA256/行引用和经济输入，租户、记录者及首次已知时间由服务端确定。
金额拒绝JSON浮点，保留精确十进制文本；原始请求与规范经济内容分别校验。
同UUID重试保留原回执，冲突保留拒绝回执而不覆盖旧事实；新增证据不会改写首次事实时间。
所有表禁止UPDATE/DELETE，写入、flush及commit/rollback使用同一writer事务。

读写权限与成交接口一致，响应禁止缓存。无扩展表、资源缺失、表/触发器漂移或存储故障返回503，
不返回伪空期初；未知账户/事实返回404，非UTC、未来截止和无效游标返回422。签名分页固定
租户、账户、双截止和首次序列上界；服务重启后重读第一页，不影响已存事实与回执。

版本为`execution-basis-20261025-v1`，独立新增6张表和12个不可变触发器。
冻结资源SHA256：`adbca12cf30ee1ef4611cba8f8d68f03a26a9cc4f09c5cae21eeb462365deff2`。
它依赖应用基线与成交账本已就绪；不自动执行这两项，也不在普通启动或GET创建表。
便携包若声明此能力，必须同时包含DTO、service、repository、覆盖投影、资源和离线迁移CLI，
缺资源、漏元数据或伪造重哈希会在解包前拒绝；不带此能力的旧包仍按原合同检查。

当前仅接入后端及独立覆盖投影，不代表所有持仓/钱包/流水已经齐备。账户PnL、权益、FX、
收益曲线及管理UI仍待实现；机会建议比例继续独立，不接实时账户，也不授予下单权限。

普通启动与GET不会创建账本扩展表。先停止自己管理的后端，再显式执行：

```powershell
cd source
python scripts/migrate_execution_ledger.py --database <数据库绝对路径>
python scripts/migrate_execution_ledger.py --database <数据库绝对路径> --apply
python scripts/migrate_execution_statements.py --database <数据库绝对路径>
python scripts/migrate_execution_statements.py --database <数据库绝对路径> --apply
python scripts/migrate_execution_cash.py --database <数据库绝对路径>
python scripts/migrate_execution_cash.py --database <数据库绝对路径> --apply
python scripts/migrate_execution_basis.py --database <数据库绝对路径>
python scripts/migrate_execution_basis.py --database <数据库绝对路径> --apply
```

不带`--apply`的命令只检查；账单迁移要求应用基线与成交账本先就绪，未初始化、部分迁移或结构漂移
均阻断，不自动修补。账单版本为`execution-statements-20261025-v1`，与旧成交账本各有独立迁移日志，
不改原基线或历史事实。此命令只支持SQLite，本session未对用户数据库执行迁移。
私人便携包尚未重建；包清单新增扩展版本与资源校验，不代表已经部署。

## 离线核查账户输入

使用源码工具 `source/scripts/inspect_execution_inputs.py` 查看本地 SQLite 账本的准备情况。命令仅以
`mode=ro` 和 `query_only` 打开已有库，保留 WAL 可见性。它不会启动应用、创建表、迁移、导入、
向交易所请求数据或发布报告。只在有目标数据库读取权限的本机运行。

```powershell
python source/scripts/inspect_execution_inputs.py --database "<现有数据库>"
python source/scripts/inspect_execution_inputs.py --database "<现有数据库>" --request "<本地私有引用文件.json>"
```

第一条检查成交、现金、期初、账单、报告输入和净值报告六组结构。若固定边界读取所需结构缺失，
返回 `storage_unavailable`，`first_unavailable` 指出第一项未就绪的依赖。单独的账单和净值报告
扩展各自显示状态。只有 `storage_only` 表示已核查读取所需结构而未指定读取计划。账户列表可读
不保证任一账本扩展可用。部署仍按各节的离线迁移流程独立处理。

第二条使用已有 `ReconstructionReadPlan`。私有文件只放本地引用，勿写 API 密钥、原始账单或金额。
以下引用均为示例，实际必须与所选账户已登记的事实相符。请求文件不要提交到仓库。

```json
{
  "tenant_id": "example-tenant",
  "instrument_id": "btc-usdt-perp",
  "reporting_currency": "USD",
  "plan": {
    "account_id": "example-account",
    "period_start": "2026-12-13T00:00:00Z",
    "period_end": "2026-12-14T00:00:00Z",
    "known_as_of": "2026-12-14T00:00:00Z",
    "declaration_fact_id": "example-v2-declaration",
    "selection_fact_ids": [],
    "additional_position_fact_ids": [],
    "coverage_fact_ids": ["example-fill-coverage", "example-cash-coverage"],
    "valuation_fact_ids": ["example-mark", "example-fx"]
  },
  "fill_sources": {"example-spec": ["example-source"]},
  "cash_sources": {"USDT": ["example-source"]}
}
```

- 账户声明必须为 V2。账户的成交和资金按服务端固定序列边界读取，核对整次读取的完整性。
  `sealed_rows` 包含从先前的期初时点重放的行。期间计数只含 `(period_start, period_end]`，
  使用 UTC，按 `known_as_of` 限制当时可知记录。计数为零仅说明本次读取未见该类记录。
- `product` 按所选品种统计。费用和资金费的品种标签计数只认显式标签。未标注的账户流水
  不自动归给该标的。`account` 包含整个账户，内部、外部、去向未知的划转分开统计。
- `fill_sources` 按所选品种合约规格编号列出预期来源，`cash_sources` 按账户原币列出来源。
  只检查明确选中的覆盖声明。未指定范围记为 `unassessed_scopes`。
  `requested_scopes` 按输入文件的键顺序排列，每项 `gap_counts_by_source` 按该键的来源顺序
  列各自缺口段数。来源之间不互相补缺。结果只反映所选声明对期间的覆盖，不含期前重放段。
- `endpoint_quotes` 只数恰好在期初、期末的已选标记价和直兑报告币的报价。重复、缺失的
  规格和币种分别计数，不判断是否实际需要该报价。成交滑点基准未包含在此次捕获中。
- `inspected` 表示完成了所选库内记录的核对。输出不含账户和来源名称、金额、价格、原始回执。
  输出保留期间、计数及声明状态，仍须按本地私有资料保管。交易所覆盖未认证，
  `source_coverage_verified` 保持 false，`financial_result` 保持 not_computed。
  `storage_only` 和 `inspected` 退出码为 0。输入无效、无法读取、结构未就绪、引用或完整性
  核验失败、预算超限返回 2，不输出部分捕获。

## REST合同

下列路由在`/api/v1/execution`下，具体字段见运行应用的`/openapi.json`：

| 方法与路径 | 用途 |
| --- | --- |
| GET /accounts | 当前租户的本地账户目录，分页 |
| POST /accounts | request_id幂等登记账户元数据 |
| POST /fills | 验证并追加成交，返回不可变回执 |
| GET /fills | 按账户及UTC截止分页读取成交 |
| GET /fills/{fact_id} | 读取单笔已记录成交 |
| GET /import-receipts/{request_id} | 找回原导入回执 |

读权限：admin/trader/analyst/viewer；写权限：admin/trader/analyst。租户从认证上下文取得。
成交唯一性为`(source, account_id, fill_id)`；同请求重试返回原回执和原记录者，
不同内容复用身份返回409。新增成交201，新的请求命中相同成交200，冲突回执409。
账本未初始化或结构漂移返回503，不把空库伪装成空持仓。输入金额接受精确十进制字符串
或整数，拒绝JSON浮点；输出使用十进制字符串。时间必须UTC，未来成交拒绝。
分页固定首次读取的序列边界，同一摄取时间后来新增的成交也不会混入后续页。

## 计算与来源限制

AVG_COST/FIFO内核覆盖多空净仓、反手、线性与反向合约；内部精确基准不回灌展示舍入值。
缺期初仓位或流水覆盖时保留未知。来源净值的期间PnL路径见下节；完整资产/负债重建和
逐笔交易归因仍未接成完整账户报告，不能混用两条路径。
导入事实标记为导入者断言，不能声称平台已经独立核验交易所原件。

已保留的五份OKX策略账单共435293行，经开发及内置3.11解析逐字段复核；归档哈希匹配登记值，
原下载路径已不存在。账单缺买卖方向、成交价格、fill_id及完整合约规格，不能据此补造成交
或完整PnL；余额变化可能包含手续费，不能再重复扣费。两张概览不自动匹配成交。
原财务文件、伪名密钥和用户生产库均保持。

## 版本化账户边界与结算选择（2026-10-26）

原`/api/v1/execution/report-inputs`四条REST保持。`ACCOUNT_DECLARATION.declarations`
可显式使用`version: account-declarations-v2`，追加期初gross待收/待付款项、完整性声明，
以及每个规格的来源经济成本法、原position事实引用、适用区间和逐次平仓舍入规则。
`UNKNOWN`可以作为已知缺口登记，不会默认成FIFO、平均成本或无限精确结算。

`SETTLEMENT_SELECTION.selection`可显式使用`version: settlement-selection-v2`，
以`claim_mappings`把原`OTHER`分配关联到某份v2声明内的期初claim。链接不新增金额，
原purpose、原现金和原依据保持；同一份选择只允许一个期初声明，逐片共享期初金额上界。
登记在完整writer事务内核验账户/租户、原引用和回执、实际规格/币种/来源及已知时间。
登记不是完成核算，后续消费者仍需重新核对原现金组成和跨选择的共享预算。

旧v1请求没有version字段，原始JSON、经济哈希和金额子表路径保持不变；未知版本拒绝。
v2复用原5张表和迁移资源，不启动额外DDL。便携manifest增加
`report_inputs.wire_contract_version: account-report-inputs-wire-v2`，缺元数据或不支持的
重哈希协议会在解包前拒绝。此变更未迁移用户库或重建私人包。

正式源码中的只读计算消费者现在能从保留事实重放逐笔平仓，按明确来源成本法与逐次
舍入核对结算款，分别保留期初款项和新平仓池。它们目前是内部服务，尚未新增公开预览
接口、管理UI或完整资产负债报告；不能将该结果当作账户权益或期间PnL。

## 来源净值预览与不可变报告（2026-10-26）

以下路径相对`/api/v1/execution/equity`。不连接交易所账户、不抓源、不下单。

| 方法与路径 | 合同 |
| --- | --- |
| POST /preview | 按已登记引用计算；只读，不发布 |
| POST /reports | request_id幂等发布服务端计算结果和完整输入捕获 |
| GET /reports/{report_id} | 读取原报告、版本、选择、哈希及原发布者/时间 |
| GET /reports/import-receipts/{request_id} | 找回原发布回执 |
| POST /reports/{report_id}/replay | 只用固定输入复算，比较原结果与哈希；不读当前行情/流水 |

预览、读取与复算允许viewer；发布仅admin/trader/analyst。租户来自认证上下文。
成功、权限拒绝、引用不可用、校验错误与存储错误均使用`Cache-Control: no-store`。
实际OpenAPI由正式应用生成，金额结果使用`{numerator,denominator,decimal}`三个字符串，
前两项为精确分数、decimal为固定50有效数字的显示值。不得把显示值反灌为计算基准，
也不得将大整数分子/分母转成JavaScript Number后相除。

选择包含账户、期间起止、知识截止、报告币种、FX最大陈旧度、起止钱包及声明/FX引用、
各币种来源、覆盖引用和外部流量FX引用。不接受客户端PnL、实际权益、记录者、认证状态
或删减后的资金事件清单。reader读取(start,end]内全部已知资金；超预算整次拒绝。

发布请求为`{request_id,client_report_id,selection}`。同UUID重试返回原created回执和201；
新UUID命中同账户/report名及同选择/公式返回duplicate和200；已有report名使用不同选择
返回conflict和409，复用同UUID但内容不同返回409错误，不覆盖旧报告。
原发布者/时间保留在报告中，新duplicate请求的接受者/时间只出现在新回执。

每份报告存储服务端捕获的全部所选钱包、声明/报价、覆盖与实际资金事实，以及原选择、
计算版本、结果和输入/结果哈希。金额另存精确整数分数子表，读取时与JSON逐项核对；
原始发布回执也必须匹配。复算只使用此捕获，不因后补记录、同一摄取时钟的新事实或
当前缓存变更而改变旧结果。版本不支持或复算不一致时明确失败，不能改写结果。
32MiB捕获/结果预算耗尽或写入中断时整批回滚，不存前缀；部分可知结果允许发布，但
未知PnL/归因保持null和结构化原因，不转成零或“已完整核算”。

新部署须依次完成已有账本/现金/期初/报告输入迁移，再显式离线执行
`python scripts/migrate_execution_equity_reports.py --database <path> --apply`。
不带`--apply`只检查，不创建缺失数据库；普通启动和所有接口均不自动建表。
资源`execution_equity_reports_20261026_v1.json`增加4张表及8个禁止更新/删除的触发器，
版本为`execution-equity-reports-20261026-v1`。未初始化或定义/版本漂移返回503。
本轮未对用户数据库应用迁移，未重建私人便携包。
