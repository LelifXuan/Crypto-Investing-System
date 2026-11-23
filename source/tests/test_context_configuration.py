"""Launch directory cannot hide configured macro credentials."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("launch_subdir", ["", "elsewhere"])
def test_settings_load_application_env_independently_of_cwd(tmp_path, launch_subdir):
    application = tmp_path / "application"
    application.mkdir()
    (application / ".env").write_text(
        "FRED_API_KEY=configured-test-key\nCOINMARKETCAP_API_KEY=cmc-test-key\nTUSHARE_TOKEN=tushare-test-token\n",
        encoding="utf-8",
    )
    launch = tmp_path / launch_subdir
    launch.mkdir(exist_ok=True)
    script = """
from dataclasses import replace
from pathlib import Path
import app.core.paths as paths
paths.app_paths = replace(paths.app_paths, repo_root=Path(__import__('sys').argv[1]))
from app.services.macro.secret_loader import SecretLoader
assert SecretLoader().get('FRED_API_KEY') == 'configured-test-key'
assert SecretLoader().get('COINMARKETCAP_API_KEY') == 'cmc-test-key'
assert SecretLoader().get('TUSHARE_TOKEN') == 'tushare-test-token'
"""
    env = os.environ.copy()
    for key in ("FRED_API_KEY", "COINMARKETCAP_API_KEY", "TUSHARE_TOKEN"):
        env.pop(key, None)
    env["APP_RUNTIME_ROOT"] = str(tmp_path / "runtime")
    env["PYTHONPATH"] = str(Path(__file__).parents[1])
    subprocess.run(
        [sys.executable, "-c", script, str(application)], cwd=launch, env=env, check=True
    )
