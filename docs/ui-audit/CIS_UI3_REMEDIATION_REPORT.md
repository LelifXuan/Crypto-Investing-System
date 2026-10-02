# CIS UI3 Remediation Report（UI3 整改报告）

- 日期: 2026-10-02 ｜ 模式: **REMEDIATION ONLY**（最小修复，无 UI 重构）
- 输入: [`CIS_UI3_DEEP_AUDIT_REPORT.md`](./CIS_UI3_DEEP_AUDIT_REPORT.md)（基线 commit `5ffd9ca`，V2.3.1 + UI3 Deep Audit）
- 执行: 按根目录《CIS UI3 Remediation Codex 执行指令》的顺序与关闭标准
- 结果: **8/8 Finding 关闭**（P1×1 + P2×5 + P3 涉及 2 项），全部验证门禁 PASS

---

## 1. Summary

- P1（UI3-STATE-001）与全部 5 条 P2（STATE-003 / NAV-001 / HIER-001 / SEM-001 / PERF-001）已按审计建议的最小方向修复；P3 中 COPY-001、DEN-001 属指令实施序列的必做项，一并关闭。
- 每条修复附带静态守卫测试（含指令点名的 `test_derivatives_missing_data_guard`、`test_monitoring_topbar_missing_data_display`、`test_alert_route_page_consistency`），新增/调整守卫共 24 项断言。
- 全量门禁：ruff 0 错 ｜ pytest **2292 passed / 4 skipped / 0 failed** ｜ verify_pages **11/11 冷启动 + 10/10 SPA** ｜ stress_test（ai-strategy）**2 PASS** ｜ a11y_scan **0 FAIL / 0 WARN** ｜ css_audit **PASS（0 新增死类）**。
- 前后对比证据：`audit-artifacts/`（修复后）vs commit `5ffd9ca`（修复前基线）；取证脚本复跑 0 pageerror。

## 2. Findings Closed

每条按「Finding ID → Root Cause → Changed Files → Regression Test → Evidence → Acceptance」登记。

### UI3-STATE-001（P1）数据缺失 ≠ 中性结论 — ✅ 关闭

- **Root Cause**: `build_market_state` 期货分支缺 `DATA_INSUFFICIENT` 守卫——`price_oi_state` 为 `data_insufficient`/未知时落入「杠杆资金暂未形成清晰方向 / 尚未形成同向共振」这一分析性兜底（期权分支 `:435` 有正确守卫，同页不对称）。监控 topbar 把 payload 缺失渲染为事实计数「0 项」（技术指标 / 宏观待补），宏观总分甚至回落到默认 50。
- **Changed Files**: `app/services/btc_derivatives/market_state_engine.py`（新增 `FUTURES_PRICE_OI_STATES` 识别集 + `data_insufficient` 分支：结论「期货杠杆数据不足」，implication「不能将缺失数据解释为方向中性」，tone=`data_insufficient`）；`app/static/pages/monitoring.js`（topbar 四处计数/分值缺数据时渲染 `—`：技术指标、宏观待补、宏观总分、宏观数据覆盖）。
- **Regression Test**: `tests/test_ui3_state001_missing_data_guard.py`（4 项：`test_derivatives_missing_data_guard` 覆盖 `data_insufficient`/`None`/`""` 三种缺失 + 合法态不误伤 + 期权分支守卫不回退；`test_monitoring_topbar_missing_data_display` 钉住 DASH 渲染与旧形态禁现）。
- **Evidence**: 无数据实例上期货推断块 conclusion=「期货杠杆数据不足」；复跑截图 `audit-artifacts/btc-derivatives/*.png` 总览结论区为「数据不足」语义。
- **Acceptance**: ✅ 无数据不产生分析结论（共振/敞口措辞断言禁止）；✅ topbar 不再出现 `0 项`（payload 缺失 → `—`）；✅ Unknown 以 `data_insufficient`/`—` 表达。

### UI3-NAV-001（P2）alert-center 路由断链 — ✅ 关闭

