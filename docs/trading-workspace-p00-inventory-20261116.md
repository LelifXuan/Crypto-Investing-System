# 交易工作区重构 P00.1 静态盘点（2026-11-16）

对应 [实施路线图](trading-workspace-implementation-roadmap-20261111.md) §5 P00.1：
「盘点路由、页面、任务、服务、数据表、动态注册和旧规则读取」，产物目标为
「每个旧页面/管线都有保留/迁移/删除/历史只读去向」，检测标准 G-M01（清单对象 100%
有归属，无未解释消费者）。本文是设计阶段产物，**未改动任何应用代码**。

## ① 盘点方法与范围

- **依据**：roadmap §1（退役范围与知识百科保护）、§2（已有基础与真实缺口，其
  「重构方式」列是去向判断的首要依据）、§3（新目录与发布边界）、§15（P10 退役原则：
  交易事实、原始归档和仍用于旧规则重算的模块不按"无前端引用"删除）、AGENTS.md、README。
- **方法**（纯静态）：路由注册逐条读取（`app/api/router.py`、`app/api/v1/endpoints/*`、
  `app/web/router.py`）；前端 import 图扫描（`app/static/**` 全量字符串引用 + 精确 import
  核对，含动态 `import()` 与 `?v=` 版本标签）；worker/profile 读取 `app/main.py` 与
  `app/workers/*`；服务按子包/前缀族归类并抽样 docstring；数据表以
  `app/db/models/*` 模型族 + `app/db/migrations/*.json` 冻结基线交叉核对；动态注册以
  `app/monitoring/loader.py` 与各配置文件消费者 grep 核对；旧规则以
  `app/services/research_reading_rules.py` 版本分派（v11–v27）核对。消费者核对覆盖
  `tests/`（静态守卫与浏览器 harness）、`cache_registry` 缓存键、`precompute`
  PAGE_PRIORITY_MATRIX、`verify_pages.py` PAGE_ROUTES。
- **未做**：不启动后端、不复制生产库、不执行 git、不读取运行数据。本次不建运行基线
  （属 P00.2）。
- **口径说明**：
  - `v1/endpoints/` 实为 **47 个模块**（任务描述 49 个，以实际清点为准，另含
    `__init__.py` 不计）。
  - `pages/strategy/` 实为 **24 个文件**（18 个 `render*.js` + 6 个支撑模块；任务描述
    "23 个渲染器"为约数）。
  - 支撑层（`app/repositories/`、`app/schemas/`、`app/domain/`、`app/quant/`、
    `app/models/`、`app/middleware/`、`app/cache/`）随宿主服务/路由归类，不单列行。
- **去向四选一**（+「待定（需产品确认）」）：
  - **保留**：新工作区继续用（图表适配、发布/LKG/任务机制、因果摆动等）。
  - **迁移**：能力搬入 `services/trading_workspace/`（或 P06 环境与事件）后旧形态退役。
  - **删除**：P10 无消费者后删（旧页面/样式/专属后台任务；有测试消费者的按 P10.2
    与测试同步退役）。
  - **历史只读**：仅供旧规则重算与留档回放（旧解释器、旧快照、原始归档、交易事实）。
- **保护清单（P00.3 一并冻结）**：知识百科（`knowledge-base` 页、`/knowledge-page`、
  `pages/knowledge.js`、`core/knowledge.js`、`core/knowledgeExtended.js`、
  knowledge catalog）独立页面、入口、URL、内容、搜索、关联阅读、交互保持不变
  （roadmap §1.5），任何工作包不得改写。

## ② 七张清单

### 清单 1：路由（37 行）

