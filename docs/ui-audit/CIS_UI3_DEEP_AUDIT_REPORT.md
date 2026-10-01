# CIS UI3 Deep Audit Report（CIS UI/UX 深度审查报告）

- 日期: 2026-10-02 ｜ 模式: **AUDIT ONLY**（未修改任何 UI/HTML/JS/CSS/token/路由）
- 基线: V2.3 + 完整性整改后（commit `3e00e2b`） ｜ 审查环境: 隔离实例 :8003（精简库 169 快照,WORKER_PROFILE=none）
- 证据: `audit-artifacts/`（29 张截图 + metrics.json + a11y 报告）+ 本目录 00–15 号文档
- 标准视口 2560×1440;补充 1920×1080、1440×900;0 pageerror / 0 console error 贯穿全部取证

---

## 1. Executive Summary

- **当前 UI 最大优势**: 状态语言与交互语言的**诚实性体系**已经成型——空态/无机会/数据更新中/旧快照四态分立且有守卫；全站统一下拉/覆盖层/治理底栏组件；24 个页面×视口组合零横向溢出、零 pageerror；a11y 自动扫描 0 FAIL/0 WARN。这是多数同类工具做不到的地基。
- **当前最大问题**: **「数据缺失」仍会在两处被表述为「分析结论」或「事实计数」**（UI3-STATE-001, P1）——衍生品期货分支在无数据时输出「尚未形成同向共振，方向敞口不宜上调」，监控 topbar 在缺数据时显示「技术指标 0 项」。同一页面的期权分支已有正确守卫，说明这不是能力问题，是补齐问题。
- **最大系统性 UX 风险**: **核心决策页（AI 策略）在"零合格机会"这一常态态下的表现**——ranked 列 ~1100px 死白（UI3-STATE-003）+ 等待态无任何进度信息（UI3-COPY-001）。门禁越严格，用户停留在"空页面"的时间越长。
- **最值得优化的 3–5 个区域**: ①UI3-STATE-001 两处分支守卫（小改、高价值）；②策略页空态/等待态设计；③监控全局摘要与 topbar 的层级升/降权；④alert-center 路由断链清理；⑤衍生品 warming 进度语言。

## 2. Current UI Maturity（不打分,只描述）

- **State completeness**: 结构完整——11 种状态语言中 9 种有明确表达且互不混淆;缺口集中在"缺失→中性结论"（STATE-001）与 warming 进度（PERF-001）。
- **Hierarchy**: 令牌/字号体系执行到位（h1 全站 20px,标题阶梯一致）;平权问题集中在监控摘要 6 格与 topbar KPI 两处（HIER-001）。
- **Information architecture**: Owner/Reference 分层健康（05 矩阵）,方向/证据质量/风险的归属在整改后语义一致;唯一归属事故是 alert-center 断链（NAV-001）。
- **Cross-page continuity**: SPA 上下文保持良好,宏观语域与交易语域分层清晰;缺口是监控→策略的引导死胡同（JOUR-001）。
- **Interaction consistency**: 最成熟的面——三类守卫 + 统一组件,Empty 五分法齐备。
- **Accessibility**: 自动扫描全绿;对比度全矩阵（U7）与键盘全流程仍挂账（如实未验）。
- **Responsive robustness**: 强项——三视口全绿,结构/层级/卡数一致。
- **Perceived performance**: 常规载入与 SPA 良好;缺口是衍生品冷缓存 warming 体验与知识页 DOM 规模。

## 3. Page-by-page Findings（摘要,详见 02/03/09/13）

| 页面 | Findings |
|---|---|
| monitoring | UI3-HIER-001（摘要 6 格平权）、UI3-STATE-001（topbar 0 项计数面）、UI3-DEN-001（明细折叠行空占）、UI3-JOUR-001（等待文案死胡同） |
| ai-strategy | UI3-STATE-003（ranked 空态死白）、UI3-COPY-001（等待态无进度）;populated 矩阵/抽屉态 NOT OBSERVED |
| market-analysis | UI3-SEM-001（9 卡 hero 量纲混杂+大数格式化） |
| btc-derivatives | UI3-STATE-001 主面（期货分支缺守卫）、UI3-PERF-001（warming 无进度）、UI3-DEN-002（快照点图占时序尺寸） |
| alert-center 路由 | UI3-NAV-001（渲染错页+孤儿 UI+门禁失真） |
| structure / events / macro / etf / gold / knowledge | 无正式 Finding（events/macro/etf 满载态 WAITING_FOR_REAL_FULL_STATE,knowledge DOM 规模为 Observation） |

