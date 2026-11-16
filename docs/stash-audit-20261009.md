# 历史 stash 只读审计 · 2026-10-09

保存对象 `9d3c0595c74b13872f031ce81bf5f9b6c1423413`；对照已提交 HEAD `6192d96b04282d04002a9dca49f60ffdfbc8b961`。未 pop/apply/drop，未改变源码或 Git 引用。

使用逐文件内容相等与三方文本合并试算。结果不等于语义验收；冲突可能已被后续实现替代，不能自动恢复。

| 分类 | 数量 |
|---|---:|
| clean_unapplied_delta | 8 |
| manual_conflict_or_replaced | 14 |
| unapplied_new_file | 6 |
| unapplied_since_base | 6 |

分类含义：clean_unapplied_delta 是可干净三方合并但尚未判断语义的增量；
manual_conflict_or_replaced 是与后续版本冲突或被替代、必须人工判断的项；
unapplied_new_file 是保存的新文件在 HEAD 不存在；unapplied_since_base 是当前文件
仍等于保存时基线、保存的改动未应用。四者都不能直接等同于“应恢复”。

抽查保存的 `test_strategy_published_scan.py` 仍按 timeframe_stack 断言周线/日线/4H 的
方向；当前产品由 opportunity_decisions 与完整交易门槛生成独立机会。该文件必须先
适配现行合同，不能为了消除未恢复数量把旧期望重新导入。

| 文件 | 类型 | 核查结果 |
|---|---|---|
| `.gitignore` | tracked | manual_conflict_or_replaced |
| `docs/design-guidelines.md` | tracked | clean_unapplied_delta |
| `source/app/api/v1/endpoints/monitoring.py` | tracked | manual_conflict_or_replaced |
| `source/app/api/v1/endpoints/strategy.py` | tracked | manual_conflict_or_replaced |
| `source/app/services/monitoring_dashboard.py` | tracked | manual_conflict_or_replaced |
| `source/app/services/strategy_unified/opportunity_scanner.py` | tracked | manual_conflict_or_replaced |
| `source/app/static/core/api.js` | tracked | manual_conflict_or_replaced |
| `source/app/static/core/dom.js` | tracked | clean_unapplied_delta |
| `source/app/static/editorial.css` | tracked | clean_unapplied_delta |
| `source/app/static/main.js` | tracked | clean_unapplied_delta |
| `source/app/static/pages/gold_v5.js` | tracked | manual_conflict_or_replaced |
| `source/app/static/pages/monitoring.js` | tracked | manual_conflict_or_replaced |
| `source/app/static/pages/strategy/index.js` | tracked | manual_conflict_or_replaced |
| `source/app/static/pages/strategy/renderScanMatrix.js` | tracked | manual_conflict_or_replaced |
| `source/app/static/pages/strategy/renderScanRanked.js` | tracked | manual_conflict_or_replaced |
| `source/tests/stress_test.py` | tracked | clean_unapplied_delta |
| `source/tests/test_monitoring_cold_loading.py` | tracked | unapplied_since_base |
| `source/tests/test_page_transition_contract.py` | tracked | unapplied_since_base |
| `source/tests/test_stagger_skeleton_handoff.py` | tracked | unapplied_since_base |
| `source/tests/test_strategy_frontend_static.py` | tracked | manual_conflict_or_replaced |
| `source/tests/test_strategy_market_context_static.py` | tracked | clean_unapplied_delta |
| `source/tests/test_strategy_scan_endpoint_resilience.py` | tracked | manual_conflict_or_replaced |
| `source/tests/test_strategy_unified_api.py` | tracked | unapplied_since_base |
| `source/tests/test_strategy_unified_cache_stale_degraded.py` | tracked | clean_unapplied_delta |
| `source/tests/test_strategy_unified_degraded.py` | tracked | unapplied_since_base |
| `source/tests/test_workbench_browser_contract.py` | tracked | clean_unapplied_delta |
| `source/tests/test_workbench_p1_freeze.py` | tracked | unapplied_since_base |
| `source/tests/verify_pages.py` | tracked | manual_conflict_or_replaced |
| `source/tests/test_live_mark_delivery.py` | untracked | unapplied_new_file |
| `source/tests/test_monitoring_data_delivery.py` | untracked | unapplied_new_file |
| `source/tests/test_monitoring_read_isolation.py` | untracked | unapplied_new_file |
| `source/tests/test_route_responsiveness.py` | untracked | unapplied_new_file |
| `source/tests/test_strategy_published_scan.py` | untracked | unapplied_new_file |
| `source/tests/test_strategy_scan_delivery_browser.py` | untracked | unapplied_new_file |

