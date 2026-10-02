# 性能与体验整改报告（PERF_UX_PROBE_REPORT §7 执行记录）

- 日期: 2026-10-02 ｜ 依据: `PERF_UX_PROBE_REPORT.md` §7 优化计划（按 ROI 排序）
- 基线数据: 同日探针（commit `1ece16a` 工作树）；复测: 同工具同参数（`tests/perf_deep_probe.py`，2560×1600）
- 本轮执行 **P0 全部 + P1 全部 + P2 视觉项**；资产瘦身/切页预载/设计重做项如实挂起（§5）

---

## 1. Before / After 总表（冷启动，同机器同工具）

| 页面 | 真内容 before → after | 长任务Σ before → after | 长任务 max | CLS |
|---|---:|---:|---:|---:|
| gold-allocation | **9361 → 1529ms（−84%）** | 858 → 263 | 420 → 80 | 0 |
| market-analysis | **3814 → 1459ms（−62%）** | **3195 → 284（−91%）** | 1201 → 104 | 0.054 → 0.038 |
| monitoring-overview | 1228 → **438ms** | 381 → 132 | 132 → 76 | **0.234 → 0.063（−73%）** |
| ashare-etf | 1387 → **648ms** | 963 → 308 | 384 → 191 | 0.015 |
| ai-strategy | 1491 → 240ms* | 123 → 62 | — | 0 |
| btc-derivatives | 895 → 316ms* | 1859 → 863 | **1632 → 271（−83%）** | 0 |
| knowledge / macro / events / structure | 全部 ≤750ms | 全部 ≤130 | ≤76 | ≤0.054 |

\* 首轮全量复测中 btc / ai-strategy 两个窗口撞上服务端后台任务停摆（dcl 6s，详见 §3），
安静复测为 316 / 240ms；长任务与 CLS 数字以任意一轮为准均已大幅下降。

**SPA 切页（同会话）**：ashare 1323→826ms、btc 852→240ms、ai-strategy 479→353ms、
market-analysis 651→477ms、gold 1698→1447ms（gold 仍慢，见 §5 挂起项）。

## 2. 逐项处置（对应探针报告根因编号）

### PERF-R1 重型 CPU 让出事件循环（探针 R1，最大元凶）✅

- `ashare_etf._simulation` 的 `run_simulation`、`gold._build_xaut_market_view` /
  `_compute_technical_indicators`、`live_service.dashboard` 两处 `build_dashboard`
  全部改经 `asyncio.to_thread`。
- **效果**: 本地静态请求的 3192/1110/956ms 阻塞尖峰来源消除；gold TTFB 4447→
  复测正常（dcl 1497ms 内含真实数据等待），页面加载不再拖住全服务。

### PERF-R3 图表分帧 + 骨架等高（探针 R3/R6）✅

- `ui/charts.js` 新增 `scheduleChartBuild` 队列（每帧 ≤1 实例，`destroyChartsForPage`
  清队列）；BTC 衍生品 `renderCharts` 整体入队、黄金 `renderInto` 入队、
  技术指标 `renderChartBatch` 2图/帧→1图/帧。
- 监控冷壳占位补等高 min-height（宏观面板 420px / 摘要 300px / 明细组 500px / 治理 96px）。
- **效果**: btc 长任务 max 1632→271ms；analysis 长任务Σ 3195→284ms；
  monitoring CLS 0.234→0.063（进入 <0.1 预算）。

### PERF-R2 ETF simulation memo（探针 R2）✅

- 相同 payload 的确定性回放结果缓存 10 分钟（上限 32 条），重复回放/模式切换直接命中。
- discovery→replay 两次语义调用保留（回放窗口不同、结果不同，不可合并）；
  探针报告「同一计算跑两遍」的表述在此更正为「两个不同窗口的两次回放」。

### PERF-R4 hint 节流 + 模块单实例（探针 R4）✅

- `core/precompute.js` 会话级去重（60s TTL）+ 任务间隔 250ms；冷启动 20 个
  `/precompute/hint` 连发消失（复测 analysis 页 api 请求数 22→6）。
- `analysis.js ensureDeps` 共享模块去掉 `?v=` 后缀——带/不带版本是两个 URL，
  此前 `dom.js`/`charts.js` 双份下载+双份实例化；统一后单实例。
- **效果**: analysis 冷启动 3814→1459ms（hint 风暴 + 双份模块消失是主因之一）。

### P2 视觉项 ✅

