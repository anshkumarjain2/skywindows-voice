import io

from PIL import Image

from windows_wind.screen import ChangeGate, Screen
from helpers import stub_mss


def test_gate_passes_first_frame_then_ignores_a_flickering_pixel():
    gate = ChangeGate()
    base = Image.new("L", (64, 36), 100)
    flicker = base.copy()
    flicker.putpixel((3, 3), 200)
    assert gate.changed(base)
    assert not gate.changed(flicker)


def test_gate_passes_real_changes_once():
    gate = ChangeGate()
    assert gate.changed(Image.new("L", (64, 36), 100))
    big = Image.new("L", (64, 36), 200)
    assert gate.changed(big)
    assert not gate.changed(big)


def test_frame_is_downscaled_jpeg_with_correct_colours():
    red_bgra = bytes([0, 0, 255, 255])  # mss gives B, G, R, A
    with stub_mss(2560, 1440, red_bgra):
        screen = Screen()
        jpeg, thumb = screen.frame()
    assert screen.rect == (0, 0, 2560, 1440)
    img = Image.open(io.BytesIO(jpeg))
    assert jpeg[:2] == b"\xff\xd8"
    assert img.size == (1280, 720)
    assert thumb.size == (64, 36)
    r, g, b = img.getpixel((10, 10))
    assert r > 200 and g < 60 and b < 60  # red stayed red


def test_small_screens_are_not_upscaled():
    white = bytes([255, 255, 255, 255])
    with stub_mss(800, 600, white):
        jpeg, _ = Screen().frame()
    assert Image.open(io.BytesIO(jpeg)).size == (800, 600)


def test_pointer_marker_is_drawn_where_the_cursor_is():
    white = bytes([255, 255, 255, 255])
    with stub_mss(2560, 1440, white):
        jpeg, _ = Screen().frame(lambda: (1280, 720))
    img = Image.open(io.BytesIO(jpeg)).convert("RGB")
    r, g, b = img.getpixel((640, 360))
    assert r > 200 and g < 90 and b < 90  # red dot at the cursor
    assert min(img.getpixel((100, 100))) > 240  # untouched elsewhere
