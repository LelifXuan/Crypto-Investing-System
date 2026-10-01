# 09 — DENSITY AND RHYTHM AUDIT（密度与节奏审计）

- 方法: 截图逐区分类（Dense/Normal/Spacious）+ 页高/卡数客观指标。不自量 padding。

## 逐页密度地图

| 页面 | Dense 区 | Normal 区 | Spacious 区 | 节奏判定 |
|---|---|---|---|---|
| monitoring | topbar KPI 条、宏观六组分数 | 全局摘要、数据源卡 | 页头、宏观总分 hero、宏观明细（折叠） | ✅ 三档清晰;⚠️ 明细全收起态 6 行等高重复占 ~600px,Spacious 变"空旷"（UI3-DEN-001, P3） |
| ai-strategy | 矩阵（15 格） | 页头/脚注 | ranked 空态 ~1100px 死白 | ⚠️ 等待/无机会态下整页 55–70% 空白,与"高密度终端"定位落差大（UI3-STATE-003, P2） |
| market-analysis | 9 信号卡、6 图表等高双列 | 右栏标记价格 | 页头 | ✅ 全页 3242px 密度均匀,是全站节奏最好的页面 |
| market-structure | 图表画布 | 切换器 | 页头 | ✅ |
| btc-derivatives | 期限矩阵 6×11 | 图表区、参数栏 | 总览、折叠区、治理底栏 | ✅ 主结构节奏好;⚠️ 期权情绪/保护成本两张快照点图（2–3 个数据点）占 ~400px 时序图尺寸,密度与内容不匹配（UI3-DEN-002, P3） |
| gold-allocation | 表单/技术区 | 决策区 | 治理底栏 | ✅ |
| ashare-etf | 模拟表单 | 行情卡 | 待态卡 | ✅ |
| knowledge-base | 词条网格（交互后） | hero+搜索 | 词条抽屉 | ✅（DOM 重量另记 PERF-001） |

## 判断（§19 清单）

- 从头到尾一个密度的页面: **无**（每页均有至少两档）。
- Dense 区仍可扫视: ✅（期限矩阵的 effective/insufficient 分层、9 卡等宽网格、矩阵行列结构均支持扫视）。
- Spacious 区形成停顿: ✅（宏观 hero、页头 eyebrow 层级）;❌ 例外=策略 ranked 空态（留白无内容支撑,不是"停顿"是"缺席"）。
- 信息密度与任务重要性匹配: 总体匹配;两处错配即 DEN-001/DEN-002。

## 结论

密度体系成熟（24px 根节奏 gap-only 统一的成果可见）;三个 P3 错配点均属局部修正,不动系统。
