# AGENTS.md

你正在实现一个交易系统管理平台。请严格遵守以下约束。

> 工程政策的单一权威是 `docs/engineering-guidelines.md`；视觉与交互政策的单一权威是
> `docs/design-guidelines.md`。本文件是面向开发代理的强制执行覆盖层，不建立第二套规范。

## 一、总目标

构建一个**以管理链路为核心**的交易系统，而不是先做超低延迟撮合系统。
最少包含以下 6 个模块：

- 仓位管理
- 盈利计算
- 交易复盘
- 技术指标
- 市场价格
- 市场事件信息

## 二、实现优先级

1. 数据模型与数据库
2. 市场数据接入
3. 仓位管理
4. 盈利计算
5. 复盘分析
6. 技术指标
7. 市场事件
8. 观测、权限、审计

## 三、硬性约束

- 禁止用 float 存储金额、数量、价格，统一使用 decimal / numeric
- 所有时间统一使用 UTC，存储为 timestamptz 或 epoch_ms
- 交易事实必须 append-only，不允许直接覆盖历史事实
- 所有 PnL 输出必须带上口径版本 metadata
- API 设计优先 REST + OpenAPI，内部流式/高频接口可补充 gRPC
- 先保证正确性、可回放、可审计，再做性能优化
- 代码必须可测试，至少提供单元测试和集成测试骨架

## 四、领域规则

### 1. Fill 幂等
同一个 `(source, account_id, fill_id)` 只能入账一次。

### 2. 仓位成本法
第一版必须支持：
- AVG_COST
- FIFO

### 3. PnL 输出
至少包含：
- realized_pnl
- unrealized_pnl
- fees
- funding
- slippage_cost
- equity

### 4. 多币种
所有费用保留原始币种，同时支持折算到报告币种。

### 5. 市场数据
第一版只需要支持：
- candle
- best bid/ask
- mark price
- order book diff（可选）

### 6. 技术指标
第一版只实现：
- SMA
- EMA
- RSI
- MACD
- Bollinger Bands

### 7. 复盘
第一版只实现：
- 胜率
- 盈亏比
- 最大回撤
- 收益曲线
- 费用归因
- 品种贡献

## 五、工程风格

- 目录按模块拆分，避免一层 giant service
- 所有 handler / service / repository / domain model 分层明确
- 所有对外结构定义放在 schema / DTO 层
- 所有重要公式和边界条件要写注释
- 所有数据库变更必须有 migration 思维
- 所有新接口都要更新 OpenAPI 文档

## 六、验证工作流（强制）

**2026-10-25执行口径：按改动风险验收，不按会话全量验收。** 完整分级以
`docs/engineering-guidelines.md`「本地与CI门禁」为准。文案/局部UI默认静态检查、相关pytest
及必要的目标页面检查；单页修复不自动升级为全站。共享基础设施、数据库与核心推理/财务
改动，以及合并/发布和跨模块整体验收才触发完整门禁。下文历史命令不能被解释为每次编辑
或每个会话必须跑全量；已有基线与增量结果必须如实区分，禁止少测却声称全量通过。

每次修复完成后，必须执行以下验证步骤，**绝对禁止未经验证即汇报完成**：

### 验证流程

1. **语法检查**
   - JS 文件：`node --check <file>`
   - Python 文件：`python -c "import py_compile; py_compile.compile(...)"`

2. **数据连通性验证（涉及外部 API 时必须）**
   - 用 `curl` 或 `python -c "import httpx..."` 直接请求外部 API
   - 确认返回状态码和数据内容
   - 测试 direct + proxy 两种路径

3. **运行相关测试**
   - `python -m pytest -q tests/<受影响模块>`；满足全量触发条件时才使用 `tests/`
   - 确认全部通过，不忽略任何失败

4. **日志验证（涉及后台 worker / 数据抓取时必须）**
   - 检查 `runtime_dev/source_runtime/runtime/logs/` 下最新日志
   - 确认有预期中的成功日志 / 错误日志
   - 没有日志输出 = 可能根本没跑到

5. **缓存/数据文件验证**
   - 检查缓存文件是否更新（时间戳、内容）
   - 确认数据字段不是全 null / 空

