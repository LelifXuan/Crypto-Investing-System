"""Reject altered delivery bytes and imports borrowed from the developer checkout."""

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from scripts.build_private_portable import PREFIX, execution_metadata, research_metadata
from scripts.verify_portable_package import verify
from scripts.verify_portable_runtime import package_environment, validate_origins


def bundle(tmp_path, *, mutation=None, metadata=None):
    files = {
        "start.bat": b"@echo off",
        "source/app/main.py": b"# original application",
        "source/runtime_python/python.exe": b"layout fixture, never executed",
        "source/.env": b"COINGLASS_API_KEY=test-placeholder\n",
        "PACKAGE-README.md": b"private fixture",
    }
    if metadata is not None:
        files.update(
            {
                "source/app/static/pages/research/reasoning.js": (
                    b'export const REASONING_VERSION = "research-reading-v2";'
                ),
                "source/app/static/pages/research.js": b"// app",
                "source/app/static/research.css": b"/* css */",
            }
        )
    manifest = {
        "embeds_local_env": True,
        "contains_secrets": True,
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }
    if metadata is not None:
        manifest["research"] = metadata
    if mutation:
        mutation(files)
    path = tmp_path / "package.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(PREFIX + name, data)
        archive.writestr(PREFIX + "PACKAGE-MANIFEST.json", json.dumps(manifest))
    return path


def test_verified_bytes_extract_and_private_configuration_is_removed(tmp_path):
    result = verify(bundle(tmp_path), extract=True)
    assert result["ok"] and result["integrity"] == "pass"
    assert result["extraction"] == "pass" and result["sensitive_cleanup_status"] == "clean"


@pytest.mark.parametrize(
    "mutation,error",
    [
        (lambda f: f.update({"source/app/main.py": b"altered"}), "manifest_file_digest_mismatch"),
        (lambda f: f.update({"extra.py": b"unlisted"}), "manifest_member_set_mismatch"),
        (lambda f: f.pop("source/app/main.py"), "manifest_member_set_mismatch"),
        (lambda f: f.update({"../escape.txt": b"outside"}), "invalid_archive_member_path"),
        (lambda f: f.update({"source/./alias.py": b"alias"}), "invalid_archive_member_path"),
    ],
)
def test_changed_member_or_manifest_never_extracts(tmp_path, mutation, error):
    result = verify(bundle(tmp_path, mutation=mutation), extract=True)
    assert not result["ok"] and result["integrity"] == "fail: " + error
    assert result["extraction"] == "skipped"


def test_bad_checksum_sidecar_fails_even_without_extraction(tmp_path):
    path = bundle(tmp_path)
    path.with_suffix(".zip.sha256").write_text("0" * 64, encoding="utf-8")
    result = verify(path, extract=False)
    assert not result["ok"] and result["sha256_sidecar"] == "fail"


def test_research_reader_is_checked_against_shipped_source(tmp_path):
    path = bundle(
        tmp_path, metadata={"home_path": "/research-page", "reader_version": "research-reading-v99"}
    )
    result = verify(path, extract=False)
    assert not result["ok"] and result["integrity"] == "fail: research_reader_version_mismatch"


def test_windows_case_alias_is_rejected_before_extraction(tmp_path):
    path = bundle(tmp_path)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr(PREFIX + "source/App/main.py", b"collision")
    assert verify(path, extract=True)["integrity"] == "fail: duplicate_archive_member"


def test_research_delivery_metadata_matches_current_pipeline():
    from app.services.research_workbench import ASSETS, TIMEFRAMES

    root = Path(__file__).resolve().parents[2]
    metadata = research_metadata(root)
    assert tuple(metadata["assets"]) == ASSETS and tuple(metadata["timeframes"]) == TIMEFRAMES
    assert metadata["home_path"] == "/research-page" and metadata["execution_authority"] == "none"
    assert metadata["reader_version"] == "research-reading-v28"
    assert metadata["whole_explanation_replay"] is True
    assert metadata["replay_contract"] == "research-reading-artifact-v1"


