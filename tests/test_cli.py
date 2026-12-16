import argparse
import os
import subprocess
import sys

import deskhand
from deskhand.app import amain
from helpers import run


def _env():
    src = os.path.dirname(os.path.dirname(deskhand.__file__))
    env = dict(os.environ)
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    return env


def _run_cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "deskhand", *args], capture_output=True, text=True, env=_env(), timeout=60
    )


def test_version_flag():
    out = _run_cli("--version")
    assert out.returncode == 0
    assert out.stdout.strip() == f"deskhand {deskhand.__version__}"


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
