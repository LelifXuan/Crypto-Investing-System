# 01 — PAGE INVENTORY（页面清单）

- 来源: `app/web/router.py` 路由注册 + `app/static/main.js` pageModules + `tests/verify_pages.py::PAGE_ROUTES`（代码事实，非产品假设）。
- 共 11 条页面路由（10 个 SPA 页 + 1 个 legacy alert-center，后者无导航入口但路由与测试仍存在）。

| Route | Page ID | Primary Purpose | Main Modules（前端） | Primary User Task | Known States |
|---|---|---|---|---|---|
| `/monitoring-page` | monitoring-overview | 每日总览：市场什么状态、数据可不可信 | `pages/monitoring.js`（1683 行）：topbar（宏观总分/技术观测/数据源健康）、宏观分组、alerts、治理底栏 | "今天该不该动手？数据可信吗？" | 冷启动占位(U5已偿)/正常/降级/数据源红态 |
| `/indicators-page` | market-analysis | 单标的×单周期技术指标工作台 | `pages/analysis.js` + `analysisWorkbench.js` + `analysisInspection.js`：9 信号卡、图表、live quote、检查器 | "这个标的这个周期技术面如何？" | skeleton/正常/标的热身/stale |
| `/structure-page` | market-structure | 形态结构识别（摆动/突破/区间/通道） | `pages/structure/index.js` → `structure.js`：SVG 图 + 结构标签 + 标的/周期切换 | "价格结构给出了什么关键位？" | 图表渲染中/正常/切换竞争(stress覆盖) |
| `/market-events-page` | market-events | 事件信息流 + 宏观日历翻译 | `pages/market_events.js`：feed shell、事件卡、翻译 | "最近发生了什么、影响多大？" | 冷/正常/翻译降级/满载未审计(U6) |
| `/macro-calendar-page` | macro-calendar | 接下来公布什么数据 | `pages/macro_calendar.js`：日历卡、事件窗口 | "什么数据即将落地？" | 正常/空态卡(已偿) |
| `/strategy-page` | ai-strategy | 品种×周期机会矩阵（核心决策页） | `pages/strategy/`：index(编排)+adapter+18 render 模块；ScanMatrix/ScanRanked/DetailPanel/PeriodOpportunity/TimeframeFocus… | "哪个品种哪个级别现在能做？" | 等待数据/正常/无机会/旧快照/抽屉15单元 |
| `/btc-derivatives-page` | btc-derivatives | BTC 期权墙/期限结构/对冲工作台 | `pages/btc_derivatives.js`：墙位矩阵(有效/不足分层)、期限矩阵+迁移图、对冲表单 | "期权结构会砸盘吗？怎么对冲？" | 正常/数据不足/墙位insufficient态/满载未审计(U6) |
| `/ashare-etf-page` | ashare-etf | A股 ETF 定投/再平衡模拟 | `pages/ashare_etf.js`：行情、现金流/HALO、模拟表单、净值曲线 | "ETF 定投值不值？" | 正常/缺历史待态卡(已偿)/模拟中 |
| `/gold-allocation-page` | gold-allocation | 黄金配置工作台 | `pages/gold_v5.js`：决策+技术+衍生品+治理四区、策略表单 | "黄金怎么配？" | 正常/VEGAS/币种切换/表单校验 |
| `/knowledge-page` | knowledge-base | 145+ 术语速查 | `pages/knowledge.js`：hero、搜索、词条抽屉 | "这个术语什么意思？" | 正常/搜索空态/词条展开 |
| `/alerts-page` | alert-center | （legacy）提醒中心 | `pages/alerts.js` | —（无导航入口；verify_pages 仍测） | 正常 |

**路由事实备注**: 全部路由共用单一模板 `templates/page.html`（壳 + `<main id="page-root">`），SPA 由 History API 驱动（`data-page-link` → pushState → boot()），页面模块动态 import 且失败会被逐出缓存允许重试。