@pytest.mark.parametrize("missing", [None, "reading_v18.js", "primary_context.js", "model.js"])
def test_v18_package_requires_its_real_entry_and_entire_dependency_graph(tmp_path, missing):
    from app.services.research_reading_rules import current_rules

    path = bundle(tmp_path)
    with zipfile.ZipFile(path) as archive:
        files = {
            name.removeprefix(PREFIX): archive.read(name)
            for name in archive.namelist()
            if not name.endswith("PACKAGE-MANIFEST.json")
        }
    for name, source in current_rules().files.items():
        if name != missing:
            files["source/app/static/pages/research/" + name] = source.encode()
    files["source/app/static/pages/research.js"] = b"// app"
    files["source/app/static/research.css"] = b"/* css */"
    manifest = {
        "embeds_local_env": True,
        "contains_secrets": True,
        "research": {"home_path": "/research-page", "reader_version": "research-reading-v18"},
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(PREFIX + name, data)
        archive.writestr(PREFIX + "PACKAGE-MANIFEST.json", json.dumps(manifest))
    result = verify(path, extract=False)
    assert result["integrity"] == (
        "pass" if missing is None else "fail: research_resources_missing"
    )


def test_claimed_reading_replay_requires_the_whole_pipeline_in_package(tmp_path):
    path = bundle(
        tmp_path,
        metadata={
            "home_path": "/research-page",
            "reader_version": "research-reading-v2",
            "whole_explanation_replay": True,
        },
    )
    assert verify(path, extract=False)["integrity"] == "fail: research_resources_missing"


@pytest.mark.parametrize(
    "missing",
    [
        None,
        "static/pages/research/reading_v21.js",
        "static/pages/research/macro_release_context.js",
        "static/pages/research/macro_reads.js",
        "services/research_macro_capture.py",
        "services/research_macro_analysis.py",
        "services/research_macro_reading.py",
        "schemas/research_macro_reading.py",
        "static/pages/research/reading_v22.js",
        "static/pages/research/dynamic_horizons.js",
        "services/research_dynamic_horizons.py",
        "schemas/research_dynamic_horizons.py",
        "static/pages/research/reading_v23.js",
        "static/pages/research/divergence_context.js",
        "static/pages/research/divergence_reads.js",
        "static/pages/research/divergence_chart.js",
        "schemas/research_divergence.py",
        "schemas/research_divergence_reading.py",
        "services/research_divergence.py",
        "services/research_divergence_reader.py",
        "services/research_divergence_capture.py",
        "api/v1/endpoints/research_divergence.py",
        "static/pages/research/reading_v24.js",
        "static/pages/research/evolution_context.js",
        "static/pages/research/evolution_reads.js",
        "services/research_weekly_contacts.py",
        "services/research_divergence_changes.py",
        "services/research_divergence_evolution_capture.py",
        "services/research_reference_evolution.py",
        "schemas/research_reference_evolution.py",
        "api/v1/endpoints/research_divergence_evolution.py",
        "services/research_capture_pool.py",
        "static/pages/research/reading_v25.js",
        "static/pages/research/compression_reads.js",
        "static/pages/research/compression_actions.js",
        "static/pages/research/compression_presentation.js",
        "static/pages/research/capture_v3.js",
        "static/pages/research/compression_context.js",
        "services/research_compression_capture.py",
        "schemas/research_compression_reading.py",
        "repositories/research_compression_episodes.py",
        "api/v1/endpoints/research_compression_episodes.py",
    ],
)
def test_current_package_preserves_macro_and_dynamic_replay_dependencies(tmp_path, missing):
    from app.services.research_reading_rules import current_rules

    app = Path(__file__).parents[1] / "app"
    # Use real maintained bytes, no runtime files or private configuration.
    files = {
        "source/app/" + str(p.relative_to(app)).replace("\\", "/"): p.read_bytes()
        for p in app.rglob("*")
        if p.is_file() and p.suffix in {".py", ".js", ".css"}
    }
    # A current app advertises execution capabilities too. Include their real
    # checked migration resources/CLIs rather than constructing an invalid
    # hybrid package with new modules but no execution delivery metadata.
    root = Path(__file__).resolve().parents[2]
    for name in (
        "source/app/db/migrations/account_registration_guard_20261031_v1.json",
        "source/scripts/migrate_account_registration_guard.py",
        "source/app/db/migrations/execution_journal_20261024_v1.json",
        "source/scripts/migrate_execution_ledger.py",
        "source/app/db/migrations/execution_statements_20261025_v1.json",
        "source/scripts/migrate_execution_statements.py",
        "source/app/db/migrations/execution_cash_20261025_v1.json",
        "source/scripts/migrate_execution_cash.py",
        "source/app/db/migrations/execution_basis_20261025_v1.json",
        "source/scripts/migrate_execution_basis.py",
        "source/app/db/migrations/execution_report_inputs_20261026_v1.json",
        "source/scripts/migrate_execution_report_inputs.py",
        "source/app/db/migrations/execution_equity_reports_20261026_v1.json",
        "source/scripts/migrate_execution_equity_reports.py",
    ):
        files[name] = (root / name).read_bytes()
    path = bundle(tmp_path)
    with zipfile.ZipFile(path) as archive:
        files.update(
            {
                name.removeprefix(PREFIX): archive.read(name)
                for name in archive.namelist()
                if not name.endswith("PACKAGE-MANIFEST.json")
            }
        )
    if missing:
        files.pop("source/app/" + missing)
    manifest = {
        "embeds_local_env": True,
        "contains_secrets": True,
        "research": {
            "home_path": "/research-page",
            "reader_version": current_rules().reader_version,
            "whole_explanation_replay": True,
        },
        "execution": execution_metadata(root),
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(PREFIX + name, data)
        archive.writestr(PREFIX + "PACKAGE-MANIFEST.json", json.dumps(manifest))
    assert verify(path, extract=False)["integrity"] == (
        "pass" if missing is None else "fail: research_resources_missing"
    )


def test_cold_package_validation_cannot_use_host_paths_or_paid_sources(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_VERSION", "host-version")
    monkeypatch.setenv("PYTHONPATH", "host-source")
    monkeypatch.setenv("APP_RESOURCE_ROOT", "host-resource")
    monkeypatch.setenv("COINGLASS_API_KEY", "test-host-credential")
    env = package_environment(tmp_path / "source", tmp_path / "output", 8129)
    assert "APP_VERSION" not in env
    assert env["PYTHONPATH"] == "" and env["PYTHONHOME"] == ""
    assert env["APP_RESOURCE_ROOT"] == str(tmp_path / "source")
    assert env["COINGLASS_API_KEY"] == "" and env["RESEARCH_EXTERNAL_READS_ENABLED"] == "false"
    assert env["WORKER_PROFILE"] == "none" and env["LOCAL_BOOTSTRAP_WARMUP_ENABLED"] == "false"
    assert (
        str(tmp_path / "source/runtime/data/trading_system.db").replace("\\", "/")
        in env["DATABASE_URL"]
    )


def test_runtime_origins_reject_a_silently_borrowed_checkout(tmp_path):
    source = tmp_path / "source"
    origins = {
        name: str(source / "runtime_python/Lib/site-packages" / name / "__init__.py")
        for name in (
            "fastapi",
            "sqlalchemy",
            "uvicorn",
            "httpx",
            "pydantic",
            "Crypto.Hash.keccak",
            "Crypto.Hash._keccak",
        )
    }
    origins["app.main"] = str(source / "app/main.py")
    assert validate_origins(origins, source)["app.main"] == "app/main.py"
    origins["app.main"] = str(tmp_path / "developer-checkout/app/main.py")
    with pytest.raises(ValueError, match="portable_import_outside_bundle"):
        validate_origins(origins, source)
