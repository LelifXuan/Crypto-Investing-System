"""Meaning, identity and lazy-body integrity for the current research catalog."""

import json
import shutil
import subprocess

import pytest
from test_knowledge_catalog import KNOWLEDGE_PATH, ROOT, _load_knowledge_sections, _node


@pytest.fixture(scope="module")
def catalog():
    return {item["id"]: item for section in _load_knowledge_sections() for item in section["items"]}


def test_all_bodies_and_links_have_exact_current_targets(catalog):
    notes = ROOT / "app/static/core/knowledgeExtended.js"
    result = _node(f"""
import {{knowledgeSections,findKnowledgeTerm,normalizeKnowledgeQuery}}
  from '{KNOWLEDGE_PATH.as_uri()}';
import {{knowledgeNotes}} from '{notes.as_uri()}';
const items=knowledgeSections.flatMap(s=>s.items);
const ids=items.map(i=>i.id);
const names=new Map();
for(const item of items) for(const value of [item.id,item.term,...item.aliases]) {{
  const key=normalizeKnowledgeQuery(value);
  if(!names.has(key)) names.set(key,new Set());
  names.get(key).add(findKnowledgeTerm(item.id)?.id);
}}
console.log(JSON.stringify({{
  ids, notes:Object.keys(knowledgeNotes),
  aliasCollisions:[...names].filter(([key,values])=>values.size>1).map(([key])=>key),
  wrongIds:items.filter(i=>i.display_mode!=='hidden' &&
    findKnowledgeTerm(i.id)?.id!==i.id).map(i=>i.id),
  broken:items.flatMap(i=>i.related_terms.filter(id=>!items.some(t=>
    t.id===id && t.display_mode!=='hidden')).map(id=>[i.id,id])),
  invalidRedirects:items.filter(i=>i.display_mode==='hidden' &&
    (!i.redirect_to || findKnowledgeTerm(i.id)?.id!==i.redirect_to)).map(i=>i.id)
}}));
""")
    assert len(result["ids"]) == len(set(result["ids"]))
    assert set(result["ids"]) == set(result["notes"])
    # Only the documented pair of punctuation-distinct historical OI IDs may
    # share a normalized spelling; explicit IDs still resolve separately.
    assert result["aliasCollisions"] == ["openinterest"]
    assert result["wrongIds"] == result["broken"] == result["invalidRedirects"] == []
    visible = [
        i for i in catalog.values() if i["display_mode"] != "hidden" and i["type"] != "guide"
    ]
    examples = [i["example"] for i in visible]
    assert all(examples) and len(examples) == len(set(examples))
    assert all(len(i["summary"]) < 180 for i in visible)


@pytest.mark.parametrize(
    "query,expected",
    [
        ("open_interest", "open_interest"),
        ("open-interest", "open-interest"),
        ("Open Interest", "open_interest"),
        ("期权OI", "open-interest"),
        ("NATR 14", "natr"),
        ("hedge-plan-field", "protection-cost"),
        ("portfolio-type", "protection-cost"),
        ("confidence_label", "evidence_quality"),
        ("bayesian_setup_probability", "evidence_quality"),
        ("cache_state", "snapshot_freshness"),
        ("Structure System Filter", "structure_display_controls"),
        ("%B", "percent_b"),
        ("Bollinger Bandwidth", "bollinger_bandwidth"),
        ("Pivot", "pivot_fractal"),
        ("Funding Z-Score", "funding-zscore"),
        ("Delta", "delta"),
        ("Volume Delta", "cvd"),
        ("IV期限结构", "iv_term_structure"),
        ("IV百分位", "iv-percentile"),
        ("goldfish", None),
        ("fund", None),
        ("O", None),
    ],
)
def test_exact_identifiers_and_unambiguous_aliases(query, expected):
    assert (
        _node(f"""
import {{findKnowledgeTerm}} from '{KNOWLEDGE_PATH.as_uri()}';
console.log(JSON.stringify(findKnowledgeTerm({json.dumps(query)})?.id ?? null));
""")
        == expected
    )


def test_retired_terms_cannot_reappear_in_search(catalog):
    result = _node(f"""
import {{searchKnowledge}} from '{KNOWLEDGE_PATH.as_uri()}';
console.log(JSON.stringify(searchKnowledge('').map(i=>i.id)));
""")
    assert set(result) == {i for i, item in catalog.items() if item["display_mode"] != "hidden"}
    assert {
        "spot_swap",
        "closed_candle",
        "compression_participation",
        "hidden_divergence",
        "condition_strategy",
        "futures_oi_distribution",
        "futures_basis_curve",
    } <= set(result)


