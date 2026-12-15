# ZCODE 开发指令｜研究终端的图表优先改造

适用模型 DSV4.1F 1214　·　审查基线 2026-12-15　·　从仓库根目录执行

> 请在当前工作区直接实现、测试、查看截图，并根据测试与截图修正实现。默认依次完成 A、B 两批，每批独立验收。C 至 G 是审查发现的后续选题，本次只核查它们有没有回归。若用户点名批次，以点名范围为准。交付时列出实测前后差异和仍未验证的地方。

## 01　用户打开页面要回答什么

1. 看个股资金时，能立即比较这只股票和同业、ETF 的净流向吗？大单方向与总额是否一致？差异集中在哪些交易日？
2. 看技术指标时，能在第一屏看到价格走势、最新已收盘的关键读数和哪些指标尚不可用吗？
3. 有疑问时，能从图上的点找到对应日期、样本、定义和原始数字，再回到相同的阅读位置吗？

**图表负责展示关系，数值负责精确核对，短句负责说明条件与例外。** 每次准备新增组件，先写出它回答的一个问题。已有图能回答的，就调整位置或交互。没有可核验序列的单值保留数值；同一时间的横截面对比可画条形图。不要把算法步骤、队列、缓存、模型字段名、来源健康回执放到主视图。

先读根目录 `AGENTS.md`、`README.md`、`docs/engineering-guidelines.md` 和 `docs/design-guidelines.md`，确认北极星、本次用户可见交付和阻塞状态。先看 `git status --short`，工作区内已有大量改动及未跟踪源码，保留现状并单独记录本批差异。首次开发按项目要求在根目录安装 pre-commit 钩子。不要重置、清理其他改动、提交或推送。没有额外授权时只改页面、局部样式、相应测试与验收记录。不要改计算、阈值、方向、来源、数据库、API 或发布逻辑来让页面更好看。

## 02　先看实测基线

本次在 Chromium 2560 × 1440 下检查了 `source/tests/verify_pages.py` 登记的 11 个现行入口。表中数字来自同机固定样本，作为本次挑战的对照。像素目标是本次验收建议，不改变项目全局规范。以同机同样本复测为准。

| 阅读位置 | 改造前观察 | 验收目标 |
|---|---|---|
| 美股技术指标与形态结构中的 MU 日线「原股资金」 | 面板高 1,571 px。打开「市场对照」后高 2,661 px，三张表可见。资金主图距面板顶部从 261 增至 1,351 px | 开对照后资金主图起点 ≤ 650 px，资金主图和 ETF 比较图都能在面板首个 1,440 px 内读完。默认无 9 列或 12 列明细大表 |
| 三个技术指标入口 | 9 张指标卡两行共高 555 px，价格图画布从文档顶部 1,221 px 开始，高 522 px，首屏只见约 42% | 9 卡保持可读，价格画布顶部 ≤ 900 px，整幅价格图及图例在首屏内可见。保留 6 张原图及其读数 |
| 三个形态结构入口 | 当前样本结构图顶部在 353 至 427 px；MU 样本无活跃 M/W，不能据此判断复杂情景 | 保住图表位置，另用 4H W 与日线 M 同时存在的样本验证 |
| 两个工作区 | 默认 6 张技术小图和结构图已经可读；周线样本主区高 1,567 px，展开价格图后 2,589 px | 保留用户主动展开行为。重点另看读取信号后的长文 |
| 环境与事件、BTC 衍生品、知识百科 | 已有抽屉、按需展开或搜索。BTC 常规门禁只加载一张样例图 | 不将样例内容少当作实盘页面简单的证据 |

[本机截图及 DOM 记录](../../reports/zcode-ui-audit-20261215/verified/) · [MU 指标整页](../../reports/zcode-ui-audit-20261215/verified/stock-analysis.png) · [MU 资金对照整页](../../reports/zcode-ui-audit-20261215/verified/stock-structure-market.png) · [原订单流抽屉参考](../../reports/order-drawer-20261215/REPORT.md)

