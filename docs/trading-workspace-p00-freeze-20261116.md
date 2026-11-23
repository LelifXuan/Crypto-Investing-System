# 交易工作区重构 P00.3：页面结构、参数与规则版本冻结

**后续确认覆盖说明（2026-11-17）：** 本文为历史冻结盘点，待定表#1首批传统标的已确定QQQ=OKX XQQQ-USDT代币现货及XAUT-USDT；周／日视图引用日SMA50/200，不能改成周均线；已确认表#22“不扩建复盘UI”由C67自动信号复盘替代，仅不扩建实账仍有效。fixture只限边界测试，不作开发页面失败回退。个人风险额度／市场份额／40%回撤措施等真正未定项继续未知。现行边界与D1来源扩展见[C71及当前裁决](<../../Crypto Investing System.worktrees/integration/docs/zcode-handoff-20261112/CONTRACTS.md>)，无需再次询问已确认事项。

日期：2026-11-16。性质：设计阶段产物（P00.3「产品与算法」交付物），只新增本文档，
不改应用代码、不动权威指南、不执行任何 git 操作。对应
[实施路线图](trading-workspace-implementation-roadmap-20261111.md) §5 P00.3；
检测标准 **G-U01 / G-M02**（[量化验收矩阵](trading-workspace-acceptance-matrix-20261111.md) §5、§9）：
**不把未定风险参数填成已批准值**，知识百科进入保护清单。

冻结依据（只读核对）：路线图 §1/§5/§17、[算法与数据合同](trading-workspace-algorithm-spec-20261111.md) A01—A15、
[验收矩阵](trading-workspace-acceptance-matrix-20261111.md) G-*、[总体提案](trading-workspace-redesign-20261111.md) §1—§10、
[session-handoff-20261111](session-handoff-20261111.md)「用户已确认的产品口径」、
[trading-readiness-audit-2026-11-05](trading-readiness-audit-2026-11-05.md)「用户确认后的后续修正」、
README（V2.6 口径与规则版本）、AGENTS.md、engineering-guidelines.md 头部「2026-11-04/05 用户确认后口径」段、
以及被引代码位置的现行定义（仅核对，不修改）。

---

## 1. 页面结构冻结

### 1.1 现行 11 页 → 新工作区三入口映射

现行页面核对依据：`source/app/web/router.py`（PAGE_TITLES 与路由）、README「页面一览」、
总体提案 §5「现有11个页面的去向」。别名路由不重复计为页面。

| # | 现行页面 | 现行路由（别名） | 新去向 | 目标入口 | 值得保留的能力（提案 §5） |
|---|---|---|---|---|---|
| 1 | 研究工作台 | `/research-page` | 改造为交易工作区主体 | `/crypto`、`/traditional`（共享骨架） | 主图、结构、已发布证据、条件计划与来源追溯 |
| 2 | 机会扫描 | `/strategy-page` | 合并到各市场各级别自选与机会列表 | `/crypto`、`/traditional` 内 | 扫描过滤、有效条件与详情定位；扫描与详情引用同一发布结果 |
| 3 | 技术指标 | `/indicators-page` | 删除独立页，嵌入工作区 | 工作区主图/副图（chart 适配层） | 指标计算、图表叠加、副图；不搬整页信号卡 |
| 4 | 形态结构 | `/structure-page` | 删除独立页，嵌入主图与结构详情 | 工作区结构区 | 摆动、区间、通道、突破/复测、锚点与确认时间 |
| 5 | BTC 衍生品 | `/btc-derivatives-page` | 删除独立页，嵌入 CRYPTO 证据区 | `/crypto` 证据区 | OI/费率、期权期限与偏斜、已核验保护成本；其他币种按覆盖支持 |
| 6 | 监控总览 | `/monitoring-page`（`/dashboard`） | 撤销独立首页，拆入环境与工作区 | `/context` + 工作区引用 | 宏观摘要与跨资产市场表现；资产研究入口由两个工作区接替 |
| 7 | 宏观日历 | `/macro-calendar-page` | 合并到环境与事件 | `/context` 时间线 | 事件时间、重要程度、预期/公布值及来源 |
| 8 | 市场事件 | `/market-events-page` | 与日历合并 | `/context` 时间线 | 新闻、供给计划、资产事件、去重与来源 |
| 9 | A股 ETF | `/ashare-etf-page`（`/etf-page`） | 退役独立页与专属 HALO/定投工作流 | 退役（不迁入工作区） | 经依赖核实后按需抽取通用费用、现金预算或序列质量工具 |
| 10 | 黄金配置 | `/gold-allocation-page` | 退役独立配置页；黄金成为大宗候选标的 | `/traditional` 标的（候选） | 可核验行情、宏观与技术能力；固定定投/回撤加仓方案不默认迁入 |
| 11 | 知识百科 | `/knowledge-page` | **保持独立页面，不作变更** | 原入口、原 URL（见 §1.3 保护清单） | 现有入口、URL、内容、搜索、关联阅读及交互全部保持 |