def test_actual_rules_replace_old_probability_and_position_claims(catalog):
    position = json.dumps(catalog["position_sizing"], ensure_ascii=False)
    assert all(text in position for text in ["20%", "保证金", "不读取实时账户", "止损亏损比例"])
    close = json.dumps(catalog["closed_candle"], ensure_ascii=False)
    assert "实体收盘" in close and "硬止损" in close
    assert catalog["bayesian_setup_probability"]["display_mode"] == "hidden"
    assert "不是经过历史校准的胜率" in catalog["evidence_quality"]["risk_note"]
    assert "配置比例≠名义仓位比例≠止损亏损比例" in position
    assert "1%" in json.dumps(catalog["research_cost_budget"], ensure_ascii=False)


def test_derivative_measurements_do_not_invent_direction(catalog):
    assert "每份合约同时有多空两方" in catalog["open_interest"]["definition"]
    assert "估值影响" in catalog["open_interest"]["definition"]
    assert "不是全市场份额" in catalog["futures_oi_distribution"]["risk_note"]
    assert "非年化" in catalog["futures_basis_curve"]["definition"]
    assert "不等于净空头人数" in catalog["put-call-oi-ratio"]["example"]
    assert "不能识别做市商净多空" in catalog["call-wall"]["risk_note"]
    assert "不保证在ATM" in catalog["volatility-smile"]["definition"]
    assert "只有一侧" in catalog["atm-iv"]["how_to_use"]
    assert "不同到期链" in catalog["skew_25d"]["risk_note"]


def test_macro_balance_sheet_and_rate_framework_are_not_double_counted(catalog):
    assert "Fed总资产−TGA−ON RRP" in catalog["net_liquidity"]["formula"]
    assert "重复计算" in catalog["net_liquidity"]["example"]
    assert "EFFR可以略低于IORB" in catalog["iorb_corridor"]["example"]
    assert "预期波动率" in catalog["vix"]["definition"]
    assert "并不表示" in catalog["vix"]["example"]


def test_ordinary_and_hidden_divergence_have_separate_meanings(catalog):
    assert "更低低点而指标更高低点" in catalog["regular_divergence"]["definition"]
    assert "更高低点而指标更低低点" in catalog["hidden_divergence"]["definition"]
    assert "同一对价格锚点" in catalog["divergence"]["definition"]
    assert "不重复计票" in catalog["divergence_confirmation"]["how_to_use"]


def test_generated_boilerplate_and_obsolete_ui_are_absent(catalog):
    public = [item for item in catalog.values() if item["display_mode"] != "hidden"]
    text = json.dumps(public, ensure_ascii=False)
    for phrase in [
        "胜率显著提高",
        "失败概率 > 60%",
        "renderHedgePlan",
        "renderHedgePlanner",
        "五根连续",
        "crypto 牛熊分水岭",
        "P(win) =",
        "页面必须显示未参与原因",
        "页面暴露来源和置信度",
    ]:
        assert phrase not in text
    source = KNOWLEDGE_PATH.read_text(encoding="utf-8")
    assert "defaultUsefulWhen" not in source and "defaultExample" not in source


def test_gold_explains_liquidity_inflation_and_conditional_crisis_path(catalog):
    gold = catalog["gold"]
    assert all(word in gold["summary"] for word in ["流动性", "长期抗通胀", "购买力"])
    assert all(word in gold["why_it_matters"] for word in ["实际利率", "现金挤兑", "保证金"])
    assert "2020年3月" in gold["example"]
    assert "不是每次崩盘必然重演" in gold["risk_note"]
    assert {"real_yield", "dxy", "risk_on_off"} <= set(gold["related_terms"])
    assert any("gold.org/" in source["url"] for source in gold["references"])
    assert any("chicagofed.org/" in source["url"] for source in gold["references"])


def test_public_bodies_have_distinct_mechanisms_and_conceptual_neighbours(catalog):
    for item in catalog.values():
        if item["display_mode"] == "hidden" or item["type"] == "guide":
            continue
        assert item["why_it_matters"] not in {
            item["summary"],
            item["definition"],
            item["how_to_use"],
            item["example"],
        }, item["id"]
        assert item["related_terms"] != ["evidence_quality"], item["id"]
        body = " ".join(
            str(item.get(field, ""))
            for field in ["definition", "why_it_matters", "how_to_use", "example", "risk_note"]
        )
        for internal_code in ["exact_25d", "near_25d", "outside_band", "expiry_rollover"]:
            assert internal_code not in body, (item["id"], internal_code)
    assert "四巫日" not in catalog["standard-expiry"]["aliases"]


def test_notes_splitter_can_be_rerun_without_losing_reviewed_content(tmp_path):
    destination = tmp_path / "catalog"
    for name in [
        "app/static/core/knowledge.js",
        "app/static/core/knowledgeExtended.js",
        "scripts/split_knowledge_notes.mjs",
    ]:
        output = destination / name
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, output)
    # Declare ESM explicitly for the isolated miniature fixture.
    (destination / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    result = subprocess.run(
        ["node", "scripts/split_knowledge_notes.mjs"],
        cwd=destination,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert "mismatches=0" in result.stdout
