# 交易有效性审查记录（2026-11-16 · 页面组 1：机会扫描 / BTC 衍生品 / 监控总览）

按 session-handoff-20261111.md 优先项 3 执行：Playwright 2560×1440 逐页核对真实数据与
明确标识的构造边界场景，重点为报价时间、数据来源、计算口径、执行条件与可解释性。
本轮为只读审查，未修改任何源码/测试/配置；发现的缺陷留给主会话处理。
所有标注「构造输入」的场景仅验证系统对输入的处理，不代表真实市场出现过该情形。

## ① P0 / P1 发现（会给出错误交易结论或口径错误的问题）

**本轮 P0：无。**

### P1-1 机会扫描详情抽屉：null/零价/几何无效的 READY 计划仍渲染「可按计划执行」+ 杠杆卡片

需求要求「null/0 价位不得渲染带杠杆卡片」。该约束在矩阵层（`executionLevels.js`
`hasValidExecutionLevels`）与扫描接口层（`scan_safety.guard_scan_execution`）成立，
2026-11-05 也记录为「浏览器和扫描接口均要求入场、止损、首目标与周期目标为有效正数且
方向关系正确」。但**详情抽屉（`renderPeriodOpportunity.js`）只检查
`entry_zone?.length`，不校验价位有效性与方向几何**。三种构造输入（统一策略快照
`opportunity_decisions[tf]` 为 READY/allow/levels_active）均渲染出可执行卡片：

| 构造输入 | 抽屉渲染结果 |
| --- | --- |
| `entry_zone=[null]`，其余价位有效 | 「做多机会 · 可按计划执行」，入场区间「—」，「模型杠杆参考 · 建议 3×」 |
| `entry_zone=["0","0"]`、止损 `-5`、目标 `0` | 「可按计划执行」，入场区间「0.00 – 0.00」、失效参考「-5.00」，「建议 3×」 |
| LONG 但止损 65,000 > 入场 64,000、目标 63,000/62,000 均低于入场（方向关系违反） | 「可按计划执行」，四个价位照常展示，「建议 3×」 |

证据：`source/reports/trading-validity-20261116-strategy-derivatives/05-strategy-drawer-null-entry.png`、
同目录 `strategy_constructed_result.json`（checks “null entry / zero entry / bad geometry”）。
暴露面评估：主产出链路 `period_opportunity.py` 在置 READY 前已做几何与盈亏比校验，
正常发布快照不会携带畸形 READY 计划；该缺口需要畸形已发布快照（历史快照、写入异常、
旧规则残留）才会到达用户。它正是执行读取路径上最后一道显示防线，出现时会直接给出
「可按计划执行 + 建议 3×」的错误执行结论。

### P1-2 监控总览：跨页核验注记（cross_page_check）与全局方向 canonical 摘要已无渲染入口

后端契约完整：`cross_page_consistency.py` 的 `compare_published_conclusions` /
`apply_check_to_monitoring_summary` 仍计算 canonical 方向（永远以统一策略为准、
rival verdict 不进 headline）并把 `cross_page_check`（conflict / timeframe_divergence /
unconfirmed / stale_sources / aligned）随 `/monitoring/dashboard` 下发；本轮以最小
复现脚本逐态验证（conflict 时 headline 仍为「BTC 日线判断偏多。」、冲突消息进
main_conflict；4H 分歧、WAIT、快照不同步各有独立状态与消息）。

但前端消费链断开：

- `main.js` 把 monitoring-overview 挂载到 `monitoringHome.js`（宏观环境/市场表现/
  资产研究三段），该页只请求 `/monitoring/macro-overview` 与 `/research/market-overview`，
  不请求 `/monitoring/dashboard`；
- 唯一渲染 `cross_page_check` 注记与「全局市场摘要」的 `pages/monitoring.js`
  **未被任何页面挂载**（全仓检索仅 gold_v5.js 注释提及），属遗留代码；
- `strategy/adapter.js` 把 `terminal_summary` 存为 `terminal_summary_external`，
  但没有任何渲染器消费它。

结果：用户在监控总览页看不到「监控技术面与统一策略方向冲突 / 日线与 4H 分歧」的
显性核验注记，跨页闭环（UI3-JOUR-001、AGENTS「不另发交易方向」）在 UI 上落空。
后端 canonical 复现证据见「审查方法」一节；页面证据见 `15-monitoring-real.png` 及
monitoring_result.json 中 `[finding-evidence] cross_page_check note NOT rendered`。

