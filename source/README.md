# Crypto Research Terminal 源码

Current product release: **V3.0**（Python 包 `trading-system-fastapi`，版本 `3.0.0`）。本目录包含 FastAPI 服务、浏览器工作区和后台采集任务。日常使用和 Windows 安装步骤见[项目首页](../README.md)。

## 从哪里读代码

| 要追踪的问题 | 入口 |
| --- | --- |
| 服务如何启动，页面和 API 在哪里注册？ | [应用入口](app/main.py)、[页面路由](app/web/router.py)、[API 路由](app/api/router.py) |
| 一条判断如何变成工作区内容？ | [工作区服务](app/services/trading_workspace/)、[工作区前端](app/static/pages/trading_workspace/)、[接口合同](docs/api/trading-workspace.md) |
| 原始数据如何进库，哪些任务在后台执行？ | [外部来源](app/integrations/)、[后台任务](app/workers/)、[仓储](app/repositories/) |
| 如何查数据模型、配置和本地文件位置？ | [模型](app/models/)、[配置](app/core/config.py)、[运行目录解析](app/core/paths.py) |

修改金额、成本或 PnL 路径前核对[账本接口](../docs/execution-ledger-api.md)。历史判断按当时可知的数据和规则版本回放，研究结果与账户实际盈亏分别记录。[历史研究口径](../docs/research-historical-diagnostics.md)

## 本地验证

以下命令在本目录执行，使用已激活的开发虚拟环境。

```powershell
python -m pip install -e ".[verification]"
python -m ruff check app/ tests/ scripts/
python -m pytest -q tests/test_version_consistency.py
```

最后一条只检查版本一致性。业务改动按影响范围选择相关测试。需要运行完整门禁时，先安装 Chromium，然后使用验证脚本和仓库外的新输出目录。脚本负责启动隔离实例与回收运行资源。[工程门禁](../docs/engineering-guidelines.md)

```powershell
python -m playwright install chromium
python scripts/run_verification.py --gate all --output "$env:TEMP\cis-verify-$(Get-Date -Format yyyyMMdd-HHmmss)"
```

## 私有便携包

从**仓库根目录**执行下列命令。构建前须备好 Windows 嵌入式 Python 环境和非空的 `source/.env`。最后一条检查离线冷启动。源码版本、包内容校验和实际启动分别核验。

```powershell
python source/scripts/build_private_portable.py --output dist/CIS-V3.0-private.zip
python source/scripts/verify_portable_package.py --archive dist/CIS-V3.0-private.zip --extract
python source/scripts/verify_portable_runtime.py --archive dist/CIS-V3.0-private.zip --output "$env:TEMP\cis-portable-$(Get-Date -Format yyyyMMdd-HHmmss)" --port 8008
```