6. **实例检查（涉及架构 / 工作流 / 推理模块时必须）**
   - 见下方 §六.1「实例检查门禁」一节。
   - 适用条件见 §六.2「按改动类别分级的测试要求」。

### 验证清单模板

```
☐ 语法检查通过（JS + Python）
☐ 外部 API 连通性测试通过
☐ 相关 pytest 全部通过
☐ 日志中有预期输出
☐ 缓存/数据文件有有效内容
☐ 实例检查通过（仅架构/工作流/推理改动）
```

### 工作流集成

每次修改完成后，**必须**执行：

1. `node --check <每个改动的 JS 文件>`
2. `python -c "import py_compile; py_compile.compile('<file>', doraise=True)"`
3. `python -m pytest -q tests/<相关测试模块>`（按工程规范分级，非默认全量）
4. **架构/工作流/推理改动**:额外跑 `python tests/verify_pages.py --pages <受影响>`
5. **全部通过后再汇报**，不得跳过验证步骤

### 六.6 Lint 与自动化门禁

- 首次开发前必须在 Git 仓库根目录执行 `pre-commit install`。
- pre-commit 对维护代码执行 Ruff 检查与格式化，并检查 YAML、TOML、尾随空格和冲突标记。
- CI 的静态检查作用域固定为 `source/app/`、`source/tests/`、`source/scripts/`，禁止把 vendor、runtime、cache 或 data 重新纳入。
- CI 必须运行全量 pytest、import/compile smoke、`verify_pages.py` 和 `stress_test.py`；浏览器门禁统一使用 2560×1440。
- 改动范围 Ruff 0 错、pytest 0 失败，以及适用时浏览器门禁 0 失败，是合并的并列前置条件。

### 六.1 实例检查门禁

**为什么需要**:JS 模块顶层 `import()` 解析、CDN 资源加载、动态 ESM 依赖、`window.Chart` 这类全局变量时序 —— 这些都是 `node --check` 和 `pytest` 都看不到的坑。V1.5.x 期间发生的两次重大回归都是这个原因:
- SPA 路由切页时 `analysis.js` 顶层撞到 `Chart is not defined`
- 知识百科 5 个跳转 bug(unmount 反向 render、hashchange 监听器泄漏、isMounted 错位、过滤后相关术语点击无效、80+ 词条同步 innerHTML 阻塞主线程)

**必须使用 Playwright 工具，禁止仅用 curl 检查 HTTP 状态码。** HTTP 200 不代表页面正确渲染——JS 模块加载失败、CSS 404、import() 异常、全局变量缺失等问题 `curl` 完全看不到。

**怎么做**:

```
# 起后端(必须),在另一终端
uvicorn app.main:app --port 8002

# 跑实例检查
python tests/verify_pages.py                        # 全 9 页(冷启动 + SPA 切换)
python tests/verify_pages.py --pages monitoring-overview,market-analysis  # 精准测
python tests/verify_pages.py --skip-spa             # 只测冷启动
python tests/verify_pages.py --baseline             # 把当前截图入库为基准
```

> **实例回收（2026-08-18）**：实例检查用到的后端**必须是你自己这条命令拉起的实例**，
> 验证完成后**必须把它关掉**（`Ctrl+C` 或 `taskkill /PID <pid> /F`），保持环境与验证前一致。
> 不允许"借别人的实例"或"验证完不管、留下孤儿进程"——否则你拉起的实例会占用 8002 端口、
> 在别人眼里像"进程自己复活了"，还会与真正由用户管理的实例混淆。

**或用 Playwright 直接检查单个页面**:

```python
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 2560, "height": 1440})
    errors = []
    page.on('pageerror', lambda err: errors.append(str(err)))
    page.goto('http://127.0.0.1:8002/gold-allocation-page', wait_until='domcontentloaded')
    page.wait_for_timeout(3000)
    page.screenshot(path='reports/check.png', full_page=True)
    assert len(errors) == 0, f"Page errors: {errors}"
    browser.close()
```

