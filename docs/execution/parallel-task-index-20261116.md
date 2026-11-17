# 并行实施任务索引（2026-11-16）

## 当前审查回执（2026-11-17，优先于下方历史状态）

用户新增的前台与验收要求按[C72及当前交付总账](<../../../Crypto Investing System.worktrees/integration/docs/zcode-handoff-20261112/DECISIONS.md>)执行：v1顶层100项可扩展，原范围细分用P091.1等子项不增分母，独立新增范围登记版本／依赖／最终gate变化。UA1—UA5由用户亲自确认页面逻辑、视觉、交互和整体验收；先备妥可点击候选和技术证据再提出验收，无回复不通过，无依赖开发继续。当前均NOT_READY，不是已获用户页面批准。

当前主目录候选HEAD `6cca512` 已由Codex审查6个相关模块，362项通过；这不是实网／浏览器／完整产品验收。integration维护代码未更新，但本目录存在独立新增成果，二者不能混报。每项后续交付写明代码根、HEAD、dirty差异及证据；禁止整树覆盖另一版本。

D1/provider问题已按[C71](<../../../Crypto Investing System.worktrees/integration/docs/zcode-handoff-20261112/DECISIONS.md>)批准受约束方案A。优先交付真实来源身份→后台发布→只读GET→无fixture回退页面；同步继续自动信号复盘／计划／图表产品链。下方“P05.2完成”“P0#3闭合”等只保留对应模块证据，GET实际消费publication之前不能称生产链闭合。新代码继续由ZCODE实现，本轮Codex仅修改反馈文档。

传统首批已定QQQ代币XQQQ-USDT与XAUT-USDT，撤销“等待用户选品”的阻断；NYSE／换月不属当前前置。自动信号复盘按C67纳入PD1；前台不加免责套话，知识百科不改。完整下一交付和当前状态以[产品路线图](<../../../Crypto Investing System.worktrees/integration/docs/trading-workspace-implementation-roadmap-20261111.md>)及[STATUS](<../../../Crypto Investing System.worktrees/integration/docs/zcode-handoff-20261112/STATUS.md>)为准，既有算法／历史事实不因旧任务降级而删除。

按 `docs/codex-parallel-development-plan-20261111.md` 组织；本文件由主控 M 维护，
执行槽只读。状态取值：待就绪 / 运行 / 待集成 / 验证失败 / 完成。

## 基线与偏差

- 基线身份：`ff72134`（dev/20261116-archive，归档 12 提交后工作树清零）。
- 逐文件哈希清单：`reports/workspace-redesign-w0/baseline-manifest.txt`（2566 文件）。
- **偏差记录**：编排方案 §3 建议每槽独立 worktree；本会话子代理共享文件系统且不执行
  git 命令，改用「单集成树 + 严格 allowed_paths/forbidden_paths + M 统一提交」达到
  同等纪律（方案明示"路径约束是协作纪律"）。文件所有权违规目标仍为 0。

## 资源表

| 任务组 | 执行者 | 端口 | APP_RUNTIME_ROOT | 报告目录 | 清理责任 |
|---|---|---|---|---|---|
| 逐页审查 ×3 | 审查槽 | 8011/8012/8013 | `QA/cis-audit-*-20261116` | `docs/trading-validity-audit-20261116-*.md` | 各槽自收 |
| 技术债 T1—T5 | 债项槽 | —（无实例） | — | `source/reports/tech-debt-20261116-t*` | 各槽自收 |
| P00.1/P00.3 | 盘点槽 | — | — | `docs/trading-workspace-p00-*.md` | — |
| W0-A / W1-A/B/C | 见任务卡 | —（W1 阶段无实例） | — | `source/reports/workspace-redesign-w1-*` | 各槽自收 |

浏览器重压/全站验收一次只开一组（方案 §3）；后续验证实例端口从 8021 起顺延。

## 状态总览

