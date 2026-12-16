"""Microphone in (16 kHz) and speaker out (24 kHz), both via sounddevice."""

from __future__ import annotations

import asyncio
import queue
import threading

from .constants import MIC_RATE, SPEAKER_RATE


class Mic:
    def __init__(self) -> None:
        self.stream = None

    def start(self, loop, q: asyncio.Queue) -> None:
        import sounddevice as sd

        def put(data: bytes) -> None:
            if q.full():
                q.get_nowait()
            q.put_nowait(data)

        def callback(indata, frames, time_info, status) -> None:
            loop.call_soon_threadsafe(put, bytes(indata))

        self.stream = sd.RawInputStream(
            samplerate=MIC_RATE, channels=1, dtype="int16", blocksize=MIC_RATE * 30 // 1000,
            callback=callback,
        )
        self.stream.start()

    def stop(self) -> None:
        if self.stream:
            self.stream.stop()
            self.stream.close()


class Speaker:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled
        self.q: queue.Queue = queue.Queue()
        self.stream = None
        self.thread = None

    def start(self) -> None:
        if not self.enabled:
            return
        import sounddevice as sd

        self.stream = sd.RawOutputStream(samplerate=SPEAKER_RATE, channels=1, dtype="int16")
        self.stream.start()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        while True:
            data = self.q.get()
            if data is None:
                return
            self.stream.write(data)

    def play(self, pcm: bytes) -> None:
        if self.enabled:
            self.q.put(pcm)

    def clear(self) -> None:
        """The user talked over the model: drop whatever has not played yet."""
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass

    def stop(self) -> None:
        if self.enabled and self.thread:
            self.q.put(None)
            self.thread.join(timeout=1)
            self.stream.stop()
            self.stream.close()
