# 技术债清单与执行计划

核查日期：2026-10-09。基线：`6192d96`，源码 V2.3.1。
2026-10-30 增量核查覆盖保留的账户、PnL和复盘后端；用户确认仅本机单用户。最新
结果与未解决项见[本轮执行记录](tech-debt-execution-20261030.md)，以下历史行保留
问题来源，状态以本轮记录为准，不能把旧基线当作当前版本验收。
本表只保留未关闭、观察中和有明确触发条件的事项；旧清单完整保存在
[历史记录](tech-debt-history-20260904.md)。已偿项和本轮证据见
[执行记录](tech-debt-execution-20261009.md)（2026-10-09 首批）与
[执行记录](tech-debt-execution-20261011.md)（E9 冷读边界）。

优先级：P1 影响工程保障或正确性；P2 可计划的改进；P3 补充验证。
状态：OPEN、OBSERVING、CONDITIONAL、DEFERRED。没有证据不得关闭；历史测试通过
记录不能替代当前代码验证。功能规划与已有功能的技术债分开管理。

## 当前待办

### 2026-12-15 颈线补查父级重复取数

相邻周期颈线补查在低周期历史完成后，不再重新向来源请求父级 K 线。仅当父级已发布快照新鲜（缓存未过期、检测器版本一致、窗口连续同源且已收盘）时，复用该已发布窗口重建结构并补颈线细化；缓存缺失、过期或规则不符时回退原有取源路径。锚点、外带与确认时钟保持原窗口不变，来源失败仍保留 LKG。本批只做相关测试与三个形态结构页的自有实例门禁，未重跑全仓。[本批报告](../reports/band-history-reuse-20261215/REPORT.md)。

### 2026-12-13 工作区计划与预算

已修复已结束判断仍可写入新计划、跨标的或周期错误关联、重开后旧记录覆盖新版本，以及判断结束或另存后无法释放旧预留的问题。按当前机会读回最新计划，旧版预留单列并核验释放前后状态。[全量验证与归档证据](../reports/workspace-eligibility-20261213/REPORT.md)。

日线和 4H 的真实正例仍需新证据。推迟目标选取时点的事后回放新增通过数为零，保留现行规则。[回放口径和限制](../reports/target-cutoff-20261213/REPORT.md)。

### 2026-12-13 真实数据采集与展示

| 子项 | 结论 | 来源 → 发布 → 屏幕 |
| --- | --- | --- |
| BTC 冷启动重复连接 | CLOSED | 同来源请求复用连接和已校验的 TLS 配置。隔离空库首张有效图表从 26.033 秒降至 7.364、7.617 秒，含稳定等待为 8.383、8.626 秒。两轮均有 4/6 来源、20/34 端点、6 行期限矩阵。保留整批发布与来源退避。 |
| B3/U6 新闻逐源采集、读取及失败保留 | CLOSED | 七个启用来源通过统一网络配置。直连和代理 14 条路径、应用自动路由 7 条路径逐一核对入库、API、页面和故障保旧。混合采集三轮处理 130、0、130 条，断网时保留原 12 条页面记录。 |
| 运行证据隔离 | CLOSED | 工作区缩放截图随本次报告保存，避免验证覆盖其他批次。 |
| B3/U6 来源覆盖及持续更新 | OPEN | Bybit 403、Binance 451 按原策略退避。Blockworks 直连间歇失败，源内最新发布时间仍为 2026-01-07。历史深度、其他宏观源及日用实例长期更新仍待验。 |

[BTC 实测与门禁](../reports/debt-btc-20261213/REPORT.md) · [新闻实测与复现](../reports/debt-news-20261213/REPORT.md)。
以下日期记录按各自版本保留。PostgreSQL、多进程、可选第三方指标库及 CSS 构建仍按原触发条件处理。

### 历史核查

