# 技术债清偿与 W1 实施记录 · 2026-11-16

本文件记录 2026-11-16 一轮并行实施的结果。范围：`docs/tech-debt-backlog.md` 未关闭项
+ `docs/trading-workspace-implementation-roadmap-20261111.md` 的 W0/W1。
验证口径遵循 `docs/engineering-guidelines.md`（按改动风险分级）；未实测项不写通过。

## 一、技术债清偿

| 项 | 原问题（出处） | 处理 | 验证 |
|---|---|---|---|
| **T1 宏观同步** | I2：客户端 20s vs 服务端 180s 超时不一致；宏观取源在 writer 事务内（tech-debt-backlog I2 / execution-20261030） | 新增 `services/macro/sync_pipeline.py::run_macro_sync`：prepare 阶段无 writer 取源，短 publish 事务内重查输入身份；整批受 `macro_sync_batch_timeout_seconds`(180s) 有界约束，worker 阶段超时与之对齐；失败/取消/超时保旧快照。接入 `endpoints/monitoring.py` 与 `workers/indicator_monitor.py` | `tests/test_macro_sync_pipeline.py` + `test_macro_failure_boundaries.py` 28 项过；M 复核 |
| **T2 ETF Decimal** | 执行优化器与请求/响应合同用 float 处理价格金额（execution-20261030 末条） | 权重合同 `target_weight`/`HALO_TARGET_WEIGHTS`/归一化全 Decimal（和精确=1）；金额目标 Decimal 直乘；`dict[str, Decimal]`→`dict[str, Money]` 消除值级科学计数法；费用模型注释补全（佣金 max(万2.5,5)、滑点千1、ROUND_HALF_EVEN 舍分、SELL 不为负） | 新增 `test_etf_execution_decimal_conservation.py` 13 项（含完整计划回放守恒）；ETF 面 357 项过；M 抽查 31 项 |
| **T3 指标 float 口径** | 历史指标与黄金统计仍有 float，需区分无量纲与金额/价格合同（execution-20261030） | 新增 `app/core/float_caliber.py` 口径登记表（机读，测试守卫）；`technical_signal_classifier` 价格维（close/EMA/布林/ATR/MACD 柱）与 `xaut_market_state` 价格数量全 Decimal；`gold_allocation` schema 价格字段改 Decimal（JSON 十进制字符串）；无量纲派生 Decimal 内算完一次性转 float，阈值语义逐字节不变 | 456 项过（含新增 15 项登记表不变量）；黄金页浏览器契约自验；M 抽查 50 项 |
| **T4 worker 取源出写锁** | 冷启动/monitoring/指标 worker 取源仍在 writer 内（execution-20261030 + AGENTS §十一.8） | `indicator_monitoring.py` 973 行改造：取源移出 writer、写事务内重查、失败保旧快照；`workers/indicator_monitor.py` 接入 | 12 项 writer 边界测试过；M 复核；与 T1 在 worker 文件的合并态已核无冲突 |
| **T5 策略写事务缩短** | 策略重算全程持写锁、审计与主发布未拆 session、复盘观察在重算内层更新（execution-20261030「后续优化判断」#1） | 三段式：①计算段出锁（只读 session + 输入身份固定 + `StrategyWriteJournal` 意图记录 + 六周期独立只读 session 并发≤3）②写入段单个短 writer 事务（写前 `verify_inputs_unchanged`、失败整批回滚保旧快照）③审计段独立 writer session（幂等重放，失败不回滚已发布快照）。复盘更新改 `build_review(update_outcomes=False)` + 独立后台写事务 | 新增 `test_strategy_write_journal_boundary.py` 13 项（含真实锁证明：重算期 writer 空闲/重放期持锁、并发输入变更中止、发布失败回滚）；234 项过；M 抽查 23 项 |

### 本轮登记的残留（未关闭，不虚报）

- **T2-residual（P3）**：`ashare_etf_quotes.QuoteSnapshot` 与 `ashare_etf_simulation.NavSeries`
  价格存层仍 float（优化器经 `Decimal(str(...))` 边界取价；金额计算已 Decimal）。迁移牵动
  缓存/worker，排期 P01.4 后。
- **T5-residual（P2）**：`services/precompute.py` 的 strategy_unified 任务仍走旧共享 writer
  会话（write_journal=None）；输入重查盲区（btc_derivatives live dashboard 自有 session、
  shared query cache 命中缓存的派生读、直接 SQL 读）。
- **T3 邻接**：`gold_dca_dip.py` 的 IndicatorSnapshot/Candle OHLCV 仍 float 并进入
  `/gold/execution/plan` 的 indicators 载荷——已登记 `ADJACENT_OPEN_ITEMS`，建议后续卡
  按同一规则迁移。

## 二、W0 / W1（交易工作区重构）

