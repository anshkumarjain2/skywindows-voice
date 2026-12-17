"""OS-level mouse/keyboard execution, normalized coordinate scaling, and safety gates."""

from __future__ import annotations

import asyncio
import sys
from typing import Awaitable, Callable

from config import (
    BLOCKED_APPS,
    BLOCKED_PATH_PATTERNS,
    CONFIRM_HOTKEYS,
    HOTKEY_ALIASES,
    RESERVED_HOTKEYS,
    Settings,
)
from overlay_hud import OverlayHUD

ConfirmFn = Callable[[str], Awaitable[bool]]

TOOL_DEFINITIONS: list[dict] = [
    {
        "name": "click_at",
        "description": (
            "Convert normalized coordinates (0-1000 grid over the active monitor) to native screen pixels, "
            "move the pointer smoothly, and click."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "integer", "description": "Normalized X coordinate (0-1000, left to right)"},
                "y": {"type": "integer", "description": "Normalized Y coordinate (0-1000, top to bottom)"},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "description": "Mouse button"},
                "clicks": {"type": "integer", "description": "Click count (1 for single, 2 for double-click)"},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "type_text",
        "description": "Type text into the currently focused field, optionally pressing Enter afterward.",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to type into the focused application"},
                "press_enter": {"type": "boolean", "description": "Whether to press Enter after typing"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "press_hotkey",
        "description": "Execute a keyboard shortcut such as ['ctrl', 'c'] or ['win', 'r'].",
        "parameters": {
            "type": "object",
            "properties": {
                "keys": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Ordered list of key names (1 to 4 keys)",
                },
            },
            "required": ["keys"],
        },
    },
    {
        "name": "scroll",
        "description": "Scroll vertically up or down at the current mouse cursor position.",
        "parameters": {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["up", "down"], "description": "Scroll direction"},
                "amount": {"type": "integer", "description": "Number of scroll wheel notches (1-30)"},
            },
            "required": ["direction", "amount"],
        },
    },
    {
        "name": "highlight_region",
        "description": (
            "Draw a temporary visual annotation box on the transparent overlay HUD before clicking so the "
            "user can see what UI element is targeted."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "integer", "description": "Top-left X (0-1000)"},
                "y": {"type": "integer", "description": "Top-left Y (0-1000)"},
                "width": {"type": "integer", "description": "Region width (0-1000)"},
                "height": {"type": "integer", "description": "Region height (0-1000)"},
                "label": {"type": "string", "description": "Short label describing the targeted element"},
            },
            "required": ["x", "y", "width", "height", "label"],
        },
    },
    {
        "name": "ask_confirmation",
        "description": (
            "Pause execution and ask the user verbally before destructive or sensitive actions such as "
            "sending emails, deleting files, or submitting payments."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action_summary": {"type": "string", "description": "Plain-English summary of the risky action"},
            },
            "required": ["action_summary"],
        },
    },
]

TOOL_NAMES = {t["name"] for t in TOOL_DEFINITIONS}


def gemini_tool_declarations() -> list[dict]:
    return [{"functionDeclarations": TOOL_DEFINITIONS}]


def openai_tool_declarations() -> list[dict]:
    return [
        {
            "type": "function",
            "name": t["name"],
            "description": t["description"],
            "parameters": t["parameters"],
        }
        for t in TOOL_DEFINITIONS
    ]