2026-12-02 技术债批：工作区全窗口输入修订检测、同根晚响应发布保护、成功回执输入身份
三项已关闭。验证：同应用代码全量 pytest 11,223 passed / 5 skipped / 0 failed；随后仅
修复浏览器验证输入及新增来源证据，相关增量 20 passed；7/7 冷启动、7/7 SPA、3/3 压测。
初次页面门禁的两工作区空库失败保留，显式 fixture 模式补齐确定性内容后复验，不降低
真实内容断言；server-data 模式不注入。当前全量基线与增量结果分列于
[本批报告](../reports/debt-input-revision-20261202/REPORT.md)。

B3 的 Cointelegraph、NewsBTC、U.Today 已补齐 direct/proxy 隔离取数、落库和读回，
分别每路径 20/10/20 条；当前启用的 7 个新闻源均有带日期的隔离取数证据，不能由此
推定当前持续采集、所有宏观来源、发布到页面或失败 LKG 全部通过。守卫及证据文件
`source/tests/fixtures/tech-debt/b3_probe_20261202.json` 已登记；B3/U6 整体保持 OPEN。

| 本批项 | 状态 | 用户可见结果与边界 |
| --- | --- | --- |
| WS-input-revision | CLOSED | 窗口内任一 OHLCV、来源或可知时钟修订可触发刷新；writer 内重查行情和标的合同，拒绝旧计算。只覆盖已入库修订，不主动发现尚未重采的上游修订。 |
| WS-refresh-receipt | CLOSED | 冷读取源后回执记录实际发布输入身份，保留原请求去重身份；旧发布及计划不改写。 |
| UI-workspace-gate | CLOSED | fixture 模式补齐两工作区内容和 SPA 覆盖；检验六指标绘图、结构与价格 K 线、研判文字，展开后全页截图。不是实时来源验收。 |


2026-11-30 复核关闭 BTC 期权测试的日期依赖。此前记为“期权环境性失败”的 12 项
已用同一应用代码、隔离空库和关闭实时采集的实例复现。10 项浏览器用例把运行当天
作为固定 11 月 27 日到期合约的快照日期；另 2 项 OKX 新挂牌用例只移动了行情时间，
到期后的合约已不满足目录补读条件。历史场景现共用到期前的 UTC 观测时刻；
新挂牌场景同时更新合约代码和目录到期时刻。13 个相关模块修复前 331 过、12 失败，
修复后 343 过、0 失败。本次为增量验证。