## 4. Cross-page Findings

- UI3-COPY-002 新鲜度语言四种表达无统一口径（P3）。
- UI3-JOUR-001 监控↔策略引导缺口与摘要格周期标注缺失（P3）。
- 正面: 方向语言双层语域（宏观/交易）分层清晰、Owner/Reference 深度合理、代理上下文与证据质量语义经整改后跨页一致。

## 5. Decision Journey Findings

- Journey A/B/C 全程无 dead end、无强制回退、SPA 上下文保持（07 文档逐表）。
- Journey B（矩阵→抽屉→四要素→证据）因隔离库无合格格 **运行态未验**,已列入 CODEX 前置补验——不基于猜测立 Finding。
- Journey C 的差异解释目前只在策略抽屉单侧（悬停说明）,监控端无周期标注（并入 JOUR-001）。

## 6. P1 / P2 Findings

**P1 ×1**
- **UI3-STATE-001** 数据缺失→中性结论/事实计数（衍生品期货分支 + 监控 topbar;同根因合并）。修复方向: 对齐期权分支的 DATA_INSUFFICIENT 守卫;计数缺数据显示「—」。约束: 只改文案/分支,不动数据管线;补双守卫测试。

**P2 ×5**
- UI3-STATE-003 策略 ranked 空态死白（空态语义内容或收窄布局;禁止放假数据）。
- UI3-NAV-001 alert-center 路由断链（三选一处置+同步 verify_pages/知识库+守卫）。
- UI3-HIER-001 监控摘要/KPI 平权（结论格升权、占位格降权）。
- UI3-SEM-001 分析页 hero 量纲混杂 + 大数量级格式化（复用 U2 分支）。
- UI3-PERF-001 衍生品 warming 无进度语言（复用 U5 占位与 precompute 状态组件）。

## 7. P3 Findings

UI3-COPY-001（等待态进度/代际）、UI3-COPY-002（新鲜度口径统一）、UI3-JOUR-001（跨页引导+周期徽标）、UI3-DEN-001（监控折叠行紧凑化）、UI3-DEN-002（快照点图降格）。

## 8. False Positives / Rejected Ideas（已过滤,勿再立项）

1. 「技术指标页没有整页方向结论」——**架构设计**（方向归监控/策略,README 明示"技术面作为证据展示"）。
2. 「宏观语气（偏暖）与交易语气（看多）不一致」——健康分层,非冲突。
3. 「分析页 9 卡等权」——证据平权是该页的本意;问题只在 hero 数值量纲（SEM-001 已窄化）。
4. 「策略等待态矩阵留白」——等待态诚实表达;仅 ranked 空态构成 finding。
5. 「动画太少」——§20 明令不立。
6. 「移动端 URL 持久化/全站 deep-link」——P2-003 DEFERRED 在案。
7. 「监控固定 BTC/1D」——P2-002 NO CHANGE 在案。

## 9. Overdesign Risks

本轮所有 Recommended Direction 均为局部修复（分支守卫、空态内容、权重 class、文案口径）,无一项需要新框架/新状态系统/CSS 重写。若实施中发现某项"必须重写才能修",按 §30 该项退回重新设计,不得顺势扩大。

## 10. Recommended Optimization Sequence（只给顺序,不实施）

1. **UI3-STATE-001**（P1,半天级: 两处分支守卫 + 守卫测试）
2. **UI3-NAV-001**（P2,小改: 路由处置 + 引用同步 + 守卫）
3. **UI3-STATE-003 + UI3-COPY-001**（P2/P3,同一页面同一批: 策略空态/等待态设计,precompute 状态接入）
4. **UI3-HIER-001 + UI3-DEN-001**（监控页一批: 升/降权 + 折叠行紧凑化）
5. **UI3-SEM-001**（分析页 hero 规范 + 量级格式化）
6. **UI3-PERF-001 + UI3-DEN-002**（衍生页一批: warming 进度 + 点图降格）
7. **UI3-COPY-002 + UI3-JOUR-001**（跨页文案口径 + 引导,需手册增补）

每步走标准门禁: 修复 → 静态守卫 → ruff/pytest → verify_pages 全量 → 策略页 stress。

## 11. CODEX HANDOFF

# CODEX HANDOFF

## Baseline

- commit `3e00e2b`（V2.3 + 完整性整改后）;审计环境 :8003 隔离实例（精简库 169 快照）;全部证据在 `audit-artifacts/` 与 `docs/ui-audit/00–15`。

## Do Not Change