- **Root Cause**: `/alerts-page` 在 V2.3 退役 alert-center 页面后仍以 `render_page(..., "ai-strategy")` 挂载——同 URL 渲染身份不符页面；知识库 `page_refs`/过滤器仍引用已不存在的 `alert-center` 面。
- **处置**: 三选一中的**重定向到替代面**。`/alerts-page` → 307 → `/strategy-page`（信号/风险/决策已并入 AI 策略页）；知识库目录 48 处 `"alert-center"` 键收敛为 `"ai-strategy"`（含过滤器、page_refs、related_pages、usage 启发式；1 处数组去重），目录版本升至 `v1.11-nav-sync`；`pages/alerts.js` 头部加 RETIRED 标注（删除走 cleanup-audit 流程，本轮不动）。
- **Changed Files**: `app/web/router.py`、`app/static/core/knowledge.js`、`app/static/pages/knowledge.js`、`app/static/pages/alerts.js`（仅注释）、`tests/verify_pages.py`（注释同步）。
- **Regression Test**: `tests/test_alert_center_removed.py::test_alert_route_page_consistency`（重写原 `test_alerts_page_is_routed_to_ai_strategy`：断言 RedirectResponse、禁止 render_page 假身份回潮）；`test_knowledge_catalog.py` 镜像表同步。
- **Evidence**: `curl -I /alerts-page` → `307 → /strategy-page`，follow 后 200 + 「AI策略」标题；verify_pages alert-center 项 PASS。
- **Acceptance**: ✅ route = page_id = title = render module 契约恢复；✅ 旧链接不再落在错页。

### UI3-STATE-003（P2）策略 ranked 空态死白 — ✅ 关闭

- **Root Cause**: 零合格机会（门禁严格下的常态）时空态仅一行文案，右列 ~1100×900px 无内容支撑。
- **Changed Files**: `app/static/pages/strategy/renderScanRanked.js`（结构化空态：标题 + 「扫描服务已发布当前快照：N 个单元已完成计算 / M 数据准备中」+ 最常见未通过门槛分布 + 下一步动作）；`renderScanMatrix.js`（新增 `summarizeMatrixCells()` 诚实聚合：只计真实 `cache_state` 与 `qualification_reasons`）；`strategy/index.js`（传递汇总）；`styles.css`（`.scan-ranked-empty` 虚线卡，符合空态惯用语言）。
- **Regression Test**: `tests/test_ui3_remediation_guards.py` §STATE-003（3 项：结构三段语义、汇总 helper 接线、空态渲染路径无卡片 HTML/不放假数据）。
- **Evidence**: `audit-artifacts/ai-strategy/2560-normal.png`（空态含运行状态 + 门槛分布 chips + 行动指引）。
- **Acceptance**: ✅ 无假机会 / 无 mock / 未降低门槛；✅ 空态高度合理、留白有内容支撑；✅ 用户可理解原因与下一步。

### UI3-COPY-001（P3）等待态进度语义 — ✅ 关闭

- **Root Cause**: 快照已发布但单元仍在更新时，矩阵区无任何代际/阶段信息，无法区分「在算 / 等数据 / 失败」。
- **Changed Files**: `strategy/index.js`（新增持久 `scanStatusLine`：快照生成时间 + 各态单元计数 + 「后台更新完成后自动替换 / 后台按节奏自动更新」；warming 文案改「正在准备数据：等待后台发布扫描快照，完成后自动更新。」）；`styles.css`（`.scan-status-line`）。
- **Regression Test**: §COPY-001（3 项：状态行真实事实、`%` 禁入 scanStatusLine、warming 有界文案）。
- **Evidence**: 运行态实测「快照生成于 35 小时 43 分钟前 · 15 个单元快照更新中 · 后台更新完成后自动替换」。
- **Acceptance**: ✅ 无虚假百分比/假进度/假完成（守卫钉住）；✅ 等待可区分计算/等待/失败。

### UI3-HIER-001（P2）监控摘要平权 — ✅ 关闭