冻结口径：三入口为 `/crypto`、`/traditional`、`/context`（路线图 §3；知识百科仍用原 URL），
URL 保存 horizon、instrument、product；五个视图共用一套页面模块，不建五套页面（路线图 §1/§3）。
旧 URL 在有明确替代位置时才重定向并保留可映射的标的/级别，无假等价重定向（提案 §9、G-M01）；
被取消的 ETF 定投流程不假装有等价的新交易计划。

### 1.2 五视图共享工作区结构

五个交易级别视图是同一工作区骨架的不同配置（路线图 §1.1、算法合同 §1/§3）：

| 视图 | 入口 URL | 结构与趋势（算法合同 §3） | 辅助证据 | 主要容差 |
|---|---|---|---|---|
| CRYPTO 周线 | `/crypto?horizon=weekly` | 周结构；日线 SMA50/200 排列、斜率、距离 | 周 RSI14、MACD12/26/9（候选）；BTC 成本线；中长期期权背景 | 周结构/周 ATR，按完整周 K 计期限 |
| CRYPTO 日线 | `/crypto?horizon=daily` | 日结构；日线 SMA50/200 背景 | RVOL20、AVWAP、选定一种动量、同窗资金与近期事件 | 日结构/日 ATR、完整日 K 期限 |
| CRYPTO 4H | `/crypto?horizon=h4` | 4h 结构；候选 EMA20/50 | RVOL20、现货/合约 CVD、数量 OI、费率；继承高周期背景 | 4h 结构/4h ATR、完整 4h K 期限 |
| 大宗／美股 周线 | `/traditional?horizon=weekly` | 市场周结构；日线 SMA50/200 背景 | 相对强弱；COT/供需或行业与基本面；按覆盖加期权 | 交易日历定义的周 K 与事件窗口 |
| 大宗／美股 日线 | `/traditional?horizon=daily` | 日结构、日趋势与波动 | 成交参与度、财报/库存等事件；适用时加衍生品 | 有效交易日 K、跳空与实际工具规则 |

共享布局固定（提案 §3）：左「自选与机会列表（含扫描）」、中「主图、结构与关键位」、
右「本级别机会/计划（触发、失效、目标、期限、预算）」、下方「相关证据（资金与衍生品/资产专属背景/环境与事件）」；
原值、来源、历史与内部诊断按需展开。默认主图 1 个、默认副图 ≤2 个、证据一级分组 ≤3 个，
扫描→条件/依据最多 2 次页面内操作、0 次跨功能页跳转（G-U03）。
`/traditional` 只有周/日两视图，**不得出现传统资产 4h 假入口**（G-U01）；
大宗／美股内用「全部/大宗/美股」过滤标的，不为黄金、指数、ETF 逐个加导航页（提案 §2）。
第一次进入默认 CRYPTO 周线，此后恢复上次市场、级别与标的（提案 §2）。
各级别独立生成机会；周线计划下钻 4h 只改变观察/执行窗口，预算与主要失效逻辑仍归周线，
只有新建独立 4h 机会才使用 4h 资金池（提案 §3、G-R01）。
大宗入口在真实数据贯通前明确标识未覆盖，不用占位随机价格冒充可交易支持（路线图 §10）。

### 1.3 知识百科保护清单（逐条，G-M02 / G-U01 / 路线图 §1.5）

