"""The hands: runs the model's tool calls on the PC. Every argument is validated first."""

from __future__ import annotations

import asyncio
from datetime import datetime
from difflib import SequenceMatcher
import math
import os
from pathlib import Path
import re
import sys
import time

from .console import say
from .docs_tools import build_docx, build_pptx, download_url_to_file
from .memory import MemoryStore, WorkingMemory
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
    ISLAND_WINDOW_TITLE,
    close_window,
    focus_window,
    get_clipboard_info,
    get_cursor_pos,
    get_foreground_window_info,
    get_foreground_window_title,
    get_own_process_pids,
    get_system_power_status,
    get_ui_elements,
    launch_app,
    list_open_windows,
    maximize_window,
    send_mouse_click,
    send_mouse_drag,
    send_mouse_move,
    get_cursor_position,
    invoke_at,
    focused_non_text_control,
    text_control,
    focus_is_at,
    click_through_island,
    UIA_EDIT,
    send_unicode_text,
    set_clipboard_image_dib,
    set_clipboard_text,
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

    def __init__(
        self,
        rect,
        dry_run: bool,
        confirm,
        on_failsafe=None,
        memory: MemoryStore | None = None,
        screen=None,
        overlay=None,
    ) -> None:
        self.left, self.top, self.width, self.height = rect
        self.dry_run = dry_run
        self.confirm = confirm
        self.on_failsafe = on_failsafe
        self.memory = memory or MemoryStore()
        self.working_memory: WorkingMemory = self.memory.working_memory
        self.screen = screen
        self.overlay = overlay
        self.last_click: tuple[int, int] | None = None
        self.pressed_at: tuple[int, int] | None = None  # named control just pressed
        self.pressed_info: tuple[str, float] = ("", 0.0)
        self.clicked_when = 0.0
        self.pg = None
        self._own_pids: set[int] = get_own_process_pids()
        self._exec_lock = asyncio.Lock()
        self._last_opened: tuple[str, float] = ("", 0.0)
        self._select_all_at: float = 0.0
        self._expected_window: str = ""
        self._checked_pv_title: str = ""
        self._last_ui_elements: list[dict] = []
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
                res = await fn(clean_args)
            else:
                async with self._exec_lock:
                    res = await fn(clean_args)
            if isinstance(res, dict):
                outcome = str(res.get("error") or ("ok" if res.get("ok", True) else "failed"))
                self.working_memory.record_action(name, outcome)
            return res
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

    def _click_sync(self, px: int, py: int, button: str, clicks: int, name: str = "") -> str | None:
        self.last_click = (px, py)
        single = button == "left" and clicks == 1
        was, when = self.pressed_info
        if (single and self.pressed_at and math.dist(self.pressed_at, (px, py)) <= 8
                and (not name or name == was) and time.monotonic() - when < 10):
            self.pressed_at = None  # held back once; asking again goes through
            self._log("not pressed twice: that control was just pressed")
            return "held"
        self.clicked_when = time.monotonic()
        # text boxes may be clicked again freely
        keypad = name.isdigit() or name.lower() in {"zero", "one", "two", "three", "four", "five",
                                                    "six", "seven", "eight", "nine"}  # 99 is two presses
        once = single and bool(name) and not keypad and (text_control((px, py)) or (0,))[0] != UIA_EDIT
        if once:
            self.pressed_info = (name, time.monotonic())
        overlay = self.overlay
        if overlay is None or not overlay.ok:
            self._real_click(px, py, button, clicks)
            self.pressed_at = (px, py) if once else None
            return None
        time.sleep(overlay.glide(px, py, f"Wind: {name[:30]}" if name else "Wind"))
        if button == "left" and clicks == 1 and name and invoke_at(px, py, name):
            self.pressed_at = (px, py) if once else None
            self._log("pressed without moving your mouse")
            return None
        # Borrow the mouse, say so beside it, and put it back.
        before = get_cursor_position()
        overlay.borrowing(True)
        try:
            time.sleep(0.25)
            self._real_click(px, py, button, clicks)
            time.sleep(0.15)
            if before and get_cursor_position() == (px, py):  # you have not moved it since
                send_mouse_move(*before)
        finally:
            overlay.borrowing(False)
        self.pressed_at = (px, py) if once else None
        return None

    def _real_click(self, px: int, py: int, button: str, clicks: int) -> None:
        with click_through_island(px, py):  # never click Wind's own bar (it has a quit button)
            if sys.platform == "win32" and send_mouse_click(px, py, button, clicks):
                return
            self._ensure_pg().click(px, py, clicks=clicks, interval=0.03, button=button, duration=0.0)

    async def _mark(self, kind: str, points: list, label: str) -> dict:
        if self.dry_run:
            return OK
        if self.overlay is None or not self.overlay.annotate(kind, points, label[:80]):
            return {"ok": False, "error": "drawing on the screen is unavailable"}
        return {"ok": True, "result": "ok", "note": "Drawn for the user. It will not appear in your screenshots."}

    async def _do_point_at(self, a: dict) -> dict:
        self._log(f"point at {a.get('label', '')!r}")
        return await self._mark("point", [self._px(a)], str(a.get("label", "")))

    async def _do_draw_box(self, a: dict) -> dict:
        corners = [self._px(a, "x1", "y1"), self._px(a, "x2", "y2")]
        self._log(f"box {a.get('label', '')!r}")
        return await self._mark("box", corners, str(a.get("label", "")))

    async def _do_clear_marks(self, _a: dict) -> dict:
        if self.overlay is not None:
            self.overlay.clear()
        return OK

    def _check_click_target_sync(self) -> dict | None:
        """Reject raw clicks on Wind's own window or when foreground mismatches _expected_window."""
        if sys.platform != "win32":
            return None
        info = get_foreground_window_info()
        title = info.get("title", "")
        pid = int(info.get("pid", 0))
        cls_name = info.get("class_name", "")
        if pid in self._own_pids or title == ISLAND_WINDOW_TITLE:
            return {
                "ok": False,
                "error": "self_terminal_focused",
                "foreground_window": title or info.get("process_name", ""),
                "hint": "Focus the target application first with focus_window before clicking.",
            }
        if self._expected_window:
            if cls_name in {"Progman", "WorkerW", "Shell_TrayWnd"}:
                return None
            if self._expected_window.lower() not in title.lower():
                return {
                    "ok": False,
                    "error": "unexpected_foreground_window",
                    "expected_window": self._expected_window,
                    "foreground_window": title,
                    "hint": (
                        f"Foreground window {title!r} does not match expected "
                        f"{self._expected_window!r}. Call focus_window first."
                    ),
                }
        return None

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
            blocked = await asyncio.to_thread(self._check_click_target_sync)
            if blocked is not None:
                return blocked
            if await asyncio.to_thread(self._click_sync, px, py, button, clicks) == "held":
                return {"ok": True, "result": "already_pressed", "note": "Not clicked again: that control was already "
                    "pressed, and the screen may look unchanged. Only if the user asked for another press, "
                    "call the same click once more."}
            fg = await asyncio.to_thread(get_foreground_window_title)
            return {
                "ok": True,
                "result": "ok",
                "action": f"click_{button}",
                "cursor": self._norm_cursor(),
                "foreground_window": fg,
            }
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
            self._last_ui_elements = []
            return {"active_window": "", "elements": []}
        rect = (self.left, self.top, self.width, self.height)
        els = await asyncio.to_thread(get_ui_elements, rect, 60, 1500, query)
        self._last_ui_elements = list(els)
        return {"active_window": await asyncio.to_thread(get_foreground_window_title), "elements": els}

    async def _do_click_id(self, a: dict) -> dict:
        try:
            target_id = int(a.get("id", 0))
        except (TypeError, ValueError):
            return {"ok": False, "error": "unknown_element_id"}
        raw_btn = a.get("button")
        button = str("left" if raw_btn is None else raw_btn).strip().lower() or "left"
        if button not in {"left", "right"}:
            return {"ok": False, "error": "button must be left or right"}
        raw_clicks = a.get("clicks")
        clicks = min(max(int(1 if raw_clicks is None else raw_clicks), 1), 2)

        target = next((el for el in self._last_ui_elements if el.get("id") == target_id), None)
        if target is None and not any("id" in el for el in self._last_ui_elements):
            if 1 <= target_id <= len(self._last_ui_elements):
                target = self._last_ui_elements[target_id - 1]
        if target is None:
            return {"ok": False, "error": "unknown_element_id", "id": target_id}

        ename = str(target.get("name", "")).strip()
        if ename and DESTRUCTIVE_ELEMENT_RE.search(ename):
            if not await self.confirm(f"click {ename}"):
                return {"ok": False, "error": "the user declined"}

        if "x" in target and "y" in target:
            px, py = self._px(target)
        elif isinstance(target.get("center"), (list, tuple)) and len(target["center"]) >= 2:
            px, py = self._px({"x": target["center"][0], "y": target["center"][1]})
        else:
            return {"ok": False, "error": "unknown_element_id", "id": target_id}

        self._log(f"click id #{target_id}" + (f" ({ename!r})" if ename else ""))
        if self.dry_run:
            return {"ok": True, "result": "ok", "action": f"click_id:{target_id}", "clicked": target}
        if await asyncio.to_thread(self._click_sync, px, py, button, clicks, ename) == "held":
            return {"ok": True, "result": "already_pressed", "note": "Not clicked again: that control was already "
                    "pressed, and the screen may look unchanged. Only if the user asked for another press, "
                    "call the same click once more."}
        fg = await asyncio.to_thread(get_foreground_window_title)
        return {
            "ok": True,
            "result": "ok",
            "action": f"click_id:{target_id}",
            "clicked": target,
            "foreground_window": fg,
        }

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
            fg = await asyncio.to_thread(get_foreground_window_title)
            return {
                "ok": False,
                "found": False,
                "action": f"click_element:{name}",
                "foreground_window": fg,
                "error": f"no UI element matching {name!r}",
                "available": els[:25],
            }
        # Window Close Protection: block generic "Close" from hitting a top-level title-bar [X].
        low_name = name.strip().lower()
        if (
            low_name in {"close", "close window", "x"}
            and "tab" not in low_name
            and (
                target.get("type") == "TitleBar"
                or (int(target.get("y", 500)) <= 65 and int(target.get("x", 0)) >= 900)
            )
        ):
            fg = await asyncio.to_thread(get_foreground_window_title)
            return {
                "ok": False,
                "found": True,
                "error": "window_close_blocked",
                "foreground_window": fg,
                "hint": "Use close_window(title) to close a window, or hotkey('ctrl+w') / TabItem close to close a tab.",
            }
        click_target = dict(target)
        # Wide list/card rows often place the clickable title text toward the left rather than dead center.
        if target.get("type") in {"ListItem", "DataItem"} and int(target.get("w", 0)) > 350:
            click_target["x"] = max(0, int(target["x"]) - int(target["w"]) // 4)
        px, py = self._px(click_target)
        label = str(target.get("name", ""))
        if await asyncio.to_thread(self._click_sync, px, py, button, clicks, label) == "held":
            return {"ok": True, "result": "already_pressed", "note": "Not clicked again: that control was already "
                    "pressed, and the screen may look unchanged. Only if the user asked for another press, "
                    "call the same click once more."}
        if self.pressed_info[0] == label and self.pressed_at == (px, py):
            fg = await asyncio.to_thread(get_foreground_window_title)
            return {"ok": True, "found": True, "result": "pressed", "action": f"click_element:{name}",
                    "foreground_window": fg, "note": "The press was delivered. It is done even if the "
                    "screen looks unchanged. Do not click it again."}
        fg = await asyncio.to_thread(get_foreground_window_title)
        return {
            "ok": True,
            "found": True,
            "result": "ok",
            "action": f"click_element:{name}",
            "clicked": target,
            "foreground_window": fg,
            "active_window": fg,
        }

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
        pg = self._ensure_pg()
        pg.moveTo(sx, sy, duration=0.0)
        pg.mouseDown(button=button)
        time.sleep(0.04)
        pg.moveTo(tx, ty, duration=0.18)
        time.sleep(0.03)
        pg.mouseUp(button=button)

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

    def _check_keystroke_target_sync(self, is_f2: bool = False) -> dict | None:
        """Block keystroke injection into Wind's own terminal/overlay or uneditable Desktop."""
        if sys.platform != "win32":
            return None
        info = get_foreground_window_info()
        title = info.get("title", "")
        pid = int(info.get("pid", 0))
        cls_name = info.get("class_name", "")
        focus_cls = info.get("focus_class", "")
        if pid in self._own_pids or title == ISLAND_WINDOW_TITLE:
            return {
                "ok": False,
                "error": "self_terminal_focused",
                "foreground_window": title or info.get("process_name", ""),
                "hint": "Focus the target application first with focus_window before typing or pressing keys.",
            }
        if (cls_name in {"Progman", "WorkerW"} or focus_cls == "SysListView32") and focus_cls != "Edit":
            return {
                "ok": False,
                "error": "desktop_focused_use_rename_path",
                "foreground_window": title or "Desktop",
                "hint": "Use rename_path(src, dst) or create_folder(path) instead of F2/typing on the Desktop.",
            }
        return None

    def _check_protected_view_sync(self) -> dict | None:
        if sys.platform != "win32":
            return None
        fg = get_foreground_window_title()
        low_fg = fg.lower()
        if not any(app in low_fg for app in ("word", "excel", "powerpoint")):
            return None
        if fg == self._checked_pv_title and "protected view" not in low_fg and "read-only" not in low_fg:
            return None
        self._checked_pv_title = fg
        rect = (self.left, self.top, self.width, self.height)
        els = get_ui_elements(rect, 30, 200, "Edit")
        for el in els:
            ename = str(el.get("name", "")).strip().lower()
            if ename in {"enable editing", "edit anyway"}:
                px, py = self._px(el)
                self._click_sync(px, py, "left", 1)
                return {
                    "ok": False,
                    "error": "protected_view_active",
                    "foreground_window": fg,
                    "hint": f"Clicked {el.get('name')!r} banner; verify editing is enabled and retry typing.",
                }
        return None

    async def _do_type_text(self, a: dict) -> dict:
        text = self.unescape_text(str(a.get("text", ""))[:8000])
        enter = bool(a.get("press_enter", False))
        preview = f"{text[:60]!r}..." if len(text) > 60 else repr(text)
        self._log(f"type {preview}{' + Enter' if enter else ''}")
        if not self.dry_run:
            await asyncio.to_thread(self._ensure_expected_window_sync)
            blocked = await asyncio.to_thread(self._check_keystroke_target_sync, False)
            if blocked is not None:
                return blocked
            pv = await asyncio.to_thread(self._check_protected_view_sync)
            if pv is not None:
                return pv
            if not await asyncio.to_thread(self._focus_clicked_field):
                self._log("not typed: the text box would not take the keyboard")
                return {"ok": False, "error": "text_box_not_focused",
                        "hint": "Nothing was typed. Click inside the text box, then type again."}
            # digits and operators are fine on a focused button (Calculator takes them as keys)
            keys_only = bool(re.fullmatch(r"[\d\s+\-*/=.,()%]+", text))
            focus = None if keys_only else await asyncio.to_thread(focused_non_text_control)
            if focus:
                self._log(f"not typed: the keyboard is on {focus}")
                return {"ok": False, "error": "focus_is_not_a_text_field", "focused": focus,
                        "hint": "Nothing was typed. Click the text field first, then type again."}
            checkable = self.last_click and text and not enter and "\t" not in text and "\n" not in text
            before = await asyncio.to_thread(text_control) if checkable else None
            await asyncio.to_thread(self._type_sync, text, enter)
            if before and before[0] == UIA_EDIT and before[1] is not None:
                for _ in range(6):  # masks and slow apps may change the text, so only "nothing changed" fails
                    await asyncio.sleep(0.1)
                    after = await asyncio.to_thread(text_control)
                    if not after or after[1] != before[1] or text.casefold() in before[1].casefold():
                        break
                else:
                    self._log("the text did not show up in the box")
                    return {"ok": False, "error": "text_did_not_appear",
                            "hint": "Click inside the text box, then type again. Do not say it was typed."}
            fg = await asyncio.to_thread(get_foreground_window_title)
            return {"ok": True, "result": "ok", "action": "type_text", "length": len(text), "foreground_window": fg}
        return OK

    def _moved_on(self) -> None:
        self.pressed_at = self.last_click = None

    def _focus_clicked_field(self) -> bool:
        """If the last click was on a text box, make sure the keyboard is really in it."""
        at = self.last_click
        if not at or time.monotonic() - self.clicked_when > 15:
            return True
        target = text_control(at)
        if not target or target[0] != UIA_EDIT:
            return True
        for _ in range(2):
            if focus_is_at(at):
                return True
            self._log("the text box does not have the keyboard, clicking it again")
            self._real_click(at[0], at[1], "left", 1)
            time.sleep(0.2)
        focused = text_control()  # combo boxes hand focus to an inner box
        return bool(focused and focused[0] == UIA_EDIT)

    def _type_sync(self, text: str, enter: bool) -> None:
        if text:
            if sys.platform == "win32" and len(text) > 25 and "\t" not in text:
                prev = get_clipboard_info()
                prev_text = prev.get("preview") if prev.get("format") == "text" and int(prev.get("length", 0)) <= 120 else None
                if set_clipboard_text(text):
                    self._ensure_pg().hotkey("ctrl", "v")
                    time.sleep(0.15)
                    if prev_text is not None:
                        set_clipboard_text(prev_text)
                elif send_unicode_text(text):
                    pass
                else:
                    self._paste(text)
            elif sys.platform == "win32" and send_unicode_text(text):
                pass
            elif text.isascii():
                self._ensure_pg().write(text, interval=0.0)
            else:
                self._paste(text)
        if enter:
            self._ensure_pg().press("enter")

    def _paste(self, text: str) -> None:
        import tkinter

        root = tkinter.Tk()
        root.withdraw()
        try:
            root.clipboard_clear()
            root.clipboard_append(text)
            root.update()
            self._ensure_pg().hotkey("ctrl", "v")
            time.sleep(0.15)
        finally:
            root.destroy()

    @staticmethod
    def parse_keys(spec: str) -> list[str]:
        keys = [HOTKEY_ALIASES.get(k, k) for k in re.split(r"\s*\+\s*", spec.strip().lower()) if k]
        return keys

    async def _do_hotkey(self, a: dict) -> dict:
        self._moved_on()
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
            blocked = await asyncio.to_thread(self._check_keystroke_target_sync, keys == ["f2"])
            if blocked is not None:
                return blocked
            # Yield asynchronously between repeats so cancellation aborts immediately.
            pg = self._ensure_pg()
            for i in range(repeat):
                await asyncio.to_thread(pg.hotkey, *keys)
                if i + 1 < repeat:
                    await asyncio.sleep(0.02)
            if keys == ["win"]:
                await asyncio.sleep(0.28)  # let Start Menu open before chained typing
            fg = await asyncio.to_thread(get_foreground_window_title)
            return {"ok": True, "result": "ok", "action": f"hotkey:{combo}", "foreground_window": fg}
        return OK

    async def _do_scroll(self, a: dict) -> dict:
        self._moved_on()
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
        self._moved_on()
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
        self._moved_on()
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

    async def _do_memory_update(self, a: dict) -> dict:
        key = str(a.get("key", "")).strip()
        value = str(a.get("value", "")).strip()
        res = self.working_memory.set_fact(key, value)
        if res.get("ok"):
            self._log(f"working memory: {key}={value}")
        return res

    async def _do_memory_get(self, _a: dict) -> dict:
        self._log("get working memory")
        data = self.working_memory.to_dict()
        data["ok"] = True
        data["snapshot_prompt"] = self.working_memory.snapshot_prompt()
        return data

    async def _do_remember_preference(self, a: dict) -> dict:
        key = str(a.get("key", "")).strip()
        value = str(a.get("value", "")).strip()
        res = self.memory.remember_preference(key, value)
        if res.get("ok"):
            self._log(f"preference: {key}={value}")
        return res

    async def _do_recall_memory(self, a: dict) -> dict:
        query = str(a.get("query", "")).strip()
        self._log(f"recall memory{f' ({query!r})' if query else ''}")
        return self.memory.recall_memory(query)

    @staticmethod
    def _resolve_path(raw: str) -> Path:
        """Resolve Desktop/Documents/Downloads/~ aliases safely."""
        clean = str(raw or "").strip().strip('"').strip("'")
        home = Path.home()
        if not clean:
            return home / "Desktop"
        norm = clean.replace("\\", "/")
        lower = norm.lower()
        for alias in ("desktop", "documents", "downloads"):
            if lower == alias:
                return home / alias.capitalize()
            if lower.startswith(f"{alias}/"):
                return home / alias.capitalize() / norm[len(alias) + 1:]
        return Path(clean).expanduser()

    async def _do_create_folder(self, a: dict) -> dict:
        raw = str(a.get("path", "")).strip()
        if not raw:
            return {"ok": False, "error": "path is required"}
        target = self._resolve_path(raw)
        self._log(f"create folder {target}")
        if self.dry_run:
            return {"ok": True, "result": "ok", "path": str(target)}
        try:
            await asyncio.to_thread(target.mkdir, parents=True, exist_ok=True)
            return {"ok": True, "result": "ok", "action": "create_folder", "path": str(target)}
        except OSError as exc:
            return {"ok": False, "error": str(exc), "path": str(target)}

    async def _do_rename_path(self, a: dict) -> dict:
        raw_src = str(a.get("src", "")).strip()
        raw_dst = str(a.get("dst", "")).strip()
        if not raw_src or not raw_dst:
            return {"ok": False, "error": "src and dst are required"}
        src = self._resolve_path(raw_src)
        if "/" in raw_dst or "\\" in raw_dst or raw_dst.startswith("~") or (":" in raw_dst):
            dst = self._resolve_path(raw_dst)
        else:
            dst = src.parent / raw_dst
        self._log(f"rename {src} -> {dst}")
        if self.dry_run:
            return {"ok": True, "result": "ok", "src": str(src), "dst": str(dst)}
        if not src.exists():
            return {"ok": False, "error": f"source path does not exist: {src}"}
        try:
            await asyncio.to_thread(src.rename, dst)
            return {"ok": True, "result": "ok", "action": "rename_path", "src": str(src), "dst": str(dst)}
        except OSError as exc:
            return {"ok": False, "error": str(exc), "src": str(src), "dst": str(dst)}

    async def _do_list_directory(self, a: dict) -> dict:
        raw = str(a.get("path", "Desktop")).strip() or "Desktop"
        target = self._resolve_path(raw)
        self._log(f"list directory {target}")
        if self.dry_run:
            return {"ok": True, "path": str(target), "entries": []}
        if not target.is_dir():
            return {"ok": False, "error": f"not a directory: {target}"}

        def _scan() -> list[dict]:
            items: list[dict] = []
            for p in sorted(target.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:100]:
                try:
                    size = 0 if p.is_dir() else p.stat().st_size
                except OSError:
                    size = 0
                items.append({"name": p.name, "is_dir": p.is_dir(), "size": size})
            return items

        entries = await asyncio.to_thread(_scan)
        return {"ok": True, "action": "list_directory", "path": str(target), "entries": entries}

    async def _do_read_text_file(self, a: dict) -> dict:
        raw = str(a.get("path", "")).strip()
        if not raw:
            return {"ok": False, "error": "path is required"}
        try:
            max_chars = min(max(int(a.get("max_chars", 12000)), 100), 50000)
        except (TypeError, ValueError):
            max_chars = 12000
        target = self._resolve_path(raw)
        self._log(f"read text file {target}")
        if self.dry_run:
            return {"ok": True, "path": str(target), "content": "", "truncated": False, "length": 0}
        if not target.is_file():
            return {"ok": False, "error": f"file not found: {target}"}
        try:
            ext = target.suffix.lower()
            if ext in {".docx", ".pptx"}:
                import xml.etree.ElementTree as ET
                import zipfile

                def _read_office() -> str:
                    parts: list[str] = []
                    with zipfile.ZipFile(target) as zf:
                        if ext == ".docx":
                            names = ["word/document.xml"]
                        else:
                            names = sorted(
                                n for n in zf.namelist()
                                if n.startswith("ppt/slides/slide") and n.endswith(".xml")
                            )
                        for xml_name in names:
                            if xml_name not in zf.namelist():
                                continue
                            root = ET.fromstring(zf.read(xml_name))
                            texts = [t.text for t in root.iter() if t.tag.endswith("}t") and t.text]
                            if texts:
                                parts.append(" ".join(texts) if ext == ".pptx" else "\n".join(texts))
                    return "\n".join(parts)

                text = await asyncio.to_thread(_read_office)
            else:
                text = await asyncio.to_thread(target.read_text, "utf-8", "replace")
            full_len = len(text)
            truncated = full_len > max_chars
            return {
                "ok": True,
                "action": "read_text_file",
                "path": str(target),
                "content": text[:max_chars],
                "truncated": truncated,
                "length": full_len,
            }
        except OSError as exc:
            return {"ok": False, "error": str(exc), "path": str(target)}

    async def _do_write_text_file(self, a: dict) -> dict:
        raw = str(a.get("path", "")).strip()
        if not raw:
            return {"ok": False, "error": "path is required"}
        content = str(a.get("content", ""))
        dest = self._resolve_path(raw)
        self._log(f"write text file {dest} ({len(content)} chars)")
        if self.dry_run:
            return {"ok": True, "path": str(dest), "length": len(content)}
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(dest.write_text, content, "utf-8")
            return {"ok": True, "action": "write_text_file", "path": str(dest), "length": len(content)}
        except OSError as exc:
            return {"ok": False, "error": str(exc), "path": str(dest)}

    async def _do_get_system_status(self, _a: dict) -> dict:
        self._log("get system status")
        local_dt = datetime.now().astimezone().strftime("%A, %B %d, %Y %I:%M %p (%Z)")
        if self.dry_run:
            return {
                "ok": True,
                "battery_percent": None,
                "plugged_in": None,
                "local_datetime": local_dt,
                "foreground_window": "",
                "windows": [],
            }

        def _collect() -> dict:
            power = get_system_power_status()
            try:
                import psutil  # type: ignore[import-not-found]

                bat = psutil.sensors_battery()
                if bat is not None:
                    power = {
                        "battery_percent": round(bat.percent),
                        "plugged_in": bool(bat.power_plugged),
                        "charging": bool(bat.power_plugged and bat.percent < 100),
                    }
            except Exception:
                pass
            fg = get_foreground_window_info()
            wins = [w["title"] for w in list_open_windows(20)]
            return {
                "ok": True,
                "action": "get_system_status",
                "battery_percent": power["battery_percent"],
                "plugged_in": power["plugged_in"],
                "charging": power["charging"],
                "local_datetime": datetime.now().astimezone().strftime("%A, %B %d, %Y %I:%M %p (%Z)"),
                "foreground_window": fg["title"],
                "foreground_process": fg["process_name"],
                "open_windows": wins,
            }

        return await asyncio.to_thread(_collect)

    async def _do_zoom_region(self, a: dict) -> dict:
        x = float(a.get("x", 0))
        y = float(a.get("y", 0))
        w = float(a.get("width", 250))
        h = float(a.get("height", 250))
        self._log(f"zoom region ({x:.0f}, {y:.0f}, {w:.0f}x{h:.0f})")
        if self.dry_run or self.screen is None or not hasattr(self.screen, "crop_region"):
            return {"ok": True, "region": [x, y, w, h]}
        jpeg = await asyncio.to_thread(self.screen.crop_region, x, y, w, h)
        if not jpeg:
            return {"ok": False, "error": "failed to capture zoomed region"}
        return {"ok": True, "action": "zoom_region", "region": [x, y, w, h], "_zoom_jpeg": jpeg}

    async def _do_download_image(self, a: dict) -> dict:
        q = str(a.get("query_or_url", "")).strip()
        raw_path = str(a.get("save_path", "")).strip() or "Downloads/wind_image.jpg"
        if not q:
            return {"ok": False, "error": "query_or_url is required"}
        dest = self._resolve_path(raw_path)
        self._log(f"download image {q[:40]!r} -> {dest}")
        if self.dry_run:
            return {"ok": True, "path": str(dest)}
        try:
            saved = await asyncio.to_thread(download_url_to_file, q, dest)
            return {"ok": True, "action": "download_image", "path": str(saved), "bytes": saved.stat().st_size}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    async def _do_fetch_and_copy_image(self, a: dict) -> dict:
        q = str(a.get("query_or_url", "")).strip()
        if not q:
            return {"ok": False, "error": "query_or_url is required"}
        dest = Path.home() / ".windows_wind_cache" / "copied_image.jpg"
        self._log(f"fetch and copy image {q[:40]!r}")
        if self.dry_run:
            return {"ok": True, "path": str(dest), "clipboard_format": "image"}
        try:
            saved = await asyncio.to_thread(download_url_to_file, q, dest)
            copied = await asyncio.to_thread(set_clipboard_image_dib, str(saved))
            if not copied:
                return {"ok": False, "error": "image downloaded but clipboard copy failed", "path": str(saved)}
            return {"ok": True, "action": "fetch_and_copy_image", "path": str(saved), "clipboard_format": "image"}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    async def _do_set_clipboard_text(self, a: dict) -> dict:
        text = str(a.get("text", ""))
        self._log(f"set clipboard text ({len(text)} chars)")
        if self.dry_run:
            return {"ok": True, "length": len(text)}
        ok = await asyncio.to_thread(set_clipboard_text, text)
        return {"ok": ok, "action": "set_clipboard_text", "length": len(text)} if ok else {"ok": False, "error": "failed to set clipboard text"}

    async def _do_get_clipboard_info(self, _a: dict) -> dict:
        self._log("get clipboard info")
        if self.dry_run:
            return {"ok": True, "format": "empty", "preview": ""}
        info = await asyncio.to_thread(get_clipboard_info)
        return {"ok": True, "action": "get_clipboard_info", **info}

    async def _do_create_powerpoint(self, a: dict) -> dict:
        raw_fn = str(a.get("filename", "")).strip() or "Desktop/presentation.pptx"
        if not raw_fn.lower().endswith(".pptx"):
            raw_fn += ".pptx"
        slides = a.get("slides") or []
        if not isinstance(slides, list):
            return {"ok": False, "error": "slides must be a list of slide objects"}
        dest = self._resolve_path(raw_fn)
        self._log(f"create powerpoint {dest} ({len(slides)} slides)")
        if self.dry_run:
            return {"ok": True, "path": str(dest), "slides": len(slides)}
        try:
            saved = await asyncio.to_thread(build_pptx, dest, slides)
            if sys.platform == "win32":
                await asyncio.to_thread(os.startfile, str(saved))
            return {"ok": True, "action": "create_powerpoint", "path": str(saved), "slides": len(slides)}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    async def _do_create_word_doc(self, a: dict) -> dict:
        raw_fn = str(a.get("filename", "")).strip() or "Desktop/document.docx"
        if not raw_fn.lower().endswith(".docx"):
            raw_fn += ".docx"
        content = str(a.get("content") or "")
        title = str(a.get("title") or "").strip()
        raw_sections = a.get("sections")
        sections = raw_sections if isinstance(raw_sections, list) else None
        dest = self._resolve_path(raw_fn)
        self._log(f"create word doc {dest} ({len(content)} chars)")
        if self.dry_run:
            return {"ok": True, "path": str(dest), "length": len(content)}
        try:
            saved = await asyncio.to_thread(
                build_docx, dest, content=content, title=title, sections=sections
            )
            if sys.platform == "win32":
                await asyncio.to_thread(os.startfile, str(saved))
            return {"ok": True, "action": "create_word_doc", "path": str(saved), "length": len(content)}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    async def _do_write_note(self, a: dict) -> dict:
        raw_fn = str(a.get("filename", "")).strip() or "Desktop/note.txt"
        content = str(a.get("content", ""))
        dest = self._resolve_path(raw_fn)
        self._log(f"write note {dest} ({len(content)} chars)")
        if self.dry_run:
            return {"ok": True, "path": str(dest), "length": len(content)}
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(dest.write_text, content, "utf-8")
            if sys.platform == "win32":
                await asyncio.to_thread(os.startfile, str(dest))
            return {"ok": True, "action": "write_note", "path": str(dest), "length": len(content)}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
