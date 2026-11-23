"""迁移资源哈希的换行口径处理（2026-11-21，Codex 复核 T06）。

同批迁移资源分别按两种换行口径签名：

- ``execution_statements_20261025_v1.json``、``execution_equity_reports_20261026_v1.json``
  按 **CRLF** 签名；
- ``execution_basis``、``execution_cash``、``execution_report_inputs`` 按 **LF** 签名。

而仓库检出一律 LF（``.gitattributes`` 未固定行尾、``core.autocrlf=false``）。因此直接对
磁盘字节取 SHA-256，那两份 CRLF 签名的资源永远不匹配——这正是 Codex 复核 T06 观察到的
现象（原始声明值不假，错在校验时没有固定换行口径）。

处理原则：

1. **不改声明值**。声明是历史签名口径；改它会让同一份原文在不同检出面得出不同身份，
   journal 里已存的哈希随之失配。
2. **校验时容受两种换行口径**。只消除换行差异，不改动任何其它字节：内容改动、空白
   增删、字段顺序调整都会产生新哈希，仍被拒绝。
"""

from __future__ import annotations

import hashlib

_CR = b"\r"
_LF = b"\n"
_CRLF = b"\r\n"


def to_lf(payload: bytes) -> bytes:
    """把任意换行形态还原成纯 LF（消除 CR）。"""
    return payload.replace(_CRLF, _LF).replace(_CR, _LF)


def to_crlf(payload: bytes) -> bytes:
    """把任意换行形态归一为 CRLF。"""
    return to_lf(payload).replace(_LF, _CRLF)


def candidate_digests(payload: bytes) -> tuple[str, str]:
    """同一份内容在两种换行口径下的 SHA-256：``(lf, crlf)``。"""
    return (
        hashlib.sha256(to_lf(payload)).hexdigest(),
        hashlib.sha256(to_crlf(payload)).hexdigest(),
    )


def matching_digest(payload: bytes, declared: str) -> str | None:
    """返回与 ``declared`` 相符的那一种口径的哈希；都不符返回 ``None``。"""
    target = str(declared or "").strip().lower()
    if not target:
        return None
    for digest in candidate_digests(payload):
        if digest == target:
            return digest
    return None


def matches(payload: bytes, declared: str) -> bool:
    """这份字节（任一换行口径）是否与冻结声明一致。"""
    return matching_digest(payload, declared) is not None


def declared_or_raw_digest(payload: bytes, source_text: str) -> str:
    """按 ``source_text`` 里声明的 ``RESOURCE_SHA256`` 选定换行口径。

    交付校验器（``verify_portable_package`` / ``build_private_portable``）拿到的是
    **打包内**的资源字节与 schema 源码。它们需要回答两个问题：
    "资源内容是否被改过" 和 "元数据里记的哈希是否就是这份资源"。

    用声明值来选定口径，是这里唯一正确的锚点：声明值代表该资源的历史签名口径，
    如果两种口径都不符，说明内容真的变了——此时返回原始字节哈希，让上层的不等判断
    照常触发。
    """
    import re

    declared = re.findall(r'^RESOURCE_SHA256 = "([a-f0-9]{64})"', source_text, flags=re.M)
    target = declared[0] if len(declared) == 1 else None
    if target:
        matched = matching_digest(payload, target)
        if matched:
            return matched
    return hashlib.sha256(payload).hexdigest()