| # | 保护项 | 冻结要求（保持不变的含义） | 依据 |
|---|---|---|---|
| 1 | 独立页面 | 保持独立页面，不改为抽屉、不改为就地帮助、不并入工作区 | 路线图 §1.5；提案 §2/§5；算法合同 §1 |
| 2 | 入口 | 侧栏默认折叠的「配置与参考」分组中的现有入口保持；不移位、不改名、不隐藏 | README 开头段；提案 §2 |
| 3 | URL | `/knowledge-page` 保持不变；旧词条链接保持兼容；重定向策略不作用于知识百科 | 路线图 §3（知识百科仍用原 URL）；README 页面一览 |
| 4 | 内容 | 153 个术语 + 4 篇页面指南（合计 157 词条）不增、不删、不改写；历史事实覆盖/删除为 0 | README「页面一览」；验收矩阵 G-M02；audit 逐页记录（157 词条） |
| 5 | 搜索 | 既有检索与筛选行为保持（含过滤后条目点击有效等历史修复行为不回退） | 路线图 §1.5；验收矩阵 §5「既有内容区、检索、筛选」 |
| 6 | 关联阅读 | 相关术语跳转与关联阅读保持 | 路线图 §1.5；README「支持检索与关联阅读」 |
| 7 | 交互 | 展开条目、跳转、返回位置等既有交互逐项保持；共享外壳变化不得通过删样式或模块依赖造成间接变化 | 验收矩阵 §5；G-M02 |
| 8 | 专属资源 | 知识百科专属 JS/catalog/资源内容哈希不变：`source/app/static/core/knowledge.js`、`source/app/static/pages/knowledge.js` 及其词条 catalog | G-M02 |
| 9 | 退役隔离 | P10 旧页面/任务退役时知识百科不改；动态引用与历史反序列化核验须覆盖知识百科依赖 | 路线图 §15 P10.2；G-M02、G-M03 |
| 10 | 验证 | 既有功能用例（含 `source/tests/test_knowledge_current_browser.py`）100% 通过；共享 CSS/外壳改动做知识百科内容区回归并留证 | 验收矩阵 §5、§9、§10 |

---

## 2. 已确认参数表

只收录有明确用户确认记录的参数。「来源」给出文档与章节；「备注」注明适用边界与
与之相连的待定项（待定项一律不在本表填值）。

