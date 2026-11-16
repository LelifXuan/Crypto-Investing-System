# 配额窗口重置后的恢复派发卡（2026-11-16）

背景：2026-11-16 08:45Z 起 5 小时计划用量打满，10 个代理被悬死/停止。**11:40:18Z（北京 19:40）窗口重置**后按本清单恢复。
派发前先核对：`git status --porcelain` 与下表「半成品现场」比对——若某项已由他人完成或文件已变化，相应缩减任务卡。
每卡=一个 general-purpose 子代理（run_in_background）。所有代理：**不执行 git**；不修改 forbidden 文件；其他代理在途改动不是自己的；py_compile + ruff check/format 0 错 + 相关 pytest 全绿后才许汇报。

## 1. T5 策略写事务缩短（续跑）
半成品：`services/strategy_unified/write_journal.py`（新）+ 已改 `strategy_signal/{service,snapshot_builder}.py`、`strategy_unified/{data_loader,unified_service}.py`。核对一致性后续做：重算准备出锁、审计/发布独立 session、复盘更新移出内层锁、失败整批回滚保旧快照（`docs/tech-debt-execution-20261030.md` 后续优化判断#1）。allowed：strategy_unified/**、strategy_signal/**、refresh_jobs.py 策略边界、策略仓储 + tests。

## 2. T2 ETF Decimal 迁移（续跑）
半成品：已改 `schemas/{ashare_etf_rebalance,etf,etf_equity_curve,etf_simulation}.py`；services/endpoints 未动。继续：执行优化器金额/份额/佣金（万2.5/最低5）/滑点（千1）/整手全部 Decimal，JSON 定点字符串，金额守恒（tech-debt-execution-20261030 末条）。allowed：ashare_etf*/cn_etf*/etf_*/halo 相关 + tests。

## 3. T4 worker 取源出写锁（续跑）
半成品：已改 `services/indicator_monitoring.py`。继续：bootstrap/预热、monitoring_dashboard、indicator_monitor 取源全部移出 writer（告警/结构批模式），守卫测试 writer 持锁期无网络调用。allowed：workers/、bootstrap.py、precompute.py、monitoring_dashboard.py、indicator_monitoring.py、market_context.py 取源部分 + tests。

## 4. T1 宏观同步收口（续跑）
半成品：`services/macro/sync_pipeline.py`（新）。继续：I2 超时对齐（客户端 20s vs 服务端 180s → 有界/可取消/保旧快照）+ 宏观取源出写锁。allowed：services/macro/**、integrations/macro_public_*、宏观 worker + tests。

## 5. T3 指标 float 口径清偿（重派，无半成品）
按 `docs/tech-debt-execution-20261030.md`：quant/、indicators.py、indicator_matrix/judgement、technical_*、gold_workbench.py 技术统计、xaut_market_state.py 的 float 逐项分类（无量纲登记 vs 金额/价格合同迁移）。forbidden：macro/、ashare_etf*、strategy*、workers/、precompute.py、monitoring_dashboard.py、indicator_monitoring.py。前一实例曾进展到「Decimal<float 比较可行、macro/market_quotes.py 仅引 XAUT_INSTRUMENT_ID」，可参考。

## 6. FIX-1 扫描价位守卫（重派）
按 `docs/trading-validity-audit-20261116-strategy-derivatives.md` P1-1+P2（队列 A1/A3/A4/A5/A6）：renderPeriodOpportunity.js 价位/几何守卫、四态语义（plan 态独立）、杠杆免责标注、报价暂停防抖。allowed：static/pages/strategy/**、tests/test_strategy_*、新增 test_strategy_price_guard_render.py。浏览器复现（注入构造 payload）自起实例 8021（QA/cis-fix1c-*）自收。

## 7. FIX-2 跨页核验渲染（重派）
按同报告 P1-2（队列 A2）：cross_page_check 渲染迁入 monitoringHome.js（四态注记、headline 防污染）、monitoring.js 只迁能力不删文件、adapter.js terminal_summary_external 接通。allowed：monitoringHome.js、monitoring.js（最小适配）、strategy/adapter.js（数据通路）、main.js（M 交接，仅必要改动）、tests/test_monitoring_*、新增 test_cross_page_check_render.py。浏览器四态契约实例 8022（QA/cis-fix2c-*）自收。

## 8. 证据审查打捞（续跑）
半成品：`source/reports/trading-validity-20261116-evidence/{analysis,macro-calendar,market-events,structure}/`。继续补缺页（技术指标/知识百科如未覆盖）并写 `docs/trading-validity-audit-20261116-evidence.md`（五节结构见 trading-validity-audit-20261116-financial.md）。实例 8013（QA/cis-audit-evidence-20261116c）自收。

## 9. W1-C P05.1 工作区骨架（重派，仅空目录）
按 `docs/execution/parallel-task-index-20261116.md` 任务卡 W1-C-p05.1-workspace-shell：static/pages/trading_workspace/（index.js+view.js+workspace.css）、URL 状态纯函数、contract_v1_normal.json fixture 驱动渲染、静态测试。forbidden：main.js、templates、web/router.py、共享 CSS、知识百科。

## 10. W1-B P02.1 基础数学（若重派实例也未完成则再派）
半成品：services/trading_workspace/ 仅有 __init__.py+profiles.py（W1-A 产物）；features.py 未出现则按任务卡 W1-B-p02.1-core-math 重派（注意 __init__.py 只追加不覆盖）。
