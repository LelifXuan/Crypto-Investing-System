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