2026-10-30 状态覆盖：E5/I1 当前为条件触发，现不支持PostgreSQL空库迁移；E7 已分批
格式化并通过维护范围检查。B3 的技术分析与ETF自动取源分别取得隔离真实数据证据，
仍须持续观察其他工作流。T2 的可选第三方指标对照已在独立环境运行，默认环境的缺包
skip保留。U7 根文本token已修正，透明叠层等剩余情况仍需核查。I2已恢复两项有效测试，
原stash及其余语义核对保留。账户登记事件的数据库级追加保护已在用户确认备份与停用后
安装到默认库并复核；黄金迟到请求覆盖修复和监控过期证据保护已按现行合同落地。
宏观同步已有事务失败与超时边界，告警与结构预计算的行情外呼已移出写锁；冷启动及其他
预计算、指标取源仍可能持有写锁，指标十进制边界
仍需清偿。T5已有43条扫描及分类；U6已有BTC四图和Blockworks单源真实截图，不能代表
全部图表和来源。新闻来源时间现保留口径并提示陈旧，详见本轮记录。
直接写入口、告警冷读、策略冷缓存、数据库异常与内存缓存提交边界已分批修复；实时K线
和标记价格竞争、布林带Decimal、黄金金额及旧示例入口也已修复。统一策略多周期重算、
其余启发式默认值和其他持锁外呼仍未关闭；缺失策略时直接合成上下文分数的回退已移除。
9081项全量基线早于后一批修复，不能代表
后续源码版本的完整验收。
黄金工作台的现金、时钟、策略表单、图表身份与宏观来源门禁也已按本轮记录修复；
用户已确认未填写现金按“待核实”处理，且不显示执行状态；无真实输入时不生成示例建议。
RSI按Wilder公式计算，涨跌平均值均为零时不定义数值；黄金图表和后台统一平滑，旧指标
观察保留，新版本及输入身份另行记录。
黄金%B/CCI在分母为零时留空，有效指标零值保留；共享请求取消后等待生产者释放资源，
Gate先直连再按需尝试代理。已发布扫描中存在的旧方向标记为历史且不可执行；后台发布
缺少旧方向的过期索引时仍有单元级历史保留缺口。最新全量与增量验收见本轮记录。
复盘GET只读旧结果并跟踪后台刷新，更新受writer事务保护；策略周期重算发生异常时整批
回滚并保留已发布快照，策略重算内部的复盘更新仍需缩短持锁时间。价格观察已升级为
同源连续闭合K线、可核验输入和Decimal的版本化口径，旧未核验结果保留但不计入统计；
旧表唯一键不含口径版本，现由独立版本化表保存事后估算并保留旧记录；默认库经备份与
停机后已迁移，本次无符合条件的旧策略信号可回算。假设入场不等于实际成交，历史来源修订在当时是否
可知仍无法证明。读取前固定刷新回执，避免
读取期间任务完成时把旧结果标为完成。
短周期闭合和周线UTC对齐已按真实Gate行情修正，六周期隔离实测及来源日志见执行记录。
六周期分析准备已在writer外以最多3个独立读session并发取源；旧统一快照缺少周期价格时
不再当成可用结论。策略重算和审计发布仍需拆分，历史全来源血缘仍未闭合。
机会扫描的后台任务状态和已发布矩阵现并行读取，状态接口不可用时可继续显示已完成
品种；任务结束后重读，离页中断。最新全量测试的失败与增量验证以本轮执行记录为准。
兼容策略已按用户决定停用未经校准的胜率，采用原触发条件与最低盈亏比，并隔离旧规则
快照；背离数据不足不会再作为中性或完整数据参与当前策略和监控摘要。原始旧缓存与
已冻结计划保留，新版实测和当前门禁状态以本轮执行记录为准。
SQLite会话初始化失败遗留写锁状态的问题已修复，取消事务明确回滚；隔离验证覆盖真实
写入和监控只读，当前整体验收状态见执行记录。旧stash跟踪文件与六个未跟踪测试已按
当前合同核对；保留监控的刷新竞态已单独修复，旧宏观同步超时仍待处理。原stash保留。
分析刷新已在候选行情发布前复核交易对映射与并发K线变化，不使用早于本轮输入身份的
共享缓存；已有快照与历史标的映射之间的完整血缘仍需单独处理。
告警预计算与分析复用上述采集边界；批量K线更新会刷新会话旧对象，避免以旧值生成
快照。结构预计算也移出取源；短行情只补同来源记录，缺少新鲜已收盘数据保留旧快照。
结构和告警计算仍在写事务内，该修复不覆盖旧冷启动中仍在写事务里的取源。

