# V3.0 源码上传清单

生成时间：2026-11-23
版本：V3.0 / `3.0.0`

## 上传哪些

从 `E:\Personal\Research\Crypto Investing System\source\` 上传：

| 目录/文件 | 文件数 | 说明 |
|---|---:|---|
| `app/` | 960 | 应用代码（后端 + 前端静态资源 + 模板） |
| `tests/` | 884 | 测试（已排除 `tests/screenshots/`） |
| `scripts/` | 67 | 构建、迁移、验证脚本 |
| `docs/` | 81 | 架构、API、设计规范 |
| `data/` | 3 | 静态参考数据（CFTC COT / FOMC 历史） |
| `tools/` | 1 | 用户可见文案审计脚本 |
| `alembic/` | 14 | 数据库迁移 |
| `pyproject.toml` | 1 | 包版本与依赖 |
| `README.md` | 1 | 源码说明 |
| `Dockerfile` `docker-compose.yml` | 2 | 容器化 |
| `CONTRIBUTING.md` `SECURITY.md` `CODE_OF_CONDUCT.md` | 3 | 协作规范 |
| `.env.example` | 1 | 配置模板（无真实密钥） |
| `../CHANGELOG.md` | 1 | 变更记录（含 V3.0 段落） |

合计约 2018 个文件。

## 绝对不要上传

| 路径 | 原因 |
|---|---|
| `source/.env` | **含真实 API 密钥**（CoinGlass 等） |
| `dist/*.zip` | 便携包内嵌 `.env`，等于把密钥打包外发 |
| `source/runtime/` | 8.1 GB，含 2.2 GB 生产库 |
| `source/runtime_dev/` | 79 MB 本地运行时 |
| `source/runtime_python/` | 66 MB 内嵌 Python |
| `source/reports/` | 804 MB 验证产物 |
| `source/tests/screenshots/` | 161 MB 历史截图 |
| 所有 `__pycache__/`、`*.pyc` | 编译缓存 |
| 仓库根 `reports/` | 7.4 GB |
| 仓库根 `audit-artifacts/` | 33 MB 历史审计图 |
| 仓库根 `.zcode/` | 会话私有 |

## 密钥扫描结论

对 2032 个待传文件做 `scan_secret_like_content` 扫描，23 处命中**全部为误报**：

- `*_TOKENS` 常量名（`DUR_TOKENS`、`EXPECTED_SERIES_TOKENS`、`BAD_TEXT_TOKENS` 等）
- `SECRET_KEY_PATTERN` / `SECRET_KEYS` 等模式定义本身
- 测试故意构造的假值：`CHANGE_ME`、`abc123def`、`Sn7!vortex`、`cmc-test-key`
- `.env.example` 里的占位符

**无真实凭据**。

## Git 方式（推荐）

如果目标是推到 Git 仓库，直接推仓库根即可——`.gitignore` 已覆盖绝大多数敏感项。

**但有两项已被 git 跟踪，push 时会跟着上去**（不是密钥风险，是体积）：

| 已跟踪目录 | 体积 | 内容 | 建议 |
|---|---:|---|---|
| `audit-artifacts/` | 33 MB / 125 文件 | 历史审计截图，含已退役页（ai-strategy、gold-allocation、monitoring-overview） | 建议移出仓库 |
| `source/tests/screenshots/` | 161 MB / 383 文件 | 历次 `verify_pages.py` 输出 | 建议移出仓库 |

经核实，这两个目录**没有被任何测试当作断言依据**（`grep tests/screenshots` 与
`grep audit-artifacts` 在 `tests/`、`scripts/` 下零命中），是纯产物，排除不影响测试。

想省掉这 194 MB：

```bash
cd "E:\Personal\Research\Crypto Investing System"
git rm -r --cached audit-artifacts source/tests/screenshots
printf 'audit-artifacts/\nsource/tests/screenshots/\n' >> .gitignore
git add .gitignore
```

文件仍留在本地，只是不再进仓库；要恢复用 `git add -f <path>`。

## 压缩包方式

如需 zip 交付，用 7-Zip 或 PowerShell 手动打包上表目录，**排除清单里的项**。
不要用 `scripts/build_source_handoff.py` —— 它会把 `tests/`、`docs/` 甚至
`app/static/pages/` 全部排除，只适合"最小可运行交付"，不适合完整源码。
