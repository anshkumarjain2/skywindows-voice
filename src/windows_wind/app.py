"""Wires everything together: Dynamic Island HUD, modes/keys, reconnect loop, startup and cleanup."""

from __future__ import annotations

import asyncio
import os

from .audio import Mic, Speaker
from .console import make_confirmer, say
from .constants import VK_STOP, VK_TALK, WS_URL
from .hands import Hands
from .island import DynamicIsland, NoopIsland
from .live import Rotate, Session, Shared
from .screen import Screen
from .winapi import key_down, warm_app_index

MODE_ORDER = ("auto", "ptt", "paused")


async def poll_keys(shared: Shared, speaker: Speaker, island) -> None:
    """F9 taps toggle mute/listen in auto mode (or holds to talk in ptt mode). F12 stops."""
    prev_talk = False
    while not shared.stop.is_set():
        if key_down(VK_STOP):
            say("F12: stopping")
            shared.stop.set()
            return
        down = key_down(VK_TALK)
        if shared.mode == "ptt":
            shared.talking = down
        else:
            if down and not prev_talk:
                if getattr(speaker, "is_playing", False):
                    speaker.clear()
                    shared.mode = "auto"
                    shared.vad_gate = True
                    island.set_state("listening", "Interrupted — listening")
                elif shared.mode == "paused":
                    shared.mode = "auto"
                    shared.vad_gate = True
                    island.set_state("listening", "Hands-free listening")
                else:
                    shared.mode = "paused"
                    shared.vad_gate = False
                    island.set_state("paused", "Mic paused (tap F9 to resume)")
                island.set_mode(shared.mode)
            shared.talking = shared.mode == "auto"
        prev_talk = down
        await asyncio.sleep(0.025)


async def connect_loop(
    args, key: str, shared: Shared, screen, hands, speaker, mic_q, island, ready_hint: str
) -> int:
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed

    failures = 0
    while not shared.stop.is_set():
        session = None
        try:
            async with connect(
                WS_URL, additional_headers={"x-goog-api-key": key}, max_size=None,
                ping_interval=20, ping_timeout=25, open_timeout=15,
            ) as ws:
                session = Session(
                    ws, shared, screen, hands, speaker, mic_q, args.model,
                    island=island, ready_hint=ready_hint,
                )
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
            island.set_state("error", "Reconnecting…")
        except ConnectionClosed as exc:
            reason = getattr(getattr(exc, "rcvd", None), "reason", "") or exc
            msg_lower = str(reason).lower()
            if "already connected" in msg_lower:
                # Server hasn't released the previous dropped socket yet; drop the stale handle.
                shared.handle = None
                say("reconnecting (refreshing session)")
                island.set_state("ready")
            elif "inactivity" in msg_lower:
                say("reconnecting (idle refresh)")
                island.set_state("ready")
            else:
                say(f"connection closed: {reason}")
                island.set_state("error", "Reconnecting…")
        except (OSError, asyncio.TimeoutError) as exc:
            say(f"could not connect: {exc}")
            island.set_state("error", "Connection issue…")
        if shared.stop.is_set():
            break
        failures = 0 if (session and session.ready.is_set()) else failures + 1
        if failures >= 1 and shared.handle:
            shared.handle = None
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
    push_to_talk = bool(getattr(args, "push_to_talk", False)) and not bool(getattr(args, "always_on", False))
    full_duplex = bool(getattr(args, "headphones", False))
    no_ui = bool(getattr(args, "no_ui", False))

    shared = Shared(
        talking=not push_to_talk,
        mode="ptt" if push_to_talk else "auto",
        vad_gate=not push_to_talk,
        full_duplex=full_duplex,
    )
    warm_app_index()
    screen = Screen()
    speaker = Speaker(enabled=not args.mute)

    def toggle_mode() -> None:
        idx = MODE_ORDER.index(shared.mode) if shared.mode in MODE_ORDER else 0
        nxt = MODE_ORDER[(idx + 1) % len(MODE_ORDER)]
        shared.mode = nxt
        shared.talking = nxt == "auto"
        shared.vad_gate = nxt == "auto"
        island.set_mode(nxt)
        if nxt == "auto":
            island.set_state("listening", "Hands-free active")
        elif nxt == "ptt":
            island.set_state("paused", "Push-to-talk (hold F9)")
        else:
            island.set_state("paused", "Mic muted")

    def interrupt() -> None:
        if getattr(speaker, "is_playing", False):
            speaker.clear()
        shared.mode = "auto"
        shared.talking = True
        shared.vad_gate = True
        island.set_mode("auto")
        island.set_state("listening", "Listening…")

    def toggle_pause() -> None:
        if getattr(speaker, "is_playing", False):
            speaker.clear()
        if shared.mode == "paused":
            shared.mode = "auto"
            shared.talking = True
            shared.vad_gate = True
            island.set_mode("auto")
            island.set_state("ready", "Hands-free active")
        else:
            shared.mode = "paused"
            shared.talking = False
            shared.vad_gate = False
            island.set_mode("paused")
            island.set_state("paused", "Mic muted")

    def toggle_headphones() -> None:
        shared.full_duplex = not shared.full_duplex
        island.set_headphones(shared.full_duplex)
        island.set_state(
            "ready" if shared.mode != "paused" else "paused",
            "Headphones mode (full-duplex)" if shared.full_duplex else "Speaker echo-guard active",
        )

    def stop_all() -> None:
        if not shared.stop.is_set():
            say("island: stopping")
            loop.call_soon_threadsafe(shared.stop.set)

    island = NoopIsland() if no_ui else DynamicIsland(
        screen.rect,
        on_toggle_mode=toggle_mode,
        on_interrupt=interrupt,
        on_stop=stop_all,
        on_toggle_pause=toggle_pause,
        on_toggle_headphones=toggle_headphones,
        model_name=args.model,
    )
    island.set_mode(shared.mode)
    island.set_headphones(shared.full_duplex)
    island.start()

    hands = Hands(screen.rect, args.dry_run, make_confirmer(island), on_failsafe=shared.stop.set)
    mic = Mic()
    mic_q: asyncio.Queue = asyncio.Queue(maxsize=200)
    try:
        speaker.start()
        mic.start(loop, mic_q)
    except Exception as exc:
        island.stop()
        say(f"Audio problem: {exc}\nCheck your microphone and speakers in Windows sound settings.")
        return 2

    mode_desc = "hold F9 to talk" if push_to_talk else "hands-free (just speak; F9 toggles mute)"
    ready_hint = f"connected. {mode_desc}, F12 to stop."
    say(f"model: {args.model}   screen: {screen.rect[2]}x{screen.rect[3]}   "
        f"{'DRY RUN (nothing will be clicked)' if args.dry_run else 'LIVE: it will use your mouse and keyboard'}")
    say(f"talking: {mode_desc}   stop: F12")

    poller = asyncio.create_task(poll_keys(shared, speaker, island))
    try:
        return await connect_loop(args, key, shared, screen, hands, speaker, mic_q, island, ready_hint)
    finally:
        shared.stop.set()
        poller.cancel()
        mic.stop()
        speaker.stop()
        island.stop()
