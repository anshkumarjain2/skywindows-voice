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

    @staticmethod
    def annotate_som(jpeg_bytes_or_img, elements):
        """Draw numbered [1], [2], ... Set-of-Mark badges on interactive UIA elements."""
        if not elements:
            return jpeg_bytes_or_img

        from PIL import Image, ImageDraw

        is_bytes = isinstance(jpeg_bytes_or_img, (bytes, bytearray, memoryview))
        if is_bytes:
            img = Image.open(io.BytesIO(jpeg_bytes_or_img)).convert("RGB")
        else:
            img = jpeg_bytes_or_img.copy().convert("RGB")

        w, h = img.size
        d = ImageDraw.Draw(img, "RGBA")

        for idx_default, el in enumerate(elements, 1):
            if not isinstance(el, dict):
                continue
            badge_id = el.get("id", idx_default)
            box = el.get("bbox") or el.get("rect")
            if isinstance(box, (list, tuple)) and len(box) == 4:
                bx1, by1, bx2, by2 = (float(v) for v in box)
                if el.get("coord_space") == "pixel" or max(bx1, by1, bx2, by2) > 1000:
                    px1, py1, px2, py2 = round(bx1), round(by1), round(bx2), round(by2)
                else:
                    px1 = round(bx1 / 1000.0 * (w - 1))
                    py1 = round(by1 / 1000.0 * (h - 1))
                    px2 = round(bx2 / 1000.0 * (w - 1))
                    py2 = round(by2 / 1000.0 * (h - 1))
            elif "x" in el and "y" in el:
                cx = float(el["x"])
                cy = float(el["y"])
                ew = float(el.get("w", 24))
                eh = float(el.get("h", 24))
                px1 = round((cx - ew / 2.0) / 1000.0 * (w - 1))
                py1 = round((cy - eh / 2.0) / 1000.0 * (h - 1))
                px2 = round((cx + ew / 2.0) / 1000.0 * (w - 1))
                py2 = round((cy + eh / 2.0) / 1000.0 * (h - 1))
            else:
                continue

            px1 = max(0, min(w - 2, px1))
            py1 = max(0, min(h - 2, py1))
            px2 = max(px1 + 1, min(w - 1, px2))
            py2 = max(py1 + 1, min(h - 1, py2))

            d.rectangle((px1, py1, px2, py2), outline=(255, 175, 0, 220), width=1)
            label = f"[{badge_id}]"
            tw = max(16, len(label) * 6 + 4)
            th = 12
            bx = max(0, min(w - tw - 1, px1))
            by = max(0, min(h - th - 1, py1 - th if py1 >= th else py1))
            d.rectangle((bx, by, bx + tw, by + th), fill=(15, 15, 15, 225), outline=(255, 175, 0, 255))
            d.text((bx + 2, by + 1), label, fill=(255, 230, 80, 255))

        if is_bytes:
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=JPEG_QUALITY, optimize=True)
            return buf.getvalue()
        return img

    def frame_with_som(self, cursor_fn=None, elements=None):
        """Return (jpeg bytes with optional SoM badges, 64x36 grayscale thumbnail)."""
        jpeg, thumb = self.frame(cursor_fn=cursor_fn)
        if jpeg is None or not elements:
            return jpeg, thumb
        return self.annotate_som(jpeg, elements), thumb

    def crop_region(self, norm_x: float, norm_y: float, norm_w: float, norm_h: float) -> bytes | None:
        """Capture a high-resolution JPEG crop of a normalized 0-1000 screen region."""
        from PIL import Image

        left, top, width, height = self.rect
        x1 = max(0, min(width - 1, round(max(0.0, min(1000.0, float(norm_x))) / 1000 * width)))
        y1 = max(0, min(height - 1, round(max(0.0, min(1000.0, float(norm_y))) / 1000 * height)))
        cw = max(16, min(width - x1, round(max(10.0, min(1000.0, float(norm_w))) / 1000 * width)))
        ch = max(16, min(height - y1, round(max(10.0, min(1000.0, float(norm_h))) / 1000 * height)))
        shot = None
        for attempt in range(2):
            try:
                shot = self._sct().grab({"left": left + x1, "top": top + y1, "width": cw, "height": ch})
                break
            except Exception:
                self._tls.sct = None
                if attempt == 1:
                    return None
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        max_dim = 1024
        if img.width > max_dim or img.height > max_dim:
            scale = min(max_dim / img.width, max_dim / img.height)
            img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=80, optimize=True)
        return buf.getvalue()


class ChangeGate:
    """Only let a frame through when the screen differs from the last one sent."""

    def __init__(self, threshold: float = 1.0) -> None:
        self.threshold = threshold
        self.last = None

    @staticmethod
    def diff_score(prev_thumb, cur_thumb) -> float:
        """Return mean pixel difference (0.0-255.0) between two same-size grayscale thumbnails."""
        from PIL import ImageChops, ImageStat

        if prev_thumb is None or cur_thumb is None:
            return 255.0
        try:
            return float(ImageStat.Stat(ImageChops.difference(cur_thumb, prev_thumb)).mean[0])
        except Exception:
            return 0.0

    def changed(self, thumb) -> bool:
        if self.last is None:
            self.last = thumb
            return True
        if self.diff_score(self.last, thumb) >= self.threshold:
            self.last = thumb
            return True
        return False