| ID | 优先级 / 状态 | 核查结果 | 下一步与验收 |
|---|---|---|---|
| E5 | P2 / CONDITIONAL | 初始 Alembic 迁移引用不存在的 `source/db/schema.sql`，也缺少 Alembic 配置。当前用户确认本机单用户SQLite，不能据此声称PostgreSQL历史迁移可重建。 | 若将来需要PostgreSQL，先独立核对12个迁移与ORM差异，建立空库和旧版本升级测试，再选择历史基线或新版本边界。当前不操作运行库。 |
| I2 | P1 / DONE（2026-11-17） | 宏观同步超时不一致已修：`services/macro/sync_pipeline.py::run_macro_sync` prepare 无 writer 取源、短 publish 事务内重查输入身份、整批 `macro_sync_batch_timeout_seconds=180s` 有界 + `_assert_no_ambient_writer` 防穿透（`tests/test_macro_sync_pipeline.py` + `test_macro_failure_boundaries.py` 28 项）。旧 stash 原对象保留未 pop。 | 保持 DONE；慢来源/取消/旧快照回归由上述 28 项守卫。 |
| B3 | P2 / OPEN（2026-11-25 增量：+3 源） | ETF、技术分析及BTC衍生品已有隔离真实worker证据；宏观单个FRED来源和Blockworks新闻也有独立实测。**2026-11-25 新增**：TheBlock/Decrypt/Fed Press 三源隔离实抓各 20 条落库（最新鲜 ~1.5h 前），证据 `source/tests/fixtures/tech-debt/b3_probe_20261125.json`，守卫 `tests/test_b3_source_isolation_status.py`（目录变化即失败；其余未验源在 KNOWN_UNVERIFIED 如实挂账）。proxy 本机无配置，direct-only 如实记录。 | 继续按来源用隔离空库核对真实数据、终态、日志和快照换代；失败显示可恢复错误并保留旧值。 |
| T2 | P3 / CONDITIONAL | 已恢复现行筹码模块测试；pandas-ta/TA-Lib 三个对照测试仍依赖可选库。**2026-11-17 残留清偿**：`AShareETFQuote` 价格维 Decimal 端到端（`to_decimal_or_none` + `to_dict` 十进制字符串）、`NavSeries.points` 存层 Decimal（`__post_init__` + `_as_price` 兼容归一）。 | 核心 Decimal 指标测试始终运行；可支持的第三方组合安装后执行对照。skip 注明缺失依赖，不豁免生产公式测试。 |
| T3邻接 | P2 / DONE（2026-11-17） | 黄金执行引擎三项已迁移：`Candle` OHLCV + `IndicatorSnapshot.close/ema_*/atr_14` + `_ema/_atr/_pct_change` Decimal 精确计算；indicators 载荷 JSON 边界十进制字符串；无量纲（rsi/%B/cci/收益率/阈值）保持 float。`float_caliber.py` 已登记 + `ADJACENT_OPEN_ITEMS` 清空 + 守卫更新（36 项过）。 | 保持 DONE；`gold_direction._num()` 价格比较仍 float 中间量（无量纲输出），登记在册，不进金额计算。 |
| T5-residual | P2 / DONE（2026-11-17）；旧直写路径 **CLOSED（2026-11-28）**；strategy 兜底 writer **CLOSED（2026-11-28 债批，见 T5-strategy-split 行）** | strategy_unified 已读写分离：worker 新增 `strategy_unified` 分支（读 session 构建 + `write_journal`/`session_source=db_manager` 六周期独立读 + 短 writer 发布）；`_execute_task` 新增 `unified_payload` 直发通道（40 项过）。**2026-11-28**：`indicator_monitoring` 死直写路径全量删除——17 个孤儿方法（prepare/apply 两阶段同步家族 13 个 + `_atr_ema/_tr/_macd/_adx/_flush_health_rows` 等）、3 个孤儿 dataclass（`PreparedSyncBatch` 族）、6 个孤儿 import，净 -614 行（2896→2282）；词边界孤儿复扫收敛为 NONE。消费者 273 项测试 + `app.main` import + compileall + 改动范围 Ruff 全过。**该残留已关闭**：2026-11-28 的 T5-strategy-split 已将 strategy 构建移至读 session，writer 仅应用 journal 并发布；本轮代码复核确认两条分支均已接线，详见下方两条 CLOSED 记录。 | 不再派发已完成的 strategy 拆分；删除的 prepare/apply 家族不得从 git 历史恢复；兼容直调路径边界见 T5-strategy-split。 |
| T5 | P3 / DONE（2026-11-25） | 已复现旧请求取消时清除新反馈。CSS 统一定义反馈时长，数值和状态各自跟踪对应动画的完成、取消和替换。 | Chromium 回归覆盖同类重入、两类并发、修改时长、运行中切换减少动态效果。 |
| U6 | P3 / OPEN（2026-11-25 增量：7 页 server-data 全过） | BTC隔离真实六源、四图及Blockworks单源20条旧新闻已有完整截图。**2026-11-25**：精简库（12.68MiB 快照复制，非全库拷贝）+ 自起后端实例（已回收）跑 server-data 全量，7/7 冷启动 + 5/5 SPA，0 console/pageerror，2560×1440 fullPage；`market-context` 与 `/traditional` 首份现行截图落盘。如实挂账：首轮冷启动 BTC 页 `no-rendered-derivatives-data` 失败 1 次（快照冷 + 验证 profile 无预计算），升温后 5 charts 通过。 | 有相应真实数据后等待API settle并展开内容，2560×1440 fullPage核对遗漏图表、来源和新鲜度。 |
| U7 | P2 / DONE（2026-11-28 三项残留收口） | [18组根表面对比度](contrast-baseline-20261009.md)根 token 基线仍有效。**2026-11-25**：computed-style 实测 7 页 297 采样 0 失败（含展开态下拉项、临时 aria-disabled 禁用态、hover/focus），修 1 真 fail：`--warning/--warm #9b6a25→#7f5718`，守卫 `tests/test_editorial_warning_contrast.py`。**2026-11-28 收口三项残留**：① tertiary 4 组 REVIEW 实为文档过期（`--text-tertiary` 早经加深为 `#6b6374`，六根表面最低 4.709:1）；按当前 token 重算 18 组全 PASS 并更新基线文档，`test_root_text_tokens_pass_small_text_threshold`（18 组参数化）钉住防回退。② 65 个渐变人工项转确定性判定：新探针 `scripts/u7_gradient_probe_20261128.py` 按停靠色候选集合合成实测 7 页 70 个渐变文字项，worst-case 最低 5.09:1，**0 fail / 0 partial / 0 manual**，证据 `source/reports/u7/u7_gradient_20261128.json`（git 忽略，仅本地）。③ `shell-scrim` 为纯装饰遮罩（无文字压于其上，WCAG 1.4.3/1.4.11 不适用），移动端窄栏按 2026-10-24 用户决定不在专项范围，分析判定记入基线文档。 | 保持 DONE；新增/改 token 时守卫自动覆盖；新渐变组件可复用 20261128 探针复测。 |
| I1 | P2 / CONDITIONAL | SQLite writer lock 仅单进程有效；当前本地单进程。 | 多进程/远程部署立项时先做 E5，再迁移 PostgreSQL并验证事务/并发/回放；当前不切换数据库。 |
| T7 | P3 / DEFERRED | CSS 关键路径拆分不执行：无构建管线，本地收益不足，人工拆分有级联风险。 | 网络分发或构建管线引入时重测 FCP/LCP 和资源瓶颈，再决定。 |
| E7 | P2 / DONE（维护范围） | 经用户确认按app/tests/scripts分批格式化203个历史Python文件，逐文件AST前后一致；维护范围Ruff格式检查通过。 | 保留范围限制，vendor、runtime、cache和data不纳入。后续使用pre-commit防回归。 |
| O1 | P3 / OBSERVING（2026-11-25） | BTC 指南已复现长按空格重复切换，已消除按键重复及 350ms 点击屏蔽。诊断脚本改测在役页，失败时输出刷新前后的事件及非零退出码。 | 按键、独立点击和刷新回归通过，桌面展开偏好连续 12 轮恢复。10 月套件内偶发失败与本次复现是否同因仍待现场证据。 |
| 压测入口 | P1 / DONE（2026-11-25） | V3.0 压测脚本缺少入口和汇总，非法页面也返回成功。已恢复 CLI 与失败退出码，空选择会报错。默认浏览器门禁使用临时 BTC 目录身份 fixture，使空库能通过真实环境接口读取；指定源库时继续走精简复制。 | 离线目录与精简源库均跑通 7 页冷启动、5 页 SPA 及 3 页压力测试，各 56 次压力操作。两种执行均使用 BTC 衍生品页面 fixture。 |
| WS-degrade-guard | P1 / **CLOSED（2026-11-29，读写两侧）** | workspace job 能力降级分支缺 LKG 保护：`series_bar_calendar_not_supported`（OKX 原生日线混入 1Dutc，B3 追新批实测）降级发布时混相序列**顶掉健康发布头**。修复 = `_compute_closure._compute` 降级分支加 `_published_head_exists` 检查：有头拒绝降级结果（`degraded_result_preserves_previous_publication`，旧头保留），无头维持首次降级发布；与 `strategy_unified.ensure_degraded_does_not_replace_lkg` 同语义对齐。回归 `tests/test_workspace_degrade_guard.py` 2 项。**读侧半边**：GET 命中既有头时适配层投影 series/observations 不过滤合同相位——归档污染仍会上屏；修复 = 日线投影前`bar_open_phase_is_valid` 过滤（周线留裁决 #4，避免误伤已登记双相位与既有 fixture），回归 `test_published_view_projects_only_contract_phase_rows`。 | 独立复核以真实可读降级头重放：清洗并补入更新末根后自动换头，混相守卫保留可读旧头；单改末根成交量且来源、根数、时间不变时 GET 无任务。同根修订检测已由本批 WS-input-revision 关闭；摄取身份与周线相位剩余范围仍按裁决 #4 独立验收。 |

