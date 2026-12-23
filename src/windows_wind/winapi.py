"""Windows-only helpers. Each is a safe no-op off Windows so tests run on any OS."""

from __future__ import annotations

import contextlib
import ctypes
from functools import lru_cache
import json
import os
import subprocess
import sys
import threading
import time

ISLAND_WINDOW_TITLE = "windows-wind-island"

_APP_INDEX_LOCK = threading.Lock()
_APP_INDEX: list[tuple[str, str, str]] | None = None  # (name_lower, kind: 'lnk'|'appid', target)


@lru_cache(maxsize=1)
def _win32_apis():
    """Configure explicit 64-bit argtypes/restype on shared Win32 ctypes functions."""
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    kernel32 = ctypes.windll.kernel32
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
    user32.SetProcessDPIAware.argtypes = []
    user32.SetProcessDPIAware.restype = wintypes.BOOL
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetConsoleWindow = getattr(kernel32, "GetConsoleWindow", None)
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.SetFocus.argtypes = [wintypes.HWND]
    user32.SetFocus.restype = wintypes.HWND
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
    user32.SetWindowLongW.restype = wintypes.LONG
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
    user32.SetWindowRgn.restype = ctypes.c_int
    gdi32.CreateRoundRectRgn.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ]
    gdi32.CreateRoundRectRgn.restype = wintypes.HRGN
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    try:
        dwmapi = ctypes.windll.dwmapi
        dwmapi.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
        ]
        dwmapi.DwmGetWindowAttribute.restype = ctypes.HRESULT
    except Exception:
        dwmapi = None
    try:
        shcore = ctypes.windll.shcore
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        # Keep raw integer return (not HRESULT) because mss shares windll.shcore and ignores E_ACCESSDENIED.
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
    except Exception:
        shcore = None
    return {
        "wintypes": wintypes,
        "user32": user32,
        "gdi32": gdi32,
        "kernel32": kernel32,
        "dwmapi": dwmapi,
        "shcore": shcore,
        "WNDENUMPROC": WNDENUMPROC,
    }


def enable_dpi_awareness() -> None:
    """Make screen capture and mouse clicks use the same physical pixels."""
    if sys.platform != "win32":
        return
    apis = _win32_apis()
    try:
        apis["user32"].SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        if apis["shcore"] is not None:
            apis["shcore"].SetProcessDpiAwareness(2)
            return
    except Exception:
        pass
    try:
        apis["user32"].SetProcessDPIAware()
    except Exception:
        pass


def key_down(vk: int) -> bool:
    if sys.platform != "win32":
        return False
    return bool(_win32_apis()["user32"].GetAsyncKeyState(vk) & 0x8000)


@lru_cache(maxsize=1)
def _sendinput_types():
    """Return Win32 SendInput ctypes structures (MOUSEINPUT, KEYBDINPUT, INPUT)."""
    from ctypes import wintypes

    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("_u", _INPUT_UNION)]

    return MOUSEINPUT, KEYBDINPUT, _INPUT_UNION, INPUT


def _mouse_helper():
    """Return (to_abs, send_mi) helpers using Win32 SendInput across the virtual desktop."""
    MOUSEINPUT, _, _INPUT_UNION, INPUT = _sendinput_types()
    user32 = _win32_apis()["user32"]
    size = ctypes.sizeof(INPUT)
    vx = user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
    vy = user32.GetSystemMetrics(77)  # SM_YVIRTUALSCREEN
    vw = max(user32.GetSystemMetrics(78), 1)  # SM_CXVIRTUALSCREEN
    vh = max(user32.GetSystemMetrics(79), 1)  # SM_CYVIRTUALSCREEN

    def to_abs(x: int, y: int) -> tuple[int, int]:
        ax = max(0, min(65535, round((x - vx) * 65535 / max(vw - 1, 1))))
        ay = max(0, min(65535, round((y - vy) * 65535 / max(vh - 1, 1))))
        return ax, ay

    def send_mi(dx: int, dy: int, flags: int) -> bool:
        ev = INPUT(type=0, _u=_INPUT_UNION(mi=MOUSEINPUT(dx=dx, dy=dy, dwFlags=flags)))
        return user32.SendInput(1, ctypes.byref(ev), size) > 0

    return to_abs, send_mi


def get_foreground_window_info() -> dict:
    """Return foreground window hwnd, pid, title, process_name, class_name, and focused child class_name."""
    empty = {"hwnd": 0, "pid": 0, "title": "", "process_name": "", "class_name": "", "focus_class": ""}
    if sys.platform != "win32":
        return empty
    from ctypes import wintypes

    apis = _win32_apis()
    user32 = apis["user32"]
    kernel32 = apis["kernel32"]
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return empty
    title = _window_title(hwnd)
    cls_buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, cls_buf, 128)
    class_name = cls_buf.value or ""

    pid_val = wintypes.DWORD(0)
    tid = user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
    pid = int(pid_val.value)
    proc_name = ""
    if pid:
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if hproc:
            try:
                buf_len = wintypes.DWORD(260)
                buf = ctypes.create_unicode_buffer(buf_len.value)
                if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(buf_len)):
                    proc_name = os.path.basename(buf.value)
            finally:
                kernel32.CloseHandle(hproc)

    focus_class = ""
    try:
        class GUITHREADINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("hwndActive", wintypes.HWND),
                ("hwndFocus", wintypes.HWND),
                ("hwndCapture", wintypes.HWND),
                ("hwndMenuOwner", wintypes.HWND),
                ("hwndMoveSize", wintypes.HWND),
                ("hwndCaret", wintypes.HWND),
                ("rcCaret", wintypes.RECT),
            ]

        gti = GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(GUITHREADINFO)
        user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GUITHREADINFO)]
        user32.GetGUIThreadInfo.restype = wintypes.BOOL
        if tid and user32.GetGUIThreadInfo(tid, ctypes.byref(gti)) and gti.hwndFocus:
            fbuf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(gti.hwndFocus, fbuf, 128)
            focus_class = fbuf.value or ""
    except Exception:
        focus_class = ""

    return {
        "hwnd": int(hwnd),
        "pid": pid,
        "title": title,
        "process_name": proc_name,
        "class_name": class_name,
        "focus_class": focus_class,
    }


