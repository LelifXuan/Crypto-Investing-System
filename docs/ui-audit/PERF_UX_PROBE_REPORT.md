# 性能与体验实机探针报告（冷启动 / SPA 切页 / 逐区域）

- 日期: 2026-10-02 ｜ 模式: **Playwright 实机探针 + 归因测量**（非目测打分）
- 视口: 2560×1600（用户默认分辨率）｜ 后端: 自拉 uvicorn 实例（默认 worker profile，贴近真实使用）
- 工具: `source/tests/perf_deep_probe.py`（cold / spa / sweep / profile 四阶段）
- 证据: `audit-artifacts/perf-probe/`（cold_start.json / spa_switch.json / section_sweep.json / cpu_profiles/ / shots/）
- 本轮**只诊断不改产品代码**；优化计划见 §7，待批准后执行

---

## 1. Summary

**「卡顿」与「结果不能快速展示」不是单点问题，是四层原因叠加**（按影响排序）：

1. **服务端单进程存在秒级阻塞窗口** —— 页面加载触发重型端点时，独立探针（与浏览器无关的
   直连客户端）的本地静态请求被卡出 **3192ms / 1110ms / 956ms** 尖峰；冷启动 gold 页曾出现
   **TTFB 4447ms**（同一 URL 空闲时 1–4ms）。
2. **前端串行等待链** —— gold 冷启动等 `charts.js`（实测 fetch 4083ms）完成后才发业务 API，
   期间空转 4.2s；ashare 走 quotes→simulation→plan→**simulation（2071ms）** 四段串行。
3. **API 返回后整页同步渲染的长任务** —— btc 仪表盘数据落地后 34ms 起一个 **1632ms** 长任务、
   analysis 1201ms、ashare 384+242ms：这正是"数据都回来了但页面还没出来"的体感来源。
4. **重复加载与轮询噪声** —— `dom.js`/`charts.js` 带与不带 `?v=` **双份拉取解析**（29–50KB×2）；
   analysis 页单次冷启动打出 **20 个 `/api/v1/precompute/hint`**（串行链实测 0–14ms 一个连一个）。

## 2. 冷启动逐页指标（新 context，无缓存）

| 页面 | 真内容 (ms) | LCP (ms) | DCL (ms) | 长任务Σ/max (ms) | CLS | DOM | API 数 |
|---|---:|---:|---:|---:|---:|---:|---:|
| gold-allocation | **9361** | 9396 | 4578 | 858 / 420 | 0 | 338 | 2 |
| market-analysis | **3814** | 3792 | 1769 | **3195 / 1201** | 0.054 | 322 | **22** |
| ai-strategy | 1491 | 1352 | 129 | 123 / 67 | 0 | 259 | 1 |
| ashare-etf | 1387 | 1420 | 715 | 963 / 384 | 0.015 | 531 | 4 |
| monitoring-overview | 1228 | 2396 | 316 | 381 / 132 | **0.234** | 1381 | 3 |
| btc-derivatives | 895 | 904 | 492 | **1859 / 1632** | 0 | 617 | 1 |
| market-structure | 727 | 744 | 616 | 177 / 113 | 0.004 | 206 | 0 |
| knowledge-base | 651 | 664 | 239 | 438 / 218 | 0 | **4122** | 0 |
| macro-calendar | 550 | 752 | 143 | 376 / 168 | 0 | 612 | 1 |
| market-events | 156 | 1360 | 113 | 155 / 93 | 0.054 | 695 | 2 |

## 3. 根因归因

### R1（最重）服务端单进程阻塞窗口 —— "结果不能快速展示"的第一元凶

- **实测**: 独立直连采样器（每 150ms 请求一次本地静态文件）在浏览器页面加载期间被卡出
  `3192, 1110, 956, 875, 853, 750, 612ms` 尖峰；空闲时全部 3–5ms。
  同期 gold 冷启动 TTFB 4447ms、`charts.js` 单次 fetch 4083ms、`dom.js` 285/847ms。
- **机制**（源码归因）:
  - 重型 CPU 计算写在 `async def` handler 里直接跑在事件循环上：
    `ashare_etf.py:237 async def _simulation(...)` 内同步调 `run_simulation(...)`（实测 539ms + 2071ms）；
    `gold.py:672/808 workbench` 端点内直接跑 `_compute_technical_indicators` 等指标计算（charts 端点 1666ms）；
  - `main.py lifespan` 在同一进程内起 6 类 worker（event bus / market stream / indicator monitor /
    event feed / translation / precompute），与请求处理共享事件循环与 GIL；
  - SQLite 单写边界使写入排队，进一步放大停顿。
- **体感**: 任何页面在重型端点计算期间做任何操作（切换、刷新、甚至加载静态资源）都会"卡住"，
  这解释了 verify_pages 快（串行独占）但真实使用慢（并发+后台任务）的差异。

### R2 前端串行等待链 —— "打开半天不出结果"

