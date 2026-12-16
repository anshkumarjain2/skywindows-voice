"""The hands: runs the model's tool calls on the PC. Every argument is validated first."""

from __future__ import annotations

import asyncio
import os
import re
import sys
import time

from .console import say
from .safety import (
    APP_NAME_RE,
    BLOCKED_KEYS,
    DANGEROUS_COMBOS,
    HOTKEY_ALIASES,
    RISKY_APPS,
    URL_RE,
)
from .tools import TOOL_NAMES


OK = {"result": "ok"}


class Hands:
    """Runs the model's tool calls. Everything is checked before it touches the PC."""

    def __init__(self, rect, dry_run: bool, confirm, on_failsafe=None) -> None:
        self.left, self.top, self.width, self.height = rect
        self.dry_run = dry_run
        self.confirm = confirm
        self.on_failsafe = on_failsafe
        self.pg = None
        if not dry_run:
            import pyautogui

            pyautogui.FAILSAFE = True  # mouse into a screen corner aborts
            pyautogui.PAUSE = 0.05
            self.pg = pyautogui

    def cursor(self):
        if self.pg is None:
            return None
        p = self.pg.position()
        return (p.x, p.y)

    async def execute(self, name: str, args: dict) -> dict:
        if name not in TOOL_NAMES:
            return {"error": f"unknown tool {name!r}"}
        try:
            return await getattr(self, f"_do_{name}")(args if isinstance(args, dict) else {})
        except Exception as exc:
            if self.pg is not None and isinstance(exc, self.pg.FailSafeException):
                say("  mouse hit a screen corner: stopping")
                if self.on_failsafe:
                    self.on_failsafe()
                return {"error": "the user stopped you by moving the mouse to a corner"}
            return {"error": f"{type(exc).__name__}: {exc}"}

    def _px(self, args: dict) -> tuple[int, int]:
        x = min(max(float(args["x"]), 0.0), 1000.0)
        y = min(max(float(args["y"]), 0.0), 1000.0)
        return (
            self.left + round(x / 1000 * (self.width - 1)),
            self.top + round(y / 1000 * (self.height - 1)),
        )

    def _log(self, text: str) -> None:
        say(f"  {'[dry-run] ' if self.dry_run else ''}{text}")

    async def _do_click(self, a: dict) -> dict:
        px, py = self._px(a)
        button = str(a.get("button", "left")).lower()
        if button not in {"left", "right", "middle"}:
            return {"error": "button must be left, right or middle"}
        clicks = min(max(int(a.get("clicks", 1)), 1), 3)
        self._log(f"click {button} x{clicks} at ({px}, {py})")
        if not self.dry_run:
            await asyncio.to_thread(
                self.pg.click, px, py, clicks=clicks, interval=0.1, button=button, duration=0.1
            )
        return OK

    async def _do_type_text(self, a: dict) -> dict:
        text = str(a.get("text", ""))[:2000]
        enter = bool(a.get("press_enter", False))
        self._log(f"type {text[:60]!r}{' + Enter' if enter else ''}")
        if not self.dry_run:
            await asyncio.to_thread(self._type_sync, text, enter)
        return OK

    def _type_sync(self, text: str, enter: bool) -> None:
        if text and text.isascii():
            self.pg.write(text, interval=0.01)
        elif text:
            self._paste(text)  # non-ASCII: paste via the clipboard (replaces your clipboard)
        if enter:
            self.pg.press("enter")

    def _paste(self, text: str) -> None:
        import tkinter

        root = tkinter.Tk()
        root.withdraw()
        try:
            root.clipboard_clear()
            root.clipboard_append(text)
            root.update()
            self.pg.hotkey("ctrl", "v")
            time.sleep(0.2)
        finally:
            root.destroy()

    @staticmethod
    def parse_keys(spec: str) -> list[str]:
        keys = [HOTKEY_ALIASES.get(k, k) for k in re.split(r"\s*\+\s*", spec.strip().lower()) if k]
        return keys

    async def _do_hotkey(self, a: dict) -> dict:
        keys = self.parse_keys(str(a.get("keys", "")))
        if not keys or len(keys) > 4:
            return {"error": "give 1 to 4 keys joined with +"}
        if BLOCKED_KEYS & set(keys):
            return {"error": "that key is reserved for the user"}
        if self.pg is not None:
            bad = [k for k in keys if k not in self.pg.KEYBOARD_KEYS]
            if bad:
                return {"error": f"unknown key name(s): {', '.join(bad)}"}
        combo = "+".join(keys)
        if frozenset(keys) in DANGEROUS_COMBOS and not await self.confirm(f"press {combo}"):
            return {"error": "the user declined"}
        self._log(f"press {combo}")
        if not self.dry_run:
            await asyncio.to_thread(self.pg.hotkey, *keys)
        return OK

    async def _do_scroll(self, a: dict) -> dict:
        direction = str(a.get("direction", "down")).lower()
        if direction not in {"up", "down"}:
            return {"error": "direction must be up or down"}
        amount = min(max(int(a.get("amount", 5)), 1), 20)
        point = self._px(a) if "x" in a and "y" in a else None
        self._log(f"scroll {direction} {amount}" + (f" at {point}" if point else ""))
        if not self.dry_run:
            if point:
                await asyncio.to_thread(self.pg.moveTo, point[0], point[1], 0.1)
            # On Windows pyautogui sends this as a raw wheel delta: 120 = one notch.
            await asyncio.to_thread(self.pg.scroll, amount * 120 * (1 if direction == "up" else -1))
        return OK

    async def _do_open_app(self, a: dict) -> dict:
        name = str(a.get("name", "")).strip()
        is_url = bool(URL_RE.match(name))
        if not (is_url or APP_NAME_RE.match(name)):
            return {"error": "use a short app name like 'notepad', or a full http(s) URL"}
        key = name.lower().removesuffix(".exe")
        if not is_url and key in RISKY_APPS and not await self.confirm(f"open {name}"):
            return {"error": "the user declined"}
        self._log(f"open {name}")
        if not self.dry_run:
            if sys.platform != "win32":
                return {"error": "open_app only works on Windows"}
            await asyncio.to_thread(os.startfile, name)  # ShellExecute: no shell, no arguments
            await asyncio.sleep(1.0)
        return OK

    async def _do_wait(self, a: dict) -> dict:
        await asyncio.sleep(min(max(float(a.get("seconds", 1)), 0.0), 5.0))
        return OK
