"""Archive only the code-owned pure reading graph; never execute supplied JS."""

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

from app.schemas.research_reading import ReadingArtifact, ReadingRules
from app.services.research_capture_pool import capture_inputs
from app.services.research_compression_capture import compression_dependencies
from app.services.research_divergence_evolution_capture import evolution_dependencies
from app.services.research_fomc_capture import fomc_dependencies, prior_request
from app.services.research_macro_capture import macro_dependencies
from app.services.research_participation_capture import participation_dependencies

RULE_ROOT = Path(__file__).resolve().parents[1] / "static" / "pages" / "research"
LEGACY_RULE_FILES = ("model.js", "observations.js", "reasoning.js")
RULE_FILES = (*LEGACY_RULE_FILES, "situation_inputs.js", "situations.js")
CONDITION_RULE_FILES = (*RULE_FILES, "condition_transitions.js")
SCENARIO_RULE_FILES = (*CONDITION_RULE_FILES, "situation_transitions.js")
MOMENTUM_RULE_FILES = (*SCENARIO_RULE_FILES, "momentum.js")
CLASSIC_RULE_FILES = (*MOMENTUM_RULE_FILES, "classic.js")
CONTEXT_RULE_FILES = (*CLASSIC_RULE_FILES, "indicator_context.js")
PRIMARY_RULE_FILES = (*CONTEXT_RULE_FILES, "primary_context.js", "reading_v18.js")
HORIZON_RULE_FILES = (*PRIMARY_RULE_FILES, "horizons.js", "reading_v19.js")
MODEL_RULE_FILES = (*HORIZON_RULE_FILES, "model_context.js", "reading_v20.js")
MACRO_RULE_FILES = (*MODEL_RULE_FILES, "macro_release_context.js", "reading_v21.js")

DYNAMIC_RULE_FILES = (*MACRO_RULE_FILES, "dynamic_horizons.js", "reading_v22.js")


DIVERGENCE_RULE_FILES = (*DYNAMIC_RULE_FILES, "divergence_context.js", "reading_v23.js")
EVOLUTION_RULE_FILES = (*DIVERGENCE_RULE_FILES, "evolution_context.js", "reading_v24.js")
COMPRESSION_RULE_FILES = (
    *EVOLUTION_RULE_FILES,
    "capture_v3.js",
    "compression_context.js",
    "reading_v25.js",
)
PARTICIPATION_RULE_FILES = (
    *COMPRESSION_RULE_FILES,
    "capture_v4.js",
    "participation_context.js",
    "reading_v26.js",
)


FOMC_RULE_FILES = (*PARTICIPATION_RULE_FILES, "capture_v5.js", "fomc_history.js", "reading_v27.js")


def rule_files(version):
    if version == "research-reading-v28":
        return (*FOMC_RULE_FILES[:-1], "reading_v28.js")
    if version == "research-reading-v27":
        return FOMC_RULE_FILES
    if version == "research-reading-v26":
        return PARTICIPATION_RULE_FILES
    if version == "research-reading-v25":
        return COMPRESSION_RULE_FILES
    if version == "research-reading-v24":
        return EVOLUTION_RULE_FILES
    if version == "research-reading-v23":
        return DIVERGENCE_RULE_FILES
    if version == "research-reading-v22":
        return DYNAMIC_RULE_FILES
    if version == "research-reading-v21":
        return MACRO_RULE_FILES
    if version == "research-reading-v20":
        return MODEL_RULE_FILES
    if version == "research-reading-v19":
        return HORIZON_RULE_FILES
    if version == "research-reading-v18":
        return PRIMARY_RULE_FILES
    if version == "research-reading-v17":
        return CONTEXT_RULE_FILES
    if version == "research-reading-v16":
        return CLASSIC_RULE_FILES
    if version == "research-reading-v15":
        return MOMENTUM_RULE_FILES
    if version == "research-reading-v14":
        return SCENARIO_RULE_FILES
    if version == "research-reading-v13":
        return CONDITION_RULE_FILES
    if version in {"research-reading-v11", "research-reading-v12"}:
        return RULE_FILES
    return LEGACY_RULE_FILES


