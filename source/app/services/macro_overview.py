from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from app.core.paths import app_paths
from app.repositories.market_repository import MarketRepository
from app.schemas.market import (
    MacroOverviewEventRead,
    MacroOverviewIndicatorRead,
    MacroOverviewLayerRead,
    MacroOverviewResponse,
)
from app.services.macro import transforms
from app.services.macro.fallback_resolver import fallback_for_indicator
from app.services.macro.provider_registry import MacroProviderRegistry
from app.services.macro.scoring_engine import (
    DEFAULT_MACRO_SCORING_ENGINE,
    DISPLAY_ONLY_REASON,
)

UTC = timezone.utc
logger = logging.getLogger(__name__)
CONFIG_DIR = app_paths.resource_root / "app" / "monitoring" / "configs"
INDICATOR_MAP_PATH = CONFIG_DIR / "macro_indicator_api_map.v1.json"

INVALID_TEXT_VALUES = {
    "unavailable",
    "source_error",
    "pending_release",
    "missing",
    "none",
    "null",
    "nan",
}
NON_SCORABLE_STATUSES = {
    "source_unavailable",
    "auth_missing",
    "disabled",
    "missing",
    "not_configured",
    "not_implemented",
    "parser_error",
    "pending",
    "proxy_required_unavailable",
    "rate_limited",
    "source_error",
    "unavailable",
    "unavailable_placeholder",
    "web_cached",
}
SCORABLE_TEXT_INDICATORS = {"fomc_event_window"}


@dataclass(frozen=True)
class MacroIndicatorSpec:
    indicator_key: str
    label: str
    tooltip: str
    layer_key: str
    frequency: str = "daily"
    unit: str = ""
    display_code: str | None = None
    display_label: str | None = None
    aliases: tuple[str, ...] = ()
    source_provider: str | None = None
    transform: str | None = None
    series_symbol: str | None = None


@dataclass(frozen=True)
class MacroLayerSpec:
    layer_key: str
    label_cn: str
    indicators: tuple[MacroIndicatorSpec, ...]


LAYER_LABELS = {
    "rates_policy": "利率与政策",
    "inflation": "通胀与价格",
    "growth_labor": "增长与就业",
    "liquidity_credit": "流动性与信用",
    "fed_operations": "Fed 资产负债表操作",
    "cross_asset_confirmation": "跨资产确认",
    "event_window": "事件窗口",
}

MODULE_TO_LAYER = {
    "policy_rates": "rates_policy",
    "inflation_prices": "inflation",
    "growth_jobs": "growth_labor",
    "liquidity_credit": "liquidity_credit",
    "fed_operations": "fed_operations",
    "usd_real_rates": "cross_asset_confirmation",
    "cross_asset": "cross_asset_confirmation",
    "event_window": "event_window",
}

DISPLAY_CODE_BY_INDICATOR = {
    "effr": "EFFR",
    "us03m_yield": "US3M",
    "us02y_yield": "US2Y",
    "us10y_yield": "US10Y",
    "us30y_yield": "US30Y",
    "us10y_2y_spread": "US10Y-2Y",
    "us10y_3m_spread": "US10Y-3M",
    "cpi_yoy": "US CPI",
    "cpi_mom": "US CPI",
    "core_cpi_yoy": "US Core CPI",
    "core_cpi_mom": "US Core CPI",
    "pce_yoy": "US PCE",
    "core_pce_yoy": "US Core PCE",
    "nfp": "US NFP",
    "real_yield_5y": "US 5Y TIPS",
    "wti_oil": "WTI",
    "brent_oil": "Brent",
    "vix": "VIX",
    "qqq": "NAS100",
    "spy": "US500",
    "hyg": "HYG",
    "usd_cny": "USD/CNY",
}

UNIT_BY_INDICATOR = {
    "average_hourly_earnings_yoy": "%",
    "bank_reserves": "USD million",
    "breakeven_5y": "%",
    "breakeven_10y": "%",
    "cpi_mom": "%",
    "cpi_yoy": "%",
    "core_cpi_mom": "%",
    "core_cpi_yoy": "%",
    "core_pce_yoy": "%",
    "effr": "%",
    "fed_balance_sheet": "USD million",
    "financial_conditions": "index",
    "gdp_qoq": "%",
    "hy_spread": "pp",
    "initial_claims": "persons",
    "continuing_claims": "persons",
    "investment_grade_spread": "pp",
    "m2": "USD billion",
    "nfp": "thousand persons",
    "pce_yoy": "%",
    "reverse_repo": "USD billion",
    "sofr": "%",
    "us02y_yield": "%",
    "us03m_yield": "%",
    "us10y_2y_spread": "pp",
    "us10y_3m_spread": "pp",
    "us10y_yield": "%",
    "us30y_yield": "%",
    "unemployment_rate": "%",
    "wti_oil": "USD/bbl",
    "brent_oil": "USD/bbl",
    "vix": "index",
    "qqq": "index",
    "spy": "index",
    "hyg": "USD",
    "usd_cny": "CNY",
}
FORCE_UNIT_BY_INDICATOR = {"reverse_repo"}
CANONICAL_LABEL_OVERRIDES = {
    "real_yield_5y": (
        "美国5年期通胀保值国债收益率",
        "5年期 TIPS 实际利率，用于观察黄金的短中期机会成本。",
    ),
}

