# CHANGELOG

## 2026-10-11 批次：UI 全局审查（11 页满载走查 + 交互测试）（应用版本仍为 `2.3.1`）

全部 11 页 2560×1600 全页截图逐一审查（满载数据态）+ 交互逐项测试（stress 7 页快速交互 + 真实选择器补测：宏观日历展开/月导航、知识章节展开、事件翻译开关往返、BTC 窗口下拉 5 项选择、黄金方向卡 tooltip）。页面级 console/pageerror 均为 0（alert-center 404 为探针 URL 笔误，该页已退役重定向 strategy）。

- **修复 1（市场事件）**：超长 RSS 摘要（NewsBTC 全文式 summary）把双列卡片撑成数屏文字墙。信息流摘要按 4 行钳制（`-webkit-line-clamp`），悬停/聚焦展开全文；实测最长摘要 647px→92px。设计手册 §页面矩阵同步更新。
- **修复 2（黄金配置）**：方向卡衍生品票的一致性缺口——workbench 首渲时后端 LKG 未就绪则显示"待数据"，但页面并行 `/gold/derivatives` 刷新拿到 OI/资金费率后方向卡不更新（contract-ref 卡却已显示数值）。现在增强数据落地后若衍生品驱动仍 missing 且数据可用，自动重取一次 workbench 让后端把该票计入（oi_change_4w 需 4 周历史，冷实例如实保持待数据，守卫防无效重取）。
- **压测两项失败定性（非产品缺陷）**：① events `ACTION_FAILED: Element is not attached` —— 用户点击有事件委托（父容器级）+ disabled 双保护，automation 持旧 ElementHandle 的竞态；② ai-strategy `LOADING_STUCK` 一次未复现（重跑 PASS）。
- **压测竞态修复 + 顺带健壮性缺口**：`_rapid_buttons_click` 改为 locator 重解析（点击时重新解析目标节点，重建中的按钮点新节点而非在失效句柄上失败）+ 自禁用按钮记 skip（与 `_rapid_click` 同一约定）——events 压测由确定性 FAIL 转 PASS。修复过程中实机复现了事件页一个真实缺口：启动窗口（~2s）首轮抓取 7 源瞬态全失败后要等满 1800s 轮询，事件页空置半小时；feed worker 增加空抓快速重试退避（60s 起步翻倍、上限轮询间隔、成功复位，count=0 记 warning）。全量压测 **8 PASS / 0 WARN / 0 FAIL**。
- 门禁：verify_pages 全量 11 页 + SPA 10 页 0 失败；stress structure/btc/monitoring 3 PASS；受影响套件 82 项全过；ruff 0 错。验证实例已回收，`cftc/gold_history.json` 运行时污染已还原。

## 2026-10-11 批次：新闻事件页翻译提效与信息源扩展（应用版本仍为 `2.3.1`）

翻译"效率"问题的实机归因（任务级堆栈 dump + 写锁持有者追踪）最终定位为一整条 **§九.4 写锁违规链 + 一处自死锁**，而非翻译本身慢——翻译 worker 在 writer session 内做 LLM 网络调用只是链条第一环。全部修复后冷实例端到端实测：**130 条事件翻译积压从启动起 ~9 分钟稳定排空（0.4-0.6 条/s），全程无停滞**；旧路径约 0.1 条/s 且因下述死锁周期性全局卡死。

- **自死锁（最深根因）**：`writer_session` 的 asyncio.Lock 不可重入，而 precompute worker 外层持锁执行任务、任务内部（如 BTC `_publish_dashboard`）再开写会话 = 自己等自己；180s 任务超时取消后换下一个任务再死锁，表现为全局写锁被无限期占住。修复：`writer_session` 支持任务本地可重入（嵌套复用外层会话与锁，commit/rollback 归最外层）。
- **四处持锁违规逐个收口**：① 翻译 worker 批量读走读会话、翻译在锁外并发（共享 httpx client）、写合并进一次短写会话（含 backlog 扫描与 inflight 回收泄漏修复）；② feed worker 不再外层持锁跨 8 源网络同步，改按源短写会话；③ indicator monitor 轻量刷新改"读会话判定过期 + 每阶段短写会话 + 阶段级 wait_for 上界"；④ precompute 单任务加 180s wait_for 上界（合法长任务实测 10-60s）。db.py 新增写锁等待日志（>2s）与持有者追踪，作为 §九.4 常驻观测。
- **翻译吞吐**：标题/摘要并行翻译（原串行 2 网络往返）；腾讯 TMT 增加进程级 QPS 门（0.22s 间距 ≈ 4.5 QPS，免费档 5 QPS 之下）杜绝 429 → 5 分钟退避的吞吐崩塌（429 退避同步缩短为 30s）；批次 6→12、并发 2→4。
- **信息源扩展**：新增 4 源——**美联储官方新闻稿**（`federalreserve.gov/feeds/press_all.xml`，official 级 macro 源）、**Blockworks**（Atom）、**NewsBTC**、**U.Today**，全部直连可达实测（curl 200），源目录 4→8。CoinDesk/CryptoSlate 因 Cloudflare 挑战、Odaily/BlockBeats RSS 已失效落选；PANews RSS 全路径失效（返回 SPA 落地页）已显式停用并注明原因，不再静默产出 0 条。
- **Playwright 实机验证**：市场事件页渲染 6 源卡片（含全部 4 新源）、零 pageerror；"开启中文翻译"开关后标题/摘要全量中文（美联储条目译文质量正常）；截图归档。
- 门禁：events/translation 全套 53 项 + workbench/btc 回归 66 项 + 新增效率守卫（QPS 门时序、翻译并行度、worker/feed/indicator 会话纪律静态守卫）全过；verify_pages 全量 11 页 + SPA 10 页 0 失败；ruff 0 错。验证实例已回收，`cftc/gold_history.json` 运行时污染已还原。

## 2026-10-11 批次：黄金配置页交易指引补全（应用版本仍为 `2.3.1`）

用户反馈：页面用了很久从未给出多空与加仓判断。实机归因（验证实例 + Playwright 抓取 `/gold/workbench` + 浏览器截图）确认三个根因，全部修复后真实数据端到端验证：**XAUT 4185.09 / MA50 4338.50 / MA200 4371.92 → 方向卡输出「偏空 · 置信度中 · 净票 -2/3」**（趋势空头排列 + 动量偏弱，衍生品票缺失如实标注），加仓确认清单显示 1/5 通过（RSI14 39.3 ≤ 40 已达标）。

- **多空方向合成（核心缺口）**：页面此前只有定投金额与门禁状态码，**不存在任何方向结论**。新增 `app/services/gold_direction.py`：趋势（价格×MA50×MA200 排列）/ 动量（RSI×EMA20 距离同向）/ 衍生品（OI 4 周变化×资金费率同向）三驱动各投一票，净票距决定方向（≥2 偏多 / ≤-2 偏空 / 其余中性观望）与置信档；%B 超买超卖与流动性冲击只封顶置信度不翻转方向。**市场级结论，不依赖用户 policy**——setup_required 状态同样给出；关键输入未就绪时如实返回 direction=None（前端渲染"数据积累中"并披露缺失清单），遵守 §九.1 冷缓存不是市场结论。`GoldWorkbenchRead` 增加 `market_direction`。
- **加仓判断从死胡同状态码变为可跟踪差距**：加仓 5 项确认（RSI ≤ 40 / %B ≤ 0.2 / EMA20 偏离 ≤ −2% / CCI ≤ −80 / 量能 Z ≥ 1.5）此前只在后端内部计数，前端只显示"等待回撤"。现在后端展开为 `dip_add.confirmation_checks`（当前值 vs 阈值，display 由后端按 UI3 量纲规范统一格式化，如 `-0.48% / ≤ -2%`），前端渲染确认清单（n/5 通过）+ WAIT_DRAWDOWN 时给出"还差 X 个百分点"距离行；阈值与 `_gold_confirmations_passed` 同源并有漂移守卫测试。
- **冷读刷新死路（顺带实锤）**：`PAGE_PRIORITY_MATRIX` 缺 `gold-allocation` 条目——黄金页冷读发出的 precompute hint 被 build_tasks 静默 skip，「刷新 XAUT」在冷缓存下永远抓不到日线。补齐条目（analysis P1），实测 hint accepted → analysis 任务拉取 XAUT 220 根日线 → workbench 出价出指标。
- **前端**：新增方向结论卡（跨两列横幅：verdict + 置信度/净票 + 三驱动行 + 警示注记，置顶网格首卡）；NO_POLICY 的 TODAY 行不再渲染 "— —" 死胡同，指向底部策略表单（保存后解锁今日动作与加仓判断）。响应式 900px 以下方向卡纵排。
- 门禁：gold 全套 + precompute + 设计手册对齐等定向 **118 项全过**（新增方向单测 12 + 浏览器契约 2：LONG 态/无数据态 route 拦截）；`verify_pages` 全量 11 页 + SPA 10 页 0 失败；ruff 0 错。验证实例已回收，`cftc/gold_history.json` 运行时污染已还原。

## 2026-10-11 批次：形态结构页与 BTC 衍生品页加载卡顿归因修复（应用版本仍为 `2.3.1`）

Playwright 实机归因（分段时间 + CDP CPU profile + 请求堆栈捕获 + 响应状态捕获）确认卡顿不在服务端热路径（结构 bundle 6.5ms/88KB、BTC dashboard 4.8ms/82KB），在三处前端/预取层错位；后端「GET 从 collector 缓存构建一次并发布」契约有测试钉住且构建后发布（`read_rebuild`），保持不变。