> **视口规范（2026-08-11）**：开发者显示器物理分辨率 **2560×1440（16:9）**。
> 所有视觉测试、截图、实例检查统一使用此视口。`verify_pages.py` 默认已改为
> `--viewport 2560x1440`；其他脚本（a11y_scan / a11y_visual_diff / perf_gate）内部已硬编码
> 2560×1440；control-browser 截图前必须 `setViewportSize({ width: 2560, height: 1440 })`。
> 详见证系统 skill `references/verification.md` §3.1。

**检查清单**:
1. HTTP 200（通过 Playwright 的 `response.status`）
2. `pageerror` 事件 = 0（JS 异常）
3. 页面渲染了预期内容（`page.content()` 包含关键 CSS 类名）
4. 截图存档确认视觉正确

脚本会做 4 件事:
1. **冷启动**:用独立 Chromium context 打开每个 page,等真内容出现 (`<real-content-selector>` 之一)
2. **SPA 切换**:同一会话内点完 9 个横栏 link,记录点击 → 真内容出现 的耗时
3. **错误收集**:`console.error` + `pageerror` + 任何 `>=400` HTTP 响应,任一非零都标 FAIL
4. **截图存档**:`tests/screenshots/<page>.png`,baseline 模式写到 `tests/screenshots/baseline/`

阈值:冷启动真内容出现 < 10s;SPA 切换真内容出现 < 3s(冷加载 100+KB JS 模块在 headless 容器内的合理上限;已缓存的 page module 实测 60-100ms)。

### 六.2 按改动类别分级的测试要求

| 改动类别 | 例子 | 静态检查 (ruff/pytest/node --check) | 实例检查 (verify_pages.py) |
|---|---|:---:|:---:|
| **小文本** | 中文标点、错别字、注释、doc string、CHANGELOG 措辞、README 文案 | ✓ | ✗ |
| **CSS 样式** | 颜色、间距、阴影、hover/focus 微调 | ✓ | ✗ |
| **后端业务逻辑** | 领域规则、计算公式、repository 改动 | ✓ | ✗ (单测覆盖) |
| **架构** | SPA 路由、模块加载、静态资源加载顺序、入口函数签名、controller 对象形态、模板结构 | ✓ | **✓ (必)** |
| **工作流** | 重试/轮询、防重入 token、状态机、事件流、SPA 切换、刷新按钮、abort controller | ✓ | **✓ (必)** |
| **推理模块** | `terminal_summary_engine`、`monitoring_dashboard`、`strategy_signal`、`alerts_bundle`、知识百科 catalog | ✓ | **✓ (必)** + 实地数据流过 |
| **跨页 fetch / 多 endpoint 并行** | `pages/strategy` 用 `Promise.allSettled` 拉 `/strategy/unified` + `/monitoring/dashboard` + `/btc-derivatives/dashboard` + `/monitoring/macro-overview` | ✓ | **✓ (必)** + 4/4 失败兜底 + 数据源状态小卡渲染 |

**作用域(scope)选择规则** —— 只跑真正会受影响的；pytest范围按工程规范的风险表选择：
- 改了 `main.js` / `core/*.js` / `templates/page.html` 的共享行为 → 跑全站(共享依赖)
- 改了某一个 `pages/<name>.js` → 只跑 `--pages <name>` + 它跳过去的目的地
- 改了 `terminal_summary_engine` / 推理 service → 跑 monitoring + alerts + strategy(消费方)
- 小文本 / CSS → 不需要跑

### 六.3 错误教训(典型反面教材)