def get_own_process_pids() -> set[int]:
    """Return this process PID plus its console host window PID (if any)."""
    pids = {os.getpid()}
    if sys.platform != "win32":
        return pids
    try:
        from ctypes import wintypes

        apis = _win32_apis()
        kernel32 = apis["kernel32"]
        user32 = apis["user32"]
        get_cw = getattr(kernel32, "GetConsoleWindow", None)
        if get_cw is not None:
            get_cw.argtypes = []
            get_cw.restype = wintypes.HWND
            chwnd = get_cw()
            if chwnd:
                cpid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(chwnd, ctypes.byref(cpid))
                if cpid.value:
                    pids.add(int(cpid.value))
        ppid = os.getppid()
        if ppid:
            pids.add(int(ppid))
    except Exception:
        pass
    return pids


def is_taskbar_point(norm_x: float, norm_y: float) -> bool:
    """Return True when a 0-1000 normalized point falls in the bottom Windows taskbar strip."""
    try:
        nx = float(norm_x)
        ny = float(norm_y)
    except (TypeError, ValueError):
        return False
    return 0.0 <= nx <= 1000.0 and 955.0 <= ny <= 1000.0


def is_self_or_desktop_window(fg_info: dict | None) -> bool:
    """Return True if foreground info is this app or the Windows Desktop (unless an Edit control is focused)."""
    if not fg_info:
        return False
    pid = int(fg_info.get("pid") or 0)
    title = str(fg_info.get("title") or "")
    if (pid and pid in get_own_process_pids()) or title == ISLAND_WINDOW_TITLE:
        return True
    cls_name = str(fg_info.get("class_name") or "")
    focus_cls = str(fg_info.get("focus_class") or "")
    return (cls_name in {"Progman", "WorkerW"} or focus_cls == "SysListView32") and focus_cls != "Edit"


def set_clipboard_text(text: str) -> bool:
    """Write Unicode text to the Windows clipboard via Win32 ctypes (CF_UNICODETEXT)."""
    if sys.platform != "win32":
        return False
    from ctypes import wintypes

    user32 = _win32_apis()["user32"]
    kernel32 = _win32_apis()["kernel32"]
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

    encoded = (text + "\x00").encode("utf-16-le")
    for _ in range(3):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return False
    try:
        user32.EmptyClipboard()
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not hmem:
            return False
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            kernel32.GlobalFree(hmem)
            return False
        try:
            ctypes.memmove(ptr, encoded, len(encoded))
        finally:
            kernel32.GlobalUnlock(hmem)
        if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
            kernel32.GlobalFree(hmem)
            return False
        return True
    finally:
        user32.CloseClipboard()


def set_clipboard_image_dib(image_path: str) -> bool:
    """Load an image via Pillow and place CF_DIB bitmap data onto the Windows clipboard."""
    if sys.platform != "win32":
        return False
    from ctypes import wintypes
    import io
    from PIL import Image

    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        buf = io.BytesIO()
        rgb.save(buf, "BMP")
        dib = buf.getvalue()[14:]  # Strip 14-byte BITMAPFILEHEADER to yield CF_DIB.

    user32 = _win32_apis()["user32"]
    kernel32 = _win32_apis()["kernel32"]
    CF_DIB = 8
    GMEM_MOVEABLE = 0x0002

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

    for _ in range(3):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return False
    try:
        user32.EmptyClipboard()
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(dib))
        if not hmem:
            return False
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            kernel32.GlobalFree(hmem)
            return False
        try:
            ctypes.memmove(ptr, dib, len(dib))
        finally:
            kernel32.GlobalUnlock(hmem)
        if not user32.SetClipboardData(CF_DIB, hmem):
            kernel32.GlobalFree(hmem)
            return False
        return True
    finally:
        user32.CloseClipboard()


def get_clipboard_info() -> dict:
    """Return {'format': 'image'|'text'|'empty', 'preview': str} from the Windows clipboard."""
    if sys.platform != "win32":
        return {"format": "empty", "preview": ""}
    from ctypes import wintypes

    user32 = _win32_apis()["user32"]
    kernel32 = _win32_apis()["kernel32"]
    CF_DIB = 8
    CF_UNICODETEXT = 13

    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    if user32.IsClipboardFormatAvailable(CF_DIB):
        return {"format": "image", "preview": "<bitmap image on clipboard>"}
    if user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        if user32.OpenClipboard(None):
            try:
                h = user32.GetClipboardData(CF_UNICODETEXT)
                if h:
                    ptr = kernel32.GlobalLock(h)
                    if ptr:
                        try:
                            text = ctypes.wstring_at(ptr)
                            return {"format": "text", "preview": text[:120], "length": len(text)}
                        finally:
                            kernel32.GlobalUnlock(h)
            finally:
                user32.CloseClipboard()
        return {"format": "text", "preview": ""}
    return {"format": "empty", "preview": ""}


def get_system_power_status() -> dict:
    """Return battery percentage, plugged_in, and charging state via Win32 GetSystemPowerStatus."""
    if sys.platform != "win32":
        return {"battery_percent": None, "plugged_in": None, "charging": None}
    try:
        from ctypes import wintypes

        class SYSTEM_POWER_STATUS(ctypes.Structure):
            _fields_ = [
                ("ACLineStatus", wintypes.BYTE),
                ("BatteryFlag", wintypes.BYTE),
                ("BatteryLifePercent", wintypes.BYTE),
                ("SystemStatusFlag", wintypes.BYTE),
                ("BatteryLifeTime", wintypes.DWORD),
                ("BatteryFullLifeTime", wintypes.DWORD),
            ]

        sps = SYSTEM_POWER_STATUS()
        kernel32 = _win32_apis()["kernel32"]
        kernel32.GetSystemPowerStatus.argtypes = [ctypes.POINTER(SYSTEM_POWER_STATUS)]
        kernel32.GetSystemPowerStatus.restype = wintypes.BOOL
        if kernel32.GetSystemPowerStatus(ctypes.byref(sps)):
            pct = int(sps.BatteryLifePercent) if sps.BatteryLifePercent <= 100 else None
            plugged = True if sps.ACLineStatus == 1 else (False if sps.ACLineStatus == 0 else None)
            charging = bool(sps.BatteryFlag & 8) if sps.BatteryFlag != 255 else None
            return {"battery_percent": pct, "plugged_in": plugged, "charging": charging}
    except Exception:
        pass
    return {"battery_percent": None, "plugged_in": None, "charging": None}