CLEAN_INDICATOR_LABELS = {
    "effr": ("美国有效联邦基金利率", "美联储政策利率的实际成交水平。"),
    "sofr": ("SOFR 隔夜融资利率", "美元隔夜资金成本，反映短端流动性。"),
    "us03m_yield": ("美国3个月国债收益率", "短端利率，常用于观察政策定价。"),
    "us02y_yield": ("美国2年期国债收益率", "对政策路径最敏感的国债收益率。"),
    "us10y_yield": ("美国10年期国债收益率", "全球风险资产定价的重要折现锚。"),
    "us30y_yield": ("美国30年期国债收益率", "长期增长、通胀和期限溢价的综合反映。"),
    "us10y_2y_spread": ("美债10Y-2Y利差", "收益率曲线斜率，观察衰退预期与政策压力。"),
    "us10y_3m_spread": ("美债10Y-3M利差", "更贴近货币政策约束的曲线斜率。"),
    "cpi_yoy": ("美国CPI同比", "居民消费价格指数同比，是通胀主指标。"),
    "cpi_mom": ("美国CPI环比", "观察当月通胀动能是否重新抬头。"),
    "core_cpi_yoy": ("美国核心CPI同比", "剔除食品和能源后的粘性通胀压力。"),
    "core_cpi_mom": ("美国核心CPI环比", "粘性通胀的短期动能。"),
    "pce_yoy": ("美国PCE同比", "美联储更偏好的通胀口径。"),
    "core_pce_yoy": ("美国核心PCE同比", "判断中期通胀压力的核心指标。"),
    "breakeven_5y": ("美国5年通胀预期", "TIPS 隐含通胀预期。"),
    "breakeven_10y": ("美国10年通胀预期", "市场对长期通胀的定价。"),
    "wti_oil": ("WTI原油", "能源价格会影响通胀预期和风险偏好。"),
    "nfp": ("美国非农就业", "新增就业影响政策预期和增长判断。"),
    "unemployment_rate": ("美国失业率", "劳动市场松紧程度。"),
    "average_hourly_earnings_yoy": ("美国平均时薪同比", "工资增速是服务通胀的重要线索。"),
    "initial_claims": ("美国初请失业金人数", "高频观察就业市场是否转弱。"),
    "continuing_claims": ("美国续请失业金人数", "观察失业后再就业难度。"),
    "jolts_openings": ("JOLTS职位空缺", "衡量劳动力需求与薪资压力。"),
    "gdp_qoq": ("美国GDP环比", "经济增长总量指标。"),
    "fed_balance_sheet": ("美联储资产负债表", "量化紧缩或扩表会影响美元流动性。"),
    "reverse_repo": ("隔夜逆回购余额", "美联储隔夜逆回购余额，反映流动性吸收。"),
    "bank_reserves": ("美国银行准备金", "银行体系可用流动性。"),
    "m2": ("美国M2货币供应", "广义货币供给变化。"),
    "hy_spread": ("美国高收益债利差", "信用风险溢价，走阔通常代表风险偏好下降。"),
    "investment_grade_spread": ("投资级信用利差", "企业融资压力和信用风险的温和口径。"),
    "financial_conditions": ("金融条件指数", "综合利率、信用、股票和汇率的金融环境指标。"),
    "dxy": ("美元指数DXY", "美元强弱影响全球流动性与风险资产偏好。"),
    "real_yield_10y": ("美国10年实际利率", "实际利率上行通常压制风险资产估值。"),
    "real_yield_5y": ("美国5年实际利率", "中期实际利率压力。"),
    "gold": ("黄金", "避险资产和实际利率预期的交叉验证。"),
    "vix": ("VIX波动率", "美股隐含波动率，衡量风险厌恶程度。"),
    "qqq": ("纳斯达克100 ETF", "科技股风险偏好的代表。"),
    "spy": ("标普500 ETF", "美股宽基风险偏好的代表。"),
    "hyg": ("高收益债 ETF", "信用风险偏好的交易型代理。"),
    "usd_cny": ("美元兑人民币", "离岸人民币压力与美元流动性的参考。"),
    "fomc_event_window": ("FOMC事件窗口", "美联储议息会议前后的风险窗口。"),
}

INDICATOR_LABELS = {
    "effr": ("美国有效联邦基金利率", "美联储政策利率的实际成交水平。"),
    "sofr": ("SOFR 隔夜融资利率", "美元隔夜资金成本，反映短端流动性。"),
    "us03m_yield": ("美国3个月国债收益率", "短端利率，常用于观察政策定价。"),
    "us02y_yield": ("美国2年期国债收益率", "对政策路径最敏感的国债收益率。"),
    "us10y_yield": ("美国10年期国债收益率", "全球风险资产定价的重要折现锚。"),
    "us30y_yield": ("美国30年期国债收益率", "长期增长、通胀和期限溢价的综合反映。"),
    "us10y_2y_spread": ("美债10Y-2Y利差", "收益率曲线斜率，观察衰退预期与政策压力。"),
    "us10y_3m_spread": ("美债10Y-3M利差", "更贴近货币政策约束的曲线斜率。"),
    "cpi_yoy": ("美国CPI同比", "居民消费价格指数同比，是通胀主指标。"),
    "cpi_mom": ("美国CPI环比", "观察当月通胀动能是否重新抬头。"),
    "core_cpi_yoy": ("美国核心CPI同比", "剔除食品和能源后的粘性通胀压力。"),
    "core_cpi_mom": ("美国核心CPI环比", "粘性通胀的短期动能。"),
    "pce_yoy": ("美国PCE同比", "美联储更偏好的通胀口径。"),
    "core_pce_yoy": ("美国核心PCE同比", "判断中期通胀压力的核心指标。"),
    "breakeven_5y": ("美国5年通胀预期", "TIPS 隐含通胀预期。"),
    "breakeven_10y": ("美国10年通胀预期", "市场对长期通胀的定价。"),
    "wti_oil": ("WTI原油", "能源价格会影响通胀预期和风险偏好。"),
    "nfp": ("美国非农就业", "新增就业影响政策预期和增长判断。"),
    "unemployment_rate": ("美国失业率", "劳动市场松紧程度。"),
    "average_hourly_earnings_yoy": ("美国平均时薪同比", "工资增速是服务通胀和就业热度的重要线索。"),
    "initial_claims": ("美国初请失业金人数", "高频观察就业市场是否转弱。"),
    "continuing_claims": ("美国续请失业金人数", "观察失业后再就业难度。"),
    "jolts_openings": ("JOLTS职位空缺", "衡量劳动力需求与薪资压力。"),
    "ism_manufacturing": ("ISM制造业PMI", "制造业景气度，50以上通常代表扩张。"),
    "ism_services": ("ISM服务业PMI", "服务业景气度，对美国经济韧性更敏感。"),
    "retail_sales": ("美国零售销售", "居民消费强弱的高频观察窗口。"),
    "gdp_qoq": ("美国GDP环比", "经济增长总量指标。"),
    "fed_balance_sheet": ("美联储资产负债表", "量化紧缩或扩表会影响美元流动性。"),
    "tga": ("美国财政部TGA", "财政部现金账户变化会影响美元流动性。"),
    "reverse_repo": ("隔夜逆回购余额", "美联储隔夜逆回购余额，反映流动性吸收。"),
    "bank_reserves": ("美国银行准备金", "银行体系可用流动性。"),
    "m2": ("美国M2货币供应", "广义货币供给变化。"),
    "hy_spread": ("美国高收益债利差", "信用风险溢价，走阔通常代表风险偏好下降。"),
    "investment_grade_spread": ("投资级信用利差", "企业融资压力和信用风险的温和口径。"),
    "financial_conditions": ("金融条件指数", "综合利率、信用、股票和汇率的金融环境指标。"),
    "dxy": ("美元指数DXY", "美元强弱影响全球流动性与风险资产偏好。"),
    "real_yield_10y": ("美国10年实际利率", "实际利率上行通常压制风险资产估值。"),
    "real_yield_5y": ("美国5年实际利率", "中期实际利率压力。"),
    "gold": ("黄金", "避险资产和实际利率预期的交叉验证。"),
    "vix": ("VIX波动率", "美股隐含波动率，衡量风险厌恶程度。"),
    "qqq": ("纳斯达克100 ETF", "科技股风险偏好的代表。"),
    "spy": ("标普500 ETF", "美股宽基风险偏好的代表。"),
    "hyg": ("高收益债 ETF", "信用风险偏好的交易型代理。"),
    "usd_cny": ("美元兑人民币", "离岸人民币压力与美元流动性的参考。"),
    "fomc_event_window": ("FOMC事件窗口", "美联储议息会议前后风险窗口。"),
}

