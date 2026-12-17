"""Windows-only helpers. Each is a safe no-op off Windows so tests run on any OS."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import threading
import time

ISLAND_WINDOW_TITLE = "windows-wind-island"

_APP_INDEX_LOCK = threading.Lock()
_APP_INDEX: list[tuple[str, str, str]] | None = None  # (name_lower, kind: 'lnk'|'appid', target)


def enable_dpi_awareness() -> None:
    """Make screen capture and mouse clicks use the same physical pixels."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def key_down(vk: int) -> bool:
    if sys.platform != "win32":
        return False
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)


def send_unicode_text(text: str) -> bool:
    """Type Unicode or ASCII text near-instantly using Win32 SendInput."""
    if sys.platform != "win32" or not text:
        return False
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

    INPUT_KEYBOARD = 1
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004
    VK_RETURN = 0x0D
    VK_TAB = 0x09

    user32 = ctypes.windll.user32
    size = ctypes.sizeof(INPUT)

    def flush(batch: list[INPUT]) -> bool:
        for start in range(0, len(batch), 128):
            chunk = batch[start:start + 128]
            arr = (INPUT * len(chunk))(*chunk)
            if user32.SendInput(len(chunk), arr, size) == 0:
                return False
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
    user32 = ctypes.windll.user32
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value.strip()


def _is_cloaked(hwnd: int) -> bool:
    try:
        dwmapi = ctypes.windll.dwmapi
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
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        return _window_title(hwnd) if hwnd else ""
    except Exception:
        return ""


def list_open_windows(limit: int = 20) -> list[dict]:
    """Return visible top-level windows with titles and active state."""
    if sys.platform != "win32":
        return []
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    fg = user32.GetForegroundWindow()
    results: list[dict] = []

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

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
    user32 = ctypes.windll.user32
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
    cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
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
    ctypes.windll.user32.PostMessageW(ctypes.c_void_p(target["hwnd"]), WM_CLOSE, 0, 0)
    return target["title"]


def maximize_window(query: str = "") -> str | None:
    """Maximize the matching window (or current foreground window if query is empty)."""
    if sys.platform != "win32":
        return None
    user32 = ctypes.windll.user32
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
    user32.ShowWindow(ctypes.c_void_p(hwnd), SW_MAXIMIZE)
    return title or "active window"


def configure_island_window(
    hwnd: int, width: int, height: int, radius: int, exclude_capture: bool = True
) -> None:
    """Style the Dynamic Island window: no-activate topmost pill, excluded from screen capture."""
    if sys.platform != "win32" or not hwnd:
        return
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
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
    try:
        rgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, width + 1, height + 1, radius, radius)
        if rgn:
            if not ctypes.windll.user32.SetWindowRgn(hwnd, rgn, True):
                ctypes.windll.gdi32.DeleteObject(rgn)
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
}


