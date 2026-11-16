"""trading-workspace-contract-v1 合同测试（W1-M，编排方案 §5 合同先行）。

正常 fixture 必须 100% 通过 schema 验证；反例 fixture 逐条必须被拒绝。
执行槽 A/B/C 的实现以本合同为共同输入输出口径，字段变更须由主控升版本。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas.trading_workspace import (
    CONTRACT_VERSION,
    BudgetPolicy,
    FeatureSet,
    Instrument,
    Observation,
    Opportunity,
    Plan,
    PublishedView,
    Series,
)

FIXTURES = Path(__file__).parent / "fixtures" / "trading_workspace"

MODEL_BY_NAME = {
    "Instrument": Instrument,
    "Series": Series,
    "Observation": Observation,
    "FeatureSet": FeatureSet,
    "Opportunity": Opportunity,
    "Plan": Plan,
    "BudgetPolicy": BudgetPolicy,
    "PublishedView": PublishedView,
}

PLURAL_BY_MODEL = {
    "Instrument": "instruments",
    "Series": "series",
    "Observation": "observations",
    "FeatureSet": "feature_sets",
    "Opportunity": "opportunities",
    "Plan": "plans",
    "BudgetPolicy": "budget_policies",
    "PublishedView": "published_views",
}


def _normal() -> dict:
    return json.loads((FIXTURES / "contract_v1_normal.json").read_text(encoding="utf8"))


def _reject() -> dict:
    return json.loads((FIXTURES / "contract_v1_reject.json").read_text(encoding="utf8"))


def test_contract_version_is_stable():
    assert _normal()["contract_version"] == CONTRACT_VERSION


@pytest.mark.parametrize("model_name", sorted(MODEL_BY_NAME))
def test_normal_fixture_validates(model_name: str):
    payload = _normal()[PLURAL_BY_MODEL[model_name]]
    assert payload, f"normal fixture must include at least one {model_name}"
    for row in payload:
        MODEL_BY_NAME[model_name].model_validate(row)


def test_normal_fixture_known_values():
    """锚定几个合同语义：Decimal 精确、可知时间三元组、research_only 默认。"""
    obs = Observation.model_validate(_normal()["observations"][0])
    assert str(obs.value) == "42000.5"
    assert obs.event_time <= obs.available_at <= obs.received_at
    plan = Plan.model_validate(_normal()["plans"][0])
    assert plan.research_only is True
    opp = Opportunity.model_validate(_normal()["opportunities"][0])
    assert opp.state == "armed"
    assert opp.blocked_reasons == []


def test_reject_fixture_all_cases_refused():
    cases = _reject()["cases"]
    assert len(cases) >= 6
    for case in cases:
        model = MODEL_BY_NAME[case["model"]]
        with pytest.raises(ValidationError):
            model.model_validate(case["payload"])


def test_observation_allows_scheduled_event_available_before_event():
    """宏观排期类事件：available_at（排期公布）可以早于 event_time（事件发生）。"""
    row = {
        "scope": "macro:fomc-decision",
        "value": "0.25",
        "unit": "pct",
        "event_time": "2026-12-16T19:00:00+00:00",
        "available_at": "2026-11-01T00:00:00+00:00",
        "received_at": "2026-11-01T00:00:03+00:00",
    }
    Observation.model_validate(row)
