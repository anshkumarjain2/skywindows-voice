"""A click-through layer for Wind's own pointer, the "using your mouse" tag and annotations."""

from __future__ import annotations

import gc
import math
import os
import queue
import sys
import threading
import time

from .winapi import WinDLL_user32

_KEY = "#010203"  # this colour is see-through
_BLUE = "#2f7cff"
_ORANGE = "#ff8a1f"
_POINTER_SECONDS = 2.5
_BORROW_LINGER = 1.5  # keep the mouse tag up long enough to be read


class Overlay:
    """All drawing happens on one thread. Other threads only queue requests."""

    def __init__(self, rect: tuple[int, int, int, int]) -> None:
        self.left, self.top, self.width, self.height = rect
        self.q: queue.Queue = queue.Queue()
        self.pos = (self.left + self.width // 2, self.top + self.height // 2)
        self.thread: threading.Thread | None = None
        self.ready = threading.Event()
        self.ok = False

    # -- called from any thread
    def start(self) -> None:
        if sys.platform != "win32":
            return
        self.thread = threading.Thread(target=self._run, name="wind-overlay", daemon=True)
        self.thread.start()
        self.ready.wait(3)

    def stop(self) -> None:
        if self.thread:
            self.q.put(("quit",))
            self.thread.join(timeout=2)

    def glide(self, x: int, y: int, tag: str = "Wind") -> float:
        """Move Wind's pointer to a screen position. Returns how long the glide takes."""
        if not self.ok:
            return 0.0
        seconds = min(0.45, 0.12 + math.dist(self.pos, (x, y)) / 4000)
        self.pos = (x, y)
        self.q.put(("glide", x, y, tag, seconds))
        return seconds

    def borrowing(self, on: bool) -> None:
        """Show a tag beside the real mouse while Wind is moving it."""
        if self.ok:
            self.q.put(("borrow", on))

    def annotate(self, kind: str, points: list[tuple[int, int]], label: str = "", seconds: float = 12.0) -> bool:
        if not self.ok:
            return False
        self.q.put(("mark", kind, points, label, seconds))
        return True

    def clear(self) -> None:
        if self.ok:
            self.q.put(("clear",))

    # -- the drawing thread
    def _run(self) -> None:
        try:
            self._loop()
        except Exception as exc:  # the agent must keep working without drawings
            print(f"  overlay unavailable: {type(exc).__name__}: {exc}")
        finally:
            self.ok = False
            self.ready.set()

    def _loop(self) -> None:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        root.title("Wind overlay")
        root.overrideredirect(True)
        root.geometry(f"{self.width}x{self.height}+{self.left}+{self.top}")
        root.configure(bg=_KEY)
        root.attributes("-topmost", True)
        root.attributes("-transparentcolor", _KEY)
        canvas = tk.Canvas(root, bg=_KEY, highlightthickness=0, width=self.width, height=self.height)
        canvas.pack()
        root.update_idletasks()

        user32 = WinDLL_user32()
        hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
        style = user32.GetWindowLongW(hwnd, -20)
        # layered, click-through, not in Alt+Tab, never takes focus
        user32.SetWindowLongW(hwnd, -20, style | 0x00080000 | 0x00000020 | 0x00000080 | 0x08000000)
        if not os.environ.get("WIND_OVERLAY_CAPTURE"):
            user32.SetWindowDisplayAffinity(hwnd, 0x11)  # keep it out of the model's screenshots

        state = {"pointer": None, "anim": None, "tag": "Wind", "until": 0.0, "borrow": False, "borrow_until": 0.0, "shown": False, "raised": 0.0, "last": None}
        marks: list[tuple[float, str, list, str]] = []

        def label_at(x: int, y: int, text: str, colour: str) -> None:
            item = canvas.create_text(x, y, text=text, anchor="nw", fill="white", font=("Segoe UI", 11, "bold"))
            x0, y0, x1, y1 = canvas.bbox(item)
            canvas.create_rectangle(x0 - 7, y0 - 3, x1 + 7, y1 + 3, fill=colour, outline=colour)
            canvas.tag_raise(item)

        def arrow_at(x: int, y: int, colour: str) -> None:
            shape = [0, 0, 0, 22, 6, 17, 10, 26, 15, 24, 11, 15, 19, 15]
            x, y = x + 4, y + 4  # leave the target itself uncovered so it can still be pressed
            canvas.create_polygon(
                [v + (x if i % 2 == 0 else y) for i, v in enumerate(shape)], fill=colour, outline="white", width=2
            )

        def draw() -> None:
            canvas.delete("all")
            for _, kind, pts, text in marks:
                local = [(px - self.left, py - self.top) for px, py in pts]
                x, y = local[0]
                if kind == "box":
                    x2, y2 = local[1]
                    canvas.create_rectangle(x, y, x2, y2, outline=_ORANGE, width=4)
                    label_at(x + 6, max(4, y - 26), text or "Here", _ORANGE)
                else:
                    canvas.create_oval(x - 22, y - 22, x + 22, y + 22, outline=_ORANGE, width=4)
                    label_at(x + 28, y - 10, text or "Here", _ORANGE)
            if state["pointer"]:
                px, py = state["pointer"][0] - self.left, state["pointer"][1] - self.top
                arrow_at(px, py, _BLUE)
                label_at(px + 22, py + 22, state["tag"], _BLUE)
            if state["borrow"] or time.monotonic() < state["borrow_until"]:
                point = user32.cursor_pos()
                if point:
                    x, y = point[0] - self.left, point[1] - self.top
                    # flip to the other side of the cursor near the right and bottom edges
                    x = x - 210 if x + 240 > self.width else x + 24
                    y = y - 34 if y + 60 > self.height else y + 26
                    text = "Wind is using your mouse" if state["borrow"] else "Wind used your mouse"
                    label_at(x, y, text, _ORANGE)

        def tick() -> None:
            now = time.monotonic()
            while True:
                try:
                    msg = self.q.get_nowait()
                except queue.Empty:
                    break
                if msg[0] == "quit":
                    root.destroy()
                    return
                if msg[0] == "glide":
                    _, x, y, tag, seconds = msg
                    start = state["pointer"] or state["last"] or (self.left + self.width // 2, self.top + self.height // 2)
                    state.update(anim=(start, (x, y), now, seconds), tag=tag, until=now + seconds + _POINTER_SECONDS)
                elif msg[0] == "borrow":
                    state["borrow"] = msg[1]
                    if not msg[1]:
                        state["borrow_until"] = now + _BORROW_LINGER
                elif msg[0] == "mark":
                    _, kind, pts, text, seconds = msg
                    marks.append((now + seconds, kind, pts, text))
                elif msg[0] == "clear":
                    marks.clear()
            if state["anim"]:
                (x0, y0), (x1, y1), began, seconds = state["anim"]
                t = min(1.0, (now - began) / seconds)
                ease = 1 - (1 - t) ** 3
                state["pointer"] = (round(x0 + (x1 - x0) * ease), round(y0 + (y1 - y0) * ease))
                if t >= 1:
                    state["anim"] = None
            state["last"] = state["pointer"] or state["last"]
            if state["pointer"] and now > state["until"]:
                state["pointer"] = None
            marks[:] = [m for m in marks if m[0] > now]
            visible = bool(marks or state["pointer"] or state["borrow"] or now < state["borrow_until"])
            if visible:
                draw()
            if visible != state["shown"]:
                user32.ShowWindow(hwnd, 4 if visible else 0)  # show without activating, or hide
                state["shown"] = visible
                state["raised"] = 0.0
            if visible and now - state["raised"] > 0.25:  # above other always-on-top windows
                user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
                state["raised"] = now
            root.after(16, tick)

        self.ok = True
        self.ready.set()
        tick()
        root.mainloop()
        root = canvas = None  # free Tk on the thread that made it, or Python aborts on exit
        gc.collect()
