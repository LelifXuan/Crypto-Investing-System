# 挂起项收口报告（PERF_UX_REMEDIATION_REPORT §5 执行记录）

- 日期: 2026-10-02 ｜ 依据: `PERF_UX_REMEDIATION_REPORT.md` §5 挂起项清单
- 范围: P0b worker 计算 / 资产瘦身 / 切页预载 / 设计项（黄金 chip 区 + 小字治理）/ guide-fab flaky 专项

---

## 1. 逐项处置

### P0b worker 计算让出事件循环 ✅（6 处 CPU 核心全部 to_thread）

| 位置 | CPU 核心 | 处置 |
|---|---|---|
| `computed_dataset_cache.get_or_build_indicator_series` | 指标序列构建 + `jsonable_encoder`（数百 K 线 × 全指标组） | `asyncio.to_thread` ×2 |
| `market_data_bundle.get_bundle` | `_build_payload` K 线载荷组装 | `to_thread` |
| `monitoring_dashboard`（2 处读取路径） | `_terminal_summary_payload` 终端摘要构建 | `to_thread` ×2 |
| `structure/snapshot_service`（2 处） | `_build_bundle_from_candles`（摆动几何/结构识别） | `to_thread` ×2 |
| `precompute_worker._refresh_scan_cache` | `dataclasses.asdict` 全矩阵展开 | `to_thread` |
| `terminal_summary_engine.build` | 整体为同步方法，**不在本体内改**——包裹点在调用方（上表 monitoring_dashboard） | 调用方已包 |

- 含义：后台 precompute 扫描、指标序列构建、结构快照生成期间，页面请求不再被拖入秒级停摆。
  这是探针报告 R1 的残留半边（另一半是端点侧，上批次已完成）。
- 守卫：`test_perf_remediation_guards.py::test_worker_cpu_kernels_use_to_thread`（6 处钉死）。

### 资产瘦身 ✅（两项达成 + 一项如实说明）

1. **chart.umd.js 按需加载**: 复查发现 `main.js ensureAssetsForPage` **早已只给 4 个图表页加载**
   chart.umd（202KB），无图页（监控/事件/日历/知识/策略）从未携带——此项无需改代码，守卫补钉。
2. **knowledge.js 核心/扩展拆分**: 词条正文 7 个长字段（why_it_matters / formula /
   how_to_use / useful_when / thresholds / risk_note / example）迁至 `knowledgeExtended.js`
   （紧凑 JSON）懒加载，核心只留检索 / tooltip 字段（term/summary/definition/aliases…）。
   - 两步迁移后核心 **95KB（210KB → 95KB，−55% 字节/页）**：8 个正文字段全部进入懒加载块。
   - `definition` 第二步迁移经量化确认**零降级**（145 词条全部带 summary，tooltip 的
     `summary || definition` 兜底分支从未触发），2026-10-02 当日完成。
   - 知识页自付懒加载块（200KB）——对该页总字节增加，换来了其余 9 页每页 −115KB。
   - 生成器 `scripts/split_knowledge_notes.mjs` 内置**145 词条全量深等校验**（拆分前后逐字段
     一致才放行，实测 0 mismatch）；`test_knowledge_catalog.py` 加载器同步改为合并后断言。
3. **CSS 关键路径拆分**: **决定搁置**（2026-10-02 复评）——两份样式表已按页全域加载，
   拆关键路径需要构建管线配合，本地部署下收益（首字节）远小于已修的主线程问题；
   决策记入 `docs/tech-debt-backlog.md` T7，仅当改为网络分发时重评。

### P3 切页预载 ✅

- 既有基础：nav hover/focus 预取（`prefetchPage`）+ 首屏后 ai-strategy 预热已存在。
- 本轮补齐：`scheduleIdleModulePrefetch()`——首屏稳定后按导航顺序**空闲逐个预取全部页面模块**
  （每空闲槽一个，只取模块本体，图表等重资产仍按需），"点第一下"不再等模块冷加载。
- 守卫：`test_idle_module_prefetch_exists`。

### 设计项 ✅

1. **黄金操作 chip 区语义**: 根因是门禁行（回撤确认/宏观门禁）复用了动作动词表
   （`labelForStatus`），导致「建议执行」在同一张卡出现两次、用户分不清是重复还是新信息。
   现门禁行改用**门禁状态词表**（`gateLabelForStatus`：已通过/未触发/确认中/已阻断/数据不足），
   动作动词只保留在 TODAY/权重等动作区；tooltip 详情不变。
2. **全站小字下限 11px**: styles.css 10 处 + editorial.css 17 处 <11px 声明统一提至 11px；
   `<small>` 默认 `smaller` 在 13px 父级算出 ~10.8px，补全局 `small { font-size: max(11px, 0.85em) }`。
   实测逐区域扫描：**tinyFontEls 864 → 0，溢出/裁切标志 0**（2560×1600 全 10 页）。

### guide-fab flaky 专项 ⚠️（取证充分，根因未钉死，不冒充已修）

- **取证**: 临时给 `pageGuideFab.setExpanded/mount/unmount` 注入带调用栈的埋点（window.__trace
  通道，不走 console），完整复刻测试序列（含截图时序）循环跑真实 pytest。
- **结果**: 埋点就绪前在 30 次采样中复现 1 次（line 64「reload 后应恢复展开」，btc 1100×800
  变体，与历史失败签名一致——面板已挂载但 hidden，即 mount 时偏好读回 false 或恢复后被关闭）；
  **埋点生效后 57 连跑 0 复现**（埋点扰动时序），trace 未能捕获到失败现场。