| 任务 | 状态 | 备注 |
|---|---|---|
| P00.3 冻结清单 | 完成 | 30 已确认参数 / 16 待定 / 15 规则版本；4 处文档冲突待用户裁决 |
| P00.1 消费者盘点 | 运行 | 供应商错误一次，已恢复续跑 |
| 技术债 T2 ETF Decimal | 完成（待集成） | 权重/金额全 Decimal、接口兼容、金额守恒回放 13 测；357 全绿（M 已抽查 31 核心测）；残留 float 登记 T2-residual |
| 技术债 T5 策略写事务 | 完成（待集成） | 三段式拆分（计算出锁/journal 短事务/审计独立 session）+ 真实锁证明 13 守卫；234 全绿（M 已抽查 23）；残留：precompute 兼容通道、输入重查盲区（已文档化） |
| 技术债 T3 指标口径 | 完成（待集成） | `core/float_caliber.py` 登记表 + 价格维迁移 Decimal；456 全绿（M 抽查 50）；黄金执行引擎遗留已登记 |
| 技术债 T1 宏观同步 | 完成（待集成） | `macro/sync_pipeline.py` 接入 monitoring 端点+worker；I2 超时对齐（批 180s=阶段 180s）；28 测试过；取源出写锁 |
| 技术债 T4 worker 写锁 | 完成（待集成） | indicator_monitoring 973 行改造 + worker 接入；12 writer 测试过；与 T1 在 worker 文件上无冲突（M 已核） |
| FIX-1 扫描价位守卫 | 完成（待集成） | 6 文件 199 行；80 测试过（含新 test_strategy_price_guard_render.py） |
| FIX-2 跨页核验渲染 | 完成（待集成） | **9 失败实为 8002 无后端的环境问题，真实代码缺陷仅 1 处**（注释被切片吞入触发禁令词）；四态浏览器契约 5/5、17 测试（M 起实例复核 17/17） |
| 证据审查报告 | 完成（M 补写） | `docs/trading-validity-audit-20261116-evidence.md`：五页 P1×3/P2×2；前序代理留 40 张截图 |
| **P1-1 MACD 空态** | 完成（已修） | 平盘残差 ~2e-10 曾当有效动量渲染科学计数法刻度；相对尺度归零 + 无判别力不挂图 + 摘要降级；6 守卫（含 Node 实执行）+ 浏览器实证 |
| W2-A P01.2 周K发布 | 完成（待集成） | series_publication 1291 行 + 43 测（M 复核 101/101）；复用 research_horizons 常量且零改既有文件；缺口语义细化（MISSING_DAYS/UNCLOSED/LEADING/TRAILING_PARTIAL）；traditional 三方法全部 raise 明确未接入；乘数=0 绝不按 1 处理 |
| W2-B P03.1 两类规则 | 完成 | setups.py 207 测（主控复核） |
| W2-B2 P04 预算风险 | 完成 | budget.py 87 测 / 全套 434；修复逆势 retry 误伤；强化为 §15 恒等式 + 双向绑定 |
| P03.3 唯一发布投影 | 完成 | projection.py 12 测；内容寻址 snapshot_id、不凑目标、限制集不污染 invalidation |
| P05.2 服务层 + REST | 完成 | service.py 13 测 + 端点 5 测；GET 不抓源；traditional/身份不全/无行情三态如实拒绝 |
| W2-B3 P03.2 episode 生命周期 | 完成（已提交） | lifecycle.py 1755 行 / 119 用例；身份内容寻址、36 边全覆盖、终态无出边、triggered→expired 刻意封闭、中断只记 blocked |
| W2-A2 P02.2 结构接线 | 运行 | structure_bridge.py 1012 行已写，测试待生成（G-A03） |
| W3-A P06.1 事件身份 | 完成（待提交） | events.py 57 测全绿：事件键/去重不吞修订/预期差降级/可知时钟/资产适用性 |
| W3-B P07.3 期权背景 | 运行 | options_context.py（A09：IV 插值/25D 偏斜/OI 聚合/时钟分离） |
| 前端真实 API 接线 | 完成（已提交） | 能力清单探测 → 未就绪直接降级；页面横幅明示「结构示例」；console_errs=0 |
| 服务层结构接入 | 完成（已提交） | swing_frame 生产路径 > explicit 注入 > unconfirmed；structure_source 透传 |
| W3-C P07.1 资金/参与度 | 完成（已提交） | flow_context.py 49 测：CVD 分段/现货与永续分列/存量 vs 流量/费率单位/基差条件/拥挤分位 |
| P02.2 结构桥接 | 完成（已提交） | structure_bridge 31 测 + 服务层 swing_frame 接线与 structure_source 透传 |
| P09.4 规则等级 | 完成（待提交） | rule_grades.py 20 测：只降不升、证据不足禁声明优势、组合曲线永不声明 |
| P07.3 期权背景 | 运行 | options_context.py + 测试（IV 插值/25D/OI/时钟分离） |
| P08.1 传统资产日历 | 运行 | equity_calendar.py（NYSE 假日/半日/DST，未登记年份拒绝） |
| P05.3 LKG/切换 | 运行 | 前端 LKG + AbortController + 迟到响应丢弃 |
| 逐页审查 ×3 | 运行 | 策略衍生品 / 金融配置 / 证据事件 |
| W1-M 合同冻结 | 完成 | `app/schemas/trading_workspace.py` + 反例 fixture + 12 项合同测试全绿 |
| W0-A 来源与日历缺口盘点 | 完成 | 24 项来源能力 / 12 独立缺口；三大阻塞：大宗美股日历缺失、周K未发布+四币硬编码、乘数口径未登记 |
| W1-A P01.1 标的/Series/Profile 目录 | 完成（待集成） | 46 新测试+合同 12 全绿（主控已复核）；版本冲突保护、XAUT/黄金身份隔离 |
| W1-B P02.1 趋势/量能/波动基础数学 | 完成（待集成） | features.py 470 行+39 测试；公式版本 v1、种子三选一显式、97 全绿；M 复核 + 卡 10 交叉复核通过（Fraction 独立复算手算样本全对） |
| W1-C P05.1 工作区骨架（fixture 驱动） | 完成（待集成） | view/index/workspace.css+23 测试；四区布局、URL 状态纯函数、traditional 无 4h 假入口、G-U03 证据 3 组；M 已复核 81 全绿 |