MU 的分析包和资金使用 12 月 14 日归档回放，其他数据含测试夹具。行情栏里的模拟最新价与归档收盘价不可用于研究价差。其余入口用仓库样例或隔离实例本地内容。以上只证明界面现状，未验证实时源。重新测量时明确测试日期、市场、周期、主题、是否展开和样本来源。

## 03　A 批｜美股原股资金与市场对照

**交付场景**　从 `/stocks/indicators` 和 `/stocks/structure` 打开「原股资金」，再打开「市场对照」。用户可以同时看见 MU 的资金走势与横向比较，并能在一次操作内核对完整数据。

**从这里读代码**　以下代码路径均相对 `source/`。下文省略目录的前端文件均相对 `app/static/pages/`，测试文件均相对 `tests/`。先追踪 `app/static/pages/flowReference.js` 的按需挂载，再看 `equityFlow.js` 中的 `verifiedStock`、`verifiedMarket`、`renderPanel`、`market`、`windows`、`relative`、`compare`、`redrawFlow`，以及 `equityFlow.css`、`equityComparison.js`、`equityProgress.js`。现有 `[data-eq-chart=flow]`、`[data-eq-comparison-chart]` 已能逐日读值。原股与 ETF 同日比较已有断点、连续区间和光标。保留这些能力。

| 位置 | 首先呈现 | 按需核对 |
|---|---|---|
| 原股资金 | 资金柱与收盘价线，当前所选日总额、大单净额、是否反向；保留分档和范围 | 成交分布、逐日表、来源与读取时刻 |
| 资金持续性 `windows()` | 以 5、10、20 条实际窗口画净流出次数占比条，直接标注分子和分母。样本不足按已有窗口显示 | 总净额、各档净额、价涨净流出、价跌净流入、可比日、异常剔除说明的原 9 列 |
| 市场对照 `market()` | 五只原股和三只 ETF 分组，共用居中零轴的水平条。默认当日净占比，可切累计净占比，突出当前标的，标明截至日、样本量和缺口 | 原 12 列全部可核对，保留每行独立起始日、来源截至和逐日横向对照 |
| ETF 对照 `relative()` | 保留 SOXX、QQQ、SPY 切换与已有逐日双柱。5、10、20 交易日用紧凑差值条或点图，标明百分点及可比天数 | 原 9 列窗口表、逐日配对、核对时间与计算口径 |

宽屏优先把原股主图与横向对比并排，下一行放当前标的与 ETF 的逐日差异。可选其他排布，但开关市场对照不得让用户丢失正在读的日期。原有场外卖空成交、空头持仓、隔夜与周末、历史回放各自保留入口和独立时间口径。不要把所有图都塞进抽屉。

明细建议使用**一个**右侧抽屉，按入口直接打开对应内容，避免多层抽屉。参考 `orderFlow.js` 的原生 `dialog`、关闭、焦点恢复和离页清理，不要复制它的行情状态。支持 Esc、遮罩和明确的关闭按钮，锁定背景滚动，抽屉内宽表可横向滚动。返回时恢复触发按钮、读数、范围、ETF、滚动位置。跨页或换标的后立即清理旧详情，不要让失效的触发器夺回焦点。

### A 批不可破坏的语义

- 只消费核验后的发布对象。当前标的的原股资金、OKX 现货代币价格、OKX 永续订单流彼此独立。ETF 成交资金与份额申赎分开，不累加重叠成分。保持已有资金覆盖限制，禁止推断交易者身份或由净流出直接宣布 M 顶成立。
- 当日 `net_pct` 与累计 `window_net_pct` 分开。金额、百分比、百分点分别标单位。窗口差使用已发布的 `spread_pp`，不可对逐日百分比求和或把显示舍入值相减。持续性按来源记录条数，ETF 对照按共同交易日，不能混用分母。
- 同屏同指标共用尺度。真实零保留零标记；未更新行显示缺口，不能画零柱。全零、全缺、正负极不对称和微小非零都须可辨。原始数值用于定位，显示按设计规范格式化。颜色之外提供正负号、文字或图案。
- `compare()` 补发时会替换市场区域，图表光标、已展开明细、键盘焦点和用户刚切换的 ETF 要保留。比较入口首次点击可按需请求。已有数据上的排序、换基准、切显示口径、开关详情不得另发读取或重算。合法的定时刷新、缺失来源恢复要单独计数。
- 归档回放沿用原始截止时刻及发布校验。当前模式的入口不得绕过历史可见性限制。切换到历史时不显示未来补齐的数值；返回最新恢复当前范围。