## ② 发现与证据表

| 级别 | 页面 | 发现 | 证据 |
| --- | --- | --- | --- |
| P1 | 机会扫描 | 详情抽屉对 null/零价/几何违反的 READY 计划仍渲染可执行 + 杠杆卡片（详见 P1-1） | `05-strategy-drawer-null-entry.png`；`strategy_constructed_result.json` |
| P1 | 监控总览 | cross_page_check 与全局方向 canonical 摘要无渲染入口（详见 P1-2） | `15-monitoring-real.png`；cross_page_consistency 最小复现输出 |
| P2 | 机会扫描 | 四态语义缺口：真实 WAIT_LEVELS 单元（有方向缺价位）被服务端清空方向后按 idle 渲染「无机会」，与同屏结论行「另有 N 格已有方向但进出场价位待补齐」矛盾；设计注释中的 plan 态（「—」/「计划待核验」）经真实 API 不可达（`scan_safety` 会先把 qualified+价位无效单元撤成 pending「数据准备中」，`opportunity_scanner` 对非合格单元把 direction 归一为 WAIT/「无机会」）。结论方向保守，但形成中的方向被「无机会」掩盖 | 真实扫描接口 3 格 WAIT_LEVELS（BNB 1d、ETH 1w、ETH 1d）显示「无机会」；`strategy_constructed_result.json` 中 `[finding-evidence] WAIT_LEVELS cell renders same as idle`；`03-strategy-constructed-matrix.png` |
| P2 | 机会扫描 | 杠杆数字全链路未标注「未计入账户资金/组合风险」：扫描卡「模型杠杆 N×」（title 仅「模型杠杆参考」）、抽屉「模型杠杆参考 · 建议 N×」、leverage_reason 只有止损冲击/预算/强平缓冲。全仓检索 `未计入账户资金`/`组合风险` 无命中。杠杆口径是单仓保证金数学，不含账户权益与组合风险，存在被读作账户级仓位建议的空间 | `04-strategy-drawer-qualified-long.png`；`strategy_constructed_result.json`（`[finding-evidence] … caveat absent`） |
| P2 | 机会扫描 | plan 态与数据 pending 态共用 `scan-cell-pending` 虚线扫光样式（同一 class），「有方向缺价位」与「数据准备中」视觉不可分，仅主文本「—」/副文本不同 | 构造矩阵截图 `03-strategy-constructed-matrix.png`（ETH 1d 计划待核验 vs ETH 1w 数据准备中同样式） |
| P2 | 机会扫描 | 报价过期暂停执行存在短暂恢复窗口：`price_valid_until` 过期后 0ms 定时器正确 suspendPrice，但 automatic.readNow() 重读仍声称 READY 的 payload 会先恢复「可按计划执行」再被下一定时器暂停（构造场景在 ~0.85s 采样捕获到恢复窗口；1s/3s/8s 复测稳定为「执行数据待更新」）。真实读路径 `price_guard` 不会以过期报价返回 READY payload，实际暴露面小，属防御纵深缺口 | `08-strategy-drawer-expired-quote.png`（复测稳定态）；`strategy_constructed_result.json` S9 |
| 通过 | 机会扫描 | 四态核心语义、8 位小数上限、扫描参考价 vs 详情核价可解释性、旧快照历史化不可执行、按周期失效撤权：见逐页记录 | `03/03b/04/06/07` 各截图 |
| 通过 | BTC 衍生品 | 期限矩阵缺失/空值/布尔 → 待确认（不渲染方向平衡）；真实零值 → 方向平衡；RR 来源未知 → Delta 来源待确认；保护成本只给可核验估算且明示「暂不评价贵便宜」（1.5%/3% 阈值口径已不存在于前端/服务端文案） | `12/14-btc-*.png`；`btc_constructed_result.json` |
| 通过 | 监控总览 | 旧快照标「正在更新/上次数据」、缺项按 availability 渲染（—/尚无有效观测）、availability 标记文本不进入读数、真实零值保留：见逐页记录 | `15/16/17/18-monitoring-*.png` |

## ③ 逐页记录