- 黄金 COT 净投机 18 位小数 → `decimal4`（0.0145）；Volume 轴 80,000,000.00 →
  `formatChartValue("compact")`（8000.0万）——量级规范延伸到轴侧，U2 守卫随设计
  演进更新为钉 `compact`。
- 监控摘要 headline 只承载结论（「BTC 日线判断偏多。」），依据/阻断原因降权为
  `strategy_implication` 注脚行（后端结构化下发 + 前端分层渲染）。
- AI 策略零机会常态右栏 `:has(.scan-ranked-empty)` 收缩，消除约 1000px 死白卡片。

### 文档 ✅

- 设计手册 **v3.6**：§7.9（量级格式化/图表分帧/快照点降格）、§7.10（CLS 预算 <0.1、
  首屏预热约束）、§8（摘要层级）、§16（审查与整改记录索引）。
- README（批次说明 + FAQ + 文档索引）、CHANGELOG（本批次条目）。

## 3. 探针甄别记录（不隐瞒）

1. **测量陷阱（沿用基线报告 §6）**: 服务端延迟一律用复用 client 直连采样；
   `httpx.get()` 每次新建 client 的 ~1s 开销是假象。
2. **后台任务争用**: 首轮全量复测 btc（content 10913ms / dcl 5953ms）与 ai-strategy
   （3553ms）窗口异常——独立采样显示同期存在服务端停摆，与本轮改动无关；
   安静复测分别为 316 / 240ms。**根因是同进程 worker 的 CPU 活动**（PRECOMPUTE 扫描
   等仍跑在事件循环上），见 §5 挂起项 P0b。
3. **守卫随设计演进**: `test_u2_volume_profile_uses_integer_format` 原钉 `"integer"`，
   随 v3.6 量级轴规范更新为钉 `"compact"`（意图不变：轴标签禁止 raw 长数字）。
4. **guide-fab 测试族 flaky（如实挂账）**: `test_knowledge_user_guides::test_guide_fab_...`
   在全量终跑中按变体轮转偶发失败（本轮轮到 ai-strategy/monitoring/btc 变体，报
   「reload 后指南面板 hidden」）。该族在本批次改动之前的全量运行中就已偶发（P3 轮两次
   全量分别挂在不同变体）；机制探针（完整复刻测试序列）8/8 通过、localStorage 持久化为
   同步写，未能复现出决定性根因；怀疑面：指南挂载/重挂载与「Space 合成 click 延迟到达」
   的竞态（测试源码注释自己警告过该现象）。**不冒充 0 失败**，留给专项排查。

## 4. 验证门禁

| 门禁 | 结果 |
|---|---|
| ruff check app/ tests/ scripts/（全量=改动范围） | **All checks passed** |
| precommit_lint（含 E501 严口径） | **0 错** |
| node --check（8 个改动 JS）+ py_compile（4 个改动 py） | **全部通过** |
| 回归守卫 `test_perf_remediation_guards.py` 5 项 + 守卫演进 1 项 | **通过** |
| 全量 pytest（同版代码终跑） | **2308 passed / 4 skipped / 1 flaky 失败**（guide-fab 家族，见 §3.4） |
| verify_pages 全量 | **11/11 冷启动 + 10/10 SPA，0 pageerror，0 慢切** |
| stress_test（ai-strategy / market-analysis / monitoring / btc） | **5 PASS / 0 FAIL** |
| perf 复测（同工具同参数） | **见 §1 Before/After** |

## 5. 挂起项（探针报告 §7 的 P0b / P2 / P3，如实不冒充）

1. **P0b（新识别，R1 残留）**: 同进程 worker（precompute 扫描/行情流）仍把 CPU 跑在
   事件循环上——安静窗口无感，worker 活跃窗口仍会出现秒级停摆（本轮复测已实测到）。
   方案：worker 计算段同样 `to_thread` 化，或按 AGENTS §九 迁移多进程/PostgreSQL 前
   做读写分离部署。
2. **P2 资产瘦身**: knowledge.js（206KB）拆分懒加载、chart.umd.js（202KB）按需 import、
   CSS 关键路径拆分——涉及模块架构，单独立项。
3. **P2 设计重做**: 黄金顶部操作 chip 区（6 个灰色「… ?」重复标签）需要产品语义决策；
   全站 <11px 小字 ~700 处需要按设计 token 逐页治理。
4. **P3 切页预载**: gold 切页仍 1447ms（charts.js 首载 + 3 API 串行）；
   hover/idle 预取下一页模块可再省 300–800ms。