- **BTC 预取变体错位（主因）**：页面初始 `filters.expiryMode` 锁定 `fixed`，而空闲数据预取走 api.js 默认 `constant_maturity`——预取永远预热错变体，页面首个 GET 命中无已发布快照的变体时服务端 `read_rebuild` 同步构建，实测 TTFB **3.4s**（SPA 切页 4.2s 才出图）。预取对齐同一变体后，首切落到已发布快照（**实测 258ms**）。
- **结构页固定 300ms debounce**：2026-08-11 防连点修复让每次加载（含首载）都先等 300ms。改为仅在有 pending 计时器或请求在途时走 debounce（连点合并语义保留，`requestToken` + AbortController 防覆盖不变），首次加载/空闲切换立即执行——首切 **1096ms → 285ms**，回切 151ms。
- **BTC 切回 stale-while-revalidate**：渲染尾部抽成 `renderCurrentDashboard`（SWR 复用）；切页返回时先用内存快照立即重绘（无空白、无整页图表重建等待），后台拉新，`generated_at` 未变则跳过第二次 teardown/重建（**切回 224ms**）；筛选项变更路径禁用 SWR（`swr: false`），避免表单被旧筛选值短暂弹回。卸载竞态由 `pageRoot.isConnected` 守卫。
- 门禁：定向静态守卫 91 项 + btc/结构浏览器与 API 契约 22 项全过；`verify_pages` 全量 11 页 + SPA 10 页 0 失败；stress_test `market-structure`/`btc-derivatives`/`monitoring-overview` 全 PASS；ruff 0 错。`test_stagger_skeleton_handoff` 顺序守卫随渲染尾部迁移更新（语义不变：图表渲染先于 reveal）。归因探针与计时脚本为一次性诊断，不入库。

## 2026-10-11 批次：跨页多空结论闭环（应用版本仍为 `2.3.1`）

审计跨页结论数据流后闭环收口。**数据流地图**：监控全局摘要的证据层由技术指标（权重 0.30/0.20/0.10 三模块）、宏观（0.20）、形态结构（0.10，StructureSummaryAdapter 消费与结构页同一 structure_bundle 发布快照）、事件风险（0.10）合成（TerminalSummaryEngine）；canonical 方向由统一策略已发布快照裁决（`compare_published_conclusions` + `apply_check_to_monitoring_summary`，同周期比对、双方 fresh 且发布偏差 ≤6h 才下结论），监控消费的缓存行与 AI 策略页 `/strategy/unified` 为同一 `strategy_unified:{instrument}` 行——两页同源由构造保证；策略矩阵 15 格是同一发布快照的投影（scan 单元携带 `source_snapshot_key`，NONE→WAIT 为投影器显示口径）。BTC 衍生品与宏观 regime 经统一策略构建（derivatives_regime/macro_regime）间接进入 canonical。

- **修复闭环缺口**：`conflict` / `timeframe_divergence` 核验结论此前被静默丢弃（canonical 照常下发但矛盾不可见）。现在 `apply_check_to_monitoring_summary` 结构化透传 `terminal_summary.cross_page_check`（status/message/双方方向/策略快照 id），conflict 的 message 升为 `main_conflict`；监控摘要卡在 conflict / 周期分歧时渲染「跨页核验」注记（warning 色文本+左标线，headline 仍保持策略口径，rival verdict 不进结论）。旧契约测试相应更新。
- **新增跨页闭环探针** `tests/cross_page_consistency_probe.py`：Playwright 真实走页（监控/策略/结构），捕获页面自然发起的 API 响应 + 真实点击矩阵格（等待态降级为页面上下文同源读取），断言五条闭环规则——同源快照身份、aligned 方向一致且无污染、conflict 显性且 canonical 不泄漏、策略快照不可用时监控必须等待态、矩阵投影与 unified 同向（NONE/WAIT 口径归一）。真实数据实测 PASS（`btc-usdt-perp:5d6bf941…` 身份同源）。
- **新增浏览器契约测试** `test_monitoring_cross_check_note.py`：route 拦截注入 conflict / aligned 两态，验证注记渲染与不渲染契约。
- 门禁：consistency/monitoring 相关定向测试 **66 项全过**（单元 5 + 浏览器 2 + 监控套件 49 + 冷加载 10）；探针真实数据 PASS；实例与临时库已回收。

## 2026-10-11 批次：前端解耦与体验优化（应用版本仍为 `2.3.1`）

依据 Playwright 实机诊断（`reports/frontend-audit-20261011/`：11 页冷启动探针、SPA 切页网络捕获、启动窗口测量、8 页视觉走查）执行四批优化，设计手册更新至 v3.7。

### 解耦（批 1-3）

- **BTC 衍生品仪表盘改发布/订阅**：此前每次访问 GET 都在请求路径全量重建（1.6s 级 CPU，从不读发布快照）。现在构建后发布 `page_snapshot_cache`（变体参数全量进 key，TTL 120s），GET 读发布快照优先（fresh 直读、stale 先 LKG 并入队去重后台重建、missing 才构建并发布）；`BtcDerivativesDashboardResponse` 增加 `cache_state`。真实浏览器流程实测闭环：warming → 自动刷新 job → 实时收集 → 构建 → 发布 → 重读命中。
- **黄金图表内容寻址**：workbench GET 此前每次铸造随机 `snapshot_id`，图表 URL 永不重复、客户端缓存永不命中；改为按 K 线内容 hash 寻址，K 线未变则 URL 稳定，切页零请求。
- **ETF simulation 维持服务端 memo**（确定性回放 + 10min memo 即正确缓存层级），由下方预取补首访。
- **切页数据预取**：`main.js` 新增 `scheduleIdleDataPrefetch`——首屏稳定后按页把 8 个页面默认视图的已发布快照在空闲槽拉进客户端缓存（参数稳定才入列；payload 由用户输入构成的 ETF simulation 与 ttl=0 的 strategy/scan 不预取）。**实测 9/9 页 SPA 切页 new_api = 0**（此前每页 1-5 个请求）。
- **实时外呼出链**：`GET /market-prices/marks/latest?prefer_live=true` 不再在请求路径同步外呼 Gate.io（启动窗口实测 1.9s、曾挂住 analysis 页初始链）——新增零外呼 `MarketService.get_lkg_mark`（WS 缓存 + DB LKG 立回），过期时端点安排去重后台刷新（`persist_live` 语义保留）；`get_best_mark` 同步语义不变（策略价格 guard 仍依赖）。ETF quotes 已有 stale→后台刷新语义，未改。

### 视觉修缮（批 4，逐项截图验证）

- **A1** ETF 权益 caption 兜底：预热态渲染原始 `undefined`（`覆盖 undefined → undefined`）改为显式"—"。
- **A2** ETF 空图卡：历史未就绪时 460px 空白 canvas 改为居中等待占位（与摘要卡共用 `_equityHistoryMissing` 口径）。
- **A3** 形态结构页右侧摘要卡：纯空白卡改为 shimmer 骨架（数据到达前）。
- **A5** 监控「宏观指标明细」首组默认展开（其余折叠、用户偏好保留），首屏即见真实指标卡；同步把冷壳骨架加高至逼近内容高度——**CLS 0.276 → 0.038**（预算 <0.1）。
- **A6** 监控摘要模块格主结论文本着语义色（仅文本色，不加底色/边框）。
- **A7** 可用态构图：市场事件空态居中撑高、BTC warming 面板定高居中；AI 策略页经实测回退整页 flex 方案（editorial.css 已有满高规则，重复添加产生 hero 拉伸副作用），遗留待满载走查（U6）。
- **A8** 黄金 CHARTS 空态条带满宽居中（原掉进两列网格左列留整条死空间）。
- A4（顶栏语义）经复核撤销——10-02 UI3-HIER-001 已做结论/覆盖度分层，本轮为读图误判。

### 门禁与口径

- 验证视口基线更新为 **2560×1600**（用户实际显示器；`run_verification.py` 两个门禁步骤已同步，设计手册 §11.1 v3.7 记录，AGENTS §六.1 对齐留待工程规范 review）。
- 终验同版全过：全量 pytest **2348 passed、3 skipped、0 failed**；Playwright **11/11 冷启动、10/10 SPA**（2560×1600）；压力 **8 场景 8 PASS**；改动范围 Ruff/format/compileall/64 JS 语法通过；验证实例与临时库已回收。
- 设计手册 **v3.7**：§7.10 可用态构图规范 + 数据面预取契约（三层：发布快照读 / idle 预取 / 外呼 LKG 立回，验收口径 SPA new_api=0）、§11.1 视口基线、§16 索引。
- 遗留走查收口（同批续，2560×1600 补查日历/知识库/技术指标满载后修三件）：**F1** 事件页空态从两列 grid 的单格里解放（`grid-column: 1/-1`），满宽居中；**F2** 宏观日历空态撑满视口（容器在 editorial 是 grid，用 `grid-template-rows: auto 1fr` 让明细行吃掉剩余高度，日历卡保持内容高 86px，页面恰满 1600 无死白）；**F3** AI 策略页 editorial 的满高 min-height 自始缺少 flex 容器声明导致从未生效——补 `display:flex/flex-direction`，页面恰满视口（卡片保持内容高是 08-20/10-02 既定设计，不强行拉伸）；技术指标页满载态（9 卡 + 6 图）与知识库页走查合格。
- 遗留：真实满载视觉走查（U6，需用户环境数据）；strategy 空态页尾留白待满载核对。

## 2026-10-11 批次：E9 策略冷读任务跟踪（应用版本仍为 `2.3.1`）

