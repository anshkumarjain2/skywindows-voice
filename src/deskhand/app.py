"""Wires everything together: keys, connection loop with reconnects, startup and cleanup."""

from __future__ import annotations

import asyncio
import os

from .audio import Mic, Speaker
from .console import ask_console, say
from .constants import VK_STOP, VK_TALK, WS_URL
from .hands import Hands
from .live import Rotate, Session, Shared
from .screen import Screen
from .winapi import key_down


async def poll_keys(shared: Shared, always_on: bool) -> None:
    """F9 held = talking. F12 = stop."""
    while not shared.stop.is_set():
        if key_down(VK_STOP):
            say("F12: stopping")
            shared.stop.set()
            return
        shared.talking = True if always_on else key_down(VK_TALK)
        await asyncio.sleep(0.02)


async def connect_loop(args, key: str, shared: Shared, screen, hands, speaker, mic_q) -> int:
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed

    failures = 0
    while not shared.stop.is_set():
        session = None
        try:
            async with connect(
                WS_URL, additional_headers={"x-goog-api-key": key}, max_size=None,
                ping_interval=20, open_timeout=20,
            ) as ws:
                session = Session(ws, shared, screen, hands, speaker, mic_q, args.model)
                runner = asyncio.create_task(session.run())
                stopper = asyncio.create_task(shared.stop.wait())
                done, pending = await asyncio.wait({runner, stopper}, return_when=asyncio.FIRST_COMPLETED)
                for t in pending:
                    t.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                if runner in done:
                    runner.result()
        except Rotate as exc:
            say(f"reconnecting ({exc})")
        except ConnectionClosed as exc:
            reason = getattr(getattr(exc, "rcvd", None), "reason", "") or exc
            say(f"connection closed: {reason}")
        except (OSError, asyncio.TimeoutError) as exc:
            say(f"could not connect: {exc}")
        if shared.stop.is_set():
            break
        failures = 0 if (session and session.ready.is_set()) else failures + 1
        if failures >= 3:
            say("giving up. Check your API key, the model name (--model) and your internet.")
            return 1
        await asyncio.sleep(min(2 ** failures, 10))
    return 0


async def amain(args) -> int:
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not key:
        say("No API key. Get one free at https://aistudio.google.com/apikey, then run:\n"
            '  PowerShell:  $env:GEMINI_API_KEY="your-key"\n  cmd:         set GEMINI_API_KEY=your-key')
        return 2
    loop = asyncio.get_running_loop()
    shared = Shared()
    screen = Screen()
    hands = Hands(screen.rect, args.dry_run, ask_console, on_failsafe=shared.stop.set)
    speaker = Speaker(enabled=not args.mute)
    mic = Mic()
    mic_q: asyncio.Queue = asyncio.Queue(maxsize=200)
    try:
        speaker.start()
        mic.start(loop, mic_q)
    except Exception as exc:
        say(f"Audio problem: {exc}\nCheck your microphone and speakers in Windows sound settings.")
        return 2
    say(f"model: {args.model}   screen: {screen.rect[2]}x{screen.rect[3]}   "
        f"{'DRY RUN (nothing will be clicked)' if args.dry_run else 'LIVE: it will use your mouse and keyboard'}")
    say("talking: " + ("always on" if args.always_on else "hold F9") + "   stop: F12")
    poller = asyncio.create_task(poll_keys(shared, args.always_on))
    try:
        return await connect_loop(args, key, shared, screen, hands, speaker, mic_q)
    finally:
        shared.stop.set()
        poller.cancel()
        mic.stop()
        speaker.stop()
