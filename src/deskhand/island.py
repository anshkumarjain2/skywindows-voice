"""Dynamic Island-style floating black HUD for Windows (per-pixel alpha, non-activating, capture-excluded)."""

from __future__ import annotations

import asyncio
import ctypes
import math
import os
import sys
import threading
import time
from typing import Callable

from .winapi import ISLAND_WINDOW_TITLE

# State visual themes: (accent RGB, label)
STATE_META = {
    "connecting": ((100, 116, 139), "Wind"),
    "ready": ((34, 211, 238), "Wind"),
    "listening": ((34, 211, 238), "Listening"),
    "thinking": ((168, 85, 247), "Thinking"),
    "speaking": ((56, 189, 248), "Speaking"),
    "acting": ((245, 158, 11), "Acting"),
    "paused": ((113, 113, 122), "Paused"),
    "confirm": ((245, 158, 11), "Confirm"),
    "error": ((239, 68, 68), "Reconnecting"),
}

MODE_LABELS = {
    "auto": "AUTO",
    "ptt": "F9",
    "paused": "MUTE",
}


class NoopIsland:
    """Fallback HUD used in tests or with --no-ui."""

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


class DynamicIsland:
    """Native layered Win32 Dynamic Island pill with per-pixel alpha, glow orb, and 7-bar equalizer."""

    COMPACT_W = 228
    COMPACT_H = 38
    EXPANDED_W = 408
    EXPANDED_H = 74
    SHADOW_PAD = 14

    def __init__(
        self,
        screen_rect: tuple[int, int, int, int],
        on_toggle_mode: Callable[[], None] | None = None,
        on_interrupt: Callable[[], None] | None = None,
        on_stop: Callable[[], None] | None = None,
    ) -> None:
        self.screen_rect = screen_rect
        self.on_toggle_mode = on_toggle_mode
        self.on_interrupt = on_interrupt
        self.on_stop = on_stop

        self._lock = threading.Lock()
        self._state = "connecting"
        self._subtitle = ""
        self._mode = "auto"
        self._level = 0.0
        self._expanded_until = 0.0
        self._confirm_text = ""
        self._confirm_deadline = 0.0
        self._confirm_cb: Callable[[bool], None] | None = None

        self._stop_flag = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwnd = 0
        self._wndproc_ref = None

        # Animated geometry & waveform state
        self._cur_w = float(self.COMPACT_W)
        self._cur_h = float(self.COMPACT_H)
        self._bars = [0.15] * 7
        self._user_pos: tuple[int, int] | None = None  # (center_x, top_y) of pill
        self._drag_offset: tuple[int, int] | None = None
        self._hover: str | None = None
        self._tick = 0
        self._hitboxes: dict[str, tuple[int, int, int, int]] = {}
        self._bg_cache: dict[tuple[int, int], object] = {}
        self._fonts = None

    def start(self) -> None:
        if sys.platform != "win32" or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run_win32, name="deskhand-island", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.5)

    def stop(self) -> None:
        self._stop_flag.set()
        if self._hwnd and sys.platform == "win32":
            try:
                ctypes.windll.user32.PostMessageW(ctypes.c_void_p(self._hwnd), 0x0010, 0, 0)  # WM_CLOSE
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.2)

    def set_state(self, state: str, subtitle: str = "", level: float | None = None) -> None:
        now = time.monotonic()
        with self._lock:
            self._state = state
            if subtitle:
                self._subtitle = subtitle
                self._expanded_until = now + 4.2
            elif state in {"connecting", "paused"}:
                self._subtitle = ""
                self._expanded_until = 0.0
            if level is not None:
                self._level = max(0.0, min(1.0, float(level)))

    def set_mode(self, mode: str) -> None:
        with self._lock:
            self._mode = mode

    def set_level(self, level: float) -> None:
        with self._lock:
            v = max(0.0, min(1.0, float(level)))
            self._level = v if v > self._level else self._level * 0.72 + v * 0.28

    async def confirm(self, what: str, timeout: float = 30.0) -> bool | None:
        """Show inline Allow/Deny buttons on the Dynamic Island and wait for a click."""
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
            self._subtitle = f"Allow: {what}?"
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
                    self._state = "listening" if self._mode != "paused" else "paused"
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

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
        user32.LoadCursorW.restype = wintypes.HICON
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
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
            "title": _load_font("seguisb.ttf", 13),
            "sub": _load_font("segoeui.ttf", 12),
            "badge": _load_font("seguisb.ttf", 10),
            "btn": _load_font("seguisb.ttf", 11),
        }

        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"DeskhandIsland_{os.getpid()}_{id(self)}"

        def signed_xy(lp: int) -> tuple[int, int]:
            x = lp & 0xFFFF
            y = (lp >> 16) & 0xFFFF
            if x >= 0x8000:
                x -= 0x10000
            if y >= 0x8000:
                y -= 0x10000
            return x, y

        def hit_at(x: int, y: int) -> str | None:
            for name, (x1, y1, x2, y2) in self._hitboxes.items():
                if x1 <= x <= x2 and y1 <= y <= y2:
                    return name
            return None

        def wndproc(hwnd, msg, wp, lp):
            if msg == 0x0021:  # WM_MOUSEACTIVATE -> never steal focus from active app
                return 3  # MA_NOACTIVATE
            if msg == 0x0201:  # WM_LBUTTONDOWN
                x, y = signed_xy(lp)
                hit = hit_at(x, y)
                if hit:
                    self._handle_click(hit)
                    return 0
                pt = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                rc = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rc))
                self._drag_offset = (pt.x - rc.left, pt.y - rc.top)
                user32.SetCapture(hwnd)
                return 0
            if msg == 0x0200:  # WM_MOUSEMOVE
                x, y = signed_xy(lp)
                self._hover = hit_at(x, y)
                if self._drag_offset is not None:
                    pt = wintypes.POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    win_x = pt.x - self._drag_offset[0]
                    win_y = max(-self.SHADOW_PAD, pt.y - self._drag_offset[1])
                    pill_w = int(round(self._cur_w))
                    self._user_pos = (win_x + self.SHADOW_PAD + pill_w // 2, win_y + self.SHADOW_PAD)
                    user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), win_x, win_y, 0, 0, 0x0001 | 0x0010 | 0x0040)
                return 0
            if msg == 0x0202:  # WM_LBUTTONUP
                if self._drag_offset is not None:
                    self._drag_offset = None
                    user32.ReleaseCapture()
                return 0
            if msg == 0x0113:  # WM_TIMER
                if self._stop_flag.is_set():
                    user32.DestroyWindow(hwnd)
                    return 0
                self._tick += 1
                self._render_and_present(hwnd, user32, gdi32, wintypes, BLENDFUNCTION, BITMAPINFOHEADER)
                return 0
            if msg == 0x0010:  # WM_CLOSE
                user32.DestroyWindow(hwnd)
                return 0
            if msg == 0x0002:  # WM_DESTROY
                user32.KillTimer(hwnd, 1)
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wp, lp)

        self._wndproc_ref = WNDPROC(wndproc)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.cast(32512, wintypes.LPCWSTR))  # IDC_ARROW
        wc.lpszClassName = cls_name
        user32.RegisterClassExW(ctypes.byref(wc))

        WS_POPUP = 0x80000000
        WS_EX_LAYERED = 0x00080000
        WS_EX_TOPMOST = 0x00000008
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_NOACTIVATE = 0x08000000

        init_w = self.COMPACT_W + self.SHADOW_PAD * 2
        init_h = self.COMPACT_H + self.SHADOW_PAD * 2
        left, top, sw, _sh = self.screen_rect
        init_x = left + (sw - init_w) // 2
        init_y = top + 10 - self.SHADOW_PAD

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
        try:
            # Exclude from mss / DXGI screen captures so the assistant never sees or clicks its own HUD.
            user32.SetWindowDisplayAffinity(hwnd, 0x00000011)  # WDA_EXCLUDEFROMCAPTURE
        except Exception:
            pass

        self._render_and_present(hwnd, user32, gdi32, wintypes, BLENDFUNCTION, BITMAPINFOHEADER)
        user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
        user32.SetTimer(hwnd, 1, 25, None)  # ~40 fps smooth spring animation
        self._ready.set()

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self._hwnd = 0

    def _handle_click(self, name: str) -> None:
        if name == "mode" and self.on_toggle_mode:
            self.on_toggle_mode()
        elif name == "stop" and self.on_stop:
            self.on_stop()
        elif name == "orb" and self.on_interrupt:
            self.on_interrupt()
        elif name in {"allow", "deny"}:
            with self._lock:
                cb = self._confirm_cb
            if cb:
                cb(name == "allow")

    def _pill_backdrop(self, win_w: int, win_h: int, pill_w: int, pill_h: int):
        from PIL import Image, ImageDraw, ImageFilter

        key = (pill_w, pill_h)
        cached = self._bg_cache.get(key)
        if cached is not None:
            return cached.copy()

        pad = self.SHADOW_PAD
        scale = 2
        sw, sh = win_w * scale, win_h * scale
        spad = pad * scale
        pw, ph = pill_w * scale, pill_h * scale
        radius = ph // 2 if pill_h <= 46 else 24 * scale

        # Soft outer drop shadow
        shadow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow)
        sd.rounded_rectangle(
            (spad, spad + 3 * scale, spad + pw, spad + ph + 3 * scale),
            radius=radius,
            fill=(0, 0, 0, 120),
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=6 * scale))

        # Obsidian black Dynamic Island capsule + subtle glass rim
        body = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        bd = ImageDraw.Draw(body)
        bd.rounded_rectangle(
            (spad, spad, spad + pw, spad + ph),
            radius=radius,
            fill=(6, 6, 9, 246),
            outline=(255, 255, 255, 32),
            width=scale,
        )
        # Inner subtle top highlight
        bd.rounded_rectangle(
            (spad + scale, spad + scale, spad + pw - scale, spad + ph - scale),
            radius=max(1, radius - scale),
            outline=(255, 255, 255, 10),
            width=1,
        )

        composed = Image.alpha_composite(shadow, body).resize((win_w, win_h), Image.Resampling.LANCZOS)
        if len(self._bg_cache) > 40:
            self._bg_cache.clear()
        self._bg_cache[key] = composed
        return composed.copy()

    def _render_and_present(self, hwnd, user32, gdi32, wintypes, BLENDFUNCTION, BITMAPINFOHEADER) -> None:
        from PIL import Image, ImageDraw

        now = time.monotonic()
        with self._lock:
            state = self._state
            subtitle = self._subtitle
            mode = self._mode
            level = self._level
            expanded = bool(subtitle and now < self._expanded_until) or state == "confirm"
            confirm_left = max(0.0, self._confirm_deadline - now) if state == "confirm" else 0.0

        target_w = float(self.EXPANDED_W if expanded else self.COMPACT_W)
        target_h = float(self.EXPANDED_H if expanded else self.COMPACT_H)
        self._cur_w += (target_w - self._cur_w) * 0.34
        self._cur_h += (target_h - self._cur_h) * 0.34
        if abs(target_w - self._cur_w) < 0.7:
            self._cur_w = target_w
        if abs(target_h - self._cur_h) < 0.7:
            self._cur_h = target_h

        pw = int(round(self._cur_w))
        ph = int(round(self._cur_h))
        pad = self.SHADOW_PAD
        win_w = pw + pad * 2
        win_h = ph + pad * 2

        img = self._pill_backdrop(win_w, win_h, pw, ph)
        draw = ImageDraw.Draw(img, "RGBA")
        self._hitboxes.clear()

        accent, label = STATE_META.get(state, ((34, 211, 238), state.title()))
        t = self._tick * 0.16
        top_cy = pad + (20 if expanded else ph // 2)

        # Glowing Sky Orb on left
        orb_cx = pad + 20
        pulse = 0.5 + 0.5 * math.sin(t * (2.2 if state in {"listening", "speaking"} else 1.2))
        aura_r = 9.0 + (2.5 * pulse if state != "paused" else 0.0) + level * 3.5
        draw.ellipse(
            (orb_cx - aura_r, top_cy - aura_r, orb_cx + aura_r, top_cy + aura_r),
            fill=(*accent, 38 if state != "paused" else 18),
        )
        mid_r = 6.5 + level * 1.8
        draw.ellipse(
            (orb_cx - mid_r, top_cy - mid_r, orb_cx + mid_r, top_cy + mid_r),
            fill=(*accent, 95 if state != "paused" else 55),
        )
        core_r = 4.5 + level * 1.2
        draw.ellipse(
            (orb_cx - core_r, top_cy - core_r, orb_cx + core_r, top_cy + core_r),
            fill=(*accent, 255),
        )
        # Tiny specular glint on the orb
        draw.ellipse((orb_cx - 2, top_cy - 3, orb_cx, top_cy - 1), fill=(255, 255, 255, 190))
        self._hitboxes["orb"] = (pad + 4, pad + 2, pad + 38, pad + 36)

        # Crisp status label
        draw.text((pad + 37, top_cy - 8), label, font=self._fonts["title"], fill=(244, 244, 248, 255))

        # 7-bar smooth Apple-style audio equalizer
        envelopes = (0.42, 0.68, 0.90, 1.0, 0.90, 0.68, 0.42)
        wave_x0 = pad + 110
        for i, env in enumerate(envelopes):
            if state == "paused":
                target_amp = 1.8
            elif state == "speaking":
                target_amp = (2.5 + 7.5 * (0.45 + 0.55 * math.sin(t * 2.8 + i * 0.95))) * env
            elif state == "listening":
                base = 2.0 + level * 9.5
                target_amp = min(9.5, base * env * (0.72 + 0.28 * math.sin(t * 2.1 + i * 1.1)))
            elif state in {"thinking", "acting"}:
                target_amp = (2.2 + 5.0 * (0.5 + 0.5 * math.sin(t * 3.2 - i * 0.7))) * env
            else:
                target_amp = 1.8 + 1.2 * env * (0.5 + 0.5 * math.sin(t + i))
            self._bars[i] = self._bars[i] * 0.55 + target_amp * 0.45
            amp = max(1.6, self._bars[i])
            bx = wave_x0 + i * 5
            bar_color = (*accent, 240) if state != "paused" else (113, 113, 122, 160)
            draw.rounded_rectangle((bx - 1, top_cy - amp, bx + 1, top_cy + amp), radius=1, fill=bar_color)

        # Right micro-controls: [MODE] and [x]
        stop_x2 = pad + pw - 10
        stop_x1 = stop_x2 - 20
        stop_bg = (239, 68, 68, 70) if self._hover == "stop" else (255, 255, 255, 16)
        stop_fg = (254, 202, 202, 255) if self._hover == "stop" else (180, 180, 192, 220)
        draw.ellipse((stop_x1, top_cy - 10, stop_x2, top_cy + 10), fill=stop_bg)
        cx, cy = (stop_x1 + stop_x2) // 2, top_cy
        draw.line((cx - 3, cy - 3, cx + 3, cy + 3), fill=stop_fg, width=1)
        draw.line((cx - 3, cy + 3, cx + 3, cy - 3), fill=stop_fg, width=1)
        self._hitboxes["stop"] = (stop_x1 - 2, top_cy - 12, stop_x2 + 2, top_cy + 12)

        mode_label = MODE_LABELS.get(mode, mode.upper())
        mode_x2 = stop_x1 - 6
        mode_x1 = mode_x2 - 42
        hover_mode = self._hover == "mode"
        if mode == "auto":
            mode_bg = (34, 211, 238, 45 if hover_mode else 28)
            mode_fg = (103, 232, 249, 255)
        elif mode == "ptt":
            mode_bg = (245, 158, 11, 45 if hover_mode else 28)
            mode_fg = (252, 211, 77, 255)
        else:
            mode_bg = (239, 68, 68, 45 if hover_mode else 28)
            mode_fg = (252, 165, 165, 255)
        draw.rounded_rectangle((mode_x1, top_cy - 10, mode_x2, top_cy + 10), radius=10, fill=mode_bg)
        bbox = draw.textbbox((0, 0), mode_label, font=self._fonts["badge"])
        tw = bbox[2] - bbox[0]
        draw.text((mode_x1 + (42 - tw) // 2, top_cy - 6), mode_label, font=self._fonts["badge"], fill=mode_fg)
        self._hitboxes["mode"] = (mode_x1 - 2, top_cy - 12, mode_x2 + 2, top_cy + 12)

        # Expanded drawer content
        if expanded and ph >= 56:
            draw.line((pad + 16, pad + 38, pad + pw - 16, pad + 38), fill=(255, 255, 255, 16), width=1)
            if state == "confirm":
                msg = subtitle[:30] + ("…" if len(subtitle) > 30 else "")
                draw.text(
                    (pad + 16, pad + 47),
                    f"{msg} ({int(confirm_left)}s)",
                    font=self._fonts["sub"],
                    fill=(253, 230, 138, 255),
                )
                deny_x2 = pad + pw - 14
                deny_x1 = deny_x2 - 52
                allow_x2 = deny_x1 - 6
                allow_x1 = allow_x2 - 54
                draw.rounded_rectangle(
                    (allow_x1, pad + 44, allow_x2, pad + 66),
                    radius=11,
                    fill=(34, 197, 94, 70 if self._hover == "allow" else 48),
                    outline=(34, 197, 94, 180),
                )
                draw.text((allow_x1 + 12, pad + 48), "Allow", font=self._fonts["btn"], fill=(220, 252, 231, 255))
                draw.rounded_rectangle(
                    (deny_x1, pad + 44, deny_x2, pad + 66),
                    radius=11,
                    fill=(239, 68, 68, 70 if self._hover == "deny" else 48),
                    outline=(239, 68, 68, 180),
                )
                draw.text((deny_x1 + 13, pad + 48), "Deny", font=self._fonts["btn"], fill=(254, 226, 226, 255))
                self._hitboxes["allow"] = (allow_x1, pad + 42, allow_x2, pad + 68)
                self._hitboxes["deny"] = (deny_x1, pad + 42, deny_x2, pad + 68)
            elif subtitle:
                clean = " ".join(subtitle.split())
                if len(clean) > 52:
                    clean = "…" + clean[-51:]
                sub_color = (148, 163, 184, 255) if clean.startswith("You:") else (226, 232, 240, 255)
                draw.text((pad + 16, pad + 47), clean, font=self._fonts["sub"], fill=sub_color)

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
        bmi.biHeight = -win_h  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB
        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
        if hbmp and bits_ptr.value:
            ctypes.memmove(bits_ptr.value, bgra, len(bgra))
            old_bmp = gdi32.SelectObject(hdc_mem, hbmp)
            pt_dst = wintypes.POINT(win_x, win_y)
            sz = wintypes.SIZE(win_w, win_h)
            pt_src = wintypes.POINT(0, 0)
            blend = BLENDFUNCTION(0, 0, 255, 1)  # AC_SRC_OVER, AC_SRC_ALPHA
            user32.UpdateLayeredWindow(
                hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(sz),
                hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), 2,  # ULW_ALPHA
            )
            gdi32.SelectObject(hdc_mem, old_bmp)
            gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(None, hdc_screen)