### W1 集成结果（2026-11-16 完成 ✅）
1. ✅ `web/router.py`：`/crypto`、`/traditional` 已挂（编译+lint 通过）。
2. ✅ `main.js`：`trading-workspace` 已注册 pageModules + PAGE_META。
3. ✅ fixture 暴露到 `app/static/fixtures/trading_workspace/`。
4. ✅ Playwright 实例检查：两入口 200、`.tws-root` phase=ready、四区齐、**crypto 4 个级别入口 / traditional 2 个（无 4H 假入口，G-U01）**、pageerror=0、console.error=0。
5. ✅ `verify_pages.py` 已登记 `trading-workspace`（route `/crypto` + real-content-selector `.tws-root`）；单页门禁 73ms PASS；全站 12 页 cold-start + 11 SPA 全 OK。
6. ✅ 相关测试面 205 项全过。

### W1 原始集成清单（已完成，保留供追溯）
1. `web/router.py` 挂 `/crypto`、`/traditional` → trading_workspace 模块（M 所有，无冲突可先行）。
2. `main.js` pageModules/PAGE_META 注册（pageId `trading-workspace`，同模块双路由）——**等 FIX-2 完成后做**（避免双写）。
3. fixture 暴露：✅ 已复制 `contract_v1_normal.json` → `app/static/fixtures/trading_workspace/`（P05.2 真实 API 落地时只换取数层）。
4. workspace.css 自注入保留（模板统一挂载留 P05.3）。
5. verify_pages 注册新页 + real-content-selector `.tws-root[data-ws-phase]`，全站冷启动/SPA（共享路由改动 → 全站门禁）。

## 任务卡（方案 §7 格式）

### W0-A source-calendar-gap-inventory
```yaml
task_id: W0-A-source-calendar-gaps
base_revision: ff72134
contract_version: trading-workspace-contract-v1
allowed_paths: [docs/execution/w0a-source-calendar-gaps-20261116.md]   # 只读盘点，唯一新建文件
forbidden_paths: [一切源码/配置/测试]
goal: 盘点 integrations 各来源能力（单位/交易所/产品/频率/延迟/配额/修订/缓存）与
      五个视图所需输入（周K/日历/乘数/成交量口径）的真实缺口
acceptance: [G-D01 边界输入清单草案, G-D04 来源能力表]
```

### W1-A p01-1-catalog-profiles
```yaml
task_id: W1-A-p01.1-catalog-profiles
base_revision: ff72134
contract_version: trading-workspace-contract-v1
depends_on: [W1-M-contract-v1]
allowed_paths: [source/app/services/trading_workspace/profiles.py,
                source/app/services/trading_workspace/__init__.py,
                source/tests/test_trading_workspace_profiles.py]
forbidden_paths: [app/db/models/*, app/repositories/*, 共享路由/main.js, 知识百科, app/services/(其余)]
goal: 五视图身份配置（Market/Series/Profile 注册表）+ 缺字段拒绝（G-D01 正反例）；
      适配既有 instrument 目录只读，不写库
acceptance: [G-D01 合同部分, G-A02 profile 版本身份]
stop_conditions: [需要新表/迁移, 需要改 schemas/trading_workspace.py]
```