| 导航页 | 实际检查 | 尚未证明 |
| --- | --- | --- |
| 机会扫描（/strategy-page） | 真实数据：15 格全部计算完成但均未过门槛（12 格 NO_DIRECTION + 3 格 WAIT_LEVELS），矩阵结论行、状态行（快照年龄/单元计数）与格子一致；打开 BTC 1w 详情确认「无交易机会」与判断依据、证据列。构造矩阵（明确标识）：pending 虚线无字形「数据准备中」/ idle 实线「无机会」/ stale「上次：做多 · 数据更新中」（禁点 + tooltip「上次方向已过期，不代表当前交易许可」）/ qualified「做多/做空 + 方向图标」/ plan「— · 计划待核验」（禁点）五类渲染各自成立；排行卡 8 位小数（64,000.12345679）、门禁原因 tooltip（综合评分不足/进出场价位待确认等）、矩阵结论行区分「没方向」与「价位待补」。详情抽屉（构造）：做多/做空计划的入场/止损/首目标/周期目标正值与方向关系正确、盈亏比 2.4:1 与 1.6:1、目标来源标注、8 位小数、杠杆「建议 3×」及 leverage_reason；footer「策略快照/价格截至」时间戳与排行卡「N 分钟前扫描 + 该评分生成时间，抽屉显示当前快照，两者可能不同代」共同构成扫描参考价 vs 详情核价的可解释链。构造边界：null/零价/几何违反的 READY 计划在抽屉漏检（P1-1）；1d 触及失效位（SETUP_INVALIDATED）时仅该周期撤权、1w 保留可执行；旧快照（stale + historical_plan）显示「上次交易计划/旧快照 · 等待更新」保留历史价位且杠杆「暂不使用」、不可执行。服务端最小复现：`reconcile_cached_strategy` 对穿越 66000.5 失效位的 1d 做空计划置 SETUP_INVALIDATED/observe/清空价位，1w、4h 保留 READY/allow，原快照不被改写。 | 新鲜真实快照产生可执行机会后的逐笔核价与完整详情（本轮真实 15 格无一合格）；完整信号按逐笔行情回放；两次取价之间是否穿越失效位；P1-1 修复后复验；真实历史快照是否出现过畸形 READY 计划。 |
| BTC 衍生品（/btc-derivatives-page） | 真实数据（快照 live，data_timestamp 2026-11-16 08:17 UTC）：warming 壳三组证据准备面板（期货与永续/期权链/保护成本 + 「首次构建通常需要数秒」）在冷启动正确出现；6 行标准到期日期限矩阵（2026-11-27→2027-09-24，DTE 11→312）；25D 偏斜全部 ≥0.03 → 「下行保护」，section 头「下行保护需求偏高 · 60D Put 保护报价估算 2.74%；历史比较口径尚未校准，暂不评价贵便宜」；provider_delta_ratio=0 时全表标「模型Delta」、不冒充「交易所Delta」；范围行「期货 / 永续 · 标准到期日期权（近月 / 中期 / 远月） · deribit · Delta 估算」；方向总览在仅期权可用时收窄为「期权偏空」。期货 OI：Deribit 反向合约 `native_oi_unit=USD`、`open_interest_usd` 原生美元口径入 USD 名义金额组；bybit/binance_futures 熔断行（403/451）OI 为空不参与分布（buildFuturesVisualModel 还会剔除 retained_fields/normalization_version≠futures-oi.v2/同时间戳冲突行）。期限桶 30D/60D/90D 切换：切换期状态「正在读取 90D，保留当前图表」，响应后回落到服务数据的真实桶标签（60D），保护成本行跟随真实桶。构造边界（基于真实快照改写，明确标识）：真实零偏斜 → 「方向平衡」；status=ok 但 put_call_skew=null / status=missing / 布尔值 → 均「待确认」，25D RR 显示「—」不带 Delta 标签；RR 有值但 delta_source 未知 → 「Delta 来源待确认」；protection_cost 缺失 → 「—」；墙位/Max Pain 空值 → 虚线不足单元；section 级偏斜缺失时头行只出「期权方向数据不足 · 保护报价待更新」，hero 出「方向待确认」，无编造方向结论。 | bybit/binance_futures 熔断期间的 OI 覆盖完整性与恢复后一致性；保护成本历史分位（history_sample_days=0，暂无统计基准）；672 张期权链与墙位/Max Pain 的独立复算；Deribit OI 美元折算与 `contract_oi_history` 时钟口径的独立核验（本轮只验证了展示与排除规则）。 |
| 监控总览（/monitoring-page） | 真实数据：当前挂载页为 monitoringHome.js（宏观环境/市场表现/资产研究）；冷态下缺失观测显示「—/尚无有效观测」，状态行「宏观观测待补齐/正在读取宏观观测」，无任何「高风险/高波动风险」字样，不把缺数据渲染为市场风险。构造响应（明确标识）：正常宏观（FRED 来源 + UTC 观测时钟 + published 时间基准）；真实零值保留为读数；availability 标记文本（unavailable/source_error/source_unavailable）被 INVALID_READING_TEXT 过滤不进读数；极小涨跌保留源精度（+0.000045）。旧快照（freshness_state=stale，20 小时前）→ 状态行「保留上次宏观快照，正在更新」、观测带「上次证据」、资产行「上次发布」，全程无高风险话术。缺失快照（missing + refresh_task_key）→「宏观快照待补齐，正在更新/系统将自动重读」、资产「日线观测待更新」而非 0.00。另以最小复现验证后端 canonical/cross_page_check 契约（conflict / timeframe_divergence / unconfirmed(WAIT) / stale_sources 四态、rival verdict 不进 headline、WAIT 抑制 trade_decision）。 | cross_page_check 恢复渲染后的真实冲突展示；全部宏观指标来源与公式的历史核验；WORKER_PROFILE=none 下预计算不执行，`/monitoring/dashboard` 停留在 missing——生产任务流与 terminal_summary 真实数据未在本环境验证。 |

