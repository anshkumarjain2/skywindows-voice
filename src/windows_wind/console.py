"""Everything that prints to, or asks the user through, the terminal or Dynamic Island."""

from __future__ import annotations

import asyncio
import sys


def say(text: str) -> None:
    try:
        print(text, flush=True)
    except OSError:
        pass


async def ask_console(what: str) -> bool:
    """Ask on the console before something risky. No answer in 30 s means no."""
    if sys.stdin is None:
        return False
    print(f"\n  The assistant wants to: {what}\n  Allow? [y/N] ", end="", flush=True)
    try:
        answer = await asyncio.wait_for(asyncio.to_thread(sys.stdin.readline), 30)
    except asyncio.TimeoutError:
        print("(no answer: denied)")
        return False
    return answer.strip().lower() in {"y", "yes"}


def make_confirmer(island):
    """Return an async confirmer that uses the Dynamic Island buttons (and terminal if interactive)."""

    async def confirm(what: str) -> bool:
        has_tty = bool(sys.stdin and hasattr(sys.stdin, "isatty") and sys.stdin.isatty())
        island_task = asyncio.create_task(island.confirm(what, timeout=30.0))
        console_task: asyncio.Task[bool] | None = None
        try:
            if not has_tty:
                res = await island_task
                if res is None:
                    return await ask_console(what)
                say(f"  [island] {what}: {'allowed' if res else 'denied'}")
                return bool(res)

            console_task = asyncio.create_task(ask_console(what))
            done, pending = await asyncio.wait(
                {island_task, console_task}, return_when=asyncio.FIRST_COMPLETED
            )
            first = next(iter(done))
            result = first.result()
            if first is island_task and result is None:
                return await console_task
            for t in pending:
                t.cancel()
            if first is console_task and not island_task.done():
                await asyncio.gather(island_task, return_exceptions=True)
            elif first is island_task and result is not None:
                say(f"  [island] {what}: {'allowed' if result else 'denied'}")
            return bool(result)
        finally:
            if not island_task.done():
                island_task.cancel()
                try:
                    await island_task
                except BaseException:
                    pass
            if console_task is not None and not console_task.done():
                console_task.cancel()

    return confirm
