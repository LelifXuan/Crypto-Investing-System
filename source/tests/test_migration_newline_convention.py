"""迁移资源换行口径（2026-11-21，Codex 复核 T06）。

## Codex 的发现

> 两份迁移资源与 FX oracle 的 Git 初始原文均与当前 LF 字节一致，换成 CRLF 精确
> 得到三个旧声明哈希。

即：**原声明值是对的**，错在校验时没有固定换行口径。我最初误判为"资源变了、常量
忘同步"，改了三个声明值——那是让冻结口径迁就检出状态，会让历史 journal 里记录的
哈希失配。已全部还原，改为在校验层做换行规范化。

## 为什么三种资源口径不同

| 资源 | 签名口径 |
|---|---|
| `execution_statements_20261025_v1.json` | CRLF |
| `execution_equity_reports_20261026_v1.json` | CRLF |
| `tests/execution_fx_v1_oracle.py` | CRLF |
| `execution_basis_20261025_v1.json` | LF |
| `execution_cash_20261025_v1.json` | LF |
| `execution_report_inputs_20261026_v1.json` | LF |

而 `.gitattributes` 未固定行尾、`core.autocrlf=false`，检出一律 LF。

## 安全边界（必须守住）

换行规范化只消除 `\\r`，不做任何其它改写：内容改动、行内空白变更、字段顺序调整
都必须让校验失败。下面有专门用例钉住这条边界。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.migration_hash import candidate_digests, matches, matching_digest, to_crlf, to_lf

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "app/db/migrations"

#: (资源文件, 声明哈希, 签名口径)
SIGNED = [
    (
        "execution_statements_20261025_v1.json",
        "f3c418454c3de02a773b519bceade5af8c4953aed542d3b4e2c121de81af4b74",
        "crlf",
    ),
    (
        "execution_equity_reports_20261026_v1.json",
        "1108d9f01f54e3707411c16de18091ea42ace7aa1763f404a7be2fc5c51def49",
        "crlf",
    ),
    (
        "execution_basis_20261025_v1.json",
        "adbca12cf30ee1ef4611cba8f8d68f03a26a9cc4f09c5cae21eeb462365deff2",
        "lf",
    ),
    (
        "execution_cash_20261025_v1.json",
        "980ae567c19acd08b3f90cfa144ab6e6aac141c3730d2912fbb8bc1d40e9eca6",
        "lf",
    ),
    (
        "execution_report_inputs_20261026_v1.json",
        "6ca5c882f943c864786e99df677cdab4be35b434c4d3ac473fa3f37f915ebf93",
        "lf",
    ),
]


@pytest.mark.parametrize("name,declared,convention", SIGNED, ids=lambda v: str(v)[:40])
def test_declared_hash_matches_its_newline_convention(name: str, declared: str, convention: str):
    """声明哈希必须等于其**签名口径**下的字节，两种口径任一相符即可。"""
    raw = (MIGRATIONS / name).read_bytes()
    lf_hash, crlf_hash = candidate_digests(raw)
    expected = lf_hash if convention == "lf" else crlf_hash
    assert expected == declared, (
        f"{name} 在 {convention.upper()} 口径下应为 {declared}，实际 {expected}。"
        "若确实改过资源，需同时更新声明；不要为了通过而改口径。"
    )


@pytest.mark.parametrize("name,declared,_convention", SIGNED, ids=lambda v: str(v)[:40])
def test_matching_digest_is_newline_tolerant(name: str, declared: str, _convention: str):
    """无论磁盘上是 LF 还是 CRLF，都应与声明相符。"""
    raw = (MIGRATIONS / name).read_bytes()
    assert matches(raw, declared)
    assert matching_digest(to_lf(raw), declared) is not None
    assert matching_digest(to_crlf(raw), declared) is not None


@pytest.mark.parametrize("name,declared,_convention", SIGNED, ids=lambda v: str(v)[:40])
def test_content_change_is_still_rejected(name: str, declared: str, _convention: str):
    """安全边界：内容改动必须失败，规范化只容受换行。

    这条与上一条同等重要——如果只测"能通过"，一个把所有字节都忽略的实现也能过。
    """
    raw = (MIGRATIONS / name).read_bytes()
    tampered = raw.replace(b'"version"', b'"version" ', 1)
    assert tampered != raw, "测试自身失效：替换没有命中"
    assert not matches(tampered, declared)


@pytest.mark.parametrize("name,declared,_convention", SIGNED, ids=lambda v: str(v)[:40])
def test_inline_whitespace_change_is_rejected(name: str, declared: str, _convention: str):
    """行内空白不是换行差异，必须拒绝。"""
    raw = (MIGRATIONS / name).read_bytes()
    tampered = raw.replace(b": ", b":  ", 1)
    assert tampered != raw
    assert not matches(tampered, declared)


def test_oracle_frozen_hash_uses_signed_convention():
    """FX oracle 的冻结哈希同样按 CRLF 签名。"""
    raw = (ROOT / "tests/execution_fx_v1_oracle.py").read_bytes()
    _lf_hash, crlf_hash = candidate_digests(raw)
    assert crlf_hash == "a0e41cbe1c27675038a230fb2199166aa8372dbc5dfcb62aede3ac65ad5bc865"


def test_schema_modules_validate_without_newline_assumptions():
    """五个 schema 模块在 LF 检出下都必须能加载资源。"""
    from app.core import (
        execution_basis_schema,
        execution_cash_schema,
        execution_equity_report_schema,
        execution_report_schema,
        execution_statement_schema,
    )

    for module in (
        execution_statement_schema,
        execution_equity_report_schema,
        execution_basis_schema,
        execution_cash_schema,
        execution_report_schema,
    ):
        assert module.resource()["version"] == module.VERSION
