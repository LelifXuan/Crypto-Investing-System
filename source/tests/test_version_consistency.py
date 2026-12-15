from __future__ import annotations

import re
from pathlib import Path

import pytest

from app import __version__  # noqa: I001

ROOT = Path(__file__).resolve().parents[1]


def test_app_version_is_3_1_0() -> None:
    """V3.1 uses the semantic package version 3.1.0."""
    assert __version__ == "3.1.0"


def test_pyproject_version_matches_app_version() -> None:
    """Packaging release authority (pyproject.toml) must equal app.__version__."""
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.MULTILINE)
    assert match is not None, "pyproject.toml missing [project] version"
    assert match.group(1) == __version__, (
        f"pyproject.toml version={match.group(1)!r} != app.__version__={__version__!r}"
    )


def test_current_release_labels_match_app_version() -> None:
    """Keep the active README, launcher, and sample environment in sync."""
    release_label = "V3.1"
    readme = (ROOT.parent / "README.md").read_text(encoding="utf-8")
    launcher = (ROOT.parent / "start.bat").read_text(encoding="utf-8")
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    from scripts.build_private_portable import START

    assert f"当前源码版本：**{release_label}**" in readme
    assert f"Crypto Research Terminal  {release_label}" in launcher
    assert f"PORTABLE PACKAGE {release_label}" in START
    builder = (ROOT / "scripts/build_private_portable.py").read_text(encoding="utf-8")
    assert f'"ui_release": "{release_label}"' in builder
    assert f'"delivery": "{release_label} /' in builder
    source_readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"Current product release: **{release_label}**" in source_readme
    for manual in (readme, source_readme):
        assert f"CIS-{release_label}-private.zip" in manual
        assert f"`{__version__}`" in manual
    changelog = (ROOT.parent / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## {release_label} — 2026-12-15" in changelog
    assert "## V3.0 — 2026-11-22" in changelog
    assert "## V2.6 — 2026-10-23" in changelog  # Preserve release history.
    assert f"APP_VERSION={__version__}" in env_example.splitlines()


def test_settings_app_version_defaults_to_app_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Runtime surface (Settings.app_version, no env override) must equal
    app.__version__. This is the strongest guard against drift.

    Note: ``_env_file=None`` is passed to skip the developer-local ``.env``
    so the test isolates the field default from any leaked environment
    override (``monkeypatch.delenv`` cannot un-set values that pydantic-
    settings reads directly from the dotenv file).
    """
    monkeypatch.delenv("APP_VERSION", raising=False)
    from app.core.config import Settings

    settings = Settings(_env_file=None)
    assert settings.app_version == __version__