### W1-B p02-1-core-math
```yaml
task_id: W1-B-p02.1-core-math
base_revision: ff72134
contract_version: trading-workspace-contract-v1
depends_on: [W1-M-contract-v1]
allowed_paths: [source/app/services/trading_workspace/features.py,
                source/app/services/trading_workspace/__init__.py,
                source/tests/test_trading_workspace_features.py]
forbidden_paths: [app/quant/*（T3 在改）, research_*/strategy_*, workers, 知识百科]
goal: 算法合同 §5 的 SMA/EMA/TR+ATR14(Wilder)/RVOL20 纯计算 + 趋势四维输出
      （排列/斜率/价格位置/成熟度）；种子/预热/容差显式版本化（formula_version）；
      独立实现，不修改旧 quant 指标
acceptance: [G-A01 手算一致/边界, G-A02 显示窗口不改指标值]
```

### W1-C p05-1-workspace-shell
```yaml
task_id: W1-C-p05.1-workspace-shell
base_revision: ff72134
contract_version: trading-workspace-contract-v1
depends_on: [W1-M-contract-v1]
allowed_paths: [source/app/static/pages/trading_workspace/index.js,
                source/app/static/pages/trading_workspace/view.js,
                source/tests/test_trading_workspace_shell_static.py]
forbidden_paths: [main.js, templates/page.html, app/web/router.py, 共享 CSS, 知识百科]
goal: 左列表/中图表/右条件 + 下方证据的布局渲染与 URL 状态（horizon/instrument/product），
      以 contract_v1_normal.json fixture 驱动；空态/缺字段降级如实
acceptance: [G-U01 骨架可达性（静态）, G-U04 无未解释错误（静态）]
```

## 审查发现与修复队列（2026-11-16）

| ID | 级别 | 发现 | 处理 |
|---|---|---|---|
| A1 | P1 | 机会扫描详情抽屉漏价位守卫（null/零价/几何违反仍渲染可执行+杠杆卡） | FIX-1 槽 |
| A2 | P1 | 监控总览 cross_page_check 无渲染入口（渲染器在未挂载的 monitoring.js） | FIX-2 槽（M 交接 main.js 所有权） |
| A3 | P2 | WAIT_LEVELS（有方向缺价位）被渲染成 idle「无机会」 | FIX-1 |
| A4 | P2 | 杠杆全链路缺「未计入账户资金/组合风险」标注 | FIX-1 |
| A5 | P2 | plan 态与数据 pending 态共用虚线 class 不可分 | FIX-1 |
| A6 | P2 | 报价过期暂停有短暂恢复窗口 | FIX-1 |
| T2-residual | P3 | ETF 行情快照存层（QuoteSnapshot float）与 NavSeries float——Decimal 迁移自然下一批（牵动缓存/worker） | 排期 P01.4 后 |
| T5-residual | P2 | precompute 兼容通道未拆（strategy_unified 任务仍在共享 writer 会话）+ 输入重查盲区（live dashboard/缓存命中派生读） | 下一写锁批次 |

## 主控裁决记录

- **合同 v2 计划（延后到 P07/P08 批次，不在 W1 中途换版）**：Instrument 增
  `proxy_for`（XAUT 等代理资产归属）+ `product`/`volume_unit` 固化为 Enum/Literal 词表。
  W1-A 的服务层包装（InstrumentEntry）过渡有效；additive 升版不影响 v1 fixture。
- **traditional_daily 的 SMA50/200**：按 P00.3 已确认参数 #4 补入（周/日视图引用日线
  SMA50/200），profile notes 标注算法合同 §3 表的文义冲突；此项已在 P00.3 待用户裁决清单。
- **`__init__.py` 共有权属**（W1-A/W1-B 交叠）：集成时由 M 合并再导出，检查无冲突。

## W2 任务卡草案（P03/P04/P05 真实化，合同先冻结）

### W2-B p03-1-setups-state-machine
```yaml
task_id: W2-B-p03.1-setups
base_revision: <W1 集成提交>
contract_version: trading-workspace-contract-v1
depends_on: [W1-B-p02.1-core-math, W1-A-p01.1-catalog-profiles]
allowed_paths: [source/app/services/trading_workspace/setups.py, 对应测试]
forbidden_paths: [旧 research_opportunity/strategy_*（历史解释不动）, workers, 前端]
goal: 趋势回调/突破复测两类规则的多空条件（算法合同 §14 候选规则表逐条实现：
      冻结基准/等待区域/观察触碰/确认触发/候选保护边界/追价上限/目标几何/净收益风险筛选
      >=2），research_only 标记；正反例真值表
acceptance: [G-O01 两策略×多空×profile≥80组正反例]
stop_conditions: [需要改公共合同, 发现参数需用户拍板]
```