def get_cursor_pos() -> tuple[int, int] | None:
    """Return current cursor (x, y) in physical pixels via Win32 GetCursorPos."""
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    pt = wintypes.POINT()
    if _win32_apis()["user32"].GetCursorPos(ctypes.byref(pt)):
        return (int(pt.x), int(pt.y))
    return None


def send_mouse_move(x: int, y: int) -> bool:
    """Move the mouse cursor via Win32 SendInput across the virtual desktop."""
    if sys.platform != "win32":
        return False
    to_abs, send_mi = _mouse_helper()
    ax, ay = to_abs(x, y)
    return send_mi(ax, ay, 0x0001 | 0x8000 | 0x4000)


def send_mouse_click(x: int, y: int, button: str = "left", clicks: int = 1) -> bool:
    """Perform a hardware-level mouse click via Win32 SendInput so modern/WinUI3/WebGL apps register it."""
    if sys.platform != "win32":
        return False

    to_abs, send_mi = _mouse_helper()
    move_flags = 0x0001 | 0x8000 | 0x4000  # MOVE | ABSOLUTE | VIRTUALDESK
    btn_map = {
        "left": (0x0002, 0x0004),
        "right": (0x0008, 0x0010),
        "middle": (0x0020, 0x0040),
    }
    down_flag, up_flag = btn_map.get(button, btn_map["left"])
    ax, ay = to_abs(x, y)
    if not send_mi(ax, ay, move_flags):
        return False
    time.sleep(0.015)
    for i in range(max(1, clicks)):
        if not send_mi(0, 0, down_flag):
            return False
        time.sleep(0.025)
        if not send_mi(0, 0, up_flag):
            return False
        if i + 1 < clicks:
            time.sleep(0.04)
    return True


def send_mouse_drag(sx: int, sy: int, tx: int, ty: int, button: str = "left") -> bool:
    """Perform a hardware-level mouse drag via Win32 SendInput so canvas apps (Paint, Figma) register it."""
    if sys.platform != "win32":
        return False

    to_abs, send_mi = _mouse_helper()
    move_flags = 0x0001 | 0x8000 | 0x4000  # MOVE | ABSOLUTE | VIRTUALDESK
    down_flag = 0x0008 if button == "right" else 0x0002
    up_flag = 0x0010 if button == "right" else 0x0004

    sax, say_ = to_abs(sx, sy)
    if not send_mi(sax, say_, move_flags):
        return False
    time.sleep(0.025)
    if not send_mi(0, 0, down_flag):
        return False
    time.sleep(0.05)

    steps = 20
    for i in range(1, steps + 1):
        t = i / steps
        ix = round(sx + (tx - sx) * t)
        iy = round(sy + (ty - sy) * t)
        ax, ay = to_abs(ix, iy)
        if not send_mi(ax, ay, move_flags):
            send_mi(0, 0, up_flag)
            return False
        time.sleep(0.01)

    time.sleep(0.04)
    return send_mi(0, 0, up_flag)


def send_unicode_text(text: str) -> bool:
    """Type Unicode or ASCII text near-instantly using Win32 SendInput."""
    if sys.platform != "win32" or not text:
        return False

    _, KEYBDINPUT, _INPUT_UNION, INPUT = _sendinput_types()

    INPUT_KEYBOARD = 1
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004
    VK_RETURN = 0x0D
    VK_TAB = 0x09

    user32 = _win32_apis()["user32"]
    size = ctypes.sizeof(INPUT)

    def flush(batch: list[INPUT]) -> bool:
        for start in range(0, len(batch), 32):
            chunk = batch[start:start + 32]
            arr = (INPUT * len(chunk))(*chunk)
            if user32.SendInput(len(chunk), arr, size) == 0:
                return False
            if start + 32 < len(batch):
                time.sleep(0.002)
        return True

    events: list[INPUT] = []
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    for ch in normalized:
        if ch == "\n":
            events.append(INPUT(type=INPUT_KEYBOARD, _u=_INPUT_UNION(ki=KEYBDINPUT(wVk=VK_RETURN))))
            events.append(INPUT(type=INPUT_KEYBOARD, _u=_INPUT_UNION(ki=KEYBDINPUT(wVk=VK_RETURN, dwFlags=KEYEVENTF_KEYUP))))
            if not flush(events):
                return False
            events.clear()
            time.sleep(0.01)
        elif ch == "\t":
            events.append(INPUT(type=INPUT_KEYBOARD, _u=_INPUT_UNION(ki=KEYBDINPUT(wVk=VK_TAB))))
            events.append(INPUT(type=INPUT_KEYBOARD, _u=_INPUT_UNION(ki=KEYBDINPUT(wVk=VK_TAB, dwFlags=KEYEVENTF_KEYUP))))
            if not flush(events):
                return False
            events.clear()
            time.sleep(0.01)
        else:
            raw = ch.encode("utf-16-le")
            for i in range(0, len(raw), 2):
                code_unit = int.from_bytes(raw[i:i + 2], "little")
                events.append(INPUT(type=INPUT_KEYBOARD, _u=_INPUT_UNION(
                    ki=KEYBDINPUT(wScan=code_unit, dwFlags=KEYEVENTF_UNICODE)
                )))
                events.append(INPUT(type=INPUT_KEYBOARD, _u=_INPUT_UNION(
                    ki=KEYBDINPUT(wScan=code_unit, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
                )))

    return flush(events) if events else True


def _window_title(hwnd: int) -> str:
    user32 = _win32_apis()["user32"]
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value.strip()


def _is_cloaked(hwnd: int) -> bool:
    try:
        dwmapi = _win32_apis()["dwmapi"]
        if dwmapi is None:
            return False
        cloaked = ctypes.c_int(0)
        res = dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        return res == 0 and cloaked.value != 0
    except Exception:
        return False


def get_foreground_window_title() -> str:
    """Return the active window title, or empty string if unavailable."""
    if sys.platform != "win32":
        return ""
    try:
        hwnd = _win32_apis()["user32"].GetForegroundWindow()
        return _window_title(hwnd) if hwnd else ""
    except Exception:
        return ""


def list_open_windows(limit: int = 20) -> list[dict]:
    """Return visible top-level windows with titles and active state."""
    if sys.platform != "win32":
        return []
    apis = _win32_apis()
    user32 = apis["user32"]
    fg = user32.GetForegroundWindow()
    results: list[dict] = []
    WNDENUMPROC = apis["WNDENUMPROC"]

    def callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindow(hwnd, 4):  # GW_OWNER -> skip owned tool windows
            return True
        title = _window_title(hwnd)
        if not title or title in {ISLAND_WINDOW_TITLE, "Program Manager", "Windows Input Experience"}:
            return True
        if _is_cloaked(hwnd):
            return True
        results.append({
            "hwnd": int(hwnd),
            "title": title,
            "active": hwnd == fg,
            "minimized": bool(user32.IsIconic(hwnd)),
        })
        return len(results) < limit

    user32.EnumWindows(WNDENUMPROC(callback), 0)
    return results


def focus_window(query: str) -> str | None:
    """Bring the first open window matching query (case-insensitive) to the foreground."""
    if sys.platform != "win32" or not query.strip():
        return None
    apis = _win32_apis()
    user32 = apis["user32"]
    needle = query.strip().lower()
    windows = list_open_windows(limit=40)
    # Prefer exact-ish or starts-with matches, then substring matches.
    ranked = sorted(
        (w for w in windows if needle in w["title"].lower()),
        key=lambda w: (0 if w["title"].lower() == needle else 1, len(w["title"])),
    )
    if not ranked:
        return None
    target = ranked[0]
    hwnd = target["hwnd"]
    SW_RESTORE = 9
    if target["minimized"]:
        user32.ShowWindow(hwnd, SW_RESTORE)
    # AttachThreadInput workaround ensures SetForegroundWindow succeeds reliably on Windows.
    fg = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)
    cur_tid = apis["kernel32"].GetCurrentThreadId()
    attached = False
    if fg_tid and fg_tid != cur_tid:
        attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        if tgt_tid and tgt_tid != cur_tid:
            user32.SetFocus(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, fg_tid, False)
    return target["title"]