处理顺序：内容相同项无需恢复；可干净合并项先审查意图与新合同；冲突项逐域人工判断，禁止把旧请求重算路径覆盖现行发布快照读取。未跟踪测试先核对是否已合入并演进。全部有结论前保留原 stash。

## 2026-11-03：六个未跟踪测试的语义核对

| 保存文件 | 现行处理 |
|---|---|
| `test_live_mark_delivery.py` | 旧同步REST路径已演进为后台刷新；`test_live_mark_background_refresh.py` 和 `test_analysis_live_quote_browser.py` 覆盖现行合同。 |
| `test_monitoring_data_delivery.py` | 部分旧UI指标已移除；`test_monitoring_stale_observations.py` 等按现行数据可用性验证，不恢复旧断言。 |
| `test_monitoring_read_isolation.py` | 旧冷宏观503预期已过时；在 `test_monitoring_writer_read_only.py` 恢复核心意图，以真实未提交SQLite写事务验证两个监控接口可读取已发布快照。 |
| `test_route_responsiveness.py` | 离页取消与重入意图已在 `test_gold_navigation_lifecycle_browser.py` 按当前页面生命周期验证。 |
| `test_strategy_published_scan.py` | 旧 `scan_all` 同步重算合同被已发布索引替代；现由 `test_strategy_scan_force_read_only.py` 和 `test_strategy_rule_version_boundary.py` 验证。 |
| `test_strategy_scan_delivery_browser.py` | 旧 `refresh_read=true` 合同已移除；`test_strategy_scan_refresh_browser.py` 覆盖任务跟踪、旧结果、失败和离页取消。 |

当时仅完成这六项语义核对；其余跟踪文件在下方继续核对。原stash及其引用继续保留。

## 2026-11-04：跟踪文件语义核对

对象仍是原stash；逐项比较其相对父提交的意图与当前源码，不执行pop、apply或drop。
涉及当前仍有缺口的条目明确保留为待办，其他条目也不据此断言整个领域没有问题。

