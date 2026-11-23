"""迁移资源的 checksum 必须与 schema 模块声明一致（2026-11-21）。

## 为什么需要这条守卫

`app/core/*_schema.py` 每个模块声明 ``VERSION`` + ``RESOURCE_SHA256``，指向
``app/db/migrations/*.json`` 的冻结原文。交付门禁（``build_private_portable``）会核对
二者一致，不一致直接拒绝打包。

真实发生过两次：资源被更新、常量忘同步，结果是 43 项 portable 测试 + 2 项 delivery
测试连续失败，而且因为报错在打包脚本深处，很容易被当成"无关既有失败"放着不管。

这条测试把该核对提前到单测层：**改动迁移资源却忘了同步 checksum，会在这里当场失败**，
不会再拖到交付阶段才发现。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from app.core.migration_hash import candidate_digests

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = ROOT / "app/core"
MIGRATIONS = ROOT / "app/db/migrations"


def _declared() -> list[tuple[str, str, str | None]]:
    """扫描所有声明 RESOURCE_SHA256 的 schema 模块 → (模块名, 版本, checksum)。"""
    found: list[tuple[str, str, str | None]] = []
    for path in sorted(SCHEMA_DIR.glob("*_schema.py")):
        text = path.read_text(encoding="utf-8")
        checksum = re.search(r'^RESOURCE_SHA256 = "([a-f0-9]{64})"', text, flags=re.M)
        if checksum is None:
            continue
        version = re.search(r'^VERSION = "([^"]+)"', text, flags=re.M)
        found.append((path.name, version.group(1) if version else None, checksum.group(1)))
    return found


def _resource_for(version: str | None) -> Path | None:
    if not version:
        return None
    for asset in MIGRATIONS.glob("*.json"):
        try:
            payload = json.loads(asset.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        if payload.get("version") == version:
            return asset
    return None


def test_every_declared_schema_finds_its_resource():
    """版本号必须能在 migrations 里找到唯一对应文件（拼写错误立即暴露）。"""
    declared = _declared()
    assert declared, "没有扫描到任何 RESOURCE_SHA256 声明，守卫失效"
    for module, version, _checksum in declared:
        assert version, f"{module} 缺 VERSION 常量"
        assert _resource_for(version) is not None, f"{module} 的版本 {version} 没有对应资源文件"


@pytest.mark.parametrize("module,version,checksum", _declared(), ids=lambda v: str(v)[:40])
def test_declared_checksum_matches_resource_bytes(module: str, version: str, checksum: str):
    """声明的 SHA-256 必须与资源内容一致（按签名换行口径比对）。

    2026-11-21 修正：这批资源分别按 CRLF / LF 签名，而检出一律 LF
    （`.gitattributes` 未固定、`core.autocrlf=false`）。直接对磁盘字节取哈希会把
    CRLF 签名的那几份误判为"内容被改"，进而诱使别人去改声明值——那等于让冻结
    口径迁就检出状态。这里改用规范化比对（只消除换行），内容改动仍会被拒绝。

    失败时的正确处置：确认资源改动是有意的 → 更新常量；否则 → 还原资源。
    **不要**为了通过而更改比对口径。
    """
    asset = _resource_for(version)
    assert asset is not None, f"{module}: 找不到版本 {version} 的资源"
    raw = asset.read_bytes()
    lf_hash, crlf_hash = candidate_digests(raw)
    assert checksum in (lf_hash, crlf_hash), (
        f"{module} 的 RESOURCE_SHA256 与 {asset.name} 不一致：\n"
        f"  声明       {checksum}\n"
        f"  LF 口径    {lf_hash}\n"
        f"  CRLF 口径  {crlf_hash}\n"
        "资源变更是有意的就同步常量，否则还原资源。"
    )


# ---------------------------------------------------------------------------
# 同族的第三种：测试里写死某个文件的 SHA-256 当"冻结原文"证据
#
# `test_execution_rational_fx` 曾把 oracle 文件的哈希写成常量，但那个常量与文件
# 实际字节从不一致（文件在 HEAD 就是 414ddc7b…，断言写的是 a0e41cbe…），于是这条
# "保护历史原文"的守卫本身从未通过。写死哈希本身是合理做法，但必须与实际一致。
# ---------------------------------------------------------------------------


def _frozen_hash_assertions() -> list[tuple[str, Path, str]]:
    """扫描测试里 ``sha256(<某个 .py>.read_bytes()) == "<64 hex>"`` 形态的断言。"""
    import ast

    found: list[tuple[str, Path, str]] = []
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare) or len(node.comparators) != 1:
                continue
            right = node.comparators[0]
            if not (isinstance(right, ast.Constant) and isinstance(right.value, str)):
                continue
            digest = right.value
            if not re.fullmatch(r"[a-f0-9]{64}", digest):
                continue
            # 找 with_name("x.py") 里的文件名
            target: str | None = None
            for inner in ast.walk(node.left):
                if isinstance(inner, ast.Constant) and isinstance(inner.value, str):
                    if inner.value.endswith(".py"):
                        target = inner.value
            if target:
                found.append((path.name, ROOT / "tests" / target, digest))
    return found


@pytest.mark.parametrize(
    "test_file,asset,digest",
    _frozen_hash_assertions(),
    ids=lambda value: str(value)[:48],
)
def test_frozen_file_hash_assertions_match_reality(test_file: str, asset: Path, digest: str):
    """写死的文件哈希必须等于该文件当前字节——否则这条"冻结"守卫从未生效。"""
    assert asset.is_file(), f"{test_file} 引用的 {asset.name} 不存在"
    actual = hashlib.sha256(asset.read_bytes()).hexdigest()
    assert actual == digest, (
        f"{test_file} 冻结的 {asset.name} 哈希与实际不一致：\n"
        f"  断言 {digest}\n  实际 {actual}\n"
        "文件变更是有意的就更新断言，否则还原文件。"
    )