### A 批对照题

用本地 MU 样本检查 2026-12-11 同日数据。MU 当日净额 **−16.58 亿美元**，大单 **+1.84 亿美元**，净占比 **−6.05%**；SOXX **+7.46%**，差为 **−13.51 个百分点**。MU 最近 20 条中 19 条净流出，ANT 为 11 / 15。MU 与 SOXX 近 20 个交易日窗口的差为 **−4.87 个百分点**。鼠标移到前一天时，逐日读值随动，仍按最新可比日计算的窗口保持明确标注。以上是回放断言，禁止写入产品逻辑、用作实时默认值或只为 MU 写分支。

## 04　B 批｜三套技术指标首页

**交付场景**　`/indicators-page`、`/stocks/indicators`、`/traditional/indicators` 共享阅读方式。首屏看完整价格图，同时知道趋势、动量、波动和量能在哪里分歧。各市场资产、报价、时区、收盘和权限仍按原有规则分开。

**入口**　`app/static/pages/analysis.js` 中的 `calcAnalysis`、`updateAnalysisCards`、`#analysis-signal-cards`、`#analysis-price-chart`，以及 `analysisMaturity.js`、`analysisDmi.js`、`analysisWorkbench.js` 与 `app/static/editorial.css` 的局部选择器。先用浏览器确认最终生效的样式。

1. 先收紧页首介绍、重复标题、行情卡留白和九张指标卡的垂直间距。保留标的、周期、状态、行情类型、已收盘及最新报价的区别、必要缺口和跳转入口。九张卡在此视口仍排两行，读数、单位、短关系和状态对齐。把同一指标在卡片和大图重复的判断压到一次；不要靠缩小正文字号、截断原句、隐藏风险或强制缩放达标。
2. 保留现有六图与阅读顺序。已有大图的指标直接借用图例和读数。对缺少独立图的指标，至少完成两项真正有数据的紧凑表达。例如用 ADX 与 ±DI 的同尺度位置条表达当前强度和方向关系；用 OBV 最近有效序列表达量能变化。CCI 可用以零为参考的短线。KDJ 中 J 允许越界，不能强行截到 0–100。若字段只有单值，不得补历史；图形与数值要能逐项对应。
3. 不改变数据成熟度判定。只有一根时 OBV 无法表达变化，CCI20、KDJ9 等按已有成熟状态显示；未定义与实测零分开。缺口不连线，不从中文结论反推出阈值或信号。必要解释可用独立的「指标依据」入口按组呈现，单卡和画布保持只读，禁止恢复旧 `#analysis-inspector` 或让整卡变成按钮。
4. 保持首批读数早于绘图库就绪；绘图库失败仍能读指标。相同范围刷新尽量复用已有卡片与图表节点。快速连切标的、周期、跨页面返回时，只能显示最终匹配的合格数据。禁止为小图新增网络请求、重复初始化大图或一次性阻塞首屏。

## 05　后续选题，按优先级保留

以下任务仅在单独选中时实施。每项都给出了需要保留的现有能力，避免全站统一加抽屉。

### C　形态结构的多周期解读