def condition_dependencies(request):
    """Explicit receipt roots for the verified historical price publications."""
    if request.output.get("version") not in {
        "research-reading-v13",
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }:
        return (), ()
    context = (capture_inputs(request).get("observations") or {}).get("condition_context")
    if not context:
        return (), ()
    historical = context["historical"]
    snapshots = tuple(
        sorted(
            {
                frame["source_snapshot_id"]
                for key in ("four_hour", "daily")
                if (frame := historical.get(key)) is not None
            }
        )
    )
    attempts = tuple(
        sorted(
            {
                identity
                for key in ("four_hour_attempt_id", "daily_attempt_id")
                if (identity := historical.get(key)) is not None
            }
        )
    )
    return snapshots, attempts


def historical_dependencies(request):
    """Only typed source paths are references; arbitrary fact metadata is not."""
    result = {name: set() for name in ("facts", "forecasts", "attempts", "calendars")}
    if request.output.get("version") not in {
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }:
        return {name: () for name in result}
    h = (capture_inputs(request).get("observations") or {}).get("historical_research")
    if not h:
        return {name: () for name in result}
    records = []
    result["attempts"].update(h.get("coinglass_attempt_ids", []))
    result["attempts"].update(h.get("source_attempt_ids", []))

    def attempt(value, key):
        if value and value.get(key):
            result["attempts"].add(value[key])

    observations = h.get("observations") or {}
    for metric in observations.get("metrics", []):
        records.extend([metric.get("before"), metric.get("after")])
        attempt(metric, "publication_attempt_id")
    flow = observations.get("flow")
    if flow:
        records.append(flow.get("record"))
        attempt(flow, "publication_attempt_id")
    for source in (h.get("coinglass") or {}).get("sources", []):
        records.append(source.get("record"))
    for name in ("evidence", "onchain", "eth_staking", "eth_withdrawals"):
        view = h.get(name) or {}
        records.extend(view.get("records", []))
        attempt(
            view,
            "source_attempt_id" if name == "evidence" else "publication_attempt_id",
        )
    liquidity = h.get("liquidity") or {}
    for source in liquidity.get("sources", []):
        records.append(source.get("record"))
        attempt(source, "attempt_id")
    records.extend((liquidity.get("persistence") or {}).get("observations", []))
    for source in (h.get("macro_context") or {}).get("sources", []):
        records.extend(source.get("facts", []))
        result["forecasts"].update(r["forecast_id"] for r in source.get("forecasts", []))
        attempt(source, "publication_attempt_id")
    result["facts"].update(r["fact_id"] for r in records if r)
    calendar = h.get("calendar")
    if calendar and calendar.get("status") == "schedule_only":
        result["calendars"].add(calendar["calendar_id"])
    return {name: tuple(sorted(ids)) for name, ids in result.items()}