| 对象 | 代码位置 | 消费者 | 去向 | 依据 |
|---|---|---|---|---|
| GET /（根重定向→/monitoring-page） | `app/main.py` | 书签、README 启动地址 | 迁移 | P05/P06 新默认入口（/crypto 或 /context）定型后改指向 |
| /health、/health/live（api_router 根级，**非** /api/v1 前缀） | `endpoints/health.py` | CI/运维探活 | 保留 | 基础设施；与 AGENTS/CI 文案写的 `/api/v1/health/live` 存在口径差（④） |
| /api/v1/auth | `endpoints/auth.py` | CurrentUser/角色依赖 | 保留 | 单用户本地仍需身份/租户 |
| /api/v1/bootstrap | `endpoints/bootstrap.py` | 本地种子/引导 | 保留 | §九冷缓存与种子 |
| /api/v1/market-prices + /api/v1/marketdata（别名） | `endpoints/market_prices.py`（router + marketdata_router） | 图表、研究、策略读取 | 保留 | 市场价格模块（AGENTS §一） |
| /api/v1/analysis | `endpoints/analysis.py` | pages/analysis.js | 迁移 | P02 计算入 features.py；接口改投影 |
| /api/v1/indicators（indicators.py，tag=indicators） | `endpoints/indicators.py` | pages/analysis.js | 迁移 | 同上；与 catalog 路由前缀重复（④） |
| /api/v1/indicators（monitoring.indicators_catalog_router，tag=indicators-monitoring） | `endpoints/monitoring.py` | 指标目录 UI、indicator_monitoring | 保留 | 指标目录保留（清单 6） |
| /api/v1/alerts（monitoring.alerts_router） | `endpoints/monitoring.py` | 已并入 ai-strategy 的风险/告警区 | 迁移 | P06 风险/事件摘要 |
| /api/v1/macro（monitoring.macro_router） | `endpoints/monitoring.py` | 监控总览宏观区 | 迁移 | P06 |
| /api/v1/onchain（monitoring.onchain_router） | `endpoints/monitoring.py` | 监控链上区 | 迁移 | P07 |
| /api/v1/monitoring（monitoring.router） | `endpoints/monitoring.py` | monitoringHome.js | 迁移 | P06 三组环境摘要 |
| /api/v1/market-context | `endpoints/market_context.py` | 监控总览、strategy adapter | 迁移 | P05 工作区引用相关摘要；内含 btc_derivatives 数据合同读取（保留） |
| /api/v1/market-events + /api/v1/marketevents（别名） | `endpoints/market_events.py` | market_events.js | 迁移 | P06 事件时间线 |
| /api/v1/precompute | `endpoints/precompute.py` | core/precompute.js、precompute_worker | 保留 | §九任务机制；优先级合同 1–9（§十一.10） |
| /api/v1/refresh-jobs | `endpoints/refresh_jobs.py` | research/refresh_jobs.js、core/precompute.js | 保留 | §九.2 targeted refresh + dedupe |
| /api/v1/research 读取/解释子路由（readings、reference、divergence、divergence_evolution、compression、compression_episodes、participation、structure、classic_models、macro、liquidity、onchain、eth_staking、eth_withdrawals） | `endpoints/research_*.py`（经 research.py 的 make_* 工厂挂载） | pages/research.js 子树 | 迁移 | P02/P05/P07 证据能力迁移；读取合同保留只读兼容（P01.1「旧合同仍可读」） |
| /api/v1/research/plans + research/strategies 子路由 | `research_plans.py`、`research_strategies.py` | research/plans.js、strategy_contracts/ | 保留 | 研究计划/条件策略登记，不接账户（§1.7） |
| /api/v1/research/experiments、experiment_catalog、experiment_opportunities、experiment_results | `research_experiment_*.py` | research/experiments/ | 保留 | P09 复用登记/评估/报告 |
| /api/v1/research/diagnostics、diagnostic_executions、diagnostic_inputs | `research_diagnostic_*.py` | research/diagnostics/ | 历史只读 | 历史价格诊断只读原始归档（§15） |
| /api/v1/execution + 子路由 statements、cash、basis、report_inputs、equity | `endpoints/execution*.py`（execution.py 聚合 5 个子路由） | 账单导入/报表后端（M6） | 保留 | README：M6 后端基础保留，不扩建复盘 UI |
| /api/v1/structure/tab | `endpoints/structure.py` | pages/structure/* | 迁移 | P02.2 结构状态/关键位 |
| /api/v1/strategy（unified、scan、shadow-validation、signals、decision/snapshot、review、refresh、prewarm） | `endpoints/strategy.py` | ai-strategy 页、monitoring 全局方向 | 迁移 | P03 两类机会替代旧扫描；影子对照（P03.4）保留读取 |
| /api/v1/volatility-research | `endpoints/volatility_research.py` | 技术指标页波动率研究观测 | 迁移 | P07.3 波动上下文 |
| /api/v1/btc-derivatives | `endpoints/btc_derivatives.py` | btc_derivatives.js + market_context | 迁移 | §2 抽离数据合同和图表，不复制整页 |
| /api/v1/ashare-etf + /api/v1/etf（别名） | `endpoints/ashare_etf.py`（router + etf_router） | ashare_etf.js、monitoring_dashboard 源状态 | 删除 | §1 ETF 页退役；监控源状态卡随 P06 改造（消费者已解释） |
| /api/v1/gold | `endpoints/gold.py` | gold_v5.js | 删除 | §1 黄金配置页退役；底层 gold_* 服务去向见清单 4（待定） |
| web /monitoring-page + /dashboard（别名） | `web/router.py` | 默认入口、导航 | 迁移 | P06 → /context |
| web /research-page | `web/router.py` | 导航 | 迁移 | P05 → /crypto |
| web /market-events-page、/macro-calendar-page | `web/router.py` | 导航 | 迁移 | P06 → /context |
| web /indicators-page、/structure-page、/btc-derivatives-page | `web/router.py` | 导航 | 删除 | §1 独立页逐批退役；旧 URL 映射属 P10.1 |
| web /strategy-page | `web/router.py` | 导航、/alerts-page 重定向目标 | 迁移 | P03/P05 → /crypto 工作区 |
| web /ashare-etf-page、/etf-page（别名） | `web/router.py` | 配置组折叠导航 | 删除 | §1 |
| web /gold-allocation-page | `web/router.py` | 配置组 | 删除 | §1 |
| web /knowledge-page | `web/router.py` | 知识百科 | 保留 | 保护清单（§1.5），URL 不变 |
| web /alerts-page（307 → /strategy-page） | `web/router.py` | 旧书签（UI3-NAV-001） | 迁移 | P10.1 旧 URL 映射到新视图；/strategy-page 退役后重定向目标须同步（④） |
| api_router / v1_router 挂载 | `app/api/router.py`（26 个 include；research 23 个子路由、execution 5 个子路由） | OpenAPI 全量 | 保留 | 路由注册机制保留；旧兼容读取只投影（§3） |

### 清单 2：页面（22 行）

| 对象 | 代码位置 | 消费者 | 去向 | 依据 |
|---|---|---|---|---|
| monitoring-overview 页（监控总览） | `static/pages/monitoringHome.js` | 导航、PAGE_META、verify_pages | 迁移 | P06 并入 /context 环境与事件 |
| research-workbench 页入口 | `static/pages/research.js` | 导航、深链 asset/product/timeframe | 迁移 | P05 → /crypto 工作区 |
| research 展示/读取子模块（view、context、loading、chart、chart_classic、chart_presentation、chart_scale、plans、readings、reading_presentation、refresh_jobs、source_audit、fibonacci、observations、macro_reads、model_reads、divergence_reads、evolution_reads、compression_reads、participation_reads、fomc_reads 等） | `static/pages/research/` | research.js | 迁移 | 证据展示/图表适配迁入工作区（P05.2，图表适配层保留） |
| research 规则/留档链（model、observations、reasoning、situations、situation_inputs、condition_transitions、situation_transitions、momentum、classic、indicator_context、primary_context、horizons、dynamic_horizons、model_context、macro_release_context、divergence_context、evolution_context、compression_context、participation_context、fomc_history、capture_v3/v4/v5、reading_v18–v27 共 33 规则模块 + 10 版本读者） | `static/pages/research/`（RULE_ROOT） | readings.js（现行解释）、reading_replay.js（回放）、服务端 research_reading_rules.py（归档哈希） | 保留 | §2/§7 新规则版本适配、不改历史规则文件；新规则另立后本链整体转历史只读；§15 旧历史解释器不得失效（详清单 7） |
| research 诊断 UI | `pages/research/diagnostics/`（5 文件） | research.js 入口 | 历史只读 | 历史价格诊断读原始归档 |
| research 实验 UI | `pages/research/experiments/`（7 文件） | research.js | 保留 | P09 复用登记/评估/报告 |
| research 条件策略合同 UI | `pages/research/strategy_contracts/`（6 文件） | research.js | 保留 | 条件策略登记/回放不接账户 |
| market-analysis 页（技术指标） | `pages/analysis.js` + analysisDmi、analysisInspection、analysisVegas、analysisVolatility、analysisWorkbench | 导航、Chart.js 预载 | 删除 | §1 独立页退役；有用计算迁 P02 |
| analysisMaturity.js | `pages/analysisMaturity.js` | analysis.js、gold_v5.js | 删除 | 两个消费者均为退役页（交叉核对后无遗留） |
| market-structure 页（形态结构） | `pages/structure/index.js` → 动态 import `structure.js` → `structureLabels.js` | 导航 | 删除 | §1；结构计算迁 P02.2 |
| btc-derivatives 页 | `pages/btc_derivatives.js` + btcChartScope.js + btcHistory.js | 导航、ui/charts | 删除 | §1；数据合同/图表迁 P07.3 |
| ai-strategy 页（机会扫描）活跃链（index、adapter、executionLevels、formatHelpers、formatPlanPrice、opportunityUrl、renderDetailPanel、renderEventWatch、renderTimeframeFocus、renderPeriodOpportunity、renderScanMatrix、renderScanRanked 共 12 文件） | `pages/strategy.js` + `pages/strategy/` | 导航、opportunity= 深链 | 迁移 | P03 扫描与详情共用同一发布；P05 并入工作区 |
| strategy 遗留渲染器 12 个（renderOverview、renderRiskPanel、renderExecutionPlan、renderMarketOperation、renderDecisionAudit、renderHorizonStack、renderTradeDecision、renderTradePlans、renderEvidenceStack、renderEvidenceTrace、renderHorizonGovernance、renderNarrative） | `pages/strategy/` | 无生产导入；8 个静态契约测试直接读文件断言 | 删除 | P10.2；测试消费者已解释（test_strategy_frontend_static 等"不得接入扫描中枢"守卫），删除时同步迁移测试断言 |
| ashare-etf 页 | `pages/ashare_etf.js`（pageId 别名 cn-etf） | 导航、ui/governanceLedger | 删除 | §1 |
| gold-allocation 页 | `pages/gold_v5.js` | 导航 | 删除 | §1；XAUT 含代理资产≠黄金行情（④） |
| knowledge-base 页（知识百科） | `pages/knowledge.js` + `core/knowledge.js` + `core/knowledgeExtended.js` + ui/pageGuideFab | 导航、搜索、关联阅读 | 保留 | **保护清单**：入口/URL/内容/搜索/关联阅读/交互不变（§1.5） |
| alert-center 残留源码 | `pages/alerts.js` | 无生产注册；test_alert_center_removed 等 4 个静态测试 | 删除 | UI3-NAV-001 已退役；文件头注明删除需走 docs/architecture/cleanup-audit.md 流程，P10.2 执行并同步测试 |
| 退役组合监控渲染器 | `pages/monitoring.js` | retained_monitoring_component 测试 harness + 9 个测试文件 | 删除 | 生产不加载（现行入口为 monitoringHome.js）；harness 文档自述"retired composite…tests exercise the preserved component"，删除时同步处理测试 |
| 孤儿开发文件 | `pages/me_test1.js`、`pages/me_test2.js`、`pages/research/changes.js` | 全仓 import/字符串扫描均无引用 | 删除 | P10.2 无消费者（research/changes.js 亦不在 33 规则模块清单内） |
| SPA 共享层 | `static/main.js`、`templates/page.html`、`core/`（13 文件）、`ui/`（16 文件）、`styles.css` | 全部页面 | 保留 | §2 改路由和页面组织，保留生命周期及知识百科兼容 |
| 页面深链 query 参数 | strategy/opportunityUrl.js（`opportunity=`）、research.js（asset/product/timeframe）、analysisWorkbench/structure/btc_derivatives/monitoring（inspect/keep） | 书签、刷新恢复 | 迁移 | §3 URL 保存 horizon、instrument、product；映射属 P10.1 |
| 旧 URL/别名集合 | /dashboard、/etf-page、cn-etf（main.js）、/alerts-page | 旧书签 | 迁移 | P10.1 可映射旧链接到新标的/级别；无假等价重定向 |

### 清单 3：后台任务（17 行）

| 对象 | 代码位置 | 消费者 | 去向 | 依据 |
|---|---|---|---|---|
| research_public worker（公共采集，REST 同源去重） | `workers/research_public.py` | 研究公共事实 | 保留 | 低频事实采集（P01.3 来源登记） |
| research_coinglass worker（四资产采集） | `workers/research_coinglass.py` | 资金/费率/OI 事实 | 保留 | P07.1；无 Key 降级保留 |
| event_bus worker | `events/bus.py` | handle_domain_event 分发 | 保留 | 事件总线机制保留 |
| handle_domain_event 派生逻辑（指标刷新、strategy 对账、precompute hint 派发） | `events/handlers.py` | event_bus | 迁移 | 指标/策略派生随 P02/P03 迁入新 pipeline |
| market_stream（realtime_market） | `workers/realtime_market.py` | 行情流 | 保留 | 市场价格模块维持（desktop_full） |
| indicator_monitor（指标周期刷新/告警） | `workers/indicator_monitor.py` | indicator 刷新、alerts | 迁移 | P02 按需刷新；技术页专属周期刷新停止（P10.2 关闭旧预热） |
| market_events_feed | `workers/market_events_feed.py` | 事件拉取 | 迁移 | P06 统一事件身份后并入事件管线 |
| market_event_translation | `workers/market_event_translation.py` | 事件翻译 | 保留 | 翻译为事件事实服务，P06 合并后仍需 |
| precompute_worker（hint 消费、legacy 自动刷新分档） | `workers/precompute_worker.py` | precompute 队列 | 保留 | §九任务机制 |
| WORKER_PROFILE 分档（none/desktop_light/desktop_full） | `core/config.py` + `main.py` `_should_start_worker`/`_load_worker` | 全部 worker 启停 | 保留 | 分档机制保留；desktop_light=precompute+事件+研究采集，desktop_full 另加 event_bus/market_stream/indicator_monitor |
| RefreshJobService（targeted refresh、dedupe、回执持久化） | `services/refresh_jobs.py` + `endpoints/refresh_jobs.py` | 前端轮询、AbortController | 保留 | §九.2 冷读可跟踪 |
| precompute hint 队列（PrecomputeHintRequest 优先级 1–9、PRIORITY_WEIGHTS） | `services/precompute.py` + `endpoints/precompute.py` | scheduleIdlePrecompute、各页刷新 | 保留 | §九任务机制、§十一.10 优先级合同 |
| PAGE_PRIORITY_MATRIX 页面任务矩阵 | `services/precompute.py` | precompute_worker | 迁移 | analysis/structure/alerts/monitoring/strategy/btc-derivatives/gold 等条目随页面退役重编为 trading_workspace 条目 |
| 启动预热（research warmup 8 序列、strategy critical warmup、warm_local_market_data） | `main.py` lifespan | 冷缓存首屏 | 保留 | P10.2 只关闭退役页预热；研究预热保留 |
| etf_history_refresh（ETF 历史补采） | `services/etf_history_refresh.py` | ashare_etf 页历史 | 删除 | ETF 退役专属任务 |
| research_structure_workbench tracked job（按市场一条追踪任务） | `services/research_structure_workbench.py` | 结构发布 | 迁移 | 发布机制保留，任务归新 pipeline（P02.2） |
| market_candle_refresh（writer 外备料、不变输入才发布） | `services/market_candle_refresh.py` | 行情写入管线 | 保留 | 数据接入基础（§一） |

### 清单 4：服务（31 行，按子包/族归类）

| 对象 | 代码位置 | 消费者 | 去向 | 依据 |
|---|---|---|---|---|
| 发布/LKG/任务核心（research_workbench、research_publication、research_snapshot_reader、research_input_scope、research_history、closed_candles） | `services/research_*.py` | 全部研究读取、前端 | 保留 | §2 复用发布/LKG/任务机制 |
| 价格/趋势/周背景（research_price、research_technical、research_horizons、research_vegas、research_weekly_contacts、research_dynamic_horizons、research_momentum、research_indicator_context、indicators、indicator_matrix） | `services/` | research 页、analysis 页 | 迁移 | §2「替换新 profile 默认组合，补独立周线机会」（P02.1/02.4）；计算经 features.py 适配，不复制 |
| 因果摆动内核（research_swing、swing_archive、swing_continuation、swing_lifecycle、swing_publication） | `services/research_swing*.py` | 结构发布、Fib、AVWAP 锚点 | 保留 | §2 复用锚点/确认时钟，作为结构与 AVWAP 基础（P02.2/02.3） |
| 结构识别/形态（structure/ 子包 pivots、fusion、classic、profile、snapshot 等 9 文件；research_structure_workbench/observations/archive；chip_structure；microstructure；range_regime） | `services/structure/` 等 | 形态结构页、strategy_unified、monitoring | 迁移 | P02.2 结构状态与关键位；独立页退役 |
| 条件策略与路径回放（research_strategy_path/geometry/levels/proposal/simulation/sources/instrument/lookup、research_strategies、signal_service、research_plans、research_plan_reading/references/replay、schemas/research_strategy_contract） | `services/`+`schemas/` | research 计划/合同 UI、诊断 | 保留 | §2 新规则版本适配，保留历史参数和回放结果 |
| 旧建议配置档位（research_opportunity、schemas/research_opportunity，20% cap/5-10-20 档位） | `services/`+`schemas/` | strategy_unified risk_gate、计划建议 | 迁移 | §2 新增全局分池风险版本入 risk.py，不覆盖旧 20% cap 语义（旧口径历史保留） |
| 参与度与同窗观察（research_participation/parser/reader/publisher/comparison/comparison_reader/capture、research_flow） | `services/research_participation*.py` | research 参与度区 | 迁移 | §2 合并来源和时间窗口，迁入新证据区（P07.1） |
| 背离/压缩/经典模型解释（research_divergence*（6）、research_compression*（6）、research_classic*（3）、research_envelope*（3）、research_reference/evolution） | `services/research_*.py` | research 解释区 | 迁移 | P02.4 背离、证据展示迁移；旧版本结果保持只读回放 |
| 宏观预期配对与 FOMC（research_macro*（12）、research_fomc*（5）、research_calendar、macro_calendar、macro_calendar_display、macro_overview） | `services/` | 宏观日历、监控、research | 迁移 | P06 与事件共用事实、合并日历/发布；预期可知时钟保留（§2） |
| macro/ 子包基础设施（source_registry、provider_registry、providers/、scoring_engine、fallback_resolver、healthcheck、data_status、transforms、cache_store、secret_loader、indicator_key_aliases、indicator_pool、market_quotes、cpi、cpi_collector、adapter_contract） | `services/macro/` | macro_overview、gold_macro_adapter、cpi | 保留 | 来源登记/降级/评分机制保留（P01.3、P06） |
| 事件源（market_events_feed、market_event_sources） | `services/` | 市场事件页、事件 worker | 迁移 | P06 统一事件身份、来源、统计期与修订 |
| 翻译（translation/ 子包 service、normalizer、cache、payload、providers） | `services/translation/` | 翻译 worker、事件翻译 map | 保留 | 翻译为事件事实服务，P06 合并后保留 |
| 监控/推理族（monitoring_dashboard、terminal_summary_engine、alerts_bundle、confidence_engine、final_decision、risk.py(RiskEngine)、technical_risk、technical_signal_classifier、indicator_judgement、monitoring_decision_review、monitoring_source_catalog、cross_page_consistency、analysis_bundle、analysis_reference_contract、market_context、market_data_bundle） | `services/` | 监控总览、strategy adapter、alerts | 迁移 | P06 三组环境摘要+时间线；工作区只引用摘要（§1.3），推理结果不新增判断 |
| BTC 衍生品（btc_derivatives/ 子包 20+ 文件：cached_* 投影、option_aggregates、live_service、context_inputs、archive 等） | `services/btc_derivatives/` | btc-derivatives 页、market_context、strategy_unified derivatives_regime、precompute | 迁移 | §2 抽离既有数据合同和图表，不复制整页（P07.3） |
| 统一策略/机会扫描（strategy_unified/ 子包 27 文件：opportunity_scanner、unified_service、trade_decision、trade_plan、risk_gate、leverage_sizing、direction_resolution、publication、rebuild_job、scan_refresh、shadow_validation 等） | `services/strategy_unified/` | /strategy API、ai-strategy 页、monitoring 全局方向 | 迁移 | 两类机会规则与全资金预算迁入 setups.py/risk.py（P03/P04）；旧扫描退役；shadow_validation 供 P03.4 对照 |
| 信号生命周期（strategy_signal/ 子包 18 文件：config_loader、snapshot_builder、strategy_generator、iteration_engine、review_*、outcome_engine、confidence_dimensions 等） | `services/strategy_signal/` | /strategy signals/review、market_strategy_signal_config_v17 | 迁移 | 生成由两类机会规则替代；review/outcome 供 P09 复用 |
| 策略运行时/缓存基础设施（strategy_runtime/ 子包 precompute_planner、hot_path、singleflight、cache_policy、service_registry；cache_registry、page_cache、page_snapshot_cache、computed_dataset_cache、storage_maintenance、data_freshness、data_quality、research_archive_inventory、contract_snapshot） | `services/` | 全站 | 保留 | 性能与 LKG 基础（P10.3 复用） |
| 链上/供给（onchain/ 子包 feature_engine、metric_reader、policy_adapter、providers/debank/defillama/dune/etherscan；research_onchain、research_eth_staking、research_eth_withdrawals/_archive/_projection、research_supply_schedule） | `services/` | 研究证据区、监控 onchain | 迁移 | P07.2 证据整合；供给阶段分存规则（§十）保留 |
| 波动率研究（volatility_research/ 子包 dvol、estimators、registry、service、validation、volmex） | `services/volatility_research/` | 技术指标页 /volatility-research | 迁移 | P07.3 期权/IV/波动上下文 |
| 实验引擎（research_experiments、experiment_catalog/opportunities/results/replays/reports、research_strategy_experiment_metrics/replays、research_opportunity_experiment_metrics/replays） | `services/` | 实验 UI、P09 | 保留 | §2 复用登记、purge/embargo、回放；新旧规则结果分开 |
| 历史诊断引擎（research_diagnostic_* 13 文件、research_historical_inputs、research_strategy_sources） | `services/` | 诊断 UI | 历史只读 | 只读原始归档与冻结来源重建（§15） |
| 留档与原始归档（research_capture_pool/v3/v4/v5、research_reading_inputs/rules/readings、research_public_archive、local_price_archive、research_model_capture、各 *_capture） | `services/` | 判断留档、离线重算 | 历史只读 | 留档回放兼容路径与原始归档（§15）；capture/readings 写入口保留 |
| M6 执行账本（execution_* 22 文件：journal、statement、basis、cash、equity、report_inputs、settlement、claims、capture_* 等） | `services/execution_*.py` | /api/v1/execution、账单导入 | 保留 | README：M6 后端基础保留、不扩建 UI；账本事实 append-only（§15） |
| 市场数据（market.py、market_data_bundle、market_reference_price、market_candle_refresh、coinglass_research、research_public（worker 对应服务）） | `services/` | 图表、研究、策略 | 保留 | 市场价格模块（§一） |
| ashare_etf 族（ashare_etf_costs/equity/history/live_valuation/quotes/rebalance/simulation、cn_etf_calendar、etf_history_refresh） | `services/ashare_etf_*.py` | ETF 页、monitoring_dashboard 源状态 | 删除 | §1 ETF 退役；如 P08 需要通用成本/净值模拟再评估复用（④） |
| 黄金族（gold_workbench、gold_allocation_engine、gold_dca_dip、gold_direction、gold_derivatives、gold_macro_adapter、goldhub_data、xaut_market_state） | `services/gold_*.py` 等 | gold 页、monitoring_dashboard、macro/market_quotes | 待定（需产品确认） | §1 页退役但"有用计算迁出"未定；P08.1 首批商品未定，XAUT 含代理资产不得改名充当黄金行情（§2/§17） |
| network/ 子包（http_client_factory、proxy_detector） | `services/network/` | 全部外部读取 | 保留 | direct/proxy 双路径基础设施 |
| auth、bootstrap（seed_local_defaults） | `services/auth.py`、`bootstrap.py` | 登录、本地种子 | 保留 | 基础设施 |
| 知识百科服务端（knowledge catalog、monitoring_source_catalog 中知识相关；core/knowledgeExtended 前端） | `core/knowledge*.js`、catalog 配置 | 知识百科页 | 保留 | 保护清单 |
| domain/models 支撑（app/domain/execution、app/models/confidence） | `app/domain`、`app/models` | M6 执行、推理宿主 | 保留 | 支撑库随宿主（执行=保留、推理=迁移）保留可用 |
| quant 支撑（app/quant/directional、indicators、macro） | `app/quant` | 指标/策略计算宿主 | 迁移 | 随指标/策略能力迁 P02/P03 |

### 清单 5：数据表（17 行，按模型族）

| 对象 | 代码位置 | 消费者 | 去向 | 依据 |
|---|---|---|---|---|
| 行情与指标（mark_prices、market_candles、indicator_values、indicator_definitions、indicator_monitoring_policies、indicator_observations、indicator_refresh_policies、indicator_runs、indicator_alert_rules、indicator_alert_events） | `db/models/market.py` | 指标 worker、analysis、indicators API | 保留 | 行情/指标事实基础（§一）；刷新策略随 P02 按需化 |
| 波动率研究（volatility_research_snapshots、volatility_feature_observations） | `db/models/market.py`（VOLATILITY_RESEARCH_TABLES） | volatility_research/ | 历史只读 | 版本化观测快照=旧快照留档；展示并入 P07 证据 |
| 黄金治理（gold_policy_versions、gold_execution_events） | `db/models/market.py` | gold_workbench、gold API | 历史只读 | 治理事实 append-only 留档；黄金族归属待 P08 产品确认（不删） |
| 策略/信号（strategies、strategy_decision、strategy_decision_outcome、strategy_iteration_proposal、strategy_template、strategy_recommendation、strategy_signal、strategy_signal_outcome、strategy_signal_review_observation、signal_outcome） | `db/models/core_entities.py`、`market.py` | strategy_signal/、strategy_unified、signal_service | 历史只读 | 旧信号/决策事实留档供影子对照（P03.4）与回放；切换后只读 |
| 供给事件（supply_event_calendar_nodes） | `db/models/market.py` | research_supply_schedule | 保留 | §十分阶段存储规则，供给事实独立 |
| 事件/翻译/日历（market_events、market_event_instruments、market_event_translation_map、translation_cache、translation_text_cache、translation_jobs、macro_event_calendar、macro_source_health） | `db/models/market.py` | 事件 worker、翻译、宏观 | 保留 | P06 事件事实共用；不吞真实修订 |
| 页面/数据集缓存（page_snapshot_cache、computed_dataset_cache） | `db/models/market.py` | page_snapshot_cache/computed_dataset_cache 服务、precompute | 保留 | LKG/缓存机制（§九.1） |
| 事件溯源（event_store、event_outbox、idempotency_keys） | `db/models/eventing.py` | research 事实、ReadingRepository（research.reading_capture.v1）、幂等门禁 | 保留 | append-only 事实载体；Fill 幂等与留档回放的根基（§15） |
| 身份（users、user_roles、tenants） | `db/models/auth.py`、`core_entities.py` | auth、租户隔离 | 保留 | 基础设施 |
| 账户（accounts） | `db/models/account.py` | execution_accounts | 保留 | M6 基础维持 |
| 标的（instruments） | `db/models/instrument.py` | 全部行情/研究 | 保留 | P01.1 Instrument/Series/Profile 合同在此扩展 |
| 执行事实（execution_fill_facts、execution_fill_evidence、execution_import_receipts、execution_specification_facts） | `db/models/execution.py` | 执行账本 | 历史只读 | 交易事实 append-only（§15 禁按无前端引用删除） |
| 执行账单/报表（execution_statement_*、execution_basis_*、execution_cash_*、execution_report_input_*、execution_equity_report_* 共 19 表） | `db/models/execution_statement/basis/cash/report_inputs/equity_reports.py` | M6 报表后端 | 历史只读 | 账单/报表事实留档；只读审计与重算 |
| 冻结迁移基线（sqlite_20261019_v1.json，42 表 + journal app_schema_migrations） | `app/db/migrations/` + `core/sqlite_migrations.py` | 启动升级 | 保留 | 冻结基线+checked 升级；不重写事实 |
| 增量迁移 JSON（execution_journal/basis/cash/statements/report_inputs/equity_reports/account_registration_guard 共 7 份，含各自 schema_migrations journal） | `app/db/migrations/*.json` + `core/execution_*_schema.py`、`account_registration_schema.py` | 各账本族建表 | 保留 | 迁移思维；新增表/字段+只读兼容（P01.4） |
| Legacy Alembic（alembic/versions 0001–0012） | `source/alembic/` | 无（历史） | 历史只读 | "Legacy Alembic history remains untouched"（sqlite_migrations.py 自述） |
| 兼容补列/索引（page_snapshot 补列、volatility 表兼容、research 查询索引 v1） | `core/schema_compat.py`、`core/research_schema.py` | 启动 ensure_schema_compatibility | 保留 | 启动兼容层；PostgreSQL 迁移不在此声明 |

### 清单 6：动态注册（14 行）

| 对象 | 代码位置 | 消费者 | 去向 | 依据 |
|---|---|---|---|---|
| 注册机制（loader.py lru_cache 加载、defaults.py CONFIG_DIR） | `app/monitoring/loader.py` | indicator_monitoring 等 | 保留 | 动态注册机制复用（P10.2 需动态引用核验） |
| indicator_catalog.yaml（指标目录） | `monitoring/configs/` | loader.load_indicator_catalog → indicator_monitoring | 保留 | 指标目录保留 |
| refresh_policies.yaml（刷新策略） | `monitoring/configs/` | loader.load_refresh_policies → indicator_monitoring | 保留 | 按需刷新（P02）沿用 |
| alert_rules.yaml（指标告警规则） | `monitoring/configs/` | loader.load_alert_rules → indicator_monitoring | 保留 | 告警能力保留（并入 P06 风险摘要） |
| btc_volatility_research_registry.v1.json | `monitoring/configs/` | volatility_research/registry.py | 迁移 | 随波动率研究迁 P07.3 |
| indicator_judgement_registry.v1.json | `monitoring/configs/` | indicator_judgement.py | 迁移 | 指标判断注册随 P02 收敛 |
| macro_calendar.official.v1.json（官方日程快照） | `monitoring/configs/` | macro_calendar.py | 保留 | P06 日历事实；seed 不伪造发布 |
| macro_data_sources.v2.json（来源登记） | `monitoring/configs/` | macro/source_registry.py | 保留 | P01.3 来源能力/延迟/配额登记 |
| macro_indicator_api_map.v1.json | `monitoring/configs/` | macro_overview.py | 保留 | 宏观指标映射 |
| macro_scoring_registry.v1.json | `monitoring/configs/` | macro/scoring_engine.py、gold_macro_adapter.py | 保留 | 宏观评分保留；gold 消费者随黄金族待定 |
| market_event_normalization_rules.yaml（事件归并规则） | `monitoring/configs/` | market_event_sources.py | 保留 | P06.1 重复事件归并（误合并 0） |
| market_event_source_catalog.yaml（事件来源目录） | `monitoring/configs/` | market_event_sources.py | 保留 | P06.1 |
| market_strategy_signal_config_v17.json（旧统一信号规则） | `monitoring/configs/` | strategy_signal/config_loader.py、snapshot_builder.py | 历史只读 | 旧规则配置留档，供旧规则重算/影子对照；新两类机会规则另立版本不覆盖 |
| portable_macro_never_empty_policy.v2.json | `monitoring/configs/` | macro/fallback_resolver.py | 保留 | 便携包"宏观不空"降级策略 |

### 清单 7：旧规则读取（11 行）

| 对象 | 代码位置 | 消费者 | 去向 | 依据 |
|---|---|---|---|---|
| research-reading 规则版本分派（v11–v27，rule_files() 累积链，33 规则模块） | `services/research_reading_rules.py`（RULE_ROOT=static/pages/research） | research_readings 归档、回放 | 历史只读 | 旧规则重算权威输入；§15 旧历史解释器不得失效 |
| research-reading-v27（当前默认阅读，33 模块含 capture_v5/fomc_history/reading_v27） | 同上 + pages/research/ | readings.js 现行解释 | 保留 | README 默认阅读 v27；P02/P03 新规则版本另立后转历史只读，旧版原语义不变（§7 回滚要求） |
| reading_v18–reading_v26.js 逐版本读者 | `pages/research/` | reading_replay.js 旧留档回放 | 历史只读 | 旧版本留档按原版本回放（README） |
| capture_v3/v4/v5 信封与 research_capture_pool_v3/v4/v5 | `pages/research/capture_v3-v5.js`、`services/research_capture_pool_v3-v5.py` | v25/v26/v27 留档解码 | 历史只读 | 旧留档解码兼容路径（"unchanged v24 byte decoder"） |
| reading_replay.js + research_readings 服务 + ReadingRepository | `pages/research/reading_replay.js`、`services/research_readings.py`、`repositories/research_readings.py` | 判断留档保存/回看/离线重算 | 保留 | 留档功能现行；receipts 存 event_store（append-only） |
| 旧规则归档哈希（canonical_bytes/content_hash、never execute supplied JS） | `services/research_reading_rules.py` | 归档校验 | 历史只读 | 归档纯规则图、禁止执行外部 JS |
| app/core/schema_compat.py（volatility 表、page_snapshot 补列、research 索引 v1） | `core/schema_compat.py` | 启动 ensure_schema_compatibility | 保留 | 兼容层保留 |
| adapter `?v=` 版本标签（strategy.js?v=opportunity-matrix-v2、adapter.js?v=e9-refresh-job-v1、semanticMotion.js?v=operator-core-1、formatHelpers.js?v=iso-* 等） | `main.js`、`pages/strategy*`、`pages/macro_calendar.js`、`pages/monitoring.js` | 模块 URL 身份（带/不带 ?v= 是两个 URL） | 保留 | 缓存身份；P10 重命名/删除模块时必须同步全部 import 标签（analysis.js 注释：共享模块走无版本路径） |
| 旧服务端扫描链（strategy_unified/opportunity_scanner + strategy_signal/strategy_generator + precompute → /strategy/unified、/strategy/scan） | `services/strategy_unified/`、`services/strategy_signal/` | ai-strategy 页、监控全局方向 | 迁移 | 与浏览器研究解释是**不同链路**（§2 缺口）；两类机会规则迁入 setups.py 后旧链退役，影子对照保留读取 |
| 浏览器研究解释链（pages/research reading 链 + 服务端同源归档） | `pages/research/`、`services/research_readings.py` | 研究工作台判断输出 | 迁移 | 与旧服务端扫描不同链路；解释展示迁工作区证据区，规则链本体按上文各行保留/历史只读 |
| 旧快照兼容读取（research_snapshot_reader、contract_snapshot、strategy_snapshot_cache_key、strategy_bundle_cache_key） | `services/` | 旧兼容接口 | 历史只读 | 旧兼容读取只投影、不重算方向或预算（§3） |

## ③ G-M01 核对说明

**对象总数**：路由 37 + 页面 22 + 任务 17 + 服务 31 + 数据表 17 + 动态注册 14 + 旧规则 11
= **149 行**（服务/数据表按族归类；族内文件数见「代码位置」）。每行均已填写
「对象 / 代码位置 / 消费者 / 去向 / 依据」五列，去向为一行一个取值，100% 属于
{保留, 迁移, 删除, 历史只读, 待定（需产品确认）}（脚本核验：无复合去向、无第五种取值）。

**去向分布**（按行统计）：

| 去向 | 行数 |
|---|---:|
| 保留 | 67 |
| 迁移 | 48 |
| 删除 | 17 |
| 历史只读 | 16 |
| 待定（需产品确认） | 1 |
| 合计 | 149 |

**核验方式（无未解释消费者=0 的证明路径）**：

1. **孤儿扫描**：对 `app/static/pages/**` 125 个 JS 文件做全仓引用扫描
   （import/from/动态 import/字符串，含 tests 与模板）。无引用者仅 6 个：
   `me_test1.js`、`me_test2.js`、`research/changes.js`、
   `strategy/renderEvidenceStack.js`、`renderEvidenceTrace.js`、`renderNarrative.js`
   ——全部入清单 2「孤儿开发文件 / 遗留渲染器」行，去向=删除，消费者=无（已解释）。
2. **删除对象的消费者全部解释**：删除类各行的消费者列均非空且可核对——
   - `pages/alerts.js`：4 个静态测试（test_alert_center_removed 等）+ cleanup-audit 流程约束；
   - `pages/monitoring.js`：retained_monitoring_component harness + 9 个测试（自述"retired
     composite，测试专用保留组件"，生产不加载）；
   - strategy 遗留渲染器 12 个：8 个静态契约测试（"不得接入扫描中枢"守卫）；
   - ETF/gold API：页面 + monitoring_dashboard 源状态卡（P06 合并时改造）；
   - analysisMaturity.js：两个消费者（analysis.js、gold_v5.js）均为退役页，交叉核对后无遗留。
   删除执行（P10.2）时须同步退役/改写这些测试断言，已在各行依据列注明。
3. **交叉消费核对**：`cache_registry` 19 个缓存键、`precompute` PAGE_PRIORITY_MATRIX、
   `verify_pages.py` PAGE_ROUTES（12 条含 alert-center 重定向口径）、
   `monitoring_dashboard` 对 ashare_etf/xaut 的引用、`market_context` 对
   btc_derivatives 的引用均逐项映射到清单行（消费者列），无悬空引用。
4. **动态注册核对**：monitoring/configs 13 份配置的加载方全部定位
   （loader.py×3、volatility registry、indicator_judgement、macro_calendar、
   source_registry、macro_overview、scoring_engine×2、market_event_sources×2、
   strategy_signal×2、fallback_resolver），无孤儿配置。
5. **保护对象核对**：知识百科相关行（路由/页面/服务/缓存键 knowledge_catalog）
   均为「保留」，与 §1.5 保护清单一致。

**遗留协调点（消费者已解释，删除/迁移时需同步）**：测试目录对退役页的静态守卫约
30+ 文件（verify_pages PAGE_ROUTES、test_monitoring_*、test_strategy_* 等）——
P10.1/P10.2 执行时随页面去向同步改写，属计划内工作，不构成未解释消费者。

## ④ 已知缺口与待定项

**已知缺口（盘点时确认归属，非本次缺陷）**：

| 缺口 | 归属 |
|---|---|
| ResearchSeries 限制固定四币、OKX/USDT、1d/4h | P01.1 Instrument/Series/Profile 合同（清单 4 发布核心行=保留，合同扩展） |
| 周背景 ≠ 独立周线交易模型 | P01.2 完整周 K 发布 + P02.1 周线独立配置 |
| 浏览器研究解释 ≠ 旧服务端扫描/策略（不同链路） | 清单 7 分行归属：旧服务端扫描链=迁移（P03 替代+影子对照）；浏览器解释链=迁移；规则链本体=保留/历史只读（清单 7 首两行） |
| XAUT 黄金模块含代理资产 ≠ COMEX/通用黄金行情 | 黄金族=待定（需产品确认，P08.1）；gold 治理表=历史只读；gold 页/路由=删除 |
| 大宗/美股无完整产品、交易日历、历史价格合同 | P08.1/P08.2；P05.5 大宗入口在数据贯通前明确标识未覆盖 |
| 3X/4X/5X 杠杆口径、单计划风险/逆势限额/重试额度、40% 回撤动作、周/日池内市场比例 | roadmap §17 待定项；P04 未定参数不填成已批准值 |

**盘点发现的额外小缺口**：

1. `/api/v1/indicators` 前缀重复（`indicators.py` 与 `monitoring.indicators_catalog_router`
   同前缀）——即 README 已记录的"指标刷新重复路由 OpenAPI 警告"，保留待修复；
   P10.1 处理 API 消费者时一并清理。
2. health 路由实际挂载在根级 `/health`（api_router 无前缀），而 AGENTS/CI 描述为
   `/api/v1/health/live`——文档口径差异，建议 P00.3 冻结时统一。
3. `cn-etf` 为 main.js 中的 pageId 旧别名（与 ashare-etf 同模块，另含 Chart.js 预载分支）
   ——P10.1 随 ETF 页退役一并删除。
4. `/alerts-page` 307 重定向目标 `/strategy-page` 自身将迁移（→/crypto）——P10.1
   "无假等价重定向"要求重定向终点随新视图改写，不得链式跳到退役页。

**待定项数量**：清单内 1 行（黄金服务族）+ 缺口表 2 处产品待定组（杠杆/风险参数、
大宗/美股首批标的，均见 roadmap §17，不在本次盘点对象内）。