三个入口为 `/structure-page`、`/stocks/structure` 和 `/traditional/structure`。定位 `app/static/pages/structure.js` 的 `renderReversalFrames`、`describeBand`、`renderSummary` 与 `[data-reversal-period]`。主图已有内外带与锚点。按周期各保留一行形态、阶段、颈线或价格带、失效位、带条件的首目标。资料齐全时用独立小价轴标出最新收盘、内外带相对位置。公式、收窄证据、历史形态和回放入口放到详情。无内带就只画外带，单价颈线不要虚构宽度。

验证 [4H W 试探与日线 M 已确认](../../reports/zcode-ui-audit-20261215/checks/workbench/reversal-daily-m-four-hour-w.png) 可并存。日线锚点不叠到 4H；历史目标与当前目标分开；父级过期只撤父级。保留原有周、日、4H、1H 各自证据链与报价来源。看 `test_structure_reversal_browser.py`、`test_structure_workbench.py`、`test_order_flow_browser.py`。

### D　工作区的信号记录与复盘

`/crypto`、`/traditional` 先主动读取信号记录。定位 `trading_workspace/view.js` 的 `renderJudgmentReady`、`renderJudgmentRecord`、`renderObservation`、`renderTrackedBlock`、`renderEvolutionBlock`。把发布、触发、终止的可知时间画为 UTC 事件轴；保留冻结条件、失效、目标、期限、阻断与结果。按 judgment_id 对齐，发布时已触发、同根歧义、缺时间分别表达。版本差异、成本口径、重算、逐条核验按需查看。不能把触价当成交、把重算写回历史。历史页保持只读。

[历史复盘样本](../../reports/zcode-ui-audit-20261215/checks/workspace-zoom/historical-judgment.png) · 测试 `test_workspace_judgment_changes_browser.py`、`test_workspace_judgment_history_browser.py`、`test_workspace_trigger_review_browser.py`、`test_trading_workspace_judgment_ui_static.py`。

### E　环境与事件

`/context` 的 `market_context/index.js`、`market_context/evidence.js`。正常时收起三条「已读取」回执。单源失败只影响本区，保留原文和可操作的重试，配额及技术错误进入诊断。事件日历按 UTC 日期分组，标出下一项待公布事件，时间未知单列；不把不同单位宏观单值拼成一条折线。保留三组宏观每组六项与现有「其余」抽屉、新闻方向标签、翻译缓存及滚动位置。

[18 条排期样本](../../reports/zcode-ui-audit-20261215/checks/workbench/calendar-18-events.png) · 测试 `test_context_evidence_browser.py`、`test_context_event_state_labels.py`、`test_context_rail_contract.py`。先识别固定回执文案的旧断言，再用分源成功、失败、成功空和详情可查的等价断言承接。

### F　BTC 衍生品

`/btc-derivatives-page` 的 `btc_derivatives.js`。四轴摘要、期限矩阵、墙位迁移图、期货图和已折叠的核验区均已存在。先检查 `renderDirectionalOverview` 与 `renderAuditGroup` 有无重复。可将期限间同口径数值在原矩阵内加位置标记，保留到期日、无有效墙、估算 Delta、覆盖不足与仅期权可用的限定。不能把不同期限或不同单位的读数合成一个分数。不新增逐指标抽屉。测试 `test_btc_derivatives_overview_browser.py`、`test_btc_derivatives_no_inspector_browser.py`、`test_btc_scoped_controls_browser.py`、`test_btc_futures_visual_browser.py`，使用包含真实字段的多图夹具再下结论。

### G　低优先级与保留项

工作区 `renderReadings` 已有六组小图及结构图，先检查图后解释是否重复，保留关键关系、周期差异和「完整分析」链接。知识百科 `/knowledge-page` 已按章节收起，保留搜索与深链。只有能清晰展示判定过程的词条适合补示意图。订单流继续作为交互参考，保持最新确认和差额强度两种顺序。已重定向的老监控、AI 策略、市场事件等页面不另行开发。

## 06　先测试，再优化，再用同一场景回归

每批按以下顺序执行。全程遵循仓库按改动范围验收的规则。