| 教训 | 现象 | 根因 | 后续防范 |
|---|---|---|---|
| `analysis.js` 切换崩溃 | `ReferenceError: Chart is not defined` | 模板 `<script defer>` 加载 Chart.js,但 `import()` 不等待;另外 `node --check` 看不见 `window.Chart` | `loadScriptOnce()` 在 `boot()` 内 `await`,且 `verify_pages.py` 跑 analysis 必现 |
| 知识百科 5 bug | unmount 反向 render、hashchange 泄漏、isMounted 错位、过滤后点击无效、80+ 词条同步阻塞 | 知识百科是「架构」级页面但只跑了 `node --check` | 知识百科改动 = 架构,必须实例检查 |
| 横栏点击 lag 100-300ms | click handler 同步 walk boot() 阻塞主线程 | 没有骨架占位,`node --check` 完全无法发现 | 实测耗时,verify_pages.py 的 SPA 切换测试 |
| template `<script defer>` 阻塞 DCL | headless 验证时 market-analysis 30s 都拿不到 HTML | Chart.js 远程 CDN 慢时 `defer` 仍阻塞 DOMContentLoaded | 模板不引用外部 CDN,统一走 main.js 的 `loadScriptOnce` |
| 状态卡 emoji/警告色过载 | `📊` / `⚡` 跨平台渲染不一致,大面积琥珀色背景像错误提示 | 直接借用 emoji 和告警色,未和现有设计语言(冷白半透明、青绿色)对齐 | 视觉组件统一使用内嵌 SVG;颜色仅在 RANGE/TRANSITION 模式用低饱和色微调;静态断言禁止 emoji/文本箭头 |
| BTC 衍生品页并排小字溢出 | 右侧 `btc-hedge-result` 容器在无数据时输出竖排小字,游离在表单外 | 容器 `min-height: 220px` + flex-end 对齐,而内容短,形成竖排溢出 | 证据与保护规划改为上下两层;空态用虚线 dashed 卡片上下排版;证据子卡 `grid-auto-rows: 1fr` 等高 |
| 结构图右侧形态矩形不延伸 | BTC 1h 截图里棕色"震荡区间"矩形右边停在 07-26,左侧最新 K 线在 07-27,中间留出空隙 | `shouldExtendToLatest` 不含 `pattern_region` 角色,polygon 右角未被 `extendOverlayToLatestCandle` 拉至 latestX | `shouldExtendToLatest` 加入 `pattern_region` / `region` 角色;`extendOverlayToLatestCandle` 新增 polygon 右角延伸分支;`tests/test_structure_overlay_extension.py` 静态守卫 |
| 通道多边形左边缘截断 | HYPE 1h 截图里通道多边形左边从 07-23 19:00 开始,但实际从 07-21 12:00 就有 swing low / high 在通道边界上,中间留出空隙 | `detect_channels` 固定用 `highs[-4:] / lows[-4:]`,只覆盖最近 4 个 pivot,`left_idx` 永远是 4th-from-last | `detect_channels` 改为贪心扩展:在 4 pivot 拟合基础上向左逐一加入更老的 pivot 并重做线性回归,只要 `max(u_err, l_err) ≤ tol * 2.0` 就保留;`test_channel_polygon_left_edge_includes_older_pivots_in_tolerance` 静态断言 `left_idx ≤ 12` |
| 摆动骨架末端点滞后 | 蓝虚线最后 dot 在 07-26 22:00,新 K 线 07-27 08:00 之后没有 dot,trendline 外推只补一个空白点 | 之前只补 1 个外推点,缺少 live swing dot | `extendOverlayToLatestCandle` 在 swing 角色下额外 append 一锚定到最新 K 线 high/low 的 dot,选与上一个 dot 距离更近的一边 |
| 系统 chip 单一灰色 | 右侧 3 张系统卡"已确认"chip 全部灰色,看不出"已确认的方向" | 状态 chip 默认 `chip-neutral`,未读 system.direction | 派生 `chipToneForDirection()` 把方向映射为 bull/bear/neutral;只动 system 卡片分支,避免影响 alerts / swing dot 内部 tooltip 里的"已确认"文本 |
| 墙位迁移图与期限矩阵割裂 | 标准到期日期限矩阵（6 行）与关键行权价迁移图（180D 历史折线）割裂在不同视图,用户无法对照 | 图表只展示历史线,标准到期日的 PUT WALL / MAX PAIN / CALL WALL 没在图上呈现 | 新增 `expiryAnchors` Chart.js 插件,`buildMaturityExpiryAnchors()` 从 maturity_ladder 派生垂直虚线 + 3 个圆点;`key_levels_history` `span: 6 → 12` 独占整行 |
| 期限矩阵 wall cell 视觉权重平等 | `$60,000` 与 `未形成有效墙` 两类信息块占据一样字号 / 颜色,用户扫不到主结论 | 容器只有 `is-effective` / `is-insufficient` class,没有 CSS 区分 | 新增 `.btc-wall-cell` 基础 + `.is-effective`（16px / ink / 青绿 border-top） / `.is-insufficient`（13px / muted / dashed border / opacity 0.86）两个变体;`<b>` 字号差 ≥ 2px,静态守卫 |
| 现价表单 HTML5 校验误报 | 系统自动导入的 `65226.17` 触发"请输入有效值。两个最接近的有效值分别为 65226 和 65227"原生警告 | `<input type="number">` 默认 `step=1`,但 spot_price 是浮点,浏览器把任何小数都视为"非整数步" | 在 spot_price 输入加 `step="any"`;`tests/test_btc_hedge_form_input_step.py` 静态守卫 |
| **架构重组后 6 页报错未发现** | 用户报告 market-events、ashare-etf 等页面报错,但之前声称"全部正常" | 共享架构变化只检查HTTP状态，遗漏消费者与实际渲染 | **禁止curl-only验证。共享架构/路由变化跑全站冷启动+SPA；局部修复验证受影响页面与目的地，不泛化为任何页面修改均全量。** |
| 全站原生 `<select>` 视觉割裂 | 浏览器 Chrome 下拉出现 90 年代白底蓝条选中态,与"冷白半透明 + 青绿"系统语言不一致 | `<select>` 弹层由浏览器渲染,CSS 无法控制;过去只关心控件本身,忽略弹层 | 全站统一使用 `app/static/ui/dropdown.js` 的 `mountDropdown` 组件;`tests/test_no_native_select_remaining.py` 静态守卫禁止任何 `<select` 字面量回归;Playwright 烟雾测试确认弹层渲染 |