| # | 参数 | 值 | 来源文档 + 章节 | 备注 |
|---|---|---|---|---|
| 1 | 全资金分池 | 周线 50% / 日线 30% / 4H 10% / 现金 10% | 路线图 §1.6；提案 §1「已确认的目标和边界」、§7 表；算法合同 §15 A12 | 之后再按市场细分；池内市场比例未定（待定 #2）；预算≠保证金≠杠杆后名义 |
| 2 | 4H 池可分配市场 | 仅 CRYPTO（大宗/美股只有周/日视图） | 提案 §1、§7 表 | 4h 只分给 CRYPTO（算法合同 §15） |
| 3 | 新增机会规则范围 | 默认只新增两类：趋势回调、突破复测 | 路线图 §1 末段；算法合同 §14 A11 | 旧 price_breakout/compression_breakout/left_trial 仅保留历史解释，不自动进新默认库 |
| 4 | 大级别 MA 身份 | 周/日视图引用日线 SMA50/200；4h 使用 EMA | 提案 §1；算法合同 §3（「用户已确认内容」）；路线图 §7 P02.1 | 4h EMA 具体参数未定（待定 #7）；周线机会使用日线 MA 不得误标成周均线 |
| 5 | 最大可接受回撤（容忍边界） | 全账户 40% | 提案 §1；路线图 §17；算法合同 §15；验收矩阵 G-R04 | 仅阈值；触及前后措施未定（待定 #5），不设自动动作 |
| 6 | 40% 回撤动作 | 不设自动动作（不自动设置 20/30/35% 规则，不默认清仓/追加保证金/自动止损） | 路线图 §17「保留用户阈值；不自动设置20/30/35%的动作」；算法合同 §15 | 阈值保留用户值；动作方案待用户拍板 |
| 7 | ETF 佣金/最低佣金/滑点 | 佣金万 2.5、每笔最低 5 元、单边滑点千 1（**假设**） | session-handoff「用户已确认的产品口径」§2；audit「用户确认后的后续修正」§1；engineering-guidelines 头部 2026-11-05 口径 | 明确标假设；实际券商费率未核实；每个最终订单只计一次佣金（口径 `etf-execution-decimal-cent-v2`） |
| 8 | ETF 报价时效交互 | 过期/收盘价可作预览，执行前核对实际报价与费用 | session-handoff §2；engineering-guidelines 2026-11-05 口径 | 非交易时间或过期行情保留历史报价预览并要求开盘后核对 |
| 9 | 策略最大回撤口径 | 排除新增投入影响的单位净值回撤（含假设费用；v6 口径） | session-handoff「用户已确认的产品口径」§2；audit「用户确认后的后续修正」§4；engineering-guidelines 2026-11-05（v6 段） | 账户权益、累计投入、按成本计算的盈亏保留各自口径；v5 账户金额回撤不得冒充 v6 净值回撤 |
| 10 | ETF 模拟/对照起点 | 七只基金共同有行情且 159201 已上市（2025-02-27）后开始 | audit §2；engineering-guidelines（v5/v6 段） | 一次性对照假设最终投入期初已可用，标事后对照；首日费用实际进入两组权益 |
| 11 | 资金分配比例 | 起始与每期资金按 HALO : 现金流 = 6 : 1 | session-handoff §1；audit §2；engineering-guidelines 2026-11-04 | 现金流基金不参与 HALO 调仓 |
| 12 | HALO 六只权重 | 电力 561560=0.2500、能源 159930=0.1898、有色 512400=0.1059、基建 516950=0.1908、军工 512660=0.1435、电信 563010=0.1200 | session-handoff §1「六只 HALO 采用既定模拟权重」；`source/app/schemas/etf_simulation.py` DEFAULT_TARGET_WEIGHTS（注记 Confirmed target weights from the strategy spec 表1，定稿 2026-08-06） | 权重和季度带宽只使用 HALO 自身资产与现金（audit §2） |
| 13 | HALO 调仓带宽 | 每只 max(权重 × 20%, 2.5pp)（5.00/3.80/2.50/3.82/2.87/2.50 %） | `source/app/schemas/etf_simulation.py` DEFAULT_BANDWIDTHS（同上定稿） | 只按 HALO 内部资产与现金计算 |
| 14 | 定投/卖出节奏 | 现金流基金跟随定投频率；周投只计已结束的周（月投同理）；季度复核才产生卖出建议，其他时间只给定投买入 | session-handoff §1；engineering-guidelines 2026-11-04 | 季度复核日只认官方日历核验日；未知年份停止卖出 |
| 15 | ETF 价格口径 | 每只基金一份生效的未复权价格序列；只看价格变化，不模拟分红 | session-handoff §1 | 报价三位精度、缺失拒绝回放等现状保持 |
| 16 | 胜率口径 | 不使用未经校准的固定「胜率」；策略使用已有触发条件和最低盈亏比 | session-handoff §3 | 也不用固定胜率 60%/利润因子 1.5 等未论证数字（验收矩阵 §8） |
| 17 | 动量评分参数 | 短/中/长 = 同一 K 线周期内 5、20、60 根：Wilder RSI 对应周期（各需 90 个有效值）；MACD(12,26,9) 柱分别比较 5/20/60 根前；多空评分对称（中位 RSI 与零柱变化均为 50）；数据不足暂停相关信号 | session-handoff §3；engineering-guidelines 2026-11-04「兼容策略动量」 | 输入缺失暂停受影响入场，风险退出仍可处理；不将新口径伪装历史已知事实 |
| 18 | BTC 保护成本评级 | 不评级：只展示可核验报价估算，标 `unrated` / `data_insufficient`；不再用 1.5%/3% 固定阈值判断贵便宜 | session-handoff §4；audit「用户确认后的后续修正」§3；engineering-guidelines 2026-11-05 | 历史比较口径尚未校准；旧缓存评级仅在读取投影撤下，不改写历史快照；期限标签 30/60/90 分别核对 |
| 19 | 期权偏斜展示 | 期限矩阵仅在偏斜值为有限数时展示方向；缺失不当零或「方向平衡」；25D RR 无有效值不附 Delta 来源 | engineering-guidelines 2026-11-05；audit「BTC 衍生品」修正 | 真实零值仍显示平衡；来源未知不得标成交易所提供 |
| 20 | 旧建议本金 cap | 旧 20% 建议本金 cap 语义保留，不覆盖、不重解释历史 | 路线图 §2「旧建议配置档位」行；README「条件策略与建议配置」 | 5%/10%/20% 为初始规则档位，尚未做最优仓位或收益率校准；新全局分池风险另建版本 |
| 21 | 综合成本预留（现行默认） | 4H 及以上研究默认按每次入场名义金额预留一次综合成本 1%，可调 | README「交易假设」；crypto-research-strategy-contract-design-20261023 §268 附近 | 标注假设；对新市场/新工作区的迁移适用范围待定（待定 #14），算法合同 §15 明确不直接迁到所有市场 |
| 22 | 交易研究与账户分离 | 研究机会与真实账户/成交分开；不引入自动下单；不扩建账户与复盘 UI | 路线图 §1.7；提案 §1 末段 | 资金配置仅作研究计划参数；无可靠权益输入不声称监控真实账户回撤 |
| 23 | 判断留档回放 | 判断留档按其原版本回放（保存原输入与原规则，支持离线重算）；历史规则文件按原字节保留 | README（页面一览末段、文档末段）；engineering-guidelines 2026-11-05 | 只改措辞时移出历史规则哈希覆盖的显示层；不通过改写旧规则文件更新既有版本 |
| 24 | 下钻与预算归属 | 周线计划下钻 4h 不重复占用 4h 预算；只有新建独立 4h 机会才用 4h 资金池 | 提案 §3；验收矩阵 G-R01 | 同标的跨级别报告 gross/net 与共同情景，名义抵消不等于风险归零 |
| 25 | 逆势机会 | 各级别独立生成机会，允许逆势短线，但有单独风险限制；周线偏多不能消灭 4h 逆势空头 | 提案 §1、§3；算法合同 §3 | 逆势额度本身未配置（待定 #4）；额度未配只显示条件，不套用顺势额度 |
| 26 | 获利概率 | 不输出获利概率（无独立校准不生成） | 算法合同 §14/§17 A14；验收矩阵 G-O04、G-V04 | 解释固定为状态/依据/矛盾/下一触发与失效/数据缺口五项 |
| 27 | 空闲预算与现金 | 策略暂未使用预算与 10% 保留现金分账；不自动挪用现金补保证金 | 算法合同 §15；验收矩阵 G-R01 | 未分配额度保留为空闲预算 |
| 28 | 数据库历史 | 数据库历史完整保留；优先无损去重、压缩，不静默丢弃历史事实 | session-handoff §4；engineering-guidelines 2026-11-04（压缩段） | 压缩迁移只生成独立候选并全字段比对后才替换；禁止以删除历史冒充无损压缩 |
| 29 | 机会扫描价格防护 | 无效计划（缺入场/止损/目标或几何错误）不进机会列表；触及失效位只撤该周期执行许可，不覆盖原快照 | engineering-guidelines 2026-11-05；audit「本轮确认并处理」机会扫描行 | 过期方向只作历史证据；价位只是扫描时参考，执行前打开详情核验 |
| 30 | 知识百科保护 | 独立页面、入口、URL、内容、搜索、关联阅读、交互保持不变 | 路线图 §1.5；提案 §1/§2/§5；见 §1.3 逐条清单 | G-M02 专属 JS/catalog/资源内容哈希不变 |