- **Root Cause**: 全局摘要 6 格等大等权（5/6 占位态与结论格平权）；topbar 6 KPI 同字号同重。
- **Changed Files**: `monitoring.js`（topbar 加 `data-tier="conclusion|coverage"` 两档；终端摘要 vote 格按后端一致语义判定占位（`impact === "unknown"` 或状态文本 ∈ {数据不足, 待确认, 状态待确认}）加 `is-placeholder`）；`styles.css`（coverage 档缩小降灰、占位格 opacity 0.74 + 虚线 chip）。
- **Regression Test**: §HIER-001（2 项：2+3 tier 计数、占位判定条件钉住）。
- **Evidence**: 运行态实测 tiers=`[none, conclusion, conclusion, coverage, coverage, coverage]`、placeholders=`[False, True, True, True, True, False]`（宏观与事件格保持结论权重）。
- **Acceptance**: ✅ 3 秒扫视可辨结论格；✅ 未删除任何信息。

### UI3-DEN-001（P3）监控折叠区空占 — ✅ 关闭

- **Root Cause**: 6 个宏观组收起态各占 ~100px 标题块且行内零信息（共 ~600px）。
- **Changed Files**: `monitoring.js`（组头加 `macro-group-count` 成员计数）；`styles.css`（收起态：隐藏 eyebrow、标题降灰、单行 flex 条、padding 收紧——实测 62px/行）。
- **Regression Test**: §DEN-001（1 项：计数 chip + 紧凑 CSS 钉住）。
- **Evidence**: 页面高度 1842 → 1556px（metrics.json 前后对比）；收起行 62px。
- **Acceptance**: ✅ 未隐藏重要状态（展开态不变）；✅ 空旷感消除。

### UI3-SEM-001（P2）分析页 hero 量纲混杂 — ✅ 关闭

- **Root Cause**: 9 信号卡 hero 大数字无量纲标注（价格/分数/原始量同貌）；OBV 输出 14 位原始整数；BOLL 宽度用价格单位而解释文本用 %。
- **处置**: 每张卡 hero 加显式量纲标签（价格 · USDT / 0–100 水平分 / 价差 · USDT / 累计量能 / 宽度 % / ATR USDT 等 9 类）；OBV 走亿/万量级（新增 `dom.js::formatMagnitude`，与 U2 图表侧整数分支互补）；BOLL 宽度统一为 % 口径与解释文本一致。审计建议中「价格类卡显判定短语为主」未采纳（会改变卡片信息层级，超出最小修复；判定短语已在 desc 与 tone chip 承担），在此如实说明。
- **Changed Files**: `app/static/core/dom.js`、`app/static/pages/analysis.js`、`styles.css`（`.signal-unit`）。
- **Regression Test**: §SEM-001（3 项：formatMagnitude 存在、9 卡全带 unit、OBV 走量级格式化）。
- **Evidence**: 运行态实测 9 卡 unit 齐备、OBV=`-272.4 亿`；`audit-artifacts/market-analysis/2560-normal.png`。
- **Acceptance**: ✅ 不同量纲不再拥有相同视觉含义；✅ score 类卡显式标注「0–100 水平分」防概率误读。

### UI3-PERF-001（P2）衍生品 warming 无进度 — ✅ 关闭

- **Root Cause**: 冷缓存首载仅渲染 hero 卡（~1440px 高度只剩一行「正在读取」），无阶段/有界语义。
- **Changed Files**: `btc_derivatives.js`（新增 `renderWarmingShell`：hero + 「正在重建衍生品快照」面板，点名真实的三组证据组件（期货与永续 / 期权链 / 保护成本）+ 「首次构建通常需要数秒；完成后自动展示，不需要手动刷新」+ shimmer 骨架；两条 warming 路径（首读 / data_insufficient 自动拉取）统一走壳）；`styles.css`（`.btc-warming-*`）。
- **Regression Test**: §PERF-001（2 项：阶段语义 + hero-only 壳禁现 + CSS 在位）。
- **Evidence**: 延迟 API 注入实测 warming 壳 3 阶段渲染、0 pageerror（`audit-artifacts/after` 流程截图）。
- **Acceptance**: ✅ 无无限 spinner / 假完成 / 假百分比；✅ 冷缓存可理解。

## 3. Changed Files（汇总）

