from __future__ import annotations

import hashlib
import re

_CJK_PATTERN = re.compile(r"[\u3040-\u309f\u30a0-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_ENGLISH_PATTERN = re.compile(r"[A-Za-z]{3,}")
_WHITESPACE_PATTERN = re.compile(r"\s+")

LOCAL_GLOSSARY = {
    "Bitcoin": "比特币",
    "BTC": "BTC",
    "Ethereum": "以太坊",
    "ETH": "ETH",
    "stablecoin": "稳定币",
    "stablecoins": "稳定币",
    "ETF": "ETF",
    "spot ETF": "现货 ETF",
    "futures": "期货",
    "funding": "资金费率",
    "open interest": "未平仓量",
    "liquidation": "爆仓",
    "inflows": "资金流入",
    "outflows": "资金流出",
    "exchange": "交易所",
    "regulatory": "监管",
    "macro": "宏观",
}


def is_legacy_glossary_result(source: str, translated: str) -> bool:
    """Recognize the exact old fallback, without rejecting translated brand names."""
    if not isinstance(translated, str) or len(re.findall(r"[A-Za-z]{3,}", translated)) < 3:
        return False
    fallback = source
    for original, replacement in sorted(LOCAL_GLOSSARY.items(), key=lambda item: -len(item[0])):
        fallback = re.sub(rf"\b{re.escape(original)}\b", replacement, fallback, flags=re.IGNORECASE)
    return normalize_segment(fallback) != normalize_segment(source) and normalize_segment(
        fallback
    ) == normalize_segment(translated)


def looks_like_english(text: str | None) -> bool:
    if not text or not text.strip():
        return False
    if _CJK_PATTERN.search(text):
        return False
    return bool(_ENGLISH_PATTERN.search(text))


def is_probably_mojibake(text: str | None) -> bool:
    if not text:
        return False
    has_cjk = bool(_CJK_PATTERN.search(text))
    has_non_ascii = any(ord(ch) > 127 for ch in text)
    return has_non_ascii and not has_cjk


def normalize_segment(text: str) -> str:
    collapsed = _WHITESPACE_PATTERN.sub(" ", (text or "").strip())
    return collapsed


def normalized_text_hash(text: str) -> str:
    return hashlib.sha256(normalize_segment(text).encode("utf-8")).hexdigest()