ALIASES = {
    "effr": ("us_dff",),
    "us02y_yield": ("us_2y_yield",),
    "us10y_yield": ("us_10y_yield", "ust_10y_yield"),
    "us10y_2y_spread": ("us_10y_2y_spread",),
    "cpi_yoy": ("us_cpi_yoy",),
    "core_cpi_yoy": ("us_core_cpi_yoy",),
    "nfp": ("us_nfp",),
    "unemployment_rate": ("us_unemployment_rate",),
    "ism_manufacturing": ("ism_mfg_pmi",),
    "ism_services": ("ism_srv_pmi",),
    "hy_spread": ("hy_oas",),
    "reverse_repo": ("on_rrp",),
    "dxy": ("dollar_index",),
    "wti_oil": ("wti_crude",),
}

TRADFI_LABEL_OVERRIDES = {
    "wti_oil": ("WTI原油", "Gate.io CL 原油代理，作为能源价格与通胀压力参考。"),
    "brent_oil": ("Brent原油", "Gate.io BZ 原油代理，作为全球能源价格参考。"),
    "real_yield_5y": ("美国5年实际利率", "FRED DFII5，用于观察中期实际利率压力。"),
    "vix": ("VIX波动率", "Gate.io VIX 或 FRED VIXCLS，用于观察风险厌恶程度。"),
    "qqq": ("纳指100", "Gate.io NAS100 指数代理，用于观察美股科技风险偏好。"),
    "spy": ("标普500", "Gate.io US500 指数代理，用于观察美股宽基风险偏好。"),
    "hyg": ("高收益债ETF", "高收益债ETF用于观察信用风险偏好，依赖外部ETF行情源。"),
    "usd_cny": ("美元兑人民币", "美元兑人民币用于观察人民币与美元流动性压力。"),
}

# Keys whose configured ``transform`` is applied automatically when the
# underlying provider can supply history. The list is intentionally
# narrow so future transform-only keys must be added here explicitly
# after their series mapping has been verified.
TRANSFORM_AFFECTED_KEYS = frozenset(
    {
        "cpi_mom",
        "core_cpi_mom",
        "pce_yoy",
        "core_pce_yoy",
        "average_hourly_earnings_yoy",
    }
)

FALLBACK_LAYERS = (
    ("rates_policy", ("effr", "us02y_yield", "us10y_yield", "us10y_2y_spread")),
    ("inflation", ("cpi_yoy", "core_cpi_yoy", "breakeven_10y", "wti_oil")),
    ("growth_labor", ("nfp", "unemployment_rate", "ism_manufacturing", "ism_services")),
    ("liquidity_credit", ("hy_spread", "m2", "financial_conditions")),
    (
        "fed_operations",
        (
            "fed_balance_sheet",
            "bank_reserves",
            "reverse_repo",
            "tga",
            "fed_iorb",
            "fed_soma_treasury",
            "fed_on_rrp_rate",
        ),
    ),
    ("cross_asset_confirmation", ("dxy", "gold", "vix", "real_yield_5y", "real_yield_10y")),
    ("event_window", ("fomc_event_window",)),
)


