# 05 — INFORMATION OWNERSHIP MATRIX（信息归属矩阵）

- 原则: 每个"信息"必须有一个 Owner（最权威、最深展示页）；其余页面只能是 Reference（摘要级）。归属错误/过深引用才立 Finding；健康重复不立。
- Duplication 分类: HR=Healthy repetition ｜ CR=Contextual repetition ｜ SD=Semantic duplication ｜ FD=Full-detail duplication ｜ CRf=Conflicting representation

| Information | Owner Page | Owner Depth | Reference Pages | Reference Depth | 分类 | 风险/备注 |
|---|---|---|---|---|---|---|
| 标记价格/最新价 | market-analysis（右栏 + 差值明示） | 深（来源+更新钮+差值） | monitoring(topbar)、btc-derivatives、gold、etf | 摘要 | HR | 各页标注来源,健康 |
| 全局方向 | **ai-strategy（15 格周期决策）** | 深 | monitoring（全局摘要格） | 摘要（同周期已发布投影） | CR | 归属正确（P0-QNT-001 后监控只投影）;不一致场景抽屉有悬停解释 |
| 宏观状态/总分 | monitoring（宏观环境卡+明细） | 深 | market-analysis（宏观 chip）、gold（宏观面） | 摘要 | HR | 健康 |
| 墙位/Max Pain | btc-derivatives（期限矩阵） | 深（有效期分层） | ai-strategy 抽屉（衍生品证据,非 BTC 标「代理上下文」） | 摘要级证据 | CR | P0-QNT-001 后代理标注由后端 asset_scope 驱动,归属正确 |
| 证据质量分 | ai-strategy（ranked 卡/抽屉/时间聚焦） | 深（N/100+语义字段） | monitoring | 摘要 | HR | P1-SEM-001 后语义统一 |
| 风险/权限（trade_permission） | ai-strategy（抽屉治理卡） | 深 | monitoring（权限 chip） | 摘要 | CR | 健康 |
| 新鲜度/stale | 各页自带（数据就绪 chip、快照时间、缓存标注） | 中 | — | — | CRf? | **口径未统一**（"缓存 · 2 天前" vs "旧快照" vs 快照时间戳,无统一 TTL→措辞映射）→ UI3-COPY-002（P3,Observation 升格候选） |
| 事件流/日历 | market-events / macro-calendar | 深 | monitoring（事件窗口格） | 摘要 | CR | 健康 |
| 对冲方案 | btc-derivatives（保护规划,折叠） | 深 | — | — | — | 无重复 |
| ETF 模拟 | ashare-etf | 深 | — | — | — | 无重复 |
| 审计元数据（来源/时间/质量） | 各页 DATA GOVERNANCE 底栏（governanceLedger 组件统一） | 中 | — | — | HR | 组件已统一 5 处旧拷贝 |
| Alerts（提醒） | **alert-center——实际已不存在**（路由渲染策略页,UI3-NAV-001） | — | 知识库 page_refs 指向 alert-center | — | **FD/断链** | **归属断裂**: 信息 Owner 缺位,引用页悬空 |

## 结论

- 归属体系总体健康: 方向/证据质量/风险的 Owner-Reference 分层在 P0-QNT-001 与 P1-SEM-001 后语义一致;治理元数据有统一组件。
- 两个真问题: ①alert-center 归属断裂（UI3-NAV-001）;②新鲜度语言无全站口径（UI3-COPY-002）。
- 未发现 FD 级完整重复（除 NAV-001 的路由错挂外）。