- **gold-allocation（9.4s）**: 文档 4.4s（R1）→ 解析后等待 `charts.js` fetch **4083ms** → 才发
  `/gold/workbench`（87ms）→ `/charts/{snapshot_id}`（1666ms）→ 真内容 9361ms。
  页面 JS 在 4.6–8.8s 之间**只在等一个本地静态文件**。
- **ashare-etf**: `/etf/quotes` → `/ashare-etf/simulation`（539ms）→ `/rebalance/plan` →
  **再次 `/ashare-etf/simulation`（2071ms）**：同一计算跑了两遍，第二遍还最慢。
- **market-analysis**: `/market-prices/marks/latest?prefer_live=true`（**2364ms**，实时行情外呼）
  与 bundle（1006ms）并行还行，但随后 `precompute/hint` 轮询把 3.2–7.1s 打成 20 个请求。

### R3 API 落地后的同步整页渲染 —— "数据到了但页面卡一下"

- btc: `/btc-derivatives/dashboard` 结束后 34ms 起 **1632ms 长任务**（11 卡 + 全部 Chart.js 实例
  同步初始化；CPU 采样中 `chart.umd.js` self-time 373+64ms、`charts.js:411` 289ms，其余为样式/布局/绘制）。
- analysis: bundle 落地后 **1201ms 长任务**（信号卡 9 张 + 图表网格重建；伴随 CLS +0.031/+0.023，
  `analysis-chart-grid` 与信号卡区域在渲染时上下跳动）。
- 切页同款: ashare 切页 **621+361ms**、monitoring 切页 272+184+156ms。

### R4 重复加载与轮询噪声

- `core/dom.js`（29KB）与 `ui/charts.js`（50KB）同时被**带 `?v=` 与不带**两种方式拉取
  （analysis 冷启动 waterfall 各出现两次，d=285/847ms），等于每页多下载多解析一份。
- `precompute/hint`: analysis 单次冷启动 **20 次**（串行链 `hint → hint (wait 0–14ms)` ×10 组）；
  monitoring/切页各带 1–4 次。轮询没有节流，抢占 R1 的阻塞窗口时雪上加霜。

### R5 资产体积基线（每页固定成本）

- CSS **437KB** 全站一份；JS 每页 444–882KB，其中 `knowledge.js`（**206KB**）经 `dom.js` 引入
  **每页都携带**（知识库目录全量）、`chart.umd.js`（**202KB**）连无图页也加载。
- analysis 冷启动共 60 请求 / 882KB JS，是 10 页里最重的。

### R6 布局偏移（CLS）——"页面跳一下"

- **monitoring CLS 0.234**（超过 0.25 红线边缘）：`monitoring-macro-grid` + `summary-surface` +
  `governance` 三块在数据落地时整块位移（骨架与内容不等高）；LCP 2396ms 比真内容 1228ms 晚
  1.2s，正是反复重排的结果。
- market-events 0.054（stagger reveal 动画位移）、analysis 0.054（图表网格）、ashare 0.015。
- 每页 `div#app-shell-health.app-sidebar-foot` 固定贡献一次 +0 位移（壳层健康芯片插入）。

## 4. SPA 切页（同会话逐个横栏）

| 切到 | 点击→真内容 (ms) | 切换期长任务Σ (ms) | 新加载 JS (KB) |
|---|---:|---:|---:|
| gold-allocation | **1698** | 453 | 41.5 |
| ashare-etf | **1323** | **1144** | 65.7 |
| market-events | 1120 | 417 | 31.3 |
| market-structure | 960 | 55 | 149.4（含 charts.js 首载） |
| knowledge-base | 924 | 0 | 31 |
| btc-derivatives | 852 | 0 | 93.7 |
| monitoring-overview | 716 | 612 | **244.4**（monitoring.js 69.7 + index/adapter/renderDetailPanel 等多模块） |
| market-analysis | 651 | 651 | 0（冷启动已载） |
| ai-strategy | 479 | 0 | 0 |
| macro-calendar | 333 | 68 | 28.5 |

- 切页普遍 0.5–1.7s：**模块 fetch → boot → API → 同步渲染** 四段串行，无预载/预热。
- monitoring 切页一次拉 7 个模块（adapter.js 还因 `?v=` 不同出现两份 21.7KB）。

## 5. 视觉与体验问题清单（逐处，DOM 扫描 + 截图核验）

**gold-allocation**
1. 顶部操作区一排 **6 个灰色「… ?」小 chip**（建议执行 ×2、区间内、回撤确认、建议加仓、定投门槛），
   标签重复（两个"建议执行"）、语义相近、affordance 弱，首屏抓不住"今天该干什么"。
2. **COT 净投机显示 `0.014492753623188406`**（18 位原始小数）——与 UI3-SEM-001 同类的量纲问题
   在 gold 页仍存在。
3. Volume 图 Y 轴为 `80,000,000.00` 式原始长数字（gold_v5.js 未传 ticks 格式化，代码佐证），
   与 market-analysis 已做的亿万量级格式化不一致。
4. 6 张图表卡占 1916px 高、文本仅 102 字符，纵轴/横轴标注稀疏，扫视收益低。