---

## 3. 待定参数表

来源为路线图 §17 六项（标「§17」）及本轮文档核对发现的其他未定项。
「未定期间如何推进」遵循路线图 §17 原则：通用合同 + 明确标识 fixture 先行；
未分配额度不私自平均分配；数量建议不自动使用未确认杠杆；市场研究/条件展示不因参数缺失而停摆。

| # | 待定项 | 影响 | 未定期间如何推进 | 来源 |
|---|---|---|---|---|
| 1 | 大宗／美股首批标的及实际工具（含黄金用哪种产品、美股指数工具还是个股） | P08 真实接入、费用与日历 | 通用合同和明确标识的 fixture 先完成；不假定 XAUT=黄金现货；黄金与美股宽基仅工程验证候选，不代表用户已选定 | §17；路线图 §13 P08.1；提案 §10 |
| 2 | 周/日池内市场比例、是否允许跨市场调剂 | P04 实际计划分配 | 预留配置；未分配额度保留为空闲预算，不私自平均分配 | §17；提案 §7 |
| 3 | 3X/4X/5X 是固定值还是上限（含是否采用、能否外推到传统工具） | 产品保证金/杠杆限制 | 记录原意（周线 3X、日线 4X、4h 5X 为讨论中参数）；数量建议不自动使用未确认杠杆；研究现货默认 1X | §17；提案 §1；算法合同 §15；G-R04 |
| 4 | 单计划风险、逆势限额、重试额度 | 数量与风险许可 | 市场研究/条件展示可用；金额/数量建议明确标注「未配置」；逆势额度未配不自动套顺势额度 | §17；算法合同 §15 |
| 5 | 40% 回撤之前及触及后的措施 | 实际风险响应 | 保留用户 40% 阈值；不自动设置 20/30/35% 动作；不生成自动清仓/追加保证金指令 | §17；算法合同 §15；G-R04 |
| 6 | 外部 Key 与数据覆盖（链上/期权/传统资产增强） | 增强证据可用性 | 价格核心独立运行；模块降级且可恢复；缺 Key 返回明确 source_unavailable，不抓未授权端点 | §17；路线图 §12 P07 |
| 7 | 4h EMA 具体参数 | 4h 视图指标配置 | 按算法合同 §3 候选 EMA20/50 做 fixture；写入版本化配置，调参不覆盖旧规则 | 提案 §1「4h 使用 EMA，具体参数未定」 |
| 8 | 两类机会的候选规则数值（等待区 ±0.25 ATR、保护边界 0.50 ATR、突破缓冲 0.10 ATR、追价上限 0.50 ATR、净盈亏比 ≥2 等） | 机会触发/失效几何 | 全部标 `research_only` 试验 fixture（算法合同 A11 原文），运行前冻结、不按收益移动边界；不是已批准风险参数、不是已校准收益标准 | 算法合同 §14 A11 |
| 9 | 时间参数候选（周线等待 2/复核 4/观察 8 根；日线 5/10/20；4h 6/6/18；无进展 0.5 倍价格风险距离） | 机会寿命与时间退出 | 仅作测试与试验起点，不默认认定最优；版本化登记后再调 | 算法合同 §16 A13 |
| 10 | 其余指标候选基线（ATR14 风险尺度、RVOL20、周 RSI14/MACD12/26/9、SMA/EMA 种子与预热、AVWAP 两类锚点） | 各视图默认证据 | 算法合同 §3「候选基线」；写入版本化配置，调参不覆盖旧规则；缺值不填零 | 算法合同 §3、§5、§7 |
| 11 | 执行参考价最大年龄 60 秒 | 执行许可时效 | 验收矩阵列为候选值，须由产品/来源合同明确；明确前按候选 fixture，超龄撤下执行参考许可、保留研究历史 | 验收矩阵 §2 |
| 12 | 规则晋级协议（每族 ≥100 独立 episode、R 口径、95% 区间下界 >0、2 倍成本压力等） | P09 研究晋级 | P09 实验前冻结；样本不足直接标 insufficient_sample；工程交付不等策略晋级 | 验收矩阵 §8 |
| 13 | 黄金执行报价时间口径（用实时价还是仅日线预览） | 黄金执行状态可信度 | 用户尚未答复，不虚构选择；现金留空须提示核实，不显示可执行；日线不当实时执行价 | session-handoff §优先处理 2 |
| 14 | 综合成本 1% 对新工作区/新市场的适用范围 | 成本与数量建模 | CRYPTO 4H+ 沿用现状 1% 可调默认并标假设；新市场不迁移，按产品另建费用模型 | 算法合同 §15（旧 1% 假设不直接迁到所有市场）；README「交易假设」 |
| 15 | 性能 T 目标冻结（扫描 GET p95≤300ms、详情 ≤500ms、缓存切换 ≤1s 等） | P00.2 基线与 P10 收敛 | 属 P00.2 测量并冻结实验条件后执行；本文件不预判成绩、不把候选当当前成绩 | 验收矩阵 §1、§6 |
| 16 | （非参数）可恢复备份定位（pre-strategy-json-compression-20261104.db.gz） | 迁移/回滚前提 | 先定位验证或与用户确认恢复方案；此前不对默认库做迁移、替换等不可逆操作 | session-handoff §优先处理 1 |

