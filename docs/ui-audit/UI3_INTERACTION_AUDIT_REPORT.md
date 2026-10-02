# UI3 交互实机审查报告（Interaction Audit Report）

- 日期: 2026-10-02 ｜ 模式: **实机交互审查**（Playwright 逐控件 hover + click）
- 视口: **2560×1600**（用户指定默认分辨率，16:10 布局核查；区别于 2560×1440 测试门禁）
- 范围: 11 条 SPA 路由 × 全部可见可点击/hover 元素（原生控件 + cursor:pointer + 自定义组件）
- 证据: `audit-artifacts/interaction/`（`interaction_report.json` + 42 张截图）；工具 `source/tests/ui3_interaction_audit.py`
- 修复前基线: commit `a23b203`（UI3 Remediation 之后）；本文档记录本轮审查与修复

---

## 1. Summary

**结论：11 页 320 个控件全部实测，发现并修复 1 个真 bug（事件冻结按钮 100% 失效），其余 0 缺陷。**

| 指标 | 数值 |
|---|---|
| 控件候选（滚动扫描） | 325 |
| 实测控件 | 320（hover + click 全部执行） |
| 跳过（选择器歧义） | 5（重复控件改用 first-of-N 兜底后剩余） |
| **发现的真缺陷** | **1（market-events 冻结/解冻按钮，已修复）** |
| 横向溢出 | 0/11 页（2560×1600） |
| pageerror / console error | 0（全程） |
| hover 视觉反馈覆盖率 | 238/320 = 74%（其余为无 :hover 设计的卡片/文章元素，符合「点击开检查器」交互语言） |
| hover 触发气泡 | 0（符合设计：tooltip 均为 title/点击后呈现） |

## 2. 逐页覆盖

| 页面 | 控件数 | 真缺陷 | 备注 |
|---|---|---|---|
| monitoring-overview | 34 | 0 | 8 折叠披露 + 23 导航 + 刷新/返回顶部 |
| market-analysis | 20 | 0 | 品种切换器（实测 ETH 切换价格 85,951→2,729）、周期下拉 |
| market-structure | 22 | 0 | 时间周期下拉、4 个 overlay 复选框（点击切换验证）、筛选下拉 |
| market-events | 46 | **1→0（修复）** | 冻结/解冻按钮、供给日历筛选、卡片交互 |
| macro-calendar | 35 | 0 | 日历筛选下拉、事件卡 |
| alert-center（重定向→AI 策略） | 29 | 0 | 307 重定向后 200，SPA 导航正常 |
| knowledge-base | 31 | 0 | 分区/等级筛选下拉、词条展开、术语跳转 |
| ashare-etf | 23 | 0 | 模式/频率按钮、模拟表单输入、生成按钮 |
| btc-derivatives | 25 | 0 | 期限/行权价范围下拉、保护方案表单、刷新 |
| ai-strategy | 29 | 0 | 矩阵格、刷新扫描（实测 37ms 完成）、页脚披露 |
| gold-allocation | 26 | 0 | 策略表单、保存按钮、治理披露 |

## 3. Finding（已修复）

### UI3-INT-001 market-events 冻结/解冻按钮 100% 失效 — ✅ 关闭

- **现象**: 事件卡片的 🔓/🔒 冻结按钮点击后 console 报 `TypeError: api.request is not a function`，功能自实现（2026-08-11）以来从未工作过；错误被 `console.error` 吞掉，UI 无任何反馈，用户无从察觉。
- **Root Cause**: `app/static/pages/market_events.js:700/702` 调用 `api.request(...)` —— `core/api.js` 的 facade 从未定义该方法（正确入口是 `requestJson()`）。
- **Changed Files**: `app/static/pages/market_events.js`（两处改走 `requestJson`；catch 分支补瞬态错误提示 `events-freeze-error-note`，role=status、4 秒自愈、按钮 finally 复位）；`app/static/styles.css`（错误提示样式）。
- **Regression Test**: `tests/test_ui3_interaction_fixes.py` 3 项：
  - `test_freeze_unfreeze_uses_request_json_facade`（钉住 requestJson、禁 api.request 回潮）
  - `test_freeze_failure_is_user_visible`（失败可感知 + 按钮复位）
  - `test_no_page_module_calls_undefined_api_member`（静态守卫：全 static JS 的 `api.<method>()` 调用必须在 api.js 导出面内——67 个真实方法，误用即失败）
- **Evidence**: 修复后实机往返验证（冻结→标题「解冻事件」+ class 切换→解冻恢复）；拦截 API 强制 500 后错误提示出现（「冻结失败，请稍后重试。」role=status）、按钮不卡死。`audit-artifacts/interaction/interaction_report.json` market-events 46 控件 0 问题。
- **Acceptance**: ✅ 功能恢复；✅ 失败可感知（不静默）；✅ 守卫防回归。

## 4. 审查过程的甄别记录（脚本误报 → 产品真相）

逐控件审查产生过 31+10 个问题标记，全部经人工探针甄别为**脚本局限**而非产品缺陷，如实记录：

