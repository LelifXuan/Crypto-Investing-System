# 04 — STATE COVERAGE MATRIX（状态覆盖矩阵）

- 证据: 运行态截图 + metrics.json；本轮环境为隔离实例（WORKER_PROFILE=none + 精简库 169 快照），无法真实复现的状态如实标注。
- 图例: ✅OBSERVED（本轮取证）｜⚠️PARTIAL（部分观察）｜❌NOT OBSERVED｜⏳WAITING_FOR_REAL_FULL_STATE

| Page / Module | Cold start | Loading | Normal | Full/High-density | Empty | Partial | Stale | Degraded | Error |
|---|---|---|---|---|---|---|---|---|---|
| monitoring topbar/KPI | ✅O(700ms 截图: 已出壳) | ✅O(快,无骨架残留) | ✅O | ✅O(68 卡) | n/a | ✅O(技术指标 0 项/宏观事件 0 项 = 缺数据态) | ⚠️P(缓存标注存在,未逐卡验) | ✅O(数据源"使用缓存"琥珀点) | ❌ |
| monitoring 全局摘要 | 同上 | — | ✅O | ✅O | n/a | ✅O(5/6 格占位态) | — | ✅O(数据不足格) | ❌ |
| monitoring 宏观明细 | — | — | ✅O(全收起) | ❌(未展开取证) | n/a | — | — | — | ❌ |
| ai-strategy 矩阵 | ✅O | ✅O(15 格"数据更新中") | ❌(无合格机会,**populated 态 NOT OBSERVED**) | ❌ | ✅O(ranked 空态) | ✅O | ✅O(顶条"下方为上次快照，暂不作为交易信号") | ✅O | ❌ |
| ai-strategy 抽屉 | — | — | ❌NOT OBSERVED(无可点格) | ❌ | — | — | — | — | — |
| market-analysis | ❌(首访即正常) | ⚠️P(骨架类名存在但 700ms 内已过) | ✅O(29 卡+6 图) | ✅O(3242px 长页无溢出) | n/a | ✅O(标记价格栏缺 live 时降级) | ⚠️P | ✅O | ❌ |
| market-structure | ❌ | ⚠️P | ✅O | ✅O(3 视口) | n/a | — | — | — | ❌ |
| market-events | ✅O | ✅O | ⚠️P(薄数据) | ⏳WAITING_FOR_REAL_FULL_STATE（**U6 仍未闭环**） | ✅O(诚实空态) | ✅O | — | ⚠️P(翻译降级未触发) | ❌ |
| macro-calendar | ✅O | — | ⚠️P(薄数据) | ⏳WAITING_FOR_REAL_FULL_STATE | ✅O(空态卡,已偿 U 项) | — | — | — | ❌ |
| btc-derivatives | ✅O(首载仅摘要卡,4.6s 后仍 waiting→UI3-PERF-001) | ✅O(warming shell) | ✅O(二次载入 11 卡) | ✅O(1920 下 4161px 满载: 期限矩阵 6×11 真实墙位数据,无溢出/无破版) | ✅O(资金费率压力"暂无可靠数据") | ✅O(墙位 insufficient 态) | ✅O(快照时间底栏) | ✅O | ❌ |
| ashare-etf | ✅O | ✅O | ⚠️P(缺历史 JSON→待态卡) | ⏳WAITING_FOR_REAL_FULL_STATE | ✅O(待态卡,不假零——已偿 U 项生效) | ✅O | — | ✅O | ❌ |
| gold-allocation | ✅O | ✅O | ✅O(26 卡) | ✅O | n/a | ✅O | ⚠️P | ✅O | ❌ |
| knowledge-base | ✅O | ✅O | ✅O(587 元素全量渲染) | ✅O | ✅O(搜索空态) | n/a | n/a | n/a | ❌ |
| alert-center | ✅O(实为策略页,UI3-NAV-001) | — | — | — | — | — | — | — | — |

## 关键检查项结论（§12 清单）

- loading → 0: 未发现（各页有骨架/warming 语义;监控 700ms 已过骨架期,精确骨架观感 NOT OBSERVED）。
- missing → 0: **发现系统性案例**——监控 topbar「技术指标 0 项/宏观事件 0 项」在缺数据时呈现为事实计数（并入 UI3-STATE-001 系统面）;BTC 期权分支有 DATA_INSUFFICIENT 守卫而期货分支没有。
- stale 仍像实时: 未发现（策略页顶条明示"暂不作为交易信号";衍生品底栏有快照时间）。
- error 显旧数据无说明: ❌NOT OBSERVED（本轮无注入错误手段,未伪造）。
- empty 与 unavailable 混淆: 未发现（策略页"无机会"与"数据更新中"有明确区分,脚注解释判定依据可点开）。
- no opportunity 与 missing data 混淆: 未发现（矩阵格两态分立）。
- full state 溢出/破版/极端数值 CLS: 未发现（全 24 个 页面×视口 组合 horizontalOverflow=false;衍生品满载 4161px 结构完整）。