| T5-strategy-split | P2 / **CLOSED（2026-11-28 债批）** | strategy（非 unified）worker 分支读写分离落地：构建移入读 session（`StrategySignalService.build_bundle_for_publish`，事实写入 defer 进 `StrategyWriteJournal`），writer 短事务做 `journal.apply` + `publish_prebuilt_bundle` 发布，写锁内无网络；构建失败走 `write_error_snapshot`（有 ready LKG 保留、无则写 error，与 refresh_bundle except 同语义）。策略快照 cost_ms 口径不变。回归测试 `tests/test_strategy_worker_lane_split.py` 4 项（构建期 `_writer_depth==0` / journal 事实在 writer 事务内落库 / error 快照 LKG 语义 ×2）。改动范围 Ruff 0；全量 pytest + verify_pages 门禁见债批报告。 | 旧兜底分支已删除；`refresh_bundle` 直调路径保留作兼容（行为逐字段不变）。 |
| T5-unified-lane | P1 / **CLOSED（2026-11-28 同日卡）** | worker 的 `strategy_unified` 分支（precompute_worker.py:277）创建 journal 并在构建期收集 defer 意图，但**全应用唯一 `journal.apply` 在 rebuild_job.py:175（refresh job lane）**——worker lane 发布快照时 deferred 的 setup/signal 事实**条件性丢失**（触发条件 = 构建路径经 `StrategySignalService` 产生持久化意图时；unified 目录自身零 defer，故仅在候选 setup/signal 命中持久化分支时发生）。2026-11-28 债批实现 strategy 分支时发现。 | **已修复（2026-11-28）**：worker unified 分支接线 `InputIdentityRecorder` + writer 阶段 `verify_inputs_unchanged`（skip journal 自写键）→ `journal.apply` → 发布；输入漂移原样上抛由失败通道登记（事务整体回滚保旧快照，与 rebuild_job 同语义）。回归 `test_unified_lane_applies_journal_facts_before_publish`（probe 行随快照同事务落库）。全量 pytest 11,064 过（12 期权环境性 + 1 并发 flaky 隔离复跑通过，均与本改动无关）+ verify_pages 7/7。 |

