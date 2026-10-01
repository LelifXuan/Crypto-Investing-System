# 11 — ACCESSIBILITY AUDIT（可访问性审计）

- 本轮运行证据: `a11y_scan.py` 全页扫描 → **0 FAIL / 0 WARN**（report: tests/screenshots/a11y_report.json，2026-10-02，BASE_URL=:8003）。
- 既有守卫: `test_dropdown_a11y.py`、10 个 canvas aria-label、抽屉焦点圈/顶栏避让、Escape 分层（overlayCoordinator）。

## U7 对比度矩阵（挂账项）

- **本轮未产出全组合对比度报告**（tertiary 主 token 4.85:1 已达标;小字/透明背景组合仍需逐个测量）。状态: **NEEDS RUNTIME VERIFICATION**——建议 Codex 实施前先写批量对比度扫描（扩展现有 a11y_scan）,以报告数据而非目测定论。此为技术债 U7 的继续,不新立 Finding。

## 键盘/焦点

- 结构性确认: FAB keydown 直切（移动端空格修复）、抽屉焦点圈、Escape 层级统一。
- **系统性键盘走查（Tab 全流程）本轮未执行** → NEEDS RUNTIME VERIFICATION。依据既有守卫与扫描 0 warn,风险评级低,但不冒充已验证。

## Reading order / aria

- 页面标题层级: h1 全站唯一且 20px（metrics 证实）;分组标题 h2/nav aria-labelledby（模板确认）。
- 图表替代: 既有 10 个 canvas aria-label;本轮新增图表（周期机会/期限锚点等）**未逐一复核** → 随 U7 一并列入 Codex 补验清单。
- 地图/矩阵类（15 格矩阵）: 格子为独立可聚焦元素（结构确认）;更新中格不可聚焦（设计使然,见 02 页 Observation）。

## 结论

自动化扫描全绿 + 既有守卫体系完整;两个待验区（全组合对比度、键盘全流程走查）如实挂起,均为既知挂账项的延续,不是本轮新发现问题。
