"""Transient Windows file sharing failures must not discard the old cache."""

import json
from pathlib import Path

import pytest

from app.services.btc_derivatives.sources.cache import LiveSourceCache


@pytest.mark.parametrize("recover", [True, False])
def test_replace_retries_windows_sharing_denial_and_preserves_old_on_failure(
    tmp_path, monkeypatch, recover
):
    cache = LiveSourceCache(tmp_path)
    cache.write_health([{"status": "old"}])
    original = Path.replace
    attempts, delays = [], []

    def replace(path, target):
        if path == cache.health_path.with_suffix(".json.tmp"):
            attempts.append(path)
            assert json.loads(cache.health_path.read_text())["providers"] == [{"status": "old"}]
            if not recover or len(attempts) < 3:
                error = PermissionError("transient file sharing denial")
                error.winerror = 5
                raise error
        return original(path, target)

    monkeypatch.setattr(Path, "replace", replace)
    monkeypatch.setattr("app.services.btc_derivatives.sources.cache.time.sleep", delays.append)
    if recover:
        cache.write_health([{"status": "new"}])
        assert cache.read_health() == [{"status": "new"}]
        assert len(attempts) == 3 and delays == [0.01, 0.025]
    else:
        with pytest.raises(PermissionError):
            cache.write_health([{"status": "new"}])
        assert cache.read_health() == [{"status": "old"}]
        assert len(attempts) == 5 and sum(delays) == pytest.approx(0.185)


def test_non_windows_permission_error_is_not_retried(tmp_path, monkeypatch):
    calls = []

    def replace(path, target):
        calls.append(path)
        raise PermissionError("persistent filesystem permission error")

    monkeypatch.setattr(Path, "replace", replace)
    with pytest.raises(PermissionError):
        LiveSourceCache(tmp_path).write_health([])
    assert len(calls) == 1
