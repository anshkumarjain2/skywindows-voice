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
        cursor = cursor_fn() if cursor_fn else None
        if cursor:
            # Screenshots have no mouse pointer, so draw one for the model.
            cx = round((cursor[0] - left) * scale)
            cy = round((cursor[1] - top) * scale)
            d = ImageDraw.Draw(img)
            d.ellipse((cx - 9, cy - 9, cx + 9, cy + 9), outline=(255, 0, 0), width=2)
            d.ellipse((cx - 2, cy - 2, cx + 2, cy + 2), fill=(255, 0, 0))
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
