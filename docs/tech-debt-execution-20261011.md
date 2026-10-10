# 技术债执行记录 · 2026-10-11（E9 策略冷读任务跟踪）

基线 `ba8e285`，源码 V2.3.1。本轮只做 E9 一个工程项与一个测试脚本缺陷修复；
不改策略算法、评分口径、发布内容与授权契约。

## E9：/strategy/unified 冷读/发布边界（AGENTS §九）

### 问题（整改前）

- GET `/strategy/unified` 整个请求绑定 `get_db_writer_session`，纯读也占 writer session。
- 冷缓存分支只 `enqueue_hint`（fire-and-forget），回执无 job ID / phase / error——
  「只写 precompute hint 不算完成」（§九.2）。
- `force=true` 在 GET 内同步跑 10-18s 的全量统一策略重算，期间持有 writer session。

### 实现

| 改动 | 内容 |
|---|---|
| `app/services/strategy_unified/price_guard.py`（新） | 实时价格 guard（`_guard_cached_strategy` / `_block_cached_strategy_for_price`）从端点迁至服务层，供读路径与后台 job 共用；端点按原名 re-export，历史导入方不受影响。 |
| `app/services/strategy_unified/rebuild_job.py`（新） | 目标化重建任务：`enqueue_unified_rebuild()` 以稳定 dedupe key `strategy_unified:{instrument}` 入队；job 体在读会话内构建（§九.3），发布走短 writer 会话（锁内仅一次 upsert + commit，§九.4），发布原始构建 payload（与 precompute worker 相同，价格新鲜度由读路径 guard 统一裁决）。 |
| `app/api/v1/endpoints/strategy.py` | `/unified` 改读会话；冷读/stale/force 三分支统一返回带 `refresh_job` 回执；stale 先 LKG（回执附于其后）；force 转后台不再同步重算；移除裸 hint 与价格作废再入队（结构性作废重算同一几何，`test_strategy_unified_read_enqueue_policy` 钉住）。 |
| `app/schemas/strategy_unified.py` | `StrategyUnifiedRead.refresh_job: RefreshReceipt \| None`（OpenAPI 随之更新）。 |
| `app/static/pages/strategy/renderDetailPanel.js` | 有活动回执时轮询 `/refresh-jobs/{job_id}`（AbortController，面板关闭即中断，§九.2 不留孤儿 timer）；job 成功后一次 bypass 重读（快照身份由既有 `expectedSnapshotKey` 机制核对）；`triggerRebuild` 两段化（快回执 → 轮 job → 重读），60s 阻塞超时移除。 |
| `app/static/pages/strategy/adapter.js` + 7 个导入点 | 透传 `refresh_job`；`?v=` 标记从 4 个不一致 tag 统一为 `e9-refresh-job-v1`（顺带消除 adapter.js 的 4 份重复模块实例，纯函数模块无状态，实例统一安全）。 |

重复冷读/强制刷新对同一品种命中同一活动任务（RefreshJobService 稳定 dedupe）；
进程重启后 queued/running 回执标记 failed，前端轮询拿到明确失败而非永久等待。

### 范围决定（如实记录）

- runtime `SingleFlightBuildCoordinator` / hot_path 未接入本端点：活动任务去重由
  RefreshJobService 承担，与 precompute worker 的周期重建靠 writer gate + dedupe key
  协调。hot_path canonical 缓存接线另行立项，不在本轮扩大范围。
- job 不经 precompute worker，直接构建（worker 周期任务照旧）；「真实闭环」以下方
  空库实测为准。

## 附带修复：stress 脚本选择器歧义

首轮验收 `ai-strategy: pending scan -> SPA exit` ERROR：监控摘要等待态渲染第二条
`[data-page-link="ai-strategy"]` 引导链接（UI3-JOUR-001，10-02 批次加入），裸
`.click()` 触发 Playwright strict mode 冲突。verify_pages 截图证实该等待态在压力
阶段之前即存在（headline「关键周期的策略判断尚未齐备」+ 引导链接）——属源库数据
漂移（运行库两天未跑，快照过期→等待态）暴露的**脚本预置缺陷**，与 E9 代码无关；
页面行为本身符合 §九.1「冷缓存不是市场结论」。修复：压力脚本导航点击改限定
`.app-sidebar` 作用域（该页其余场景不受影响）；stress_test.py 触及即格式化（E7）。

## 验证

定向：unified 契约 + job 验收 30 项通过（含新增 `test_strategy_unified_refresh_job.py`
8 项、`test_strategy_detail_job_poll_static.py` 5 项；更新 api/degraded/stale-degraded/
enqueue-policy 四个契约文件）。改动范围 Ruff、format、compileall、JS `node --check` 通过。

终验（最终代码一次通过，`reports/e9-refresh-job-20261011-final/`，本地 Python 3.14）：

| 检查 | 实测 |
|---|---|
| lint/compile/import | precommit_lint、compileall、`import app.main` 通过；64 个 JS `node --check` 通过 |
| 全量 pytest | **2346 passed、3 skipped、0 failed**（592.82s；较上批 +13 = E9 新增测试） |
| Playwright 页面 | **11/11 冷启动、10/10 SPA，0 slow、0 console error、0 pageerror** |
| 压力测试 | **8 场景 8 PASS、0 WARN、0 FAIL**（pending-navigation 233.2ms） |
| 生命周期 | 自有后端 + 精简库（11 品种、184 份发布快照）；进程回收、临时库/wal/shm 删除 |

真实闭环实测（空库自有实例 :8003，`WORKER_PROFILE=none`，已回收）：冷读返回回执 →
轮询 running×5 → **success**（`result_cache_key=strategy_unified:btc-usdt-perp:v3`）→
重读服务已发布快照（`cache_state=fresh`，真实会话发布）；双 force 返回同一 job id。

### 已知限制与下一步

- 全量验证环境的策略快照为 fresh LKG，浏览器流程未实际走到「抽屉轮询真实 job」；
  该路径由静态守卫 + 单测 + 上方空库实测覆盖。
- 云端 CI / Python 3.11 仍未实际运行（沿自上批）。
- 首轮验收报告保留在 `reports/e9-refresh-job-20261011/`（stress ERROR 证据）。

## 文件范围

- 后端：`price_guard.py`（新）、`rebuild_job.py`（新）、`endpoints/strategy.py`、
  `schemas/strategy_unified.py`
- 前端：`pages/strategy/renderDetailPanel.js`、`adapter.js` 及 7 个导入点版本标记
- 测试：`test_strategy_unified_refresh_job.py`（新）、`test_strategy_detail_job_poll_static.py`（新）、
  `test_strategy_unified_api.py`、`test_strategy_unified_degraded.py`、
  `test_strategy_unified_cache_stale_degraded.py`、`test_strategy_unified_read_enqueue_policy.py`、
  `stress_test.py`（选择器歧义 + 格式化）
- 交接：`tech-debt-backlog.md`、本记录、`CHANGELOG.md`

## 下一批

按活动清单顺序：I2 stash 有效增量（`endpoints/strategy.py` 的 stash 改动属旧请求
重算路径，E9 落地后可直接归档；6 个未跟踪测试文件优先核对）→ E5 迁移基线。