- 令牌体系与三层 CSS 级联（styles.css + editorial.css）——只允许走 token 的局部修正。
- 方向/证据质量/代理上下文语义（P0-QNT-001、P1-SEM-001 成果与守卫）。
- 组件复用边界: 下拉用 `ui/dropdown.js`、覆盖层走 `overlayCoordinator.js`、治理底栏用 `governanceLedger.js`、空态遵循 Empty 五分法;禁止原生 `<select>`/emoji/文本箭头（守卫在位）。
- 「技术指标页无整页方向结论」的架构分工。

## P1 Findings

- UI3-STATE-001（衍生品期货分支 DATA_INSUFFICIENT 守卫 + 监控 topbar 缺数据显示「—」;文件: `app/services/btc_derivatives/market_state_engine.py:414-415`、监控 topbar 渲染;补两个守卫测试）。

## P2 Findings

- UI3-STATE-003（策略 ranked 空态设计）、UI3-NAV-001（`app/web/router.py:99-102` 处置 + verify_pages PAGE_ROUTES 同步 + knowledge.js page_refs 同步）、UI3-HIER-001（监控摘要格/KPI 权重分层）、UI3-SEM-001（信号卡 hero 规范 + 量级格式化）、UI3-PERF-001（衍生品 warming 进度）。

## P3 Findings

- UI3-COPY-001、UI3-COPY-002、UI3-JOUR-001、UI3-DEN-001、UI3-DEN-002（详见 15 号登记表）。

## Existing Components To Reuse

`ui/dropdown.js`、`ui/overlayCoordinator.js`、`ui/disclosure.js`、`ui/governanceLedger.js`、`ui/semanticMotion.js`、`core/precompute.js`（任务状态轮询——PERF-001/COPY-001 直接可用）、`core/shellHealth.js`、`formatHelpers.js`（量级格式化挂点）。

## Existing Tests To Reuse

`tests/verify_pages.py`（全量门禁）、`tests/stress_test.py --page ai-strategy`、`tests/a11y_scan.py`、`tests/css_audit.py`、`tests/ui3_audit_capture.py`（本轮新增的取证脚本,可复跑对比前后状态）、既有静态守卫群（test_strategy_frontend_static / test_editorial_spacing_system / test_no_native_select_remaining 等）。

## Regression Guards Recommended

1. 衍生品 summary 在 price_oi_state 未知时**不得**输出分析性结论（断言文案含「数据不足」类）。
2. 监控 topbar 缺数据计数呈现「—/未接入」而非 `0 项`。
3. `/alerts-page` 处置后: 路由-页面一致性守卫（page_id ↔ title ↔ 渲染模块三方一致）。
4. ranked 空态高度守卫（空态容器不得超出阈值高度）。
5. 新鲜度措辞走统一 helper 的静态守卫。

## Recommended Implementation Order

见主报告 §10（STATE-001 → NAV-001 → 策略空态批 → 监控批 → 分析页批 → 衍生页批 → 跨页文案批）。

## Visual Evidence Index

- audit-artifacts/monitoring/2560-normal.png（HIER-001/DEN-001/STATE-001 topbar 面）
- audit-artifacts/ai-strategy/2560-normal.png（STATE-003/COPY-001）
- audit-artifacts/market-analysis/2560-normal.png（SEM-001）
- audit-artifacts/btc-derivatives/1920-normal.png（STATE-001 主面/DEN-002）与 2560-normal.png（PERF-001 首载 waiting）
- audit-artifacts/journey/*.png（Journey A/C）、audit-artifacts/metrics.json（全量客观数据）

## Acceptance Criteria

- 每条 Finding 关闭需: 修复 + 对应守卫测试 + ruff 0 + 相关 pytest 0 失败 + verify_pages 全量 PASS（策略页加 stress）+ 前后截图对比（复跑 ui3_audit_capture.py）。
- STATE-001 专项验收: 在无数据实例上,衍生品总览结论区显示「数据不足」语义;监控 topbar 不再出现 `0 项`。

## Deferred Findings

- U7 对比度全矩阵、键盘全流程走查、populated 抽屉链路（Journey B）、新增图表 aria 复核——均 NEEDS RUNTIME VERIFICATION（真实数据实例 + 批量工具）,不冒充已验。
- P2-001 fresh_until、P2-003 URL 持久化、P2-004 组合感知（整改指令 DEFERRED 在案）。

## Rejected / Overdesign Ideas

见主报告 §8/§9——七条已过滤误报 + 全部建议均为局部修复,无重写类提案。
