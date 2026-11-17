"""P07.4 测试：可开通标的清单与按标的能力解析（G-D01 / G-U02）。

覆盖任务卡 P07.4 的每一项硬约束：

G-D01（标的身份完整、跨身份混用 0 次）
- 每个登记条目的 instrument_id/资产/venue/product/报价/结算币非空且市场为 crypto；
- 同 instrument_id 登记不同能力事实被拒（同名不同产品反例）；
- 五能力必须逐项显式登记：缺任一能力、缺依据、partial/not_available 缺缺口说明均拒绝；
- profile_ids 必须指向 profiles.PROFILE_IDS 里真实存在的视图。

G-U02（切换后身份匹配、BTC 专属模块不流入其他资产）
- ``btc_only`` 作用域只允许出现在 BTC 上；非 BTC 出现即 ``CapabilityLeakError``；
- 非 BTC 条目正文引用 BTC 专属指标 token（STH/LTH 已实现价格、STH-SOPR、成本距离、
  BTC 成本线）同样拒绝——"连能力声明都登记不进去"；
- 全部非 BTC 标的解析结果 ``btc_exclusive_capabilities`` 恒为空、
  ``cross_asset_reuse`` 恒 False。

未登记标的
- 明确抛 ``UnknownInstrumentError``，**不返回默认全集**（不按资产类别推断能力）。

状态与依据一一对应
- 三种状态（ready/partial/not_available）都必须有非空 evidence；
- ``not_available`` 必须有 gap_code + 原因；``partial`` 必须有 gap_code 或限制说明；
- ``kind="source"/"test"`` 的依据文件真实存在（依据不能编）；
- ``kind="doc"`` 依据指向仓库内真实文档。

纵向案例
- 所有条目 ``vertical_case == "not_delivered"``；构造登记时声称已交付会被拒绝。
  能力登记 ≠ 标的开通，测试不得把寄存器当真实纵向案例。
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from app.services.trading_workspace.instrument_universe import (
    ASSET_SCOPE_BTC_ONLY,
    ASSET_SCOPE_PER_ASSET,
    BTC_EXCLUSIVE_METRIC_TOKENS,
    BUILTIN_REGISTRATIONS,
    CAPABILITY_EVENTS,
    CAPABILITY_FLOW,
    CAPABILITY_ONCHAIN,
    CAPABILITY_OPTIONS,
    CAPABILITY_ORDER,
    CAPABILITY_STRUCTURE,
    INSTRUMENT_UNIVERSE,
    INSTRUMENT_UNIVERSE_VERSION,
    OBSERVED_ARCHIVE_COVERAGE,
    PROFILE_ASSET_DIMENSION,
    STATUS_NOT_AVAILABLE,
    STATUS_PARTIAL,
    STATUS_READY,
    STATUSES,
    VERTICAL_CASE_NOT_DELIVERED,
    CapabilityContractError,
    CapabilityEntry,
    CapabilityLeakError,
    CapabilityRegistrationConflict,
    CapabilityUnavailableError,
    EvidenceRef,
    InstrumentRegistration,
    InstrumentUniverse,
    btc_exclusive_capabilities,
    capability_matrix,
    observed_coverage,
    profile_applicability,
    require_capability,
    resolve_instrument_capabilities,
)
from app.services.trading_workspace.profiles import PROFILE_IDS, UnknownInstrumentError

# 仓库布局：本文件在 source/tests/ 下，source/ 是 app 与 tests 的父目录。
SOURCE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SOURCE_ROOT.parent

INSTRUMENT_IDS = tuple(registration.instrument_id for registration in BUILTIN_REGISTRATIONS)
NON_BTC_INSTRUMENT_IDS = tuple(
    registration.instrument_id
    for registration in BUILTIN_REGISTRATIONS
    if registration.asset != "BTC"
)

#: P07.4 首版能力矩阵的**冻结期望**（能力 × 标的 → 状态）。
#: 任何状态变更都必须与真实来源接入同步修改本表——这是特性，不是冗余：
#: "有原始 K 线"或"有 catalog 行"不能悄悄把 not_available 改成 ready。
EXPECTED_STATUSES: dict[str, dict[str, str]] = {
    "btc-usdt-perp": {
        CAPABILITY_STRUCTURE: STATUS_READY,
        CAPABILITY_FLOW: STATUS_READY,
        CAPABILITY_ONCHAIN: STATUS_PARTIAL,
        CAPABILITY_OPTIONS: STATUS_READY,
        CAPABILITY_EVENTS: STATUS_READY,
    },
    "eth-usdt-perp": {
        CAPABILITY_STRUCTURE: STATUS_READY,
        CAPABILITY_FLOW: STATUS_READY,
        CAPABILITY_ONCHAIN: STATUS_PARTIAL,
        CAPABILITY_OPTIONS: STATUS_NOT_AVAILABLE,
        CAPABILITY_EVENTS: STATUS_READY,
    },
    "hype-usdt-perp": {
        CAPABILITY_STRUCTURE: STATUS_READY,
        CAPABILITY_FLOW: STATUS_READY,
        CAPABILITY_ONCHAIN: STATUS_PARTIAL,
        CAPABILITY_OPTIONS: STATUS_NOT_AVAILABLE,
        CAPABILITY_EVENTS: STATUS_READY,
    },
    "okb-usdt-perp": {
        CAPABILITY_STRUCTURE: STATUS_READY,
        CAPABILITY_FLOW: STATUS_READY,
        CAPABILITY_ONCHAIN: STATUS_NOT_AVAILABLE,
        CAPABILITY_OPTIONS: STATUS_NOT_AVAILABLE,
        CAPABILITY_EVENTS: STATUS_PARTIAL,
    },
    "sol-usdt-perp": {
        CAPABILITY_STRUCTURE: STATUS_NOT_AVAILABLE,
        CAPABILITY_FLOW: STATUS_NOT_AVAILABLE,
        CAPABILITY_ONCHAIN: STATUS_NOT_AVAILABLE,
        CAPABILITY_OPTIONS: STATUS_NOT_AVAILABLE,
        CAPABILITY_EVENTS: STATUS_PARTIAL,
    },
    "bnb-usdt-perp": {
        CAPABILITY_STRUCTURE: STATUS_NOT_AVAILABLE,
        CAPABILITY_FLOW: STATUS_NOT_AVAILABLE,
        CAPABILITY_ONCHAIN: STATUS_NOT_AVAILABLE,
        CAPABILITY_OPTIONS: STATUS_NOT_AVAILABLE,
        CAPABILITY_EVENTS: STATUS_PARTIAL,
    },
    # P08 传统首批：结构 READY（OKX 现货真实 K 线），其余不可用/部分。
    "xqqq-usdt": {
        CAPABILITY_STRUCTURE: STATUS_READY,
        CAPABILITY_FLOW: STATUS_NOT_AVAILABLE,
        CAPABILITY_ONCHAIN: STATUS_NOT_AVAILABLE,
        CAPABILITY_OPTIONS: STATUS_NOT_AVAILABLE,
        CAPABILITY_EVENTS: STATUS_PARTIAL,
    },
    "xaut-usdt": {
        CAPABILITY_STRUCTURE: STATUS_READY,
        CAPABILITY_FLOW: STATUS_NOT_AVAILABLE,
        CAPABILITY_ONCHAIN: STATUS_NOT_AVAILABLE,
        CAPABILITY_OPTIONS: STATUS_NOT_AVAILABLE,
        CAPABILITY_EVENTS: STATUS_PARTIAL,
    },
}

#: 因无真实来源而标 not_available 的能力（汇报口径，不得宣称已开通）。
EXPECTED_NOT_AVAILABLE: dict[str, tuple[str, ...]] = {
    instrument_id: tuple(
        capability
        for capability in CAPABILITY_ORDER
        if statuses[capability] == STATUS_NOT_AVAILABLE
    )
    for instrument_id, statuses in EXPECTED_STATUSES.items()
}


# ---------------------------------------------------------------------------
# 构造样本（明确标注为构造：这些不是真实纵向案例）
# ---------------------------------------------------------------------------

SYNTHETIC_EVIDENCE = (EvidenceRef(kind="source", ref="app/services/trading_workspace/profiles.py"),)


def synthetic_capabilities(
    *, status: str = STATUS_READY, asset_scope: str = ASSET_SCOPE_PER_ASSET
) -> tuple[CapabilityEntry, ...]:
    """构造五能力条目（测试能力解析逻辑用，不代表任何真实覆盖）。"""
    return tuple(
        CapabilityEntry(
            capability=capability,
            status=status,
            asset_scope=asset_scope,
            gap_code=None if status == STATUS_READY else f"{capability}_synthetic_gap",
            notes=() if status == STATUS_READY else ("synthetic fixture",),
            evidence=SYNTHETIC_EVIDENCE,
        )
        for capability in CAPABILITY_ORDER
    )


def synthetic_registration(
    *, instrument_id: str = "synthetic-usdt-perp", asset: str = "SYNTH"
) -> InstrumentRegistration:
    """构造一个**合成**标的登记：用于验证解析/拒绝逻辑，不是真实开通。"""
    return InstrumentRegistration(
        instrument_id=instrument_id,
        asset=asset,
        market=BUILTIN_REGISTRATIONS[0].market,
        venue="SYNTHVENUE",
        product="perp",
        quote_currency="USDT",
        settle_currency="USDT",
        label="构造样本（测试用）",
        capabilities=synthetic_capabilities(),
        profile_ids=("crypto_daily",),
    )


# ---------------------------------------------------------------------------
# 1. 登记表完整性（G-D01）
# ---------------------------------------------------------------------------


def test_registry_covers_the_six_declared_instruments():
    # P08 传统首批后为八个（6 perp + XQQQ/XAUT OKX 现货）。
    assert INSTRUMENT_IDS == (
        "btc-usdt-perp",
        "eth-usdt-perp",
        "hype-usdt-perp",
        "okb-usdt-perp",
        "sol-usdt-perp",
        "bnb-usdt-perp",
        "xqqq-usdt",
        "xaut-usdt",
    )
    assert INSTRUMENT_UNIVERSE.instrument_ids() == INSTRUMENT_IDS


@pytest.mark.parametrize("registration", BUILTIN_REGISTRATIONS, ids=INSTRUMENT_IDS)
def test_registration_identity_fields_are_complete(registration: InstrumentRegistration):
    """G-D01：标的/产品/来源/报价/结算币身份字段完整，缺一即不合格。"""
    for name in (
        "instrument_id",
        "asset",
        "venue",
        "product",
        "quote_currency",
        "settle_currency",
        "label",
    ):
        value = getattr(registration, name)
        assert isinstance(value, str) and value.strip(), f"{name} must be non-blank"
    if registration.instrument_id in ("xqqq-usdt", "xaut-usdt"):
        # P08 传统首批：OKX 现货身份。
        assert registration.market.value == "traditional"
        assert registration.product == "spot"
    else:
        assert registration.market.value == "crypto"
        assert registration.product == "perp"
    assert registration.quote_currency == "USDT"
    assert registration.settle_currency == "USDT"
    assert registration.asset == registration.asset.upper()


@pytest.mark.parametrize("registration", BUILTIN_REGISTRATIONS, ids=INSTRUMENT_IDS)
def test_every_registration_declares_all_five_capabilities(registration: InstrumentRegistration):
    declared = tuple(entry.capability for entry in registration.capabilities)
    assert declared == CAPABILITY_ORDER
    assert len(set(declared)) == len(CAPABILITY_ORDER)


@pytest.mark.parametrize("registration", BUILTIN_REGISTRATIONS, ids=INSTRUMENT_IDS)
def test_profile_ids_point_at_registered_views(registration: InstrumentRegistration):
    assert registration.profile_ids, "which views may open must be explicit"
    unknown = set(registration.profile_ids) - set(PROFILE_IDS)
    assert not unknown, f"unknown profile_ids {sorted(unknown)}"
    if registration.market.value == "traditional":
        # P08 传统首批只有周/日两视图（无 4h 假入口，G-U01）。
        assert set(registration.profile_ids) == {"traditional_weekly", "traditional_daily"}
    else:
        # 所有首版 CRYPTO 标的都能开周/日/4h 三视图（能力差异体现在模块而非视图）。
        assert set(registration.profile_ids) == {"crypto_weekly", "crypto_daily", "crypto_h4"}


def test_missing_capability_entry_is_rejected():
    registration = synthetic_registration()
    with pytest.raises(CapabilityContractError) as exc:
        replace(
            registration,
            capabilities=tuple(
                entry
                for entry in registration.capabilities
                if entry.capability != CAPABILITY_EVENTS
            ),
        )
    assert "capability entries incomplete" in str(exc.value)


def test_duplicate_capability_entry_is_rejected():
    registration = synthetic_registration()
    with pytest.raises(CapabilityContractError) as exc:
        replace(
            registration,
            capabilities=registration.capabilities + (registration.capabilities[0],),
        )
    assert "duplicate capability entries" in str(exc.value)


def test_unknown_capability_name_is_rejected():
    with pytest.raises(CapabilityContractError):
        CapabilityEntry(
            capability="funding_only",
            status=STATUS_READY,
            evidence=SYNTHETIC_EVIDENCE,
        )


def test_unknown_status_is_rejected():
    with pytest.raises(CapabilityContractError):
        CapabilityEntry(
            capability=CAPABILITY_FLOW,
            status="degraded",
            evidence=SYNTHETIC_EVIDENCE,
        )


def test_unknown_asset_scope_is_rejected():
    with pytest.raises(CapabilityContractError):
        CapabilityEntry(
            capability=CAPABILITY_FLOW,
            status=STATUS_READY,
            asset_scope="global",
            evidence=SYNTHETIC_EVIDENCE,
        )


def test_empty_profile_ids_is_rejected():
    with pytest.raises(CapabilityContractError) as exc:
        InstrumentUniverse([replace(synthetic_registration(), profile_ids=())])
    assert "profile_ids must not be empty" in str(exc.value)


def test_unregistered_profile_id_is_rejected():
    with pytest.raises(CapabilityContractError) as exc:
        InstrumentUniverse([replace(synthetic_registration(), profile_ids=("crypto-daily-v2",))])
    assert "not registered" in str(exc.value)


def test_same_instrument_id_with_different_capability_facts_is_rejected():
    """同名不同产品反例：同 id 不能携带另一套身份/能力。"""
    original = synthetic_registration()
    changed = replace(original, asset="OTHER")
    universe = InstrumentUniverse([original])
    with pytest.raises(CapabilityRegistrationConflict):
        universe.register(changed)


def test_idempotent_registration_is_allowed():
    registration = synthetic_registration()
    universe = InstrumentUniverse([registration, registration])
    assert universe.instrument_ids() == (registration.instrument_id,)


# ---------------------------------------------------------------------------
# 2. 按标的解析能力（G-D01：每标的能力解析正确）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("instrument_id", INSTRUMENT_IDS)
def test_resolution_statuses_match_the_frozen_matrix(instrument_id: str):
    resolved = resolve_instrument_capabilities(instrument_id)
    assert resolved["universe_version"] == INSTRUMENT_UNIVERSE_VERSION
    assert resolved["instrument_id"] == instrument_id
    assert resolved["statuses"] == EXPECTED_STATUSES[instrument_id]
    # 三态列表与 statuses 必须互相一致（不出现"同时 ready 又 missing"）。
    for capability, status in resolved["statuses"].items():
        assert status in STATUSES
        if status == STATUS_READY:
            assert capability in resolved["ready"]
        elif status == STATUS_PARTIAL:
            assert capability in resolved["partial"]
        else:
            assert capability in resolved["not_available"]


@pytest.mark.parametrize("instrument_id", INSTRUMENT_IDS)
def test_not_available_list_matches_expectations(instrument_id: str):
    resolved = resolve_instrument_capabilities(instrument_id)
    assert tuple(resolved["not_available"]) == EXPECTED_NOT_AVAILABLE[instrument_id]


def test_btc_has_every_capability_available():
    """BTC 是唯一具备全部五项能力的标的（已有证据）。"""
    resolved = resolve_instrument_capabilities("btc-usdt-perp")
    assert resolved["not_available"] == []
    assert resolved["view_ready"] is True


def test_eth_has_structure_flow_events_and_its_own_onchain():
    resolved = resolve_instrument_capabilities("eth-usdt-perp")
    assert resolved["asset"] == "ETH"
    assert resolved["statuses"][CAPABILITY_STRUCTURE] == STATUS_READY
    assert resolved["statuses"][CAPABILITY_FLOW] == STATUS_READY
    assert resolved["statuses"][CAPABILITY_EVENTS] == STATUS_READY
    # ETH 链上存在自身来源（信标链/队列/提款），但不是 BTC 群体成本指标。
    assert resolved["statuses"][CAPABILITY_ONCHAIN] == STATUS_PARTIAL
    assert resolved["capabilities"][CAPABILITY_ONCHAIN]["asset_scope"] == ASSET_SCOPE_PER_ASSET
    assert resolved["capabilities"][CAPABILITY_ONCHAIN]["gap_code"] == (
        "eth_holder_cost_basis_source_absent"
    )
    # ETH 没有期权链来源 ⇒ 明确不可用，不开放空值入口。
    assert resolved["statuses"][CAPABILITY_OPTIONS] == STATUS_NOT_AVAILABLE
    assert resolved["btc_exclusive_capabilities"] == []


def test_hype_onchain_is_its_own_scope_not_btc():
    resolved = resolve_instrument_capabilities("hype-usdt-perp")
    onchain = resolved["capabilities"][CAPABILITY_ONCHAIN]
    assert onchain["status"] == STATUS_PARTIAL
    assert onchain["asset_scope"] == ASSET_SCOPE_PER_ASSET
    assert "HYPE" in " ".join(onchain["notes"]) or "hyperliquid" in str(onchain["evidence"])
    assert resolved["btc_exclusive_capabilities"] == []


def test_sol_and_bnb_structure_are_not_available_despite_raw_candles():
    """有 Gate 原始 K 线 ≠ 能进入研究序列合同：不得把前者当后者。"""
    for instrument_id in ("sol-usdt-perp", "bnb-usdt-perp"):
        resolved = resolve_instrument_capabilities(instrument_id)
        structure = resolved["capabilities"][CAPABILITY_STRUCTURE]
        assert structure["status"] == STATUS_NOT_AVAILABLE
        assert structure["gap_code"] == "research_series_asset_not_supported"
        assert resolved["view_ready"] is False
        assert resolved["view_blocked_by"] == [CAPABILITY_STRUCTURE]


def test_okb_and_sol_flow_are_explicitly_unsupported_by_the_paid_source():
    for instrument_id in ("okb-usdt-perp", "sol-usdt-perp", "bnb-usdt-perp"):
        resolved = resolve_instrument_capabilities(instrument_id)
        flow = resolved["capabilities"][CAPABILITY_FLOW]
        if resolved["statuses"][CAPABILITY_FLOW] == STATUS_NOT_AVAILABLE:
            assert flow["gap_code"] == "coinglass_asset_scope_not_supported"
            assert flow["notes"], "unavailable capability must explain why"


# ---------------------------------------------------------------------------
# 3. 未登记标的明确拒绝（不返回默认全集）
# ---------------------------------------------------------------------------


def test_unregistered_instrument_is_rejected_not_defaulted():
    with pytest.raises(UnknownInstrumentError) as exc:
        resolve_instrument_capabilities("doge-usdt-perp")
    message = str(exc.value)
    assert "doge-usdt-perp" in message
    assert "not registered" in message
    # 错误信息必须列出真实登记项，而不是暗示存在默认全集。
    assert "btc-usdt-perp" in message


@pytest.mark.parametrize("bad", ["", "   ", None, 123])
def test_blank_or_non_string_instrument_id_is_rejected(bad):
    with pytest.raises(UnknownInstrumentError):
        resolve_instrument_capabilities(bad)  # type: ignore[arg-type]


def test_unregistered_instrument_does_not_borrow_another_assets_capabilities():
    """反向验证：未登记资产不能"落到最近的已登记标的"上。"""
    with pytest.raises(UnknownInstrumentError):
        resolve_instrument_capabilities("xrp-usdt-perp")
    # 已登记的 ETH 仍然只解析 ETH 自己的能力。
    assert resolve_instrument_capabilities("eth-usdt-perp")["asset"] == "ETH"


def test_require_capability_raises_with_gap_code_for_unavailable():
    with pytest.raises(CapabilityUnavailableError) as exc:
        require_capability("eth-usdt-perp", CAPABILITY_OPTIONS)
    assert exc.value.gap_code == "deribit_eth_option_adapter_absent"
    assert exc.value.instrument_id == "eth-usdt-perp"
    assert exc.value.status == STATUS_NOT_AVAILABLE


def test_require_capability_allows_partial_and_ready():
    partial = require_capability("eth-usdt-perp", CAPABILITY_ONCHAIN)
    assert partial.status == STATUS_PARTIAL
    ready = require_capability("eth-usdt-perp", CAPABILITY_STRUCTURE)
    assert ready.status == STATUS_READY


def test_require_capability_on_unknown_instrument_is_rejected():
    with pytest.raises(UnknownInstrumentError):
        require_capability("doge-usdt-perp", CAPABILITY_STRUCTURE)


# ---------------------------------------------------------------------------
# 4. BTC 专属能力不泄漏给 ETH / 山寨（A08 / G-U02）
# ---------------------------------------------------------------------------


def test_only_btc_declares_btc_exclusive_capabilities():
    rows = btc_exclusive_capabilities()
    assert rows == (("btc-usdt-perp", CAPABILITY_ONCHAIN),)


@pytest.mark.parametrize("instrument_id", NON_BTC_INSTRUMENT_IDS)
def test_non_btc_assets_have_no_btc_exclusive_scope(instrument_id: str):
    resolved = resolve_instrument_capabilities(instrument_id)
    assert resolved["btc_exclusive_capabilities"] == []
    assert resolved["cross_asset_reuse"] is False
    for payload in resolved["capabilities"].values():
        assert payload["asset_scope"] == ASSET_SCOPE_PER_ASSET


@pytest.mark.parametrize("instrument_id", NON_BTC_INSTRUMENT_IDS)
def test_non_btc_text_never_references_btc_cost_basis_metrics(instrument_id: str):
    """非 BTC 条目的任何正文都不得引用 BTC 专属指标 token。"""
    registration = INSTRUMENT_UNIVERSE.resolve(instrument_id)
    for entry in registration.capabilities:
        text = entry.searchable_text()
        hits = [token for token in BTC_EXCLUSIVE_METRIC_TOKENS if token in text]
        assert not hits, f"{instrument_id}/{entry.capability} leaks {hits}"


def test_registering_btc_only_scope_on_eth_is_refused():
    registration = INSTRUMENT_UNIVERSE.resolve("eth-usdt-perp")
    with pytest.raises(CapabilityLeakError) as exc:
        replace(
            registration,
            capabilities=tuple(
                replace(entry, asset_scope=ASSET_SCOPE_BTC_ONLY)
                if entry.capability == CAPABILITY_ONCHAIN
                else entry
                for entry in registration.capabilities
            ),
        )
    assert "BTC-only" in str(exc.value)


def test_referencing_btc_cost_basis_metric_on_alt_is_refused():
    """即使作用域写成 per_asset，正文引用 BTC 指标 token 也是对 A08 的违反。"""
    registration = INSTRUMENT_UNIVERSE.resolve("okb-usdt-perp")
    with pytest.raises(CapabilityLeakError) as exc:
        replace(
            registration,
            capabilities=tuple(
                replace(entry, notes=("复用 sth_realized_price 作为成本线",))
                if entry.capability == CAPABILITY_ONCHAIN
                else entry
                for entry in registration.capabilities
            ),
        )
    assert "sth_realized_price" in str(exc.value)


def test_btc_may_register_btc_only_scope_with_its_own_metrics():
    """正例：BTC 持有 btc_only 作用域与自身群体成本指标是合法的。"""
    registration = INSTRUMENT_UNIVERSE.resolve("btc-usdt-perp")
    onchain = registration.capability(CAPABILITY_ONCHAIN)
    assert onchain.asset_scope == ASSET_SCOPE_BTC_ONLY
    assert any("STH" in note for note in onchain.notes)


def test_eth_onchain_evidence_points_at_its_own_sources():
    """ETH 链上依据必须是 ETH 自身来源，不能是 BTC 成本线模块。"""
    registration = INSTRUMENT_UNIVERSE.resolve("eth-usdt-perp")
    onchain = registration.capability(CAPABILITY_ONCHAIN)
    refs = {item.ref for item in onchain.evidence}
    assert "app/services/research_eth_staking.py" in refs
    assert "app/services/research_eth_withdrawals.py" in refs
    assert "app/services/trading_workspace/onchain_context.py" not in refs


# ---------------------------------------------------------------------------
# 5. 能力状态与依据一一对应
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("instrument_id", INSTRUMENT_IDS)
def test_every_capability_carries_evidence(instrument_id: str):
    registration = INSTRUMENT_UNIVERSE.resolve(instrument_id)
    for entry in registration.capabilities:
        assert entry.evidence, f"{instrument_id}/{entry.capability} has no evidence"
        kinds = {item.kind for item in entry.evidence}
        assert "source" in kinds, (
            f"{instrument_id}/{entry.capability} must cite at least one source file"
        )


@pytest.mark.parametrize("instrument_id", INSTRUMENT_IDS)
def test_not_available_entries_have_gap_code_and_reason(instrument_id: str):
    registration = INSTRUMENT_UNIVERSE.resolve(instrument_id)
    for entry in registration.capabilities:
        if entry.status != STATUS_NOT_AVAILABLE:
            continue
        assert entry.gap_code, f"{instrument_id}/{entry.capability} needs a gap_code"
        assert entry.notes, f"{instrument_id}/{entry.capability} needs a written reason"
        assert entry.evidence, f"{instrument_id}/{entry.capability} needs evidence of absence"


@pytest.mark.parametrize("instrument_id", INSTRUMENT_IDS)
def test_partial_entries_explain_their_limitation(instrument_id: str):
    registration = INSTRUMENT_UNIVERSE.resolve(instrument_id)
    for entry in registration.capabilities:
        if entry.status != STATUS_PARTIAL:
            continue
        assert entry.gap_code or entry.notes


def test_not_available_without_gap_code_is_rejected():
    with pytest.raises(CapabilityContractError) as exc:
        CapabilityEntry(
            capability=CAPABILITY_OPTIONS,
            status=STATUS_NOT_AVAILABLE,
            evidence=SYNTHETIC_EVIDENCE,
        )
    assert "gap_code" in str(exc.value)


def test_not_available_without_reason_is_rejected():
    with pytest.raises(CapabilityContractError) as exc:
        CapabilityEntry(
            capability=CAPABILITY_OPTIONS,
            status=STATUS_NOT_AVAILABLE,
            gap_code="some_gap",
            evidence=SYNTHETIC_EVIDENCE,
        )
    assert "reason" in str(exc.value)


def test_ready_without_evidence_is_rejected():
    with pytest.raises(CapabilityContractError) as exc:
        CapabilityEntry(capability=CAPABILITY_FLOW, status=STATUS_READY, evidence=())
    assert "evidence must not be empty" in str(exc.value)


def test_partial_without_gap_or_note_is_rejected():
    with pytest.raises(CapabilityContractError) as exc:
        CapabilityEntry(
            capability=CAPABILITY_ONCHAIN,
            status=STATUS_PARTIAL,
            evidence=SYNTHETIC_EVIDENCE,
        )
    assert "partial" in str(exc.value)


def test_gap_codes_are_unique_per_instrument_and_distinct_across_assets():
    """缺口码是稳定标识：同一标的内不重复，避免 UI 无法定位到具体模块。"""
    for registration in BUILTIN_REGISTRATIONS:
        codes = [entry.gap_code for entry in registration.capabilities if entry.gap_code]
        assert len(codes) == len(set(codes)), f"{registration.instrument_id} duplicated gap codes"


def test_missing_evidence_ref_kind_is_rejected():
    with pytest.raises(CapabilityContractError):
        EvidenceRef(kind="vibe", ref="app/services/trading_workspace/profiles.py")


def test_blank_evidence_ref_is_rejected():
    with pytest.raises(CapabilityContractError):
        EvidenceRef(kind="source", ref="   ")


@pytest.mark.parametrize("registration", BUILTIN_REGISTRATIONS, ids=INSTRUMENT_IDS)
def test_cited_source_and_test_files_exist_on_disk(registration: InstrumentRegistration):
    """依据不能编：source/test 依据必须指向仓库内真实文件。"""
    for entry in registration.capabilities:
        for item in entry.evidence:
            if item.kind == "source":
                path = SOURCE_ROOT / item.ref
            elif item.kind == "test":
                path = SOURCE_ROOT / item.ref
            elif item.kind == "doc":
                path = REPO_ROOT / item.ref
            else:  # audit：口径日期与登记表一致
                assert item.ref == "observed_archive_coverage"
                assert OBSERVED_ARCHIVE_COVERAGE
                continue
            assert path.is_file(), f"{registration.instrument_id}: missing evidence {path}"


# ---------------------------------------------------------------------------
# 6. 能力矩阵与归档覆盖（扁平输出、可审计）
# ---------------------------------------------------------------------------


def test_capability_matrix_is_complete_and_flattened():
    rows = capability_matrix()
    assert len(rows) == len(INSTRUMENT_IDS) * len(CAPABILITY_ORDER)
    keys = {(row["instrument_id"], row["capability"]) for row in rows}
    assert keys == {
        (instrument_id, capability)
        for instrument_id in INSTRUMENT_IDS
        for capability in CAPABILITY_ORDER
    }
    for row in rows:
        assert row["status"] in STATUSES
        assert row["evidence_count"] >= 1


def test_capability_matrix_can_be_filtered_by_asset():
    rows = capability_matrix(asset="eth")
    assert {row["asset"] for row in rows} == {"ETH"}
    assert len(rows) == len(CAPABILITY_ORDER)


def test_observed_coverage_records_are_complete_for_every_registered_asset():
    assets = {registration.asset for registration in BUILTIN_REGISTRATIONS}
    recorded = {row.asset for row in OBSERVED_ARCHIVE_COVERAGE}
    assert assets == recorded
    for row in OBSERVED_ARCHIVE_COVERAGE:
        assert row.candles_4h > 0 and row.candles_1d > 0 and row.candles_1w > 0
        assert row.coinglass_leverage_rows >= 0
        assert row.matched_events >= 0


def test_observed_coverage_is_labelled_as_a_point_in_time_read():
    payload = observed_coverage("ETH")
    assert payload["basis"] == "read_only_archive_query"
    assert payload["observed_on"] == "2026-11-17"
    assert payload["candles_by_timeframe"]["4h"] > 0
    assert "publicnode" in payload["onchain_evidence_sources"]


def test_observed_coverage_rejects_unknown_asset():
    with pytest.raises(UnknownInstrumentError):
        observed_coverage("DOGE")


def test_resolution_exposes_observed_coverage_without_claiming_liveness():
    resolved = resolve_instrument_capabilities("sol-usdt-perp")
    coverage = resolved["observed_coverage"]
    # SOL 有 K 线归档，但结构能力仍不可用：两者必须同时可见，不能互相掩盖。
    assert coverage["candles_by_timeframe"]["4h"] > 0
    assert resolved["statuses"][CAPABILITY_STRUCTURE] == STATUS_NOT_AVAILABLE


# ---------------------------------------------------------------------------
# 7. Profile 资产维度：合同扩展点待决（不擅自改合同）
# ---------------------------------------------------------------------------


def test_profile_asset_dimension_is_declared_pending_not_applied():
    payload = resolve_instrument_capabilities("eth-usdt-perp")["profile_asset_dimension"]
    assert payload["field"] == "assets"
    assert payload["supported_by_contract"] is False
    assert payload["current_expression"] == "instrument_universe.profile_ids"
    assert payload["decision_owner"] == "main_control"
    assert PROFILE_ASSET_DIMENSION["supported_by_contract"] is False


def test_profile_contract_is_not_modified_by_this_module():
    """本模块只读复用 Profile；ViewProfile 仍是 markets-only（无 asset 维度）。"""
    from dataclasses import fields

    from app.services.trading_workspace.profiles import get_profile

    names = {field.name for field in fields(get_profile("crypto_daily"))}
    assert "assets" not in names
    assert "markets" in names


def test_profile_lookup_is_still_asset_agnostic():
    """同一 profile_id 对多个资产适用，资产差异由 universe 层表达。"""
    eth = resolve_instrument_capabilities("eth-usdt-perp")
    btc = resolve_instrument_capabilities("btc-usdt-perp")
    assert eth["profile_ids"] == btc["profile_ids"]


def test_profile_applicability_maps_profiles_to_assets_in_the_universe_layer():
    payload = profile_applicability()
    crypto_assets = ["BTC", "ETH", "HYPE", "OKB", "SOL", "BNB"]
    crypto_ids = [
        "btc-usdt-perp",
        "eth-usdt-perp",
        "hype-usdt-perp",
        "okb-usdt-perp",
        "sol-usdt-perp",
        "bnb-usdt-perp",
    ]
    for profile_id in ("crypto_weekly", "crypto_daily", "crypto_h4"):
        entry = payload["by_profile"][profile_id]
        assert entry["assets"] == crypto_assets
        assert entry["instrument_ids"] == crypto_ids
    # P08 传统视图：XQQQ/XAUT 已登记，不再是空集。
    for profile_id in ("traditional_weekly", "traditional_daily"):
        entry = payload["by_profile"][profile_id]
        assert entry["assets"] == ["XQQQ", "XAUT"]
        assert entry["instrument_ids"] == ["xqqq-usdt", "xaut-usdt"]
    assert payload["profiles_without_instruments"] == []
    assert payload["contract_extension_pending"] is True
    assert payload["profile_asset_dimension"]["supported_by_contract"] is False


def test_profile_applicability_is_derived_from_registrations_only():
    """universe 层表达：只登记一个标的时，反向视图只有该标的。"""
    universe = InstrumentUniverse(
        [replace(BUILTIN_REGISTRATIONS[0], profile_ids=("crypto_daily",))]
    )
    payload = profile_applicability(universe=universe)
    assert payload["by_profile"]["crypto_daily"]["assets"] == ["BTC"]
    assert payload["by_profile"]["crypto_weekly"]["assets"] == []
    assert payload["profiles_without_instruments"] == [
        "crypto_weekly",
        "crypto_h4",
        "traditional_weekly",
        "traditional_daily",
    ]


# ---------------------------------------------------------------------------
# 8. 不伪造纵向案例
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("instrument_id", INSTRUMENT_IDS)
def test_no_registration_claims_a_delivered_vertical_case(instrument_id: str):
    resolved = resolve_instrument_capabilities(instrument_id)
    assert resolved["vertical_case"] == VERTICAL_CASE_NOT_DELIVERED


def test_claiming_a_delivered_vertical_case_is_refused():
    with pytest.raises(CapabilityContractError) as exc:
        InstrumentUniverse([replace(synthetic_registration(), vertical_case="delivered")])
    assert "not_delivered" in str(exc.value)


def test_synthetic_registration_verifies_resolution_logic_only():
    """构造样本证明解析逻辑本身正确；它不代表任何真实纵向案例。"""
    universe = InstrumentUniverse([synthetic_registration()])
    resolved = resolve_instrument_capabilities("synthetic-usdt-perp", universe=universe)
    assert resolved["asset"] == "SYNTH"
    assert resolved["statuses"] == {capability: STATUS_READY for capability in CAPABILITY_ORDER}
    assert resolved["not_available"] == []
    assert resolved["vertical_case"] == VERTICAL_CASE_NOT_DELIVERED
    # 合成标的不得出现在内置登记表里。
    assert "synthetic-usdt-perp" not in INSTRUMENT_UNIVERSE.instrument_ids()


def test_synthetic_not_available_resolution_carries_gap_code():
    universe = InstrumentUniverse(
        [
            replace(
                synthetic_registration(),
                capabilities=synthetic_capabilities(status=STATUS_NOT_AVAILABLE),
            )
        ]
    )
    resolved = resolve_instrument_capabilities("synthetic-usdt-perp", universe=universe)
    assert resolved["not_available"] == list(CAPABILITY_ORDER)
    assert resolved["view_ready"] is False
    assert resolved["gap_codes"][CAPABILITY_STRUCTURE] == "structure_synthetic_gap"