| P10-T | P1 / DONE（2026-11-18） | P10 退役 7 页后遗留 82 个浏览器测试模块仍在测退役页（其中 46 个 import 已被 `4fd78bd` 删除的 `test_research_browser`），导致 `pytest tests/` **整体收集失败、0 测试可跑**，CI 全量门禁长期失效。已退役 82 个模块；4 个共享基础设施模块（workbench contract / strategy_operator / automatic_updates / snapshot_time）保留 helpers 只删退役页测试；stress_test 场景 7→3 并删死代码。新增 2 项守卫禁止新增退役页消费者。 | 收集 46 errors → **10,640 collected / 0 errors**；守卫 5 项过；改动范围 Ruff 0。证据见 `source/reports/tech-debt-p10-test-recovery-20261118/REPORT.md`。恢复退役页时须按新合同重写测试，不能从 git 直接恢复旧断言。 |

## 优化执行顺序

1. **本轮工程基础闭环**：E1 根 CI、E2 工程规范、E3 提交门禁、E4 隔离验证生命周期、E6 包说明、E8 宏观概览测试网络隔离；清偿 T2 失效筹码测试、T4 缓存路径分叉。I2 已完成只读差异台账。实现与实测见执行记录（2026-10-09）。
2. **数据正确性与可重建性**：E9 冷读/发布边界已偿清（job 回执/去重/读写拆分/真实闭环，见 2026-10-11 执行记录）；I2 按现行合同判断 stash 增量。E5只在改变本机单用户部署约束时触发；B3用隔离worker逐来源验证。
3. **质量证据**：U6/U7/T5 分别以满载样本、对比度矩阵、动效定位清单验收；O1 由失败证据驱动定位。
4. **条件触发**：T2 第三方对照、I1 多进程、T7 CSS 构建管线，在对应条件满足时扩大范围；E7维护范围批次已完成。

