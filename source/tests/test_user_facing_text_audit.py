from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_audit_catches_forbidden_text(tmp_path):
    test_file = tmp_path / "test_op_file.py"
    test_file.write_text(
        "print('若综合仍偏多，说明其他系统仍在抵消该负面信号。')",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "audit_user_facing_text.py"), str(test_file)],
        capture_output=True,
        text=True,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 1
    assert "FAIL" in output or "failures" in output.lower()


def test_audit_success_on_clean_text(tmp_path):
    test_file = tmp_path / "test_clean.py"
    test_file.write_text(
        "经典图形已跌破下沿，局部结构转弱。系统已将多头执行权限降级为仅观察。",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "audit_user_facing_text.py"), str(test_file)],
        capture_output=True,
        text=True,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0
    assert "0 failures" in output


def test_glossary_exemption_is_relative_and_does_not_hide_operational_text(tmp_path, monkeypatch):
    from tools import audit_user_facing_text as audit

    monkeypatch.setattr(audit, "ROOT", tmp_path)
    glossary = tmp_path / "app/static/core/knowledgeExtended.js"
    glossary.parent.mkdir(parents=True)
    glossary.write_text(
        "系统输出单个机会的建议比例；用户自行结合已有敞口在OKX决定是否开仓。",
        encoding="utf-8",
    )
    assert not audit.scan_file(glossary.resolve())
    with glossary.open("a", encoding="utf-8") as stream:
        stream.write("\n用户自行判断交易方向。")
    issues = audit.scan_file(glossary)
    assert len(issues) == 2 and all(":2 " in issue for issue in issues)
    operational = tmp_path / "app/static/pages/test.js"
    operational.parent.mkdir(parents=True)
    operational.write_text("用户自行判断交易方向。", encoding="utf-8")
    assert any(issue.startswith("[FAIL]") for issue in audit.scan_file(operational))


def test_unreadable_explicit_input_is_not_a_clean_audit(tmp_path):
    from tools.audit_user_facing_text import scan_file

    assert scan_file(tmp_path / "missing.py")[0].startswith("[FAIL]")