---

## 4. 规则版本表

| # | 版本标识 | 内容 | 校验值 / 位置 |
|---|---|---|---|
| 1 | `research-reading-v27` | 当前默认阅读规则，33 个规则模块（model.js、observations.js、reasoning.js、situation_inputs.js、situations.js、condition_transitions.js、situation_transitions.js、momentum.js、classic.js、indicator_context.js、primary_context.js、reading_v18.js、horizons.js、reading_v19.js、model_context.js、reading_v20.js、macro_release_context.js、reading_v21.js、dynamic_horizons.js、reading_v22.js、divergence_context.js、reading_v23.js、evolution_context.js、reading_v24.js、capture_v3.js、compression_context.js、reading_v25.js、capture_v4.js、participation_context.js、reading_v26.js、capture_v5.js、fomc_history.js、reading_v27.js） | 规则文件：`source/app/static/pages/research/`；digest 由 `source/app/services/research_reading_rules.py` content_hash 计算，每份判断留档内嵌 rule_digest 校验；README 版本头与 CHANGELOG（v27/33 模块）；历史校验值：v25 = `8a86bec7f673943c86dca7a9792f092a92ea763ac3484643bd78705298479e07`（audit），v24 = `c8138542…`（tech-debt-execution-20261022，前缀） |
| 2 | 留档回放口径 | 判断留档按保存时原规则版本回放，支持离线重算；历史规则文件按原字节保留，旧版本保持原语义 | README（页面一览末段）；engineering-guidelines 2026-11-05 段；`POST /api/v1/research/readings` 校验 rule_digest（docs/crypto-research-api.md） |
| 3 | `ema-vegas-arrangement-v3` | 当前排列口径：周期齐备后判断 EMA/VEGAS 顺序，价格相对 EMA30 位置与初值敏感度分别记录 | `source/app/schemas/research_technical.py`（formula_version Literal）、`source/app/services/research_technical.py`、`research_vegas.py`；README 页面一览末段 |
| 4 | `research-strategy-parameters-v1` | 条件策略参数合同（wait/holding/cooldown/max_attempts 等） | `source/app/schemas/research_strategy_contract.py` |
| 5 | `frozen-strategy-levels-v1` | 冻结结构价位（入场区/止损/目标/期限）公式版本 | 同上（StrategyLevels.formula_version） |
| 6 | `linear-strategy-risk-reserve-v1` / `linear-aggregate-cost-risk-reserve-v1` | 线性产品数量与风险预留公式版本（含费用回代） | 同上（StrategySizing.formula_version）；`source/app/services/research_strategy_levels.py` |
| 7 | `strategy-shadow-validation-v3` / `shadow-outcome-v3` | 影子策略对照与结果口径（区分活动/影子决策、安全门禁） | docs/tech-debt-execution-20261030「已实施」；`source/app/schemas/strategy_unified.py` ShadowValidationRead（contract_version/outcome_version 逐记录） |
| 8 | 统一策略模型版本 | active = `legacy-cross-horizon-v4-real-momentum`；candidate = `auditable-rules-v3-shadow` | `source/app/schemas/strategy_unified.py` |
| 9 | 策略快照身份 | snapshot_key + payload_hash + rule_version_state（历史快照保留供复核，永不授予执行许可） | `source/app/schemas/strategy_unified.py`；README 机会扫描说明 |
| 10 | `etf-execution-decimal-cent-v2` | ETF 执行计划口径：假设佣金万 2.5/最低 5 元/单边滑点千 1，十进制分核算，每最终订单计一次佣金 | `source/app/schemas/ashare_etf_rebalance.py`、`source/app/services/ashare_etf_rebalance.py`；engineering-guidelines 2026-11-05 段 |
| 11 | `etf-simulation-decimal-input-v6`（v5 同投入/对照规则；v4 及更早不与新口径混比） | ETF 模拟与**单位净值最大回撤**口径：现金流调整单位净值、含交易费用、缺口标 partial/不可用；v5 账户金额回撤不得冒充 v6 净值回撤 | `source/app/schemas/etf_simulation.py`（calculation_version 默认值）；engineering-guidelines（v5/v6 段）；历史 `etf-simulation-decimal-input-v3` 见 docs/tech-debt-execution-20261030 |
| 12 | `etf-holdings-static-common-start-v1` | 固定持仓价格回放口径：从已覆盖持仓共同有行情日开始，缺失拒绝回放，回撤峰谷按时序 | `source/app/schemas/etf_equity_curve.py`、`source/app/services/ashare_etf_equity.py`；engineering-guidelines（持仓回放段） |
| 13 | `account-declarations-v2` / `settlement-selection-v2` | 账户申报与结算选择合同版本（保留 v1 兼容读取） | `source/app/schemas/execution_account_boundaries.py` |
| 14 | PnL 口径版本 metadata | PnL 输出必须包含 realized/unrealized、fees、funding、slippage_cost、equity 和口径版本；各派生值携带 formula_version | AGENTS.md §三；engineering-guidelines「领域不变量」；`source/app/schemas/execution_equity_api.py`（formula_version 字段惯例） |
| 15 | 费用情景合同 | StrategyCostScenario 逐合同登记 entry/exit 费率、滑点与持仓成本预留（version 字段随合同）；旧 1% 综合成本假设不跨市场照搬 | `source/app/schemas/research_strategy_contract.py`；算法合同 §15/§18 A15 |