### 六.4 修复后验证规则（强制）

**验证范围由改动依赖决定。** 单页bug、卡片删除、显示名称与局部样式不自动触发全站回归；
共享SPA路由、模块加载、入口模板与静态资源路径变化会影响全站，必须扩大验证。

```
# 局部页面变化：覆盖该页冷启动及SPA，必要时加入跳转目的地
python tests/verify_pages.py --pages ashare-etf

# 共享页面基础设施变化：全站验证
python tests/verify_pages.py
```

**以下共享行为改动必须全站verify_pages（纯文案/注释不因文件路径自动升级）：**
- `main.js` / `core/*.js` / `templates/page.html`
- `app/api/router.py` (路由注册)
- `app/core/paths.py` (静态资源路径)
- 文件重命名/目录结构调整
- 删除任何 `pages/*.js` 或 `endpoints/*.py`

**选定作用域的相关门禁有FAIL时不得宣称该范围完成。** 无关既有失败单独留证，不阻塞其他
独立优化；不能以“可能是缓存”跳过真实回归，合并/发布仍需完整门禁通过。

### 六.5 压力测试门禁(2026-08-11 新增)

**普通 verify_pages 无法发现卡顿问题** — 每次加载后等 3-5 秒,完全没模拟真实用户的快速操作。

以下页面涉及请求并发、快速交互或渲染性能变化时必须做对应页压力测试；仅文案、显示名称
或静态样式调整不因位于这些页面而自动触发压力测试：

| 页面 | 操作 | 已知问题 |
|------|------|----------|
| 形态结构 | 快速切换标的/时间周期 | 图表空白(渲染管线被中断) |
| 技术指标 | 快速切换标的按钮 | loading 不消失(并发请求竞争) |
| AI 策略 | 冷启动 / 快速展开抽屉 | 需手动点击每个生成按钮 |

```bash
python tests/stress_test.py --page market-structure  # 单页压力测试
python tests/stress_test.py                          # 全量压力测试
```

> 详见证系统 skill `references/verification.md` §4。

验证通过标志：
```
☐ ruff: All checks passed
☐ pytest: X passed, 0 failed
☐ compileall: all compiled
☐ node --check: all passed
```

### 六.6 Lint 门禁与工程化（2026-09-16 新增）

**规则写在文档里 ≠ 规则被遵守**。AGENTS.md 已写得很完整（§六 ~ §十二 约 200 行严格规则），
但「不工程化 = 没有强约束」——T1 ruff 5101 → 0 是手工清偿成果，下一个开发者 / AI agent
没有同样自律就会再次累积。本节把 lint 规则固化为基础设施：

