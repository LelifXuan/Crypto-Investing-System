# 02 — PAGE PURPOSE AUDIT（页面职责审计）

- 模式: AUDIT ONLY ｜ 证据: 运行态截图（audit-artifacts/）、DOM 指标（metrics.json）、源码（渲染模块清单）
- 每页强制句式: **This page exists to help the user ________.**

## 逐页职责

### monitoring-overview `/monitoring-page`
> 帮助用户在 1 分钟内回答"今天市场什么状态、数据可不可信"。

- Primary question: 宏观什么状态？数据源可信吗？全局方向有没有？
- Core decision: 今天是否具备动手前提。
- Primary: topbar KPI 条、宏观环境总分卡、全局市场摘要（TERMINAL BRIEF）。
- Supporting: 宏观指标明细（折叠）。
- Evidence: 明细展开内容、数据源状态卡。
- Audit: DATA GOVERNANCE 底栏、Shell 健康 chip。
- Navigation: 无显式"去策略页"入口（见 07 Journey A）。
- Duplicate/Noise: 未发现。
- **判定: 单一职责成立。** 风险点: 全局摘要 6 格中 5 格为占位态时与宏观格视觉平权（→ UI3-HIER-001）；topbar 计数 KPI 在数据缺失时呈现"0 项"事实态（→ UI3-STATE-001 系统面）。

### market-analysis `/indicators-page`
> 帮助用户对单一标的×单一周期回答"技术面证据是什么"。

- Primary question: 趋势/动量/波动/成交量证据各指向什么？
- Core decision: 无（架构上刻意不发布方向结论——方向归监控/策略所有，README 与 P0-QNT-001 后的口径一致）。
- Primary: 9 信号卡网格 + 6 图表区。
- Supporting: 标的/周期切换器、标记价格栏。
- Evidence: 每卡的判定短语（"偏多，价格站在 EMA20/50/200 之上"）。
- Audit: 标记价格 vs 最新成交差值、更新时间。
- **判定: 职责成立且"无整页结论"是设计而非缺陷（不立 Finding）。** 风险点: 9 卡 hero 数值量纲混杂（→ UI3-SEM-001）。

### market-structure `/structure-page`
> 帮助用户回答"价格结构给出了哪些关键位与形态"。

- Primary: SVG 结构图表（摆动/突破/区间/通道）。Supporting: 标的/周期切换。Evidence: 结构标签。
- **判定: 单一职责成立。** 本轮隔离库下图表正常渲染（截图 secondary/），无新 Finding。

### market-events `/market-events-page`
> 帮助用户回答"最近发生了什么事件、影响多大"。

- Primary: 事件 feed。Supporting: 翻译。
- **隔离库下数据不足，真实满载态: `WAITING_FOR_REAL_FULL_STATE`（U6 挂账继续）。**

### macro-calendar `/macro-calendar-page`
> 帮助用户回答"接下来公布什么数据、何时"。

- **判定: 单一职责成立**（隔离库下为空态卡，属诚实空态）。无新 Finding。

### ai-strategy `/strategy-page`
> 帮助用户回答"哪个品种、哪个交易级别，现在能不能做、依据是什么"。

- Primary: 15 格机会矩阵。Decision: ranked 排序 + 抽屉（方向/入场/止损/目标/杠杆/证据）。
- Supporting: 刷新扫描、周期说明脚注。Evidence: 抽屉证据栈/审计。Audit: 快照时间/数据就绪。
- **判定: 核心决策页职责成立。** 风险点: 零合格机会常态下 ranked 列 ~1100px 空白（→ UI3-STATE-003）；等待态无 per-cell 进度/代际（→ UI3-COPY-001）；已计算的「无机会」格可点、数据更新中格不可点（脚注已说明 → Observation，不立 Finding）。

### btc-derivatives `/btc-derivatives-page`
> 帮助用户回答"期权结构会不会砸盘、要不要对冲、怎么对冲"。

- Primary: 标准到期日期限矩阵（真实墙位数据，有效/不足分层良好）。Decision: 对冲参数栏 + 保护规划（折叠）。
- Evidence: IV/基差期限结构、行权价表面、迁移图。Audit: DATA GOVERNANCE 底栏（5/6 源、快照时间）。
- **判定: 职责成立。** 风险点: 总览结论在数据缺失时仍输出分析性措辞（→ UI3-STATE-001，P1）；期权情绪/保护成本两张快照点图占时序图尺寸（→ UI3-DEN-002）。

### ashare-etf `/ashare-etf-page`
> 帮助用户回答"A股 ETF 定投/再平衡值不值"。隔离库下缺历史 JSON（技术债 T4 相关），待态卡诚实呈现。职责成立。

### gold-allocation `/gold-allocation-page`
> 帮助用户回答"黄金怎么配"。四区（决策/技术/衍生品/治理）职责清晰，26 卡。无新 Finding。

### knowledge-base `/knowledge-page`
> 帮助用户回答"这个术语什么意思"。

- **判定: 职责成立**。风险点: DOM 重量（587 card 元素/400 chip 在首屏已存在，metrics.json）→ UI3-PERF-001（Observation 级）。

### alert-center `/alerts-page`（legacy）
- **实际渲染的是 ai-strategy 页**（`web/router.py:99-102` title 与 page_id 均传 ai-strategy）→ **UI3-NAV-001（P2）**：alerts UI（`pages/alerts.js`）成孤儿；`verify_pages.py` 的 alert-center 检查实际在测策略页（门禁失真）；知识库多条 `page_refs: ["alert-center"]` 指向不复存在的页面。

## 重点专项结论

- **Page without purpose**: 无。
- **Multiple primary purposes**: 无（监控页"状态+可信度"属同一问题两面）。
- **Wrong content ownership**: alert-center 路由（上述）；技术指标页无方向结论属**正确归属**。
- **Overview creep**: 未发现（监控页明细默认折叠，未膨胀）。
- **Audit overload**: 未发现（治理底栏单行化良好）。