版本管理原则（冻结）：产品版本（V2.6 / 2.6.0）与规则版本分别管理（README 版本头）；
调参后新增版本化配置，不覆盖旧规则与历史重算结果；新旧规则结果分开登记（路线图 §2、§7 回滚说明）。

---

## 5. 冻结边界声明

### 5.1 冻结后进入 P01 实施的范围

- §1.1 页面结构映射与去向（含退役、合并、嵌入关系）；§1.2 三入口 URL 形态、五视图共享骨架与布局分工。
- §1.3 知识百科保护清单全部条目（G-M02 验收对象）。
- §2 已确认参数表全部条目及其备注边界。
- §4 规则版本表的「版本留存」原则：历史规则/口径/快照按原版本可回放、可核验。
- 路线图 §5 要求：基线阶段不做全仓格式化、不移动文件；回滚只涉及本轮新增文档/配置。

### 5.2 必须用户拍板后才能定的范围

- §3 待定参数表全部 16 项。其中风险与执行类（#3 杠杆语义、#4 单计划风险/逆势/重试、
  #5 回撤动作）在拍板前**禁止**出现在数量建议、自动动作或执行许可中（G-R04）。
- 任何把 research_only 候选值（#8/#9/#10）升格为正式交易参数的决定。
- 权威指南（design-guidelines.md / engineering-guidelines.md / AGENTS.md）的现行范围
  替换文本：实施时按提案 §1 末段同步，但改动需用户 review，本文件不代改。
