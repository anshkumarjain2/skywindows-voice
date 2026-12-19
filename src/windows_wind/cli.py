"""Command line entry point."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from . import __version__
from .app import amain
from .console import say
from .constants import DEFAULT_MODEL
from .winapi import enable_dpi_awareness


def _load_dotenv(path: Path = Path(".env")) -> None:
    """Populate unset environment variables from a local .env file without extra dependencies."""
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("\"'")
        if key and value:
            os.environ.setdefault(key, value)


def main() -> int:
    _load_dotenv()
    p = argparse.ArgumentParser(
        prog="windows-wind",
        description="Wind — hands-free voice + screen AI desktop agent for Windows (Gemini Live)",
    )
    p.add_argument("--version", action="version", version=f"windows-wind {__version__}")
    p.add_argument(
        "--model",
        default=os.environ.get("GEMINI_LIVE_MODEL", DEFAULT_MODEL),
        help=f"Live model name (default {DEFAULT_MODEL}; also GEMINI_LIVE_MODEL)",
    )
    p.add_argument("--dry-run", action="store_true", help="print actions, click nothing")
    p.add_argument("--always-on", action="store_true", help="hands-free voice (now the default)")
    p.add_argument("--push-to-talk", "--ptt", action="store_true", help="require holding F9 to talk")
    p.add_argument("--headphones", action="store_true", help="allow full-duplex mic while speaking")
    p.add_argument("--no-ui", action="store_true", help="disable the Dynamic Island floating HUD")
    p.add_argument(
        "--show-in-capture",
        action="store_true",
        help="allow the Dynamic Island HUD to appear in screen recordings (OBS, Loom, etc.)",
    )
    p.add_argument("--mute", action="store_true", help="do not play the model's voice (read the text instead)")
    args = p.parse_args()
    if sys.platform != "win32" and not args.dry_run:
        say("This version controls a Windows PC. Use --dry-run on other systems.")
        return 2
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    enable_dpi_awareness()
    try:
        return asyncio.run(amain(args))
    except KeyboardInterrupt:
        say("stopped")
        return 0