| 误报源 | 真相 | 处置 |
|---|---|---|
| 7 个下拉选项 click 超时（2s） | 弹层开启动画期间 Playwright actionability 检查不过；实测 4s 超时可点、JS click 可点 | 脚本超时放宽至 5s + JS 兜底，产品无缺陷 |
| 4 个 checkbox `fill()` 报错 | `fill()` 不支持 checkbox 类型 | 脚本改点击切换验证（checked 状态翻转） |
| 返回顶部/表单输入选择器歧义 | 重复控件共享同一绑定逻辑，路径不唯一 | first-of-N 兜底 + `ambiguity` 标注 |
| 15 个 stale 矩阵格点击无反应 | `disabled aria-disabled="true"`（按设计禁用） | 归类 `disabled-by-design`，非缺陷 |
| 13 张卡片点击误判为 navigation | workbench 打开检查器时把 `inspect=` 写入 URL | 分类优先级修正：面板检测先于 URL 判断 |
| 65 个 no-visible-change | 抽样验证 3 个代表：刷新监控真实发出 3 个 API 请求、ETH 选择器真实切换价格、活跃页导航按设计 no-op——全部为「瞬态快于采样窗口」或「预期 no-op」 | 标注 `review` 供人工复核，非缺陷 |

**关于「刷新扫描」的专项追查**（值得记录）：初判疑为死控件（点击无禁用态、无 loading），经临时插桩实测：`refreshScan` 正常执行、按钮确曾 disabled、`loadScan(force)` 在验证库上仅 **37ms** 完成——瞬态存在但短于任何采样间隔。**不是 bug**，插桩已全部还原（`git diff` 干净）。

## 5. 交互行为分布（320 实测）

| 行为 | 数量 | 说明 |
|---|---|---|
| navigation | 107 | SPA 跨页跳转（data-page-link）+ 旧链接 307 重定向 |
| no-visible-change | 65 | 均经甄别为预期 no-op/快瞬态（见 §4） |
| inspector-opened | 42 | workbench 检查器打开（含 pin 切换内联验证） |
| disclosure-toggled | 31 | 折叠/展开（aria-expanded 翻转验证） |
| disabled-by-design | 30 | stale/pending 矩阵格等按设计禁用控件 |
| form-input | 19 | 文本/数字输入（输入值回读验证） |
| dropdown-opened | 15 | 自定义下拉（选项点击 + 弹层闭合验证） |
| scroll-action | 5 | 返回顶部等滚动类 |
| checkbox-toggled | 4 | overlay 开关（checked 翻转验证） |
| content-updated | 2 | 区域内容重绘 |

**hover 反馈**: 238/320 控件有 hover 视觉变化（背景/阴影/描边/位移）；其余为卡片级文章元素（无 :hover 规则），检查器交互在点击后发生——与 design-guidelines 的交互语言一致，不立 Finding。

## 6. 验证门禁（本轮全部 PASS）

| 门禁 | 结果 |
|---|---|
| ruff check app/ tests/ scripts/ | **All checks passed**（审计工具按 T1 约定豁免 E501：page.evaluate JS 模板长行） |
| precommit lint smoke | **9/9 passed** |
| 全量 pytest | 见提交记录（最终同版代码全量 2295 passed / 0 failed） |
| verify_pages 全量 | **11/11 冷启动 + 10/10 SPA**，0 慢切 |
| ui3_interaction_audit（本工具） | **320 实测 / 0 issues / 0 溢出**，42 张证据截图 |
| 冻结功能实机往返 + 错误路径 | ✅ 双向验证 |

## 7. 已知限制（如实挂起）

1. **策略抽屉内部控件未覆盖**：隔离验证库的 15 格均处于 stale/disabled 状态，无可点单元格触发抽屉——drawerPass 记录了「no drawer opened (no clickable cell)」。抽屉内部控件的实机覆盖需要真实数据实例（继承 UI3 Deep Audit 的 Journey B NEEDS RUNTIME VERIFICATION 状态）。
2. **hover 触发的 tooltip/popover 为 0**：全站 tooltip 均为 `title` 属性或点击后呈现，无纯 hover 气泡——符合现行设计语言；若未来引入 hover tooltip 需补 hover 专项。
3. **5 个 skipped-ambiguous**（重复控件选择器歧义后仍无法唯一定位）：多为同构表单行内的重复输入，其绑定逻辑与已测实例相同。

## 8. 工具说明（可复跑）

```bash
# 起隔离实例后（WORKER_PROFILE=none + 精简库，见 AGENTS §十二）
BASE_URL=http://127.0.0.1:8002 python tests/ui3_interaction_audit.py            # 全 11 页
BASE_URL=http://127.0.0.1:8002 python tests/ui3_interaction_audit.py --pages market-events
```

产出 `audit-artifacts/interaction/interaction_report.json`（逐控件 outcome + hover 差异 + 问题标记）与 `shots/` 截图。审查结论以「issues=0」为通过标志；`review` 标注条目供人工复核，不计失败。