- `/strategy/unified` 冷读/发布边界对齐 AGENTS §九：冷缓存、stale 与强制刷新统一返回 targeted rebuild job 回执（`refresh_job`：job ID / 状态 / 轮询间隔 / error），同一品种重复请求经稳定 dedupe key 复用同一活动任务；stale 先服务 LKG 再后台重建；`force=true` 不再在 GET 内同步执行 10-18s 全量重算，也不再用 writer session 承载纯读请求——重建任务读会话构建、短 writer 会话发布，writer 锁只覆盖一次 upsert。
- 实时价格 guard 迁至服务层 `strategy_unified/price_guard.py`，读路径与后台 job 共用同一裁决；端点按原名 re-export，历史导入方不变。
- AI 策略详情抽屉改为消费任务回执：有活动任务时轮询 `/refresh-jobs/{job_id}`（面板关闭即中断，不留孤儿 timer），任务成功后一次 bypass 重读并核对快照身份；「重新推演」两段化，移除 60s 阻塞超时。`StrategyUnifiedRead.refresh_job` 入 OpenAPI。
- 附带修复：stress 脚本 `pending scan -> SPA exit` 场景的选择器歧义——监控摘要等待态会渲染第二条「查看策略页扫描状态」引导链接（UI3-JOUR-001，正确行为），裸 `.click()` 撞 Playwright strict mode；点击改限定 `.app-sidebar` 作用域。该缺陷由源库数据漂移（快照过期→等待态）暴露，与 E9 无关，页面行为符合「冷缓存不是市场结论」。
- 顺带统一 `pages/strategy/adapter.js` 的 8 处 `?v=` 导入标记（原 4 个不一致 tag），消除 4 份重复模块实例。
- 门禁：终验同版代码一次通过——全量 pytest **2346 passed、3 skipped、0 failed**；Playwright **11/11 冷启动、10/10 SPA、0 slow**；压力 **8 场景 8 PASS**（pending-navigation 233ms）；改动范围 Ruff/format/compileall/64 JS 语法通过。空库自有实例真实闭环实测：冷读回执 → job success（真实会话发布）→ 重读 `cache_state=fresh`；双 force 同一 job。验证实例与临时库已回收；记录见 `docs/tech-debt-execution-20261011.md`。云端 CI/3.11 尚未实际运行。

## 2026-10-09 批次：技术债审查与工程门禁整改（应用版本仍为 `2.3.1`）

- 重建活动技术债清单与分批验收计划，归档旧清单；只读审计现存 stash 的 34 个文件，保留原 stash。新增策略 unified 冷读/发布边界 P1、18 组核心 token 对比度基线及后续定位计划。见 `docs/tech-debt-backlog.md` 与 `docs/tech-debt-execution-20261009.md`。
- CI 迁至仓库根目录，补 Python 3.11/3.14 quality 与全站 Playwright/压力门禁；缺少 Ruff 改为失败，提交时检查改动文件格式。恢复权威工程规范，补 Python 包 README 和 verification 依赖组。
- 新增统一隔离验证入口：自有后端、拒绝占用端口、禁 worker/warmup、精简发布快照、失败证据保存及实例/临时数据库自动回收；CFTC 缓存支持验证专用目录，避免写回源码基线。
- 恢复失效筹码合同测试，修正 ETF 缓存路径分叉；宏观概览测试隔离所有 registry provider，断言没有外部网络请求，消除旧 mock 未覆盖的新请求路径。
- 本地 Python 3.14 同版全量 pytest **2333 passed、3 skipped、0 failed**；维护范围 Ruff、compileall/import、62 个 JS 语法检查通过；Playwright **11/11 冷启动、10/10 SPA、0 slow**，7 页 8 个压力场景全部通过。验证后端及临时数据库已回收；完整证据见执行记录。云端 CI/3.11 尚未实际运行。

## 2026-10-09 批次：仓库清理 + 便携包自动轮转（应用版本仍为 `2.3.1`，未发布新交付包）

### 便携包版本管理

- `build_private_portable.py` 构建成功后自动只保留最新 `CIS-*.zip`（含 `.zip.sha256`），`--keep N` 可改为保留最新 N 份；本次产物无条件保留，非 `CIS-*` 产物不受影响。版本权威归 git tag，包内 manifest 的 `base_commit` 可回溯重建；发布流程口径（打 tag → 构建 → 自动留最新）入 README。守卫测试 `tests/test_portable_bundle_prune.py`。

### 仓库清理

- 删除根目录 `UPDATES_V2.1.md`（V1.6→V2.1 演进摘要：内容与 CHANGELOG v1.7.1 起的逐批记录重叠，自 2026-08-27 起未再更新；历史可由 git 找回）与根目录 `tests/screenshots/` 两张一次性对比图（现行截图归档统一在 `source/tests/screenshots/`）。
- 本地 `reports/`（未跟踪，341MB）按「文档引用即保留」策略清理：保留 backlog B3 引用的 `ui-style-20260904/`（12MB 证据），其余一次性验证证据清除。**注意**：`ui23-hygiene-20260831/`（309MB）内的 `previous-release/` 历史精选证据与 `archived-evidence-hashes.json` 随同批误删且从未入 git，不可恢复；`docs/ui23-release-hygiene.md` 已如实注记。

## 2026-10-02 批次：UI3 审查收口 + 性能整改（应用版本仍为 `2.3.1`，未发布新交付包）

### UI3 审查与收口

- 逐控件实机交互审查（11 页 320 控件，2560×1600，Playwright hover+click）：修复 market-events 事件冻结/解冻按钮 `api.request` 死调用——该功能自实现起从未工作且失败被静默吞掉；改走 `requestJson` 并补可感知的瞬态错误提示与按钮复位，新增全 static JS 的 api facade 误用静态守卫。记录见 `docs/ui-audit/UI3_INTERACTION_AUDIT_REPORT.md`。
- P3 Finding 收口（UI3-COPY-002 / UI3-JOUR-001 / UI3-DEN-002）：新鲜度措辞统一为 `core/freshness.js` 的 TTL→措辞映射（映射表入手册 §7.12，监控/策略/衍生品/黄金/A股 ETF/形态六面收敛，旧口径零回潮守卫）；监控全局摘要补「日线投影」周期徽标与等待态「查看策略页扫描状态」SPA 引导（结构化字段 `canonical_timeframe_label` / `pending_strategy` 下发）；衍生品期权情绪/保护成本快照点（≤3）降格为紧凑指标表并保留检查器入口，历史积累后自动升格回时序图。记录见 `docs/ui-audit/UI3_P3_CLOSURE_REPORT.md`。
- 知识库 usage 示例中「告警中心」散文指称 4 处改为现行「AI 策略页」。

### 性能整改（依据 `docs/ui-audit/PERF_UX_PROBE_REPORT.md` §7）

- **PERF-R1 重型 CPU 让出事件循环**：ETF simulation 回放、黄金市场视图/技术指标计算、BTC 衍生品仪表盘构建改经 `asyncio.to_thread`。此前这些计算裸跑在事件循环上，页面加载触发任一重活时全服务（HTML/静态/其他 API）停摆 1–3s——独立直连探针实测 3192ms 静态请求尖峰。
- **PERF-R3 图表分帧构建**：`ui/charts.js` 新增 `scheduleChartBuild` 队列（每帧 ≤1 个 Chart.js 实例，`destroyChartsForPage` 清队列），BTC 衍生品与黄金批量出图接入，技术指标图表批从 2 图/帧降到 1 图/帧；监控冷壳占位补等高 min-height（数据落地整块跳动 CLS 0.234 的整改）。
- **PERF-R2 ETF simulation memo**：确定性回放结果按 payload 缓存 10 分钟，重复回放与模式切换不再重算。
- **PERF-R4 hint 预热节流 + 模块单实例**：precompute hint 会话级去重（60s TTL）+ 任务间隔 250ms，冷启动 20 连发消失；共享 core/ui 模块统一无版本路径，消除带/不带 `?v=` 的双份下载与双份模块实例。
- **视觉与语义**：黄金 COT 净投机 18 位小数收敛为 4 位、Volume 轴 `80,000,000.00` 改万/亿（`formatChartValue("compact")`，量级规范延伸到轴侧）；监控摘要 headline 与依据分层（依据/阻断原因降权为注脚行，不再与结论硬接）；AI 策略零机会常态下右栏空态收缩，消除约 1000px 死白卡片。
- **设计手册 v3.6**：§7.9 量级格式化/图表分帧/快照点降格、§7.10 CLS 预算（<0.1）与首屏预热约束、§8 摘要层级、§16 审查与整改记录索引；README 与 FAQ 同步。