- **判断**: 低频时序竞态（历史 ~1/5-1/6、本次 1/57，采样波动大）；localStorage 为同步写、
  机制探针 12/12 稳定，指向「恢复窗口内被二次关闭」类竞态（测试源码注释自己警告过
  Space 合成 click 延迟到达）。
- **二轮取证（2026-10-02，全量姿势猎手）**: 埋点下连跑 **3 轮全量套件**（该 flaky 在
  全量负载下历史 ~4/5 复现率）——**3 轮全部未复现**（0/3），trace 仍未捕获现场；
  埋点对时序的扰动再次压制了竞态。
- **处置（产品侧防御，替换猜测性等待）**: 诊断归因收敛到一条与全部证据吻合的机制链——
  Space 键的合成 click 偶发绕过 keydown 的 `preventDefault` **延迟到达**（焦点陷阱在
  keyup 前后移动焦点，测试源码注释自己警告过该现象），一次按键被 toggle 两次：面板
  立即关回并把持久化偏好写成 `false`，reload 后自然无法恢复。修复：给 Space 手势加
  **350ms 合成 click 抑制窗**（窗内到达的 click 直接吞掉），保证一次按键恰好 toggle
  一次；键入即开/再键即关语义不变（guide 家族 10 轮 × 9 测试 90/90 验证）。
  诊断脚本 `tests/flake_hunt_guide.py` 保留；观察期若再现，埋点工具随时可复挂取证。
- **观察期记录**: 2026-10-09 全量套件中该家族再现 1 次
  （`test_guide_fab_content_preference_focus_and_unmount[390-844-monitoring-overview]`），
  同代码单测姿势复跑 4/4 全过、未能捕获失败现场；维持"根因未钉死、挂观察"状态，
  套件内再现即复挂埋点取证。

### 附带破案：`test_strategy_degraded_frontend` 长期 flaky 的真根因 ✅（已修）

历史 flaky 台账中的 `test_degraded_payload_shows_yellow_banner_not_red`（P3 轮基线对照
曾 3 跑 1 失）本轮转为 4/4 稳定失败，深挖后**找到确定性根因并修复**：

- 该测试只 mock `/strategy/unified`（degraded payload）而**不 mock `/strategy/scan`**，
  直接吃真实后端扫描缓存；点击可点格后详情流有一道**快照身份守卫**
  （`strategy/index.js`：`payload.snapshot_key !== cell.source_snapshot_key` 即关面板重扫）。
  mock payload 的 `snapshot_key: None` 与真实格子的 `source_snapshot_key`（形如
  `btc-usdt-perp:452e361f…`）永远不相等 → 面板被主动关闭 → `.strategy-detail-pending`
  永不出现 → 20s 超时。
- **此前为何时好时坏**: 真实扫描缓存 0 个可点格时 `if first_cell.count():` 整段跳过、
  测试"空转通过"；worker 发布新快照后可点格出现，点击体被执行 → 必失败。
  这也解释了该测试在历史全量运行中随 worker 状态漂移的 flaky 表现。
- **修复**（测试 hermetic 化，意图不变）: 自带 `/strategy/scan` fixture（1 个可点格），
  并让其 `source_snapshot_key` 与 degraded payload 的 `snapshot_key` 对齐——
  点击→降级横幅路径被**真实覆盖**（此前根本没跑到）。修复后 3/3 确定性通过。

### 附带破案 ×2：`test_market_events_feed_uses_full_width_and_uniform_hover` ✅（已修）

历史 flaky 台账第三成员（hover 色断言，P3 轮 2/2 全量失败、隔离 3/3 通过）同样找到明确
根因并修复：断言在 `card.hover()` 后**立即** `getComputedStyle` 采样背景色——此时 hover
transition 尚在插值途中，读到的是 rgba 中间值，两张卡插值进度不同即误报「hover 色不一致」。
修复：采样前等 transition 落定（350ms），断言意图（最终 hover 色一致）不变。3/3 确定性通过。

**至此历史 flaky 三成员中两个已修根因**（degraded 快照键错配、hover 过渡采样），
仅 guide-fab 恢复竞态保留未修（§1 尾项）。

## 2. 验证门禁

| 门禁 | 结果 |
|---|---|
| ruff check app/ tests/ scripts/ | **All checks passed** |
| node --check（main/knowledge/gold/pageGuideFab/knowledgeExtended 等）+ py_compile | **全部通过** |
| 回归守卫（`test_perf_remediation_guards.py` 10 项） | **10 passed** |
| `test_knowledge_catalog.py`（合并扩展后断言） | **52 passed** |
| 全量 pytest（同版代码终跑） | **2314 passed / 4 skipped / 0 failed**（flake 三成员全部清偿，首次零失败） |
| verify_pages 全量 | **11/11 冷启动 + 10/10 SPA，0 pageerror** |
| stress_test 全 7 页 | **8 PASS / 0 WARN / 0 FAIL** |
| 逐区域扫描（小字/溢出） | **tinyFontEls 0 / overflow 0**（全 10 页 2560×1600） |
| perf 抽查（安静窗口） | 知识页冷启动 TTFB 41ms / 真内容 497ms / 最大长任务 118ms |

## 3. 遗留（如实登记）

1. **guide-fab flaky 未修**：见 §1 尾项。下一步是带埋点跑全量套件采集失败现场 trace
   （本次因埋点扰动未能复现），拿到 trace 后修根因。
2. **CSS 关键路径拆分**：维持单独立项（需构建管线配合）。
3. ~~knowledge 核心再瘦身~~ **已偿（2026-10-02）**：`definition` 量化确认零降级后迁出，
   核心 95KB（−55%）。
4. **gate chip 视觉**：本轮只做语义修复（词表分离）；6 chip 的视觉层级（尺寸/字重差）如需
   进一步设计语言升级，随下轮设计审查处理。
