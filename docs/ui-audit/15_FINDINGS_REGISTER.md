# 15 — FINDINGS REGISTER（发现登记）

- 过滤: 每条已过 §29 误报过滤（8 问）与 §30 过度设计过滤;同根因已按 §31 合并。
- 证据缩写: 截图=audit-artifacts/*.png ｜ 指标=audit-artifacts/metrics.json ｜ 源码=文件:行

| ID | Severity | Confidence | Category | Page | Summary | Evidence | User Impact | Recommended Direction |
|---|---|---|---|---|---|---|---|---|
| UI3-STATE-001 | **P1** | Confirmed | STATE TRUTHFULNESS | btc-derivatives + monitoring(系统) | 数据缺失被呈现为中性分析结论/事实计数：期货分支无 DATA_INSUFFICIENT 守卫（输出「尚未形成同向共振，方向敞口不宜上调」），期权分支有（「不能将缺失数据解释为方向平衡」）；监控 topbar 缺数据时显示「技术指标 0 项/宏观事件 0 项」事实态 | 源码 app/services/btc_derivatives/market_state_engine.py:414-415 vs :437-443；截图 btc-derivatives/1920-normal.png（结论行+「暂无可靠数据」框并存）；metrics monitoring topbar | 用户把"没有数据"读成"分析过、结论中性/计数为零"，直接扭曲风险与状态理解（L1 层） | 期货分支对齐期权分支：数据不足时输出显式「数据不足」文案与 neutral-unknown tone；topbar 计数缺数据时显示「—」或「未接入」而非 0；补守卫测试钉住两处 |
| UI3-STATE-003 | P2 | Confirmed | STATE / LAYOUT | ai-strategy | ranked 列零合格机会（门禁严格的常态态）时右半屏 ~1100×900px 死白 | 截图 ai-strategy/2560-normal.png；metrics h=1440/cards=3 | 核心决策页常态下观感"半空"，与高密度终端定位冲突；用户误以为页面未加载完 | 空态设计：right rail 给出空态语义内容（如"门禁条件摘要/最近被挡原因分布/刷新引导"）或收窄为摘要栏；保持诚实，不放假数据 |
| UI3-NAV-001 | P2 | Confirmed | NAVIGATION / OWNERSHIP | /alerts-page（legacy） | 路由把 title 与 page_id 均传 ai-strategy——/alerts-page 实际渲染策略页；alerts UI（pages/alerts.js）无任何路由可达；知识库多条 page_refs 指向 alert-center 悬空；verify_pages 的 alert-center 检查实际在测策略页（门禁失真） | 源码 app/web/router.py:99-102；metrics alert-center h1="AI 策略"；knowledge.js page_refs | 直接访问旧链接得到错页；提醒功能事实性缺位且测试掩盖 | 三选一：恢复路由挂载 alerts 页 / 移除路由并同步 verify_pages 与知识库 page_refs / 重定向到替代面；配套守卫防回归 |
| UI3-HIER-001 | P2 | Confirmed | HIERARCHY | monitoring | 全局市场摘要 6 格等大等权：5/6 为占位态（数据不足/待确认/中性）时与唯一有结论的宏观格平权；topbar 6 KPI 同字号同权 | 截图 monitoring/2560-normal.png；3 秒扫视测试：方向状态无法 3 秒判定 | "所有内容都重要=没有内容重要"；第一眼抓不到全局结论 | 有结论格升权（色带/边框/主数字），占位格降权（灰化/紧凑行）；KPI 条区分"结论 KPI"与"覆盖度 KPI"两档 |
| UI3-SEM-001 | P2 | Confirmed | SEMANTIC CLARITY | market-analysis | 9 信号卡 hero 数值量纲混杂：EMA 价格 80,187.49 / ADF 三元组 / 分数 58.82 / OBV 原始值 -27,241,566,433 / BOLL 百分比；同一网格无法横向扫视比较；大数无亿/万量级格式化（U2 同类） | 截图 market-analysis/2560-normal.png；源码信号卡渲染 | 每张卡需读注释才能懂数字；OBV 十四位原始数不可读 | 统一"hero=该卡核心度量"规范：分数类卡显分数，价格类卡显判定短语为主；全站大数量级格式化（复用 U2 integer/亿万分支） |
| UI3-PERF-001 | P2 | Confirmed | PERCEIVED PERFORMANCE | btc-derivatives | 冷缓存 warming 期长且无进度语言：首载 4.6s 后仅摘要卡（1440px），复载 11 卡/4161px；对比监控同条件 4.7s 已全渲染 | metrics 同会话两视口对比；截图 2560-normal vs 1920-normal | 用户无法区分"后台在算"与"页面坏了"；两次访问状态落差大 | warming shell 加阶段/进度语义（复用监控 U5 占位模式与 precompute 任务状态组件）；至少给出"正在重建衍生品快照（约需 N 秒）" |
| UI3-COPY-001 | P3 | Confirmed | COPY / WAITING STATE | ai-strategy | 15 格全「数据更新中」时无 per-cell 进度/代际/ ETA；顶部提示"下方为上次快照"与全更新中并存易生歧义 | 截图 ai-strategy/2560-normal.png | 等待期核心问题"还要多久/现在到哪步"无答案 | 等待态接入 precompute 任务状态（已有 core/precompute.js 轮询组件）：格内显示阶段点或最后计算时间 |
| UI3-COPY-002 | P3 | Confirmed | COPY / CONSISTENCY | 全站 | 新鲜度四种表达无统一口径：「使用缓存」/「缓存 · 2 天前」/「下方为上次快照…」/快照 ISO 时间戳 | 06 §2 汇总；各页截图 | 同一事实（数据旧）不同页不同话，用户需学四套语言 | 制定 TTL→措辞映射表入手册 §7；统一走单一 freshness-label helper |
| UI3-JOUR-001 | P3 | Confirmed | CROSS-PAGE JOURNEY | monitoring→strategy | 监控「等待后台更新后给出全局方向」为死胡同文案：无指向策略页引导；摘要格不标注"来自哪个周期投影"（Journey C 单侧解释） | journey/*.png；07 审计 | 差异排查被迫跨页自行联想 | 摘要格补周期徽标 + 空态附"查看策略页扫描状态"链接（SPA 内跳） |
| UI3-DEN-001 | P3 | Confirmed | DENSITY | monitoring | 宏观明细 6 个折叠行等高重复，全收起态占 ~600px 且行内零信息（仅标题+展开钮） | 截图 monitoring/2560-normal.png | 页面中段空旷，密度与任务不匹配 | 收起态压缩为单行紧凑条（标题+组分数+迷你条），展开才给完整卡 |
| UI3-DEN-002 | P3 | Confirmed | DENSITY / CHART | btc-derivatives | 期权情绪/保护成本为单快照 2–3 个点，却占 ~400px 高时序图尺寸 | 截图 btc-derivatives/1920-normal.png | 大图小信息，稀释页面密度契约 | 降为紧凑指标行/chip 组，或明确积累历史后再升格为时序图 |

## Observation（记录不动代码）

| ID | 主题 | 备注 |
|---|---|---|
| UI3-OBS-001 | 监控摘要格双层语域并列（宏观语气结论+交易语气 chip） | 首读需理解两层；若 JOUR-001 改造时可顺带评估 |
| UI3-OBS-002 | 策略「数据更新中」格不可点开（脚注已解释「无机会」格可点） | 设计自洽;若加 per-cell 进度可顺带提供"判定依据预览" |
| UI3-OBS-003 | 知识页 DOM 重量（587 card 元素） | 首载 3.1s 尚可;词条扩容时再治理 |
| UI3-OBS-004 | Shell 数据 chip 随页面显示「数据正常/状态未知」跳动 | 页面级证据驱动的正确行为;必要时加 tooltip 说明"本页数据请求"口径 |

## NEEDS RUNTIME VERIFICATION（不冒充已验证）

1. populated 矩阵 → 抽屉全链路（Journey B 核心,含 15 抽屉响应式）——需真实数据实例。
2. U7 全组合对比度矩阵——需批量扫描脚本。
3. 键盘全流程走查——需系统 Tab pass。
4. 新增图表 aria-label 覆盖（周期机会/期限锚点等）。