def close_window(query: str) -> str | None:
    """Send WM_CLOSE to the first open window matching query (case-insensitive)."""
    if sys.platform != "win32" or not query.strip():
        return None
    needle = query.strip().lower()
    windows = list_open_windows(limit=40)
    ranked = sorted(
        (w for w in windows if needle in w["title"].lower()),
        key=lambda w: (0 if w["title"].lower() == needle else 1, len(w["title"])),
    )
    if not ranked:
        return None
    target = ranked[0]
    WM_CLOSE = 0x0010
    _win32_apis()["user32"].PostMessageW(target["hwnd"], WM_CLOSE, 0, 0)
    return target["title"]


def maximize_window(query: str = "") -> str | None:
    """Maximize the matching window (or current foreground window if query is empty)."""
    if sys.platform != "win32":
        return None
    user32 = _win32_apis()["user32"]
    SW_MAXIMIZE = 3
    if query.strip():
        matched = focus_window(query)
        if not matched:
            return None
        hwnd = user32.GetForegroundWindow()
        title = matched
    else:
        hwnd = user32.GetForegroundWindow()
        title = _window_title(hwnd) if hwnd else ""
    if not hwnd:
        return None
    user32.ShowWindow(hwnd, SW_MAXIMIZE)
    return title or "active window"


def configure_island_window(
    hwnd: int, width: int, height: int, radius: int, exclude_capture: bool = True
) -> None:
    """Style the Dynamic Island window: no-activate topmost pill, excluded from screen capture."""
    if sys.platform != "win32" or not hwnd:
        return
    apis = _win32_apis()
    user32 = apis["user32"]
    gdi32 = apis["gdi32"]
    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_TOPMOST = 0x00000008
    WS_EX_NOACTIVATE = 0x08000000
    try:
        ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE)
    except Exception:
        pass
    if exclude_capture:
        try:
            WDA_EXCLUDEFROMCAPTURE = 0x00000011
            user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
        except Exception:
            pass
    try:
        rgn = gdi32.CreateRoundRectRgn(0, 0, width + 1, height + 1, radius, radius)
        if rgn:
            if not user32.SetWindowRgn(hwnd, rgn, True):
                gdi32.DeleteObject(rgn)
    except Exception:
        pass


def update_island_region(hwnd: int, width: int, height: int, radius: int) -> None:
    """Update the rounded pill region when the Dynamic Island resizes."""
    if sys.platform != "win32" or not hwnd:
        return
    apis = _win32_apis()
    user32 = apis["user32"]
    gdi32 = apis["gdi32"]
    try:
        rgn = gdi32.CreateRoundRectRgn(0, 0, width + 1, height + 1, radius, radius)
        if rgn:
            if not user32.SetWindowRgn(hwnd, rgn, True):
                gdi32.DeleteObject(rgn)
    except Exception:
        pass


def _build_app_index() -> list[tuple[str, str, str]]:
    entries: list[tuple[str, str, str]] = []
    if sys.platform != "win32":
        return entries
    # 1. Start Menu .lnk shortcuts (fast, covers Win32 desktop apps)
    for root_var in ("APPDATA", "PROGRAMDATA"):
        base = os.environ.get(root_var, "")
        if not base:
            continue
        menu = os.path.join(base, "Microsoft", "Windows", "Start Menu", "Programs")
        if not os.path.isdir(menu):
            continue
        for dirpath, _, files in os.walk(menu):
            for fn in files:
                if fn.lower().endswith(".lnk"):
                    stem = fn[:-4].strip()
                    entries.append((stem.lower(), "lnk", os.path.join(dirpath, fn)))
    # 2. Windows StartApps (covers Store/MSIX apps like Claude, Phone Link, WhatsApp)
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if out.returncode == 0 and out.stdout.strip():
            data = json.loads(out.stdout)
            if isinstance(data, dict):
                data = [data]
            for item in data:
                name = str(item.get("Name", "")).strip()
                app_id = str(item.get("AppID", "")).strip()
                if name and app_id:
                    entries.append((name.lower(), "appid", app_id))
    except Exception:
        pass
    return entries