### W2-B p03-2-episode-lifecycle
```yaml
task_id: W2-B-p03.2-episode
depends_on: [W2-B-p03.1-setups]
allowed_paths: [source/app/services/trading_workspace/lifecycle.py, 对应测试]
goal: episode 身份、状态迁移（watching→armed→triggered→expired/invalidated/closed）、
      重复尝试计数、期限管理（A13 候选时间参数）、终态不可复活、休市/故障不算价格条件失败
acceptance: [G-O02 全边覆盖+复活0, G-O03 期限边界]
```

### W2-A p01-2-weekly-k-publication（依赖 W0-A 缺口结论）
```yaml
task_id: W2-A-p01.2-weekly-k
depends_on: [W1-A-p01.1-catalog-profiles]
allowed_paths: [source/app/services/trading_workspace/series_publication.py, 对应测试]
goal: 周一 00:00 UTC 起 7 完整日线聚合（复用 research_horizons 已验证规则，解除
      ResearchSeries 硬编码的发布侧）、缺日整周失效、市场日历收盘规则接口
acceptance: [G-D02 OHLC/边界手算一致]
```

### W2-C p05-2-real-api-wiring
```yaml
task_id: W2-C-p05.2-real-api
depends_on: [W2-B-p03.1, W2-M-projection-rest]
goal: 工作区接真实投影 API、图表/计划/快速切换（G-U02 身份匹配、G-P03 压力）
acceptance: [G-U02, G-U03, G-P03]
```

## 运行事件日志

- 2026-11-16 W1-B 首实例挂起（25 分钟无工具活动，供应商不稳同款），已停止并重派；产物文件无损失（features.py 尚未写出）。
- 2026-11-16 08:45-08:48 **供应商事件**：9 个代理（T1-T5、FIX-1/2、金融/证据审查）在同一分钟集体悬死（模型请求无响应）。已全部停止并按文件现场恢复：
  半成品保留有效者续跑（T5 四文件+write_journal、T2 四 schema、T4 indicator_monitoring、T1 sync_pipeline）；无半成品者重派（T3、FIX-1/2）；
  **金融审查报告已完整**（6 节含 P0/P1 与黄金修复五点复核，代理仅差汇报），不需重跑；证据审查按 4 个已留证据目录打捞续跑。
  运行中未受影响：W1-C（无挂起通知，静态目录已建）、W1-B 重派实例。
- 2026-11-16 供应商事件后恢复派发共 8 槽（T1/T2/T4/T5 续跑、T3/FIX-1/FIX-2 重派、证据审查打捞）。
- 2026-11-16 **根因确认**：所谓"供应商事件"实为 5 小时计划用量上限（T3 失败消息明示
  reset at 11:40:18Z = 北京 19:40）。8 个恢复槽在耗尽窗口内无法工作，已全部停止保配额。
  **19:42 已排定自动恢复**（恢复卡：`recovery-dispatch-20261116.md`，10 张任务卡含半成品现场）。
- 2026-11-16 主线趁余量完成金融审查两个 P1 修复（M 亲自）：
  P1-1 research.css 主次面板解释提示桌面隐藏 → `:not(.research-horizon-notice)` 排除；
  P1-2 formatSourceAge null→「更新时间待确认」（Number(null)===0 伪 0 秒残留）。
  守卫 `tests/test_financial_audit_p1_fixes.py` 3 项 + 既有 35 项全绿。

## 度量（方案 §10，集成时填写）

| 任务 | 排队 | 实现 | 测试 | 修复 | 集成 |
|---|---|---|---|---|---|
| W1-B | | | | | |
| W1-A | | | | | |
| W1-C | | | | | |

## P08 传统资产（2026-11-17 完成）