def get_ui_elements(
    screen_rect: tuple[int, int, int, int],
    max_items: int = 60,
    max_scan: int = 800,
    query: str = "",
) -> list[dict]:
    """Return interactive UI elements in the active window on the 0-1000 grid."""
    if sys.platform != "win32":
        return []
    import uuid
    from ctypes import wintypes

    ole32 = ctypes.OleDLL("ole32")
    oleaut32 = ctypes.WinDLL("oleaut32")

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

    def vcall(ptr: ctypes.c_void_p, idx: int, restype, *argtypes_and_args):
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        argtypes = [a for a, _ in argtypes_and_args]
        args = [v for _, v in argtypes_and_args]
        return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[idx])(ptr, *args)

    def release(ptr: ctypes.c_void_p | None) -> None:
        if ptr and getattr(ptr, "value", None):
            try:
                vcall(ptr, 2, ctypes.c_ulong)
            except Exception:
                pass

    coinit_hr = ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    uia = ctypes.c_void_p()
    root_el = ctypes.c_void_p()
    cond = ctypes.c_void_p()
    prop_conds: list[ctypes.c_void_p] = []
    arr = ctypes.c_void_p()
    results: list[dict] = []
    needle = query.strip().lower()
    try:
        hr = ole32.CoCreateInstance(
            ctypes.byref(GUID.from_str("{FF48DBA4-60EF-4201-AA87-54103EEF594E}")),
            None,
            1,
            ctypes.byref(GUID.from_str("{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}")),
            ctypes.byref(uia),
        )
        if hr != 0 or not uia.value:
            return []
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            return []
        if vcall(uia, 6, ctypes.HRESULT, (wintypes.HWND, hwnd), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(root_el))) != 0 or not root_el.value:
            return []
        # Filter in C++ for only interactive control types (avoids thousands of Pane/Text nodes).
        for ct in _UIA_CONTROL_TYPES:
            v = VARIANT()
            v.vt = 3  # VT_I4
            v.u.lVal = ct
            pc = ctypes.c_void_p()
            if vcall(uia, 23, ctypes.HRESULT, (ctypes.c_int, 30003), (VARIANT, v), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(pc))) == 0 and pc.value:
                prop_conds.append(pc)
        if prop_conds:
            raw_arr = (ctypes.c_void_p * len(prop_conds))(*(p.value for p in prop_conds))
            if vcall(uia, 30, ctypes.HRESULT, (ctypes.POINTER(ctypes.c_void_p), raw_arr), (ctypes.c_int, len(prop_conds)), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(cond))) != 0:
                cond = ctypes.c_void_p()
        if not cond.value:
            if vcall(uia, 21, ctypes.HRESULT, (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(cond))) != 0 or not cond.value:
                return []
        # TreeScope_Descendants = 4
        if vcall(root_el, 6, ctypes.HRESULT, (ctypes.c_int, 4), (ctypes.c_void_p, cond), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(arr))) != 0 or not arr.value:
            return []

        length = ctypes.c_int(0)
        vcall(arr, 3, ctypes.HRESULT, (ctypes.POINTER(ctypes.c_int), ctypes.byref(length)))
        left, top, sw, sh = screen_rect
        sw = max(1, sw - 1)
        sh = max(1, sh - 1)
        seen: set[tuple[str, int, int]] = set()

        for i in range(min(length.value, max_scan)):
            el = ctypes.c_void_p()
            if vcall(arr, 4, ctypes.HRESULT, (ctypes.c_int, i), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(el))) != 0 or not el.value:
                continue
            try:
                ctype = ctypes.c_int(0)
                if vcall(el, 21, ctypes.HRESULT, (ctypes.POINTER(ctypes.c_int), ctypes.byref(ctype))) != 0:
                    continue
                kind = _UIA_CONTROL_TYPES.get(ctype.value)
                if not kind:
                    continue
                bstr_ptr = ctypes.c_void_p()
                if vcall(el, 23, ctypes.HRESULT, (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(bstr_ptr))) != 0 or not bstr_ptr.value:
                    continue
                try:
                    name = (ctypes.wstring_at(bstr_ptr.value) or "").strip()
                finally:
                    oleaut32.SysFreeString(bstr_ptr)
                if not name:
                    continue
                if needle and needle not in name.lower():
                    continue
                enabled = wintypes.BOOL(1)
                if vcall(el, 28, ctypes.HRESULT, (ctypes.POINTER(wintypes.BOOL), ctypes.byref(enabled))) == 0 and not enabled.value:
                    continue
                offscreen = wintypes.BOOL(0)
                if vcall(el, 38, ctypes.HRESULT, (ctypes.POINTER(wintypes.BOOL), ctypes.byref(offscreen))) == 0 and offscreen.value:
                    continue
                rect = wintypes.RECT()
                if vcall(el, 43, ctypes.HRESULT, (ctypes.POINTER(wintypes.RECT), ctypes.byref(rect))) != 0:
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
                key = (name[:40], gx // 5, gy // 5)
                if key in seen:
                    continue
                seen.add(key)
                results.append({"name": name[:100], "type": kind, "x": gx, "y": gy, "w": gw, "h": gh})
                if len(results) >= max_items:
                    break
            finally:
                release(el)
    except Exception:
        pass
    finally:
        release(arr)
        release(cond)
        for pc in prop_conds:
            release(pc)
        release(root_el)
        release(uia)
        if coinit_hr in (0, 1):
            ole32.CoUninitialize()
    results.sort(key=lambda e: (e["y"] // 18, e["x"]))
    return results