def warm_app_index() -> None:
    """Populate the installed Start Menu / Store app cache in the background."""
    if sys.platform != "win32":
        return

    def _run() -> None:
        global _APP_INDEX
        idx = _build_app_index()
        with _APP_INDEX_LOCK:
            _APP_INDEX = idx

    threading.Thread(target=_run, name="windows-wind-app-index", daemon=True).start()


def _get_app_index() -> list[tuple[str, str, str]]:
    global _APP_INDEX
    with _APP_INDEX_LOCK:
        if _APP_INDEX is not None:
            return _APP_INDEX
    idx = _build_app_index()
    with _APP_INDEX_LOCK:
        if _APP_INDEX is None:
            _APP_INDEX = idx
        return _APP_INDEX


def launch_app(name: str) -> tuple[bool, str]:
    """Launch a Windows app by executable name, Start Menu shortcut, or Store AppID."""
    if sys.platform != "win32":
        return False, "open_app only works on Windows"
    try:
        os.startfile(name)
        return True, name
    except OSError:
        pass

    needle = name.strip().lower().removesuffix(".exe")
    if not needle:
        return False, f"app {name!r} not found"

    idx = _get_app_index()
    matches = [e for e in idx if needle == e[0]] or [
        e for e in idx if e[0].startswith(needle)
    ] or [e for e in idx if needle in e[0]]
    # Prefer AppID or shorter exact-looking names
    matches.sort(key=lambda e: (0 if e[1] == "appid" else 1, len(e[0])))
    if not matches:
        return False, f"could not find installed app matching {name!r}"

    matched_name, kind, target = matches[0]
    try:
        if kind == "lnk":
            os.startfile(target)
        else:
            subprocess.Popen(
                ["explorer.exe", f"shell:AppsFolder\\{target}"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        return True, matched_name
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


_UIA_CONTROL_TYPES = {
    50000: "Button",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50007: "ListItem",
    50011: "MenuItem",
    50013: "RadioButton",
    50019: "TabItem",
    50024: "TreeItem",
    50029: "DataItem",
    50031: "SplitButton",
}

_MAX_UIA_SCAN = 450


@lru_cache(maxsize=1)
def _uia_ctx():
    """Build and cache Windows UIA ctypes structures, GUIDs, and COM vtable prototypes once."""
    import uuid
    from ctypes import wintypes

    ole32 = ctypes.WinDLL("ole32")
    oleaut32 = ctypes.WinDLL("oleaut32")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.HRESULT
    ole32.CoCreateInstance.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.HRESULT
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
    oleaut32.SysFreeString.restype = None

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_str(cls, s: str) -> "GUID":
            u = uuid.UUID(s)
            g = cls()
            g.Data1, g.Data2, g.Data3 = u.time_low, u.time_mid, u.time_hi_version
            g.Data4 = (ctypes.c_ubyte * 8)(*u.bytes[8:])
            return g

    class VARIANT(ctypes.Structure):
        class _U(ctypes.Union):
            _fields_ = [
                ("lVal", ctypes.c_long),
                ("boolVal", ctypes.c_short),
                ("bstrVal", ctypes.c_void_p),
                ("padding", ctypes.c_ubyte * 16),
            ]

        _fields_ = [
            ("vt", ctypes.c_ushort),
            ("r1", ctypes.c_ushort),
            ("r2", ctypes.c_ushort),
            ("r3", ctypes.c_ushort),
            ("u", _U),
        ]

    PPVOID = ctypes.POINTER(ctypes.c_void_p)
    PPPVOID = ctypes.POINTER(PPVOID)
    P_VOID = ctypes.POINTER(ctypes.c_void_p)
    P_INT = ctypes.POINTER(ctypes.c_int)
    P_BOOL = ctypes.POINTER(wintypes.BOOL)
    P_RECT = ctypes.POINTER(wintypes.RECT)

    return {
        "wintypes": wintypes,
        "ole32": ole32,
        "oleaut32": oleaut32,
        "VARIANT": VARIANT,
        "PPPVOID": PPPVOID,
        "clsid": GUID.from_str("{FF48DBA4-60EF-4201-AA87-54103EEF594E}"),
        "iid": GUID.from_str("{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}"),
        "Release": ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p),
        "ElFromHandle": ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, wintypes.HWND, P_VOID),
        "CreateCacheReq": ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, P_VOID),
        "CreateTrueCond": ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, P_VOID),
        "CreatePropCond": ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_int, VARIANT, P_VOID),
        "CreateAndCond": ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, P_VOID),
        "CreateOrCondArr": ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, P_VOID, ctypes.c_int, P_VOID),
        "CacheAddProp": ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_int),
        "CachePutMode": ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_int),
        "FindAll": ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, P_VOID),
        "FindAllCache": ctypes.WINFUNCTYPE(
            ctypes.HRESULT, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, P_VOID
        ),
        "ArrLen": ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, P_INT),
        "ArrGet": ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_int, P_VOID),
        "GetInt": ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, P_INT),
        "GetBstr": ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, P_VOID),
        "GetBool": ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, P_BOOL),
        "GetRect": ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, P_RECT),
    }