class MacroOverviewService:
    """Build a macro overview while keeping missing data out of scores."""

    def __init__(
        self,
        repository: MarketRepository,
        provider_registry: MacroProviderRegistry | None = None,
    ) -> None:
        self.repository = repository
        self.provider_registry = provider_registry or MacroProviderRegistry()

    async def build_overview(self, *, now: datetime | None = None) -> MacroOverviewResponse:
        now = now or datetime.now(UTC)
        # V1.5.4 C3: pull only the latest observation per indicator_key
        # at the database level. The previous pattern of
        # list_indicator_observations(limit=5000) walked every macro
        # row then deduped in Python; the new path returns N rows
        # for N indicator_keys.
        observations = await self.repository.list_latest_observations_by_key(
            category="macro",
            limit_per_key=1,
        )
        definitions = {
            item.indicator_key: item
            for item in await self.repository.list_indicator_definitions(enabled_only=True)
        }
        events = await self.repository.list_macro_events(limit=300)
        latest_by_key = self._latest_observations(observations)

        layers: list[MacroOverviewLayerRead] = []
        layer_scores: dict[str, int] = {}
        for layer in self._load_layers():
            indicators: list[MacroOverviewIndicatorRead] = []
            for spec in layer.indicators:
                indicators.append(
                    await self._indicator_read(layer, spec, latest_by_key, definitions)
                )
            _apply_macro_scoring_metadata(indicators)
            scored = [item for item in indicators if item.is_scored]
            score_values = [item.score for item in scored if item.score is not None]
            score = round(sum(score_values) / len(score_values)) if score_values else 50
            layer_scores[layer.layer_key] = score
            layers.append(
                MacroOverviewLayerRead(
                    layer_key=layer.layer_key,
                    label_cn=layer.label_cn,
                    score=score if score_values else None,
                    bias=_score_to_bias(score) if score_values else "unavailable",
                    summary=_layer_summary(layer.label_cn, score, scored, len(indicators)),
                    effective_count=len(scored),
                    total_count=len(indicators),
                    missing_count=sum(
                        1
                        for item in indicators
                        if item.status in {"missing", "unavailable_placeholder"}
                    ),
                    stale_count=sum(
                        1
                        for item in indicators
                        if item.status in {"stale", "stale_cache", "stale_seed"}
                    ),
                    cached_count=sum(
                        1
                        for item in indicators
                        if "cache" in item.status or item.status == "web_cached"
                    ),
                    is_scored=bool(scored),
                    not_scored_reason=None if scored else "当前层级缺少可评分数据。",
                    indicators=indicators,
                )
            )

        layer_contributions = _layer_contributions(layer_scores, layers)
        for layer in layers:
            layer.contribution = layer_contributions.get(layer.layer_key, 0.0)
        total_score = _total_score(layer_contributions)
        event_items = _event_items(events, now)
        event_status, event_summary, next_event = _event_window(events, now)
        event_state = _event_window_state(event_status)
        completeness = _data_completeness(layers)
        judgement_available = completeness["effective_count"] > 0
        gaps = [
            item.indicator_key
            for layer in layers
            for item in layer.indicators
            if item.status in NON_SCORABLE_STATUSES
            and item.status not in {"disabled", "pending", "web_cached"}
        ]
        if gaps:
            logger.warning("macro_input_gaps: %s", ",".join(sorted(set(gaps))))
        displayed_scores = {layer.layer_key: layer.score for layer in layers}

        warnings = _warnings(layers)
        if event_status != "清晰":
            warnings.append(event_summary)

        return MacroOverviewResponse(
            status="ready" if judgement_available else "unavailable",
            regime_key=_regime_key(total_score) if judgement_available else "unavailable",
            regime_label_cn=_regime_label(total_score) if judgement_available else "宏观证据不足",
            regime_summary=(
                _regime_summary(total_score, completeness)
                if judgement_available
                else "当前没有有效评分输入，无法形成宏观判断。"
            ),
            policy_score=displayed_scores.get("rates_policy"),
            inflation_score=displayed_scores.get("inflation"),
            growth_score=displayed_scores.get("growth_labor"),
            liquidity_score=displayed_scores.get("liquidity_credit"),
            total_score=total_score if judgement_available else None,
            score_band=_score_band(total_score) if judgement_available else "宏观证据不足",
            score_explanation=(
                _score_explanation(total_score, layer_contributions)
                if judgement_available
                else "缺失数据不作为中性分数参与判断。"
            ),
            confidence=_confidence(completeness, layers) if judgement_available else "unavailable",
            data_completeness=completeness,
            warnings=warnings,
            layer_contributions=layer_contributions,
            operation_bias=_operation_bias(total_score, completeness)
            if judgement_available
            else "unavailable",
            event_window_state=event_state,
            event_window_status=event_status,
            event_window_summary=event_summary,
            next_event_title=next_event.title if next_event else None,
            next_event_at=next_event.scheduled_at if next_event else None,
            event_items=event_items,
            layers=layers,
        )

    def _load_layers(self) -> tuple[MacroLayerSpec, ...]:
        payload = _load_indicator_map()
        indicators = payload.get("indicators") if isinstance(payload, dict) else None
        if not isinstance(indicators, dict):
            return _fallback_layer_specs()

        grouped: dict[str, list[MacroIndicatorSpec]] = {key: [] for key in LAYER_LABELS}
        for key, item in indicators.items():
            if not isinstance(item, dict):
                continue
            layer_key = MODULE_TO_LAYER.get(str(item.get("module") or ""))
            if not layer_key:
                continue
            label, tooltip = _indicator_label(key)
            display_code, display_label = _display_fields(key, label)
            sources = item.get("sources") if isinstance(item.get("sources"), list) else []
            provider = (
                sources[0].get("source") if sources and isinstance(sources[0], dict) else None
            )
            series_symbol = None
            if sources and isinstance(sources[0], dict):
                series_symbol = sources[0].get("symbol") or sources[0].get("series")
            transform_value = item.get("transform")
            grouped.setdefault(layer_key, []).append(
                MacroIndicatorSpec(
                    indicator_key=key,
                    label=label,
                    tooltip=tooltip,
                    layer_key=layer_key,
                    frequency=str(item.get("frequency") or "daily"),
                    unit=_unit_for_indicator(key, str(item.get("unit") or "")),
                    display_code=display_code,
                    display_label=display_label,
                    aliases=ALIASES.get(key, ()),
                    source_provider=provider,
                    transform=transform_value if isinstance(transform_value, str) else None,
                    series_symbol=series_symbol,
                )
            )

        layers = [
            MacroLayerSpec(key, LAYER_LABELS[key], tuple(items))
            for key, items in grouped.items()
            if items
        ]
        if not any(layer.layer_key == "event_window" for layer in layers):
            event_specs = [
                MacroIndicatorSpec(
                    indicator_key="fomc_event_window",
                    label="FOMC事件窗口",
                    tooltip="美联储议息会议前后风险窗口。",
                    layer_key="event_window",
                    frequency="fomc",
                    source_provider="federal_reserve",
                )
            ]
            layers.append(
                MacroLayerSpec("event_window", LAYER_LABELS["event_window"], tuple(event_specs))
            )
        return tuple(layers) if layers else _fallback_layer_specs()

    async def _indicator_read(
        self,
        layer: MacroLayerSpec,
        spec: MacroIndicatorSpec,
        latest_by_key: dict[str, Any],
        definitions: dict[str, Any],
    ) -> MacroOverviewIndicatorRead:
        _ = layer
        obs = _find_observation(latest_by_key, spec)
        if obs is None:
            derived = _derived_indicator_read(spec, latest_by_key)
            if derived is not None:
                return derived
            fallback = fallback_for_indicator(spec.indicator_key, None, spec.frequency)
            return self._indicator_from_fallback(spec, fallback)

        fallback = fallback_for_indicator(spec.indicator_key, obs, spec.frequency)
        value = getattr(obs, "value_num", None)
        text_value = getattr(obs, "value_text", None)
        signal_state = getattr(obs, "signal_state", None)
        status = _normalize_status(signal_state, fallback.get("status"), value, text_value)
        is_scored = _is_scored_indicator(
            spec.indicator_key,
            status,
            signal_state,
            value,
            text_value,
            fallback.get("is_scored"),
        )
        # Defense in depth: even if ETL already wrote 0% to the DB for an
        # indicator whose valid domain excludes zero, surface a
        # ``suspect_zero`` status so the UI never renders a misleading
        # literal 0% on unemployment-style indicators.
        if spec.indicator_key in TRANSFORM_AFFECTED_KEYS or spec.indicator_key.startswith(
            "unemployment"
        ):
            obs_unit = getattr(obs, "unit", None) or _unit_for_indicator(
                spec.indicator_key, spec.unit
            )
            if _looks_like_unemployment_zero(spec.indicator_key, value, obs_unit):
                status = "suspect_zero"
                is_scored = False
                block_reason = "value=0 落在失业率无效域。"
                value = None
        block_reason = None if is_scored else _score_block_reason(status, fallback)
        definition = definitions.get(getattr(obs, "indicator_key", spec.indicator_key))
        tooltip = getattr(definition, "display_name", None) or spec.tooltip
        obs_ts = getattr(obs, "observation_ts", None)
        status_reason = _status_reason(status)
        unit = _unit_for_indicator(spec.indicator_key, spec.unit)
        transform_applied: str | None = None
        transform_source: str | None = None

        observation_meta = getattr(obs, "value_json", None) or {}
        if observation_meta.get("observation_contract") == "macro-cpi-yearly-v1":
            tooltip = "未季调月度指数与去年同月比较；按当前来源序列计算，非首次公布值。"
        persisted_transform = observation_meta.get("transform_applied")
        if spec.indicator_key in TRANSFORM_AFFECTED_KEYS | {
            "cpi_yoy",
            "core_cpi_yoy",
        } and persisted_transform in {
            "mom_pct",
            "yoy_pct",
        }:
            unit = "%"
            transform_applied = persisted_transform
            transform_source = observation_meta.get("transform_source")

        return MacroOverviewIndicatorRead(
            indicator_key=spec.indicator_key,
            label=spec.label,
            display_code=spec.display_code,
            display_label=spec.display_label or spec.label,
            unit=unit,
            tooltip=tooltip,
            region="global",
            source_provider=getattr(obs, "source_provider", None) or spec.source_provider,
            value_num=value if _decimal_or_none(value) is not None else None,
            value_text=text_value,
            observation_ts=obs_ts,
            signal_state=signal_state,
            status=status,
            fallback_level=fallback.get("fallback_level"),
            is_scored=is_scored,
            score_block_reason=block_reason,
            status_reason=status_reason,
            insight=_indicator_insight(
                spec.label,
                value,
                text_value,
                status,
                is_scored,
                obs_ts,
                block_reason,
            ),
            transform_applied=transform_applied,
            transform_source=transform_source,
        )

    async def _apply_transform(
        self,
        spec: MacroIndicatorSpec,
        status: str,
        value: Any,
    ) -> tuple[Any | None, str | None]:
        """Run the configured transform on a fresh history window.

        Returns ``(new_value, source_ref)`` on success. Returns
        ``(None, None)`` on any failure so the caller keeps the original
        value (backward compatibility).
        """
        if status not in {"ok", "live"} or value is None:
            return None, None
        provider = self.provider_registry.resolve(
            source_provider=spec.source_provider, source_kind="raw_series"
        )
        if provider is None or not hasattr(provider, "fetch_history"):
            return None, None
        try:
            history = await provider.fetch_history(spec.series_symbol, lookback_points=14)
        except Exception:
            return None, None
        points = [
            (point.observation_ts, point.value)
            for point in history
            if point.observation_ts is not None
        ]
        if spec.transform == "yoy_pct":
            result = transforms.compute_yoy_pct(points)
        elif spec.transform == "mom_pct":
            result = transforms.compute_mom_pct(points)
        else:
            return None, None
        if result is None:
            return None, None
        computed_value, _latest_ts = result
        return float(computed_value), f"{spec.series_symbol}_{spec.transform}"

    def _indicator_from_fallback(
        self,
        spec: MacroIndicatorSpec,
        fallback: dict[str, Any],
    ) -> MacroOverviewIndicatorRead:
        value = fallback.get("value")
        latest_date = fallback.get("latest_date")
        status = str(fallback.get("status") or "missing")
        status_reason = _status_reason(status)
        score_block_reason = fallback.get("score_block_reason")
        if status == "unavailable_placeholder":
            status_reason, score_block_reason = _placeholder_reason(spec)
        numeric = _decimal_or_none(value)
        is_scored = _is_scored_indicator(
            spec.indicator_key,
            status,
            None,
            numeric,
            None,
            fallback.get("is_scored"),
        )
        if not is_scored:
            score_block_reason = score_block_reason or _score_block_reason(status, fallback)
        return MacroOverviewIndicatorRead(
            indicator_key=spec.indicator_key,
            label=spec.label,
            display_code=spec.display_code,
            display_label=spec.display_label or spec.label,
            unit=_unit_for_indicator(spec.indicator_key, spec.unit),
            tooltip=spec.tooltip,
            region="global",
            source_provider=str(fallback.get("source") or spec.source_provider or "placeholder"),
            value_num=numeric,
            value_text=None,
            observation_ts=_parse_datetime(latest_date),
            signal_state=None,
            status=status,
            fallback_level=fallback.get("fallback_level"),
            is_scored=is_scored,
            score_block_reason=score_block_reason,
            status_reason=status_reason,
            insight=_fallback_insight(spec.label, {**fallback, "is_scored": is_scored}),
        )

    def _latest_observations(self, observations: list[Any]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for item in observations:
            if getattr(item, "category", None) != "macro":
                continue
            key = getattr(item, "indicator_key", None)
            if not key:
                continue
            current = result.get(key)
            if current is None or getattr(item, "observation_ts", datetime.min) > getattr(
                current,
                "observation_ts",
                datetime.min,
            ):
                result[key] = item
        return result


def _load_indicator_map() -> dict[str, Any]:
    if not INDICATOR_MAP_PATH.exists():
        return {}
    try:
        return json.loads(INDICATOR_MAP_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _fallback_layer_specs() -> tuple[MacroLayerSpec, ...]:
    layers: list[MacroLayerSpec] = []
    for layer_key, indicator_keys in FALLBACK_LAYERS:
        specs = []
        for key in indicator_keys:
            label, tooltip = _indicator_label(key)
            display_code, display_label = _display_fields(key, label)
            specs.append(
                MacroIndicatorSpec(
                    indicator_key=key,
                    label=label,
                    tooltip=tooltip,
                    layer_key=layer_key,
                    unit=_unit_for_indicator(key),
                    display_code=display_code,
                    display_label=display_label,
                    aliases=ALIASES.get(key, ()),
                )
            )
        layers.append(MacroLayerSpec(layer_key, LAYER_LABELS[layer_key], tuple(specs)))
    return tuple(layers)


def _indicator_label(key: str) -> tuple[str, str]:
    if key in CANONICAL_LABEL_OVERRIDES:
        return CANONICAL_LABEL_OVERRIDES[key]
    if key in TRADFI_LABEL_OVERRIDES:
        return TRADFI_LABEL_OVERRIDES[key]
    if key in CLEAN_INDICATOR_LABELS:
        return CLEAN_INDICATOR_LABELS[key]
    if key in INDICATOR_LABELS:
        return INDICATOR_LABELS[key]
    readable = key.replace("_", " ").upper()
    return readable, f"{readable} 用于辅助判断宏观环境。"


def _display_fields(key: str, label: str) -> tuple[str | None, str]:
    code = DISPLAY_CODE_BY_INDICATOR.get(key)
    if not code:
        return None, label
    if key == "real_yield_5y":
        return code, label
    if label.upper().startswith(code.upper()):
        return code, label
    return code, f"{code} {label}"


def _unit_for_indicator(key: str, configured_unit: str | None = None) -> str:
    if key in FORCE_UNIT_BY_INDICATOR:
        return UNIT_BY_INDICATOR.get(key, str(configured_unit or "").strip())
    configured = str(configured_unit or "").strip()
    if configured:
        return configured
    return UNIT_BY_INDICATOR.get(key, "")


def _find_observation(latest_by_key: dict[str, Any], spec: MacroIndicatorSpec) -> Any | None:
    for key in (spec.indicator_key, *spec.aliases):
        if key in latest_by_key:
            return latest_by_key[key]
    return None


def _derived_indicator_read(
    spec: MacroIndicatorSpec,
    latest_by_key: dict[str, Any],
) -> MacroOverviewIndicatorRead | None:
    dependencies: tuple[tuple[str, ...], tuple[str, ...]]
    if spec.indicator_key == "us10y_3m_spread":
        dependencies = (
            ("us10y_yield", "us_10y_yield", "ust_10y_yield"),
            ("us03m_yield",),
        )
    elif spec.indicator_key == "real_yield_10y":
        dependencies = (
            ("us10y_yield", "us_10y_yield", "ust_10y_yield"),
            ("breakeven_10y",),
        )
    else:
        return None

    left = _observation_by_any_key(latest_by_key, dependencies[0])
    right = _observation_by_any_key(latest_by_key, dependencies[1])
    left_value = _decimal_or_none(getattr(left, "value_num", None) if left else None)
    right_value = _decimal_or_none(getattr(right, "value_num", None) if right else None)
    if left_value is None or right_value is None:
        return None

    value = left_value - right_value
    left_ts = getattr(left, "observation_ts", None)
    right_ts = getattr(right, "observation_ts", None)
    obs_ts = min(
        [item for item in (left_ts, right_ts) if isinstance(item, datetime)],
        default=None,
    )
    status = "ok"
    is_scored = _is_scored_indicator(
        spec.indicator_key,
        status,
        None,
        value,
        None,
        True,
    )
    return MacroOverviewIndicatorRead(
        indicator_key=spec.indicator_key,
        label=spec.label,
        display_code=spec.display_code,
        display_label=spec.display_label or spec.label,
        unit=_unit_for_indicator(spec.indicator_key, spec.unit),
        tooltip=spec.tooltip,
        region="global",
        source_provider="derived",
        value_num=value,
        value_text=None,
        observation_ts=obs_ts,
        signal_state="neutral",
        status=status,
        fallback_level="derived",
        is_scored=is_scored,
        score_block_reason=None if is_scored else "缺少可评分依赖项。",
        status_reason="由可用宏观指标派生。",
        insight=_indicator_insight(
            spec.label,
            value,
            None,
            status,
            is_scored,
            obs_ts,
        ),
    )


def _observation_by_any_key(latest_by_key: dict[str, Any], keys: tuple[str, ...]) -> Any | None:
    for key in keys:
        item = latest_by_key.get(key)
        if item is not None:
            return item
    return None


def _normalize_status(
    signal_state: str | None,
    fallback_status: Any,
    value: Any | None,
    text_value: str | None,
) -> str:
    text = str(text_value or "").strip().lower()
    state = str(signal_state or "").strip().lower()
    if state in NON_SCORABLE_STATUSES or state in INVALID_TEXT_VALUES:
        return state
    if text in INVALID_TEXT_VALUES or text in NON_SCORABLE_STATUSES:
        return text if text != "unavailable" else "source_error"
    if value is None and text:
        return "ok"
    if fallback_status and str(fallback_status) not in {"missing", "pending"}:
        return str(fallback_status)
    return "ok"


def _is_scored_indicator(
    indicator_key: str,
    status: str,
    signal_state: str | None,
    value: Any | None,
    text_value: str | None,
    fallback_scored: Any,
) -> bool:
    normalized_status = str(status or "missing").lower()
    normalized_signal = str(signal_state or "").lower()
    normalized_text = str(text_value or "").strip().lower()
    if normalized_status in NON_SCORABLE_STATUSES or normalized_signal in NON_SCORABLE_STATUSES:
        return False
    if normalized_text in INVALID_TEXT_VALUES:
        return False
    if _decimal_or_none(value) is not None:
        return bool(fallback_scored)
    return (
        indicator_key in SCORABLE_TEXT_INDICATORS
        and normalized_text in DEFAULT_MACRO_SCORING_ENGINE.EVENT_SCORES
    )


UNEMPLOYMENT_LIKE_KEYS = frozenset({"unemployment_rate", "us_unemployment_rate"})
PERCENT_UNIT_HINTS = frozenset({"%", "percent"})


def _looks_like_unemployment_zero(indicator_key: str, value: Any, unit: Any) -> bool:
    """Service-layer check that flags a literal 0 on unemployment-like
    indicators even when the data layer defense did not fire (e.g. the
    observation came straight from the repository without going through
    ``fallback_resolver``)."""
    if indicator_key not in UNEMPLOYMENT_LIKE_KEYS:
        return False
    normalized_unit = str(unit or "").strip().lower()
    if normalized_unit not in PERCENT_UNIT_HINTS:
        return False
    if value is None:
        return False
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or stripped.lower() in {"none", "null", "nan"}:
            return False
        try:
            return float(stripped) == 0
        except (TypeError, ValueError):
            return False
    return value == 0 or value == 0.0


def _score_block_reason(status: str, fallback: dict[str, Any]) -> str:
    return (
        fallback.get("score_block_reason")
        or fallback.get("status_reason")
        or _status_reason(status)
    )


def _decimal_or_none(value: Any | None) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _score_indicator(item: MacroOverviewIndicatorRead) -> int:
    result = DEFAULT_MACRO_SCORING_ENGINE.score(item)
    return int(result.score) if result.score is not None else 50


def _apply_macro_scoring_metadata(items: list[MacroOverviewIndicatorRead]) -> None:
    for item in items:
        result = DEFAULT_MACRO_SCORING_ENGINE.score(item)
        item.score = result.score
        item.formula_id = result.formula_id
        item.score_reason = result.reason
        if item.is_scored:
            item.is_scored = result.is_scored
        if result.reason == "event_state_unavailable":
            item.status = "source_unavailable"
            item.status_reason = _status_reason(item.status)
            item.score_block_reason = _humanize_block_reason(result.reason)
        if not item.is_scored:
            item.score_block_reason = _humanize_block_reason(
                item.score_block_reason or result.reason
            )
            item.direction = None
            item.direction_label = None
            if item.status == "source_unavailable":
                item.insight = f"{item.label}来源当前不可用。"
            elif item.value_num is not None or item.value_text:
                item.insight = f"{item.label}有数据但暂不参与评分：{item.score_block_reason}"
            continue
        if result.score is None:
            # is_scored=True must always carry a concrete score; never
            # fabricate a neutral 50 for a missing formula result.
            item.is_scored = False
            item.score_block_reason = (
                item.score_block_reason or "评分公式未返回分数，暂不参与评分。"
            )
            item.direction = None
            item.direction_label = None
            continue
        score = int(result.score)
        if score >= 65:
            item.direction = "bullish"
            item.direction_label = "偏多"
        elif score <= 35:
            item.direction = "bearish"
            item.direction_label = "偏空"
        else:
            item.direction = "neutral"
            item.direction_label = "中性"


BLOCK_REASON_LABELS = {
    "event_state_unavailable": "事件来源未就绪，不能生成事件评分。",
    "display_only": "该指标为展示型指标（绝对量纲，暂无评分阈值），仅展示不参与总分。",
    "registry_rule_missing": "评分规则尚未配置，数据仅展示。",
    "missing_value": "缺少可评分数值。",
    "text_value": "该指标为文本状态，不参与数值评分。",
    "history_insufficient": "历史数据不足，无法计算动量。",
    "invalid_history": "历史数据无效，无法计算动量。",
}


def _humanize_block_reason(reason: str | None) -> str:
    if reason is None:
        return "暂不参与评分。"
    return BLOCK_REASON_LABELS.get(str(reason), str(reason))


def _event_window_state(display_status: str) -> str:
    normalized = str(display_status or "").strip().lower()
    mapping = {
        "清朗": "clear",
        "娓呮櫚": "clear",
        "clear": "clear",
        "normal": "clear",
        "inactive": "clear",
        "临近发布": "pre_event",
        "涓磋繎鍙戝竷": "pre_event",
        "pre_event": "pre_event",
        "事件进行中": "live_event",
        "浜嬩欢杩涜涓": "live_event",
        "live_event": "live_event",
        "刚发布": "post_event",
        "鍒氬彂甯": "post_event",
        "post_event": "post_event",
    }
    return mapping.get(normalized, "unknown")


def _score_to_bias(score: int) -> str:
    if score >= 65:
        return "偏多"
    if score <= 35:
        return "偏空"
    return "中性"


def _score_band(score: int) -> str:
    if score >= 70:
        return "显著偏暖"
    if score >= 55:
        return "温和偏暖"
    if score <= 30:
        return "显著偏紧"
    if score <= 45:
        return "温和偏紧"
    return "宏观中性"


def _layer_summary(
    label: str,
    score: int,
    scored: list[MacroOverviewIndicatorRead],
    total: int,
) -> str:
    if not scored:
        return f"{label}暂无可评分数据，仅保留状态展示。"
    return f"{label}当前为{_score_to_bias(score)}，参与评分 {len(scored)}/{total}。"


LAYER_CONTRIBUTION_WEIGHTS = {
    "rates_policy": 0.24,
    "inflation": 0.19,
    "growth_labor": 0.19,
    "liquidity_credit": 0.11,
    "fed_operations": 0.10,
    "cross_asset_confirmation": 0.11,
    "event_window": 0.06,
}
# Weights must cover every layer and sum to 1 so that a 0–100 layer
# score can move the total across the full range. Normalization guards
# against future additions silently dropping a layer from the total
# (fed_operations was missing before 2026-08-19 and its score never
# affected the total).
assert sum(LAYER_CONTRIBUTION_WEIGHTS.values()) == 1.0, "layer contribution weights must sum to 1.0"


def _layer_contributions(
    layer_scores: dict[str, int],
    layers: list[MacroOverviewLayerRead] | None = None,
) -> dict[str, float]:
    """Contribution of each layer to the total macro score.

    The contribution is ``(layer_score - 50) * weight`` scaled by the
    share of scored indicators in that layer. A layer with few effective
    indicators (e.g. 2/4) still shows its real mean score but pulls the
    total proportionally less, so sparse coverage cannot masquerade as a
    confident signal.

    This scaling deliberately keeps ``total_count`` in the denominator, unlike
    ``_scored_share``: it answers "how much of the layer stands behind this
    score", where a display-only indicator genuinely does not stand behind it.
    Data *coverage* is a different question and is not measured here.
    """
    total_weight = sum(LAYER_CONTRIBUTION_WEIGHTS.values())
    coverages: dict[str, float] = {}
    if layers:
        for layer in layers:
            total = layer.total_count or 0
            coverages[layer.layer_key] = (layer.effective_count or 0) / total if total else 0.0
    contributions: dict[str, float] = {}
    for key, weight in LAYER_CONTRIBUTION_WEIGHTS.items():
        coverage = coverages.get(key, 1.0)
        contributions[key] = round(
            (layer_scores.get(key, 50) - 50) * (weight / total_weight) * coverage,
            2,
        )
    return contributions


def _total_score(contributions: dict[str, float]) -> int:
    return round(max(0, min(100, 50 + sum(contributions.values()))))


def _data_completeness(layers: list[MacroOverviewLayerRead]) -> dict[str, float]:
    # ``total_count`` stays the full catalogue so ``_regime_summary`` can still
    # print "参与评分指标 37/48". ``ratio`` is scored/scorable: the share of the
    # indicators we *could* score that we did score. Display-only indicators are
    # excluded from the denominator because their absence from the score is a
    # rule decision, not missing data — including them made this read 77% while
    # all 48 indicators carried live values.
    total = sum(layer.total_count for layer in layers)
    scorable = sum(_scorable_count(layer) for layer in layers)
    effective = sum(layer.effective_count for layer in layers)
    ratio = effective / scorable if scorable else 0.0
    return {
        "effective_count": effective,
        "scorable_count": scorable,
        "total_count": total,
        "ratio": round(ratio, 4),
        "percent": round(ratio * 100, 2),
    }


def _display_only_count(layer: MacroOverviewLayerRead) -> int:
    """Indicators in this layer that can never be scored, by design.

    Their registry rule carries ``scoring_policy: "display_only"``: real data,
    displayed, but no threshold to score against (Fed balance sheet, M2, SPY…).
    They are counted in ``total_count`` but must not be counted as a data gap.
    """
    return sum(1 for item in layer.indicators if item.score_reason == DISPLAY_ONLY_REASON)


def _scorable_count(layer: MacroOverviewLayerRead) -> int:
    """Indicators in this layer that a scoring rule exists for."""
    return max(0, (layer.total_count or 0) - _display_only_count(layer))


def _scored_share(layer: MacroOverviewLayerRead) -> float:
    """Share of *scorable* indicators that actually produced a score.

    Dividing by ``total_count`` instead conflates "no scoring rule" with "no
    data": ``fed_operations`` is 6/11 display-only, so its scored share sat at
    45.5% permanently and pinned the whole macro overview to low confidence no
    matter how complete the underlying data was. 0.0 when the layer has nothing
    scoreable — callers must skip such a layer rather than treat it as empty.
    """
    scorable = _scorable_count(layer)
    return (layer.effective_count or 0) / scorable if scorable else 0.0


def _confidence(
    completeness: dict[str, float],
    layers: list[MacroOverviewLayerRead] | None = None,
) -> str:
    ratio = float(completeness.get("ratio") or 0)
    if layers:
        # A layer that scored fewer than half of its scorable indicators should
        # not keep the overview at "high" confidence; cap by the sparsest such
        # layer. Layers with nothing scoreable are skipped: there is no scoring
        # to be short of.
        scored_layers = [layer for layer in layers if _scorable_count(layer)]
        if scored_layers:
            min_coverage = min(_scored_share(layer) for layer in scored_layers)
            if min_coverage < 0.5:
                return "low"
    if ratio >= 0.75:
        return "high"
    if ratio >= 0.45:
        return "medium"
    return "low"


def _operation_bias(score: int, completeness: dict[str, float]) -> str:
    if float(completeness.get("ratio") or 0) < 0.35:
        return "observe"
    if score >= 55:
        return "bullish"
    if score <= 45:
        return "bearish"
    return "neutral"


def _regime_key(score: int) -> str:
    if score >= 55:
        return "risk_on"
    if score <= 45:
        return "risk_off"
    return "neutral"


def _regime_label(score: int) -> str:
    return {
        "risk_on": "宏观偏暖",
        "risk_off": "宏观偏紧",
        "neutral": "宏观中性",
    }[_regime_key(score)]


def _regime_summary(score: int, completeness: dict[str, float]) -> str:
    return (
        f"宏观总分 {score}，评分区间为{_score_band(score)}；参与评分指标 "
        f"{int(completeness.get('effective_count') or 0)}/"
        f"{int(completeness.get('total_count') or 0)}。"
    )


def _score_explanation(score: int, contributions: dict[str, float]) -> str:
    parts = [
        f"{LAYER_LABELS.get(key, key)}贡献 {value:+.2f}" for key, value in contributions.items()
    ]
    return "宏观总分以 50 的中性基准为起点；" + "；".join(parts) + f"；当前总分 {score}。"


def _warnings(layers: list[MacroOverviewLayerRead]) -> list[str]:
    warnings: list[str] = []
    for layer in layers:
        if not layer.is_scored:
            warnings.append(f"{layer.label_cn}暂无可评分数据。")
        elif layer.effective_count < max(1, _scorable_count(layer) // 3):
            warnings.append(f"{layer.label_cn}参与评分指标偏少，置信度较低。")
    return warnings[:6]


def _indicator_insight(
    label: str,
    value: Any | None,
    text_value: str | None,
    status: str,
    is_scored: bool,
    observation_ts: datetime | None,
    block_reason: str | None = None,
) -> str:
    if not is_scored:
        reason = block_reason or _status_reason(status)
        return f"{label}有数据但暂不参与评分：{reason}"
    shown = _format_macro_value(value, text_value)
    suffix = f"，更新时间 {observation_ts.date().isoformat()}" if observation_ts else ""
    return f"{label}：{shown}{suffix}。"


def _format_macro_value(value: Any | None, text_value: str | None = None) -> str:
    shown = value if value is not None else text_value
    if shown is None or shown == "":
        return "—"
    if str(shown).strip().lower() in INVALID_TEXT_VALUES:
        return "—"
    number = _decimal_or_none(shown)
    if number is None:
        return str(shown)
    rounded = number.quantize(Decimal("0.01"))
    return format(rounded.normalize(), "f")


def _fallback_insight(label: str, fallback: dict[str, Any]) -> str:
    if fallback.get("is_scored"):
        return f"{label}使用{_fallback_label(fallback.get('fallback_level'))}，已纳入评分。"
    reason = fallback.get("score_block_reason") or fallback.get("status_reason") or "暂不参与评分。"
    return f"{label}暂不参与评分：{reason}"


def _fallback_label(value: Any) -> str:
    mapping = {
        "live_api": "实时接口",
        "seed_cache": "种子缓存",
        "stale_cache": "过期缓存",
        "web_cached": "网页快照",
        "unavailable_placeholder": "占位行",
    }
    return mapping.get(str(value), "缓存")


def _status_reason(status: str) -> str:
    mapping = {
        "ok": "数据可用。",
        "live": "实时接口可用。",
        "cached": "使用缓存数据。",
        "stale_cache": "使用过期缓存，置信度降低。",
        "seed_cache": "使用种子缓存，置信度较低。",
        "stale_seed": "种子缓存过期，只展示不评分。",
        "web_cached": "网页快照只展示不评分。",
        "missing": "缺少观测值。",
        "auth_missing": "数据源未配置 API Key。",
        "unavailable": "数据源暂不可用。",
        "unavailable_placeholder": "占位行不参与评分。",
        "source_error": "数据源请求失败。",
        "source_unavailable": "数据源暂不可用。",
        "rate_limited": "数据源限流。",
        "parser_error": "数据源返回格式无法解析。",
        "disabled": "数据源已禁用。",
        "not_implemented": "数据源尚未接入。",
        "pending": "后台正在准备数据。",
        "pending_release": "指标等待正式发布。",
        "proxy_required_unavailable": "当前网络可能需要代理，但未检测到可用代理。",
    }
    return mapping.get(str(status), "状态暂不可用。")


def _placeholder_reason(spec: MacroIndicatorSpec) -> tuple[str, str]:
    provider = (spec.source_provider or "").lower()
    if spec.indicator_key in {"us10y_2y_spread", "us10y_3m_spread", "real_yield_10y"}:
        return (
            "该指标依赖其他宏观序列，依赖项缺失时不会派生。",
            "缺依赖指标",
        )
    if provider in {"tiingo", "openexchangerates", "alpha_vantage", "twelvedata"}:
        return (
            "该指标需第三方行情源 API Key，请确认配置有效后执行宏观刷新。",
            "待接入行情源或 API Key",
        )
    if provider in {"fred", "bls", "bea", "gateio", "gateio_rwa"}:
        return (
            "当前运行缓存中没有该指标，需要执行宏观刷新并确认数据源可达。",
            "同步未运行或缓存未命中",
        )
    return (
        "当前指标尚未配置可用数据源映射。",
        "无数据源映射",
    )


def _event_items(events: list[Any], now: datetime) -> list[MacroOverviewEventRead]:
    items: list[MacroOverviewEventRead] = []
    for event in events[:30]:
        scheduled = _ensure_aware(event.scheduled_at)
        delta_hours = (scheduled - now).total_seconds() / 3600
        if abs(delta_hours) > 24 * 14:
            continue
        label = (
            "已发布"
            if event.status == "released"
            else ("待核验发布值" if scheduled <= now else "即将发布")
        )
        items.append(
            MacroOverviewEventRead(
                event_id=event.event_id,
                event_key=event.event_key,
                title=event.title,
                country_code=event.country_code,
                importance=event.importance,
                status=event.status,
                scheduled_at=scheduled,
                actual_value_num=event.actual_value_num,
                consensus_value_num=event.consensus_value_num,
                previous_value_num=event.previous_value_num,
                surprise_num=event.surprise_num,
                window_label=label,
                summary=f"{event.title}处于宏观事件观察窗口。",
            )
        )
    return items


def _event_window(events: list[Any], now: datetime) -> tuple[str, str, Any | None]:
    future = [
        event
        for event in events
        if _ensure_aware(event.scheduled_at) >= now
        and (getattr(event, "payload_json", {}) or {})
        .get("provenance", {})
        .get("time_precision", "minute")
        == "minute"
    ]
    future.sort(key=lambda item: _ensure_aware(item.scheduled_at))
    if not future:
        return "清晰", "暂无临近高影响宏观事件。", None
    next_event = future[0]
    hours = (_ensure_aware(next_event.scheduled_at) - now).total_seconds() / 3600
    if hours <= 24:
        return "临近发布", f"下一项重点事件为 {next_event.title}，建议降低事件前追单。", next_event
    return "清晰", f"下一项重点事件为 {next_event.title}。", next_event


def _parse_datetime(value: Any | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _ensure_aware(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _ensure_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
