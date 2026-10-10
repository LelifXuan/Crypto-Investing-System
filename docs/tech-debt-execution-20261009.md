# 技术债审查与执行记录 · 2026-10-09

基线 `6192d96`，源码 V2.3.1。先恢复工程门禁与验证隔离，再清偿失效测试；不改正式
策略算法、账户 sizing、历史事实或已有便携包授权契约。

## 实现

| ID | 问题 / 证据 | 本轮实现 |
|---|---|---|
| E1 | workflow 只在 source/.github，根目录没有可被发现的 CI，且缺浏览器门禁。 | 迁至根 CI，source 工作目录，3.11/3.14 quality 与全量 browser-gates，上传证据。遵循 GitHub [工作流位置与目录合同](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)。 |
| E2 | 指定工程政策文件缺失。 | 恢复 engineering-guidelines.md，整理已有约束，不修改 AGENTS。 |
| E3 | 缺 Ruff 返回成功，格式 hook 仅 manual。 | 缺模块返回失败；提交文件 ruff format --check，不重写未触及存量。 |
| E4 | 实例与精简库回收依赖手工操作；空库验证发现 CFTC 写回源码。 | run_verification.py 拒绝占用端口、拥有/回收进程、临时库、禁 worker/warmup、精简快照、小型缓存、失败日志与 summary；CFTC 显式验证缓存根。 |
| E6 | pyproject readme 指向不存在的 source/README.md。 | 补源码包说明并指向根产品文档；verification extra 明确安装 Playwright 与门禁依赖，不强制第三方指标对照库。 |
| T2-legacy | 被删除的 TimeframeSnapshot 导致旧筹码模块整体 skip。 | 替换为现行 facade 合同：proxy 不授合约权限、结构优先、空库/最小 K 线可用性；独立 SQLite 集成测试。 |
| T4 | ETF 测试检查相对 runtime，service 却读 app_paths。 | 检查复用 ashare_etf_history.cache_dir()，与真实读取一致。 |
| E8 | 全量 pytest 的宏观概览用旧 _fred_latest mock，实际 registry 仍访问多源网络，单项耗时数分钟。 | provider latest/history/health 使用确定性样本，额外断言 AsyncClient 没有网络访问；原概览/单位/层级断言保留，4 项定向测试 7.70s 通过。 |

初次空库验证发现 CFTC history 换行被改写；已恢复本轮该文件差异，补缓存隔离并重新
执行最终门禁。既有本地市场缓存不作为代码改动提交。

## 清单整理

- B1/B2、T1、T3、T6、U1–U5 移出活动待办，保留历史清偿记录与回归测试。
- I3/I4 指定遗留路径已不存在，不批量清理其他历史 runtime。
- I2 按现存 09-22 stash 重新登记，不沿用 09-01 已合入结论。
- [stash 只读台账](stash-audit-20261009.md)覆盖 34 个文件；未 apply/pop/drop，14 项三方冲突待语义判断。
- T5 旧“四项”无定位证据，保持 OPEN；U6 不以 fixture 当真实满载。
- O1 从最新报告提取仍在观察的 guide FAB 竞态，保留工具及失败证据。
- U7 补充 [核心 token 对比度基线](contrast-baseline-20261009.md)：18 组中 4 组 tertiary 小字组合低于 4.5:1，升为 P2；下一批定位实际组件后调整，不以根 token 试算冒充组件已验收。
- 产品缺口另行管理；E5/I1 需专门迁移验收，不操作 4.5GiB 运行库。
- 政策对照新增 E9：当前 unified 冷读只有 hint，force 在 GET 同步构建；已存在的 runtime hot_path 尚未接入该端点。此项升为下一批 P1，需完整 job/DTO/前端轮询/worker 验收，不与本轮 CI 清偿混合。

## 验证

首轮全量在宏观测试真实网络等待处定位问题后主动终止；原报告保留失败退出码，未当作
通过。修复 E8 后从头执行同版全部门禁，不自动重试掩盖失败。

最终运行目录：`reports/tech-debt-20261009-final2/`，本地 Python 3.14。源码在全量
pytest、页面检查和压力测试之间没有修改。

| 检查 | 本轮实测 |
|---|---|
| Ruff | 维护范围 `source/app/ tests/ scripts/` 0 错；改动范围 0 错。 |
| 编译与加载 | 9 个改动 Python 文件 py_compile 通过；全维护范围 compileall、import app.main 通过；62 个维护 JS 的 node --check 通过。 |
| 提交门禁 | 根目录已 pre-commit install；改动文件 lint、format、YAML/TOML、冲突标记检查通过。 |
| 全量 pytest | **2333 passed、3 skipped、0 failed，927.60s**；三个 skip 为 pandas-ta/TA-Lib 可选指标对照依赖，核心公式测试未跳过。 |
| Playwright 页面 | **11/11 冷启动、10/10 SPA 通过，0 slow、0 console error、0 pageerror**；视口 2560×1440、fullPage 截图。另检查监控已发布数据截图及策略指南展开截图。 |
| 压力测试 | **7 页、8 场景 PASS，0 WARN、0 FAIL**；包含快速切换、详情生命周期及 pending scan 切页。 |
| CFTC 连通性 | direct 与 proxy 均 HTTP 200，471614 bytes，成功解析黄金行；不使用单元测试模拟结果替代连通性证据。 |
| 精简数据 | 41.97MiB，11 个品种、184 份已发布页面快照，184/184 内容非空；未复制 4655MiB 的完整历史库。 |
| 打包 | `pip wheel --no-deps --no-build-isolation` 成功，修复 readme 缺失；未构建/发布新便携包。 |
| 生命周期 | 同一自有后端，worker=none、warmup=false；进程已回收，8002 无监听；临时目录及数据库/wal/shm 已删除，summary status=passed、runtime_removed=true。 |

新实例日志已保存；浏览器门禁期间 Windows 后端出现 4 次 Proactor ConnectionResetError，
没有发现 database is locked。此项未被写成“后端零异常”。真实 worker 数据闭环仍属于
B3/E9，固定样本通过不替代其验收。云端 CI 与 Python 3.11 尚未实际运行。

本轮 E1/E2/E3/E4/E6/E8/T2-legacy/T4 共 8 项已实现并通过上述本地门禁。
证据入口：[最终 summary](../reports/tech-debt-20261009-final2/summary.json)、
[全量测试](../reports/tech-debt-20261009-final2/pytest.log)、
[页面报告](../reports/tech-debt-20261009-final2/screenshots/verify_pages_report.json)、
[压力测试](../reports/tech-debt-20261009-final2/stress.log)。

## 下一批

顺序与验收集中在 [活动技术债](tech-debt-backlog.md)。先按当前合同判断 stash 增量，
优先修 E9 冷读/发布边界，再独立建立 E5 迁移基线；真实 worker、满载数据、对比度、
动效独立验收，不把基础设施通过当成业务已通过。

## 文件范围

- 工程设施：根 `.github/workflows/ci.yml`（取代 source 内旧 workflow）、
  `.pre-commit-config.yaml`、`source/scripts/run_verification.py`、
  `source/scripts/precommit_lint.py`、`source/pyproject.toml`。
- 隔离与测试：CFTC provider；`test_cftc_provider.py`、`test_chip_structure.py`、
  `test_ashare_etf_simulation.py`、`test_macro_overview.py`、
  `test_precommit_lint_script.py`、`test_verification_runner.py`。
- 交接文档：根 README/CHANGELOG、source README/CONTRIBUTING、工程规范、活动债单、
  历史债单、stash 审计、对比度基线、本执行记录。