- 新增/恢复任何指标、策略规则或外部数据源的采购与授权。

### 5.3 文档间口径演进与待裁决项

以下按「不自行裁决」处理：两种表述并存时，列出双方出处，默认推进方式标注
「倾向按较新记录沿用，但需用户确认」，不作为已批准值：

| 事项 | 表述 A | 表述 B | 处理 |
|---|---|---|---|
| BTC 保护成本最终形态 | audit「后续决策与工作」§3：「确定是否暂不评级，或保留固定阈值并明确只是规则假设」（二选一未决） | engineering-guidelines 2026-11-05 段与 session-handoff §4（用户确认口径）：不评级、unrated/data_insufficient | §2 #18 按 B 收录（时间较新的用户确认记录）；若用户意图恢复固定阈值，需另行拍板，届时改列待定 |
| ETF 回测统一方法 | audit「本轮确认并处理」ETF 回测行：「统一回测方法待用户选择」 | audit「用户确认后的后续修正」§2 与 engineering-guidelines v5/v6 段：两组统一整手、佣金、滑点与共同起点 | §2 #7/#10 按 B 收录；旧对照差不得当同口径结论（两表述共同要求） |
| RSI 周期口径 | session-handoff §3：策略动量评分用 RSI 5/20/60 | 算法合同 §3：周线视图辅助证据为「周 RSI14」；技术指标页独立复算 RSI14 | 非同一模块：评分口径（§2 #17）与视图候选指标（§3 #10）分列，实施时禁止混标 |
| 知识百科词条计数 | README：153 个术语 + 4 篇页面指南 | audit 逐页记录：全部 157 个词条 | 一致（153+4=157），§1.3 #4 采用合计口径 |

### 5.4 性质声明

- 本文件是 P00.3 设计阶段产物，不代表任何重构代码已实施、参数已校准或来源已接入
  （路线图 §18：P00—P11 应用实施均未开始）。
- 所有「候选/试验」参数在获得用户确认前不得以任何形式出现在可执行数量、自动动作
  或对外结论中；这正是 G-U01/G-M02 的冻结检测点。
- 本文只新增一个文件；既有未提交变更保持原样，不动运行库、缓存与历史数据库。