| 域 | 文件 |
|---|---|
| 后端 | `app/services/btc_derivatives/market_state_engine.py`、`app/web/router.py` |
| 前端 | `app/static/pages/monitoring.js`、`app/static/pages/strategy/index.js`、`app/static/pages/strategy/renderScanRanked.js`、`app/static/pages/strategy/renderScanMatrix.js`、`app/static/pages/analysis.js`、`app/static/pages/btc_derivatives.js`、`app/static/core/dom.js`、`app/static/core/knowledge.js`、`app/static/pages/knowledge.js`、`app/static/pages/alerts.js`（RETIRED 注释）、`app/static/styles.css` |
| 测试 | `tests/test_ui3_state001_missing_data_guard.py`（新）、`tests/test_ui3_remediation_guards.py`（新）、`tests/test_alert_center_removed.py`、`tests/test_knowledge_catalog.py`、`tests/test_strategy_frontend_static.py`、`tests/test_monitoring_technical_panel_removal.py`、`tests/test_analysis_workbench.py`、`tests/css_audit_baseline.json`（rebase）、`tests/verify_pages.py`（注释）、`tests/ui3_audit_capture.py`（BASE_URL 覆盖） |

## 4. Tests Added

- `test_ui3_state001_missing_data_guard.py`：4 项（含指令点名的两个测试名）。
- `test_ui3_remediation_guards.py`：15 项静态守卫（STATE-003 ×3、COPY-001 ×3、HIER-001 ×2、DEN-001 ×1、SEM-001 ×3、PERF-001 ×2，+1 文件级）。
- `test_alert_route_page_consistency`（重写于 `test_alert_center_removed.py`）。
- 既有守卫适配：`test_strategy_frontend_static`（空态文案升级）、`test_monitoring_technical_panel_removal`（class 动态修饰）、`test_analysis_workbench`（hero 断言指向 `.signal-number` 槽位）。

## 5. Before / After Evidence

- 修复前基线：commit `5ffd9ca`（`audit-artifacts/` + `docs/ui-audit/00–15`）。
- 修复后：本轮提交的 `audit-artifacts/`（复跑 `ui3_audit_capture.py`，29 张截图 + metrics.json，0 pageerror）。
- 关键客观数字：监控页高 1842→1556px；衍生品页 after 为满载 11 卡（before 取证时处于冷缓存 warming——这正是 PERF-001 描述的体验，现已由 warming 壳承接）；alert-center h1 不变但 URL 语义经 307 归位。

## 6. Remaining Findings（未关闭项）

- **UI3-COPY-002 / UI3-JOUR-001 / UI3-DEN-002（P3）**: 本轮按指令 §5「不主动扩大范围」未处理。**已于 2026-10-02 全部关闭**，详见 `UI3_P3_CLOSURE_REPORT.md`（COPY-002 TTL→措辞映射入手册 §7.12、JOUR-001 周期徽标+策略页引导、DEN-002 快照点图降格/升格）。
- 知识库 usage 示例文案中的「告警中心」散文指称（4 处）属内容改写，随 COPY-002/JOUR-001 一并处理（2026-10-02 完成）；结构引用（filters/page_refs/related_pages）本轮已收敛。

## 7. Deferred Items（如实挂起，未伪造）

- populated 矩阵/抽屉全链路（Journey B）、U7 对比度全矩阵、键盘全流程走查——仍需真实数据实例 / 批量工具（继承审计的 NEEDS RUNTIME VERIFICATION）。
- `alerts.js` 的物理删除：走 `docs/architecture/cleanup-audit.md` 流程，本轮仅加 RETIRED 标注。

## 8. Risk Assessment

- **低风险**: 全部改动为分支守卫、文案、class/CSS、空态内容与路由重定向；未触碰令牌体系、策略计算、数据管线与组件边界（dropdown/overlay/disclosure/governanceLedger/semanticMotion 复用如常）。
- **已识别并缓解**: ①动态 class 拼接破坏 css_audit 字面量扫描——改为空格拼接变量并在守卫中钉住；②基线 rebase 登记 34 项 V2.3 期遗留死类（逐一核对本轮新类零交集），gate 恢复「只拦新增」语义；③`/alerts-page` 改 307 后 `logic_check_full.py` / `ui3_audit_capture.py` 的 alert-center 路由键经重定向仍可达（verify_pages 实测 PASS）。
- **注意**: `test_precompute_priority.py` 仍以 `alert-center` 作为 precompute hint 别名测试 planner（服务端别名映射保留），与路由处置无冲突。