| 包 | 交付 | 验证 |
|---|---|---|
| P00.1 消费者盘点 | `docs/trading-workspace-p00-inventory-20261116.md`：7 张清单 149 行（保留 67/迁移 48/删除 17/历史只读 16/待定 1） | 未解释消费者 0（G-M01） |
| P00.3 参数冻结 | `docs/trading-workspace-p00-freeze-20261116.md`：已确认 30 / 待定 16 / 规则版本 15 / 知识百科保护 10 条 | 4 处文档冲突列入待用户裁决 |
| W0 基线 | `reports/workspace-redesign-w0/baseline-manifest.txt`（2566 文件哈希） | 基线 `ff72134` |
| W0-A 来源盘点 | `docs/execution/w0a-source-calendar-gaps-20261116.md`：24 项来源能力 / 12 独立缺口 | 静态盘点 |
| W1-M 合同冻结 | `schemas/trading_workspace.py`（8 模型 + 可知时钟/几何校验器）+ 正常/反例 fixture | 12 项合同测试；反例集抓出可知时钟语义缺口 |
| W1-A P01.1 | `services/trading_workspace/profiles.py`：五视图 Profile 注册表（版本只增不改、冲突抛错）+ Instrument/Series 身份校验（G-D01 正反例、XAUT 代理与黄金隔离） | 46 项测试 |
| W1-B P02.1 | `services/trading_workspace/features.py`：SMA/EMA/TR+ATR(Wilder)/RVOL + 趋势四维（不压多空分数）；公式版本 v1、种子三选一显式、缺段断链不重播种 | 39 项测试；M 复核 + 交叉复核（Fraction 独立复算） |
| W1-C P05.1 | `static/pages/trading_workspace/{view,index}.js` + `workspace.css`：四区布局、URL 状态纯函数、五视图共用骨架、traditional 无 4h 假入口 | 23 项测试 |
| **W1 集成** | `/crypto`、`/traditional` 路由 + `main.js` 注册 + fixture 静态暴露 + verify_pages 登记 | Playwright：两入口 200、phase=ready、四区齐、crypto 4 级别/traditional 2 级别、0 pageerror；verify_pages 单页 73ms PASS；全站 12 冷启 + 11 SPA 全 OK |

## 三、审查发现修复

| 来源 | 发现 | 修复 |
|---|---|---|
| 策略/衍生品审查 P1-1 | 机会扫描详情抽屉漏价位守卫（null/零价/几何违反仍渲染可执行+杠杆卡） | FIX-1：`renderPeriodOpportunity.js` 补价位/几何校验，降级态「计划价位无效」；与 executionLevels/scan_safety 同口径；80 项测试过 |
| 策略/衍生品审查 P2×4 | WAIT_LEVELS 被当 idle「无机会」；杠杆缺免责；plan/pending 共用虚线；报价暂停有恢复窗口 | FIX-1 一并修（四态语义、免责标注、独立 class、撤权防抖） |
| 策略/衍生品审查 P1-2 | 监控总览 cross_page_check 无渲染入口（渲染器在未挂载 monitoring.js） | FIX-2：能力迁入 monitoringHome.js（四态注记 + headline 防污染），adapter 的 terminal_summary_external 接通；17 项浏览器契约过（M 复核） |
| 金融审查 P1-1 | 研究工作台主次面板解释提示在 ≥1181px 被 CSS 隐藏（可解释性） | `research.css` 改 `:not(.research-horizon-notice)` |
| 金融审查 P1-2 | 黄金来源清单对 `age_seconds=null` 显示「0 秒前更新」（`Number(null)===0` 绕过防御） | `formatSourceAge` 前置 null 守卫 → 「更新时间待确认」；34 项过 |

## 四、执行过程事件（如实记录）

- **用量上限**：08:45Z 起 5 小时窗口打满导致 10 个代理悬死；后降级为 weekly 上限
  （11-22 重置）。用户确认可切换 API，未设自动等待任务。受影响代理的工作均已在
  工作树落地并经主控复核，无成果丢失。
- **W1-B 首实例挂起**后又完成交付，与恢复槽并发写入同一文件——已转为交叉复核，无覆盖冲突。
- **FIX-2 的 9 项"失败"**经诊断实为 `127.0.0.1:8002` 无后端（环境问题，AGENTS §十一.1），
  真实代码缺陷仅 1 处（注释被函数切片吞入触发静态禁令词）。
- **证据与事件页审查**：代理两次中断（网络断连），未产出报告；4 个页面的历史证据目录
  仍在 `source/reports/trading-validity-20261116-evidence/`，报告待补。

## 五、验证边界

- 本轮为按改动风险分级的增量验证：技术债改动以单元/集成测试为主（后端业务逻辑，
  按 AGENTS §六.2 不触发实例检查）；W1 集成因改共享路由与 `main.js`，已跑全站
  verify_pages（12 冷启 + 11 SPA）。
- **未执行**：全量 pytest（后台长跑中，结果另记）、stress_test、a11y、perf 门禁。
- 未使用真实外部 API 做本轮功能的端到端验收；构造场景均已标注。
