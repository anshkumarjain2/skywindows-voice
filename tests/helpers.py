"""Test doubles shared by the tests.

Plain functions and classes, no pytest fixtures, so every test also runs as an ordinary function.
No test touches a real screen, microphone, mouse or network.
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
from contextlib import contextmanager

from PIL import Image


def run(coro, timeout: float = 20):
    return asyncio.run(asyncio.wait_for(coro, timeout))


class Confirm:
    """Stands in for the console prompt; records what was asked and answers yes or no."""

    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.asked: list[str] = []

    async def __call__(self, what: str) -> bool:
        self.asked.append(what)
        return self.answer


class FakeScreen:
    rect = (0, 0, 1920, 1080)

    def frame(self, cursor_fn=None):
        return b"\xff\xd8fakejpeg", Image.new("L", (64, 36), 50)


class FakeSpeaker:
    def __init__(self) -> None:
        self.played: list[bytes] = []
        self.cleared = 0

    def play(self, data: bytes) -> None:
        self.played.append(data)

    def clear(self) -> None:
        self.cleared += 1


class FakeWS:
    """A websocket that replays (delay, message) pairs, then stays quiet. Records what is sent."""

    def __init__(self, script) -> None:
        self.script = script
        self.sent: list[dict] = []

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    def __aiter__(self):
        return self._messages()

    async def _messages(self):
        for delay, msg in self.script:
            await asyncio.sleep(delay)
            yield json.dumps(msg)
        await asyncio.sleep(60)


def sent_kinds(ws: FakeWS) -> list[str]:
    kinds = []
    for m in ws.sent:
        if "setup" in m:
            kinds.append("setup")
        elif "toolResponse" in m:
            kinds.append("toolResponse")
        elif "realtimeInput" in m:
            ri = m["realtimeInput"]
            kinds.append(
                "audio" if "audio" in ri else "video" if "video" in ri
                else "audioEnd" if "audioStreamEnd" in ri else "other"
            )
    return kinds


@contextmanager
def stub_mss(width: int, height: int, bgra_pixel: bytes):
    """Pretend to be the `mss` screen-capture library, showing one solid colour."""

    class Shot:
        size = (width, height)
        bgra = bgra_pixel * (width * height)

    class Sct:
        monitors = [{}, {"left": 0, "top": 0, "width": width, "height": height}]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def grab(self, monitor):
            assert monitor["width"] == width and monitor["height"] == height
            return Shot()

    saved = sys.modules.get("mss")
    sys.modules["mss"] = types.SimpleNamespace(mss=lambda: Sct())
    try:
        yield
    finally:
        if saved is None:
            sys.modules.pop("mss", None)
        else:
            sys.modules["mss"] = saved
