"""Lightweight click-through transparent tkinter HUD with persistent Dynamic Island + bounding boxes."""

from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from dataclasses import dataclass

TRANSPARENT_KEY = "#010203"

STATE_THEMES = {
    "connecting": ("#64748B", "Connecting"),
    "ready": ("#22D3EE", "Skydive"),
    "listening": ("#22D3EE", "Listening"),
    "thinking": ("#A78BFA", "Thinking"),
    "speaking": ("#38BDF8", "Speaking"),
    "acting": ("#F59E0B", "Acting"),
    "confirm": ("#F59E0B", "Confirm"),
    "interrupted": ("#F59E0B", "Interrupted"),
}


@dataclass
class AnnotationBox:
    x: int
    y: int
    width: int
    height: int
    label: str
    color: str
    expires_at: float


def _round_rect(canvas, x1: float, y1: float, x2: float, y2: float, r: float, **kwargs):
    r = min(r, max(1.0, (x2 - x1) / 2.0), max(1.0, (y2 - y1) / 2.0))
    pts = [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1, x2, y1 + r,
        x2, y2 - r,
        x2, y2, x2 - r, y2,
        x1 + r, y2,
        x1, y2, x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]
    return canvas.create_polygon(pts, smooth=True, **kwargs)


class OverlayHUD:
    """Transparent click-through overlay with a persistent top-center Dynamic Island pill."""

    COMPACT_W = 236
    COMPACT_H = 38
    EXPANDED_W = 416
    EXPANDED_H = 70

    def __init__(self, screen_rect: tuple[int, int, int, int], enabled: bool = True) -> None:
        self.left, self.top, self.width, self.height = screen_rect
        self.enabled = enabled
        self._lock = threading.Lock()
        self._boxes: list[AnnotationBox] = []
        self._state = "connecting"
        self._subtitle = ""
        self._subtitle_until = 0.0
        self._level = 0.0
        self._cur_w = float(self.COMPACT_W)
        self._cur_h = float(self.COMPACT_H)
        self._bars = [0.15] * 7
        self._tick = 0
        self._stop_event = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not self.enabled or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run_tk, name="skydive-overlay-hud", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.2)

    def set_island_state(self, state: str, subtitle: str = "", duration: float = 4.0) -> None:
        """Update the persistent top-center Dynamic Island state and optional subtitle."""
        if not self.enabled:
            return
        now = time.monotonic()
        with self._lock:
            self._state = state
            if subtitle:
                self._subtitle = " ".join(subtitle.split())
                self._subtitle_until = now + duration
            elif state in {"ready", "connecting"} and now >= self._subtitle_until:
                self._subtitle = ""

    def set_level(self, level: float) -> None:
        """Feed live microphone or speaker energy in [0.0, 1.0] to the Dynamic Island equalizer."""
        if not self.enabled:
            return
        v = max(0.0, min(1.0, float(level)))
        with self._lock:
            self._level = v if v > self._level else self._level * 0.72 + v * 0.28

    def set_status(self, text: str, color: str = "#22D3EE", duration: float = 3.0) -> None:
        """Show an action/status update in the Dynamic Island drawer."""
        state = "confirm" if "confirm" in text.lower() else ("interrupted" if "interrupt" in text.lower() else "acting")
        self.set_island_state(state, subtitle=text, duration=duration)

    def highlight_region(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        label: str,
        duration: float = 2.4,
        color: str = "#22D3EE",
    ) -> None:
        """Queue a normalized (0-1000) bounding box annotation on the screen overlay."""
        if not self.enabled:
            return
        nx = min(max(float(x), 0.0), 1000.0)
        ny = min(max(float(y), 0.0), 1000.0)
        nw = min(max(float(width), 8.0), 1000.0)
        nh = min(max(float(height), 8.0), 1000.0)

        px = round(nx / 1000.0 * (self.width - 1))
        py = round(ny / 1000.0 * (self.height - 1))
        pw = max(16, round(nw / 1000.0 * self.width))
        ph = max(16, round(nh / 1000.0 * self.height))

        box = AnnotationBox(
            x=px,
            y=py,
            width=pw,
            height=ph,
            label=label.strip()[:48],
            color=color,
            expires_at=time.monotonic() + max(0.4, duration),
        )
        with self._lock:
            self._boxes = [b for b in self._boxes if b.expires_at > time.monotonic()][-4:]
            self._boxes.append(box)
        self.set_island_state("acting", subtitle=f"Target: {label}", duration=duration)

    def clear_annotations(self) -> None:
        """Immediately remove all active bounding boxes (e.g. on user barge-in)."""
        with self._lock:
            self._boxes.clear()

    def _apply_click_through_styles(self, root) -> None:
        if sys.platform != "win32":
            return
        try:
            hwnd = int(root.winfo_id())
            parent = ctypes.windll.user32.GetParent(hwnd)
            if parent:
                hwnd = int(parent)
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            WS_EX_TOPMOST = 0x00000008
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_NOACTIVATE = 0x08000000
            ex = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            ctypes.windll.user32.SetWindowLongW(
                hwnd,
                GWL_EXSTYLE,
                ex | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            )
            WDA_EXCLUDEFROMCAPTURE = 0x00000011
            ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
        except Exception:
            pass

    def _draw_dynamic_island(self, canvas, now: float) -> None:
        with self._lock:
            state = self._state
            subtitle = self._subtitle if now < self._subtitle_until else ""
            level = self._level

        expanded = bool(subtitle)
        target_w = float(self.EXPANDED_W if expanded else self.COMPACT_W)
        target_h = float(self.EXPANDED_H if expanded else self.COMPACT_H)
        self._cur_w += (target_w - self._cur_w) * 0.34
        self._cur_h += (target_h - self._cur_h) * 0.34
        if abs(target_w - self._cur_w) < 0.8:
            self._cur_w = target_w
        if abs(target_h - self._cur_h) < 0.8:
            self._cur_h = target_h

        pw = int(round(self._cur_w))
        ph = int(round(self._cur_h))
        x1 = (self.width - pw) // 2
        y1 = 10
        x2 = x1 + pw
        y2 = y1 + ph

        accent, label = STATE_THEMES.get(state, ("#22D3EE", state.title()))
        radius = ph // 2 if ph <= 46 else 22
        _round_rect(canvas, x1, y1, x2, y2, radius, fill="#08090D", outline="#282B36", width=1)

        top_cy = y1 + (19 if expanded else ph // 2)
        t = self._tick * 0.16

        # Glowing Sky orb on the left
        orb_cx = x1 + 22
        pulse = 0.5 + 0.5 * math.sin(t * (2.2 if state in {"listening", "speaking"} else 1.1))
        aura_r = 9.0 + 2.5 * pulse + level * 3.0
        canvas.create_oval(orb_cx - aura_r, top_cy - aura_r, orb_cx + aura_r, top_cy + aura_r, outline=accent, width=1)
        core_r = 5.0 + level * 1.6
        canvas.create_oval(orb_cx - core_r, top_cy - core_r, orb_cx + core_r, top_cy + core_r, fill=accent, outline="")
        canvas.create_oval(orb_cx - 2, top_cy - 3, orb_cx, top_cy - 1, fill="#FFFFFF", outline="")

        # State label
        canvas.create_text(x1 + 42, top_cy, text=label, anchor="w", fill="#F8FAFC", font=("Segoe UI Semibold", 10))

        # 7-bar animated equalizer
        envelopes = (0.42, 0.68, 0.90, 1.0, 0.90, 0.68, 0.42)
        wave_x0 = x2 - 64
        for i, env in enumerate(envelopes):
            if state == "speaking":
                target_amp = (2.5 + 7.5 * (0.45 + 0.55 * math.sin(t * 2.8 + i * 0.95))) * env
            elif state == "listening":
                base = 2.0 + level * 9.5
                target_amp = min(9.5, base * env * (0.72 + 0.28 * math.sin(t * 2.1 + i * 1.1)))
            elif state in {"thinking", "acting", "confirm"}:
                target_amp = (2.2 + 5.0 * (0.5 + 0.5 * math.sin(t * 3.2 - i * 0.7))) * env
            else:
                target_amp = 1.8 + 1.2 * env * (0.5 + 0.5 * math.sin(t + i))
            self._bars[i] = self._bars[i] * 0.55 + target_amp * 0.45
            amp = max(1.6, self._bars[i])
            bx = wave_x0 + i * 6
            canvas.create_line(bx, top_cy - amp, bx, top_cy + amp, fill=accent, width=2, capstyle="round")

        # Subtle live subtitle drawer when expanded
        if expanded and ph >= 54:
            canvas.create_line(x1 + 16, y1 + 38, x2 - 16, y1 + 38, fill="#1E202B", width=1)
            msg = subtitle if len(subtitle) <= 50 else "…" + subtitle[-49:]
            sub_color = "#94A3B8" if msg.startswith("You:") else "#E2E8F0"
            canvas.create_text(x1 + 18, y1 + 53, text=msg, anchor="w", fill=sub_color, font=("Segoe UI", 9))

    def _run_tk(self) -> None:
        try:
            import tkinter as tk
        except Exception:
            self._ready.set()
            return

        try:
            root = tk.Tk()
        except Exception:
            self._ready.set()
            return

        root.title("skydive-overlay-hud")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.geometry(f"{self.width}x{self.height}+{self.left}+{self.top}")
        root.configure(bg=TRANSPARENT_KEY)
        try:
            root.attributes("-transparentcolor", TRANSPARENT_KEY)
        except Exception:
            pass

        canvas = tk.Canvas(
            root,
            width=self.width,
            height=self.height,
            bg=TRANSPARENT_KEY,
            highlightthickness=0,
            bd=0,
        )
        canvas.pack(fill="both", expand=True)
        root.update_idletasks()
        self._apply_click_through_styles(root)
        self._ready.set()

        def tick() -> None:
            if self._stop_event.is_set():
                try:
                    root.destroy()
                except Exception:
                    pass
                return

            self._tick += 1
            now = time.monotonic()
            with self._lock:
                self._boxes = [b for b in self._boxes if b.expires_at > now]
                boxes = list(self._boxes)

            canvas.delete("all")
            for b in boxes:
                x1 = max(2, min(self.width - 4, b.x))
                y1 = max(2, min(self.height - 4, b.y))
                x2 = max(x1 + 12, min(self.width - 2, x1 + b.width))
                y2 = max(y1 + 12, min(self.height - 2, y1 + b.height))

                canvas.create_rectangle(x1, y1, x2, y2, outline=b.color, width=2)
                corner = min(14, (x2 - x1) // 3, (y2 - y1) // 3)
                for cx, cy, dx, dy in (
                    (x1, y1, 1, 1),
                    (x2, y1, -1, 1),
                    (x1, y2, 1, -1),
                    (x2, y2, -1, -1),
                ):
                    canvas.create_line(cx, cy, cx + dx * corner, cy, fill="#FFFFFF", width=3)
                    canvas.create_line(cx, cy, cx, cy + dy * corner, fill="#FFFFFF", width=3)

                if b.label:
                    ly = y1 - 24 if y1 >= 30 else y2 + 4
                    lw = max(72, len(b.label) * 7 + 16)
                    lx1 = max(4, min(self.width - lw - 4, x1))
                    canvas.create_rectangle(lx1, ly, lx1 + lw, ly + 20, fill="#0B0E14", outline=b.color, width=1)
                    canvas.create_text(
                        lx1 + 8,
                        ly + 10,
                        text=b.label,
                        anchor="w",
                        fill="#F8FAFC",
                        font=("Segoe UI Semibold", 9),
                    )

            self._draw_dynamic_island(canvas, now)
            root.after(28, tick)

        root.after(28, tick)
        try:
            root.mainloop()
        except Exception:
            pass
        finally:
            canvas = None
            root = None