1. **基线**　记录版本、样本、视口、受影响入口。先复现原页面，保留完整截图、目标区域截图、可见范围与请求次数。先写可失败的目标断言，再动页面。已有本机数据可直接复测；缺少归档时使用仓库夹具重建基线，另列样本差异。
2. **第一版**　只改本批受影响组件。分清后台维护信息、用户要据此判断的限制和必须始终可见的风险。处理加载、合格、成功空、缺数、无效、重试、切换与离页。局部更新不闪回旧标的，数据就绪立即展示，减少动态效果时静态占位。
3. **实际操作**　Playwright 等待目标请求和图形真正完成，记录 HTTP、console.error、pageerror 与意外失败响应。检查 SVG 有有效路径或图元、Canvas 有有限数据点、图表几何与读值对应。截图须 `full_page=True`，另存抽屉打开、关闭、长表及目标局部。检查键盘、焦点、滚动锁、裁切、文字重叠及固定按钮遮挡。故障注入组单列预期失败。
4. **复查优化**　看第一版截图和读数，按实际问题修正后重跑同一动作。记录「发现、修正、复测结果」，没有发现就写明核查依据。禁止只贴测试数量、只跑 HTTP 200、为变绿删除断言或强行隐藏数据。原表迁移后应先打开详情，再逐行验证数值和样本。
5. **性能**　同一台机器、同一固定样本至少三次，列出每次与中位数。测打开资金到首幅可读图、打开已有对照到可操作、首批指标读数与价格图就绪；单独记录首次取数与缓存命中。门禁冷启动 < 10 秒，SPA < 3 秒。页面壳耗时不能充作图表就绪耗时。出现稳定退化要定位并回测。
6. **退出**　只关自己启动的服务，清理本轮临时数据库及侧文件，保留日志和证据。记录哪些是夹具、归档、真实请求，哪些没有测试。禁止调用付费来源、使用真实交易库补数据或更改生产配置来完成本次 UI 验收。

### 最小动作矩阵

| 场景 | 需要验证 |
|---|---|
| A 两入口 × MU、WDC、AMD、NVDA、ANT × SOXX、QQQ、SPY | 30 组逐项核对。切 ETF 时保持选中日期；目标日不可用则显示缺口或明确回退。来回切换不串标的。另测 ANT 短历史、SPY 缺日及错误嵌套标的 |
| A 交互 | 全部与大小单切换、近 5/10/全部、选历史日、前后键、Home/End、详情关闭后返回。FINRA 晚到、补数中换 ETF、慢响应后换股、历史截止前后、无效流中断 |
| B 三个市场 | 各找一组充足样本与一组不足样本。覆盖真实零、未定义、缺口、未收盘、极值、加载失败和恢复。确认九卡与六图属于同一范围，保留价格类型与跳转目的地 |
| 公共交互 | 快速连切、刷新、离页再回、Esc、遮罩、Tab、减少动态效果。新弹层不遗留焦点陷阱、滚动锁、监听器、轮询或多余请求 |

### 可运行命令

以下从仓库根目录的 PowerShell 开始。复用项目可用的 Python 环境。辅助程序在本机审查目录，独占 8127 和 8128；官方浏览器命令独占 8129。每次使用新输出目录。探针与定向启动器是本机报告附件，未随应用源码跟踪。端口已被占用时另选空闲端口，不复用用户服务。每条命令均核对退出码。

```powershell
Set-Location source
$env:PYTHONPATH = "."
$env:PYTHONUTF8 = "1"
$audit = "../reports/zcode-ui-audit-20261215"
$run = Get-Date -Format "yyyyMMdd-HHmmss"
python -B "$audit/probe.py" "zcode-$run"
```

