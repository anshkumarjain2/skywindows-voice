"""Everything that prints to, or asks the user through, the terminal."""

from __future__ import annotations

import asyncio
import sys


def say(text: str) -> None:
    print(text, flush=True)


async def ask_console(what: str) -> bool:
    """Ask on the console before something risky. No answer in 30 s means no."""
    print(f"\n  The assistant wants to: {what}\n  Allow? [y/N] ", end="", flush=True)
    try:
        answer = await asyncio.wait_for(asyncio.to_thread(sys.stdin.readline), 30)
    except asyncio.TimeoutError:
        print("(no answer: denied)")
        return False
    return answer.strip().lower() in {"y", "yes"}