def canonical_bytes(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


def content_hash(value):
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def validate_rules(rules):
    prior_version = (
        "research-reading-v26"
        if rules.reader_version in {"research-reading-v27", "research-reading-v28"}
        else rules.reader_version
    )
    context_version = prior_version in {
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    classic_version = prior_version in {
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    momentum_version = prior_version in {
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    scenario_version = prior_version in {
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    condition_version = prior_version in {
        "research-reading-v13",
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    situation_version = prior_version in {
        "research-reading-v11",
        "research-reading-v12",
        "research-reading-v13",
        "research-reading-v14",
        "research-reading-v15",
        "research-reading-v16",
        "research-reading-v17",
        "research-reading-v18",
        "research-reading-v19",
        "research-reading-v20",
        "research-reading-v21",
        "research-reading-v22",
        "research-reading-v23",
        "research-reading-v24",
        "research-reading-v25",
        "research-reading-v26",
    }
    expected_files = rule_files(rules.reader_version)
    if set(rules.files) != set(expected_files) or content_hash(rules.files) != rules.rule_digest:
        raise ValueError("reading_rules_integrity_invalid")
    for name, source in rules.files.items():
        if len(source.encode()) > 128000:
            raise ValueError("reading_rules_size_invalid")
        imports = re.findall(r"\bfrom\s+[\"\']([^\"\']+)[\"\']", source)
        expected = {
            "model.js": [],
            "observations.js": ["./model.js"],
            "reasoning.js": ["./model.js", "./observations.js"]
            + (["./situation_inputs.js", "./situations.js"] if situation_version else [])
            + (["./condition_transitions.js"] if condition_version else []),
            # scenario_transitions is a separate, bounded comparison layer.
            "situation_inputs.js": ["./model.js", "./observations.js"]
            + (["./momentum.js"] if momentum_version else [])
            + (["./classic.js"] if classic_version else []),
            # Context is a separate pure leaf; old archived graphs stay exact.
            "situations.js": (["./momentum.js"] if momentum_version else [])
            + (["./classic.js"] if classic_version else []),
            "condition_transitions.js": ["./situations.js"],
            "situation_transitions.js": ["./momentum.js"] if momentum_version else [],
            "momentum.js": [],
            "classic.js": [],
            "indicator_context.js": [],
            "primary_context.js": ["./model.js"],
            "horizons.js": ["./model.js", "./primary_context.js"],
            "reading_v19.js": [
                "./reading_v18.js",
                "./horizons.js",
                "./situation_transitions.js",
            ],
            "model_context.js": [],
            "reading_v20.js": ["./reading_v19.js", "./model_context.js"],
            "macro_release_context.js": [],
            "divergence_context.js": ["./macro_release_context.js"],
            "reading_v23.js": ["./reading_v22.js", "./divergence_context.js"],
            "evolution_context.js": ["./macro_release_context.js"],
            "reading_v24.js": ["./reading_v23.js", "./evolution_context.js"],
            "capture_v3.js": ["./evolution_context.js"],
            "capture_v4.js": ["./evolution_context.js", "./capture_v3.js"],
            "capture_v5.js": ["./evolution_context.js", "./capture_v4.js"],
            "fomc_history.js": ["./macro_release_context.js"],
            "reading_v27.js": ["./reading_v26.js", "./capture_v5.js", "./fomc_history.js"],
            "reading_v28.js": ["./reading_v26.js", "./capture_v5.js", "./fomc_history.js"],
            "participation_context.js": ["./macro_release_context.js"],
            "reading_v26.js": ["./reading_v25.js", "./capture_v4.js", "./participation_context.js"],
            "compression_context.js": ["./macro_release_context.js"],
            "reading_v25.js": ["./reading_v24.js", "./capture_v3.js", "./compression_context.js"],
            "dynamic_horizons.js": ["./horizons.js"],
            "reading_v22.js": [
                "./reading_v21.js",
                "./dynamic_horizons.js",
                "./primary_context.js",
                "./horizons.js",
                "./situation_transitions.js",
                "./macro_release_context.js",
            ],
            "reading_v21.js": [
                "./reading_v20.js",
                "./macro_release_context.js",
                "./primary_context.js",
                "./horizons.js",
                "./situation_transitions.js",
            ],
            "reading_v18.js": [
                "./reasoning.js",
                "./primary_context.js",
                "./situation_transitions.js",
            ],
        }[name]
        if context_version and name in {
            "situation_inputs.js",
            "situations.js",
            "situation_transitions.js",
        }:
            expected += ["./indicator_context.js"]
        if name == "condition_transitions.js" and rules.reader_version == "research-reading-v28":
            expected += ["./model.js"]
        if name == "reasoning.js" and scenario_version:
            expected += ["./situation_transitions.js"]
        if sorted(imports) != sorted(expected) or re.search(r"\bimport\s*\(", source):
            raise ValueError("reading_rules_dependency_invalid")
    entry = (
        "reading_v28.js"
        if rules.reader_version == "research-reading-v28"
        else "reading_v27.js"
        if rules.reader_version == "research-reading-v27"
        else "reading_v26.js"
        if rules.reader_version == "research-reading-v26"
        else "reading_v25.js"
        if rules.reader_version == "research-reading-v25"
        else "reading_v24.js"
        if rules.reader_version == "research-reading-v24"
        else "reading_v23.js"
        if rules.reader_version == "research-reading-v23"
        else "reading_v22.js"
        if rules.reader_version == "research-reading-v22"
        else "reading_v21.js"
        if rules.reader_version == "research-reading-v21"
        else "reading_v20.js"
        if rules.reader_version == "research-reading-v20"
        else "reading_v19.js"
        if rules.reader_version == "research-reading-v19"
        else "reading_v18.js"
        if rules.reader_version == "research-reading-v18"
        else "reasoning.js"
    )
    match = re.search(
        r'export const REASONING_VERSION = "(research-reading-v\d+)";',
        rules.files[entry],
    )
    if not match or match[1] != rules.reader_version:
        raise ValueError("reading_rules_version_invalid")
    return rules


def current_rules():
    reader = (RULE_ROOT / "reading_v28.js").read_bytes().decode("utf-8")
    version = re.search(r'export const REASONING_VERSION = "(research-reading-v\d+)";', reader)
    if not version:
        raise ValueError("reading_rules_version_invalid")
    names = rule_files(version[1])
    files = {name: (RULE_ROOT / name).read_bytes().decode("utf-8") for name in names}
    return validate_rules(
        ReadingRules(reader_version=version[1], rule_digest=content_hash(files), files=files)
    )


def validate_artifact(value, receipt):
    artifact = ReadingArtifact.model_validate(value)
    validate_rules(artifact.rules)
    request = artifact.request
    prior = prior_request(request)
    snapshots, attempts = condition_dependencies(prior)
    historical = historical_dependencies(prior)
    macro = macro_dependencies(prior)
    evolution = evolution_dependencies(prior)
    compression = compression_dependencies(prior)
    participation = participation_dependencies(prior)
    fomc = fomc_dependencies(request)
    macro["macro_price_snapshot_ids"] = tuple(
        sorted(set(macro["macro_price_snapshot_ids"]) | set(fomc["prices"]))
    )
    if (
        request.output.get("version") in {"research-reading-v27", "research-reading-v28"}
        and tuple(sorted(value for value in receipt.fact_ids if value.startswith("fomc-release:")))
        != fomc["facts"]
    ):
        raise ValueError("reading_fomc_artifact_references_invalid")
    if (
        content_hash(request.model_dump(mode="json")) != receipt.request_hash
        or artifact.rules.rule_digest != request.rule_digest
        or artifact.rules.rule_digest != receipt.rule_digest
        or artifact.rules.reader_version != receipt.reader_version
        or request.output.get("version") != receipt.reader_version
        or request.inputs.get("asset") != receipt.asset
        or request.inputs.get("product") != receipt.product
        or request.output.get("asset") != receipt.asset
        or request.output.get("product") != receipt.product
        or request.output.get("title") != receipt.title
        or request.output.get("availability") != receipt.availability
        or datetime.fromisoformat(request.inputs["data"]["generated_at"].replace("Z", "+00:00"))
        != receipt.as_of
        or tuple(
            p["snapshot"]["snapshot_id"] for p in request.inputs["data"]["prices"] if p["snapshot"]
        )
        != receipt.price_snapshot_ids
        or snapshots != receipt.context_snapshot_ids
        or tuple(sorted(set(attempts) | set(historical["attempts"]))) != receipt.context_attempt_ids
        or historical["facts"] != receipt.context_fact_ids
        or historical["forecasts"] != receipt.context_forecast_ids
        or historical["calendars"] != receipt.context_calendar_ids
        or any(tuple(getattr(receipt, key)) != identities for key, identities in macro.items())
        or any(tuple(getattr(receipt, key)) != identities for key, identities in evolution.items())
        or any(
            tuple(getattr(receipt, key)) != identities for key, identities in compression.items()
        )
        or any(
            tuple(getattr(receipt, key)) != identities for key, identities in participation.items()
        )
    ):
        raise ValueError("reading_artifact_identity_invalid")
    return artifact
