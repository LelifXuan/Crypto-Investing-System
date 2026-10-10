# 工程规范

恢复 AGENTS.md 指定的工程政策入口，依据其既有约束整理，不改变领域规则或验证门槛。
视觉与交互以 [设计手册](design-guidelines.md) 为唯一权威；代理同时遵守根
[AGENTS.md](../AGENTS.md) 的强制覆盖层。

## 产品与代码边界

当前产品是 Windows 优先、本地单用户研究与决策辅助终端，不自动下单。原始六模块
尚未实现部分先定义领域合同，不把 ETF 模拟或策略评估宣称为通用账本。
保持模块边界和小步变更，不混入运行库、日志、缓存和密钥。

维护代码根 `source/`，API handler → service → repository → domain/model 分层；对外
结构放 schemas，REST 更新 OpenAPI。SPA 外壳与生命周期由 static/main.js 管理；
页面、共享状态、组件分别放 pages/core/ui。

## 领域不变量

- 金额、数量、价格使用 Decimal/numeric；SQLite 精确金额采用 ExactNumeric 文本表示，
  避免 NUMERIC affinity 转为二进制 REAL。时间 UTC、timestamptz 或 epoch_ms。
- 交易事实 append-only；Fill 以 `(source, account_id, fill_id)` 幂等；成本法 AVG_COST/FIFO。
  PnL 包含 realized/unrealized、fees、funding、slippage_cost、equity 和口径版本。
- 费用保留原币种；换算保留报告币种、价格来源；公式及边界有注释、单测和回放。
- 缺失/失败是 system_availability，不伪装为风险、价格零或方向；保留完整 LKG，
  stale_revalidating 先展示旧快照再刷新并收紧权限，不以空 payload 覆盖旧分析。
- 冷读创建 targeted job，稳定 dedupe key，返回 phase/progress/error；成功 bypass 缓存
  重读并核对快照身份；关闭页面/面板取消请求与轮询。
- 普通请求读已发布快照、扫描读 compact index；跨周期独立 session，默认并发 3。
  writer gate 覆盖写入、flush、commit/rollback；异常 rollback 后关闭 session。
- 资产 scope 明确；BTC 衍生品不得污染其他资产方向或绝对价位；证据质量不是胜率概率。
- 供给阶段独立存储；verified 地址才影响领取/可售门禁；供给风险只收紧权限。
  样本不足保持描述性统计；波动率影子研究不改正式方向、仓位、杠杆或 permission。

## 数据库与资源

数据库变更定义升级、兼容和回放。历史 Alembic 缺失基线登记 E5；未实测空库/旧版本
迁移前，不以 ORM 自动建表冒充迁移通过。SQLite 限单进程，多进程前迁移 PostgreSQL。
配置由环境与 .env 提供，不输出密钥。内部便携包内嵌 .env 是已有授权契约，继续精确
文件豁免及归档扫描，不擅改分发政策。

缓存由 app_paths 管理；隔离验证覆盖 CFTC_DATA_ROOT，避免写回源码历史基线。
只复制相关小型缓存、品种目录和已发布快照，不复制完整交易库。

## 本地与 CI 门禁

首次开发在仓库根执行 `python -m pre_commit install`。lint 固定维护范围
`source/app/ source/tests/ source/scripts/`，不重新纳入 vendor/runtime/cache/data。
缺少 Ruff 必须失败。hook 检查提交的维护 Python 格式；历史存量触及即格式化，不混入
全仓格式重写，不允许 `--no-verify` 绕过门禁。

CI 在根 `.github/workflows/ci.yml`，run 工作目录 source。quality 在 3.11/3.14 执行
维护范围 Ruff、print AST、编译/import、JS 语法及全量 pytest；browser-gates 每轮跑全量
页面和 fixture 压力测试。两类 job 独立拥有后端，退出回收进程与临时库，保留失败证据。
远程 CI 是否实际通过，以对应运行结果为准。

```powershell
cd source
python -m pip install -e '.[verification]'
python -m playwright install chromium
python scripts/run_verification.py --gate all --output ../reports/<本轮唯一目录>
```

需要旧策略数据时加 `--source-db runtime/data/trading_system.db`，脚本调用
create_verification_db.py，仅复制品种目录与已发布页面快照。默认空库用于冷启动/fixture，
不冒充真实满载。小型 CFTC 基线及已有 ETF 历史 JSON 复制到临时缓存，测试不改原文件。
日志、截图、summary 保留在 report；临时数据库及 wal/shm 成功或失败都回收。
不借用/终止他人的 8002 实例，占用明确失败，可用 `--port` 指定独立端口。

截图采用 2560×1440、fullPage，新增目标等 API settle、抽屉/指南先展开。架构/路由/
共享依赖和页面 bug 修复后全量 verify_pages；形态/指标/策略改动另做压力测试。
浏览器 pytest 前有自己的后端，--acceptance 禁止连接缺失转为 skip。最终全量 pytest
与 verify_pages 基于同版代码，中途修复重跑受影响门禁。

外部 API 改动分别验证 direct/proxy 状态与内容，失败记录原因和缓存降级；worker/抓取
查本轮新日志、数据更新时间，不引用旧日志冒充成功。全量/改动范围 Ruff 分开报告。
Ruff 0 错、pytest 0 失败及适用浏览器门禁 0 失败是并列完成条件。

## 交付

按域提交，message `[domain] 简述`；报告修改文件、设计理由、实跑结果、限制和下一步。
已偿项移入执行记录，历史报告保持历史语义。AGENTS 验证/lint 规则修改另说明理由并请求
review；本轮不修改 AGENTS。