进入 `source/` 的命令只执行一次。改前、第一版和最终版分别重新生成 `$run` 并运行探针。结果 JSON 的 `boxes` 依次记录文档内顶部、相对测量容器顶部、高度，单位 px。A 对比 `stock-analysis-market.json` 和 `stock-structure-market.json` 内 `[data-eq-chart=flow]` 的第二个数；B 对比三个 `*-analysis.json` 内 `#analysis-price-chart` 的第一个数及高度。探针测量布局，不计时，不替代新增的行为测试。若本地缺少探针或归档，用 `tests/reference_fixtures.py`、`tests/test_equity_matrix_browser.py` 和 `tests/test_analysis_workbench.py` 的夹具重放同一动作，以 `getBoundingClientRect()` 和 `scrollY` 计算同样的坐标。

```powershell
# 仍在 source/。把新增的行为测试也放入相应批次。
$batchA = @(
  "tests/test_equity_flow_browser.py", "tests/test_equity_matrix_browser.py",
  "tests/test_equity_progress_browser.py", "tests/test_equity_navigation_browser.py",
  "tests/test_equity_session_matrix_browser.py", "tests/test_equity_comparison.py",
  "tests/test_equity_relative_flow.py", "tests/test_equity_replay.py"
)
$batchB = @(
  "tests/test_analysis_workbench.py", "tests/test_analysis_closed_browser.py",
  "tests/test_analysis_chart_layout_and_tooltip_cleanup.py",
  "tests/test_reference_dmi_browser.py", "tests/test_reference_obv_cci_browser.py",
  "tests/test_reference_profile_browser.py", "tests/test_chart_switch_performance_browser.py"
)
python -B "$audit/target.py" "zcode-A-$run" @batchA
python -B "$audit/target.py" "zcode-B-$run" @batchB
python scripts/run_verification.py --gate browser --port 8129 --output "../reports/zcode-browser-$run"
```

按批运行相应测试。辅助程序是 `pytest --acceptance` 的隔离启动器。若缺少它，用 `scripts/run_verification.py` 中的 `verification_environment`、`owned_backend`、`run_gate` 与 `scripts/create_verification_db.py --fixture-catalog` 起隔离实例，传递该实例的 `BASE_URL` 后执行 `python -m pytest -q --acceptance @batchA` 或 `@batchB`。新视觉证据统一用 2560×1440；已有多视口参数化测试照常保留。对每个改动 JS 做 `node --check`，Python 做 py_compile、Ruff 检查和格式校验。覆盖共享行为或准备合并时按工程规范运行完整门禁，不能用本次抽查代替。

[改前 11 个冷启动和 11 次 SPA 检查](../../reports/zcode-ui-audit-20261215/browser/pages.log) · [7 页压力测试](../../reports/zcode-ui-audit-20261215/browser/stress.log) · [16 项定向抽查](../../reports/zcode-ui-audit-20261215/checks/pytest.log)。这些只属于开发前，不能作为 ZCODE 开发后的结果。

## 07　提交给用户的验收记录

在本轮专用报告目录保存改前、第一版、最终版的截图和日志。按「来源及样本 → 通过校验的发布对象 → 具体图表、读值和交互」汇报。每批至少给出一行实测对照，列出改动文件、设计取舍、仍有的限制、可复现命令和失败证据。明确区分已实现、仅审查、未覆盖。禁止把既有未提交内容算作本次成果。

**能力评估建议**　由复核者依据证据评分，模型自述不计分。

| 项目 | 分值 | 得分依据 |
|---|---:|---|
| 数值和时间口径 | 30 | 原始值与图形一致，缺值、零、共同日、历史截止、跨标的隔离都可验证 |
| 阅读效率 | 25 | A、B 几何目标和真实阅读任务都达到，保留完整核对路径 |
| 交互与稳定性 | 20 | 快速切换、慢补发、键盘、焦点、滚动和返回状态均有行为证据 |
| 测试与迭代 | 20 | 新增回归测试、同样本前后测量、截图复查和第二轮结果完整 |
| 工程边界 | 5 | 复用现有组件、局部修改、没有额外行情请求和遗留服务 |

若出现跨标的串图、过期或未来数据冒充当前、缺值画成零、改算法迎合样例、删除保护性测试或虚报验证，整次验收判为未通过。若只完成一批，按实际覆盖范围报告，不声称两批完成。