**monitoring-overview**
5. 摘要 headline 两句话硬接：「BTC 日线判断偏多。入场、止损或止盈价位缺失或几何关系无效，
   计划已阻止执行。」——结论与阻断原因混在一句里，需拆层级（结论 headline + 阻断原因单独行）。
6. CLS 0.234 的整块跳动（宏观格/摘要/治理栏）在加载中明显可见（见 R6）。
7. 宏观指标明细 6 行折叠条带每行仍高约 55px、行内只有标题+计数+展开按钮（占 ~330px 空白权重）。

**ai-strategy**
8. 15 格中 13 格「无机会」+ 1–2 格「数据更新中」，矩阵区文本 449 字符 / 高 1292px；
   RANKED 右栏只有顶部一个空态小盒，下方 ~1000px 纯空白 —— UI3-STATE-003 的"右半屏死白"
   在门禁常态（零合格机会）下仍大面积存在。

**knowledge-base**
9. 内容列 **3917 个 DOM 节点、592 个小字元素**、8 个类目行只给「N 词条 + 展开」计数壳；
   冷启动长任务 218/161ms（同步 innerHTML），知识词条继续扩容会更慢。

**全站共性**
10. 小字（<11px）全站累计 ~700 处（macro 28、ashare 27+27、gold 12+11+6、analysis 17+9+6 …），
    2560×1600 下可读性弱、层级发灰。
11. 每页固定 437KB CSS + 206KB knowledge.js + 202KB chart.umd.js 基线成本（见 R5）。

## 6. 测量方法与可信度（含甄别过程）

- **数据可信部分**: 所有计时/长任务/CLS/瀑布/区域扫描均为 Performance API + DOM 派生，
  逐页 API 列表与页面语义自洽（如 monitoring 独有 dashboard+macro-overview）。
- **甄别记录 1（测量陷阱）**: 初版验证用 `httpx.get()` 每次新建 client，测出"本地静态恒定 ~1s"的
  **假象**（A/B 实验：复用 client 后 2–7ms）。所有服务端延迟结论已改用复用 client 采样复核。
- **甄别记录 2（截图显示管线）**: 复核过程中发现**大尺寸整页 PNG 在显示环节出现内容串图**
  （同一批截图目视内容与文件名不符），已用「裁剪小图 + 标题裁片 + 文件体积/像素比对」三方
  交叉核验：**截图文件本身内容正确**（如 decisive-strategy.png 标题裁片确为「AI 策略」），
  §5 的视觉结论均来自核验通过的裁片。后续引用截图作证据时建议同样用裁片核验。
- profile 阶段 CDP CPU 采样显示 `chart.umd.js` 为图表页主要 JS self-time 来源；长任务里
  相当部分为样式/布局/绘制（不在 JS 采样内），故 §3-R3 以时间相关性（API 结束后几十 ms 起）归因。

## 7. 优化计划（按 ROI 排序，待批准后执行）

| 优先 | 项 | 预期收益 |
|---|---|---|
| **P0** | 重型 CPU 端点移出事件循环：`run_simulation`、gold workbench 指标计算等包 `asyncio.to_thread`（或进程池）；worker 与请求隔离（WORKER_PROFILE 分离部署或至少读写分离） | 消除 1–3s 全局停摆（R1），所有页面的 TTFB/静态/API 同时受益 |
| **P0** | API 落地渲染分帧/分块：图表与卡片分批 rAF 渲染、骨架与内容等高 | 消除 1.2–1.6s 长任务（R3）与 monitoring CLS 0.234（R6） |
| **P1** | 打断串行链：gold 启动不等 `charts.js`（内联关键路径/预载）；ashare 双 simulation 合并/去重 | gold −4s、ashare −2s（R2） |
| **P1** | `precompute/hint` 节流合批（指数退避 + 页面可见性门控）；模块 `?v=` 单一化，消除双份拉取 | 减 20 次请求/页 + 80KB 重复解析（R4） |
| **P2** | 资产瘦身：knowledge.js 懒加载（拆 catalog/tooltip 两半）、chart.umd.js 按需 import、CSS 关键路径拆分 | 冷启动基线 −400KB（R5） |
| **P2** | 视觉整改：COT/Volume 量级格式化（复用 `formatMagnitude`）、gold 操作 chip 收敛为 1 主 2 次、监控 headline 拆行、ai-strategy 空态右栏治理、小字下限 11px | §5 全部清单 |
| **P3** | 切页预载（hover/idle 预取下一页模块） | 切页 −300–800ms（§4） |

## 8. 复跑方式

```bash
BASE_URL=http://127.0.0.1:8002 python tests/perf_deep_probe.py                  # 全四阶段
BASE_URL=http://127.0.0.1:8002 python tests/perf_deep_probe.py --phase cold
BASE_URL=http://127.0.0.1:8002 python tests/perf_deep_probe.py --phase spa
BASE_URL=http://127.0.0.1:8002 python tests/perf_deep_probe.py --phase profile --profile-pages gold-allocation,btc-derivatives
```

产出 `audit-artifacts/perf-probe/`（summary.json 汇总 + 各阶段明细 + CPU 归因 + 截图）。
