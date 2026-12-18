"""Screen capture: primary monitor -> small JPEG frames, and a cheap 'did it change' gate."""

from __future__ import annotations

import io
import threading

from .constants import JPEG_QUALITY, MAX_FRAME_WIDTH


class Screen:
    """Primary monitor -> small JPEG frames, plus a cheap 'did it change' thumbnail."""

    def __init__(self) -> None:
        import mss

        with (mss.MSS() if hasattr(mss, "MSS") else mss.mss()) as sct:
            mon = sct.monitors[1]
        self.rect = (mon["left"], mon["top"], mon["width"], mon["height"])
        self._tls = threading.local()

    def _sct(self):
        sct = getattr(self._tls, "sct", None)
        if sct is None:
            import mss

            sct = mss.MSS() if hasattr(mss, "MSS") else mss.mss()
            self._tls.sct = sct
        return sct

    def frame(self, cursor_fn=None):
        """Return (jpeg bytes, 64x36 grayscale thumbnail). Runs in a worker thread."""
        from PIL import Image, ImageDraw

        left, top, width, height = self.rect
        shot = None
        for attempt in range(2):
            try:
                shot = self._sct().grab({"left": left, "top": top, "width": width, "height": height})
                break
            except Exception:
                self._tls.sct = None
                if attempt == 1:
                    return None, None
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        scale = min(1.0, MAX_FRAME_WIDTH / img.width)
        if scale < 1.0:
            img = img.resize((round(img.width * scale), round(img.height * scale)), Image.BILINEAR)
        w, h = img.size
        d = ImageDraw.Draw(img, "RGBA")
        # Subtle 0-1000 coordinate grid (200/400/600/800 lines + 100/300/500/700/900 edge ticks) for accurate clicks.
        for val in (100, 200, 300, 400, 500, 600, 700, 800, 900):
            gx = round(val / 1000 * (w - 1))
            gy = round(val / 1000 * (h - 1))
            if val % 200 == 0:
                d.line([(gx, 0), (gx, h - 1)], fill=(0, 210, 255, 38), width=1)
                d.line([(0, gy), (w - 1, gy)], fill=(0, 210, 255, 38), width=1)
            else:
                d.line([(gx, 0), (gx, 10)], fill=(0, 210, 255, 110), width=1)
                d.line([(0, gy), (10, gy)], fill=(0, 210, 255, 110), width=1)
            d.rectangle((gx + 2, 2, gx + 25, 13), fill=(0, 0, 0, 120))
            d.text((gx + 4, 2), str(val), fill=(160, 240, 255, 220))
            d.rectangle((2, gy + 2, 25, gy + 13), fill=(0, 0, 0, 120))
            d.text((4, gy + 2), str(val), fill=(160, 240, 255, 220))
        cursor = cursor_fn() if cursor_fn else None
        if cursor:
            # Screenshots have no mouse pointer, so draw a high-visibility crosshair for the model.
            cx = round((cursor[0] - left) * scale)
            cy = round((cursor[1] - top) * scale)
            d.ellipse((cx - 11, cy - 11, cx + 11, cy + 11), outline=(255, 255, 255, 230), width=2)
            d.ellipse((cx - 9, cy - 9, cx + 9, cy + 9), outline=(255, 40, 40, 255), width=2)
            d.line([(cx - 15, cy), (cx - 5, cy)], fill=(255, 40, 40, 255), width=2)
            d.line([(cx + 5, cy), (cx + 15, cy)], fill=(255, 40, 40, 255), width=2)
            d.line([(cx, cy - 15), (cx, cy - 5)], fill=(255, 40, 40, 255), width=2)
            d.line([(cx, cy + 5), (cx, cy + 15)], fill=(255, 40, 40, 255), width=2)
            d.ellipse((cx - 2, cy - 2, cx + 2, cy + 2), fill=(255, 40, 40, 255))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=JPEG_QUALITY, optimize=True)
        return buf.getvalue(), img.convert("L").resize((64, 36), Image.NEAREST)


class ChangeGate:
    """Only let a frame through when the screen differs from the last one sent."""

    def __init__(self, threshold: float = 1.0) -> None:
        self.threshold = threshold
        self.last = None

    def changed(self, thumb) -> bool:
        from PIL import ImageChops, ImageStat

        if self.last is None:
            self.last = thumb
            return True
        mean = ImageStat.Stat(ImageChops.difference(thumb, self.last)).mean[0]
        if mean >= self.threshold:
            self.last = thumb
            return True
        return False