- 验证门禁：维护范围 Ruff 0 错、`precommit_lint` 0 错、`node --check` / `compileall` 通过；回归守卫新增 `test_perf_remediation_guards.py` 5 项；全量 `pytest` **2308 passed、4 skipped、1 flaky 失败**（`test_knowledge_user_guides` guide-fab 家族按视图/页面变体轮转偶发，隔离多次复跑通过、机制探针 8/8 通过，完整诊断线索见 `docs/ui-audit/PERF_UX_REMEDIATION_REPORT.md` §3，**如实挂账不冒充 0 失败**）；隔离实例 Playwright `verify_pages` **11/11 冷启动、10/10 SPA 切换、0 pageerror**；`stress_test` 四页 **5 PASS / 0 FAIL**；perf 复测（同工具同参数）：gold 冷启动 9361→1529ms、技术指标长任务Σ 3195→284ms、监控 CLS 0.234→0.063、衍生品单长任务 1632→271ms。
- 挂起项收口（同批次续，记录见 `docs/ui-audit/PERF_PENDING_ITEMS_CLOSURE.md`）：
  - **P0b worker 计算让出事件循环**：指标序列构建/JSON 归一化、K 线载荷组装、终端摘要构建（2 处读取路径）、结构快照构建（2 处）、扫描矩阵 `asdict` 展开共 6 处 CPU 核心改经 `asyncio.to_thread`——后台 precompute/指标/结构计算期间页面请求不再被拖入秒级停摆。
  - **资产瘦身**：knowledge.js 拆分为核心 + `knowledgeExtended.js` 正文懒加载（仅知识页加载）。正文 8 字段（definition/why_it_matters/formula/how_to_use/useful_when/thresholds/risk_note/example）全部迁移后，核心降至 **95KB（较拆分前 210KB −55% 字节/页）**；量化确认 145 词条全部带 summary、tooltip 的 `summary || definition` 兜底从未触发，故 definition 迁移**零降级**。生成器升级为可增量重跑并内置 145 词条全量深等校验（0 mismatch）。chart.umd 经核实早已按页按需加载，补守卫钉住。CSS 关键路径拆分经评估**决定搁置**（无构建管线、本地部署 ROI 不成立），决策记入 tech-debt-backlog T7。
  - **切页预载**：补齐首屏后空闲逐个预取全部页面模块（`scheduleIdleModulePrefetch`），叠加既有 hover 预取，切页不再等模块冷加载。
  - **设计项**：黄金卡门禁行改用状态词表（已通过/未触发/确认中/已阻断/数据不足），动作动词不再跨区复用（「建议执行」重复出现的语义混乱修复）；全站小字下限 11px——styles 10 处 + editorial 17 处声明提升、`<small>` 补 `max(11px, 0.85em)`，逐区域实测 tinyFontEls 864→0、溢出 0。
  - **flake 专项**：①`test_degraded_payload_shows_yellow_banner_not_red` 长期 flaky **找到确定性根因并修复**——测试不 mock `/strategy/scan`、真实格子的 `source_snapshot_key` 与 mock payload 的 `snapshot_key` 不一致触发详情流快照身份守卫关面板；真实缓存 0 可点格时整段跳过、worker 发布后可点格出现即失败。现自带 scan fixture 并对齐快照键，点击→降级横幅路径恢复真实覆盖，3/3 确定性通过。③`test_market_events_feed_uses_full_width_and_uniform_hover` 的 hover 色断言改为等 transition 落定后采样（中途 getComputedStyle 读到的是 rgba 插值中间值），3/3 确定性通过。②guide-fab 家族（reload 后指南面板未恢复展开）两轮埋点取证（隔离 57 连跑 + 全量 3 轮）均未捕获现场；归因收敛到「Space 合成 click 延迟到达→一次按键双 toggle→偏好被写 false」机制链（与失败签名、测试注释警告的历史现象吻合），产品侧加 **350ms 合成 click 抑制窗**保证一次按键恰好 toggle 一次，guide 家族 10 轮 × 9 测试 90/90 通过；诊断脚本保留，观察期可随时复挂埋点。

## V2.3.1（当前源码版本，2026-09-30）

- 应用、API、Python 包、启动脚本、示例配置与 portable 清单统一更新至 `2.3.1` / `V2.3.1`；内部包继续原样内嵌本地 `source/.env`（其中 `APP_VERSION` 同步更新）。
- AI 策略矩阵中已发布但未通过交易门槛的“无机会”单元现可打开各自周期的抽拉页，复核多空评分、执行周期证据和未通过原因；未发布单元仍不可打开，未晋级单元不进入交易机会排序，也不提供可执行价位。
- 市场事件信息流去除重复的右侧 Inspector，统一事件卡 hover 反馈；沿用本批次的发布快照身份核对、URL 恢复及便携包内嵌配置契约。
- 发布门禁：全量 `pytest` **2268 passed、9 skipped、0 failed**；维护范围 Ruff、Python `compileall` 通过；隔离实例 Playwright **11/11 冷启动、10/10 SPA 切换**，AI 策略压力测试 **2 PASS / 0 FAIL**，`/openapi.json` 报告 `2.3.1`。
- Windows 私有便携包：`dist/CIS-UI2-V2.3.1-PRIVATE-20260930.zip`，内嵌本地 `source/.env` 与 Python 运行时；同目录 `.zip.sha256` 为整包校验值。该包仅供授权内部使用。

## V2.3（上一源码批次，文档更新至 2026-09-30）

- 2026-09-30 市场事件页移除重复的右侧 Inspector，信息流改用完整内容宽度；关联品种保留在事件卡内，正文不再截断。普通与冻结事件卡采用相同的 hover 表面、边框和阴影反馈。

- 2026-09-30 发布快照回放：以真实发布的 BTC 衍生品信号翻转核对 ETH、BNB、HYPE、OKB 决策不变，并复核监控、矩阵、详情的统一策略快照身份；记录见 `docs/remediation/PUBLISHED_SNAPSHOT_REPLAY_20260930.md`。
- 2026-09-30 策略机会身份：扫描单元携带来源快照键，详情换代时重新读取矩阵；扫描内部 `fresh_until` 统一使用缓存 TTL；URL 可恢复仍有效的品种×周期机会。界面明确杠杆为未计账户资金与已有持仓的模型参考值。

- 2026-09-30 审计后便携包契约修正：所有内部 portable 构建均要求并原样内嵌非空 `source/.env`；缺失即构建失败。校验器核对清单摘要，解压检查允许精确的 `source/.env`，其他凭证文件照常拒绝。同步启动提示与包内说明，去除“无密钥包”的错误文案。此前审计报告验证的是默认无密钥模式，不能作为内嵌模式通过的证据；新增不含真实密钥的归档回归测试覆盖内嵌、缺失、摘要不符及额外凭证四种情况。
- 2026-09-30 该修正的门禁：维护范围 Ruff、Python `compileall` 通过；全量 `pytest` **2282 passed、4 skipped、0 failed**；隔离实例 Playwright **11/11 冷启动、10/10 SPA 切换**。本地完整 portable 的归档扫描、结构、`.env` 摘要、解压及临时解压目录清理均通过；验证产物已清理。

- AI 策略扫描口径收紧：15 格是独立扫描单元，只有本周期方向、下一级执行价位、交易周期目标、盈亏比、杠杆预算与开仓许可全部通过时才展示交易机会；未晋级单元不再以“做多/做空＋等待确认”列出。已计算的“无机会”仍可打开抽拉页查看该周期证据与拒绝原因，不展示可执行交易计划。后台新增 1H 策略 bundle 独立周期刷新，并定期补齐 4H/日线/周线 bundle；bundle 发布后再排队重算统一快照，扫描仍只投影已发布结果。

- 2026-09-30 同步用户说明与现行设计契约：15 格始终表示扫描位置，不能写成 15 笔已成立机会；未通过完整门槛的研究倾向不显示多空方向、不进入排名，但可打开详情复核。数据尚未齐备与已完成计算但无机会分别显示，避免把后台依赖问题误称为市场结论。已有后台进程需重启才能加载新的周期刷新计划。

> 本批次产品与 UI 版本为 **V2.3**；应用、API 与 Python 包版本为 **2.3.0**。本节保留当时的源码记录，不追溯改写旧包的版本或验收结果。`dist/` 中 2026-08-31 的 V2.3 ZIP 是应用 `1.8.1` 的历史内部验收包，不能以该 ZIP 代替后续交付。

### 纳入范围

- 延续 2026-08-31 的六页 Workbench 迁移基线、Operator Core 与 Strategy Detail Panel 的 ADR 0023 边界；ETF、Gold、Knowledge 的页面范围仍按[设计手册](docs/design-guidelines.md)执行。
- 纳入 2026-09-23 前 V2.2 维护线的策略矩阵、战术价位、杠杆 sizing、黄金策略、数据预热与缓存治理改动；详细变更保留在下方 V2.2 历史记录。
- 收敛市场事件日历与信息流、知识库 hero、监控明细卡的垂直间距；修复两组 Node 子进程测试在 Windows GBK 环境读取 UTF-8 输出时的解码失败。
- 2026-09-28 修复监控总览读取卡顿：监控快照和宏观概览 GET 改走只读会话，技术指标缺失时由后台任务补齐，避免页面读取排队等待 SQLite 写锁或同步重建分析；浏览器门禁识别 AI 策略矩阵全部等待数据时的明确可用性状态。
- 2026-09-28 AI 策略扫描与页面访问解耦：移除页面挂载预热与每日首次访问预热；普通 `GET /strategy/scan` 只读后台发布的快照，不再因输入更新时间变化而同步重算。后台独立定时投影已发布的 unified 快照，页面轮询直接读取新版本；过期结果保留并标注为旧快照，同时禁用交易信号。缩减周期任务生产速度，避免预计算队列长期积压。
- 2026-09-28 修复跨页多空判定根因：形态融合分数实际为 `-1..1`，策略曾误按百分制使用，令 `+0.19` 变成 `0.19` 多头对 `99.81` 空头；现在统一转换量纲。策略与市场上下文按行情原始时间戳择取有效价格，五天前的 mark 不再覆盖当天 K 线。监控全局方向由后台已发布的同周期统一策略判断生成，技术面作为证据保留；撤除页面上的系统冲突提示和扫描结果的跨页过滤。
- 修复移动端使用指南空格键偶发不展开：在按钮 `keydown` 直接完成单次切换，避免导航焦点管理吞掉浏览器延迟派发的 click。
- 机会扫描拒绝入场价与止损价重合或止损落在入场区间内的计划：该单元不晋级、不进入排序，旧缓存卡片也不再展示无效止损价位。
- 2026-09-29 过渡修复：抽屉先按所点周期显示方向、评分和证据；扫描刷新改为只投影已发布快照，避免未发布临时结果与详情错位。该版仍依赖每品种一份统一交易决策，已由下条独立周期决策取代。
- 2026-09-29 按实际交易级别重建 AI 策略：每个品种分别生成周线、日线、4H 三份机会决策，5 个核心品种对应 15 个独立 `instrument×timeframe` 详情。执行周期固定为周线→日线、日线→4H、4H→1H。低一级 K 线负责入场与首目标，交易周期结构负责止损和持仓目标；分别计算首目标与交易目标盈亏比、预期波幅，并按止损距离、ATR 和周期上限独立计算杠杆。矩阵、排名与抽屉均从已发布快照里的对应周期决策投影，不再把品种级日线决策当成三个周期的交易许可。执行价位缺失、止损方向错误、盈亏比不足或风险门禁阻断时不发布可执行价位；旧快照缺少周期决策则进入后台重算状态。品种级统一决策继续供监控总览使用，不覆盖独立周期机会。
- 修复旧版 `/strategy/bundle` 在冷缓存时的响应校验 500：置信度尚未观测时允许 `null`，保留“数据准备中、仅观察”语义；补充接口回归测试。
- 同步 README、启动脚本、Python 包、API 默认版本、`.env.example` 与内部便携包 manifest 的版本口径。旧验收文档中的 `1.8.1` 保留为当时的实际版本。