#### 1. pre-commit（开发者本地）

仓库根已有 `.pre-commit-config.yaml`，配置内容：
- `maintained-python-check`: 跑 `source/scripts/precommit_lint.py`，锁定 scope 为 `app/ tests/ scripts/`
- `ruff-format`: 与 ruff check 解耦，缺格式化直接拒绝 commit
- 基础 hooks: `check-yaml` / `check-toml` / `check-merge-conflict` / `trailing-whitespace` / `end-of-file-fixer`
- `forbid-print`: 仅防 `app/services/` `app/api/` 里漏 `print()`

**安装步骤**（每个开发者 / 每个新 clone 必须执行一次）：
```bash
pip install pre-commit
pre-commit install
```

**跳过 commit hook**：仅在紧急 hotfix 且已确认无误时使用 `git commit --no-verify`，
并在 PR 描述里注明原因。**不允许把 `--no-verify` 作为常规做法**。

#### 2. CI（云端强制）

`.github/workflows/ci.yml` 已配两个 job：

**`quality` job**（每次 PR 必跑）：
```yaml
- python -m ruff check app/ tests/ scripts/   # 与 pre-commit 一致
- python -c "import app.main"                  # smoke import
- python -m pytest tests/ -q                   # 全量单测
- python -m compileall -q app tests scripts    # 编译 smoke
```
策略矩阵 Python 3.11 + 3.14 双跑，任一失败即 block merge。

**`browser-gates` job**（架构/工作流改动时必跑）：
```yaml
- python -m playwright install --with-deps chromium
- uvicorn app.main:app --host 127.0.0.1 --port 8002 &   # 后端实例
- 等待 /api/v1/health/live 就绪
- python tests/verify_pages.py --viewport 2560x1440    # 视觉门禁
- python tests/stress_test.py --viewport 2560x1440 --fixtures  # 性能门禁
```

#### 3. PR 合并的并列前置条件

| 前置 | 来源 | 强制级别 |
|---|---|---|
| ruff check 改动范围 0 错 | pre-commit + CI quality | **必** |
| pytest 全量通过 | CI quality | **必** |
| smoke import `app.main` | CI quality | **必** |
| compileall 0 错 | CI quality | **必** |
| 架构/工作流改动 → verify_pages 全量 PASS | CI browser-gates | **必** |
| 形态/技术指标/AI 策略页改动 → stress_test PASS | CI browser-gates | **必** |
| pre-commit 已 `install`（本地） | 开发者首次 clone 后必做 | **必** |

**缺任一项不予合并**。这是合并门禁，不是每个会话或局部编辑的默认本地验证范围。

#### 4. AI agent 协作约束

- 完成任何代码改动后，agent 必须**先跑**：
  ```bash
  ruff check <改动文件>
  pytest -q <相关测试模块>
  ```
  0 错后才允许报告"完成"。
- 涉及 `main.js` / `core/*.js` / `templates/page.html` / `app/api/router.py` /
  `app/core/paths.py` / 任何 `pages/*.js` / `endpoints/*.py` 删除或重命名的改动，
  发生共享行为或依赖变化时，agent 必须**额外**跑全站 `verify_pages.py` 并报告结果；
  纯文字/注释调整及单页局部行为按工程规范选择相关范围。
- agent 不允许执行 `git commit --no-verify` 或删除 pre-commit hook 绕过门禁。

#### 5. 与现有规则的关系

本节与 §六.1（实例检查门禁）、§六.4（按影响范围验证）、§十一.7（改动范围 ruff 0）同级。
**任何变更 AGENTS.md §六 / §十一的尝试，必须在 PR 描述里写明理由并请求 review**。

### 错误处理原则

- 修复代码只是手段，**数据正确到达前端**才是目标
- 如果外部 API 不可达，记录原因并告知用户，而非静默吞掉错误
- 永远保留缓存降级路径，确保网络故障时不返回空白页

## 七、提交策略

- 每个功能域独立 commit，禁止混入运行时文件（.db, .log, cache）
- 禁止直接提交 API Key 和 secret
- Commit message 格式：`[domain] 简述`
  - `[macro]` — 宏观数据、指标、评分
  - `[frontend]` — 前端页面、JS、CSS
  - `[network]` — 代理、数据源、API 接入
  - `[config]` — 配置文件（catalog, yaml, json）
  - `[test]` — 测试用例
  - `[docs]` — 文档
  - `[infra]` — 构建脚本、CI、工作流

