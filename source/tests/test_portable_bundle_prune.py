"""Portable bundle rotation keeps only the newest CIS-*.zip sets.

Version authority stays with git tags; dist/ holds rebuildable artifacts,
so a successful private portable build prunes older family bundles and
their checksum siblings instead of letting versions accumulate by hand.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from scripts.build_private_portable import (
    PORTABLE_BUNDLE_GLOB,
    prune_old_portable_bundles,
)

BUILDER = Path(__file__).resolve().parents[1] / "scripts" / "build_private_portable.py"
README = Path(__file__).resolve().parents[2] / "README.md"


def _bundle(directory: Path, name: str, mtime: float) -> Path:
    path = directory / name
    path.write_bytes(b"stub bundle")
    path.with_suffix(".zip.sha256").write_text("stub checksum\n", encoding="utf-8")
    os.utime(path, (mtime, mtime))
    os.utime(path.with_suffix(".zip.sha256"), (mtime, mtime))
    return path


def test_prune_keeps_only_newest_pair(tmp_path):
    older = _bundle(tmp_path, "CIS-UI2-V2.3-PRIVATE-20260901.zip", 100.0)
    middle = _bundle(tmp_path, "CIS-UI2-V2.3.1-PRIVATE-20260915.zip", 200.0)
    fresh = _bundle(tmp_path, "CIS-UI2-V2.3.2-PRIVATE-20261009.zip", 300.0)

    removed = prune_old_portable_bundles(tmp_path, keep=1, newest=fresh)

    assert sorted(removed) == sorted([older.name, middle.name])
    assert fresh.is_file()
    assert fresh.with_suffix(".zip.sha256").is_file()
    for gone in (older, middle):
        assert not gone.exists()
        assert not gone.with_suffix(".zip.sha256").exists()


def test_fresh_build_survives_rotation_even_with_oldest_mtime(tmp_path):
    stale_fresh = _bundle(tmp_path, "CIS-UI2-V2.4-PRIVATE-20261009.zip", 50.0)
    newer_a = _bundle(tmp_path, "CIS-UI2-V2.3-PRIVATE-20260901.zip", 100.0)
    newer_b = _bundle(tmp_path, "CIS-UI2-V2.2-PRIVATE-20260801.zip", 200.0)

    removed = prune_old_portable_bundles(tmp_path, keep=1, newest=stale_fresh)

    assert removed == [newer_b.name, newer_a.name]
    assert stale_fresh.is_file()
    assert stale_fresh.with_suffix(".zip.sha256").is_file()


def test_keep_two_retains_one_older_bundle(tmp_path):
    older = _bundle(tmp_path, "CIS-UI2-V2.3-PRIVATE-20260901.zip", 100.0)
    middle = _bundle(tmp_path, "CIS-UI2-V2.3.1-PRIVATE-20260915.zip", 200.0)
    fresh = _bundle(tmp_path, "CIS-UI2-V2.3.2-PRIVATE-20261009.zip", 300.0)

    removed = prune_old_portable_bundles(tmp_path, keep=2, newest=fresh)

    assert removed == [older.name]
    assert middle.is_file()
    assert fresh.is_file()


def test_rotation_leaves_other_artifacts_untouched(tmp_path):
    foreign = tmp_path / "trading-system-fastapi-github.zip"
    foreign.write_bytes(b"foreign artifact")
    only = _bundle(tmp_path, "CIS-UI2-V2.3.1-PRIVATE-20260930.zip", 100.0)

    removed = prune_old_portable_bundles(tmp_path, keep=1, newest=only)

    assert removed == []
    assert foreign.is_file()
    assert only.is_file()


def test_prune_rejects_keep_below_one(tmp_path):
    with pytest.raises(ValueError, match="keep must be >= 1"):
        prune_old_portable_bundles(tmp_path, keep=0, newest=tmp_path / "missing.zip")


def test_builder_wires_family_rotation_and_readme_policy():
    source = BUILDER.read_text(encoding="utf-8")
    assert f'PORTABLE_BUNDLE_GLOB = "{PORTABLE_BUNDLE_GLOB}"' in source
    assert "pruned = prune_old_portable_bundles(" in source
    assert '"pruned": pruned,' in source
    readme = README.read_text(encoding="utf-8")
    assert "git tag" in readme
    assert "自动删" in readme