### 2026-09-30 系统完整性整改（Integrity Remediation，P0×2 + P1×3）

- **P0-SEC-001 → 按所有者决定调整（2026-09-30）**：所有者确认 `.env` 密钥均为其为本分发单独创建，明文嵌入内部便携包系授权设计，原「分发秘钥隔离」 finding 与轮换要求撤回。保留工程成果：构建器默认不含 `.env`，并带构建前后两道 fail-closed secret scan 门禁（凭证类文件名 + 高风险变量非占位值即构建失败并删除产物；`runtime_python/` 内 stdlib `secrets.py` 与 certifi 公共 CA 束路径受限豁免）；所有者可用 `--embed-local-env` 显式嵌入本地 `.env`（豁免精确到该文件，其余照扫，manifest 记录 `embeds_local_env`），校验脚本对应 `--allow-embedded-env`；`verify_portable_package.py` 提供档案扫描 + 结构 + 可选解压核验（临时目录 try/verify/finally，cleanup 失败显式上报）。`.env.example` 示例值保持显式 `CHANGE_ME` 占位。
- **P0-QNT-001 跨资产信号隔离**：`ModuleSignal` 增加 `instrument_id`/`asset_scope`（exact/proxy/global/unknown），删除 `btc_perp` 危险默认值，未知作用域 fail closed；`DirectionResolutionEngine.resolve` 接收 `target_instrument_id` 并在加权前执行资格门禁——exact 不匹配、proxy、unknown 一律不参与方向计算，也不得向操作卡注入他资产绝对价位（BTC 期权墙/Max Pain 不再进入非 BTC 价位体系）；生产信号全部显式声明归属（价格结构/技术指标=exact 本资产，宏观/资金流/链上=global，衍生品=BTC 数据）；非 BTC 页面将 BTC 衍生品显式标注为「BTC 市场代理上下文，不参与本资产方向判定」；risk gate 的衍生品降级警告仅对 BTC 生效。BTC 自身衍生品证据链路保持不变（positive control 测试钉住）。
- **P1-QNT-002 资金流数据契约**：修复 `CapitalFlowEngine` 对链上指标 dict payload 的错误读取（原 isinstance 数值检查使结构化信号成为死代码）；新增共享读取器 `onchain/metric_reader.py`（按指标级 freshness 与质量门禁 fail closed）；`OnchainFeatureEngine` 由真实观测历史派生 ~1d/~7d 变化特征；资金流方向只消费变化量——绝对正 level（稳定币总量、DEX 成交额）不再等于流入；历史深度不足如实输出 `DATA_INSUFFICIENT`，不伪造 delta。
- **P1-SEM-001 证据质量语义**：策略评分在 UI 统一呈现为「证据质量 N/100」（不再用「置信度 N%」），并附「衡量数据新鲜度、证据覆盖与信号一致性，不代表预测胜率或盈利概率」说明；`ScanItem` 与决策审计 payload 增加 `confidence_kind="evidence_quality"`、`confidence_is_probability=false` 语义字段；矩阵门禁文案改「证据质量未达门槛」；知识库词条更名并声明非校准概率。
- **P1-STATE-001 Shell 健康真实化**：侧栏页脚的静态「系统在线」改为双 chip——`服务` 状态轮询 `/health`（ready/降级/不可达/未知），`数据` 状态来自 api.js 真实请求成败计数（与服务健康独立）；两 chip 初始均为「未知」，无观测证据不给绿色；请求失败显式显示服务不可达。

整改证据、逐项 Before/After 与不变量（INV-001..005）登记见 `docs/remediation/`。P2 项（fresh_until 语义、Monitoring BTC/1D scope、URL 持久化、组合感知）按整改指令登记 DEFERRED，未扩大范围。

### 验证与交付状态

- 2026-09-30 完整性整改门禁：隔离实例（精简验证库 + `WORKER_PROFILE=none`）全量 `pytest` **2276 passed、4 skipped、0 failed**；整改范围 Ruff 与 `compileall` 通过；Playwright **11/11 冷启动、10/10 SPA 切换**（0 pageerror），AI 策略压力测试 **2 PASS / 0 FAIL**；无密钥默认模式便携包 `verify_portable_package.py` 全 PASS + 启动冒烟 `/health/live → 200`（所有者授权分发可另用 `--embed-local-env` 构建并 `--allow-embedded-env` 校验）。验证后专用实例已关闭、精简库已删除。逐项证据见 `docs/remediation/CIS_SYSTEM_INTEGRITY_REMEDIATION_REPORT.md`。

### 验证与交付状态

- 2026-09-29 完整机会门槛最终验证：全量 `pytest` **2240 passed、4 skipped、0 failed**，维护范围 Ruff、Python `compileall` 与改动 JS 语法检查通过；Playwright **11/11 冷启动、10/10 SPA 切换**，AI 策略压力测试 **2 PASS / 0 FAIL**。隔离实例中 ETH 4H 虽有方向倾向，但 1H 执行结果为 `NO_EDGE`，不生成入场计划；页面因此不发布该交易机会。该精简库的 15 格均未通过完整门槛，排序区为空，验证实例和精简库已清理。本条为当前行为验证，前述“做多/等待确认/做空”的 2026-09-29 中途记录仅描述当时状态。
- 2026-09-26 同版门禁：`pytest` **2220 passed、4 skipped**；维护范围 Ruff 0 错、Python `compileall` 通过；Playwright **11/11 冷启动、10/10 SPA 切换**，无页面错误；运行实例 `/openapi.json` 的版本为 `2.3.0`。
- 2026-09-28 监控性能修复门禁：`pytest` **2221 passed、4 skipped**；维护范围 Ruff 与 Python `compileall` 通过；Playwright **11/11 冷启动、10/10 SPA 切换**，监控压力测试 **1 PASS / 0 FAIL**。隔离实例中监控快照读取约 **15–43 ms**，宏观概览读取约 **5–7 ms**；实际耗时仍取决于运行库和后台负载。
- 2026-09-28 策略扫描解耦门禁：`pytest` **2220 passed、4 skipped**，维护范围 Ruff 与 Python `compileall` 通过；隔离实例 Playwright **11/11 冷启动、10/10 SPA 切换**，AI 策略压力测试 **2 PASS / 0 FAIL**。后台发布器在精简库写出 **11 品种、33 单元**，普通扫描 GET 读取约 **37 ms**；该耗时仅代表隔离实例。
- 2026-09-28 前轮隔离实例门禁：全量 `pytest` **2215 passed、15 skipped、0 failed**；维护范围 Ruff、Python `compileall`、改动 JS 语法检查均通过；Playwright **11/11 冷启动、10/10 SPA 切换**，AI 策略与监控压力测试 **3 PASS / 0 FAIL**。该轮仅定位到方向差异，本轮已继续修复量纲与价格时效；下方测试记录以本轮最终验证为准。
- 2026-09-28 多空判定修复最终门禁：隔离实例全量 `pytest` **2218 passed、15 skipped、0 failed**；维护范围 Ruff、Python `compileall` 与改动 JS 语法检查通过；Playwright **11/11 冷启动、10/10 SPA 切换**，固定数据下 AI 策略与监控压力测试 **3 PASS / 0 FAIL**。精简库市场上下文读取 BTC 当日价格 `83389.8`，不再选用五天前的 `85843.2`；原策略快照离线复算从偏空转为无明确优势。当时真实数据下手动强制刷新仍需等待全量重算，已在 2026-09-29 修复。
- 2026-09-29 周期详情与扫描同源门禁：全量 `pytest` **2229 passed、4 skipped、0 failed**，维护范围 Ruff、Python `compileall` 与改动 JS 语法检查通过；Playwright **11/11 冷启动、10/10 SPA 切换**，真实扫描压力测试 **2 PASS / 0 FAIL**。隔离实例点击 HYPE 周线、日线、4H 后，矩阵与抽屉分别为做多、等待确认、做空；强制扫描读取已发布统一策略，未晋级单元不含执行价位。验证后已关闭专用实例并移除本轮精简数据库。
- 本次未生成新的 V2.3 便携包；重建时需使用当前源码，重新运行包内预检并生成新的校验值。历史 ZIP 的哈希与内容保持不变。

## V2.2（上一正式版，2026-09-23 增补）

> 历史版本口径：V2.2 基线为 2026-08-27（commit `38932ee`）；本节汇总基线之后到 `f205c35` 的演进，当时均记在 V2.2 名下。当时应用运行版本为 `1.8.1`。下方 2026-08-31 的 V2.3 内部验收记录属于另一份历史交付，不代表当前源码包。

### AI 策略页（9-22 十问题修复 + 9-23 跟进）