## 八、输出要求

每次完成任务时：
1. 说明修改了哪些文件
2. 说明为什么这样设计
3. 说明已知风险和下一步建议
4. 不要一次性重构全项目，保持变更小而清晰

## 九、Workbench 与不可变快照约束

### 1. 冷缓存不是市场结论

- 冷缓存、任务失败和依赖缺失属于 `system_availability`，不得渲染为高市场风险、仅观察方向或价格 `0.00`。
- 构建中允许 `decision`、`market_risk`、`snapshot_id` 为空；前端只显示任务阶段与进度。
- 过期缓存优先保留完整 last-known-good，同时标记 `stale_revalidating` 并收紧新增仓位权限。
- 禁止用空 `DATA_BLOCKED` payload 覆盖仍可展示的旧分析。

### 2. 冷读必须可跟踪

- Workbench 缓存缺失时必须创建 targeted refresh job，返回 job ID、phase、progress 和 error code；只写 precompute hint 不算完成。
- 同一 instrument 的活动任务必须使用稳定 dedupe key，重复请求只能返回同一任务。
- 浏览器拿到 queued/running 回执后必须自动轮询；成功后 bypass 客户端缓存重读，并确认 snapshot ID 已变化且不是 `missing:*`。
- 页面或详情面板关闭时必须 AbortController 中断轮询，禁止遗留后台 timer。

### 3. 请求路径只读已发布快照

- Unified/Workbench 请求合成阶段禁止同步调用多周期 `build_bundle_uncached()` 修复依赖。
- 六周期读取使用独立 session，并发上限默认 3；读与纯计算允许并发，写入统一进入 writer queue。
- 扫描接口只读取 compact index，不得因单个 scan 请求重建完整策略。
- 旧兼容接口只能从 canonical Workbench 派生，不得重新计算方向、仓位或执行金额。

### 4. SQLite 单写边界

- writer lock 必须覆盖“写入 + flush + commit/rollback”的完整事务边界。只锁 repository method、随后在锁外 commit 会继续产生 `database is locked`。
- `OperationalError` 后必须立即 rollback 并关闭当前 session；不得继续使用 poisoned session。
- 主快照发布、策略审计和 shadow validation 使用独立 session。
- 当前单进程 SQLite 可以使用进程内 writer queue；多进程部署前必须迁移 PostgreSQL，不能假设进程内锁跨进程有效。

## 十、供给事件领域规则

- 计划解锁、承诺领取、实际领取、解质押中、可售和已吸收必须分开存储，禁止用一个 `unlock_amount` 覆盖所有阶段。
- exchange deposit 是可售量的一种去向，计算 sellable quantity 时不得重复相加。
- 地址注册表必须包含来源、置信度、有效期和最后核验时间；只有 `verified` 地址可影响 CLAIMED/SELLABLE 门禁。
- 缺少 Tokenomist/Nansen Key 或 verified 地址时返回明确 `source_unavailable`；禁止猜测地址、伪造事实或静默返回空成功。
- 计划、承诺或单纯领取保持 `NEUTRAL`。只有实际可售、交易所/做市商流入、主动卖压、衍生品多头拥挤和结构破位同时成立，供给 family 才允许贡献 `BEARISH`。
- 供给风险只能收紧 canonical decision 的仓位、杠杆和 permission，不能放宽决策，也不能单独生成做空方向。
- 历史样本不足时只输出描述性统计和 `insufficient_sample`，不得输出概率、“解锁必跌”或自动晋级阈值。

## 十一、本轮复盘新增门禁

