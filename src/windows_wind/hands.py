"""The hands: runs the model's tool calls on the PC. Every argument is validated first."""

from __future__ import annotations

import asyncio
from difflib import SequenceMatcher
import os
import re
import sys
import time

from .console import say
from .memory import MemoryStore
from .safety import (
    APP_NAME_RE,
    BLOCKED_COMBOS,
    BLOCKED_KEYS,
    DANGEROUS_COMBOS,
    DESTRUCTIVE_ELEMENT_RE,
    DOWNLOAD_ELEMENT_RE,
    DOWNLOAD_URL_RE,
    HOTKEY_ALIASES,
    RISKY_APPS,
    URL_RE,
)
from .tools import TOOL_NAMES
from .winapi import (
    close_window,
    focus_window,
    get_cursor_pos,
    get_foreground_window_title,
    get_ui_elements,
    launch_app,
    list_open_windows,
    maximize_window,
    send_mouse_click,
    send_mouse_drag,
    send_mouse_move,
    send_unicode_text,
)

OK = {"result": "ok"}

_WINDOW_TITLE_ALIASES = {
    "winword": "word",
    "powerpnt": "powerpoint",
    "mspaint": "paint",
    "msedge": "edge",
    "soffice": "libreoffice",
}


class Hands:
    """Runs the model's tool calls. Everything is checked before it touches the PC."""

    def __init__(self, rect, dry_run: bool, confirm, on_failsafe=None, memory: MemoryStore | None = None) -> None:
        self.left, self.top, self.width, self.height = rect
        self.dry_run = dry_run
        self.confirm = confirm
        self.on_failsafe = on_failsafe
        self.memory = memory or MemoryStore()
        self.pg = None
        self._exec_lock = asyncio.Lock()
        self._last_opened: tuple[str, float] = ("", 0.0)
        self._select_all_at: float = 0.0
        self._expected_window: str = ""
        if not dry_run and sys.platform == "win32":
            self._ensure_pg()

    def _ensure_pg(self):
        if self.pg is None and not self.dry_run:
            import pyautogui

            pyautogui.FAILSAFE = True  # mouse into a screen corner aborts
            pyautogui.PAUSE = 0.01
            self.pg = pyautogui
        return self.pg

    def cursor(self):
        if sys.platform == "win32" and not self.dry_run:
            pos = get_cursor_pos()
            if pos is not None:
                return pos
        if self.pg is None:
            return None
        p = self.pg.position()
        return (p.x, p.y)

    def _norm_cursor(self) -> list[int] | None:
        pos = self.cursor()
        if pos is None:
            return None
        nx = round((pos[0] - self.left) / max(self.width - 1, 1) * 1000)
        ny = round((pos[1] - self.top) / max(self.height - 1, 1) * 1000)
        return [min(max(nx, 0), 1000), min(max(ny, 0), 1000)]

    async def execute(self, name: str, args: dict) -> dict:
        if name not in TOOL_NAMES:
            return {"error": f"unknown tool {name!r}"}
        fn = getattr(self, f"_do_{name}")
        clean_args = args if isinstance(args, dict) else {}
        try:
            if name == "stop_action":
                return await fn(clean_args)
            async with self._exec_lock:
                return await fn(clean_args)
        except Exception as exc:
            fs_exc = getattr(self.pg, "FailSafeException", None)
            if fs_exc is not None and isinstance(exc, fs_exc):
                say("  mouse hit a screen corner: stopping")
                if self.on_failsafe:
                    self.on_failsafe()
                return {"error": "the user stopped you by moving the mouse to a corner"}
            return {"error": f"{type(exc).__name__}: {exc}"}

    def _px(self, args: dict, x_key: str = "x", y_key: str = "y") -> tuple[int, int]:
        x = min(max(float(args[x_key]), 0.0), 1000.0)
        y = min(max(float(args[y_key]), 0.0), 1000.0)
        return (
            self.left + round(x / 1000 * (self.width - 1)),
            self.top + round(y / 1000 * (self.height - 1)),
        )

    def _log(self, text: str) -> None:
        say(f"  {'[dry-run] ' if self.dry_run else ''}{text}")

    def _click_sync(self, px: int, py: int, button: str, clicks: int) -> None:
        if sys.platform == "win32" and send_mouse_click(px, py, button, clicks):
            return
        self._ensure_pg().click(px, py, clicks=clicks, interval=0.03, button=button, duration=0.0)

    async def _do_click(self, a: dict) -> dict:
        px, py = self._px(a)
        raw_btn = a.get("button")
        button = str("left" if raw_btn is None else raw_btn).strip().lower() or "left"
        if button not in {"left", "right", "middle"}:
            return {"error": "button must be left, right or middle"}
        raw_clicks = a.get("clicks")
        clicks = min(max(int(1 if raw_clicks is None else raw_clicks), 1), 3)
        self._log(f"click {button} x{clicks} at ({px}, {py})")
        if not self.dry_run:
            await asyncio.to_thread(self._click_sync, px, py, button, clicks)
            return {"result": "ok", "cursor": self._norm_cursor()}
        return OK

    def _move_sync(self, px: int, py: int) -> None:
        if sys.platform == "win32" and send_mouse_move(px, py):
            return
        self._ensure_pg().moveTo(px, py, duration=0.0)

    async def _do_move_mouse(self, a: dict) -> dict:
        px, py = self._px(a)
        self._log(f"move mouse to ({px}, {py})")
        if not self.dry_run:
            await asyncio.to_thread(self._move_sync, px, py)
            return {"result": "ok", "cursor": self._norm_cursor()}
        return OK

    async def _do_get_ui_elements(self, a: dict) -> dict:
        query = str(a.get("query", "")).strip()
        self._log(f"read UI elements{f' ({query!r})' if query else ''}")
        if self.dry_run:
            return {"active_window": "", "elements": []}
        rect = (self.left, self.top, self.width, self.height)
        els = await asyncio.to_thread(get_ui_elements, rect, 60, 1500, query)
        return {"active_window": await asyncio.to_thread(get_foreground_window_title), "elements": els}

    @staticmethod
    def match_ui_element(elements: list[dict], query: str, index: int = 1, kind: str = "") -> dict | None:
        """Find matching UI element (1-based index in visual order) with optional role filtering."""
        def norm(s: str) -> str:
            return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()

        qn = norm(query)
        if not qn:
            return None

        role_map = {
            "input": {"Edit", "ComboBox"},
            "edit": {"Edit", "ComboBox"},
            "box": {"Edit", "ComboBox"},
            "button": {"Button", "SplitButton", "CheckBox", "RadioButton", "Hyperlink", "MenuItem", "TabItem", "ListItem"},
            "link": {"Hyperlink", "Button"},
            "tab": {"TabItem"},
        }
        wanted_roles = role_map.get(kind.strip().lower(), set())
        visible = [
            e for e in elements
            if int(e.get("w", 1)) > 0 and int(e.get("h", 1)) > 0
        ] or elements
        pool = [e for e in visible if not wanted_roles or e.get("type") in wanted_roles] or visible

        q_tokens = qn.split()
        exact: list[dict] = []
        starts: list[dict] = []
        contains: list[dict] = []
        fuzzy: list[tuple[float, dict]] = []
        for e in pool:
            en = norm(str(e.get("name", "")))
            if not en:
                continue
            if en == qn:
                exact.append(e)
            elif en.startswith(qn):
                starts.append(e)
            elif qn in en:
                contains.append(e)
            else:
                e_tokens = set(en.split())
                hits = sum(1 for tok in q_tokens if tok in e_tokens)
                ratio = hits / len(q_tokens)
                if hits > 0 and (ratio >= 0.7 or hits >= min(3, len(q_tokens))):
                    fuzzy.append((-ratio, e))
        # Preserve visual order within tiers so index=2 reliably picks the 2nd item on screen.
        candidates = exact or starts or contains or [e for _, e in sorted(fuzzy, key=lambda x: x[0])]
        if not candidates:
            seq_matches: list[tuple[float, dict]] = []
            for e in pool:
                en = norm(str(e.get("name", "")))
                if not en:
                    continue
                score = SequenceMatcher(None, qn, en).ratio()
                if score >= 0.65:
                    seq_matches.append((-score, e))
            candidates = [e for _, e in sorted(seq_matches, key=lambda x: x[0])]
        if not candidates:
            return None
        # When targeting an input-like label without explicit kind, prefer Edit/ComboBox over Buttons.
        if not wanted_roles and qn in {"search", "type a message", "message", "address", "url"}:
            inputs = [c for c in candidates if c.get("type") in {"Edit", "ComboBox"}]
            if inputs:
                candidates = inputs
        pos = min(max(index, 1), len(candidates)) - 1
        return candidates[pos]

    async def _do_click_element(self, a: dict) -> dict:
        name = str(a.get("name", "")).strip()
        if not name:
            return {"error": "element name is required"}
        raw_btn = a.get("button")
        button = str("left" if raw_btn is None else raw_btn).strip().lower() or "left"
        if button not in {"left", "right"}:
            return {"error": "button must be left or right"}
        raw_clicks = a.get("clicks")
        clicks = min(max(int(1 if raw_clicks is None else raw_clicks), 1), 2)
        raw_idx = a.get("index")
        index = min(max(int(1 if raw_idx is None else raw_idx), 1), 20)
        kind = str(a.get("kind") or "").strip()
        is_download_btn = bool(DOWNLOAD_ELEMENT_RE.search(name)) and "downloads" not in name.lower()
        if DESTRUCTIVE_ELEMENT_RE.search(name) or (
            is_download_btn and "ask before download" in self.memory.facts_prompt().lower()
        ):
            fg = "" if self.dry_run else await asyncio.to_thread(get_foreground_window_title)
            if DESTRUCTIVE_ELEMENT_RE.search(name) or "file explorer" not in fg.lower():
                if not await self.confirm(f"click {name}"):
                    return {"error": "the user declined"}
        self._log(f"click element {name!r}" + (f" ({kind})" if kind else "") + (f" #{index}" if index > 1 else ""))
        if self.dry_run:
            return OK
        rect = (self.left, self.top, self.width, self.height)
        els = await asyncio.to_thread(get_ui_elements, rect, 300, 1500, "")
        target = self.match_ui_element(els, name, index=index, kind=kind)
        if not target:
            await asyncio.sleep(0.12)
            els = await asyncio.to_thread(get_ui_elements, rect, 300, 1500, "")
            target = self.match_ui_element(els, name, index=index, kind=kind)
        if not target:
            return {"error": f"no UI element matching {name!r}", "available": els[:25]}
        click_target = dict(target)
        # Wide list/card rows often place the clickable title text toward the left rather than dead center.
        if target.get("type") in {"ListItem", "DataItem"} and int(target.get("w", 0)) > 350:
            click_target["x"] = max(0, int(target["x"]) - int(target["w"]) // 4)
        px, py = self._px(click_target)
        await asyncio.to_thread(self._click_sync, px, py, button, clicks)
        fg = await asyncio.to_thread(get_foreground_window_title)
        return {"result": "ok", "clicked": target, "active_window": fg}

    async def _do_drag(self, a: dict) -> dict:
        sx, sy = self._px(a, "from_x", "from_y")
        tx, ty = self._px(a, "to_x", "to_y")
        raw_btn = a.get("button")
        button = str("left" if raw_btn is None else raw_btn).strip().lower() or "left"
        if button not in {"left", "right"}:
            return {"error": "button must be left or right"}
        self._log(f"drag {button} ({sx}, {sy}) -> ({tx}, {ty})")
        if not self.dry_run:
            await asyncio.to_thread(self._drag_sync, sx, sy, tx, ty, button)
            return {"result": "ok", "cursor": self._norm_cursor()}
        return OK

    def _drag_sync(self, sx: int, sy: int, tx: int, ty: int, button: str) -> None:
        if sys.platform == "win32" and send_mouse_drag(sx, sy, tx, ty, button):
            return
        self.pg.moveTo(sx, sy, duration=0.0)
        self.pg.mouseDown(button=button)
        time.sleep(0.04)
        self.pg.moveTo(tx, ty, duration=0.18)
        time.sleep(0.03)
        self.pg.mouseUp(button=button)

    @staticmethod
    def unescape_text(text: str) -> str:
        """Convert double-escaped control sequences (\\\\t, \\\\n, \\\\r) to real control chars."""
        if ":\\" in text or text.startswith("\\\\"):
            return text
        return (
            text.replace("\\r\\n", "\n")
            .replace("\\n", "\n")
            .replace("\\r", "\n")
            .replace("\\t", "\t")
        )

    def _ensure_expected_window_sync(self) -> None:
        if sys.platform != "win32" or not self._expected_window:
            return
        fg = get_foreground_window_title()
        if self._expected_window.lower() not in fg.lower():
            focus_window(self._expected_window)

    async def _do_type_text(self, a: dict) -> dict:
        text = self.unescape_text(str(a.get("text", ""))[:2000])
        enter = bool(a.get("press_enter", False))
        self._log(f"type {text[:60]!r}{' + Enter' if enter else ''}")
        if not self.dry_run:
            await asyncio.to_thread(self._ensure_expected_window_sync)
            await asyncio.to_thread(self._type_sync, text, enter)
        return OK

    def _type_sync(self, text: str, enter: bool) -> None:
        if text:
            if sys.platform == "win32" and send_unicode_text(text):
                pass
            elif text.isascii():
                self.pg.write(text, interval=0.0)
            else:
                self._paste(text)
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
            time.sleep(0.1)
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
        if (BLOCKED_KEYS & set(keys)) or frozenset(keys) in BLOCKED_COMBOS:
            return {"error": "that key is reserved for the user"}
        if self.pg is not None:
            bad = [k for k in keys if k not in self.pg.KEYBOARD_KEYS]
            if bad:
                return {"error": f"unknown key name(s): {', '.join(bad)}"}
        raw_repeat = a.get("repeat", 1)
        repeat = min(max(int(1 if raw_repeat is None else raw_repeat), 1), 10)
        combo = "+".join(keys)
        if frozenset(keys) in DANGEROUS_COMBOS and not await self.confirm(f"press {combo}"):
            return {"error": "the user declined"}
        elif keys in (["backspace"], ["delete"]) and (time.monotonic() - self._select_all_at) < 5.0:
            if not await self.confirm(f"clear all selected content ({combo})"):
                return {"error": "the user declined"}
        self._log(f"press {combo}" + (f" x{repeat}" if repeat > 1 else ""))
        if keys == ["ctrl", "a"]:
            self._select_all_at = time.monotonic()
        if not self.dry_run:
            if keys == ["ctrl", "a"]:
                await asyncio.to_thread(self._ensure_expected_window_sync)
            # Yield asynchronously between repeats so cancellation aborts immediately.
            for i in range(repeat):
                await asyncio.to_thread(self.pg.hotkey, *keys)
                if i + 1 < repeat:
                    await asyncio.sleep(0.02)
            if keys == ["win"]:
                await asyncio.sleep(0.28)  # let Start Menu open before chained typing
        return OK

    async def _do_scroll(self, a: dict) -> dict:
        direction = str(a.get("direction", "down")).lower()
        if direction not in {"up", "down"}:
            return {"error": "direction must be up or down"}
        amount = min(max(int(a.get("amount", 5)), 1), 40)
        point = self._px(a) if "x" in a and "y" in a else None
        self._log(f"scroll {direction} {amount}" + (f" at {point}" if point else ""))
        if not self.dry_run:
            if point:
                await asyncio.to_thread(self._move_sync, point[0], point[1])
            # On Windows pyautogui sends this as a raw wheel delta: 120 = one notch.
            await asyncio.to_thread(self._ensure_pg().scroll, amount * 120 * (1 if direction == "up" else -1))
        return OK

    async def _do_open_app(self, a: dict) -> dict:
        name = str(a.get("name", "")).strip()
        is_url = bool(URL_RE.match(name))
        if not (is_url or APP_NAME_RE.match(name)):
            return {"error": "use a short app name like 'notepad', or a full http(s) URL"}
        key = name.lower().removesuffix(".exe")
        if not is_url and key in RISKY_APPS and not await self.confirm(f"open {name}"):
            return {"error": "the user declined"}
        if is_url and DOWNLOAD_URL_RE.search(name) and not await self.confirm(f"download {name}"):
            return {"error": "the user declined"}
        dedup_key = name.lower().rstrip("/") if is_url else key
        now = time.monotonic()
        if not self.dry_run and dedup_key == self._last_opened[0] and (now - self._last_opened[1]) < 3.0:
            self._log(f"skip duplicate open {name}")
            matched = "" if is_url else (await asyncio.to_thread(focus_window, key) or "")
            return {"result": "ok", "note": f"{name} was already launched moments ago", "focused": matched}
        self._log(f"open {name}")
        if not self.dry_run:
            if sys.platform != "win32":
                return {"error": "open_app only works on Windows"}
            before_fg = await asyncio.to_thread(get_foreground_window_title)
            before_hwnds = {w["hwnd"] for w in await asyncio.to_thread(list_open_windows, 30)}
            if is_url:
                await asyncio.to_thread(os.startfile, name)
                launched = name
            else:
                ok, launched = await asyncio.to_thread(launch_app, name)
                if not ok:
                    return {"error": launched}
            self._last_opened = (dedup_key, time.monotonic())
            # Wait just until foreground changes or a new window appears (up to 0.64s).
            for _ in range(8):
                await asyncio.sleep(0.08)
                cur_fg = await asyncio.to_thread(get_foreground_window_title)
                if cur_fg and cur_fg != before_fg:
                    break
                cur_hwnds = {w["hwnd"] for w in await asyncio.to_thread(list_open_windows, 30)}
                if cur_hwnds - before_hwnds:
                    break
            cur_fg = await asyncio.to_thread(get_foreground_window_title)
            expected = "" if is_url else _WINDOW_TITLE_ALIASES.get(key, key)
            self._expected_window = expected
            self.memory.set_active_app(cur_fg or expected or key)
            return {"result": "ok", "launched": launched, "active_window": cur_fg}
        return OK

    async def _do_focus_window(self, a: dict) -> dict:
        title = str(a.get("title", "")).strip()
        if not title:
            return {"error": "title is required"}
        self._log(f"focus window {title!r}")
        if self.dry_run:
            return OK
        matched = await asyncio.to_thread(focus_window, title)
        if not matched:
            open_titles = [w["title"] for w in await asyncio.to_thread(list_open_windows, 10)]
            return {"error": f"no open window matching {title!r}", "open_windows": open_titles}
        self._expected_window = title
        fg = await asyncio.to_thread(get_foreground_window_title)
        self.memory.set_active_app(fg or matched)
        return {"result": "ok", "focused": matched, "active_window": fg}

    async def _do_close_window(self, a: dict) -> dict:
        title = str(a.get("title", "")).strip()
        if not title:
            return {"error": "title is required"}
        self._log(f"close window {title!r}")
        if self.dry_run:
            return OK
        closed = await asyncio.to_thread(close_window, title)
        if not closed:
            open_titles = [w["title"] for w in await asyncio.to_thread(list_open_windows, 10)]
            return {"error": f"no open window matching {title!r}", "open_windows": open_titles}
        if self._expected_window and self._expected_window.lower() in closed.lower():
            self._expected_window = ""
        return {"result": "ok", "closed": closed}

    async def _do_maximize_window(self, a: dict) -> dict:
        title = str(a.get("title", "")).strip()
        self._log(f"maximize window{f' {title!r}' if title else ''}")
        if self.dry_run:
            return OK
        maximized = await asyncio.to_thread(maximize_window, title)
        if not maximized:
            open_titles = [w["title"] for w in await asyncio.to_thread(list_open_windows, 10)]
            return {"error": f"no open window matching {title!r}", "open_windows": open_titles}
        return {"result": "ok", "maximized": maximized}

    async def _do_list_windows(self, _a: dict) -> dict:
        self._log("list windows")
        if self.dry_run:
            return {"windows": [], "active": ""}
        wins = await asyncio.to_thread(list_open_windows, 20)
        return {
            "active": get_foreground_window_title(),
            "windows": [{"title": w["title"], "active": w["active"]} for w in wins],
        }

    async def _do_wait(self, a: dict) -> dict:
        await asyncio.sleep(min(max(float(a.get("seconds", 1)), 0.0), 5.0))
        return OK

    async def _do_stop_action(self, a: dict) -> dict:
        reason = str(a.get("reason") or "").strip()
        self._log(f"stop action{f' ({reason})' if reason else ''}")
        return {"result": "ok", "stopped": True}

    async def _do_plan_task(self, a: dict) -> dict:
        goal = str(a.get("goal", "")).strip()
        steps = a.get("steps") or []
        if not isinstance(steps, list):
            return {"error": "steps must be a list of strings"}
        res = self.memory.set_plan(goal, [str(s) for s in steps])
        if "error" not in res:
            self._log(f"plan: {goal} ({len(steps)} steps)")
        return res

    async def _do_step_done(self, a: dict) -> dict:
        try:
            idx = int(a.get("step_index", 0))
        except (TypeError, ValueError):
            return {"error": "step_index must be an integer"}
        note = str(a.get("note", "")).strip()
        res = self.memory.step_done(idx, note=note)
        if "error" not in res:
            self._log(f"step {idx} done" + (f": {note}" if note else ""))
        return res

    async def _do_remember(self, a: dict) -> dict:
        fact = str(a.get("fact", "")).strip()
        res = self.memory.remember(fact)
        if "error" not in res:
            self._log(f"remember: {fact}")
        return res