- 机会矩阵口径统一：非 fresh 格只报"数据准备中 / 数据更新中"，不再把"没数据"说成"没机会"；有方向但未过门禁的格显示方向 + 中性说明，stale 格显示旧方向（last-known-good）。
- 抽屉（详情面板）有界自动刷新（5 秒 × 9 次）+ 常驻"重新推演"按钮；轮询 bypass 客户端 30 秒缓存；force 扫描超时放宽到 240 秒。
- 计划"出生即死"修复：结构入场位必须距现价 ≤ 3 ATR（`entry_max_distance_atr`，`market_strategy_signal_config_v17.json`）且止损不被现价穿过，否则退回现价相对入场；价格溯源只用本周期 mark / 收盘 / 库内最新标记价，不再取 structure 包 K 线尾；ATR 后备止盈与 `min_rr_trade: 1.5` 对齐。
- 矩阵格盈亏比只用本格几何，不再借用 4h 交易计划的决策级 RR；ranked 摘要跳过 bundle 校验行"策略价位无效"；ranked 卡片标扫描年龄（`served_at`）。
- live-scan：scan 行比 unified 输入旧时就地重算（`source=live`）；策略页每 60 秒静默刷新（`scanned_at` 变化才重绘，切后台暂停，卸载清理）。
- `/strategy/bundle` 毒行隔离：快照改写 `strategy_snapshot:*` 独立 key，端点对非决策行同步重建（此前 46/66 行缺 `strategy_state`，读到即 500）。
- 矩阵方向格统一底色：候选 / 过期 / 过门禁共享牛熊色，门禁只用虚线边框 + 小字区分。
- ranked 卡片改点位行：`做空 区间｜止损｜止盈`（与抽屉战术计划同源），缺失隐藏，TP1 缺失不再显示"止盈 0"。

### 黄金配置页

- VEGAS 通道短轨改用 EMA12（原误用收盘价）；金额单位读 `portfolio.base_currency`（USD 不再显示"元"）；空金额显示"—"（`Number(null)===0` 防护）。
- 新增策略写入路径：`POST /gold/policy`（版本追加、Decimal 全链路）+ 页内策略表单（保存即新版本、自动刷新）；空态指引不再指向不存在的流程；`decimal_string` 去 18 位小数填充。

### 预热队列与缓存治理

- 单 hint 只刷所要周期（不再六栈扇出）；FAST/SLOW 计划裁剪 related 连带；新增队列预算守卫（FAST 周期任务数上限）。
- `display_only` 指标不计入宏观置信度分母（`fed_operations` 展示型指标不再把整页置信度钉在 low）；宏观总分与偏差口径不变。

### 前端清理

- 技术指标页移除已弃用的上下文横栏（删除 `ui/contextRail.js`）与"数据已就绪"噪音横幅；A股 ETF 页移除多余的"执行计划已生成"横栏；衍生品行权价图表标签碰撞避让（`resolveReferenceLineX` + 参考线标签布局守卫）。

### UI 审计与设计收敛

- P1（手机单列 / 抽屉 / 结构 SVG / 报价 stale 语义 / ETF 待态）与 P2（审计详情脱术语 / 成交量整数轴 / 冷启动骨架占位 / 44px 触屏命中）清偿；`editorial.css` 为 token 唯一权威；响应式断点 17→6；治理底栏共享化。

### 工程门禁

- Ruff 5101 → 0（vendor 排除 + auto-fix + 手工清偿 + per-file-ignores 豁免）；pre-commit 加强 + AGENTS.md §六.6 Lint 门禁；`runtime_python/` 取消跟踪（5283 文件）；price-lag 五件套（mark 新鲜度 helper / 600s 丢弃 WS 残值 / WS 断开清缓存 / stale 阈值对齐 15s / 守卫单测）。

### 验证记录（2026-09-23）

- `pytest tests/ -q`：**2200 passed, 4 skipped, 0 failed**；`ruff check app/ tests/ scripts/`：All checks passed。
- `verify_pages.py`：冷启动 11/11、SPA 切换 10/10，0 pageerror；`stress_test.py`：策略页 2 PASS（全量偶发 LOADING_STUCK 单页重跑通过）。

## V2.3 内部验收记录（2026-08-31，历史包）

> 本节保留 08-31 内部 hygiene 验证包的原始记录（见 `dist/` 下 ZIP 与 `.verification.json`）。它在当时不是正式版，应用版本为 `1.8.1`；当前源码版本见本文开头。

- 发布卫生补验：2013 passed、4 既有 skip、0 warnings；11/11 冷启动、10/10 SPA、8/8 压力通过。指南 `[hidden]` 恢复真实隐藏语义；FAB 三页三视口操作链替换旧 Knowledge skip。
- 增加 `pytest --acceptance` 后端预检与禁止缺后端 skip 的守卫；修复六个测试脚本入口导入、旧 Pydantic/JWT 测试警告和手册测试的固定字符窗口。本轮修复文件 Ruff 为 0，项目遗留降至 221；第三方源码未改。
- 筹码结构无数据极端风险、legacy 权限与 freshness 的消费链已审计，业务语义留待专项修复。Hygiene 便携包单独校验，不覆盖原包；人工敏感副本清理状态见交付记录。

- UI 发布版本 V2.3 与应用运行版本 1.8.1 分开记录；不改变后端接口或市场计算。
- 保留 P1 四页及 P2 Operator Core：Command Palette、Inspector pin/resize、URL selection recovery 与浮层协调。
- H0 改为 HTML/静态子模块协商缓存，旧版首次升级需 Ctrl+Shift+R；命令错误保留内部 cause，控制台仅输出脱敏诊断。
- H0–H4 与最终同版软件门禁通过：1986 passed、6 既有 skip、5 warnings；11 个冷启动路由、10 个 SPA 页面及 8 个压力场景通过，详见迁移验收记录。
- Structure 统一 click/PointerEvent 的 CSS 像素坐标，避免打开 Inspector 后静止鼠标误切 preview；静态图表 surface 不再继承卡片 hover 上浮。
- 未落库标记价沿用既有临时报价 `mark_id=0` 标识，修复响应序列化 500；不新增 DTO、数据库写入或 provider 请求。
- 压力测试覆盖同上下文刷新忙碌态，六页及 Strategy 使用确定性真实字段 fixture；包的独立验证结果由 ZIP SHA-256 绑定的外部验收记录提供。
- 内部便携包包含 Python、依赖及授权的原样 `.env`，未加密；不是公开发行包。

## V2.2 (2026-08-25)

### 波动率研究与影子验证

- 新增 BTC 原生波动率研究层，覆盖 realized volatility、range estimator、经验分位、IV–RV、期限结构、skew、basis、funding、OI 与清算压力等候选族。
- 新增 append-only 波动率观测与版本化研究快照，金额、价格和比率保持 Decimal/numeric，时间戳统一为 UTC，并记录 `event_time`、`available_at`、`calculated_at`、数据质量与缺失原因。
- 研究候选默认使用 `shadow / diagnostic_only / rejected` 状态；未通过时间戳、稳定性和增量价值门禁前，不参与 canonical decision、仓位、杠杆或方向判断。
- 修正将 `BB Width / 90 日均值` 表述为 percentile rank 的语义问题，明确区分均值比率与 rolling empirical percentile。

### 数据抓取、网络与缓存治理

- 统一 direct/proxy 请求路径、代理探测、超时和错误状态，外部 API 不可达时保留 last-known-good 或返回明确的 `source_unavailable / data_insufficient`。
- 补强冷启动预热、后台刷新、防重入、writer queue 与 SQLite 事务边界，避免空结果覆盖有效快照及并发写锁竞争。
- 增加外部市场数据重置与重新抓取工具，支持在不保留旧行情缓存的情况下重新验证数据链路。

### 首次加载与动效衔接

- 全局 stagger 调整为 28ms 间隔、最多 6 个相位；真实内容从较高透明度和 3px 位移开始衔接，避免 skeleton 替换时闪白。
- skeleton shimmer 使用基于全局时钟的负相位，蜡烛、文本条和事件行首次出现即形成完整错峰波形。
- 技术指标、形态结构、市场事件、BTC 衍生品、A股 ETF 与黄金配置页均在异步数据真正落地后执行一次性 reveal。
- 黄金配置页新增醒目的“正在接入黄金配置数据”加载面板，BTC 衍生品等待 Chart.js 绘制完成后入场，ETF 曲线与业务内容分别衔接且后续交互不重放整页动画。
- `prefers-reduced-motion` 下直接呈现稳定终态，并清理临时动画状态与合成层。

### 分发与验证

- V2.2 内部分发包包含内置 Python 运行环境、依赖和当前 `.env` 配置；运行数据库、日志、缓存、测试截图及 Git 元数据不进入压缩包。
- 全量验证结果：`1793 passed, 6 skipped`；Playwright 冷启动 11/11、SPA 切换 10/10，console error 与 pageerror 均为 0。
- 动效专项检查无失败；保留 4 项历史硬编码时长警告，未影响本次页面交接。

### 安全提示

- V2.2 压缩包包含密钥和代理配置，只允许通过可信渠道发送给授权同事，不得上传至公开仓库或公开共享链接。

## Unreleased (2026-07-30)

### 全站自定义 Dropdown 统一

- **前端**: 新建 `app/static/ui/dropdown.js`,导出 `mountDropdown(root, options) -> { setValue, destroy, refresh }`,替换全站 6 个页面 21 处原生 `<select>`(analysis × 2、structure × 5、knowledge × 4、btc-derivatives × 8、ashare-etf × 1、market-events × 1)
- **设计**: 控件主体 40px / 圆角 12 / 冷白半透明;弹层 item 44px;Click 展开 + Click 选中(零误触);固定 280px max-height + 8px fade-out;视觉态用现有 token,内嵌 SVG icon,不引入新颜色,不引入 backdrop-filter
- **键盘**: Tab 焦点(3px 青绿 focus-ring)/ Enter|Space|↓ 展开 / ↑↓ Home End 移动焦点 / Enter 选中 / Esc 关闭 / Type-ahead 输入字母跳转(前缀优先,短 buffer 退化为 substring 匹配,适配中英混合 label)
- **a11y**: ARIA listbox / role=option / aria-selected / aria-haspopup / aria-expanded / aria-controls
- **样式**: 新增 `.dropdown-*` 命名空间;沿用现有 :root token,不引入新颜色;不放 backdrop-filter;z-index 1000
- **btc-derivatives 表单兼容**: chart toolbar + hedge form 各放 hidden `<input type="hidden" name="...">`,dropdown onChange 写入 hidden,FormData 读取不变(避免改动现有 form submit 流程)
- **测试**: 新增 `tests/test_dropdown_component.py`(CSS 契约 5 项 + size 变体 + 颜色 token 约束) + `tests/test_no_native_select_remaining.py`(页面 JS 静态守卫 12 项);Playwright 烟雾测试 3 个文件,覆盖 cold-load + 键盘交互 + Esc 关闭 + Type-ahead
- **验证**: 19 个测试全部 PASS(改动范围 0 fail);Playwright 全 6 页 cold + 1 个交互用例,0 console error / 0 page error;`node --check` 7 个 JS 文件全部通过