| 项 | 状态 | 证据 |
|---|---|---|
| P08.1 美股交易日历 | 完成 | equity_calendar.py 1412 行 / 65 测：NYSE 2026-2028 官方核验（10/10/9 假日、2/1/2 半日），≤2025 与 ≥2029 明确 not_registered 拒载；半日=D1 根不缺口；DST 走 zoneinfo 不硬编码偏移；六类分区（present/missing/pending/closed/unexpected_bar_days/beyond_boundary_days）并校验并集覆盖 |
| P08.1 集成闭合 | 完成 | NYSE 日历注册进 series_publication.CALENDAR_REGISTRY（register_calendar + 延迟 import 避免环依赖）；resolve_calendar("nyse-us") 可用且与 equity 模块同一实现；未注册 id 仍拒 |
| P08.2 商品换月 | 未实施 | contract_roll_schedule 仅占位（status=not_implemented），需真实合约日历 |
| P08.3/P08.4 | 未实施 | 依赖首批商品/美股工具的真实来源选定（用户待定项） |

**日历能力边界（如实）**：仅 2026/2027/2028 三个自然年；跨 2025-2026 或 2028-2029
的周边界会因一侧未登记而被拒绝，不会产出伪造的「5 天完整周」。官方年度表不含
临时休市（国葬/极端天气），需新增登记修订而非外推。

## P11 阻断项闭合进度（2026-11-17 03:30）

| # | 阻断项 | 状态 | 交付 |
|---|---|---|---|
| P0#3 | G-S01—S04 发布/写锁边界 | **闭合** | publication.py 1613 行 / 41 测；100 同 scope→1 任务、4 故障注入点保完整版本、7 类失败 LKG 100%、20 读×10 写 0 锁错误（实测 614 读）；修 3 个真实缺陷 |
| P0#4 | G-D03 PIT 重算一致性 | **闭合** | test_...pit_consistency.py 4 测 11 秒：四层各 100%（1000/3000/3200/1271 样本），未来事实混入 0，PIT_SEED 可复现 |
| P0#5 | 导航入口 + /traditional 门禁 | **闭合** | 侧栏「交易工作区」双入口、main.js 第二 pageId、verify_pages 登记 |
| P0#1 | 机会产出链路 | 在飞 | history_assembly.py（ResearchHistory 装配） |
| P0#2 | 9 模块无消费者 | 部分 | publication 已接入设计；budget/lifecycle/events/flow/options/rule_grades 待接线 |
| P06.2 | 环境摘要 | **闭合** | market_context.py 1789 行 / 53 测：三组各恰好 3 核心值（折叠项字段全等、folded_keys 恒下发）、事件时间线四条相关性分支、summary ≤3、无零填充 |
| P07.2 | 链上成本线 | **闭合** | onchain_context.py 1825 行 / 79 测；资产隔离四道硬闸 |
| P08.1 | 传统资产日历 | **闭合** | equity_calendar.py 1412 行 / 65 测；NYSE 2026-2028 官方核验 |
| P05.3 | LKG/取消/快速切换 | **闭合** | 五态相位 + request gate 票号 + LKG 保护；修跨标的身份泄漏 |
| P09.4 | 规则等级 | **闭合** | rule_grades.py 20 测：只降不升、证据不足禁声明优势 |

仍待处理：P0#2 模块接线、P06.2、P07.4 ETH/山寨币、P03.4 影子对照、P09.1—P09.3 回放消融、
G-P01—P04 性能、G-M01—M04 退役校验、P10 退役（0/10）、P11 总验收。

## P1 阻断项在飞（2026-11-17 09:00）

| # | 阻断项 | 代理 | 目标文件 |
|---|---|---|---|
| P1#8 | P07.4 ETH 与山寨币逐个开通 | **完成** `a77956c` | instrument_universe.py 120 测：能力矩阵显式登记、未登记 raise、btc_only 隔离、not_available 带 gap_code |
| P1#10 | P03.4 新旧结果影子对照（G-V01） | **判定器完成** `dc894a6` | shadow_compare.py 54 测：四类差异互斥、不可比单列、门禁三条件；旧链对接未完成 |
| P1#11 | P09.1—P09.3 回放/消融/成本压力 | **完成** `a30f4c6` | replay.py 2657 行 / 76 测：purge+embargo、消融三组、2 倍成本、预算竞争、insufficient_sample；每份报告 edge_claim=none |

三项共用纪律：不伪造真实结论；无真实数据的能力标 not_available / insufficient_sample；
真实纵向案例与收益有效性结论需真实样本积累，不在本轮宣称完成。

## P1 收口（2026-11-17 10:30）

三项 P1 已完成判定器/框架层：P07.4 标的宇宙（120 测）、P03.4 影子对照（54 测，待接旧链）、
P09 回放框架（76 测，不产出收益结论）。剩余 P0#2 接线在飞（market_context/events 进端点），
P2（G-P/G-M 门禁、运行器统一）与 P10/P11 收口待办。
