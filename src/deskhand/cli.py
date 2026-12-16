"""Command line entry point."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from . import __version__
from .app import amain
from .console import say
from .constants import DEFAULT_MODEL
from .winapi import enable_dpi_awareness


def main() -> int:
    p = argparse.ArgumentParser(prog="deskhand", description="Voice + screen agent for Windows (Gemini Live)")
    p.add_argument("--version", action="version", version=f"deskhand {__version__}")
    p.add_argument("--model", default=os.environ.get("GEMINI_LIVE_MODEL", DEFAULT_MODEL),
                   help=f"Live model name (default {DEFAULT_MODEL}; also GEMINI_LIVE_MODEL)")
    p.add_argument("--dry-run", action="store_true", help="print actions, click nothing")
    p.add_argument("--always-on", action="store_true", help="stream the mic all the time instead of hold-F9")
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