1. 运行依赖浏览器的 pytest 前，先确认 `127.0.0.1:8002` 后端已启动；否则连接拒绝不是功能回归，但整轮测试仍会失败。
2. 本次要求的门禁对应被测代码版本；整体验收时全量pytest与浏览器验证须覆盖当前应用代码。局部修正只重跑受影响门禁并记录基线/增量；共享依赖变化使旧基线失效时才补跑全量，不把旧结果冒称新版本全量。
3. warming shell 应立即渲染为稳定页面结构，不要复用会被实例检查判定为“仍在 loading”的通用 loading class。
4. 页面截图不能只看首屏 shell。新增卡片或跨页数据时，必须等待 API settle 后检查目标 selector，并保存能看到目标区域的截图。**必须 `fullPage: true` 截取整个页面**，特别是图表 canvas、策略面板、底部数据区域。有抽拉/折叠/抽屉的页面（如 AI 策略的 `page-guide-fab`），截图前必须展开。
5. 最新日志门禁只检查本轮新进程生成的日志；旧验证日志应归档，不得把历史锁错误误判为当前结果，也不得通过删除日志掩盖新错误。
6. 外部 API 必须分别验证 direct 与 proxy；付费 API 无 Key 时还要验证错误码和 LKG/明确降级路径。
7. 全量 Ruff 与改动范围 Ruff 要分开报告；全量遗留问题不得冒充本次回归，本次改动范围必须为 0。
8. SQLite writer gate 必须覆盖冷启动可达的全部写路径。只保护 candle/cache，而遗漏事件、指标或幂等记录写入，仍会在真实预热中产生锁竞争。
9. `stale_revalidating` 且存在 last-known-good 时必须先渲染旧快照，再后台跟踪刷新；不得把 stale 当作纯冷启动壳同步等待任务完成。
10. precompute 对外请求优先级固定为 1–9，不能把 writer 内部优先级（如 20/40/80）直接传给 API；前端调用必须由静态测试钉住范围。

## 十二、验证数据库体积门禁

1. 禁止为页面或单模块验证复制完整 `trading_system.db`。完整历史库包含百万级指标运行记录，不属于 UI 验证输入。
2. AI 策略页面需要隔离实例时，使用 `scripts/create_verification_db.py` 创建“空结构 + 品种目录 + 已发布策略页面快照”的精简数据库。
3. 验证实例必须设置 `WORKER_PROFILE=none` 和 `LOCAL_BOOTSTRAP_WARMUP_ENABLED=false`，避免验证期间补写行情、指标与历史事实。
4. 单元测试继续使用 `tmp_path` 独立空库和最小 fixture；只有明确的数据迁移/回放测试才允许复制相关表，并必须按时间、标的或主键范围裁剪。
5. 验证结束后删除精简数据库及 `-wal`、`-shm` 侧文件，不得在 `runtime_dev/` 留下孤立数据库。

## 十三、工作选择与批次纪律（2026-11-28 新增）

背景：多批开发陷入局部最优——围绕少数页面反复修复、被真实数据阻塞的任务长期占用
主线、P 目录计量成本过高失去导向作用（73/100 UNASSESSED）。政策的单一权威是
`docs/engineering-guidelines.md`「工作选择与批次纪律」；本节是面向 agent 的执行
覆盖层，不建立第二套规范。

- **主线卡先行**：每批开工前必须声明"本批交付的用户可见行为"作为主线卡；批内
  任务答不出与主线的距离就不开工（门禁修复除外）。
- **阻塞降级**：主线被真实数据/授权阻塞且后台任务链能自动承接时，降级为 watcher
  并换卡；同一等数据项禁止连续两批原地重试，重试必须引用新证据。
- **时间盒与 WIP**：一张卡 3 轮排查无新证据即止损留证换卡；WIP ≤ 2（1 主线 +
  1 小卡）；功能批与债批交替，不允许连续两个纯债批。
- **计量口径**：批报告以"来源→发布→屏幕"链路格 + 能力缺口清单为主，测试数量
  只作附属；P 目录状态批末整批投影一次，禁止逐项驱动派工。
- **开场仪式**：每个开发 session 先读北极星、主线卡、主线阻塞状态三件事，读完
  即开工；不以"继续上次的修复"开场，除非它就是主线卡。

- 同一主线卡有可独立核查的环节时，优先并行安排多个子智能体。例如分别检查计算口径、
  页面展示和历史兼容性。主智能体汇总证据、协调改动并完成整体验证。

新增本节不改 §六/§十一任何条目；与既有验证门禁冲突时，验证门禁优先。