## Unreleased (2026-07-29)

### SQLite 冷启动并发与页面超时治理（2026-07-30）

- SQLite 写路径统一进入支持优先级、FIFO、取消安全与同任务重入的单写协调器；锁覆盖写入、flush、commit/rollback 完整事务，PostgreSQL 自动旁路。
- candle upsert 在 SQLite 下按 400 行短事务分批提交，批间释放 writer slot，允许交互刷新优先插队；复合幂等键保证失败后可安全重试。
- precompute 在 SQLite 下强制单并发，启动预热按 BTC、ETH、HYPE、BNB、OKB 串行入队并等待完成；周期扫描增加启动宽限、积压退让及近过期过滤。
- Workbench 六周期依赖在 SQLite 下串行读取，PostgreSQL 保持并发 3；纯读 session 退出时 rollback/close，readiness 使用 1 秒内部 deadline。
- `stale_revalidating` 且存在 last-known-good 时立即渲染旧快照并后台刷新；只有 `queued/running` 冷启动壳同步展示进度，避免页面等待刷新任务超时。
- 健康检查新增兼容性的 SQLite writer 队列诊断；业务 API 契约、旧 Workbench/缓存接口和独立 `refresh_jobs.sqlite3` 保持不变。
- 验证：`1363 passed, 7 skipped`；Playwright 11/11 冷启动、10/10 SPA 切换通过；改动范围 Ruff、Python 编译及改动 JS 语法检查通过。

### AI 策略 Workbench 冷启动闭环

- `StrategyWorkbenchRead` 升级至 `3.0.0`，新增 `build_state`、`system_availability`、`last_known_good`、`progress` 与 `source_manifest_hash`。构建中不再伪造方向、市场风险或 `0.00` 价格。
- 冷缓存 `GET /api/v1/strategy/workbench` 现在直接创建带 instrument dedupe key 的 targeted refresh job；相同资产并发请求复用同一任务。
- 新增 `StrategyWorkbenchBuildCoordinator`：检查六周期依赖、使用独立 session 与并发上限 3、合成 canonical decision、应用供给门禁并原子发布 Workbench。
- 过期缓存保留完整 last-known-good，返回 `stale_revalidating` 并收紧新增仓位权限；不再用空 `DATA_BLOCKED` 内容覆盖旧分析。
- `RefreshReceipt` 增加 phase、进度、message 与 error code；前端共享 `waitForRefreshJob()` 会自动轮询、成功后 bypass 客户端缓存重读，面板关闭时通过 AbortController 中断。
- 策略统一加载器改为只读领域快照；缺少依赖时返回 dependency gap，不再在请求合成阶段同步执行六次 uncached rebuild。

### HYPE 供给事件与解锁风险

- 新增通用 `supply_events` 模块，包含 contracts、Tokenomist/Hyperliquid providers、reconciler、snapshot builder、risk engine 与 history study。
- 供给状态固定为 `SCHEDULED / COMMITTED / CLAIMED / UNSTAKING / SELLABLE / ABSORBED / EXPIRED`，计划量、承诺量、实际领取、解质押、可售量和已吸收量分别记录。
- 只有可售供给、交易所或做市商流入、主动卖压、衍生品多头拥挤及结构破位同时成立，供给证据才允许贡献 `BEARISH`；计划或单纯领取保持 `NEUTRAL`。
- 供给门禁只允许收紧仓位、杠杆及交易权限，不能放宽 canonical decision，也不能仅凭计划解锁生成做空方向。
- 新增 `/api/v1/supply-events/snapshot`、`calendar`、`history-study` 与 `refresh`。缺少 Tokenomist/Nansen Key 或 verified 地址时返回明确 `source_unavailable`，不生成模拟事实。
- 历史研究按事件锚点输出 T-7 至 T+30 的描述性窗口；样本不足时固定为 `insufficient_sample`，不输出概率。

### 数据模型、SQLite 与前端

- Migration `0013_hype_supply_events` 新增 append-only domain snapshot、供给事件快照及未来日历节点；金额和数量使用 Numeric/Decimal，时间统一 UTC。
- 新增进程内单写协调器。page cache、领域快照、策略审计和黄金 OI 的写锁覆盖完整 commit/rollback 边界，避免“锁只包 flush、commit 已出锁”的伪串行。
- AI 详情页在执行计划后增加“供给事件与解锁风险”卡；市场作战图增加 `supply_event_regime` 第六维。
- Crypto 市场事件页增加未来供给日历、节点类型筛选和明确空态。
- 策略 SPA 冷启动使用可识别的 warming shell，避免通用 loading class 让页面实例检查误判为未完成。

### 验证

- Alembic 隔离升级和运行库版本均为 `0013_hype_supply_events`。
- 全量 pytest：`1349 passed, 7 skipped`。
- 完整 Playwright：11/11 冷启动、10/10 SPA 切换通过，HTTP、console error 与 pageerror 均为 0。
- Hyperliquid direct/proxy 均返回 200；Tokenomist 无 Key 时 direct/proxy 均明确返回 401。
- 最新验证日志中 `database is locked=0`、`PendingRollback=0`。
- 参考审计脚本结果：0 个 P0、0 个 P1。

### 已知限制

- 当前未配置 Tokenomist/Nansen 凭据，也没有 verified HYPE 地址，因此生产结果使用真实适配器的明确降级路径；不会猜测地址或伪造解锁事实。
- 当前供给事件历史样本不足，不自动晋级研究阈值。
- 仓库全量 Ruff 仍有历史遗留问题；本次改动范围 Ruff 已全部通过。

## v1.8.1 (2026-07-28)

### 通道多边形左边缘扩展到历史 pivot

- **后端**：`app/services/structure/classic.py` 的 `detect_channels` 改为贪心扩展历史 pivot 窗口：在已有 4 个最新 pivot 的拟合基础上，向左逐一加入更老的 pivot 并重做线性回归，只要上下边界的 mean error 都仍在 `tol * 2.0` 之内就保留。`left_idx = min(hs[0].index, ls[0].index)` 现在反映真实通道起点，而不是固定截断到第 4 根 pivot。
- **测试**：`tests/test_classic_pattern_detection.py::test_channel_polygon_left_edge_includes_older_pivots_in_tolerance` 用 10 根 pivot 的水平通道验证 `region.points[0].index ≤ 12`，而旧逻辑会落在 56 附近。
- **验证**：`tests/test_classic_pattern_detection.py` 9 passed、`tests/test_structure*.py` 27 passed。

### 保护规划表单现价输入 step='any'

- **前端**：`app/static/pages/btc_derivatives.js` 在 `<input name="spot_price">` 上增加 `step="any"`。`hedge_context.spot_price` 是浮点数（如 65226.17），HTML5 `<input type="number">` 默认 step=1 会触发"请输入有效值。两个最接近的有效值分别为 N 和 M"原生校验提示，让用户误以为系统导入的现价是错误的。
- **测试**：`tests/test_btc_hedge_form_input_step.py` 静态守卫：`name="spot_price"` 输入必须包含 `step="any"`。
- **验证**：`tests/test_btc_derivatives_*` 29 passed。

### 期限矩阵 wall cell 视觉权重分层

- **前端**：`app/static/styles.css` 新增 `.btc-wall-cell` 基础样式 + `.is-effective` / `.is-insufficient` 两个变体。有效墙（`$60,000` 等）字号 16px / ink 色 / 青绿 border-top / 单点·集群百分比用 accent 色；未形成有效墙字号 13px / muted 色 / dashed border / 整体 opacity 0.86，显著弱化。
- **测试**：`tests/test_btc_maturity_wall_visual_weight.py` 静态守卫 3 个：两类选择器都存在、`<b>` 字号差 ≥ 2px、insufficient 必须有 opacity / dashed / muted 之一。
- **验证**：`tests/test_btc_derivatives_*` 31 passed。

### 关键行权价迁移图叠加标准到期日 marker

- **前端**：`app/static/ui/charts.js` 新增 `expiryAnchors` Chart.js 插件；`key_levels_history` 图表配置注入每个标准到期日（4D / 32D / 60D / 151D / 242D / 333D 等）的 marker：垂直虚线 + 3 个圆点（PUT WALL / MAX PAIN / CALL WALL）。让用户在一张图上同时看到 180D 历史 + 期限矩阵 6 行快照。
- **前端**：`app/static/pages/btc_derivatives.js` 新增 `buildMaturityExpiryAnchors(labels)`，从 `dashboard.options.maturity_ladder` 派生 anchor 列表，按 chart x 轴格式（epoch ms / ISO）自适应转换到期日。
- **后端**：`app/services/btc_derivatives/chart_builder.py` 把 `key_levels_history` 的 `span: 6` 改为 `span: 12`，使其在期权结构段单独占满整行，避免和 `options_risk_premium_history` 挤在同一半。
- **测试**：`tests/test_btc_derivatives_chart_expiry_anchors.py` 静态守卫 3 个：插件存在、`maturity_ladder` 被读、`key_levels_history` 配置使用 overlay。
- **验证**：`tests/test_btc_derivatives_*` 38 passed。