## ④ 审查方法与限制

- 实例：自起 `uvicorn app.main:app --port 8011`，`APP_RUNTIME_ROOT` 指向
  `E:\Personal\Research\Crypto Investing System QA\cis-audit-strategy-20261116`，
  `WORKER_PROFILE=none`、`LOCAL_BOOTSTRAP_WARMUP_ENABLED=false`；未复制生产库
  （AGENTS §十二）。2560×1440 Playwright 操作点击/展开抽屉/切换页签与下拉，
  API settle 后断言，截图 fullPage；证据图 18 张与 6 份结果 JSON 存
  `source/reports/trading-validity-20261116-strategy-derivatives/`（reports/ 已被 gitignore），
  审查脚本存 QA 运行根目录并随目录回收。
- 边界场景用 `page.route` 注入明确标识的构造响应（null/零价、几何违反、布尔偏斜、
  缺失 RR 来源、过期价格时钟、stale/missing 缓存态、cross_page_check 冲突）；
  构造输入不代表真实市场。真实数据部分使用实例自身抓取的实时行情
  （strategy 快照 price_source=gateio:futures.contracts；BTC 衍生品快照 live，
  来源 deribit/okx/bitget/hyperliquid 成功、bybit 403 与 binance_futures 451
  地区限制熔断并如实标记）。
- 外部连通性：审计 shell 直连 `deribit.com` 超时（21s 无响应，代码 000），应用自身
  HTTP 客户端路径经 `/btc-derivatives/sources/status` 证实成功（deribit 4/4、
  okx 12/12、bitget 3/3、hyperliquid 1/1，带 last_success_at 与延迟）；受
  「不轰炸付费源」约束未再重复直连/代理双路 curl，代理与直连分辨未独立验证。
- 未运行全量 pytest（按要求以实机审查为主）；两个最小复现脚本（`reconcile_cached_strategy`
  周期失效撤权、`cross_page_consistency` canonical 契约）为只读调用，不写库。
- 本轮只读：仓库约 1565 条既有未提交变更非本次产生，未触碰 git；未修复任何缺陷，
  P1/P2 修复与复验留给主会话。监控总览的 terminal_summary 实数据、机会扫描真实可执行
  机会、以及 P1-1 修复后的抽屉守卫都需要后续轮次补证。

## ⑤ 实例回收记录

- 审查用 uvicorn（自行拉起，端口 8011，PID 67096）已用 `taskkill /PID 67096 /F` 终止，
  随后的后台命令壳随之退出。
- 隔离运行根 `E:\Personal\Research\Crypto Investing System QA\cis-audit-strategy-20261116`
  已整体删除（含 `data/`、`cache/`、`logs/`、隔离 SQLite 及 -wal/-shm 侧文件与审查脚本）。
  删除前已把 6 份结果 JSON（strategy/btc/monitoring 各 real+constructed、btc_sources_status）
  拷贝到 `source/reports/trading-validity-20261116-strategy-derivatives/`（reports/ 已被
  gitignore），与 18 张截图一同保留为证据。
- `netstat -ano | grep :8011` 无监听，端口已释放；8013 为既有他人进程（PID 62696），
  本轮未使用、未终止。
