"""Apple Dynamic Island-style 4-tier floating black HUD for Windows (per-pixel alpha, non-activating, capture-excluded)."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import ctypes
import math
import os
import sys
import threading
import time
from typing import Callable

from .winapi import ISLAND_WINDOW_TITLE

# State visual themes: (accent RGB, caption, pill badge label)
STATE_META = {
    "connecting": ((142, 142, 147), "Wind", "Connecting…"),
    "ready": ((56, 189, 248), "Wind", "Ready"),
    "listening": ((48, 209, 88), "Wind · Listening", "Listening…"),
    "thinking": ((191, 90, 242), "Wind · Thinking", "Thinking…"),
    "speaking": ((56, 189, 248), "Wind · Speaking", "Speaking"),
    "acting": ((255, 159, 10), "Wind · Acting", "Working…"),
    "paused": ((142, 142, 147), "Wind · Paused", "Mic Paused"),
    "cancelled": ((255, 69, 58), "Wind · Cancelled", "Stopped"),
    "interrupted": ((255, 69, 58), "Wind · Interrupted", "Stopped"),
    "stopped": ((255, 69, 58), "Wind · Stopped", "Stopped"),
    "confirm": ((255, 159, 10), "Wind · Confirm", "Action Approval"),
    "error": ((255, 69, 58), "Wind · Reconnecting", "Reconnecting…"),
}

_ACTIVE_CANCEL_STATES = frozenset({"speaking", "acting"})
_STOPPED_STATES = frozenset({"cancelled", "interrupted", "stopped"})
_PILL_LABELS = {
    "paused": "Paused",
    "acting": "Working",
    "thinking": "Thinking",
    "cancelled": "Stopped",
    "interrupted": "Stopped",
    "stopped": "Stopped",
}

MODE_LABELS = {
    "auto": "AUTO",
    "ptt": "F9",
    "paused": "MUTE",
}


class NoopIsland:
    """Fallback HUD used in tests or with --no-ui."""

    def __init__(self, *args, **kwargs) -> None:
        pass

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def set_state(self, state: str, subtitle: str = "", level: float | None = None) -> None:
        pass

    def set_mode(self, mode: str) -> None:
        pass

    def set_level(self, level: float) -> None:
        pass

    def set_headphones(self, enabled: bool) -> None:
        pass

    async def confirm(self, what: str, timeout: float = 30.0) -> bool | None:
        return None


def _load_font(filename: str, size: int):
    from PIL import ImageFont

    path = os.path.join("C:/Windows/Fonts", filename)
    try:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    except Exception:
        pass
    return ImageFont.load_default()


def _fmt_mmss(seconds: float) -> str:
    sec = max(0, int(seconds))
    return f"{sec // 60}:{sec % 60:02d}"


class DynamicIsland:
    """iOS-inspired 4-tier morphing Dynamic Island pill with per-pixel alpha and interactive controls."""

    # Tier 1: Minimal hardware-style idle pill
    IDLE_W, IDLE_H, IDLE_R = 140, 34, 17
    # Tier 2: Compact active waveform + timer pill (rows 2 & 5 style)
    PILL_W, PILL_H, PILL_R = 252, 38, 19
    # Tier 3: Medium call / action / confirmation pill (row 6 style)
    MED_W, MED_H, MED_R = 368, 64, 32
    # Tier 4: Expanded control card (row 7 style)
    CARD_W, CARD_H, CARD_R = 376, 138, 34

    SHADOW_PAD = 16

    def __init__(
        self,
        screen_rect: tuple[int, int, int, int],
        on_toggle_mode: Callable[[], None] | None = None,
        on_interrupt: Callable[[], None] | None = None,
        on_stop: Callable[[], None] | None = None,
        on_toggle_pause: Callable[[], None] | None = None,
        on_toggle_headphones: Callable[[], None] | None = None,
        model_name: str = "gemini-4-live",
        on_cancel: Callable[[], None] | None = None,
        show_in_capture: bool | None = None,
    ) -> None:
        self.screen_rect = screen_rect
        self.on_toggle_mode = on_toggle_mode
        self.on_interrupt = on_interrupt
        self.on_stop = on_stop
        self.on_toggle_pause = on_toggle_pause
        self.on_toggle_headphones = on_toggle_headphones
        self.model_name = model_name
        self.on_cancel = on_cancel
        env_show = os.environ.get("WIND_SHOW_IN_CAPTURE", "").strip().lower() in {"1", "true", "yes"}
        self.show_in_capture = env_show if show_in_capture is None else bool(show_in_capture)

        self._lock = threading.Lock()
        self._state = "connecting"
        self._subtitle = ""
        self._mode = "auto"
        self._headphones = False
        self._level = 0.0
        self._expanded_until = 0.0
        self._card_open = False
        self._card_until = 0.0
        self._hovered_pill = False
        self._speech_started_at = 0.0
        self._session_started_at = time.monotonic()

        self._confirm_text = ""
        self._confirm_deadline = 0.0
        self._confirm_cb: Callable[[bool], None] | None = None

        self._stop_flag = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwnd = 0
        self._wndproc_ref = None

        # Spring-animated geometry & waveform bars
        self._cur_w = float(self.IDLE_W)
        self._cur_h = float(self.IDLE_H)
        self._cur_r = float(self.IDLE_R)
        self._bars = [0.18] * 9
        self._held = ("idle", 0.0, 0.0, 0.0)
        self._hold_until = 0.0
        self._press_at = (0, 0)
        self._user_pos: tuple[int, int] | None = None
        self._drag_offset: tuple[int, int] | None = None
        self._drag_moved = False
        self._hover: str | None = None
        self._tick = 0
        self._hitboxes: dict[str, tuple[int, int, int, int]] = {}
        self._bg_cache: OrderedDict[tuple[int, int, int], object] = OrderedDict()
        self._orb_art = None
        self._fonts = None

    def start(self) -> None:
        if sys.platform != "win32" or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run_win32, name="windows-wind-island", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.5)

    def stop(self) -> None:
        self._stop_flag.set()
        if self._hwnd and sys.platform == "win32":
            try:
                from ctypes import wintypes

                post_msg = ctypes.windll.user32.PostMessageW
                post_msg.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
                post_msg.restype = wintypes.BOOL
                post_msg(self._hwnd, 0x0010, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.2)

    def set_state(self, state: str, subtitle: str = "", level: float | None = None) -> None:
        now = time.monotonic()
        with self._lock:
            if self._state == "confirm" and self._confirm_cb is not None and state not in _STOPPED_STATES:
                if level is not None:
                    self._level = max(0.0, min(1.0, float(level)))
                return
            prev = self._state
            self._state = state
            if state == "listening" and prev != "listening":
                self._speech_started_at = now
            elif state in {"ready", "paused", "connecting"} or state in _STOPPED_STATES:
                self._speech_started_at = 0.0
            if subtitle:
                self._subtitle = " ".join(subtitle.split())
                self._expanded_until = now + 4.2
            elif state in {"connecting", "paused", "ready"}:
                if now >= self._expanded_until:
                    self._subtitle = ""
            elif state != prev:
                self._subtitle = ""
                self._expanded_until = 0.0
            if level is not None:
                self._level = max(0.0, min(1.0, float(level)))

    def set_mode(self, mode: str) -> None:
        with self._lock:
            self._mode = mode

    def set_headphones(self, enabled: bool) -> None:
        with self._lock:
            self._headphones = bool(enabled)

    def set_level(self, level: float) -> None:
        with self._lock:
            v = max(0.0, min(1.0, float(level)))
            self._level = v if v > self._level else self._level * 0.72 + v * 0.28

    async def confirm(self, what: str, timeout: float = 30.0) -> bool | None:
        """Show iOS call-style Allow/Deny buttons on the Dynamic Island and wait for a click."""
        if self._thread is None or not self._thread.is_alive():
            return None
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()

        def resolve(answer: bool) -> None:
            if not fut.done():
                loop.call_soon_threadsafe(fut.set_result, answer)

        with self._lock:
            self._confirm_text = what
            self._confirm_deadline = time.monotonic() + timeout
            self._confirm_cb = resolve
            self._state = "confirm"
            self._subtitle = f"Allow {what}?"
            self._expanded_until = self._confirm_deadline
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            return False
        finally:
            with self._lock:
                self._confirm_cb = None
                self._confirm_text = ""
                if self._state == "confirm":
                    self._state = "ready" if self._mode != "paused" else "paused"
                    self._subtitle = ""

    # -- Win32 native layered window loop
    def _run_win32(self) -> None:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        kernel32 = ctypes.windll.kernel32

        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HICON),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        class BLENDFUNCTION(ctypes.Structure):
            _fields_ = [
                ("BlendOp", ctypes.c_byte),
                ("BlendFlags", ctypes.c_byte),
                ("SourceConstantAlpha", ctypes.c_byte),
                ("AlphaFormat", ctypes.c_byte),
            ]

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        class TRACKMOUSEEVENT(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("hwndTrack", wintypes.HWND),
                ("dwHoverTime", wintypes.DWORD),
            ]

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        user32.UnregisterClassW.restype = wintypes.BOOL
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.PostQuitMessage.restype = None
        user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
        user32.LoadCursorW.restype = wintypes.HICON
        user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        user32.SetTimer.restype = ctypes.c_size_t
        user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        user32.KillTimer.restype = wintypes.BOOL
        user32.TrackMouseEvent.argtypes = [ctypes.POINTER(TRACKMOUSEEVENT)]
        user32.TrackMouseEvent.restype = wintypes.BOOL
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.SetCapture.argtypes = [wintypes.HWND]
        user32.SetCapture.restype = wintypes.HWND
        user32.ReleaseCapture.argtypes = []
        user32.ReleaseCapture.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = LRESULT
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.ReleaseDC.restype = ctypes.c_int
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
        ]
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        user32.UpdateLayeredWindow.argtypes = [
            wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE),
            wintypes.HDC, ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
            ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD,
        ]
        user32.UpdateLayeredWindow.restype = wintypes.BOOL

        self._fonts = {
            "title_lg": _load_font("seguisb.ttf", 14),
            "title": _load_font("seguisb.ttf", 13),
            "sub": _load_font("segoeui.ttf", 11),
            "timer": _load_font("seguisb.ttf", 12),
            "badge": _load_font("seguisb.ttf", 10),
        }

        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"WindowsWindIsland_{os.getpid()}_{id(self)}"

        def signed_xy(lp: int) -> tuple[int, int]:
            x = lp & 0xFFFF
            y = (lp >> 16) & 0xFFFF
            if x >= 0x8000:
                x -= 0x10000
            if y >= 0x8000:
                y -= 0x10000
            return x, y

        def hit_at(x: int, y: int) -> str | None:
            # Check buttons (inserted after pill_body) before falling back to pill_body.
            for name, (x1, y1, x2, y2) in reversed(list(self._hitboxes.items())):
                if x1 <= x <= x2 and y1 <= y <= y2:
                    return name
            return None

        def wndproc(hwnd, msg, wp, lp):
            if msg == 0x0021:  # WM_MOUSEACTIVATE
                return 3  # MA_NOACTIVATE
            if msg == 0x0201:  # WM_LBUTTONDOWN
                x, y = signed_xy(lp)
                hit = hit_at(x, y)
                if hit and hit != "pill_body":
                    self._handle_click(hit)
                    return 0
                pt = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                rc = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rc))
                self._drag_offset = (pt.x - rc.left, pt.y - rc.top)
                self._drag_moved = False
                self._press_at = (pt.x, pt.y)
                user32.SetCapture(hwnd)
                return 0
            if msg == 0x0200:  # WM_MOUSEMOVE
                x, y = signed_xy(lp)
                if not self._hovered_pill:
                    tme = TRACKMOUSEEVENT(ctypes.sizeof(TRACKMOUSEEVENT), 0x00000002, hwnd, 0)  # TME_LEAVE
                    user32.TrackMouseEvent(ctypes.byref(tme))
                self._hovered_pill = True
                self._hover = hit_at(x, y)
                if self._drag_offset is not None:
                    pt = wintypes.POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    if not self._drag_moved and max(abs(pt.x - self._press_at[0]), abs(pt.y - self._press_at[1])) <= 4:
                        return 0  # a shaky click is not a drag
                    self._drag_moved = True
                    win_x = pt.x - self._drag_offset[0]
                    win_y = max(-self.SHADOW_PAD, pt.y - self._drag_offset[1])
                    pill_w = int(round(self._cur_w))
                    new_pos = (win_x + self.SHADOW_PAD + pill_w // 2, win_y + self.SHADOW_PAD)
                    self._user_pos = new_pos
                    user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), win_x, win_y, 0, 0, 0x0001 | 0x0010 | 0x0040)
                return 0
            if msg == 0x02A3:  # WM_MOUSELEAVE
                self._hovered_pill = False
                self._hover = None
                return 0
            if msg == 0x0202:  # WM_LBUTTONUP
                if self._drag_offset is not None:
                    moved = self._drag_moved
                    self._drag_offset = None
                    self._drag_moved = False
                    user32.ReleaseCapture()
                    if not moved:
                        self._handle_click("pill_body")
                return 0
            if msg == 0x0113:  # WM_TIMER
                if self._stop_flag.is_set():
                    user32.DestroyWindow(hwnd)
                    return 0
                self._tick += 1
                self._render_and_present(hwnd, user32, gdi32, wintypes, BLENDFUNCTION, BITMAPINFOHEADER)
                return 0
            if msg == 0x0010:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == 0x0002:
                user32.KillTimer(hwnd, 1)
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wp, lp)

        self._wndproc_ref = WNDPROC(wndproc)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.cast(32512, wintypes.LPCWSTR))
        wc.lpszClassName = cls_name
        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            self._ready.set()
            return

        WS_POPUP = 0x80000000
        WS_EX_LAYERED = 0x00080000
        WS_EX_TOPMOST = 0x00000008
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_NOACTIVATE = 0x08000000

        init_w = self.IDLE_W + self.SHADOW_PAD * 2
        init_h = self.IDLE_H + self.SHADOW_PAD * 2
        left, top, sw, _sh = self.screen_rect
        init_x = left + (sw - init_w) // 2
        init_y = top + 10 - self.SHADOW_PAD

        try:
            hwnd = user32.CreateWindowExW(
                WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
                cls_name,
                ISLAND_WINDOW_TITLE,
                WS_POPUP,
                init_x,
                init_y,
                init_w,
                init_h,
                None,
                None,
                hinst,
                None,
            )
            if not hwnd:
                self._ready.set()
                return

            self._hwnd = int(hwnd)
            if not self.show_in_capture:
                try:
                    user32.SetWindowDisplayAffinity(hwnd, 0x00000011)  # WDA_EXCLUDEFROMCAPTURE
                except Exception:
                    pass

            self._render_and_present(hwnd, user32, gdi32, wintypes, BLENDFUNCTION, BITMAPINFOHEADER)
            user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
            user32.SetTimer(hwnd, 1, 16, None)
            self._ready.set()

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._hwnd = 0
            try:
                user32.UnregisterClassW(cls_name, hinst)
            except Exception:
                pass

    def _handle_click(self, name: str) -> None:
        now = time.monotonic()
        if name == "pill_body":
            with self._lock:
                self._card_open = not self._card_open
                self._card_until = now + 12.0 if self._card_open else 0.0
            return
        if name == "collapse":
            with self._lock:
                self._card_open = False
                self._card_until = 0.0
            return
        with self._lock:
            state = self._state
            if self._card_open:
                self._card_until = now + 12.0
        if name == "mode" and self.on_toggle_mode:
            self.on_toggle_mode()
        elif name == "pause":
            if state in _ACTIVE_CANCEL_STATES:
                if self.on_cancel:
                    self.on_cancel()
                if self.on_interrupt:
                    self.on_interrupt()
            elif self.on_toggle_pause:
                self.on_toggle_pause()
            elif self.on_toggle_mode:
                self.on_toggle_mode()
        elif name == "cancel":
            if self.on_cancel:
                self.on_cancel()
            if self.on_interrupt:
                self.on_interrupt()
        elif name == "headphones" and self.on_toggle_headphones:
            self.on_toggle_headphones()
        elif name == "stop" and self.on_stop:
            self.on_stop()
        elif name == "orb":
            with self._lock:
                cb = self._confirm_cb if state == "confirm" else None
            if cb:
                cb(False)
            if self.on_cancel:
                self.on_cancel()
            if self.on_interrupt:
                self.on_interrupt()
        elif name in {"allow", "deny"}:
            with self._lock:
                cb = self._confirm_cb
            if cb:
                cb(name == "allow")

    def _pill_backdrop(self, win_w: int, win_h: int, pill_w: int, pill_h: int, radius: int, rim_rgb=(255, 255, 255)):
        from PIL import Image, ImageDraw, ImageFilter

        key = (pill_w, pill_h, radius)
        cached = self._bg_cache.get(key)
        if cached is not None:
            self._bg_cache.move_to_end(key)
            return cached.copy()

        pad = self.SHADOW_PAD
        scale = 2
        sw, sh = win_w * scale, win_h * scale
        spad = pad * scale
        pw, ph = pill_w * scale, pill_h * scale
        sr = min(radius * scale, ph // 2)

        # Ambient hardware drop shadow
        shadow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow)
        sd.rounded_rectangle(
            (spad, spad + 3 * scale, spad + pw, spad + ph + 3 * scale),
            radius=sr,
            fill=(0, 0, 0, 145),
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=6 * scale))

        # Pure obsidian black Dynamic Island capsule + subtle rim
        body = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        bd = ImageDraw.Draw(body)
        bd.rounded_rectangle(
            (spad, spad, spad + pw, spad + ph),
            radius=sr,
            fill=(2, 2, 4, 252),
            outline=(*rim_rgb, 34),
            width=scale,
        )
        bd.rounded_rectangle(
            (spad + scale, spad + scale, spad + pw - scale, spad + ph - scale),
            radius=max(1, sr - scale),
            outline=(255, 255, 255, 12),
            width=1,
        )

        composed = Image.alpha_composite(shadow, body).resize((win_w, win_h), Image.Resampling.LANCZOS)
        if len(self._bg_cache) >= 160:
            self._bg_cache.popitem(last=False)
        self._bg_cache[key] = composed
        return composed.copy()

    def _wind_artwork(self, size: int = 44):
        """Cached glowing rounded-square artwork tile for the expanded Row-7 card."""
        from PIL import Image, ImageDraw, ImageFilter

        if self._orb_art is not None and self._orb_art.size == (size, size):
            return self._orb_art

        s2 = size * 2
        tile = Image.new("RGBA", (s2, s2), (10, 14, 28, 255))
        d = ImageDraw.Draw(tile, "RGBA")
        # Layered sky-cyan + indigo + violet glow
        d.ellipse((-10, -10, s2 + 10, s2 + 10), fill=(30, 58, 138, 140))
        d.ellipse((12, 8, s2 - 6, s2 - 8), fill=(56, 189, 248, 165))
        d.ellipse((24, 20, s2 + 12, s2 + 8), fill=(168, 85, 247, 150))
        tile = tile.filter(ImageFilter.GaussianBlur(radius=10))
        d2 = ImageDraw.Draw(tile, "RGBA")
        d2.ellipse((s2 // 2 - 14, s2 // 2 - 14, s2 // 2 + 14, s2 // 2 + 14), fill=(224, 242, 254, 235))

        mask = Image.new("L", (s2, s2), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, s2, s2), radius=22, fill=255)
        out = Image.new("RGBA", (s2, s2), (0, 0, 0, 0))
        out.paste(tile, (0, 0), mask)
        self._orb_art = out.resize((size, size), Image.Resampling.LANCZOS)
        return self._orb_art

    def _draw_orb(
        self,
        draw,
        cx: int,
        cy: int,
        accent: tuple[int, int, int],
        level: float,
        active: bool,
        r_core: float = 5.0,
        hovered: bool = False,
    ) -> None:
        t = self._tick * 0.105
        pulse = 0.5 + 0.5 * math.sin(t * 2.0) if active else 0.0
        aura = r_core + 4.5 + 2.0 * pulse + level * 3.0
        draw.ellipse((cx - aura, cy - aura, cx + aura, cy + aura), fill=(*accent, 38 if active else 18))
        mid = r_core + 2.0 + level * 1.4
        draw.ellipse((cx - mid, cy - mid, cx + mid, cy + mid), fill=(*accent, 95 if active else 50))
        if hovered:
            draw.ellipse(
                (cx - mid, cy - mid, cx + mid, cy + mid),
                outline=(255, 255, 255, 130),
                width=1,
            )
        core = r_core + level * 1.0
        draw.ellipse((cx - core, cy - core, cx + core, cy + core), fill=(*accent, 255))
        draw.ellipse((cx - r_core * 0.4, cy - r_core * 0.55, cx, cy - r_core * 0.15), fill=(255, 255, 255, 200))

    def _draw_transport_button(self, draw, cx: int, cy: int, state: str, radius: int, hovered: bool) -> None:
        """Draw the Pause/Resume or Cancel-turn circle button for Tier 3 and Tier 4."""
        if state in _ACTIVE_CANCEL_STATES:
            bg = (255, 159, 10, 74 if hovered else 46)
            draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=bg)
            sq = max(4, radius // 3)
            draw.rounded_rectangle((cx - sq, cy - sq, cx + sq, cy + sq), radius=2, fill=(255, 255, 255, 250))
            return
        bg = (255, 255, 255, 42 if hovered else 24)
        draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=bg)
        if state == "paused":
            dx = max(3, radius // 4)
            dy = max(5, radius // 2 - 2)
            draw.polygon([(cx - dx, cy - dy), (cx - dx, cy + dy), (cx + dx + 3, cy)], fill=(255, 255, 255, 250))
        else:
            bh = max(5, radius // 2 - 2)
            draw.rounded_rectangle((cx - 5, cy - bh, cx - 2, cy + bh), radius=1, fill=(255, 255, 255, 250))
            draw.rounded_rectangle((cx + 2, cy - bh, cx + 5, cy + bh), radius=1, fill=(255, 255, 255, 250))

    def _draw_wave(self, draw, x0: int, cy: int, count: int, spacing: int, accent: tuple[int, int, int], state: str, level: float, max_h: float = 9.0) -> None:
        t = self._tick * 0.11
        for i in range(count):
            pos = i / max(1, count - 1)
            env = 0.45 + 0.55 * math.sin(pos * math.pi)
            if state == "paused" or state in _STOPPED_STATES:
                target = 1.6
            elif state == "speaking":
                target = (2.4 + (max_h - 2.4) * (0.45 + 0.55 * math.sin(t * 2.7 + i * 0.9))) * env
            elif state == "listening":
                base = 2.0 + level * (max_h + 1.0)
                target = min(max_h, base * env * (0.68 + 0.32 * math.sin(t * 2.1 + i * 1.15)))
            elif state in {"thinking", "acting", "confirm"}:
                target = (2.2 + (max_h * 0.6) * (0.5 + 0.5 * math.sin(t * 3.0 - i * 0.65))) * env
            else:
                target = 1.8 + 1.2 * env * (0.5 + 0.5 * math.sin(t + i * 0.8))
            self._bars[i] = self._bars[i] * 0.65 + target * 0.35
            amp = max(1.5, self._bars[i])
            bx = x0 + i * spacing
            color = (113, 113, 122, 160) if state == "paused" else (*accent, 240)
            draw.rounded_rectangle((bx - 1, cy - amp, bx + 1, cy + amp), radius=1, fill=color)

    def _render_and_present(self, hwnd, user32, gdi32, wintypes, BLENDFUNCTION, BITMAPINFOHEADER) -> None:
        from PIL import Image, ImageDraw

        now = time.monotonic()
        with self._lock:
            state = self._state
            if self._card_open:
                self._card_until = now + 12.0
            subtitle = self._subtitle if now < self._expanded_until else ""
            mode = self._mode
            headphones = self._headphones
            level = self._level
            hovered = self._hovered_pill
            card_open = self._card_open and (self._card_until == 0 or now < self._card_until or hovered)
            if self._card_open and not card_open:
                self._card_open = False
            speech_dt = (now - self._speech_started_at) if self._speech_started_at else 0.0
            session_dt = now - self._session_started_at
            confirm_left = max(0.0, self._confirm_deadline - now) if state == "confirm" else 0.0

        # Choose 4-tier Apple Dynamic Island geometry
        if card_open and state != "confirm":
            tier = "card"
            tw, th, tr = float(self.CARD_W), float(self.CARD_H), float(self.CARD_R)
        elif (
            state == "confirm"
            or (subtitle and (state in {"speaking", "acting", "error", "listening"} or state in _STOPPED_STATES))
            or (hovered and state != "ready")
        ):
            tier = "medium"
            tw, th, tr = float(self.MED_W), float(self.MED_H), float(self.MED_R)
        elif state in {"listening", "thinking", "speaking", "acting", "paused"} or state in _STOPPED_STATES or hovered:
            tier = "pill"
            tw, th, tr = float(self.PILL_W), float(self.PILL_H), float(self.PILL_R)
        else:
            tier = "idle"
            tw, th, tr = float(self.IDLE_W), float(self.IDLE_H), float(self.IDLE_R)

        # Grow at once but shrink only once the smaller size has been wanted for a moment,
        # so quick status changes do not make the bar pump in and out.
        held = self._held
        if th * tw >= held[2] * held[1] or state == "confirm" or now >= self._hold_until:
            self._held = (tier, tw, th, tr)
            self._hold_until = now + 1.5
        else:
            tier, tw, th, tr = held

        # Smooth 60 FPS spring interpolation (0.26 damping)
        self._cur_w += (tw - self._cur_w) * 0.26
        self._cur_h += (th - self._cur_h) * 0.26
        self._cur_r += (tr - self._cur_r) * 0.26
        if abs(tw - self._cur_w) < 0.5:
            self._cur_w = tw
        if abs(th - self._cur_h) < 0.5:
            self._cur_h = th
        if abs(tr - self._cur_r) < 0.5:
            self._cur_r = tr

        pw = int(round(self._cur_w))
        ph = int(round(self._cur_h))
        pr = int(round(self._cur_r))
        pad = self.SHADOW_PAD
        win_w = pw + pad * 2
        win_h = ph + pad * 2

        img = self._pill_backdrop(win_w, win_h, pw, ph, pr)
        draw = ImageDraw.Draw(img, "RGBA")
        self._hitboxes.clear()
        self._hitboxes["pill_body"] = (pad, pad, pad + pw, pad + ph)

        accent, caption, default_sub = STATE_META.get(state, ((56, 189, 248), "Wind", state.title()))
        active = state != "paused" and state not in _STOPPED_STATES

        if tier == "card" and ph >= 115 and pw >= 310:
            # Tier 4: Expanded Now-Playing / Wind Control Card (Row 7 style)
            art = self._wind_artwork(44)
            img.paste(art, (pad + 18, pad + 18), art)
            if self._hover == "orb":
                draw.rounded_rectangle(
                    (pad + 17, pad + 17, pad + 63, pad + 63),
                    radius=11,
                    outline=(255, 255, 255, 130),
                    width=1,
                )
            self._hitboxes["orb"] = (pad + 16, pad + 16, pad + 64, pad + 64)

            draw.text((pad + 74, pad + 21), "Wind", font=self._fonts["title_lg"], fill=(255, 255, 255, 255))
            sub_info = subtitle[:34] if subtitle else f"{self.model_name} · {MODE_LABELS.get(mode, 'AUTO')}"
            draw.text((pad + 74, pad + 41), sub_info, font=self._fonts["sub"], fill=(142, 142, 147, 255))

            self._draw_wave(draw, pad + pw - 56, pad + 38, 6, 6, (168, 85, 247), state, level, max_h=10.0)

            # Progress / activity track row
            bar_x1, bar_x2 = pad + 56, pad + pw - 56
            bar_y = pad + 79
            draw.text((pad + 18, bar_y - 6), _fmt_mmss(session_dt), font=self._fonts["badge"], fill=(142, 142, 147, 255))
            draw.rounded_rectangle((bar_x1, bar_y - 2, bar_x2, bar_y + 2), radius=2, fill=(58, 58, 60, 255))
            fill_ratio = max(0.12, min(1.0, 0.25 + level * 0.75 if active else 0.12))
            fill_w = int((bar_x2 - bar_x1) * fill_ratio)
            draw.rounded_rectangle((bar_x1, bar_y - 2, bar_x1 + fill_w, bar_y + 2), radius=2, fill=(255, 255, 255, 235))
            draw.text((bar_x2 + 10, bar_y - 6), MODE_LABELS.get(mode, "AUTO"), font=self._fonts["badge"], fill=(*accent, 255))

            # Transport control row
            btn_cy = pad + 111
            cx = pad + pw // 2

            # Left: Mode cycle button
            mx = cx - 64
            m_col = (255, 255, 255, 240) if self._hover == "mode" else (200, 200, 208, 220)
            draw.rounded_rectangle((mx - 18, btn_cy - 10, mx + 18, btn_cy + 10), radius=10, fill=(255, 255, 255, 22 if self._hover == "mode" else 12))
            draw.text((mx - 13, btn_cy - 6), MODE_LABELS.get(mode, "AUTO"), font=self._fonts["badge"], fill=m_col)
            self._hitboxes["mode"] = (mx - 20, btn_cy - 14, mx + 20, btn_cy + 14)

            # Center: Large Pause / Resume or Cancel-turn toggle
            px = cx
            self._draw_transport_button(draw, px, btn_cy, state, radius=17, hovered=(self._hover == "pause"))
            self._hitboxes["pause"] = (px - 18, btn_cy - 18, px + 18, btn_cy + 18)

            # Right: Stop button (red X circle)
            sx = cx + 64
            s_bg = (255, 69, 58, 220 if self._hover == "stop" else 160)
            draw.ellipse((sx - 13, btn_cy - 13, sx + 13, btn_cy + 13), fill=s_bg)
            draw.line((sx - 4, btn_cy - 4, sx + 4, btn_cy + 4), fill=(255, 255, 255, 255), width=2)
            draw.line((sx - 4, btn_cy + 4, sx + 4, btn_cy - 4), fill=(255, 255, 255, 255), width=2)
            self._hitboxes["stop"] = (sx - 16, btn_cy - 16, sx + 16, btn_cy + 16)

            # Far right: Headphones / Full-duplex toggle
            hx = pad + pw - 30
            h_col = (56, 189, 248, 255) if headphones else (142, 142, 147, 220)
            draw.arc((hx - 6, btn_cy - 6, hx + 6, btn_cy + 4), 180, 360, fill=h_col, width=2)
            draw.rounded_rectangle((hx - 7, btn_cy, hx - 4, btn_cy + 6), radius=1, fill=h_col)
            draw.rounded_rectangle((hx + 4, btn_cy, hx + 7, btn_cy + 6), radius=1, fill=h_col)
            self._hitboxes["headphones"] = (hx - 14, btn_cy - 14, hx + 14, btn_cy + 14)

        elif tier == "medium" and ph >= 52 and pw >= 300:
            # Tier 3: Medium Call / Action / Confirmation Pill (Row 6 Tania Castillo style)
            cy = pad + ph // 2
            orb_cx = pad + 32
            self._draw_orb(draw, orb_cx, cy, accent, level, active, r_core=10.0, hovered=(self._hover == "orb"))
            self._hitboxes["orb"] = (pad + 10, pad + 8, pad + 54, pad + ph - 8)

            draw.text((pad + 62, pad + 13), caption, font=self._fonts["sub"], fill=(142, 142, 147, 255))
            main_txt = subtitle or default_sub
            if state == "confirm":
                main_txt = f"{main_txt} ({int(confirm_left)}s)"
            if len(main_txt) > 26:
                main_txt = main_txt[:25] + "…"
            draw.text((pad + 62, pad + 30), main_txt, font=self._fonts["title_lg"], fill=(255, 255, 255, 255))

            # Right two iOS glossy circular action buttons
            r_x2 = pad + pw - 28
            l_x1 = r_x2 - 46
            if state == "confirm":
                # Red Decline (X) + Green Accept (Check)
                draw.ellipse((l_x1 - 18, cy - 18, l_x1 + 18, cy + 18), fill=(255, 59, 48, 255 if self._hover == "deny" else 230))
                draw.line((l_x1 - 5, cy - 5, l_x1 + 5, cy + 5), fill=(255, 255, 255, 255), width=2)
                draw.line((l_x1 - 5, cy + 5, l_x1 + 5, cy - 5), fill=(255, 255, 255, 255), width=2)
                self._hitboxes["deny"] = (l_x1 - 19, cy - 19, l_x1 + 19, cy + 19)

                draw.ellipse((r_x2 - 18, cy - 18, r_x2 + 18, cy + 18), fill=(52, 199, 89, 255 if self._hover == "allow" else 230))
                draw.line((r_x2 - 6, cy + 1, r_x2 - 1, cy + 6, r_x2 + 7, cy - 5), fill=(255, 255, 255, 255), width=2)
                self._hitboxes["allow"] = (r_x2 - 19, cy - 19, r_x2 + 19, cy + 19)
            else:
                # Translucent Mode/Pause or Cancel-turn circle + Red Stop circle
                self._draw_transport_button(draw, l_x1, cy, state, radius=16, hovered=(self._hover == "pause"))
                self._hitboxes["pause"] = (l_x1 - 18, cy - 18, l_x1 + 18, cy + 18)

                draw.ellipse((r_x2 - 16, cy - 16, r_x2 + 16, cy + 16), fill=(255, 59, 48, 255 if self._hover == "stop" else 210))
                draw.line((r_x2 - 4, cy - 4, r_x2 + 4, cy + 4), fill=(255, 255, 255, 255), width=2)
                draw.line((r_x2 - 4, cy + 4, r_x2 + 4, cy - 4), fill=(255, 255, 255, 255), width=2)
                self._hitboxes["stop"] = (r_x2 - 18, cy - 18, r_x2 + 18, cy + 18)

        elif tier == "pill" and pw >= 210:
            # Tier 2: Compact active waveform + timer pill (Rows 2 & 5 style)
            cy = pad + ph // 2
            if state == "listening":
                # Row 5 Voice Memo look: animated waveform left + live timer right
                self._draw_wave(draw, pad + 20, cy, 9, 5, (255, 69, 58), state, level, max_h=9.0)
                draw.text((pad + pw - 52, cy - 8), _fmt_mmss(speech_dt), font=self._fonts["timer"], fill=(255, 69, 58, 255))
            else:
                # Row 2 look: small glowing orb + status/timer + right colored waveform
                self._draw_orb(draw, pad + 20, cy, accent, level, active, r_core=4.5)
                self._hitboxes["orb"] = (pad + 6, pad + 4, pad + 36, pad + ph - 4)
                short_lbl = _PILL_LABELS.get(state, "Wind")
                draw.text((pad + 36, cy - 8), short_lbl, font=self._fonts["title"], fill=(244, 244, 248, 255))
                if hovered:
                    mx = pad + pw - 62
                    draw.rounded_rectangle((mx - 16, cy - 9, mx + 16, cy + 9), radius=9, fill=(255, 255, 255, 26))
                    draw.text((mx - 12, cy - 6), MODE_LABELS.get(mode, "AUTO"), font=self._fonts["badge"], fill=(*accent, 255))
                    self._hitboxes["mode"] = (mx - 18, cy - 12, mx + 18, cy + 12)
                    sx = pad + pw - 22
                    draw.ellipse((sx - 10, cy - 10, sx + 10, cy + 10), fill=(255, 69, 58, 190))
                    draw.line((sx - 3, cy - 3, sx + 3, cy + 3), fill=(255, 255, 255, 255), width=1)
                    draw.line((sx - 3, cy + 3, sx + 3, cy - 3), fill=(255, 255, 255, 255), width=1)
                    self._hitboxes["stop"] = (sx - 12, cy - 12, sx + 12, cy + 12)
                else:
                    self._draw_wave(draw, pad + pw - 52, cy, 7, 5, accent, state, level, max_h=8.0)

        elif tier == "idle":
            # Tier 1: Minimal pure-black Dynamic Island capsule (top of reference image)
            cy = pad + ph // 2
            self._draw_orb(draw, pad + 20, cy, accent, level, active, r_core=4.2)
            draw.text((pad + 36, cy - 8), "Wind", font=self._fonts["title"], fill=(235, 235, 242, 245))
            # Subtle micro-dot / lock / ring indicator on far right
            rx = pad + pw - 18
            draw.ellipse((rx - 5, cy - 5, rx + 5, cy + 5), outline=(*accent, 140), width=1)

        # Convert RGBA -> premultiplied BGRA for Windows UpdateLayeredWindow
        pre = img.convert("RGBa")
        r, g, b, a = pre.split()
        bgra = Image.merge("RGBA", (b, g, r, a)).tobytes()

        if self._user_pos is not None:
            cx, py = self._user_pos
            win_x = cx - pw // 2 - pad
            win_y = py - pad
        else:
            left, top, sw, _sh = self.screen_rect
            win_x = left + (sw - win_w) // 2
            win_y = top + 10 - pad

        hdc_screen = user32.GetDC(None)
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = win_w
        bmi.biHeight = -win_h
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0
        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
        if hbmp and bits_ptr.value:
            ctypes.memmove(bits_ptr.value, bgra, len(bgra))
            old_bmp = gdi32.SelectObject(hdc_mem, hbmp)
            pt_dst = wintypes.POINT(win_x, win_y)
            sz = wintypes.SIZE(win_w, win_h)
            pt_src = wintypes.POINT(0, 0)
            blend = BLENDFUNCTION(0, 0, 255, 1)
            user32.UpdateLayeredWindow(
                hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(sz),
                hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), 2,
            )
            gdi32.SelectObject(hdc_mem, old_bmp)
            gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(None, hdc_screen)