每批限定文件与验收口径，执行改动范围Ruff、语法/编译和相关pytest；完整回归按工程
规范的风险分级触发。实例自己启动并回收，未经实测不改为CLOSED。

## 产品路线图边界

通用成交账本、AVG_COST/FIFO、账户级 PnL、多币种费用和成交驱动复盘是原始目标与
研究终端之间的产品缺口，应独立定义合同、迁移和回放，不借技术债清理直接接入下单或
账户额度计算。BTC 波动率保持 RESEARCH_ONLY / SHADOW，不自动晋级正式决策输入。

## 2026-12-02 UX 审计修复批

主线：历史触发与当前有效性分开、加载中可立即切页、自动重读不打断操作。
证据见 [本批报告](../reports/ux-optimization-20261202/REPORT.md)。本批未宣称整个技术债
台账清零，也未用 fixture 通过替代真实源可用性。

| 审计项 | 状态 | 用户可见结果／保留边界 |
|---|---|---|
| UX-01 | DONE（语义及权限边界） | 曾触发、确认时刻及当前核验分离；新计划后端复核，旧发布等待后台生成证明。目标算法和 episode 跨版本决策不扩展。 |
| UX-02 | DONE | 慢附属请求期间切页 4075/4140 → 204/196 ms；迟到成功／失败不覆盖新页，全站冷启及 SPA 通过。 |
| UX-03 | DONE（报价路由）；SOURCE_OBSERVING | OKX last 与 mark 分离，空值不冒充历史。XQQQ 真实上屏；XAUT 源时刻领先本地 1.755 秒被拒，待时钟核对；direct 超时、proxy 可达如实保留。 |
| UX-04 | DONE | BTC 重复空态不销毁菜单，3/3 实测保持；有效数据恢复仍单独验证。 |
| UX-05 | DONE | 环境首绘等 CSS 就绪，位移约 0.2175 → 0.0000194。 |
| UX-06 | DONE | 结构标签完整价格换行，原碰撞布局及引导线保留。 |
| UX-07 | DONE | Vegas 图例／tooltip 标明各 EMA 周期，六图隐藏／恢复复测通过。 |

验证口径：全量基线 11255 passed / 5 failed / 6 skipped；五项旧测试合同修正后相关
增量 56 passed，未冒称最终全量重跑零失败。全站 7 冷启＋7 SPA、56 次压力操作通过；
真实数据控件 117/117 执行成功。BTC 缓存硬过期仍属 U6/B3 数据缺口，不能把空态成功
记为真实期权图表通过。详情、代码身份及回收证据以本批报告为准。

### 同日续验：真实报价与当前期权数据

[续验报告](../reports/data-recovery-20261202/REPORT.md)：XAUT、XQQQ 均真实上屏；当次
未来时间戳拒绝不等于持续时钟故障，校验阈值不变。新增受控错误码与时钟日志，相关
20 项测试通过。UX-03 路由修复保持 DONE，偶发来源异常继续由现有退避与新诊断承接。

U6/B3 新增 BTC 空库→自动刷新→live 发布→32 点 OI/IV、6 行期限矩阵的真实证据。
上轮不能恢复的直接原因是验证环境关闭 BTC live，不是 worker=none。当前 4/6 来源、
20/34 端点可用；Bybit 403、Binance 451 保留退避，空库历史缺口未关闭。首次稳定取证
14.210 秒（含 1 秒等待）仍超过 10 秒目标，暖读/SPA 本批未测。下一性能卡先评估
主来源完成后的部分发布，不重做已通过的报价路由与空态交互修复。