| 保存文件 | 现行处理或剩余问题 |
|---|---|
| `.gitignore` | `source/runtime_python/` 已被忽略。 |
| `docs/design-guidelines.md` | 旧方案取消整页过渡，和现行指南的短时路由动效及其测试冲突；不恢复旧方案。旧监控明细不是当前首页。 |
| `source/app/api/v1/endpoints/monitoring.py` | 宏观与监控GET现用只读session并保持可用状态；冷宏观按现行等待合同处理，不机械恢复旧503。 |
| `source/app/api/v1/endpoints/strategy.py` | 统一策略和扫描请求读取已发布结果并排队更新；价格守卫已取消GET写行情，不恢复旧的请求内扫描。 |
| `source/app/services/monitoring_dashboard.py` | 过期技术证据作为历史显示、从当前推理排除；GET不为补齐而同步取源。 |
| `source/app/services/strategy_unified/opportunity_scanner.py` | 紧凑已发布索引、时间水位和过期方向隔离已按新合同实现，旧逐标的读取路径不覆盖。 |
| `source/app/static/core/api.js` | 扫描不缓存客户端旧结果；旧监控 `refreshMacro` 仍是20秒POST超时，而后端批次可达180秒，此处待按异步任务或有界超时重新设计，不能认定已偿清。 |
| `source/app/static/core/dom.js` | reveal已有取消和路由清理；旧方案移除路由动效与现行设计冲突，保留现行合同。 |
| `source/app/static/editorial.css` | 旧选择器针对已退出首页的监控明细；当前首页使用独立布局，不把旧样式施加到新首页。 |
| `source/app/static/main.js` | 旧方案取消退出和整页入场；现行设计保留短时可中断过渡与骨架，继续按现行页面检查。 |
| `source/app/static/pages/gold_v5.js` | 首次请求不阻塞交回控制器；图表、迟到响应和离页按版本及AbortSignal防护；保留现行一次性动效。 |
| `source/app/static/pages/monitoring.js` | 旧组件已退出生产首页但保留兼容测试；旧数据与空宏观保护已实现。手动刷新与先前宏观响应的竞态有独立隔离回归和修复，合入与验收以本轮执行记录为准。 |
| `source/app/static/pages/strategy/index.js` | 页面及请求拥有独立生命周期、轮询代次和离页取消；现行任务回执取代旧盲轮询。 |
| `source/app/static/pages/strategy/renderScanMatrix.js` | 过期方向以“上次”展示并禁用，不作为当前机会。 |
| `source/app/static/pages/strategy/renderScanRanked.js` | 当前空态不再凭机会缺失断言震荡行情，按周期数据及任务状态解释。 |
| `source/tests/stress_test.py` | 固定样本现在必须实际发生目标交互；监控、BTC、策略的操作按现行页面重定义。 |
| `source/tests/test_monitoring_cold_loading.py` | 旧监控视图通过显式保留组件测试；生产首页由 `test_macro_home_browser.py` 验证，旧指标选择器不直接复原。 |
| `source/tests/test_page_transition_contract.py` | 旧测试要求删除现行动效，和现行设计冲突；保留现有路由合同。 |
| `source/tests/test_stagger_skeleton_handoff.py` | 同上，保留现行骨架交接与动效清理验证。 |
| `source/tests/test_strategy_frontend_static.py` | 当前测试针对任务状态、已发布索引、过期和空态，旧断言不覆盖新合同。 |
| `source/tests/test_strategy_market_context_static.py` | 扫描构建与已发布索引已拆开，原测试的force参数改动须随现行对应路径判断，不直接移植。 |
| `source/tests/test_strategy_scan_endpoint_resilience.py` | 当前测试检查强制刷新返回已发布快照并排队；旧的请求内重算断言已过时。 |
| `source/tests/test_strategy_unified_api.py` | 当前价格守卫测试覆盖只读取源和失效行情；统一接口已改为跟踪任务，无旧条件式写session依赖。 |
| `source/tests/test_strategy_unified_cache_stale_degraded.py` | 缺省与旧快照按当前任务和可用性合同验收，不恢复旧依赖覆盖。 |
| `source/tests/test_strategy_unified_degraded.py` | 同上；任务失败及旧结果保留使用现行集成测试。 |
| `source/tests/test_workbench_browser_contract.py` | 旧监控与生产首页分离测试；固定数据按当前组件定义，不恢复已移除的旧指标布局。 |
| `source/tests/test_workbench_p1_freeze.py` | 已按手动刷新独立请求所有者更新静态保护，实际迟到及离页行为另有浏览器回归；最终验收以本轮记录为准。 |
| `source/tests/verify_pages.py` | 合法冷启动可显示带状态的等待壳；当前另以固定样本压力测试强制发生真实交互，不把旧首页选择器当作新首页数据验收。 |

这是一轮意图审计，不是对这些模块所有技术债的关闭证明；仍需解决旧宏观同步超时与
当前清单中的长事务。stash原对象继续保留，后续恢复或删除由实际需求另行决定。