class OSController:
    """Executes validated OS-level actions with normalized coordinates and safety gates."""

    def __init__(
        self,
        settings: Settings,
        hud: OverlayHUD,
        confirm_fn: ConfirmFn | None = None,
        on_failsafe=None,
    ) -> None:
        self.settings = settings
        self.left, self.top, self.width, self.height = settings.screen_rect
        self.hud = hud
        self.confirm_fn = confirm_fn
        self.on_failsafe = on_failsafe
        self.pg = None
        self.gw = None
        if not settings.dry_run:
            import pyautogui
            import pygetwindow

            pyautogui.FAILSAFE = True
            pyautogui.PAUSE = 0.02
            self.pg = pyautogui
            self.gw = pygetwindow

    def norm_to_px(self, x: float, y: float) -> tuple[int, int]:
        nx = min(max(float(x), 0.0), 1000.0)
        ny = min(max(float(y), 0.0), 1000.0)
        px = self.left + round((nx / 1000.0) * (self.width - 1))
        py = self.top + round((ny / 1000.0) * (self.height - 1))
        return (px, py)

    def active_window_title(self) -> str:
        if self.gw is None:
            return ""
        try:
            win = self.gw.getActiveWindow()
            return str(win.title).strip() if win and win.title else ""
        except Exception:
            return ""

    def _is_blocked_text(self, text: str) -> str | None:
        lowered = text.strip().lower()
        for pat in BLOCKED_PATH_PATTERNS:
            if pat.search(text):
                return f"blocked restricted path pattern ({pat.pattern})"
        tokens = [tok.strip("\"'") for tok in lowered.replace("/", " ").split()]
        for app in BLOCKED_APPS:
            if app in tokens or lowered.startswith(f"{app} "):
                return f"blocked restricted application {app!r}"
        return None

    async def _require_confirmation(self, summary: str) -> bool:
        if self.confirm_fn is not None:
            return await self.confirm_fn(summary)
        print(f"\n[SAFETY GATE] Allow action: {summary}? [y/N] ", end="", flush=True)
        try:
            ans = await asyncio.wait_for(asyncio.to_thread(sys.stdin.readline), timeout=30.0)
        except asyncio.TimeoutError:
            print("(timed out: denied)")
            return False
        return ans.strip().lower() in {"y", "yes"}

    async def execute(self, name: str, args: dict) -> dict:
        if name not in TOOL_NAMES:
            return {"status": "error", "error": f"unknown tool {name!r}"}
        payload = args if isinstance(args, dict) else {}
        try:
            handler = getattr(self, f"_tool_{name}")
            return await handler(payload)
        except asyncio.CancelledError:
            self.hud.set_status("Action cancelled (barge-in)", color="#F59E0B", duration=1.5)
            raise
        except Exception as exc:
            if self.pg is not None and isinstance(exc, self.pg.FailSafeException):
                if self.on_failsafe:
                    self.on_failsafe()
                return {"status": "error", "error": "emergency pyautogui corner failsafe triggered"}
            return {"status": "error", "error": f"{type(exc).__name__}: {exc}"}

    async def _tool_click_at(self, args: dict) -> dict:
        px, py = self.norm_to_px(args["x"], args["y"])
        button = str(args.get("button", "left")).lower()
        if button not in {"left", "right", "middle"}:
            return {"status": "error", "error": "button must be left, right, or middle"}
        clicks = min(max(int(args.get("clicks", 1)), 1), 3)

        self.hud.highlight_region(
            max(0, int(args["x"]) - 18),
            max(0, int(args["y"]) - 18),
            36,
            36,
            f"click ({button})",
            duration=1.2,
            color="#38BDF8",
        )
        print(f"  [os] click_at {button} x{clicks} -> ({px}, {py})")
        if not self.settings.dry_run:
            await asyncio.to_thread(self.pg.moveTo, px, py, duration=0.12)
            await asyncio.to_thread(self.pg.click, px, py, clicks=clicks, interval=0.06, button=button)
        return {"status": "ok", "pixel": [px, py], "active_window": self.active_window_title()}

    async def _tool_type_text(self, args: dict) -> dict:
        text = str(args.get("text", ""))[:2000]
        press_enter = bool(args.get("press_enter", False))
        blocked = self._is_blocked_text(text)
        if blocked:
            return {"status": "blocked", "error": blocked}

        active = self.active_window_title()
        active_lower = active.lower()
        if any(shell in active_lower for shell in ("command prompt", "powershell", "windows terminal", "cmd.exe")):
            if not await self._require_confirmation(f"type into terminal ({active}): {text[:80]}"):
                return {"status": "denied", "error": "user declined terminal text injection"}

        print(f"  [os] type_text {text[:60]!r}{' + Enter' if press_enter else ''}")
        self.hud.set_status(f"Typing: {text[:32]}", color="#22D3EE", duration=1.5)
        if not self.settings.dry_run:
            await asyncio.to_thread(self._type_sync, text, press_enter)
        return {"status": "ok", "typed_length": len(text), "active_window": self.active_window_title()}

    def _type_sync(self, text: str, press_enter: bool) -> None:
        if text:
            if text.isascii():
                self.pg.write(text, interval=0.008)
            else:
                import tkinter

                root = tkinter.Tk()
                root.withdraw()
                try:
                    root.clipboard_clear()
                    root.clipboard_append(text)
                    root.update()
                    self.pg.hotkey("ctrl", "v")
                finally:
                    root.destroy()
        if press_enter:
            self.pg.press("enter")

    @staticmethod
    def normalize_keys(keys: list[str] | str) -> list[str]:
        if isinstance(keys, str):
            raw = [part for part in keys.replace("-", "+").split("+") if part.strip()]
        else:
            raw = [str(k) for k in keys]
        return [HOTKEY_ALIASES.get(k.strip().lower(), k.strip().lower()) for k in raw if k.strip()]

    async def _tool_press_hotkey(self, args: dict) -> dict:
        raw_keys = args.get("keys")
        if not isinstance(raw_keys, list) or not (1 <= len(raw_keys) <= 4):
            return {"status": "error", "error": "keys must be a list of 1 to 4 key strings"}
        keys = self.normalize_keys(raw_keys)
        if not keys:
            return {"status": "error", "error": "no valid keys provided"}
        if frozenset(keys) in RESERVED_HOTKEYS:
            return {"status": "blocked", "error": "hotkey is reserved for the user kill switch"}
        if self.pg is not None:
            unknown = [k for k in keys if k not in self.pg.KEYBOARD_KEYS]
            if unknown:
                return {"status": "error", "error": f"unknown key names: {', '.join(unknown)}"}

        combo = "+".join(keys)
        if frozenset(keys) in CONFIRM_HOTKEYS:
            if not await self._require_confirmation(f"press hotkey [{combo}]"):
                return {"status": "denied", "error": f"user declined hotkey {combo}"}

        print(f"  [os] press_hotkey [{combo}]")
        self.hud.set_status(f"Hotkey: {combo}", color="#A78BFA", duration=1.4)
        if not self.settings.dry_run:
            await asyncio.to_thread(self.pg.hotkey, *keys)
        return {"status": "ok", "keys": keys, "active_window": self.active_window_title()}

    async def _tool_scroll(self, args: dict) -> dict:
        direction = str(args.get("direction", "down")).lower()
        if direction not in {"up", "down"}:
            return {"status": "error", "error": "direction must be 'up' or 'down'"}
        amount = min(max(int(args.get("amount", 5)), 1), 30)
        print(f"  [os] scroll {direction} {amount}")
        self.hud.set_status(f"Scroll {direction} ({amount})", color="#22D3EE", duration=1.2)
        if not self.settings.dry_run:
            delta = amount * 120 * (1 if direction == "up" else -1)
            await asyncio.to_thread(self.pg.scroll, delta)
        return {"status": "ok", "direction": direction, "amount": amount}

    async def _tool_highlight_region(self, args: dict) -> dict:
        x = int(args["x"])
        y = int(args["y"])
        width = int(args["width"])
        height = int(args["height"])
        label = str(args.get("label", "Target"))
        print(f"  [hud] highlight_region ({x},{y} {width}x{height}) {label!r}")
        self.hud.highlight_region(x, y, width, height, label, duration=2.5, color="#22D3EE")
        return {"status": "ok", "highlighted": [x, y, width, height], "label": label}

    async def _tool_ask_confirmation(self, args: dict) -> dict:
        summary = str(args.get("action_summary", "")).strip()
        if not summary:
            return {"status": "error", "error": "action_summary is required"}
        print(f"  [safety] ask_confirmation: {summary}")
        self.hud.set_status(f"Confirm: {summary}", color="#F59E0B", duration=8.0)
        return {
            "status": "paused_for_verbal_confirmation",
            "action_summary": summary,
            "instruction": (
                f"Pause all actions, ask the user verbally: 'Should I {summary}?', "
                "and wait for their spoken yes before calling any tool."
            ),
        }
