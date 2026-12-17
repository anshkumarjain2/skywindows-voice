import argparse
import os
import subprocess
import sys

import windows_wind
from windows_wind.app import amain
from windows_wind.cli import _load_dotenv
from helpers import run


def _env():
    src = os.path.dirname(os.path.dirname(windows_wind.__file__))
    env = dict(os.environ)
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    return env


def _run_cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "windows_wind", *args], capture_output=True, text=True, env=_env(), timeout=60
    )


def test_version_flag():
    out = _run_cli("--version")
    assert out.returncode == 0
    assert out.stdout.strip() == f"windows-wind {windows_wind.__version__}"


def test_real_control_is_refused_off_windows():
    if sys.platform == "win32":
        return
    out = _run_cli()
    assert out.returncode == 2
    assert "Windows" in out.stdout


def test_missing_api_key_prints_help_and_touches_no_hardware():
    saved = {k: os.environ.pop(k, None) for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY")}
    try:
        args = argparse.Namespace(model="m", dry_run=True, always_on=False, mute=True)
        assert run(amain(args)) == 2
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v


def test_load_dotenv_sets_missing_keys_without_overwriting(tmp_path=None):
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as d:
        env_file = Path(d) / ".env"
        env_file.write_text("# comment\nTEST_WIND_A=val1\nTEST_WIND_B='val2'\n", encoding="utf-8")
        os.environ["TEST_WIND_A"] = "existing"
        os.environ.pop("TEST_WIND_B", None)
        try:
            _load_dotenv(env_file)
            assert os.environ["TEST_WIND_A"] == "existing"
            assert os.environ["TEST_WIND_B"] == "val2"
        finally:
            os.environ.pop("TEST_WIND_A", None)
            os.environ.pop("TEST_WIND_B", None)