def get_ui_elements(
    screen_rect: tuple[int, int, int, int],
    max_items: int = 60,
    max_scan: int = 400,
    query: str = "",
    include_chrome: bool = False,
) -> list[dict]:
    """Return interactive UI elements in the active window on the 0-1000 grid."""
    if sys.platform != "win32":
        return []
    hwnd = _win32_apis()["user32"].GetForegroundWindow()
    if not hwnd:
        return []

    ctx = _uia_ctx()
    wintypes = ctx["wintypes"]
    ole32 = ctx["ole32"]
    oleaut32 = ctx["oleaut32"]
    VARIANT = ctx["VARIANT"]
    PPPVOID = ctx["PPPVOID"]
    fn_release = ctx["Release"]
    fn_get_int = ctx["GetInt"]
    fn_get_bstr = ctx["GetBstr"]
    fn_get_bool = ctx["GetBool"]
    fn_get_rect = ctx["GetRect"]
    fn_arr_get = ctx["ArrGet"]

    def release(ptr: ctypes.c_void_p | None) -> None:
        if ptr and getattr(ptr, "value", None):
            try:
                vt = ctypes.cast(ptr, PPPVOID).contents
                fn_release(vt[2])(ptr)
            except Exception:
                pass

    item_cap = max(1, int(max_items))
    scan_cap = min(max(1, int(max_scan)), _MAX_UIA_SCAN)

    coinit_hr = ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    uia = ctypes.c_void_p()
    root_el = ctypes.c_void_p()
    creq = ctypes.c_void_p()
    arr = ctypes.c_void_p()
    to_release: list[ctypes.c_void_p] = []
    results: list[dict] = []
    needle = query.strip().lower()
    try:
        hr = ole32.CoCreateInstance(
            ctypes.byref(ctx["clsid"]),
            None,
            1,
            ctypes.byref(ctx["iid"]),
            ctypes.byref(uia),
        )
        if hr != 0 or not uia.value:
            return []
        uia_vt = ctypes.cast(uia, PPPVOID).contents
        if ctx["ElFromHandle"](uia_vt[6])(uia, hwnd, ctypes.byref(root_el)) != 0 or not root_el.value:
            return []

        # Filter in C++ for interactive control types, enabled, and onscreen elements.
        fn_prop_cond = ctx["CreatePropCond"]
        prop_conds: list[ctypes.c_void_p] = []
        for ct in _UIA_CONTROL_TYPES:
            v = VARIANT()
            v.vt = 3  # VT_I4
            v.u.lVal = ct
            pc = ctypes.c_void_p()
            if fn_prop_cond(uia_vt[23])(uia, 30003, v, ctypes.byref(pc)) == 0 and pc.value:
                prop_conds.append(pc)
                to_release.append(pc)

        or_cond = ctypes.c_void_p()
        if prop_conds:
            raw_arr = (ctypes.c_void_p * len(prop_conds))(*(p.value for p in prop_conds))
            if ctx["CreateOrCondArr"](uia_vt[30])(uia, raw_arr, len(prop_conds), ctypes.byref(or_cond)) == 0 and or_cond.value:
                to_release.append(or_cond)
            else:
                or_cond = ctypes.c_void_p()

        cond = or_cond
        pre_filtered = False
        if cond.value:
            v_true = VARIANT()
            v_true.vt = 11  # VT_BOOL
            v_true.u.boolVal = -1
            v_false = VARIANT()
            v_false.vt = 11
            v_false.u.boolVal = 0
            pc_en = ctypes.c_void_p()
            pc_off = ctypes.c_void_p()
            and_vis = ctypes.c_void_p()
            and_all = ctypes.c_void_p()
            fn_and_cond = ctx["CreateAndCond"]
            if (
                fn_prop_cond(uia_vt[23])(uia, 30010, v_true, ctypes.byref(pc_en)) == 0 and pc_en.value
                and fn_prop_cond(uia_vt[23])(uia, 30022, v_false, ctypes.byref(pc_off)) == 0 and pc_off.value
            ):
                to_release.extend((pc_en, pc_off))
                if fn_and_cond(uia_vt[25])(uia, pc_en, pc_off, ctypes.byref(and_vis)) == 0 and and_vis.value:
                    to_release.append(and_vis)
                    if fn_and_cond(uia_vt[25])(uia, or_cond, and_vis, ctypes.byref(and_all)) == 0 and and_all.value:
                        to_release.append(and_all)
                        cond = and_all
                        pre_filtered = True
            else:
                if pc_en.value:
                    to_release.append(pc_en)
                if pc_off.value:
                    to_release.append(pc_off)

        if not cond.value:
            true_cond = ctypes.c_void_p()
            if ctx["CreateTrueCond"](uia_vt[21])(uia, ctypes.byref(true_cond)) != 0 or not true_cond.value:
                return []
            to_release.append(true_cond)
            cond = true_cond

        # Build a UIA CacheRequest so ControlType, Name, and BoundingRectangle arrive in one pass.
        root_vt = ctypes.cast(root_el, PPPVOID).contents
        use_cache = False
        if ctx["CreateCacheReq"](uia_vt[20])(uia, ctypes.byref(creq)) == 0 and creq.value:
            creq_vt = ctypes.cast(creq, PPPVOID).contents
            ctx["CachePutMode"](creq_vt[11])(creq, 0)  # AutomationElementMode_None
            fn_add_prop = ctx["CacheAddProp"]
            props = (30003, 30005, 30001) if pre_filtered else (30003, 30005, 30010, 30022, 30001)
            for pid in props:
                fn_add_prop(creq_vt[3])(creq, pid)
            # TreeScope_Descendants = 4
            if ctx["FindAllCache"](root_vt[8])(root_el, 4, cond, creq, ctypes.byref(arr)) == 0 and arr.value:
                use_cache = True
            else:
                if arr.value:
                    release(arr)
                arr = ctypes.c_void_p()

        if not use_cache:
            if ctx["FindAll"](root_vt[6])(root_el, 4, cond, ctypes.byref(arr)) != 0 or not arr.value:
                return []

        arr_vt = ctypes.cast(arr, PPPVOID).contents
        length = ctypes.c_int(0)
        ctx["ArrLen"](arr_vt[3])(arr, ctypes.byref(length))
        left, top, sw, sh = screen_rect
        sw = max(1, sw - 1)
        sh = max(1, sh - 1)
        seen: set[tuple[str, int, int]] = set()

        ctype_idx = 53 if use_cache else 21
        name_idx = 55 if use_cache else 23
        en_idx = 60 if use_cache else 28
        off_idx = 70 if use_cache else 38
        rect_idx = 75 if use_cache else 43
        arr_get_fn = fn_arr_get(arr_vt[4])

        for i in range(min(length.value, scan_cap)):
            el = ctypes.c_void_p()
            if arr_get_fn(arr, i, ctypes.byref(el)) != 0 or not el.value:
                continue
            try:
                el_vt = ctypes.cast(el, PPPVOID).contents
                ctype = ctypes.c_int(0)
                if fn_get_int(el_vt[ctype_idx])(el, ctypes.byref(ctype)) != 0:
                    continue
                kind = _UIA_CONTROL_TYPES.get(ctype.value)
                if not kind:
                    continue
                bstr_ptr = ctypes.c_void_p()
                if fn_get_bstr(el_vt[name_idx])(el, ctypes.byref(bstr_ptr)) != 0 or not bstr_ptr.value:
                    continue
                try:
                    name = (ctypes.wstring_at(bstr_ptr.value) or "").strip()
                finally:
                    oleaut32.SysFreeString(bstr_ptr)
                if not name:
                    continue
                if needle and needle not in name.lower():
                    continue
                is_enabled = True
                if not pre_filtered:
                    enabled = wintypes.BOOL(1)
                    if fn_get_bool(el_vt[en_idx])(el, ctypes.byref(enabled)) == 0 and not enabled.value:
                        continue
                    is_enabled = bool(enabled.value)
                    offscreen = wintypes.BOOL(0)
                    if fn_get_bool(el_vt[off_idx])(el, ctypes.byref(offscreen)) == 0 and offscreen.value:
                        continue
                rect = wintypes.RECT()
                if fn_get_rect(el_vt[rect_idx])(el, ctypes.byref(rect)) != 0:
                    continue
                rw = rect.right - rect.left
                rh = rect.bottom - rect.top
                if rw <= 2 or rh <= 2:
                    continue
                cx = (rect.left + rect.right) / 2.0
                cy = (rect.top + rect.bottom) / 2.0
                if cx < left or cy < top or cx > left + sw or cy > top + sh:
                    continue
                gx = round(((cx - left) / sw) * 1000)
                gy = round(((cy - top) / sh) * 1000)
                gw = round((rw / sw) * 1000)
                gh = round((rh / sh) * 1000)
                if (
                    not include_chrome
                    and needle in {"close", "x"}
                    and (kind == "TitleBar" or (name.lower() in {"close", "close window", "x"} and gy <= 65 and gx >= 900))
                ):
                    continue
                rx1 = max(0, min(1000, round(((rect.left - left) / sw) * 1000)))
                ry1 = max(0, min(1000, round(((rect.top - top) / sh) * 1000)))
                rx2 = max(rx1, min(1000, round(((rect.right - left) / sw) * 1000)))
                ry2 = max(ry1, min(1000, round(((rect.bottom - top) / sh) * 1000)))
                key = (name[:40], gx // 5, gy // 5)
                if key in seen:
                    continue
                seen.add(key)
                item = {
                    "name": name[:100],
                    "type": kind,
                    "control_type": kind,
                    "x": gx,
                    "y": gy,
                    "w": gw,
                    "h": gh,
                    "rect": [rx1, ry1, rx2, ry2],
                    "center": [gx, gy],
                    "enabled": is_enabled,
                }
                if kind == "SplitButton" or (
                    gw >= 12 and any(tok in name.lower() for tok in ("color", "dropdown", "more"))
                ):
                    item["dropdown_arrow"] = [min(1000, gx + max(1, gw // 2 - 4)), gy]
                results.append(item)
                if len(results) >= item_cap:
                    break
            finally:
                try:
                    el_vt = ctypes.cast(el, PPPVOID).contents
                    fn_release(el_vt[2])(el)
                except Exception:
                    pass
    except Exception:
        pass
    finally:
        release(arr)
        release(creq)
        for obj in reversed(to_release):
            release(obj)
        release(root_el)
        release(uia)
        if coinit_hr in (0, 1):
            ole32.CoUninitialize()
    results.sort(key=lambda e: (e["y"] // 18, e["x"]))
    for idx, item in enumerate(results, 1):
        item["id"] = idx
    return results


def WinDLL_user32():
    """A private user32 with the few signatures the overlay needs."""
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_uint]

    def cursor_pos():
        point = wintypes.POINT()
        return (point.x, point.y) if user32.GetCursorPos(ctypes.byref(point)) else None

    user32.cursor_pos = cursor_pos
    return user32


def get_cursor_position() -> tuple[int, int] | None:
    return WinDLL_user32().cursor_pos() if sys.platform == "win32" else None


def invoke_at(x: int, y: int, name: str) -> bool:
    """Press the control at a screen point through UI Automation, without moving the mouse.

    Only acts when the control found there carries the expected name. Returns False
    when the app offers no way to do this, so the caller can use a real click.
    """
    if sys.platform != "win32" or not name.strip():
        return False
    from ctypes import wintypes

    ctx = _uia_ctx()
    ole32, PPPVOID = ctx["ole32"], ctx["PPPVOID"]
    method = ctypes.WINFUNCTYPE
    ptr_out = ctypes.POINTER(ctypes.c_void_p)

    def vtable(obj):
        return ctypes.cast(obj, PPPVOID).contents

    def release(obj):
        if obj.value:
            ctx["Release"](vtable(obj)[2])(obj)

    ole32.CoInitializeEx(None, 2)
    uia, element = ctypes.c_void_p(), ctypes.c_void_p()
    try:
        if ole32.CoCreateInstance(
            ctypes.byref(ctx["clsid"]), None, 1, ctypes.byref(ctx["iid"]), ctypes.byref(uia)
        ) or not uia.value:
            return False
        from_point = method(ctypes.HRESULT, ctypes.c_void_p, wintypes.POINT, ptr_out)(vtable(uia)[7])
        from_point(uia, wintypes.POINT(x, y), ctypes.byref(element))
        if not element.value:
            return False
        bstr = ctypes.c_void_p()
        get_name = ctx["GetBstr"](vtable(element)[23])
        get_name(element, ctypes.byref(bstr))
        found = (ctypes.wstring_at(bstr.value) if bstr.value else "").strip()
        if bstr.value:
            ctx["oleaut32"].SysFreeString(bstr)
        if found.lower() != name.strip().lower():
            return False
        get_pattern = method(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_int, ptr_out)(vtable(element)[16])
        kind = ctypes.c_int(0)
        ctx["GetInt"](vtable(element)[21])(element, ctypes.byref(kind))
        for pattern_id in (10000, 10010, 10015):  # Invoke, SelectionItem, Toggle
            pattern = ctypes.c_void_p()
            get_pattern(element, pattern_id, ctypes.byref(pattern))
            if pattern.value:
                try:
                    if pattern_id == 10010 and kind.value not in (50013, 50019):  # select only radios and tabs;
                        continue  # rows and results need a real click to open
                    try:
                        method(ctypes.HRESULT, ctypes.c_void_p)(vtable(pattern)[3])(pattern)
                    except OSError:
                        pass  # it may still have run (a dialog can time the call out)
                    return True
                finally:
                    release(pattern)
        return False
    except OSError:
        return False
    finally:
        release(element)
        release(uia)
        ole32.CoUninitialize()


_NOT_FOR_TEXT = {50000: "button", 50002: "check box", 50005: "link", 50013: "radio button", 50031: "split button"}


def focused_non_text_control() -> str | None:
    """Describe the focused control if it is one that cannot take typed text, else None."""
    if sys.platform != "win32":
        return None
    ctx = _uia_ctx()
    ole32, PPPVOID = ctx["ole32"], ctx["PPPVOID"]
    ptr_out = ctypes.POINTER(ctypes.c_void_p)

    def vtable(obj):
        return ctypes.cast(obj, PPPVOID).contents

    ole32.CoInitializeEx(None, 2)
    uia, element = ctypes.c_void_p(), ctypes.c_void_p()
    try:
        if ole32.CoCreateInstance(
            ctypes.byref(ctx["clsid"]), None, 1, ctypes.byref(ctx["iid"]), ctypes.byref(uia)
        ) or not uia.value:
            return None
        ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ptr_out)(vtable(uia)[8])(uia, ctypes.byref(element))
        if not element.value:
            return None
        kind = ctypes.c_int(0)
        ctx["GetInt"](vtable(element)[21])(element, ctypes.byref(kind))
        if kind.value not in _NOT_FOR_TEXT:
            return None
        bstr = ctypes.c_void_p()
        ctx["GetBstr"](vtable(element)[23])(element, ctypes.byref(bstr))
        name = ctypes.wstring_at(bstr.value) if bstr.value else ""
        if bstr.value:
            ctx["oleaut32"].SysFreeString(bstr)
        return f"the {name!r} {_NOT_FOR_TEXT[kind.value]}"
    except OSError:
        return None
    finally:
        for obj in (element, uia):
            if obj.value:
                ctx["Release"](vtable(obj)[2])(obj)
        ole32.CoUninitialize()


UIA_EDIT = 50004


def text_control(point: tuple[int, int] | None = None) -> tuple[int, str | None] | None:
    """(control type, current text) of the control at `point`, or of the focused one if no point."""
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    ctx = _uia_ctx()
    ole32, PPPVOID = ctx["ole32"], ctx["PPPVOID"]
    ptr_out = ctypes.POINTER(ctypes.c_void_p)

    def vtable(obj):
        return ctypes.cast(obj, PPPVOID).contents

    ole32.CoInitializeEx(None, 2)
    uia, element, pattern = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    try:
        if ole32.CoCreateInstance(
            ctypes.byref(ctx["clsid"]), None, 1, ctypes.byref(ctx["iid"]), ctypes.byref(uia)
        ) or not uia.value:
            return None
        if point is None:
            ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ptr_out)(vtable(uia)[8])(uia, ctypes.byref(element))
        else:
            ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, wintypes.POINT, ptr_out)(vtable(uia)[7])(
                uia, wintypes.POINT(*point), ctypes.byref(element)
            )
        if not element.value:
            return None
        kind = ctypes.c_int(0)
        ctx["GetInt"](vtable(element)[21])(element, ctypes.byref(kind))
        value = None
        ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_int, ptr_out)(vtable(element)[16])(
            element, 10002, ctypes.byref(pattern)  # ValuePattern
        )
        if pattern.value:
            bstr = ctypes.c_void_p()
            ctx["GetBstr"](vtable(pattern)[4])(pattern, ctypes.byref(bstr))
            value = ctypes.wstring_at(bstr.value) if bstr.value else ""
            if bstr.value:
                ctx["oleaut32"].SysFreeString(bstr)
        return kind.value, value
    except OSError:
        return None
    finally:
        for obj in (pattern, element, uia):
            if obj.value:
                ctx["Release"](vtable(obj)[2])(obj)
        ole32.CoUninitialize()


def focus_is_at(point: tuple[int, int]) -> bool:
    """Is the focused control the very one under `point`?"""
    if sys.platform != "win32":
        return True
    from ctypes import wintypes

    ctx = _uia_ctx()
    ole32, PPPVOID = ctx["ole32"], ctx["PPPVOID"]
    ptr_out = ctypes.POINTER(ctypes.c_void_p)

    def vtable(obj):
        return ctypes.cast(obj, PPPVOID).contents

    ole32.CoInitializeEx(None, 2)
    uia, there, focused = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    try:
        if ole32.CoCreateInstance(
            ctypes.byref(ctx["clsid"]), None, 1, ctypes.byref(ctx["iid"]), ctypes.byref(uia)
        ) or not uia.value:
            return False
        ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, wintypes.POINT, ptr_out)(vtable(uia)[7])(
            uia, wintypes.POINT(*point), ctypes.byref(there)
        )
        ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ptr_out)(vtable(uia)[8])(uia, ctypes.byref(focused))
        if not there.value or not focused.value:
            return False
        same = ctypes.c_int(0)
        ctypes.WINFUNCTYPE(
            ctypes.HRESULT, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
        )(vtable(uia)[3])(uia, there, focused, ctypes.byref(same))  # CompareElements
        return bool(same.value)
    except OSError:
        return False
    finally:
        for obj in (there, focused, uia):
            if obj.value:
                ctx["Release"](vtable(obj)[2])(obj)
        ole32.CoUninitialize()


@contextlib.contextmanager
def click_through_island(x: int, y: int):
    """Let a click pass through Wind's own bar if the target is underneath it."""
    hwnd = style = None
    if sys.platform == "win32":
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32")
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        hwnd = user32.FindWindowW(None, ISLAND_WINDOW_TITLE)
        rect = wintypes.RECT()
        if hwnd and user32.GetWindowRect(hwnd, ctypes.byref(rect)) and (
            rect.left <= x < rect.right and rect.top <= y < rect.bottom
        ):
            style = user32.GetWindowLongW(hwnd, -20)
            user32.SetWindowLongW(hwnd, -20, style | 0x00080000 | 0x00000020)
    try:
        yield
    finally:
        if style is not None:
            time.sleep(0.05)
            user32.SetWindowLongW(hwnd, -20, style)