### BTC 衍生品证据大卡片 4×2 统一网格

- **前端**：`app/static/pages/btc_derivatives.js` 把"衍生品状态"4 张子项和"推理"4 张子项合并到同一个 `.btc-evidence-grid`（4 列 × 2 行，`grid-auto-rows: 1fr`），共享 `.btc-evidence-tile` 容器，消除原本两行之间的大段空白。
- **设计**：删除原 `.btc-decision-card` 旧包装；衍生品状态子项现在使用与推理子项完全一致的容器与 chip（kind chip + 置信度 chip + 标题 + 影响），并通过新增的 `judgementTone()` 把 `stateLabel` 映射到 bull/bear/neutral 配色。
- **测试**：`tests/test_btc_evidence_grid_unified.py` 静态守卫 4 个：使用统一网格、衍生品子项使用 `.btc-evidence-tile`、CSS 包含 `grid-auto-rows: 1fr` + `repeat(4`、CSS 定义 `.btc-evidence-tile`。
- **验证**：Playwright 实测 8 张子卡等高 304.3px，证据层高度从 ~1100px 降到 750px（-32%），0 console error / 0 page error。

### 结构图"已确认"chip 方向色

- **前端**：`app/static/pages/structure.js` 新增 `chipToneForDirection()` 工具函数，把系统方向（`bullish` / `weak_bullish` / `bearish` / `weak_bearish` / 其它）映射到现有 `.chip-bullish` / `.chip-bearish` / `.chip-neutral` CSS class。右侧 system 卡片（摆动结构 / 经典图形 / 成交量·市场轮廓）标题区"已确认"chip 改为随方向着色。
- **测试**：`tests/test_structure_status_chip_tone.py` 静态守卫 3 个：函数存在、映射规则正确、system 卡片调用点使用派生 class。
- **验证**：`tests/test_structure*.py` 全量 40 passed。

### 形态结构图表延伸到最新 K 线

- **前端**：`app/static/pages/structure.js` 的 `shouldExtendToLatest` 新增 `pattern_region` 与 `region` 角色；`extendOverlayToLatestCandle` 新增 polygon 右角延伸分支，把经典形态矩形 / 通道 / 三角形 / 楔形的多边形右边缘从形态确认时刻拉到最新 K 线 X。
- **前端**：摆动骨架（zigzag / backbone / live_leg）末端 dot 改为锚定到最新 K 线的 high / low，按"与上一个 dot 距离更近"挑选，使蓝色折线在右侧收束到一个明显的活动 dot，而不是留下一段空白 trendline 外推。
- **测试**：新增 `tests/test_structure_overlay_extension.py`，4 个静态断言：region 必须延伸、swing_zigzag 必须延伸、pattern_path 不能延伸、polygon 右角必须移动到 latestX。
- **验证**：`tests/test_structure*.py` 全量 45 passed；Playwright 后端无快照时无法截屏验证视觉，依赖源码 + 静态测试作为回归门禁。

### BTC 衍生品页证据/保护规划上下两层重设计

- **前端**：把“指标状态与多空证据”与“网格与现货保护规划”从并排改为上下两层（`btc-layout-row--evidence` 与 `btc-layout-row--protection` 各自独占一行），4 张证据子卡改为 `repeat(auto-fit, minmax(220px, 1fr))` + `grid-auto-rows: 1fr` 等高排版。
- **设计**：新增 `.btc-confidence-chip` 三档配色（高/中/低）与 `.btc-tone-chip`（bullish/bearish/neutral）；保护规划表单拆 3 段（标的 / 网格区间 / 风控参数）使用 fieldset + legend；按钮带 SVG 箭头，提示文字置于按钮下方。
- **修复**：删除原 `btc-hedge-result` 容器在无数据时输出的小字溢出（`min-height: 220px` 配合右浮小字）改为上下排版与表单同列。
- **测试**：`tests/test_btc_derivatives_frontend_static.py` 更新 CSS class 引用 `.btc-hedge-grid` → `.btc-hedge-form` / `.btc-hedge-section`。
- **验证**：Playwright 实测 4 张证据子卡等高 221.2px、3 段 fieldset、8 个字段、按钮 + 提示文字、0 console error / 0 page error。

### 市场状态卡冷静专业化

- **前端**：技术指标页 `.status-mode-badge` 重新设计，从大面积琥珀色警告框改为冷白半透明、三段式（`.regime-icon` / `.regime-info` / `.regime-action`）的冷静专业风格。左侧 36px 圆角方形图标使用内嵌 SVG（range: 趋势柱线 / transition: 折线）+ 青绿色调；中部眉题 `市场状态 · RANGE|TRANSITION` + 主结论；右侧圆角幽灵按钮，内嵌 SVG 箭头替代文本字符 `→`，hover 时箭头右移。
- **设计**：删除 emoji 风格不一致（📊 / ⚡），统一 SVG；删除文本下划线和黄色警告色；保留 RANGE / TRANSITION 模式结构，仅通过图标和强调色区分。
- **响应式**：720px 以下允许操作按钮换行到下一行并右对齐。
- **测试**：`tests/test_analysis_mode_badge.py` 新增 `test_mode_badge_markup_has_no_emoji_or_text_arrow` 静态断言，约束新结构。
- **验证**：Playwright 实测 cold-load 0 错误、状态卡 bbox `{w:1368, h:64}`、hover 态箭头右移生效。

## v1.8.0 (2026-07-23)

### 知识百科 chip 压缩

- **前端**：术语卡"出现在 X 个页面"的多 chip 簇改为单行 `i N 页可用 ▾` 触发器 + hover/focus 弹出 popover（每页 + 一句话用途）。`app/static/pages/knowledge.js` 的 `renderPageRefsBadge()` 重写；CSS-only 交互；新增 `KNOWLEDGE_PAGE_NOTE` 映射。`app/static/styles.css` 新增 `.knowledge-page-refs*` 块。
- **测试**：`tests/test_knowledge_catalog.py` 新增 3 个静态断言（compact trigger、无 SPA 链接泄漏、per-page notes）。
- **验证**：`python tests/verify_pages.py` 11/11 cold-load + 10/10 SPA switch 通过，0 console/page errors。

### 版本号统一

- **架构**：以 `app/__version__ = "1.8.0"` 为单一来源；`config.py` / `paths.py` 改为 import 而非硬编码；`pyproject.toml` 作为 packaging release authority，由 `tests/test_version_consistency.py` 钉住与 `app.__version__` 一致。
- **文档**：`.env.example` / `README.md` / `CHANGELOG.md` 全部对齐到 1.8.0。

## v1.7.1 (2026-07-07)

### 黄金配置页 V2 升级

- **多空标签**：核心/派生指标卡右上角标签从"可用/偏低"改为 5 档多空判断（强势看多 / 看多 / 中性 / 看空 / 强势看空）。新增 `_bias_for_indicator()` 后端函数 + 5 档 CSS 类。
- **宏观指标**：新增 4 个核心宏观卡（real_yield_10y / DXY / CPI YoY / VIX）。每个卡显示多空标签 + bias_reason + 数据源。后端新增 `_gold_macro_snapshot()` 函数实现黄金视角的多空判断（含 CPI 二维表 / VIX 流动性冲击例外 / DXY 危机例外）。
- **设计语言**：页面从 4 段并列升级到 9 段递进（Hero 决策 → 4 宏观 → 7 模块 → 图表 → XAUT/黄金坑 → 执行 → 核心/派生指标 → 数据治理）。新增 `.gold-bottom-group` 二级容器（沿用 BTC bottom-group 模式）与 `.gold-decision-card[data-tone]` 4 色状态。

### 后端

- `app/services/gold_dca_dip.py`: `_indicator_card()` 新增 `bias` 字段；新增 `_bias_for_indicator()` 函数
- `app/services/gold_macro_adapter.py`: 新增 `_gold_macro_snapshot()` 函数
- `app/services/gold_allocation_engine.py`: `AllocationPlan` 新增 `macro_payload` 字段；`to_dict()` 暴露 `gold_macro_snapshot`
- `app/schemas/gold_allocation.py`: `GoldAllocationPlanResponse` 新增 `gold_macro_snapshot` 字段

### 前端

- `app/static/pages/gold_allocation.js`: 9 段递进重写（hero / decision / macro / modules / charts / xaut / execution / indicators / governance）；新增 `biasLabel` / `renderMacroStrip` / `renderMacroCard` / `renderDecisionGrid` / `renderModuleSection` / `renderChartSection` / `renderGovernanceSection` / `renderModuleCard` 函数；`loadExecutionPlan` 拉取 `/gold/allocation`
- `app/static/styles.css`: 新增 ~122 行 CSS（7 个多空 chip + 二级容器 + 4 宏观卡 + 流动性冲击警告）

### 测试

- `tests/test_gold_dca_dip_engine.py`: 新增 6 个 `_bias_for_indicator` 测试
- `tests/test_gold_macro_adapter.py`: 新建文件，6 个 `_gold_macro_snapshot` 测试
- `tests/test_gold_allocation_engine.py`: 新增 1 个 `gold_macro_snapshot` 集成测试
- `tests/test_gold_frontend_static.py`: 新增 7 个 V2 DOM 结构断言

### 已知问题 / Follow-up

- 强档阈值在 spec 文本"lower*0.7 / upper*1.3"对 negative lower 存在语义歧义。Implementer 做了语义化解读（lower≥0 时 *0.7，lower<0 时 *1.3，向 strong 方向延伸 30%）。建议未来 spec 修订时明确化。
- 图表区（5 段）目前是占位卡，真实图表实现可在 v1.7.2 实施。
- `_gold_macro_snapshot` 中 `bias_reason` 中文长字符串与流动性冲击阈值 (25/105/2.0) 硬编码在函数体内。可在未来 Task 提取为常量以减少漂移风险。
